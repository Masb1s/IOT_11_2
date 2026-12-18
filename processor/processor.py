import os, json, csv, math, time
import paho.mqtt.client as mqtt
from datetime import datetime, timezone, timedelta

BROKER = os.environ.get("BROKER", "localhost")
PORT = int(os.environ.get("PORT", "1883"))
STOPS_FILE = os.environ.get("STOPS_FILE", "/data/stops.txt")

NOMINAL_SPEED_MPS = 10.0
NOMINAL_DWELL_S = 20.0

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

BUS_STATE = {}

def publish_arrival(client, stop_idx, now):
    stop = STOPS[stop_idx]
    D = CUM[stop_idx]
    candidates = []

    for vid, st in BUS_STATE.items():
        P = st["progress_m"]
        if D <= P + 1.0:
            if st.get("doors_open") and abs(D - P) < 5.0:
                candidates.append((0.0, vid, 0.0, "arrived"))
            continue

        dist = D - P
        cum_dwell = float(st.get("dwell_remaining_s", 0))
        for i in range(len(STOPS)):
            if CUM[i] <= P + 1.0:
                continue
            if CUM[i] >= D - 1.0:
                break
            cum_dwell += NOMINAL_DWELL_S

        moving_time = dist / NOMINAL_SPEED_MPS
        eta = moving_time + cum_dwell
        candidates.append((eta, vid, dist, "en_route"))

    if not candidates:
        msg = {
            "stop_id": stop["stop_id"],
            "stop_name": stop["stop_name"],
            "status": "no_service",
            "updated_at": now_iso(),
        }
        client.publish(f"transport/stops/{stop['stop_id']}/arrivals", json.dumps(msg), qos=1, retain=True)
        return

    candidates.sort()
    eta, vid, dist, status = candidates[0]

    if status == "arrived":
        msg = {
            "stop_id": stop["stop_id"],
            "stop_name": stop["stop_name"],
            "vehicle_id": vid,
            "status": "arrived",
            "eta_seconds": 0,
            "eta_utc": now_iso(),
            "updated_at": now_iso(),
        }
    else:
        eta_time = now + timedelta(seconds=eta)
        msg = {
            "stop_id": stop["stop_id"],
            "stop_name": stop["stop_name"],
            "vehicle_id": vid,
            "status": "en_route",
            "eta_utc": eta_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "eta_seconds": int(round(eta)),
            "distance_m": int(round(dist)),
            "updated_at": now_iso(),
        }

    client.publish(f"transport/stops/{stop['stop_id']}/arrivals", json.dumps(msg), qos=1, retain=True)

def on_connect(client, userdata, flags, rc):
    print(f"Processor connected (rc={rc})")
    client.subscribe("transport/+/telemetry", qos=0)
    client.subscribe("transport/+/events", qos=1)
    client.subscribe("transport/+/status", qos=1)

def on_message(client, userdata, msg):
    try:
        parts = msg.topic.split("/")
        if len(parts) < 3:
            return
        vid, kind = parts[1], parts[2]
        if kind == "telemetry":
            data = json.loads(msg.payload.decode())
            BUS_STATE[vid] = {
                "progress_m": float(data.get("progress_m", 0.0)),
                "doors_open": bool(data.get("doors_open", False)),
                "dwell_remaining_s": float(data.get("dwell_remaining_s", 0)),
                "speed": float(data.get("speed_mps", 0)),
            }
            now = datetime.now(timezone.utc)
            for idx in range(len(STOPS)):
                publish_arrival(client, idx, now)
    except Exception as e:
        print(f"Handler error: {e}")

def main():
    client = mqtt.Client(client_id="processor")
    client.on_connect = on_connect
    client.on_message = on_message
    for attempt in range(20):
        try:
            client.connect(BROKER, PORT, 60)
            break
        except Exception as e:
            print(f"Connect attempt {attempt+1} failed: {e}")
            time.sleep(2)
    print("Processor running...")
    client.loop_forever()

if __name__ == "__main__":
    main()