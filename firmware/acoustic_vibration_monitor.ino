/*
 * =========================================================================================
 * PROJECT: IoT Acoustic & Vibration Alert System (Industry 4.0 - Option B)
 * TARGET HARDWARE: NodeMCU v3 / Amica (ESP8266 ESP-12E)
 * DUAL-PROTOCOL ARCHITECTURE:
 *   1. MQTT: Low-latency telemetry (<prefix>/telemetry) and bidirectional control (<prefix>/control)
 *   2. HTTP: Rate-limited periodic cloud logging to ThingSpeak (>= 16,000ms interval)
 *   3. Edge Autonomy: 50ms local safety loop with hardware buzzer alerting independent of network
 * =========================================================================================
 * WIRING PINOUT:
 *   - SW-420 Vibration Sensor: VCC -> 3V3, GND -> GND, DO -> D1 (GPIO 5)
 *   - KY-038 Sound Sensor:     VCC -> 3V3, GND -> GND, A0 -> A0 (ADC0, 0-1023)
 *   - Active Buzzer / LED:     +   -> D2 (GPIO 4), - -> GND
 * =========================================================================================
 */

#include <ESP8266WiFi.h>
#include <PubSubClient.h>
#include <ESP8266HTTPClient.h>
#include <WiFiClient.h>
#include <ArduinoJson.h>

// ==========================================
// 1. CONFIGURATION & NETWORK CREDENTIALS
// ==========================================
const char* WIFI_SSID            = "YOUR_2_4GHZ_WIFI_SSID";      // Replace with your 2.4GHz Wi-Fi SSID
const char* WIFI_PASSWORD        = "YOUR_WIFI_PASSWORD";         // Replace with your Wi-Fi Password

// MQTT Broker Configuration (Default: HiveMQ Public Broker)
const char* MQTT_BROKER          = "broker.hivemq.com";
const uint16_t MQTT_PORT         = 1883;
const char* MQTT_TOPIC_PREFIX    = "nhce/ind4/optionb/node01";   // Change to your unique group/device topic

// ThingSpeak Cloud Logging Configuration
const char* THINGSPEAK_API_KEY   = "YOUR_THINGSPEAK_WRITE_API_KEY"; // 16-character Write API Key
const char* THINGSPEAK_HOST      = "api.thingspeak.com";

// ==========================================
// 2. HARDWARE PIN DEFINITIONS
// ==========================================
constexpr uint8_t PIN_VIBRATION  = D1;  // GPIO 5: SW-420 Digital Output (HIGH = vibration detected)
constexpr uint8_t PIN_BUZZER     = D2;  // GPIO 4: Active Buzzer / Warning Actuator (Active-HIGH)
constexpr uint8_t PIN_ALARM_LED  = D4;  // GPIO 2: Onboard Blue LED (Active-LOW: LOW = ON, HIGH = OFF)
constexpr uint8_t PIN_SOUND_ADC  = A0;  // ADC0:   KY-038 Analog Sound Output (0 - 1023)

// ==========================================
// 3. TIMING CONSTANTS (Non-blocking millis)
// ==========================================
constexpr unsigned long SAFETY_LOOP_INTERVAL_MS = 50;     // Local edge sensor sampling & safety logic (20 Hz)
constexpr unsigned long TELEMETRY_INTERVAL_MS   = 1000;   // MQTT real-time telemetry publishing (1 Hz)
constexpr unsigned long CLOUD_LOG_INTERVAL_MS   = 16000;  // ThingSpeak cloud logging (strict >= 15s limit)
constexpr unsigned long RECONNECT_INTERVAL_MS   = 5000;   // Wi-Fi / MQTT non-blocking reconnect backoff
constexpr unsigned long TEST_ALARM_DURATION_MS  = 1000;   // Actuator test cycle duration (1 second)

// ==========================================
// 4. RUNTIME SYSTEM STATE VARIABLES
// ==========================================
// Configurable thresholds & parameters (modifiable over MQTT at runtime)
int soundThreshold               = 600;   // Default ADC acoustic threshold (0 - 1023)
bool vibrationTriggerEnabled     = true;  // Flag to enable/disable vibration triggering

// Safety & Actuator State
bool alertLatched                = false; // Latches TRUE on fault detection
bool alertSilenced               = false; // Silences active buzzer for current fault cycle
bool testAlarmActive             = false; // Non-blocking actuator test flag
bool remoteAlertActive           = false; // Remote simulator alert mirror flag
unsigned long testAlarmStartTime = 0;     // Timestamp when test alarm started

// Current Sensor Readings
int currentSoundLevel            = 0;     // Raw analog reading from KY-038
int currentVibrationState        = LOW;   // Digital reading from SW-420

// Non-blocking Timer Markers
unsigned long lastSafetyLoopTime = 0;
unsigned long lastTelemetryTime  = 0;
unsigned long lastCloudLogTime   = 0;
unsigned long lastReconnectTime  = 0;

// Topic Buffers
char topicTelemetry[96];
char topicControl[96];
char topicStatus[96];

// Network Clients
WiFiClient espClient;
PubSubClient mqttClient(espClient);

// ==========================================
// 5. HELPER FUNCTION DECLARATIONS
// ==========================================
void setupPins();
void setAlarmOutputs(bool active);
void initTopics();
void setupWiFiNonBlocking();
void checkNetworkConnections();
void mqttCallback(char* topic, byte* payload, unsigned int length);
void runEdgeSafetyLoop();
void publishTelemetry();
void logToThingSpeak();
void handleTestAlarmTimer();

// ==========================================
// 6. SETUP ROUTINE
// ==========================================
void setup() {
  Serial.begin(115200);
  delay(100); // Brief hardware UART settling delay
  Serial.println();
  Serial.println(F("=================================================="));
  Serial.println(F(" IoT Acoustic & Vibration Alert System (Option B) "));
  Serial.println(F(" NodeMCU ESP8266 Dual-Protocol Industrial Firmware"));
  Serial.println(F("=================================================="));

  setupPins();
  initTopics();

  // Configure MQTT
  mqttClient.setServer(MQTT_BROKER, MQTT_PORT);
  mqttClient.setCallback(mqttCallback);
  mqttClient.setBufferSize(512); // Ensure buffer accommodates JSON payloads

  // Start Wi-Fi connection attempt in station mode
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.print(F("[WiFi] Initializing connection to SSID: "));
  Serial.println(WIFI_SSID);

  // Give Wi-Fi an initial brief non-blocking attempt (max 3 seconds)
  // Even if Wi-Fi fails, edge autonomy starts immediately!
  unsigned long startWait = millis();
  while (WiFi.status() != WL_CONNECTED && (millis() - startWait < 3000)) {
    delay(100);
    Serial.print('.');
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.print(F("[WiFi] Connected! IP: "));
    Serial.println(WiFi.localIP());
  } else {
    Serial.println(F("[WiFi] Not yet connected. Edge autonomy running offline; will retry in background."));
  }

  // Actuator power-on chirp confirmation (100ms)
  setAlarmOutputs(true);
  delay(100);
  setAlarmOutputs(false);

  Serial.println(F("[System] Boot complete. Autonomous Edge Safety Loop active."));
}

// ==========================================
// 7. MAIN RUNTIME LOOP (ZERO BLOCKING DELAYS)
// ==========================================
void loop() {
  unsigned long now = millis();

  // --- Task 1: Autonomous Edge Safety Loop (Every 50ms) ---
  if (now - lastSafetyLoopTime >= SAFETY_LOOP_INTERVAL_MS) {
    lastSafetyLoopTime = now;
    runEdgeSafetyLoop();
  }

  // --- Task 2: Actuator Test Alarm Timer Management ---
  handleTestAlarmTimer();

  // --- Task 3: Non-blocking Network Health & Reconnection ---
  checkNetworkConnections();

  // --- Task 4: MQTT Message Processing Client Loop ---
  if (mqttClient.connected()) {
    mqttClient.loop();
  }

  // --- Task 5: MQTT Real-time Telemetry (Every 1,000ms) ---
  if (now - lastTelemetryTime >= TELEMETRY_INTERVAL_MS) {
    lastTelemetryTime = now;
    publishTelemetry();
  }

  // --- Task 6: ThingSpeak Periodic Cloud Logging (Every 16,000ms) ---
  if (now - lastCloudLogTime >= CLOUD_LOG_INTERVAL_MS) {
    lastCloudLogTime = now;
    logToThingSpeak();
  }
}

// ==========================================
// 8. PIN & HARDWARE INITIALIZATION
// ==========================================
void setupPins() {
  pinMode(PIN_VIBRATION, INPUT);
  pinMode(PIN_BUZZER, OUTPUT);
  pinMode(PIN_ALARM_LED, OUTPUT);
  pinMode(PIN_SOUND_ADC, INPUT);

  // Guarantee buzzer and onboard blue LED are OFF at initial boot
  setAlarmOutputs(false);
}

void setAlarmOutputs(bool active) {
  digitalWrite(PIN_BUZZER, active ? HIGH : LOW);     // Active-HIGH external buzzer on D2
  digitalWrite(PIN_ALARM_LED, active ? LOW : HIGH);  // Active-LOW onboard blue LED on D4
}

void initTopics() {
  snprintf(topicTelemetry, sizeof(topicTelemetry), "%s/telemetry", MQTT_TOPIC_PREFIX);
  snprintf(topicControl,   sizeof(topicControl),   "%s/control",   MQTT_TOPIC_PREFIX);
  snprintf(topicStatus,    sizeof(topicStatus),    "%s/status",    MQTT_TOPIC_PREFIX);

  Serial.print(F("[MQTT] Telemetry Topic: ")); Serial.println(topicTelemetry);
  Serial.print(F("[MQTT] Control Topic:   ")); Serial.println(topicControl);
}

// ==========================================
// 9. EDGE SAFETY LOGIC (RUNS OFFLINE & ONLINE)
// ==========================================
void runEdgeSafetyLoop() {
  // Read sensor inputs directly
  currentSoundLevel = analogRead(PIN_SOUND_ADC);
  currentVibrationState = digitalRead(PIN_VIBRATION);

  // Evaluate Fault Triggers
  bool soundExceeded = (currentSoundLevel > soundThreshold);
  bool vibrationTriggered = (vibrationTriggerEnabled && (currentVibrationState == HIGH));
  bool faultPresent = soundExceeded || vibrationTriggered;

  if (faultPresent) {
    if (!alertLatched && !alertSilenced) {
      // First detection of a new fault condition
      alertLatched = true;
      Serial.println(F("[SAFETY ALERT] Fault Condition Detected!"));
      if (soundExceeded) {
        Serial.printf(" -> Reason: Sound Spike (%d > %d)\n", currentSoundLevel, soundThreshold);
      }
      if (vibrationTriggered) {
        Serial.println(F(" -> Reason: Vibration Sensor Triggered (HIGH)"));
      }
    }

    // Actuate buzzer & onboard blue LED if latched and not silenced (or if test/remote mirror is active)
    if ((alertLatched && !alertSilenced) || testAlarmActive || remoteAlertActive) {
      setAlarmOutputs(true);
    } else {
      setAlarmOutputs(false);
    }
  } else {
    // Normal healthy condition restored
    if (alertLatched || alertSilenced) {
      Serial.println(F("[SAFETY] Conditions normalized. Normal state restored."));
      alertLatched = false;
      alertSilenced = false;
    }

    // Keep outputs off unless a manual hardware test or remote simulator alert is active
    if (!testAlarmActive && !remoteAlertActive) {
      setAlarmOutputs(false);
    }
  }
}

// ==========================================
// 10. TEST ALARM TIMER HANDLER
// ==========================================
void handleTestAlarmTimer() {
  if (testAlarmActive) {
    if (millis() - testAlarmStartTime >= TEST_ALARM_DURATION_MS) {
      testAlarmActive = false;
      if (!(alertLatched && !alertSilenced) && !remoteAlertActive) {
        setAlarmOutputs(false);
      }
      Serial.println(F("[ACTUATOR] Test Alarm Cycle Concluded."));
      publishTelemetry();
    }
  }
}

// ==========================================
// 11. NETWORK MONITORING & RECONNECTION
// ==========================================
void checkNetworkConnections() {
  unsigned long now = millis();
  if (now - lastReconnectTime < RECONNECT_INTERVAL_MS) {
    return; // Rate-limit reconnection checks to avoid CPU hogging
  }
  lastReconnectTime = now;

  // Step A: Check Wi-Fi
  if (WiFi.status() != WL_CONNECTED) {
    // Wi-Fi is disconnected; trigger background reconnection attempt
    Serial.println(F("[WiFi] Disconnected. Reconnecting..."));
    WiFi.reconnect();
    return;
  }

  // Step B: Check MQTT if Wi-Fi is connected
  if (!mqttClient.connected()) {
    Serial.println(F("[MQTT] Disconnected. Attempting broker connection..."));
    
    // Generate randomized Client ID to prevent collision on public broker
    String clientId = "ESP8266-OptionB-" + String(ESP.getChipId(), HEX) + "-" + String(random(1000, 9999));
    
    // Last Will and Testament (LWT) published automatically if node crashes/disconnects
    const char* willTopic = topicStatus;
    const char* willMessage = "offline";
    uint8_t willQos = 0;
    bool willRetain = true;

    if (mqttClient.connect(clientId.c_str(), willTopic, willQos, willRetain, willMessage)) {
      Serial.print(F("[MQTT] Connected as client: "));
      Serial.println(clientId);

      // Publish Online status
      mqttClient.publish(topicStatus, "online", true);

      // Subscribe to bidirectional control topic
      mqttClient.subscribe(topicControl);
      Serial.print(F("[MQTT] Subscribed to control topic: "));
      Serial.println(topicControl);

      // Publish initial state immediately
      publishTelemetry();
    } else {
      Serial.printf("[MQTT] Connection failed, rc=%d. Will retry in %lu ms.\n", mqttClient.state(), RECONNECT_INTERVAL_MS);
    }
  }
}

// ==========================================
// 12. MQTT TELEMETRY PUBLISHER (1 Hz)
// ==========================================
void publishTelemetry() {
  if (!mqttClient.connected()) {
    return;
  }

  StaticJsonDocument<256> doc;
  doc["sound"]        = currentSoundLevel;
  doc["vibration"]    = currentVibrationState;
  doc["threshold"]    = soundThreshold;
  doc["alertActive"]  = (alertLatched || testAlarmActive || remoteAlertActive);
  doc["silenced"]     = alertSilenced;
  doc["uptimeSec"]    = (unsigned long)(millis() / 1000ULL);
  doc["vibEnabled"]   = vibrationTriggerEnabled;

  char jsonBuffer[256];
  serializeJson(doc, jsonBuffer);

  bool success = mqttClient.publish(topicTelemetry, jsonBuffer);
  if (!success) {
    Serial.println(F("[MQTT] Warning: Telemetry publish buffer overflow or send failure."));
  }
}

// ==========================================
// 13. MQTT BIDIRECTIONAL CONTROL SUBSCRIBER
// ==========================================
void mqttCallback(char* topic, byte* payload, unsigned int length) {
  Serial.print(F("[MQTT Callback] Message arrived on: "));
  Serial.println(topic);

  if (payload == nullptr || length == 0) {
    return;
  }

  // Copy payload into bounded stack buffer safely
  char payloadStr[256];
  if (length >= sizeof(payloadStr)) {
    Serial.println(F("[MQTT] Error: Incoming payload exceeds 255-byte buffer."));
    return;
  }
  memcpy(payloadStr, payload, length);
  payloadStr[length] = '\0';
  Serial.print(F(" Payload: "));
  Serial.println(payloadStr);

  StaticJsonDocument<256> doc;
  DeserializationError error = deserializeJson(doc, payloadStr);
  if (error) {
    Serial.print(F("[MQTT] JSON parse failed: "));
    Serial.println(error.f_str());
    return;
  }

  const char* command = doc["command"];
  if (command == nullptr) {
    Serial.println(F("[MQTT] Invalid packet: 'command' field missing."));
    return;
  }

  // --- Command 1: SILENCE ALARM ---
  if (strcmp(command, "SILENCE") == 0) {
    alertLatched = false;
    alertSilenced = true;
    testAlarmActive = false;
    remoteAlertActive = false;
    setAlarmOutputs(false);
    Serial.println(F("[COMMAND] ALARM SILENCED via MQTT dashboard command."));
    publishTelemetry(); // Transmit immediate feedback to dashboard
  }

  // --- Command 2: SET SOUND THRESHOLD ---
  else if (strcmp(command, "SET_THRESHOLD") == 0) {
    if (doc.containsKey("value")) {
      int newThreshold = doc["value"].as<int>();
      soundThreshold = constrain(newThreshold, 0, 1023);
      Serial.printf("[COMMAND] soundThreshold updated to: %d\n", soundThreshold);
      publishTelemetry(); // Transmit immediate feedback
    } else {
      Serial.println(F("[COMMAND] SET_THRESHOLD failed: missing 'value' key."));
    }
  }

  // --- Command 3: HARDWARE TEST ALARM ---
  else if (strcmp(command, "TEST_ALARM") == 0) {
    Serial.println(F("[COMMAND] Executing 1-second Actuator Test Buzz..."));
    testAlarmActive = true;
    testAlarmStartTime = millis();
    setAlarmOutputs(true);
    publishTelemetry();
  }

  // --- Command 4: TOGGLE VIBRATION DETECTION ---
  else if (strcmp(command, "SET_VIBRATION_TRIGGER") == 0) {
    if (doc.containsKey("enabled")) {
      vibrationTriggerEnabled = doc["enabled"].as<bool>();
      Serial.printf("[COMMAND] vibrationTriggerEnabled set to: %s\n", vibrationTriggerEnabled ? "TRUE" : "FALSE");
      publishTelemetry();
    }
  }

  // --- Command 5: MIRROR SIMULATED ALERT ---
  else if (strcmp(command, "SIM_ALERT") == 0) {
    if (doc.containsKey("active")) {
      remoteAlertActive = doc["active"].as<bool>();
      bool outputActive = (alertLatched && !alertSilenced) || testAlarmActive || remoteAlertActive;
      setAlarmOutputs(outputActive);
      Serial.printf("[COMMAND] SIM_ALERT -> %s\n", remoteAlertActive ? "ON" : "OFF");
    }
  }

  else {
    Serial.print(F("[COMMAND] Unknown command received: "));
    Serial.println(command);
  }
}

// ==========================================
// 14. THINGSPEAK HTTP CLOUD LOGGER (16s rate limit)
// ==========================================
void logToThingSpeak() {
  // Validate network readiness and API key configuration
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println(F("[HTTP ThingSpeak] Skipped: Wi-Fi offline."));
    return;
  }

  if (strlen(THINGSPEAK_API_KEY) == 0 || strcmp(THINGSPEAK_API_KEY, "YOUR_THINGSPEAK_WRITE_API_KEY") == 0) {
    Serial.println(F("[HTTP ThingSpeak] Notice: API Key not configured. Skipping cloud upload."));
    return;
  }

  WiFiClient client;
  HTTPClient http;

  // Construct REST API URL with Field mapping:
  //   field1 = Sound Level (0-1023)
  //   field2 = Vibration State (0 or 1)
  //   field3 = Alert Latched Status (0 or 1)
  //   field4 = Current Sound Threshold (0-1023)
  String url = "http://" + String(THINGSPEAK_HOST) + "/update?api_key=" + String(THINGSPEAK_API_KEY)
             + "&field1=" + String(currentSoundLevel)
             + "&field2=" + String(currentVibrationState)
             + "&field3=" + String(alertLatched ? 1 : 0)
             + "&field4=" + String(soundThreshold);

  Serial.println(F("[HTTP ThingSpeak] Dispatching periodic telemetry..."));
  http.begin(client, url);
  int httpCode = http.GET();

  if (httpCode > 0) {
    if (httpCode == HTTP_CODE_OK) {
      String payload = http.getString();
      Serial.printf("[HTTP ThingSpeak] Success! Entry ID: %s (HTTP %d)\n", payload.c_str(), httpCode);
    } else {
      Serial.printf("[HTTP ThingSpeak] Server responded with code: %d\n", httpCode);
    }
  } else {
    Serial.printf("[HTTP ThingSpeak] Connection failed, error: %s\n", http.errorToString(httpCode).c_str());
  }

  http.end(); // Gracefully release connection resources
}
