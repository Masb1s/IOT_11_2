import os, json, time, math, random, csv
import paho.mqtt.client as mqtt
from datetime import datetime, timezone

BROKER = os.environ.get("BROKER", "localhost")
PORT = int(os.environ.get("PORT", "1883"))
STOPS_FILE = os.environ.get("STOPS_FILE", "/data/stops.txt")

def haversine(lat1, lon1, lat2, lon2):
    R = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))

def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def load_stops(path):
    stops = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            stops.append({
                "stop_id": row["stop_id"],
                "stop_name": row["stop_name"],
                "lat": float(row["stop_lat"]),
                "lon": float(row["stop_lon"]),
            })
    return stops

STOPS = load_stops(STOPS_FILE)

CUM = [0.0]
for i in range(1, len(STOPS)):
    CUM.append(CUM[-1] + haversine(STOPS[i-1]["lat"], STOPS[i-1]["lon"],
                                   STOPS[i]["lat"], STOPS[i]["lon"]))
TOTAL_LEN = CUM[-1]

def interpolate(progress_m):
    if progress_m <= 0:
        return STOPS[0]["lat"], STOPS[0]["lon"]
    if progress_m >= TOTAL_LEN:
        return STOPS[-1]["lat"], STOPS[-1]["lon"]
    for i in range(len(STOPS) - 1):
        if CUM[i] <= progress_m <= CUM[i+1]:
            seg = CUM[i+1] - CUM[i]
            if seg == 0:
                return STOPS[i]["lat"], STOPS[i]["lon"]
            f = (progress_m - CUM[i]) / seg
            return (STOPS[i]["lat"] + f * (STOPS[i+1]["lat"] - STOPS[i]["lat"]),
                    STOPS[i]["lon"] + f * (STOPS[i+1]["lon"] - STOPS[i]["lon"]))
    return STOPS[-1]["lat"], STOPS[-1]["lon"]

class Bus:
    def __init__(self, vid, start_progress, speed=8.0, init_state="moving", init_dwell=0,
                 pause_after=None, pause_for=0):
        self.vid = vid
        self.progress = float(start_progress)
        self.speed = float(speed)
        self.state = init_state
        self.dwell_remaining = init_dwell
        self.next_stop_idx = len(STOPS) - 1
        for i, d in enumerate(CUM):
            if d >= self.progress:
                self.next_stop_idx = i
                break
        self.pause_after = pause_after
        self.pause_for = pause_for
        self.elapsed = 0
        self.client = None

    def connect(self):
        for attempt in range(20):
            try:
                self.client = mqtt.Client(client_id=f"emulator-{self.vid}")
                self.client.will_set(f"transport/{self.vid}/status", "offline", qos=1, retain=True)
                self.client.connect(BROKER, PORT, 60)
                self.client.loop_start()
                time.sleep(0.5)
                self.client.publish(f"transport/{self.vid}/status", "online", qos=1, retain=True)

                # Публікуємо координати зупинок retained (для карти openHAB)
                for s in STOPS:
                    self.client.publish(
                        f"transport/stops/{s['stop_id']}/location",
                        f"{s['lat']},{s['lon']}", qos=1, retain=True
                    )
                print(f"[{self.vid}] connected to {BROKER}:{PORT}")
                return
            except Exception as e:
                print(f"[{self.vid}] connect attempt {attempt+1} failed: {e}")
                time.sleep(2)
        raise RuntimeError("Cannot connect to broker")

    def publish_telemetry(self, lat, lon):
        msg = {
            "vehicle_id": self.vid,
            "timestamp": now_iso(),
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "speed_mps": round(self.speed, 2),
            "speed_kmh": round(self.speed * 3.6, 1),
            "progress_m": round(self.progress, 1),
            "state": self.state,
            "doors_open": self.state == "stopped",
            "dwell_remaining_s": self.dwell_remaining if self.state in ("stopped", "layover") else 0,
            "next_stop_id": (STOPS[self.next_stop_idx]["stop_id"]
                             if self.next_stop_idx < len(STOPS) else None),
        }
        self.client.publish(f"transport/{self.vid}/telemetry", json.dumps(msg), qos=0, retain=False)

    def publish_event(self, event_type, stop_id=None):
        msg = {"vehicle_id": self.vid, "timestamp": now_iso(), "event": event_type}
        if stop_id:
            msg["stop_id"] = stop_id
        self.client.publish(f"transport/{self.vid}/events", json.dumps(msg), qos=1, retain=False)

    def tick(self):
        self.elapsed += 1
        if self.state == "moving":
            self.progress += self.speed
            if self.next_stop_idx < len(STOPS) and self.progress >= CUM[self.next_stop_idx]:
                self.progress = CUM[self.next_stop_idx]
                stop = STOPS[self.next_stop_idx]
                self.state = "stopped"
                self.dwell_remaining = random.randint(10, 30)
                self.publish_event("arrived", stop["stop_id"])
                print(f"[{self.vid}] ARRIVED {stop['stop_id']} dwell={self.dwell_remaining}s")
        elif self.state == "stopped":
            self.dwell_remaining -= 1
            if self.dwell_remaining <= 0:
                stop = STOPS[self.next_stop_idx]
                self.publish_event("departed", stop["stop_id"])
                self.next_stop_idx += 1
                if self.next_stop_idx >= len(STOPS):
                    self.state = "layover"
                    self.dwell_remaining = 20
                else:
                    self.state = "moving"
        elif self.state == "layover":
            self.dwell_remaining -= 1
            if self.dwell_remaining <= 0:
                self.progress = 0.0
                self.next_stop_idx = 0
                self.state = "moving"
                self.publish_event("trip_started")

        lat, lon = interpolate(self.progress)

        # Імітуємо втрату телеметрії для bus3 на 70 с (без розриву MQTT)
        if (self.vid == "bus3" and self.pause_after is not None
                and self.pause_after <= self.elapsed < self.pause_after + self.pause_for):
            if self.elapsed == self.pause_after:
                print("[bus3] simulating telemetry gap > 60s (status stays online)")
            return

        self.publish_telemetry(lat, lon)

def main():
    print(f"Loading stops: {len(STOPS)} stops, route length {TOTAL_LEN:.0f} m")
    buses = [
        # bus1 — нормальний
        Bus("bus1", 2500.0, speed=8.0),
        # bus2 — затриманий (layover 960 с -> інтервал між автобусами > 15 хв)
        Bus("bus2", 0.0, speed=8.0, init_state="layover", init_dwell=960),
        # bus3 — на маршруті, але через 20 с буде 70 с без телеметрії (>60 с)
        Bus("bus3", 5000.0, speed=8.0, pause_after=20, pause_for=70),
    ]
    for b in buses:
        b.connect()
    print("Emulator running (bus2 delayed, bus3 telemetry gap simulated).")
    try:
        while True:
            for b in buses:
                b.tick()
            time.sleep(1)
    except KeyboardInterrupt:
        for b in buses:
            try:
                b.client.publish(f"transport/{b.vid}/status", "offline", qos=1, retain=True)
                b.client.loop_stop()
                b.client.disconnect()
            except Exception:
                pass

if __name__ == "__main__":
    main()