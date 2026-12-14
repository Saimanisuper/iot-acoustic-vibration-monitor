#ifndef CONFIG_H
#define CONFIG_H

#include <Arduino.h>

// =============================================================================
// 1. WI-FI CREDENTIALS (2.4 GHz Network Required for ESP8266)
// =============================================================================
constexpr char WIFI_SSID[]     = "YOUR_2_4GHZ_WIFI_SSID";
constexpr char WIFI_PASSWORD[] = "YOUR_WIFI_PASSWORD";

// =============================================================================
// 2. MQTT BROKER & TOPIC CONFIGURATION (Synced with dashboard/index.html)
// =============================================================================
constexpr char     MQTT_BROKER[]       = "broker.hivemq.com";
constexpr uint16_t MQTT_PORT           = 1883;
constexpr char     MQTT_TOPIC_PREFIX[] = "iot/acoustic-vibration/node01";
constexpr char     TOPIC_TELEMETRY[]   = "iot/acoustic-vibration/node01/telemetry";
constexpr char     TOPIC_CONTROL[]     = "iot/acoustic-vibration/node01/control";
constexpr char     TOPIC_STATUS[]      = "iot/acoustic-vibration/node01/status";

// Default runtime acoustic threshold (0 - 1023)
constexpr int      DEFAULT_SOUND_THRESHOLD = 600;

// =============================================================================
// 3. THINGSPEAK CLOUD LOGGING CONFIGURATION
// =============================================================================
constexpr char THINGSPEAK_API_KEY[] = "YOUR_THINGSPEAK_WRITE_API_KEY";
constexpr char THINGSPEAK_HOST[]    = "api.thingspeak.com";

// =============================================================================
// 4. HARDWARE PINOUT SPECIFICATION (IMMUTABLE)
// =============================================================================
// SW-420 Digital Vibration Sensor: VCC -> 3V3, GND -> GND, DO -> D1 (GPIO 5)
constexpr uint8_t PIN_VIBRATION = D1;  // GPIO 5 (HIGH = vibration triggered)

// 3-Pin LM393 Sound Module: VCC -> 3V3, GND -> GND, OUT -> D5 (GPIO 14)
constexpr uint8_t PIN_SOUND     = D5;  // GPIO 14 (HIGH = sound threshold exceeded)

// NodeMCU Onboard Blue LED: D4 (GPIO 2, Active-LOW: LOW = ON, HIGH = OFF)
constexpr uint8_t PIN_ALARM_LED = D4;  // GPIO 2

// Optional External 5V Active Buzzer: D2 (GPIO 4, Active-HIGH: HIGH = ON, LOW = OFF)
// Set ENABLE_EXTERNAL_BUZZER to true to mirror the alarm state onto D2.
constexpr uint8_t PIN_BUZZER             = D2;  // GPIO 4
constexpr bool    ENABLE_EXTERNAL_BUZZER = true;

// =============================================================================
// 5. NON-BLOCKING TIMING CONSTANTS (milliseconds)
// =============================================================================
constexpr unsigned long SENSOR_POLL_INTERVAL_MS  = 50;     // 20 Hz edge safety loop
constexpr unsigned long MQTT_PUBLISH_INTERVAL_MS = 1000;   // 1 Hz live telemetry
constexpr unsigned long THINGSPEAK_INTERVAL_MS   = 16000;  // 16s (>15s ThingSpeak free-tier limit)
constexpr unsigned long RECONNECT_INTERVAL_MS    = 5000;   // 5s Wi-Fi / MQTT retry interval
constexpr unsigned long WIFI_BOOT_TIMEOUT_MS     = 8000;   // Max 8s Wi-Fi wait at boot
constexpr unsigned long TEST_ALARM_DURATION_MS   = 1000;   // 1s actuator test cycle

#endif // CONFIG_H
