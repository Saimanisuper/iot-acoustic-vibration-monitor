#!/usr/bin/env python3
"""
Streamlit Cloud & Edge Data Simulator Frontend (ConditionGuard 4.0 - Option B)
Interactively simulates acoustic & vibration telemetry streaming to:
  1. HiveMQ MQTT Broker (1 Hz telemetry + bidirectional control with dashboard/index.html)
  2. ThingSpeak Cloud REST API (16-second rate-limited historical logging + manual trigger)

Run with:
    streamlit run streamlit_simulator.py
"""

from __future__ import annotations

import collections
import json
import math
import random
import threading
import time
from datetime import datetime
from typing import Any

import pandas as pd
import requests
import streamlit as st

from edge_simulator import (
    MQTT_BROKER,
    MQTT_PORT,
    MQTT_WSS_PATH,
    MQTT_WSS_PORT,
    SAFETY_LOOP_INTERVAL_S,
    TELEMETRY_INTERVAL_S,
    TEST_ALARM_DURATION_S,
    THINGSPEAK_INTERVAL_S,
    THINGSPEAK_KEY,
    THINGSPEAK_URL,
    TOPIC_PREFIX,
    create_mqtt_client,
    is_tcp_port_reachable,
)


# =============================================================================
# THREAD-SAFE CLOUD SIMULATOR ENGINE
# =============================================================================
class CloudSimulatorEngine:
    """Manages sensor simulation, 50ms edge safety, MQTT I/O, and ThingSpeak HTTP."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.start_time = time.monotonic()

        # Connection & streaming flags
        self.streaming_enabled: bool = True
        self.mqtt_connected: bool = False
        self.mqtt_transport_mode: str = "Not connected"
        self.mqtt_error: str = ""
        self.broker_host: str = MQTT_BROKER
        self.topic_prefix: str = TOPIC_PREFIX
        self.transport_pref: str = "Auto (TCP 1883 -> WSS 8884)"

        # ThingSpeak settings
        self.thingspeak_key: str = THINGSPEAK_KEY
        self.thingspeak_channel_id: str = ""
        self.thingspeak_auto: bool = True
        self.last_thingspeak_sent_at: float = 0.0
        self.last_thingspeak_status: str = "Waiting for 16s interval..."
        self.thingspeak_count: int = 0

        # Simulation mode & parameters
        self.sim_mode: str = "Auto Waveform"
        self.auto_fault_spikes: bool = True
        self.baseline_sound: int = 275
        self.noise_amplitude: int = 45
        self.manual_sound: int = 300
        self.manual_vibration: int = 0

        # Runtime node state (matches dashboard/index.html & NodeMCU firmware)
        self.sound: int = 275
        self.vibration: int = 0
        self.threshold: int = 600
        self.vib_enabled: bool = True
        self.alert_active: bool = False
        self.silenced: bool = False

        # Hardware-in-the-loop mirroring (Streamlit -> Physical NodeMCU)
        self.mirror_to_nodemcu: bool = True
        self.mirror_mode: str = "Continuous (SIM_ALERT)"
        self.mirror_control_topic: str = f"{TOPIC_PREFIX}/control"
        self.mirror_custom_topic: bool = False
        self._last_mirrored_alert: bool | None = None
        self._last_pulse_sent_at: float = 0.0

        # Timers & counters
        self.mqtt_tx_count: int = 0
        self.mqtt_rx_count: int = 0
        self.hw_sync_count: int = 0
        self.test_alarm_until: float = 0.0
        self.injected_sound_until: float = 0.0
        self.injected_vib_until: float = 0.0
        self._next_auto_sound_spike: float = time.monotonic() + 10.0
        self._auto_sound_until: float = 0.0
        self._next_auto_vib_spike: float = time.monotonic() + 18.0
        self._auto_vib_until: float = 0.0

        # Rolling history & event logs
        self.chart_history: collections.deque[dict[str, Any]] = collections.deque(maxlen=60)
        self.activity_log: collections.deque[dict[str, str]] = collections.deque(maxlen=40)
        self.last_payload: dict[str, Any] = {}

        # Background worker management
        self._client = None
        self._stop_event = threading.Event()
        self._worker_thread: threading.Thread | None = None

    def start_background_loop(self) -> None:
        if self._worker_thread is None or not self._worker_thread.is_alive():
            self._stop_event.clear()
            self._worker_thread = threading.Thread(target=self._run_loop, daemon=True)
            self._worker_thread.start()

    def _append_log(self, source: str, message: str) -> None:
        self.activity_log.appendleft(
            {
                "Time": datetime.now().strftime("%H:%M:%S"),
                "Source": source,
                "Event": message,
            }
        )

    def connect_mqtt(self, broker: str, topic_prefix: str, transport_pref: str) -> None:
        """Connect (or reconnect) to HiveMQ over TCP 1883 or Secure WebSockets 8884."""
        self.disconnect_mqtt()

        with self.lock:
            self.broker_host = broker.strip() or MQTT_BROKER
            self.topic_prefix = topic_prefix.strip().rstrip("/") or TOPIC_PREFIX
            if not self.mirror_custom_topic:
                self.mirror_control_topic = f"{self.topic_prefix}/control"
            self.transport_pref = transport_pref
            self.mqtt_error = ""
            self.mqtt_transport_mode = "Connecting..."
            self._last_mirrored_alert = None

        use_ws = False
        target_port = MQTT_PORT
        if transport_pref.startswith("WSS"):
            use_ws = True
            target_port = MQTT_WSS_PORT
        elif transport_pref.startswith("Auto"):
            if not is_tcp_port_reachable(self.broker_host, MQTT_PORT, timeout=3.0):
                use_ws = True
                target_port = MQTT_WSS_PORT

        client_id = f"st-sim-{random.randint(10000, 99999)}"
        client = create_mqtt_client(client_id, use_websockets=use_ws)
        status_topic = f"{self.topic_prefix}/status"
        control_topic = f"{self.topic_prefix}/control"
        client.will_set(status_topic, payload="offline", qos=0, retain=True)

        def on_connect(cl, _userdata, _flags, reason_code, _props=None) -> None:
            rc_val = getattr(reason_code, "value", reason_code)
            with self.lock:
                if rc_val == 0:
                    self.mqtt_connected = True
                    self.mqtt_transport_mode = (
                        f"WSS:{target_port}{MQTT_WSS_PATH}" if use_ws else f"TCP:{target_port}"
                    )
                    self.mqtt_error = ""
                    self._append_log("MQTT", f"Connected ({self.mqtt_transport_mode}) to {self.broker_host}")
                else:
                    self.mqtt_connected = False
                    self.mqtt_error = f"Broker rejected connection (rc={reason_code})"
                    self._append_log("MQTT ERROR", self.mqtt_error)
            if rc_val == 0:
                cl.publish(status_topic, payload="online", qos=0, retain=True)
                cl.subscribe(control_topic, qos=0)

        def on_disconnect(_cl, _userdata, *args) -> None:
            with self.lock:
                self.mqtt_connected = False
                self.mqtt_transport_mode = "Disconnected"
                self._append_log("MQTT", "Disconnected from broker")

        def on_message(_cl, _userdata, msg) -> None:
            raw = msg.payload.decode("utf-8", errors="replace")
            self._handle_control_message(raw)

        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        client.on_message = on_message
        client.reconnect_delay_set(min_delay=1, max_delay=10)

        try:
            client.connect(self.broker_host, target_port, keepalive=60)
            client.loop_start()
            with self.lock:
                self._client = client
        except Exception as exc:
            with self.lock:
                self.mqtt_connected = False
                self.mqtt_transport_mode = "Connection failed"
                self.mqtt_error = str(exc)
                self._append_log("MQTT ERROR", f"Connect failed: {exc}")

    def disconnect_mqtt(self) -> None:
        with self.lock:
            client = self._client
            self._client = None
            prefix = self.topic_prefix
            was_connected = self.mqtt_connected
            self.mqtt_connected = False
            self.mqtt_transport_mode = "Disconnected"

        if client is not None:
            try:
                if was_connected:
                    client.publish(f"{prefix}/status", payload="offline", qos=0, retain=True)
                client.loop_stop()
                client.disconnect()
            except Exception:
                pass

    def _handle_control_message(self, raw_payload: str) -> None:
        try:
            data = json.loads(raw_payload)
        except json.JSONDecodeError:
            with self.lock:
                self._append_log("CONTROL ERR", f"Malformed JSON ignored: {raw_payload}")
            return

        if not isinstance(data, dict) or not isinstance(data.get("command"), str):
            return

        cmd = data["command"]
        now = time.monotonic()

        with self.lock:
            if cmd == "SIM_ALERT":
                # Ignore our own mirrored SIM_ALERT broadcast echoed back by broker
                return
            self.mqtt_rx_count += 1
            if cmd == "SILENCE":
                self.alert_active = False
                self.silenced = True
                self.test_alarm_until = 0.0
                self._last_mirrored_alert = False
                self._append_log("CONTROL RX", "SILENCE -> Buzzer cleared, silenced=True")
            elif cmd == "SET_THRESHOLD" and "value" in data:
                try:
                    self.threshold = max(0, min(1023, int(data["value"])))
                    self._append_log("CONTROL RX", f"SET_THRESHOLD -> threshold={self.threshold}")
                except (TypeError, ValueError):
                    return
            elif cmd == "SET_VIBRATION_TRIGGER" and isinstance(data.get("enabled"), bool):
                self.vib_enabled = data["enabled"]
                self._append_log("CONTROL RX", f"SET_VIBRATION_TRIGGER -> vibEnabled={self.vib_enabled}")
            elif cmd == "TEST_ALARM":
                if self.mirror_to_nodemcu and self.mirror_mode.startswith("1-Sec") and self.alert_active:
                    # Ignore echo from our own 1-sec pulse mirror
                    return
                self.test_alarm_until = now + TEST_ALARM_DURATION_S
                self.alert_active = True
                self.silenced = False
                self._append_log("CONTROL RX", "TEST_ALARM -> 1s test buzz active")
            else:
                self._append_log("CONTROL RX", f"Ignored command: {cmd}")

        self._evaluate_safety(now)
        self.publish_telemetry_now()

    def _step_sensors(self, now: float) -> None:
        with self.lock:
            if self.sim_mode == "Manual Override":
                base_sound = self.manual_sound
                base_vib = self.manual_vibration
            else:
                wave = self.baseline_sound + int(self.noise_amplitude * math.sin(now * 0.7))
                jitter = random.randint(-15, 18)
                base_sound = max(0, min(1023, wave + jitter))
                base_vib = 0

                if self.auto_fault_spikes:
                    if now >= self._next_auto_sound_spike:
                        self._auto_sound_until = now + random.uniform(2.5, 4.0)
                        self._next_auto_sound_spike = now + random.uniform(14.0, 22.0)
                    if now < self._auto_sound_until:
                        base_sound = max(base_sound, random.randint(max(self.threshold + 60, 680), 940))

                    if now >= self._next_auto_vib_spike:
                        self._auto_vib_until = now + random.uniform(2.0, 3.0)
                        self._next_auto_vib_spike = now + random.uniform(20.0, 30.0)
                    if now < self._auto_vib_until:
                        base_vib = 1

            # One-click manual spike injections work in both modes
            if now < self.injected_sound_until:
                base_sound = max(base_sound, min(1023, max(self.threshold + 140, 820)))
            if now < self.injected_vib_until:
                base_vib = 1

            self.sound = max(0, min(1023, int(base_sound)))
            self.vibration = 1 if base_vib else 0

    def _evaluate_safety(self, now: float) -> None:
        with self.lock:
            prev_alert = self.alert_active
            test_running = now < self.test_alarm_until
            fault_present = (self.sound > self.threshold) or (self.vib_enabled and self.vibration == 1)

            if test_running:
                self.alert_active = True
            elif fault_present:
                self.alert_active = not self.silenced
            else:
                self.alert_active = False
                self.silenced = False

            if self.alert_active and not prev_alert:
                reason = (
                    "Sound + Vibration"
                    if (self.sound > self.threshold and self.vibration == 1)
                    else ("Acoustic Spike" if self.sound > self.threshold else ("Vibration Event" if self.vibration == 1 else "Test Alarm"))
                )
                self._append_log("EDGE SAFETY", f"ALERT TRIGGERED ({reason}, sound={self.sound})")

        self.sync_hardware_mirror(now)

    def sync_hardware_mirror(self, now: float | None = None) -> None:
        """Mirror simulated alert state onto physical NodeMCU LED (D4) / buzzer (D2)."""
        if now is None:
            now = time.monotonic()

        cmd_payload: dict[str, Any] | None = None
        log_msg = ""

        with self.lock:
            if not self.mqtt_connected or self._client is None:
                return
            client = self._client
            target_topic = self.mirror_control_topic
            enabled = self.mirror_to_nodemcu
            mode = self.mirror_mode
            alert = self.alert_active

            if not enabled:
                if self._last_mirrored_alert:
                    cmd_payload = (
                        {"command": "SILENCE"}
                        if mode.startswith("1-Sec")
                        else {"command": "SIM_ALERT", "active": False}
                    )
                    self._last_mirrored_alert = False
                    log_msg = "Mirror disabled -> sent OFF to NodeMCU"
            elif mode.startswith("1-Sec"):
                if alert and (self._last_mirrored_alert is not True or (now - self._last_pulse_sent_at) >= 1.2):
                    cmd_payload = {"command": "TEST_ALARM"}
                    self._last_mirrored_alert = True
                    self._last_pulse_sent_at = now
                    log_msg = "Alert active -> pulsed TEST_ALARM to NodeMCU (D4/D2)"
                elif not alert and self._last_mirrored_alert is True:
                    cmd_payload = {"command": "SILENCE"}
                    self._last_mirrored_alert = False
                    log_msg = "Alert cleared -> sent SILENCE to NodeMCU"
            else:
                if alert != self._last_mirrored_alert:
                    cmd_payload = {"command": "SIM_ALERT", "active": alert}
                    self._last_mirrored_alert = alert
                    state_txt = "ON (D4/D2 ACTIVE)" if alert else "OFF"
                    log_msg = f"Sent SIM_ALERT active={alert} -> NodeMCU {state_txt}"

        if cmd_payload is not None:
            info = client.publish(target_topic, json.dumps(cmd_payload), qos=0)
            if info.rc == 0:
                with self.lock:
                    self.hw_sync_count += 1
                    self._append_log("HW MIRROR", log_msg)

    def build_telemetry_payload(self) -> dict[str, Any]:
        with self.lock:
            payload = {
                "sound": self.sound,
                "vibration": self.vibration,
                "threshold": self.threshold,
                "alertActive": self.alert_active,
                "silenced": self.silenced,
                "uptimeSec": int(time.monotonic() - self.start_time),
                "vibEnabled": self.vib_enabled,
            }
            self.last_payload = payload
            return payload

    def publish_telemetry_now(self) -> None:
        payload = self.build_telemetry_payload()
        with self.lock:
            client = self._client
            connected = self.mqtt_connected
            topic = f"{self.topic_prefix}/telemetry"
            self.chart_history.append(
                {
                    "Time": datetime.now().strftime("%H:%M:%S"),
                    "Sound (ADC)": payload["sound"],
                    "Threshold": payload["threshold"],
                }
            )

        if client is not None and connected:
            info = client.publish(topic, json.dumps(payload), qos=0)
            if info.rc == 0:
                with self.lock:
                    self.mqtt_tx_count += 1

    def send_to_thingspeak(self, force: bool = False) -> tuple[bool, str]:
        """Push current state to ThingSpeak HTTP API, respecting 15s rate limit."""
        now = time.monotonic()
        with self.lock:
            api_key = self.thingspeak_key.strip()
            elapsed = now - self.last_thingspeak_sent_at
            if not api_key or api_key == "YOUR_THINGSPEAK_WRITE_API_KEY":
                msg = "Skipped: ThingSpeak Write API Key not configured."
                self.last_thingspeak_status = msg
                return False, msg
            if not force and elapsed < THINGSPEAK_INTERVAL_S:
                wait_s = int(math.ceil(THINGSPEAK_INTERVAL_S - elapsed))
                return False, f"Rate-limit cooldown: wait {wait_s}s"
            params = {
                "api_key": api_key,
                "field1": self.sound,
                "field2": self.vibration,
                "field3": 1 if self.alert_active else 0,
                "field4": self.threshold,
            }

        try:
            resp = requests.get(THINGSPEAK_URL, params=params, timeout=5.0)
            body = resp.text.strip()
            with self.lock:
                self.last_thingspeak_sent_at = time.monotonic()
                if resp.status_code == 200 and body != "0":
                    self.thingspeak_count += 1
                    msg = f"HTTP 200 OK | Entry ID #{body}"
                    self._append_log("THINGSPEAK", msg)
                    self.last_thingspeak_status = msg
                    return True, msg
                msg = f"HTTP {resp.status_code} | Response: {body} (15s rate limit if 0)"
                self._append_log("THINGSPEAK WARN", msg)
                self.last_thingspeak_status = msg
                return False, msg
        except requests.RequestException as exc:
            msg = f"HTTP failed: {exc}"
            with self.lock:
                self.last_thingspeak_status = msg
                self._append_log("THINGSPEAK ERR", msg)
            return False, msg

    def _run_loop(self) -> None:
        next_safety = time.monotonic()
        next_telemetry = time.monotonic()
        next_thingspeak = time.monotonic() + THINGSPEAK_INTERVAL_S

        while not self._stop_event.is_set():
            now = time.monotonic()

            if now >= next_safety:
                next_safety = now + SAFETY_LOOP_INTERVAL_S
                self._step_sensors(now)
                self._evaluate_safety(now)

            if now >= next_telemetry:
                next_telemetry = now + TELEMETRY_INTERVAL_S
                if self.streaming_enabled:
                    self.publish_telemetry_now()

            if now >= next_thingspeak:
                next_thingspeak = now + THINGSPEAK_INTERVAL_S
                if self.streaming_enabled and self.thingspeak_auto:
                    threading.Thread(target=self.send_to_thingspeak, daemon=True).start()

            time.sleep(0.03)

    def inject_sound_spike(self, duration_s: float = 3.0) -> None:
        now = time.monotonic()
        with self.lock:
            self.injected_sound_until = now + duration_s
            self.silenced = False
            self._append_log("SIMULATOR", f"Injected {duration_s:.0f}s Acoustic Spike")
        self._step_sensors(now)
        self._evaluate_safety(now)
        self.publish_telemetry_now()

    def inject_vibration_pulse(self, duration_s: float = 3.0) -> None:
        now = time.monotonic()
        with self.lock:
            self.injected_vib_until = now + duration_s
            self.silenced = False
            self._append_log("SIMULATOR", f"Injected {duration_s:.0f}s SW-420 Vibration Pulse")
        self._step_sensors(now)
        self._evaluate_safety(now)
        self.publish_telemetry_now()

    def silence_alert(self) -> None:
        now = time.monotonic()
        with self.lock:
            self.alert_active = False
            self.silenced = True
            self.test_alarm_until = 0.0
            self._append_log("SIMULATOR", "Local Silence applied (alertActive=False, silenced=True)")
        self.sync_hardware_mirror(now)
        self.publish_telemetry_now()

    def trigger_test_alarm(self) -> None:
        now = time.monotonic()
        with self.lock:
            self.test_alarm_until = now + TEST_ALARM_DURATION_S
            self.alert_active = True
            self.silenced = False
            self._append_log("SIMULATOR", "Triggered 1s Actuator Test")
        self.sync_hardware_mirror(now)
        self.publish_telemetry_now()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            cooldown_left = max(
                0,
                int(math.ceil(THINGSPEAK_INTERVAL_S - (time.monotonic() - self.last_thingspeak_sent_at)))
                if self.last_thingspeak_sent_at > 0
                else 0,
            )
            return {
                "streaming": self.streaming_enabled,
                "mqtt_connected": self.mqtt_connected,
                "mqtt_mode": self.mqtt_transport_mode,
                "mqtt_error": self.mqtt_error,
                "mqtt_tx": self.mqtt_tx_count,
                "mqtt_rx": self.mqtt_rx_count,
                "hw_mirror": self.mirror_to_nodemcu,
                "hw_mirror_mode": self.mirror_mode,
                "hw_mirror_topic": self.mirror_control_topic,
                "hw_sync_count": self.hw_sync_count,
                "ts_count": self.thingspeak_count,
                "ts_status": self.last_thingspeak_status,
                "ts_cooldown": cooldown_left,
                "sound": self.sound,
                "vibration": self.vibration,
                "threshold": self.threshold,
                "vib_enabled": self.vib_enabled,
                "alert_active": self.alert_active,
                "silenced": self.silenced,
                "uptime": int(time.monotonic() - self.start_time),
                "payload": dict(self.last_payload),
                "chart_rows": list(self.chart_history),
                "logs": list(self.activity_log),
            }


@st.cache_resource
def get_engine() -> CloudSimulatorEngine:
    engine = CloudSimulatorEngine()
    engine.start_background_loop()
    return engine


# =============================================================================
# STREAMLIT PAGE SETUP & UI
# =============================================================================
st.set_page_config(
    page_title="ConditionGuard 4.0 | Cloud Data Simulator",
    page_icon="📡",
    layout="wide",
)


def main() -> None:
    engine = get_engine()

    # Auto-connect on first load so data starts flowing immediately
    if "initial_connect_attempted" not in st.session_state:
        st.session_state["initial_connect_attempted"] = True
        if not engine.mqtt_connected:
            threading.Thread(
                target=engine.connect_mqtt,
                args=(engine.broker_host, engine.topic_prefix, engine.transport_pref),
                daemon=True,
            ).start()

    st.title("ConditionGuard 4.0 — Cloud Data Simulator")
    st.caption(
        "Interactive Streamlit frontend simulating ESP8266 NodeMCU telemetry to HiveMQ MQTT "
        "(live ConditionGuard dashboard) and ThingSpeak HTTP Cloud (16s interval)."
    )

    # -------------------------------------------------------------------------
    # SIDEBAR: CLOUD CONNECTION & WAVEFORM GENERATOR CONTROLS
    # -------------------------------------------------------------------------
    with st.sidebar:
        st.header("Cloud & Broker Settings")
        broker_input = st.text_input("MQTT Broker Host", value=engine.broker_host)
        prefix_input = st.text_input("Device Topic Prefix", value=engine.topic_prefix)
        transport_input = st.selectbox(
            "MQTT Transport",
            options=[
                "Auto (TCP 1883 -> WSS 8884)",
                "WSS 8884 (WebSockets TLS)",
                "TCP 1883",
            ],
            index=0,
        )

        col_c1, col_c2 = st.columns(2)
        with col_c1:
            if st.button("Connect MQTT", use_container_width=True, type="primary"):
                engine.connect_mqtt(broker_input, prefix_input, transport_input)
        with col_c2:
            if st.button("Disconnect", use_container_width=True):
                engine.disconnect_mqtt()

        st.divider()
        st.header("Physical NodeMCU Mirror")
        mirror_en = st.toggle(
            "Mirror Alerts to NodeMCU (D4/D2)",
            value=engine.mirror_to_nodemcu,
            help="When simulated sound/vibration triggers an alert, sends an MQTT command so the physical NodeMCU LED (D4) and buzzer (D2) turn ON.",
        )
        mirror_mode = st.selectbox(
            "NodeMCU Trigger Mode",
            options=[
                "Continuous (SIM_ALERT)",
                "1-Sec Pulse (TEST_ALARM, no reflash needed)",
            ],
            index=0 if engine.mirror_mode.startswith("Continuous") else 1,
        )
        mirror_topic = st.text_input(
            "Target NodeMCU Control Topic",
            value=engine.mirror_control_topic,
        )
        with engine.lock:
            changed_mirror = (
                mirror_en != engine.mirror_to_nodemcu
                or mirror_mode != engine.mirror_mode
            )
            engine.mirror_to_nodemcu = mirror_en
            engine.mirror_mode = mirror_mode
            cleaned_mirror_topic = mirror_topic.strip() or f"{engine.topic_prefix}/control"
            if cleaned_mirror_topic != engine.mirror_control_topic:
                engine.mirror_control_topic = cleaned_mirror_topic
                engine.mirror_custom_topic = (cleaned_mirror_topic != f"{engine.topic_prefix}/control")
                engine._last_mirrored_alert = None
        if changed_mirror:
            engine.sync_hardware_mirror()

        st.divider()
        st.header("ThingSpeak Cloud HTTP")
        ts_key_input = st.text_input("Write API Key", value=engine.thingspeak_key, type="password")
        ts_chan_input = st.text_input(
            "Channel ID (Optional for live embed)",
            value=engine.thingspeak_channel_id,
            placeholder="e.g. 2458192",
        )
        ts_auto_input = st.toggle("Auto-upload every 16s", value=engine.thingspeak_auto)

        with engine.lock:
            engine.thingspeak_key = ts_key_input
            engine.thingspeak_channel_id = ts_chan_input.strip()
            engine.thingspeak_auto = ts_auto_input

        if st.button("Send ThingSpeak Update Now", use_container_width=True):
            ok, msg = engine.send_to_thingspeak(force=False)
            if ok:
                st.success(msg)
            else:
                st.warning(msg)

        st.divider()
        st.header("Sensor Simulation Mode")
        streaming = st.toggle("Stream Telemetry to Cloud (1 Hz)", value=engine.streaming_enabled)
        sim_mode = st.radio(
            "Signal Source",
            options=["Auto Waveform", "Manual Override"],
            index=0 if engine.sim_mode == "Auto Waveform" else 1,
        )

        with engine.lock:
            engine.streaming_enabled = streaming
            engine.sim_mode = sim_mode

        if sim_mode == "Auto Waveform":
            auto_spikes = st.toggle("Auto Fault Spikes", value=engine.auto_fault_spikes)
            baseline = st.slider("Baseline Sound (ADC)", 50, 600, engine.baseline_sound, 10)
            amp = st.slider("Wave Amplitude", 0, 150, engine.noise_amplitude, 5)
            with engine.lock:
                engine.auto_fault_spikes = auto_spikes
                engine.baseline_sound = baseline
                engine.noise_amplitude = amp
        else:
            m_sound = st.slider("Manual Acoustic Level (A0)", 0, 1023, engine.manual_sound, 5)
            m_vib = st.toggle("Manual SW-420 Vibration (D1 = HIGH)", value=bool(engine.manual_vibration))
            with engine.lock:
                engine.manual_sound = m_sound
                engine.manual_vibration = 1 if m_vib else 0

    # -------------------------------------------------------------------------
    # LIVE REFRESHING TELEMETRY & CLOUD CONTROL FRAGMENT (1 Hz)
    # -------------------------------------------------------------------------
    @st.fragment(run_every="1s")
    def render_live_monitor() -> None:
        snap = engine.snapshot()

        # Connection + Alert Status Banners
        b_col1, b_col2 = st.columns([2, 1])
        with b_col1:
            if snap["alert_active"]:
                st.error(
                    f"ALERT TRIGGERED — Sound: {snap['sound']} / {snap['threshold']} | "
                    f"Vibration: {'HIGH (1)' if snap['vibration'] else 'LOW (0)'} | Local Buzzer ACTIVE"
                )
            elif snap["silenced"]:
                st.warning("SILENCE OVERRIDE ACTIVE — Buzzer muted while current fault clears.")
            else:
                st.success("SYSTEM NOMINAL — Simulated sensors operating within configured thresholds.")

        with b_col2:
            if snap["mqtt_connected"]:
                st.info(f"MQTT ONLINE ({snap['mqtt_mode']}) | TX: {snap['mqtt_tx']} | RX: {snap['mqtt_rx']}")
            elif snap["mqtt_error"]:
                st.error(f"MQTT Error: {snap['mqtt_error']}")
            else:
                st.warning(f"MQTT Status: {snap['mqtt_mode']}")

        # KPI Cards
        k1, k2, k3, k4 = st.columns(4)
        k1.metric(
            label="Acoustic Level (A0)",
            value=f"{snap['sound']} / 1023",
            delta=f"{snap['sound'] - snap['threshold']:+d} vs threshold",
            delta_color="inverse",
        )
        k2.metric(
            label="Vibration State (D1)",
            value="TRIGGERED (1)" if snap["vibration"] else "NORMAL (0)",
            delta="Enabled" if snap["vib_enabled"] else "Disabled",
            delta_color="off",
        )
        actuator_label = (
            "BUZZING"
            if (snap["alert_active"] and not snap["silenced"])
            else ("SILENCED" if snap["silenced"] else "IDLE")
        )
        k3.metric(
            label="Local Actuator (D2)",
            value=actuator_label,
            delta=f"Uptime {snap['uptime']}s",
            delta_color="off",
        )
        k4.metric(
            label="ThingSpeak Uploads",
            value=str(snap["ts_count"]),
            delta=f"Cooldown: {snap['ts_cooldown']}s" if snap["ts_cooldown"] > 0 else "Ready",
            delta_color="off",
        )

        # Chart + Interactive Controls Split
        left_col, right_col = st.columns([2, 1])

        with left_col:
            st.subheader("Live Simulated Acoustic Stream vs Threshold")
            if snap["chart_rows"]:
                df = pd.DataFrame(snap["chart_rows"]).set_index("Time")
                st.line_chart(df, height=310, color=["#06b6d4", "#ef4444"])
            else:
                st.info("Collecting initial simulated telemetry samples...")

        with right_col:
            st.subheader("Fault Injection & Threshold Rules")
            if "synced_thresh" not in st.session_state:
                st.session_state["synced_thresh"] = snap["threshold"]
                st.session_state["live_thresh_slider"] = snap["threshold"]
            elif snap["threshold"] != st.session_state["synced_thresh"]:
                st.session_state["synced_thresh"] = snap["threshold"]
                st.session_state["live_thresh_slider"] = snap["threshold"]

            if "synced_vib_en" not in st.session_state:
                st.session_state["synced_vib_en"] = snap["vib_enabled"]
                st.session_state["live_vib_toggle"] = snap["vib_enabled"]
            elif snap["vib_enabled"] != st.session_state["synced_vib_en"]:
                st.session_state["synced_vib_en"] = snap["vib_enabled"]
                st.session_state["live_vib_toggle"] = snap["vib_enabled"]

            new_thresh = st.slider(
                "Software Threshold (0–1023)",
                min_value=0,
                max_value=1023,
                step=5,
                key="live_thresh_slider",
            )
            new_vib_en = st.toggle(
                "Enable SW-420 Vibration Trigger",
                key="live_vib_toggle",
            )
            if (
                new_thresh != st.session_state["synced_thresh"]
                or new_vib_en != st.session_state["synced_vib_en"]
            ):
                st.session_state["synced_thresh"] = new_thresh
                st.session_state["synced_vib_en"] = new_vib_en
                with engine.lock:
                    engine.threshold = new_thresh
                    engine.vib_enabled = new_vib_en
                engine._evaluate_safety(time.monotonic())
                engine.publish_telemetry_now()

            btn_r1c1, btn_r1c2 = st.columns(2)
            with btn_r1c1:
                if st.button("Inject Sound Spike (3s)", use_container_width=True):
                    engine.inject_sound_spike(3.0)
            with btn_r1c2:
                if st.button("Inject Vibration (3s)", use_container_width=True):
                    engine.inject_vibration_pulse(3.0)

            btn_r2c1, btn_r2c2 = st.columns(2)
            with btn_r2c1:
                if st.button("Silence Alert", use_container_width=True):
                    engine.silence_alert()
            with btn_r2c2:
                if st.button("Test 1s Alarm", use_container_width=True):
                    engine.trigger_test_alarm()

            if snap["hw_mirror"]:
                hw_state = "D4/D2 ON" if snap["alert_active"] else "Armed (Idle)"
                st.caption(
                    f"NodeMCU Hardware Mirror: **{hw_state}** | Mode: `{snap['hw_mirror_mode']}` | "
                    f"Syncs Sent: `{snap['hw_sync_count']}`"
                )
            else:
                st.caption("NodeMCU Hardware Mirror: **OFF** (cloud simulation only)")
            st.caption(f"ThingSpeak Status: `{snap['ts_status']}`")

        # Cloud Payload Inspector & Event Log Tabs
        tab_payload, tab_logs, tab_ts = st.tabs(
            ["Live Cloud Payloads", "Transmission & Control Log", "ThingSpeak Cloud Feed"]
        )

        with tab_payload:
            p1, p2 = st.columns(2)
            with p1:
                st.markdown(f"**MQTT Telemetry JSON** (`{engine.topic_prefix}/telemetry`)")
                st.json(snap["payload"])
            with p2:
                st.markdown("**ThingSpeak HTTP GET Query** (`api.thingspeak.com/update`)")
                st.json(
                    {
                        "field1_sound": snap["sound"],
                        "field2_vibration": snap["vibration"],
                        "field3_alertActive": 1 if snap["alert_active"] else 0,
                        "field4_threshold": snap["threshold"],
                    }
                )

        with tab_logs:
            if snap["logs"]:
                st.dataframe(pd.DataFrame(snap["logs"]), use_container_width=True, hide_index=True)
            else:
                st.caption("No events recorded yet.")

        with tab_ts:
            chan_id = engine.thingspeak_channel_id
            if not chan_id:
                st.info("Enter your ThingSpeak Channel ID in the left sidebar to fetch recent cloud entries.")
            else:
                if st.button("Fetch Latest ThingSpeak Entries"):
                    try:
                        r = requests.get(
                            f"https://api.thingspeak.com/channels/{chan_id}/feeds.json?results=10",
                            timeout=5.0,
                        )
                        r.raise_for_status()
                        feeds = r.json().get("feeds", [])
                        if feeds:
                            st.dataframe(pd.DataFrame(feeds), use_container_width=True, hide_index=True)
                        else:
                            st.warning("Channel found, but no entries recorded yet.")
                    except requests.RequestException as exc:
                        st.error(f"Failed to query ThingSpeak: {exc}")

    render_live_monitor()


if __name__ == "__main__":
    main()
