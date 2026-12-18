# Практична робота 11.1 — Система відстеження транспорту на MQTT
Варіант 1: Міський автобусний маршрут (Київ, проспект Перемоги)

## Архітектура

```mermaid
flowchart LR
    subgraph DATA["data/stops.txt (GTFS)"]
        STOPS["8 зупинок: stop_id, lat, lon"]
    end

    subgraph EMU["Docker: emulator"]
        B1["bus1"]
        B2["bus2"]
        B3["bus3"]
        EPUB["paho-mqtt + LWT"]
        B1 --> EPUB
        B2 --> EPUB
        B3 --> EPUB
    end

    subgraph BROKER["Docker: mosquitto :1883"]
        MQTT(("MQTT Broker"))
    end

    subgraph PROC["Docker: processor"]
        PSUB["subscribe: telemetry / events / status"]
        ETA["ETA: haversine + dwell"]
        PPUB["publish retained"]
        PSUB --> ETA --> PPUB
    end

    subgraph MON["Docker: monitor"]
        MSUB["subscribe: arrivals / events / status"]
        LOG["stdout logs"]
        MSUB --> LOG
    end

    STOPS -.-> EMU
    STOPS -.-> PROC

    EPUB -->|"transport/vehicleId/telemetry (QoS 0)"| MQTT
    EPUB -->|"transport/vehicleId/events (QoS 1)"| MQTT
    EPUB -->|"transport/vehicleId/status (QoS 1, retain, LWT)"| MQTT

    MQTT -->|"transport/+/telemetry"| PSUB
    MQTT -->|"transport/+/events"| PSUB
    MQTT -->|"transport/+/status"| PSUB

    PPUB -->|"transport/stops/stopId/arrivals (QoS 1, retain)"| MQTT

    MQTT -->|"transport/stops/+/arrivals"| MSUB
    MQTT -->|"transport/+/events"| MSUB
    MQTT -->|"transport/+/status"| MSUB
```

Де:
  <vehicleId> ∈ {bus1, bus2, bus3}
  <stopId>    ∈ {S1, S2, S3, S4, S5, S6, S7, S8}  (див. data/stops.txt)

## Таблиця топіків

Топік                            | Напрям                       | Формат | QoS | Retain
---------------------------------|------------------------------|--------|-----|-------
transport/<vid>/telemetry        | emulator -> broker -> proc.  | JSON   | 0   | ні
transport/<vid>/events           | emulator -> broker -> proc.  | JSON   | 1   | ні
transport/<vid>/status           | emulator/broker(LWT) -> ...  | string | 1   | ТАК
transport/stops/<sid>/arrivals   | processor -> broker -> mon.  | JSON   | 1   | ТАК


## 1) transport/<vid>/telemetry   (QoS 0, retain = false)
```bash
{
  "vehicle_id": "bus1",
  "timestamp": "2024-01-15T12:00:10Z",
  "lat": 50.448913,
  "lon": 30.463527,
  "speed_mps": 8.0,
  "speed_kmh": 28.8,
  "progress_m": 720.3,
  "state": "moving",
  "doors_open": false,
  "dwell_remaining_s": 0,
  "next_stop_id": "S2"
}
```

Поля:
  vehicle_id          string        ідентифікатор автобуса
  timestamp           ISO 8601 UTC  час формування повідомлення
  lat, lon            float         координати WGS84
  speed_mps           float         швидкість, м/с
  speed_kmh           float         швидкість, км/год
  progress_m          float         пройдена відстань уздовж маршруту, м
  state               enum          moving | stopped | layover
  doors_open          bool          true лише коли стоїть на зупинці
  dwell_remaining_s   int           скільки ще стоятиме (0 = рухається)
  next_stop_id        string|null   наступна зупинка за маршрутом

## 2) transport/<vid>/events   (QoS 1, retain = false)

```bash
{
  "vehicle_id": "bus1",
  "timestamp": "2024-01-15T12:01:00Z",
  "event": "arrived",
  "stop_id": "S2"
}
```
Поля:
  event     enum          arrived | departed | trip_started
  stop_id   string        для arrived/departed; відсутнє при trip_started

## 3) transport/<vid>/status   (QoS 1, retain = true)
Payload — звичайний рядок, НЕ JSON:

  online
  offline

"offline" публікує сам брокер через LWT (Last Will and Testament),
якщо емулятор некоректно відключився (краш, docker compose kill).
Налаштовується в emulator.py:
  client.will_set("transport/<vid>/status", "offline", qos=1, retain=True)

## 4) transport/stops/<sid>/arrivals   (QoS 1, retain = true)


Варіант A — автобус наближається (status = en_route):

{
  "stop_id": "S3",
  "stop_name": "Beresteiska",
  "vehicle_id": "bus2",
  "status": "en_route",
  "eta_utc": "2024-01-15T12:03:34Z",
  "eta_seconds": 214,
  "distance_m": 1712,
  "updated_at": "2024-01-15T12:00:00Z"
}

Варіант B — автобус уже на зупинці (status = arrived):

{
  "stop_id": "S3",
  "stop_name": "Beresteiska",
  "vehicle_id": "bus2",
  "status": "arrived",
  "eta_seconds": 0,
  "eta_utc": "2024-01-15T12:01:00Z",
  "updated_at": "2024-01-15T12:01:00Z"
}

Варіант C — жоден автобус не наближається (status = no_service):

{
  "stop_id": "S3",
  "stop_name": "Beresteiska",
  "status": "no_service",
  "updated_at": "2024-01-15T12:00:00Z"
}

Поля:
  status         enum          en_route | arrived | no_service
  vehicle_id     string        найближчий автобус (відсутній при no_service)
  eta_utc        ISO 8601 UTC  абсолютний час прибуття
  eta_seconds    int           скільки секунд до прибуття
  distance_m     int           відстань по маршруту (тільки при en_route)
  updated_at     ISO 8601 UTC  коли оновлено запис

## ОБҐРУНТУВАННЯ QoS / RETAIN

telemetry (QoS 0, retain=false):
  Дані швидкоплинні: наступне оновлення прийде через 1 с.
  Втрата пакета не впливає на ETA (наступний перерахує все).
  Мінімальний оверхед — це найчастіший топік (3 автобуси × 1/с = 3 msg/s).

events (QoS 1, retain=false):
  Події "прибув/відправився" — це факти для аудиту. Втрачати не можна.
  Дублікати допустимі: процесор їх не боїться (просто логує).

status (QoS 1, retain=true):
  Retain → новий клієнт одразу бачить поточний стан, не чекаючи
  нової публікації.
  LWT → якщо контейнер emulator впаде, брокер сам опублікує "offline"
  у цей топік із retain. Це і є "статус online/offline через Last Will".

stops/<sid>/arrivals (QoS 1, retain=true):
  Retain → "табло зупинки" (новий клієнт) одразу отримує актуальний ETA.
  Оновлюється щосекунди (при кожній телеметрії процесор перепубліковує
  всі 8 зупинок). Тому eta_seconds завжди "свіже".

## WILDCARD-ПІДПИСКИ (те, що використовує processor / monitor)

transport/+/telemetry          телеметрія усіх автобусів  (+ = один рівень)
transport/+/events             усі події всіх автобусів
transport/+/status             статус усіх автобусів
transport/stops/+/arrivals     arrivals усіх зупинок (підписаний monitor)

Примітка:
  Якби processor підписався на transport/# — отримав би ВСЕ, включно з
  власними публікаціями в transport/stops/.../arrivals. Це створило б
  цикл. Тому підписка точкова.

## ПОВНА ІЄРАРХІЯ (ДЕРЕВО)


transport/
├── bus1/
│   ├── telemetry   QoS 0, no retain
│   ├── events      QoS 1, no retain
│   └── status      QoS 1, retain  (online / offline через LWT)
├── bus2/
│   ├── telemetry
│   ├── events
│   └── status
├── bus3/
│   ├── telemetry
│   ├── events
│   └── status
└── stops/
    ├── S1/arrivals   QoS 1, retain
    ├── S2/arrivals
    ├── S3/arrivals
    ├── S4/arrivals
    ├── S5/arrivals
    ├── S6/arrivals
    ├── S7/arrivals
    └── S8/arrivals

## Декларація використання ШІ

Під час виконання роботи використовувався інструмент **DeepSeek**.

- **Мета використання:** отримання початкового каркасу проєкту, шаблонів конфігурацій Docker (`Dockerfile`, `docker-compose.yml`), базового прикладу роботи з `paho-mqtt`, чернетки формул (гаверсинус, ETA) та початкової структури `README.md`.
- **Текстовий запит (промпт):** запит на створення базового прикладу реалізації Варіанта 1 (міський автобусний маршрут) для MQTT: емулятор 3 автобусів, брокер Mosquitto, сервіс розрахунку ETA для зупинок, статус `online/offline` через LWT, структура топіків і приклад README.
- **Які фрагменти згенерованого контенту увійшли до роботи:** початкова структура каталогів, шаблони `Dockerfile` і `docker-compose.yml`, базовий каркас `emulator.py`, `processor.py` та `monitor.py`, чернетка Mermaid-діаграми та окремі розділи `README.md`.
- **Власне доопрацювання:** 
  - переписано та адаптовано значну частину коду емулятора й процесора під конкретний маршрут і власне бачення логіки;
  - виправлено помилку ініціалізації першої зупинки `S1` (умова `d >= self.progress` замість `d > self.progress`), щоб `bus1` коректно генерував подію прибуття на початкову зупинку;
  - усунено конфлікт портів `1883` зі старими контейнерами (`iot-mosquitto` тощо), перезібрано та перезапущено контейнери через `docker compose down/up`;
  - прибрано застарілий атрибут `version` із `docker-compose.yml`;
  - перевірено роботу Last Will and Testament через `docker compose kill emulator` та підтверджено появу трьох статусів `[STATUS] offline` у логах монітора;
  - вручну перевірено коректність розрахунку ETA за логами (зокрема врахування часу стоянок і відстані);
  - відредаговано Mermaid-діаграму та структуру `README.md` (уникнення конфліктів із Markdown-тегами, форматування таблиць і прикладів повідомлень);
  - протестовано повний цикл роботи системи локально в Docker.