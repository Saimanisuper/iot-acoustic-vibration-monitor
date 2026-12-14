# Industrial Acoustic & Vibration Condition Monitoring System

A production-ready IoT condition monitoring system built for **NodeMCU v2 (ESP8266 ESP-12E)** using **PlatformIO**. The system combines deterministic **20 Hz local edge-safety latching** (independent of Wi-Fi/MQTT), **1 Hz real-time MQTT telemetry & bidirectional control** over WebSockets, and **16-second historical HTTP REST logging** to **ThingSpeak**.

---

## 1. Repository Structure

```text
iot-condition-monitor/
├── platformio.ini          # PlatformIO build & pinned library configuration
├── include/
│   └── config.h            # Wi-Fi, MQTT topics, ThingSpeak API key & timing constants
├── src/
│   └── main.cpp            # Non-blocking ESP8266 C++ edge & dual-protocol firmware
├── dashboard/
│   └── index.html          # Standalone real-time MQTT over WSS + ThingSpeak history UI
└── README.md               # Setup, wiring table, calibration guide & architecture
```

---

## 2. System Architecture Overview

```mermaid
flowchart TD
    subgraph EDGE["Edge Layer: NodeMCU ESP-12E (50 ms / 20 Hz Non-Blocking Loop)"]
        SW420["SW-420 Vibration (D1 / GPIO 5)"] --> EVAL["Edge Safety Evaluator"]
        LM393["LM393 Sound Module (D5 / GPIO 14)"] --> EVAL
        EVAL -- "vibAlertEnabled && D1==HIGH\nOR soundAlertEnabled && D5==HIGH" --> LATCH["Latch Alert (alertLatched = true)"]
        LATCH --> LED["D4 / GPIO 2 Blue LED (Active-LOW: LOW = ON)"]
        LATCH --> BUZ["D2 / GPIO 4 Optional 5V Buzzer (Active-HIGH)"]
    end

    subgraph NET["Dual-Protocol Cloud & Control Layer"]
        EDGE -- "MQTT Pub every 1,000 ms\niot/acoustic-vibration/node01/telemetry" --> BROKER["HiveMQ Broker (TCP 1883 / WSS 8884)"]
        BROKER -- "MQTT Sub\niot/acoustic-vibration/node01/control" --> EDGE
        EDGE -- "HTTP GET every 16,000 ms\nfield1, field2, field3" --> TS["ThingSpeak REST API"]
    end

    subgraph UI["Operator Dashboard (dashboard/index.html)"]
        DASH["Browser Single-Page UI (mqtt.js WSS)"] <--> BROKER
        TS -. "Embedded Field 1-3 Trend Charts" .-> DASH
    end
```

### Key Architectural Behaviors
1. **Deterministic Edge-Safety Latching (20 Hz):**
   Sensors on `D1` and `D5` are polled every `50 ms` using non-blocking `millis()` timers. If an enabled sensor reads `HIGH`, `alertLatched` locks to `true` and drives `D4` `LOW` (blue LED ON) and `D2` `HIGH` (optional buzzer ON). This safety loop operates identically even when Wi-Fi or MQTT is offline.
2. **Latched Reset Semantics:**
   Once triggered, the alarm remains latched until an operator sends `{"command": "SILENCE"}` over MQTT or resets the board.
3. **Dual-Mode Telemetry:**
   - **MQTT (`1,000 ms`):** Persistent TCP connection to `broker.hivemq.com:1883` for low-latency telemetry and instant remote `SILENCE`, `SET_CONFIG`, and `TEST_ALARM` commands.
   - **HTTP REST (`16,000 ms`):** Periodic `GET` requests to `api.thingspeak.com/update` respecting ThingSpeak's 15-second free-tier rate limit.

---

## 3. Hardware Pinout & Wiring Table (Immutable)

| Module / Component | Module Pin | NodeMCU Pin | ESP8266 GPIO | Electrical / Logic Behavior |
| :--- | :--- | :--- | :--- | :--- |
| **SW-420 Vibration Sensor** | `VCC` | `3V3` | — | 3.3V power |
| | `GND` | `GND` | — | Ground reference |
| | `DO` | `D1` | `GPIO 5` | Digital `INPUT` (`HIGH` = vibration triggered) |
| **3-Pin LM393 Sound Module** | `VCC` | `3V3` | — | 3.3V power |
| | `GND` | `GND` | — | Ground reference |
| | `OUT` | `D5` | `GPIO 14` | Digital `INPUT` (`HIGH` = sound threshold exceeded) |
| **Onboard Alarm LED** | *(Onboard)* | `D4` (`LED_BUILTIN`) | `GPIO 2` | Digital `OUTPUT`, **Active-LOW** (`LOW` = ON, `HIGH` = OFF) |
| **5V Active Buzzer *(Optional)*** | `+` | `D2` | `GPIO 4` | Digital `OUTPUT`, **Active-HIGH** (mirrors `D4` when `ENABLE_EXTERNAL_BUZZER = true`) |
| | `-` | `GND` | — | Ground reference |

---

## 4. Sensor Potentiometer Calibration Guide

Both digital comparator modules (SW-420 and LM393) use an onboard blue trimmer potentiometer to set their trigger threshold. Calibrate both modules after powering the NodeMCU:

1. **SW-420 Vibration Sensor Calibration:**
   - Place the sensor module flat on a stable surface at rest.
   - Observe the onboard **DO / Trigger LED** (separate from the Power LED).
   - Using a small Phillips screwdriver, turn the potentiometer **counter-clockwise** slowly until the secondary trigger LED turns **OFF** completely at rest.
   - Tap the surface lightly; the trigger LED should flash **ON** briefly and `D1` will register `HIGH`.

2. **3-Pin LM393 Sound Module Calibration:**
   - Place the sensor in normal ambient room noise.
   - Observe the secondary **OUT / Trigger LED** on the LM393 PCB.
   - Turn the potentiometer **counter-clockwise** until the secondary trigger LED just turns **OFF** under ambient sound.
   - Clap or speak loudly near the electret microphone capsule; the trigger LED should illuminate and `D5` will pulse `HIGH`.

> **Tip:** If either sensor stays permanently `TRIGGERED` in the dashboard, its potentiometer is turned too far clockwise (over-sensitive). Turn it counter-clockwise a quarter turn at a time until the dashboard reads `NORMAL` at rest.

---

## 5. Flashing & Running via VS Code + PlatformIO

### Step 1: Configure Credentials (`include/config.h`)
Open [`include/config.h`](include/config.h) and replace the placeholder strings:
```cpp
constexpr char WIFI_SSID[]          = "YOUR_2_4GHZ_WIFI_SSID";
constexpr char WIFI_PASSWORD[]      = "YOUR_WIFI_PASSWORD";
constexpr char THINGSPEAK_API_KEY[] = "YOUR_THINGSPEAK_WRITE_API_KEY";
```
*(Note: ESP8266 supports **2.4 GHz Wi-Fi only**; 5 GHz SSIDs are not visible to the module.)*

### Step 2: Configure ThingSpeak Channel (Optional Cloud History)
1. Sign in to [ThingSpeak](https://thingspeak.com) and create a **New Channel**.
2. Enable **3 Fields**:
   - **Field 1:** `Sound State (0/1)`
   - **Field 2:** `Vibration State (0/1)`
   - **Field 3:** `Latched Alarm (0/1)`
3. Copy the **Write API Key** from the channel's **API Keys** tab into `THINGSPEAK_API_KEY` in `include/config.h`.

### Step 3: Build, Upload & Monitor with PlatformIO
Open the `iot-condition-monitor` folder in **VS Code** (with the PlatformIO IDE extension installed) or run from the PlatformIO terminal:

```bash
# 1. Build firmware and install pinned dependencies (PubSubClient, ArduinoJson)
pio run

# 2. Flash firmware to NodeMCU over USB
pio run --target upload

# 3. Open 115200 baud serial monitor
pio device monitor
```

On boot, the NodeMCU attempts Wi-Fi for up to **8 seconds**. If Wi-Fi is unavailable, it immediately prints `Entering Offline Edge Safety Mode` and continues polling sensors every `50 ms` while retrying Wi-Fi/MQTT every `5,000 ms`.

---

## 6. Using the Web Dashboard (`dashboard/index.html`)

1. Double-click [`dashboard/index.html`](dashboard/index.html) (opens via `file://` or any local web server—no build step required).
2. Confirm the top-right status pill transitions from `CONNECTING` to **`MQTT LIVE`** via `wss://broker.hivemq.com:8884/mqtt`.
3. Verify live telemetry updates every second:
   - **System Status Banner:** Green (`SYSTEM NOMINAL`) or pulsing crimson (`ALARM LATCHED — ANOMALY DETECTED`).
   - **Sensor Cards (`D5` & `D1`):** Live `NORMAL` / `TRIGGERED` indicators and runtime enable/disable switches.
   - **Remote Override Card:** Displays `uptimeSec`, Wi-Fi `rssi`, **Silence Latched Alarm**, and **Test Remote Alarm** buttons.
   - **Heartbeat Warning:** Displays an alert banner if no telemetry arrives for `> 4 seconds`.
   - **ThingSpeak Charts:** Enter your ThingSpeak Channel ID and click **Load Cloud Charts** to embed live Field 1–3 trend graphs.

---

## 7. MQTT Payload & Control Command Reference

### Telemetry Topic: `iot/acoustic-vibration/node01/telemetry` (NodeMCU → Dashboard, 1 Hz)
```json
{
  "sound": 0,
  "vibration": 1,
  "soundEnabled": true,
  "vibEnabled": true,
  "alertActive": true,
  "rssi": -58,
  "uptimeSec": 142
}
```

### Control Topic: `iot/acoustic-vibration/node01/control` (Dashboard → NodeMCU)
| Command | JSON Payload | Action on ESP8266 |
| :--- | :--- | :--- |
| **Silence Alarm** | `{"command": "SILENCE"}` | Clears `alertLatched = false` and sets `D4` `HIGH` (`D2` `LOW`) |
| **Update Sensor Rules** | `{"command": "SET_CONFIG", "soundEnabled": true, "vibEnabled": false}` | Enables/disables sensor triggers dynamically at runtime |
| **Test Alarm** | `{"command": "TEST_ALARM"}` | Latches `alertLatched = true` and turns ON `D4` (`LOW`) / `D2` (`HIGH`) |
