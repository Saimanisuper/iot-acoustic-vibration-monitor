#include <Arduino.h>
#include <ESP8266WiFi.h>
#include <ESP8266HTTPClient.h>
#include <WiFiClient.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>

#include "config.h"

// =============================================================================
// GLOBAL STATE & NETWORK CLIENTS
// =============================================================================
WiFiClient wifiClient;
PubSubClient mqttClient(wifiClient);

// Sensor & Safety Latch States
volatile bool soundAlertEnabled = true;
volatile bool vibAlertEnabled   = true;
int  soundThreshold             = DEFAULT_SOUND_THRESHOLD;
bool alertLatched               = false;
bool alertSilenced              = false;
bool testAlarmActive            = false;
bool remoteAlertActive          = false;
unsigned long testAlarmStartMs  = 0;
int  currentSoundState          = LOW;
int  currentVibState            = LOW;

// Non-Blocking millis() Scheduler Timers
unsigned long lastSensorPollMs  = 0;
unsigned long lastMqttPublishMs = 0;
unsigned long lastThingSpeakMs  = 0;
unsigned long lastReconnectMs   = 0;

// =============================================================================
// FUNCTION DECLARATIONS
// =============================================================================
void setAlarmOutputs(bool active);
void runEdgeSafetyLoop();
void handleTestAlarmTimer();
void handleNetworkMaintenance();
void mqttCallback(char* topic, byte* payload, unsigned int length);
void publishTelemetry();
void logToThingSpeak();

// =============================================================================
// HARDWARE & NETWORK INITIALIZATION
// =============================================================================
void setup() {
  Serial.begin(115200);
  Serial.println();
  Serial.println(F("============================================================"));
  Serial.println(F(" Industrial Acoustic & Vibration Condition Monitor (Opt B)"));
  Serial.println(F(" Target: NodeMCU v2 (ESP8266 ESP-12E) | PlatformIO Firmware"));
  Serial.println(F("============================================================"));

  // Configure Immutable Hardware Pinout
  pinMode(PIN_VIBRATION, INPUT);
  pinMode(PIN_SOUND, INPUT);
  pinMode(PIN_ALARM_LED, OUTPUT);
  if (ENABLE_EXTERNAL_BUZZER) {
    pinMode(PIN_BUZZER, OUTPUT);
  }

  // Ensure alarm outputs start safely OFF
  setAlarmOutputs(false);

  // Configure MQTT Broker & Callback
  mqttClient.setServer(MQTT_BROKER, MQTT_PORT);
  mqttClient.setCallback(mqttCallback);
  mqttClient.setBufferSize(512);

  // Initialize Wi-Fi Station Mode (Non-Blocking Boot Wait up to 8s)
  WiFi.mode(WIFI_STA);
  WiFi.persistent(false);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  Serial.print(F("[WiFi] Connecting to "));
  Serial.println(WIFI_SSID);

  unsigned long bootStartMs = millis();
  unsigned long lastDotMs   = millis();
  while (WiFi.status() != WL_CONNECTED && (millis() - bootStartMs < WIFI_BOOT_TIMEOUT_MS)) {
    if (millis() - lastDotMs >= 500) {
      lastDotMs = millis();
      Serial.print('.');
    }
    yield(); // Feed ESP8266 software watchdog without blocking delay()
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.print(F("[WiFi] Connected! IP Address: "));
    Serial.println(WiFi.localIP());
  } else {
    Serial.println(F("[WiFi] Timeout at boot. Entering Offline Edge Safety Mode."));
    Serial.println(F("[WiFi] Background non-blocking retries scheduled every 5000 ms."));
  }

  // Align initial timers so tasks execute cleanly on schedule
  unsigned long now = millis();
  lastSensorPollMs  = now;
  lastMqttPublishMs = now;
  lastThingSpeakMs  = now;
  lastReconnectMs   = now;

  Serial.println(F("[System] 20 Hz Edge Safety Loop active."));
}

// =============================================================================
// MAIN NON-BLOCKING EXECUTION LOOP (ZERO delay() CALLS)
// =============================================================================
void loop() {
  unsigned long now = millis();

  // 1. Deterministic Edge Safety Loop (50 ms / 20 Hz, independent of Wi-Fi/MQTT)
  if (now - lastSensorPollMs >= SENSOR_POLL_INTERVAL_MS) {
    lastSensorPollMs = now;
    runEdgeSafetyLoop();
  }

  // 1b. Non-Blocking 1-Second Test Alarm Timer
  handleTestAlarmTimer();

  // 2. Non-Blocking Wi-Fi & MQTT Connection Maintenance (5000 ms retry)
  if (now - lastReconnectMs >= RECONNECT_INTERVAL_MS) {
    lastReconnectMs = now;
    handleNetworkMaintenance();
  }

  // 3. Process Incoming MQTT Control Packets
  if (mqttClient.connected()) {
    mqttClient.loop();
  }

  // 4. MQTT Telemetry Publisher (1000 ms / 1 Hz when connected)
  if (now - lastMqttPublishMs >= MQTT_PUBLISH_INTERVAL_MS) {
    lastMqttPublishMs = now;
    if (mqttClient.connected()) {
      publishTelemetry();
    }
  }

  // 5. ThingSpeak Historical HTTP Logger (16000 ms when Wi-Fi connected)
  if (now - lastThingSpeakMs >= THINGSPEAK_INTERVAL_MS) {
    lastThingSpeakMs = now;
    if (WiFi.status() == WL_CONNECTED) {
      logToThingSpeak();
    }
  }
}

// =============================================================================
// ACTUATOR OUTPUT CONTROLLER
// =============================================================================
void setAlarmOutputs(bool active) {
  // Onboard LED on D4 is Active-LOW (LOW = ON, HIGH = OFF)
  digitalWrite(PIN_ALARM_LED, active ? LOW : HIGH);

  // Optional external 5V active buzzer on D2 is Active-HIGH
  if (ENABLE_EXTERNAL_BUZZER) {
    digitalWrite(PIN_BUZZER, active ? HIGH : LOW);
  }
}

// =============================================================================
// DETERMINISTIC EDGE SAFETY LOOP (20 Hz)
// =============================================================================
void runEdgeSafetyLoop() {
  currentVibState   = digitalRead(PIN_VIBRATION);
  currentSoundState = digitalRead(PIN_SOUND);

  bool vibTriggered   = (vibAlertEnabled && (currentVibState == HIGH));
  bool soundTriggered = (soundAlertEnabled && (currentSoundState == HIGH));
  bool faultPresent   = vibTriggered || soundTriggered;

  if (faultPresent) {
    if (!alertLatched && !alertSilenced) {
      alertLatched = true;
      Serial.print(F("[EDGE SAFETY] ANOMALY DETECTED -> Alarm LATCHED! Source: "));
      if (soundTriggered && vibTriggered) {
        Serial.println(F("SOUND (D5) + VIBRATION (D1)"));
      } else if (soundTriggered) {
        Serial.println(F("ACOUSTIC (D5)"));
      } else {
        Serial.println(F("VIBRATION (D1)"));
      }
    }
  } else if (alertSilenced) {
    // Clear silence override once physical fault clears
    alertSilenced = false;
  }

  bool outputActive = (alertLatched && !alertSilenced) || testAlarmActive || remoteAlertActive;
  setAlarmOutputs(outputActive);
}

// =============================================================================
// NON-BLOCKING TEST ALARM TIMER (1 SECOND)
// =============================================================================
void handleTestAlarmTimer() {
  if (testAlarmActive && (millis() - testAlarmStartMs >= TEST_ALARM_DURATION_MS)) {
    testAlarmActive = false;
    bool outputActive = (alertLatched && !alertSilenced) || remoteAlertActive;
    setAlarmOutputs(outputActive);
    Serial.println(F("[ACTUATOR] 1-second test alarm concluded."));
    if (mqttClient.connected()) {
      publishTelemetry();
    }
  }
}

// =============================================================================
// NON-BLOCKING WI-FI & MQTT RECONNECTION
// =============================================================================
void handleNetworkMaintenance() {
  wl_status_t wifiStatus = WiFi.status();
  if (wifiStatus != WL_CONNECTED) {
    Serial.print(F("[WiFi] Offline (status="));
    Serial.print(static_cast<int>(wifiStatus));
    Serial.println(F("). Retrying connection..."));
    if (wifiStatus == WL_IDLE_STATUS || wifiStatus == WL_NO_SSID_AVAIL || wifiStatus == WL_CONNECT_FAILED) {
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    } else {
      WiFi.reconnect();
    }
    return;
  }

  if (!mqttClient.connected()) {
    char clientId[40];
    snprintf(clientId, sizeof(clientId), "esp8266-optb-%06lx-%04lu",
             static_cast<unsigned long>(ESP.getChipId()),
             static_cast<unsigned long>(random(1000, 9999)));

    Serial.print(F("[MQTT] Connecting to "));
    Serial.print(MQTT_BROKER);
    Serial.print(F(" as "));
    Serial.println(clientId);

    if (mqttClient.connect(clientId, TOPIC_STATUS, 0, true, "offline")) {
      Serial.println(F("[MQTT] Connected to broker."));
      mqttClient.publish(TOPIC_STATUS, "online", true);
      if (mqttClient.subscribe(TOPIC_CONTROL)) {
        Serial.print(F("[MQTT] Subscribed to control topic: "));
        Serial.println(TOPIC_CONTROL);
      } else {
        Serial.println(F("[MQTT] Warning: Failed to subscribe to control topic."));
      }
      publishTelemetry();
    } else {
      Serial.print(F("[MQTT] Connect failed, rc="));
      Serial.println(mqttClient.state());
    }
  }
}

// =============================================================================
// MQTT TELEMETRY PUBLISHER (1 Hz)
// =============================================================================
void publishTelemetry() {
  StaticJsonDocument<256> doc;
  // Map digital D5 sound module state onto 0-1023 scale for dashboard parity
  doc["sound"]        = (currentSoundState == HIGH) ? 1023 : 0;
  doc["vibration"]    = (currentVibState == HIGH) ? 1 : 0;
  doc["threshold"]    = soundThreshold;
  doc["alertActive"]  = (alertLatched || testAlarmActive || remoteAlertActive);
  doc["silenced"]     = alertSilenced;
  doc["uptimeSec"]    = static_cast<unsigned long>(millis() / 1000UL);
  doc["vibEnabled"]   = static_cast<bool>(vibAlertEnabled);
  doc["soundEnabled"] = static_cast<bool>(soundAlertEnabled);
  doc["rssi"]         = WiFi.RSSI();

  char jsonBuffer[256];
  size_t len = serializeJson(doc, jsonBuffer, sizeof(jsonBuffer));

  if (len == 0 || len >= sizeof(jsonBuffer)) {
    Serial.println(F("[MQTT] Error: Telemetry JSON serialization failed."));
    return;
  }

  Serial.print(F("[MQTT TX] "));
  Serial.println(jsonBuffer);

  if (!mqttClient.publish(TOPIC_TELEMETRY, jsonBuffer)) {
    Serial.println(F("[MQTT] Warning: Publish to telemetry topic failed."));
  }
}

// =============================================================================
// MQTT BIDIRECTIONAL CONTROL SUBSCRIBER
// =============================================================================
void mqttCallback(char* topic, byte* payload, unsigned int length) {
  (void)topic;

  if (payload == nullptr || length == 0) {
    Serial.println(F("[MQTT RX] Ignored empty control payload."));
    return;
  }

  // Guard stack buffer against oversized payloads to prevent heap crashes
  char msgBuf[256];
  if (length >= sizeof(msgBuf)) {
    Serial.println(F("[MQTT RX] Error: Payload exceeds 255-byte buffer limit."));
    return;
  }

  memcpy(msgBuf, payload, length);
  msgBuf[length] = '\0';

  Serial.print(F("[MQTT RX] "));
  Serial.println(msgBuf);

  StaticJsonDocument<256> doc;
  DeserializationError err = deserializeJson(doc, msgBuf);
  if (err) {
    Serial.print(F("[MQTT RX] Malformed JSON ignored: "));
    Serial.println(err.c_str());
    return;
  }

  if (!doc["command"].is<const char*>()) {
    Serial.println(F("[MQTT RX] Missing or invalid 'command' string."));
    return;
  }

  const char* cmd = doc["command"];

  if (strcmp(cmd, "SILENCE") == 0) {
    alertLatched = false;
    alertSilenced = true;
    testAlarmActive = false;
    remoteAlertActive = false;
    setAlarmOutputs(false);
    Serial.println(F("[CONTROL] Alarm SILENCED and latch cleared."));
    publishTelemetry();
  } else if (strcmp(cmd, "SET_THRESHOLD") == 0) {
    if (doc.containsKey("value")) {
      soundThreshold = constrain(doc["value"].as<int>(), 0, 1023);
      Serial.print(F("[CONTROL] soundThreshold updated -> "));
      Serial.println(soundThreshold);
      publishTelemetry();
    } else {
      Serial.println(F("[CONTROL] SET_THRESHOLD missing 'value' field."));
    }
  } else if (strcmp(cmd, "SET_VIBRATION_TRIGGER") == 0) {
    if (doc["enabled"].is<bool>()) {
      vibAlertEnabled = doc["enabled"].as<bool>();
      Serial.print(F("[CONTROL] vibEnabled updated -> "));
      Serial.println(vibAlertEnabled ? F("true") : F("false"));
      publishTelemetry();
    } else {
      Serial.println(F("[CONTROL] SET_VIBRATION_TRIGGER missing 'enabled' boolean."));
    }
  } else if (strcmp(cmd, "SET_CONFIG") == 0) {
    bool updated = false;
    if (doc["soundEnabled"].is<bool>()) {
      soundAlertEnabled = doc["soundEnabled"].as<bool>();
      updated = true;
    }
    if (doc["vibEnabled"].is<bool>()) {
      vibAlertEnabled = doc["vibEnabled"].as<bool>();
      updated = true;
    }
    if (updated) {
      Serial.print(F("[CONTROL] Config updated -> soundEnabled="));
      Serial.print(soundAlertEnabled ? F("true") : F("false"));
      Serial.print(F(", vibEnabled="));
      Serial.println(vibAlertEnabled ? F("true") : F("false"));
      publishTelemetry();
    } else {
      Serial.println(F("[CONTROL] SET_CONFIG received without valid boolean flags."));
    }
  } else if (strcmp(cmd, "TEST_ALARM") == 0) {
    testAlarmActive = true;
    testAlarmStartMs = millis();
    setAlarmOutputs(true);
    Serial.println(F("[CONTROL] TEST_ALARM activated -> 1-second actuator test ON."));
    publishTelemetry();
  } else if (strcmp(cmd, "SIM_ALERT") == 0) {
    if (doc["active"].is<bool>()) {
      remoteAlertActive = doc["active"].as<bool>();
      bool outputActive = (alertLatched && !alertSilenced) || testAlarmActive || remoteAlertActive;
      setAlarmOutputs(outputActive);
      Serial.print(F("[CONTROL] SIM_ALERT -> "));
      Serial.println(remoteAlertActive ? F("ON (D4/D2 ACTIVE)") : F("OFF"));
    } else {
      Serial.println(F("[CONTROL] SIM_ALERT missing 'active' boolean."));
    }
  } else {
    Serial.print(F("[CONTROL] Unknown command ignored: "));
    Serial.println(cmd);
  }
}

// =============================================================================
// THINGSPEAK HISTORICAL HTTP LOGGER (16s INTERVAL)
// =============================================================================
void logToThingSpeak() {
  if (strlen(THINGSPEAK_API_KEY) == 0 ||
      strcmp(THINGSPEAK_API_KEY, "YOUR_THINGSPEAK_WRITE_API_KEY") == 0) {
    Serial.println(F("[ThingSpeak] Write API Key not configured; skipping HTTP upload."));
    return;
  }

  char url[192];
  snprintf(url, sizeof(url),
           "http://%s/update?api_key=%s&field1=%d&field2=%d&field3=%d",
           THINGSPEAK_HOST,
           THINGSPEAK_API_KEY,
           (currentSoundState == HIGH) ? 1 : 0,
           (currentVibState == HIGH) ? 1 : 0,
           alertLatched ? 1 : 0);

  WiFiClient tsClient;
  HTTPClient http;
  http.setTimeout(3000);

  if (http.begin(tsClient, url)) {
    int httpCode = http.GET();
    if (httpCode > 0) {
      String response = http.getString();
      Serial.print(F("[ThingSpeak] HTTP "));
      Serial.print(httpCode);
      Serial.print(F(" | Entry ID: "));
      Serial.println(response);
    } else {
      Serial.print(F("[ThingSpeak] HTTP GET failed: "));
      Serial.println(http.errorToString(httpCode));
    }
    http.end();
  } else {
    Serial.println(F("[ThingSpeak] Unable to initialize HTTP connection."));
  }
}
