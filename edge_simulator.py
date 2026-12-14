#!/usr/bin/env python3
"""
Edge Node Simulator for ConditionGuard 4.0 (Industry 4.0 - Option B)
Simulates the ESP8266 NodeMCU firmware over MQTT (broker.hivemq.com:1883)
and ThingSpeak HTTP REST API (16-second interval), matching dashboard/index.html.

Run with:
    uv run --with paho-mqtt --with requests edge_simulator.py
"""

from __future__ import annotations

import json
import math
import os
import random
import signal
import socket
import sys
import threading
import time
from typing import Any

import paho.mqtt.client as mqtt
import requests

# =============================================================================
# CONFIGURATION (Matches dashboard/index.html & NodeMCU firmware)
# =============================================================================
MQTT_BROKER = "broker.hivemq.com"
MQTT_PORT = 1883
MQTT_WSS_PORT = 8884
MQTT_WSS_PATH = "/mqtt"
TOPIC_PREFIX = "nhce/ind4/optionb/node01"
TOPIC_TELEMETRY = f"{TOPIC_PREFIX}/telemetry"
TOPIC_CONTROL = f"{TOPIC_PREFIX}/control"
TOPIC_STATUS = f"{TOPIC_PREFIX}/status"

THINGSPEAK_URL = "https://api.thingspeak.com/update"
THINGSPEAK_KEY = os.environ.get("THINGSPEAK_KEY", "YOUR_THINGSPEAK_WRITE_API_KEY")

SAFETY_LOOP_INTERVAL_S = 0.05   # 20 Hz local edge safety evaluation
TELEMETRY_INTERVAL_S = 1.0      # 1 Hz MQTT telemetry publishing
THINGSPEAK_INTERVAL_S = 16.0    # 16s HTTP logging (respects 15s free-tier limit)
TEST_ALARM_DURATION_S = 1.0     # 1-second actuator test cycle


# =============================================================================
# THREAD-SAFE SIMULATOR STATE
# =============================================================================
class EdgeNodeState:
    """Holds simulated sensor values, thresholds, and safety latch flags."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.start_time = time.monotonic()

        # Configurable runtime parameters
        self.threshold: int = 600
        self.vib_enabled: bool = True

        # Safety & actuator flags
        self.alert_active: bool = False
        self.silenced: bool = False
        self.test_alarm_until: float = 0.0

        # Current sensor readings
        self.sound: int = 280
        self.vibration: int = 0

        # Synthetic wave / fault event scheduling
        self._next_sound_spike_at = time.monotonic() + 8.0
        self._sound_spike_until = 0.0
        self._next_vib_event_at = time.monotonic() + 15.0
        self._vib_event_until = 0.0

    def step_sensors(self, now: float) -> None:
        """Advance synthetic acoustic (0-1023) & vibration (0/1) signals."""
        with self.lock:
            # Smooth baseline ambient sound + slight random jitter
            baseline = 270 + int(45 * math.sin(now * 0.7)) + random.randint(-18, 22)

            # Periodic acoustic spike above typical threshold
            if now >= self._next_sound_spike_at:
                self._sound_spike_until = now + random.uniform(2.5, 4.0)
                self._next_sound_spike_at = now + random.uniform(14.0, 22.0)

            if now < self._sound_spike_until:
                self.sound = max(0, min(1023, random.randint(680, 920)))
            else:
                self.sound = max(0, min(1023, baseline))

            # Periodic SW-420 vibration event
            if now >= self._next_vib_event_at:
                self._vib_event_until = now + random.uniform(2.0, 3.5)
                self._next_vib_event_at = now + random.uniform(20.0, 30.0)

            self.vibration = 1 if now < self._vib_event_until else 0

    def evaluate_safety_loop(self, now: float) -> None:
        """Run local 50ms edge safety logic independent of network."""
        with self.lock:
            test_running = now < self.test_alarm_until
            sound_exceeded = self.sound > self.threshold
            vib_triggered = self.vib_enabled and (self.vibration == 1)
            fault_present = sound_exceeded or vib_triggered

            if test_running:
                self.alert_active = True
                return

            if fault_present:
                if not self.silenced:
                    self.alert_active = True
                else:
                    # Keep alert suppressed while silenced for this fault cycle
                    self.alert_active = False
            else:
                # Conditions normalized -> clear latch & silence override
                self.alert_active = False
                self.silenced = False

    def snapshot_telemetry(self) -> dict[str, Any]:
        """Return exact JSON telemetry schema expected by dashboard/index.html."""
        with self.lock:
            uptime_sec = int(time.monotonic() - self.start_time)
            return {
                "sound": self.sound,
                "vibration": self.vibration,
                "threshold": self.threshold,
                "alertActive": self.alert_active,
                "silenced": self.silenced,
                "uptimeSec": uptime_sec,
                "vibEnabled": self.vib_enabled,
            }

    def snapshot_thingspeak(self) -> dict[str, int]:
        """Return current values for ThingSpeak HTTP logging."""
        with self.lock:
            return {
                "field1": self.sound,
                "field2": self.vibration,
                "field3": 1 if self.alert_active else 0,
                "field4": self.threshold,
            }


# =============================================================================
# MQTT CLIENT & CONTROL HANDLER
# =============================================================================
def create_mqtt_client(client_id: str, use_websockets: bool = False) -> mqtt.Client:
    """Create a paho-mqtt client compatible with both v2.x and v1.x."""
    transport = "websockets" if use_websockets else "tcp"
    if hasattr(mqtt, "CallbackAPIVersion"):
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            transport=transport,
        )
    else:
        client = mqtt.Client(client_id=client_id, transport=transport)

    if use_websockets:
        client.ws_set_options(path=MQTT_WSS_PATH)
        client.tls_set()
    return client


def is_tcp_port_reachable(host: str, port: int, timeout: float = 4.0) -> bool:
    """Quickly test whether outbound TCP port (e.g. 1883) is allowed."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def publish_telemetry(client: mqtt.Client, state: EdgeNodeState, prefix: str = "[MQTT TX]") -> None:
    payload = state.snapshot_telemetry()
    json_str = json.dumps(payload)
    info = client.publish(TOPIC_TELEMETRY, json_str, qos=0)
    if info.rc == mqtt.MQTT_ERR_SUCCESS:
        actuator = (
            "BUZZING"
            if (payload["alertActive"] and not payload["silenced"])
            else ("SILENCED" if payload["silenced"] else "IDLE")
        )
        print(
            f"{prefix} sound={payload['sound']:4d}/{payload['threshold']:4d} | "
            f"vib={payload['vibration']} (en={payload['vibEnabled']}) | "
            f"alert={payload['alertActive']} | act={actuator} | up={payload['uptimeSec']}s",
            flush=True,
        )
    else:
        print(f"[MQTT] Telemetry publish failed (rc={info.rc})", flush=True)


def handle_control_command(client: mqtt.Client, state: EdgeNodeState, raw_payload: str) -> None:
    """Parse and apply bidirectional JSON commands from dashboard/index.html."""
    try:
        data = json.loads(raw_payload)
    except json.JSONDecodeError as exc:
        print(f"[CONTROL] Malformed JSON ignored ({exc}): {raw_payload}", flush=True)
        return

    if not isinstance(data, dict) or not isinstance(data.get("command"), str):
        print(f"[CONTROL] Invalid packet (missing 'command' string): {raw_payload}", flush=True)
        return

    cmd = data["command"]
    now = time.monotonic()

    if cmd == "SILENCE":
        with state.lock:
            state.alert_active = False
            state.silenced = True
            state.test_alarm_until = 0.0
        print("[CONTROL] SILENCE applied -> alertActive=False, silenced=True, buzzer OFF", flush=True)
        publish_telemetry(client, state, prefix="[MQTT TX ACK]")

    elif cmd == "SET_THRESHOLD":
        if "value" not in data:
            print("[CONTROL] SET_THRESHOLD rejected: missing 'value' field", flush=True)
            return
        try:
            new_threshold = max(0, min(1023, int(data["value"])))
        except (TypeError, ValueError):
            print(f"[CONTROL] SET_THRESHOLD rejected: invalid value {data['value']!r}", flush=True)
            return

        with state.lock:
            state.threshold = new_threshold
        state.evaluate_safety_loop(now)
        print(f"[CONTROL] SET_THRESHOLD applied -> threshold={new_threshold}", flush=True)
        publish_telemetry(client, state, prefix="[MQTT TX ACK]")

    elif cmd == "SET_VIBRATION_TRIGGER":
        if "enabled" not in data or not isinstance(data["enabled"], bool):
            print(f"[CONTROL] SET_VIBRATION_TRIGGER rejected: invalid 'enabled' in {raw_payload}", flush=True)
            return
        with state.lock:
            state.vib_enabled = data["enabled"]
        state.evaluate_safety_loop(now)
        print(f"[CONTROL] SET_VIBRATION_TRIGGER applied -> vibEnabled={data['enabled']}", flush=True)
        publish_telemetry(client, state, prefix="[MQTT TX ACK]")

    elif cmd == "TEST_ALARM":
        with state.lock:
            state.test_alarm_until = now + TEST_ALARM_DURATION_S
            state.alert_active = True
            state.silenced = False
        print("[CONTROL] TEST_ALARM applied -> 1-second actuator buzz active (alertActive=True)", flush=True)
        publish_telemetry(client, state, prefix="[MQTT TX ACK]")

    elif cmd == "SET_CONFIG":
        updated = False
        with state.lock:
            if isinstance(data.get("vibEnabled"), bool):
                state.vib_enabled = data["vibEnabled"]
                updated = True
        if updated:
            state.evaluate_safety_loop(now)
            print(f"[CONTROL] SET_CONFIG applied -> vibEnabled={state.vib_enabled}", flush=True)
            publish_telemetry(client, state, prefix="[MQTT TX ACK]")

    else:
        print(f"[CONTROL] Unknown command ignored: {cmd!r}", flush=True)


# =============================================================================
# THINGSPEAK PERIODIC HTTP LOGGER (16s INTERVAL)
# =============================================================================
def dispatch_thingspeak_async(state: EdgeNodeState) -> None:
    """Send ThingSpeak HTTP GET in a background thread so 1 Hz MQTT never stalls."""
    if not THINGSPEAK_KEY or THINGSPEAK_KEY == "YOUR_THINGSPEAK_WRITE_API_KEY":
        return

    fields = state.snapshot_thingspeak()

    def _worker() -> None:
        params = {"api_key": THINGSPEAK_KEY, **fields}
        try:
            resp = requests.get(THINGSPEAK_URL, params=params, timeout=5.0)
            print(
                f"[THINGSPEAK] HTTP {resp.status_code} | Entry ID: {resp.text.strip()} | "
                f"f1(sound)={fields['field1']}, f2(vib)={fields['field2']}, f3(alert)={fields['field3']}",
                flush=True,
            )
        except requests.RequestException as exc:
            print(f"[THINGSPEAK] HTTP request failed: {exc}", flush=True)

    threading.Thread(target=_worker, daemon=True).start()


# =============================================================================
# MAIN EXECUTION LOOP
# =============================================================================
def main() -> None:
    state = EdgeNodeState()
    stop_event = threading.Event()
    connected_flag = threading.Event()

    client_id = f"sim-optionb-{random.randint(10000, 99999)}"
    print("=================================================================")
    print(" ConditionGuard 4.0 — Edge Node Simulator (Industry 4.0 Option B)")
    print("=================================================================")
    print(f" Broker:     {MQTT_BROKER}")
    print(f" Telemetry:  {TOPIC_TELEMETRY} (1.0 Hz)")
    print(f" Control:    {TOPIC_CONTROL}")
    print(f" ThingSpeak: {THINGSPEAK_URL} (every {int(THINGSPEAK_INTERVAL_S)}s)")
    print("=================================================================", flush=True)

    print(f"[MQTT] Checking TCP {MQTT_BROKER}:{MQTT_PORT}...", flush=True)
    if is_tcp_port_reachable(MQTT_BROKER, MQTT_PORT, timeout=4.0):
        use_ws = False
        target_port = MQTT_PORT
        print(f"[MQTT] TCP port {MQTT_PORT} reachable. Connecting...", flush=True)
    else:
        use_ws = True
        target_port = MQTT_WSS_PORT
        print(
            f"[MQTT] TCP port {MQTT_PORT} blocked/unreachable. "
            f"Falling back to Secure WebSockets (wss://{MQTT_BROKER}:{MQTT_WSS_PORT}{MQTT_WSS_PATH})...",
            flush=True,
        )

    client = create_mqtt_client(client_id, use_websockets=use_ws)
    client.will_set(TOPIC_STATUS, payload="offline", qos=0, retain=True)

    def on_connect(cl: mqtt.Client, _userdata: Any, _flags: Any, reason_code: Any, _props: Any = None) -> None:
        rc_val = getattr(reason_code, "value", reason_code)
        if rc_val == 0:
            connected_flag.set()
            mode = f"WSS:{target_port}" if use_ws else f"TCP:{target_port}"
            print(f"[MQTT] Connected ({mode}) to {MQTT_BROKER} as {client_id}", flush=True)
            cl.publish(TOPIC_STATUS, payload="online", qos=0, retain=True)
            cl.subscribe(TOPIC_CONTROL, qos=0)
            print(f"[MQTT] Subscribed to control topic:   {TOPIC_CONTROL}", flush=True)
            print(f"[MQTT] Publishing telemetry topic:    {TOPIC_TELEMETRY}", flush=True)
        else:
            print(f"[MQTT] Connection rejected (rc={reason_code})", flush=True)

    def on_disconnect(_cl: mqtt.Client, _userdata: Any, *args: Any) -> None:
        connected_flag.clear()
        print("[MQTT] Disconnected from broker; auto-reconnect active.", flush=True)

    def on_message(cl: mqtt.Client, _userdata: Any, msg: mqtt.MQTTMessage) -> None:
        raw = msg.payload.decode("utf-8", errors="replace")
        print(f"[MQTT RX] {msg.topic} -> {raw}", flush=True)
        handle_control_command(cl, state, raw)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=10)

    def _shutdown(_sig: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _shutdown)

    try:
        client.connect(MQTT_BROKER, target_port, keepalive=60)
    except Exception as exc:
        print(f"[MQTT] Failed to connect to {MQTT_BROKER}:{target_port} -> {exc}", flush=True)
        sys.exit(1)

    client.loop_start()

    now = time.monotonic()
    next_safety = now
    next_telemetry = now + 0.2
    next_thingspeak = now + THINGSPEAK_INTERVAL_S

    try:
        while not stop_event.is_set():
            now = time.monotonic()

            if now >= next_safety:
                next_safety = now + SAFETY_LOOP_INTERVAL_S
                state.step_sensors(now)
                state.evaluate_safety_loop(now)

            if now >= next_telemetry:
                next_telemetry = now + TELEMETRY_INTERVAL_S
                if connected_flag.is_set():
                    publish_telemetry(client, state)

            if now >= next_thingspeak:
                next_thingspeak = now + THINGSPEAK_INTERVAL_S
                dispatch_thingspeak_async(state)

            time.sleep(0.02)
    finally:
        print("\n[SYSTEM] Shutting down edge simulator...", flush=True)
        if connected_flag.is_set():
            client.publish(TOPIC_STATUS, payload="offline", qos=0, retain=True)
        client.loop_stop()
        client.disconnect()
        sys.exit(0)


if __name__ == "__main__":
    main()
