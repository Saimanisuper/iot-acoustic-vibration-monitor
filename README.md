# IoT Acoustic & Vibration Alert System (Industry 4.0 — Option B)

An end-to-end industrial condition monitoring system built on the **NodeMCU (ESP8266 ESP-12E)** microcontroller. The system demonstrates a **dual-protocol IoT architecture** combining **MQTT** for low-latency bidirectional telemetry/control, **HTTP REST** for persistent cloud logging to **ThingSpeak**, and **Edge Autonomy** for deterministic local safety alerting.

---

## Table of Contents
1. [System Architecture Overview](#1-system-architecture-overview)
2. [Hardware Pinout & Circuit Wiring](#2-hardware-pinout--circuit-wiring)
3. [Dual-Protocol Justification & Technical Comparison](#3-dual-protocol-justification--technical-comparison)
4. [Edge Autonomy & Viva Defense Answers](#4-edge-autonomy--viva-defense-answers)
5. [Firmware Setup & Arduino IDE Guide](#5-firmware-setup--arduino-ide-guide)
6. [ThingSpeak Cloud Setup Guide](#6-thingspeak-cloud-setup-guide)
7. [Dashboard Operation & Live Telemetry](#7-dashboard-operation--live-telemetry)
8. [MQTT Packet Format & API Specification](#8-mqtt-packet-format--api-specification)
9. [Troubleshooting & Verification Matrix](#9-troubleshooting--verification-matrix)

---

## 1. System Architecture Overview

```mermaid
flowchart TD
    subgraph EDGE["Physical Machine Layer (Edge Hardware - NodeMCU ESP8266)"]
        A0["KY-038 Sound Sensor (A0 Analog)"] --> SENSE["50ms Non-Blocking Edge Loop"]
        D1["SW-420 Vibration Sensor (D1 Digital)"] --> SENSE
        SENSE --> LOGIC{"Fault Present?<br/>Sound > Threshold OR<br/>Vibration == HIGH"}
        LOGIC -- "YES" --> BUZZ["D2: Active Buzzer / Warning Actuator (HIGH)"]
        LOGIC -- "NO" --> SAFE["D2: Buzzer (LOW)"]
    end

    subgraph PROTOCOLS["Dual-Protocol Communication Channels"]
        EDGE -- "MQTT Pub (1,000ms)<br/>JSON Telemetry" --> BROKER["MQTT Broker<br/>(broker.hivemq.com:1883)"]
        EDGE -- "HTTP POST/GET (16,000ms)<br/>REST Rate-Limited" --> THINGSPEAK["ThingSpeak Cloud API<br/>(api.thingspeak.com)"]
        DASH["Live Web Dashboard<br/>(Tailwind + Chart.js)"] -- "MQTT Sub (Telemtry)<br/>MQTT Pub (Control)" --> BROKER
        BROKER -- "Bidirectional Control<br/>SILENCE / SET_THRESHOLD" --> EDGE
    end

    subgraph CLOUD["Storage & Visualization Tier"]
        THINGSPEAK --> TS_STORAGE[("ThingSpeak Historical Store<br/>Fields 1-4")]
        TS_STORAGE -. "HTTP REST GET Feeds" .-> DASH
    end
```

### Architectural Pillars:
1. **Real-Time Edge Autonomy (50ms Cycle / 20 Hz):**
   Sensor sampling, threshold evaluation, and buzzer triggering execute locally on the ESP8266 core without waiting for network I/O.
2. **Sub-Second Telemetry & Control (1,000ms Cycle / 1 Hz):**
   Full-duplex MQTT over TCP delivers real-time updates and sub-second control commands (`SILENCE`, `SET_THRESHOLD`, `TEST_ALARM`).
3. **Persistent Cloud Archiving (16,000ms Cycle):**
   HTTP client pushes historical condition data to ThingSpeak while respecting the free-tier 15-second rate limit.

---

## 2. Hardware Pinout & Circuit Wiring

### Hardware Requirements:
- **NodeMCU v3 / Amica** (ESP8266 ESP-12E Module)
- **KY-038 Microphone / Sound Sensor Module**
- **SW-420 Normally Closed Vibration Sensor Module**
- **5V Active Buzzer** (or LED with 220Ω current-limiting resistor)
- **Breadboard and jumper wires**

### Pinout Connection Table:
| Component | Sensor Pin | NodeMCU Pin | ESP8266 GPIO | Description / Mode |
| :--- | :--- | :--- | :--- | :--- |
| **SW-420 Vibration** | `VCC` | `3V3` | - | 3.3V Power Supply |
| | `GND` | `GND` | - | Ground Reference |
| | `DO` (Digital Out) | `D1` | `GPIO 5` | Input (`HIGH` when vibration triggered) |
| **KY-038 Sound** | `+` / `VCC` | `3V3` | - | 3.3V Power Supply |
| | `G` / `GND` | `GND` | - | Ground Reference |
| | `A0` (Analog Out) | `A0` | `ADC0` | 10-bit Analog Input (`0–1023`) |
| **Active Buzzer** | `+` (Long leg) | `D2` | `GPIO 4` | Output (`HIGH` = Buzz, `LOW` = Silent) |
| | `-` (Short leg) | `GND` | - | Ground Reference |

> **Calibration Note on KY-038 & SW-420:**
> - Turn the onboard blue potentiometer on the **KY-038** so ambient silence outputs an analog baseline between `100–300`. This leaves sufficient headroom for acoustic spike detection (default threshold: `600`).
> - The **SW-420** onboard comparator LED should remain unlit under static conditions and blink only upon mechanical shock or vibration.

---

## 3. Dual-Protocol Justification & Technical Comparison

The system pairs **MQTT** and **HTTP** to exploit the complementary strengths of each protocol for specific industrial functions:

```
+---------------------------------------------------------------------------------------+
|                               INDUSTRIAL DUAL PROTOCOL                                |
+-------------------------------------------+-------------------------------------------+
|                   MQTT                    |                   HTTP                    |
|   Low-Latency Telemetry & Remote Control  |       Periodic Cloud Time-Series Store    |
+-------------------------------------------+-------------------------------------------+
| * Transport: Persistent TCP Session       | * Transport: Ephemeral Request/Response   |
| * Message Header: 2 Bytes (Fixed)         | * Message Header: 200–800 Bytes (Headers) |
| * Architecture: Publish / Subscribe       | * Architecture: Client / Server REST      |
| * Bidirectional Push: Native & Instant    | * Bidirectional Push: None (Requires Poll)|
| * Typical Latency: 20ms - 150ms           | * Typical Latency: 400ms - 2,500ms        |
| * Network Footprint: Ultralight           | * Network Footprint: Heavy Handshakes     |
| * Target: Operator Dashboard              | * Target: ThingSpeak Time-Series DB       |
+-------------------------------------------+-------------------------------------------+
```

### Comprehensive Technical Evaluation:

| Metric | MQTT (Telemetry & Control) | HTTP REST (ThingSpeak Cloud Logging) |
| :--- | :--- | :--- |
| **Architectural Model** | Publish / Subscribe via central broker | Client-Initiated Request / Server Response |
| **Header Overhead** | Fixed **2 bytes** header per packet | **200 to 800+ bytes** (HTTP request/response headers) |
| **Connection Lifecycle** | **Single persistent TCP handshake** reused continuously | **New TCP handshake & TLS/SSL setup** per request |
| **Bidirectional Ability** | **Native server push**: broker dispatches commands to node instantly | **Unidirectional**: Server cannot push to node without continuous polling |
| **Network Latency** | Sub-second (**10ms – 100ms**) | High latency (**500ms – 2,500ms**) |
| **ESP8266 Memory Impact** | Minimal (~2 KB heap for PubSubClient) | High (~8–15 KB heap allocation during connection teardown) |
| **Role in This Project** | Transmits 1-second live telemetry packets and receives instant `SILENCE` and `SET_THRESHOLD` commands | Archives data every 16 seconds to ThingSpeak cloud for long-term historical analysis |

---

## 4. Edge Autonomy & Viva Defense Answers

### Core Viva Question:
> *"Why must the local buzzer/LED alerting execute autonomously on the NodeMCU independent of Wi-Fi, MQTT broker, or dashboard connectivity, while cloud logging is delay-tolerant?"*

### Comprehensive Direct Answer:
1. **Deterministic Latency vs. Network Nondeterminism:**
   - Industrial safety responses must satisfy hard real-time requirements (typically `< 50ms`).
   - If emergency alerting depended on an external MQTT broker or cloud API, response times would be subject to Wi-Fi jitter, router queue congestion, DNS resolution delays, and packet loss. Under packet drops, alert latency could spike to several seconds or fail entirely.
   - By running a **50ms local safety loop directly on the ESP8266 bare-metal firmware**, the buzzer activates within **50 milliseconds of physical sensor actuation**, regardless of external network state.

2. **Zero-Trust Network Dependency (Fail-Safe Industrial Principle):**
   - In factory environments, physical vibrations or machine anomalies often coincide with power surges, electromagnetic interference (EMI), or network equipment power cuts.
   - If an edge device loses its Wi-Fi handshake, an autonomous system **continues protecting operators and equipment**. An IoT device that requires an internet connection to sound an alarm is a critical point of failure.

3. **Separation of Operational Criticality:**
   - **Local Alerting is Life/Equipment-Critical:** Immediate intervention prevents motor burnout, bearing seizure, or acoustic safety violations.
   - **Cloud Logging is Delay-Tolerant:** ThingSpeak logs are used for post-incident diagnostics, predictive maintenance modeling, and trend analysis. A missing 16-second data point will not cause equipment damage.

```mermaid
stateDiagram-v2
    [*] --> EdgeBoot
    EdgeBoot --> NormalMonitoring: Pins Initialized (Buzzer LOW)
    
    state NormalMonitoring {
        [*] --> CheckSensors
        CheckSensors --> CheckSensors: Read A0 & D1 every 50ms
    }

    NormalMonitoring --> FaultTriggered: Sound > Threshold OR Vibration == HIGH
    
    state FaultTriggered {
        [*] --> BuzzerActive: alertLatched = TRUE (Buzzer HIGH)
        BuzzerActive --> SilencedMode: MQTT Command "SILENCE"
        SilencedMode --> BuzzerActive: New Discrete Fault Detected
    }

    FaultTriggered --> NormalMonitoring: Conditions Normalize (Sound < Thresh & Vib LOW)
```

---

## 5. Firmware Setup & Arduino IDE Guide

### 1. Required Libraries
Install the following libraries using the **Arduino IDE Library Manager** (`Sketch` -> `Include Library` -> `Manage Libraries...`):
1. **PubSubClient** by *Nick O'Leary* (v2.8.0 or newer)
2. **ArduinoJson** by *Benoît Blanchon* (v6.21.x or v7.x supported)
3. **ESP8266WiFi** and **ESP8266HTTPClient** (built into the ESP8266 Arduino Core)

### 2. Board Configuration in Arduino IDE
1. Go to `File` -> `Preferences` and add this URL to **Additional Boards Manager URLs**:
   ```
   http://arduino.esp8266.com/stable/package_esp8266com_index.json
   ```
2. Open `Tools` -> `Board` -> `Boards Manager...`, search for `esp8266`, and install the latest version.
3. Select the board profile:
   - **Board:** `NodeMCU 1.0 (ESP-12E Module)`
   - **Upload Speed:** `115200` (or `921600` for faster flashing)
   - **CPU Frequency:** `80 MHz` (or `160 MHz`)
   - **Flash Size:** `4MB (FS:2MB OTA:~1019KB)`
   - **Port:** Select the active COM port (e.g., `COM3` on Windows)

### 3. Firmware Configuration
Open `firmware/acoustic_vibration_monitor.ino` and update the top configuration section:
```cpp
const char* WIFI_SSID         = "Your_2.4GHz_WiFi_SSID";
const char* WIFI_PASSWORD     = "Your_WiFi_Password";
const char* MQTT_BROKER       = "broker.hivemq.com";
const uint16_t MQTT_PORT      = 1883;
const char* MQTT_TOPIC_PREFIX = "nhce/ind4/optionb/node01";   // Use a unique name
const char* THINGSPEAK_API_KEY= "YOUR_WRITE_API_KEY";        // 16-char ThingSpeak Key
```
Click **Upload** to compile and flash the firmware.

---

## 6. ThingSpeak Cloud Setup Guide

1. Create a free account at [thingspeak.com](https://thingspeak.com).
2. Click **Channels** -> **My Channels** -> **New Channel**.
3. Configure the channel fields:
   - **Name:** `Industrial Acoustic & Vibration Monitor`
   - **Field 1:** `Sound Level (ADC)`
   - **Field 2:** `Vibration State (0/1)`
   - **Field 3:** `Alert Latched (0/1)`
   - **Field 4:** `Sound Threshold`
4. Save the channel.
5. Navigate to the **API Keys** tab:
   - Copy the **Write API Key** and paste it into `THINGSPEAK_API_KEY` in `acoustic_vibration_monitor.ino`.
   - Copy the **Channel ID** and paste it into the dashboard connection bar.

---

## 7. Dashboard Operation & Live Telemetry

The dashboard is located at `dashboard/index.html`. It has **zero build steps** and runs directly in any modern browser.

### Features:
1. **Connection Bar:** Configure the MQTT WebSocket URL (`wss://broker.hivemq.com:8884/mqtt`), Topic Prefix, and ThingSpeak Channel ID. Includes a live connection status badge.
2. **KPI Gauges:**
   - **Acoustic Noise Level:** Live `0–1023` ADC readout with a color-coded threshold progress bar.
   - **Vibration Event Card:** Displays `NORMAL` or pulses red with `VIBRATION DETECTED`.
   - **Uptime & Packet Counter:** Displays telemetry throughput and device runtime.
   - **Actuator Status:** Tracks `IDLE`, `BUZZING`, or `SILENCED` states.
3. **High-Priority Alarm Banner:** Pulses red during active alarms, displays the trigger cause, and features a one-click **Silence** button.
4. **Live Trend Chart (Chart.js):** Displays a rolling real-time plot of acoustic readings against the configured threshold.
5. **Bidirectional Control Console:**
   - **Update Threshold:** Adjust the slider or type a value (`0–1023`) to update the node's threshold over MQTT.
   - **Silence Alarm:** Sends a command to clear the buzzer on the NodeMCU.
   - **1-Second Actuator Test:** Verifies physical wiring on `GPIO 4`.
6. **Persistent Incident Log & ThingSpeak Cloud Tab:**
   - Logs timestamp, trigger source, and sensor values in `localStorage`.
   - Export logs to CSV with one click.
   - View recent cloud records directly through the ThingSpeak tab.

---

## 8. MQTT Packet Format & API Specification

### 1. Telemetry Topic: `<prefix>/telemetry`
- **Direction:** NodeMCU -> Dashboard
- **Interval:** 1,000ms
- **Payload Schema:**
  ```json
  {
    "sound": 482,
    "vibration": 0,
    "threshold": 600,
    "alertActive": false,
    "silenced": false,
    "uptimeSec": 128,
    "vibEnabled": true
  }
  ```

### 2. Control Topic: `<prefix>/control`
- **Direction:** Dashboard -> NodeMCU
- **Supported Commands:**

#### Command A: Silence / Reset Latched Alarm
```json
{
  "command": "SILENCE"
}
```

#### Command B: Set Dynamic Acoustic Threshold
```json
{
  "command": "SET_THRESHOLD",
  "value": 750
}
```

#### Command C: Actuator Self-Test (1-Second Buzz)
```json
{
  "command": "TEST_ALARM"
}
```

#### Command D: Toggle Vibration Sensor Trigger
```json
{
  "command": "SET_VIBRATION_TRIGGER",
  "enabled": true
}
```

### 3. Status Topic (LWT): `<prefix>/status`
- **Retained Status:** `"online"` when running; `"offline"` pushed via broker Last Will and Testament if the node disconnects abruptly.

---

## 9. Troubleshooting & Verification Matrix

| Symptom | Probable Cause | Verification & Solution |
| :--- | :--- | :--- |
| **Node serial outputs `...` continuously** | Wi-Fi failed to connect | Ensure network is 2.4 GHz (ESP8266 does not support 5 GHz). Check SSID and password. Edge safety loop continues running offline. |
| **Dashboard shows `OFFLINE`** | WebSocket port mismatch | Standard MQTT uses port `1883` (TCP). Browser WebSockets require `wss://broker.hivemq.com:8884/mqtt`. |
| **Buzzer stays on continuously** | Inverted threshold or sensitivity too high | Check ambient noise in Serial Monitor. Increase threshold using the dashboard or adjust the potentiometer on KY-038. |
| **Vibration always triggers** | SW-420 sensitivity potentiometer loose | Rotate the brass screw counter-clockwise until the indicator LED turns off at rest. |
| **ThingSpeak responds with `-210` or `0`** | Rate limit violation (<15s) | Firmware enforces a 16,000ms interval. Verify `THINGSPEAK_API_KEY` matches your channel's **Write API Key**. |
| **MQTT payloads drop when sending commands** | JSON buffer overflow | Firmware allocates a 256-byte static buffer for ArduinoJson, which is sized for all supported commands. |
