#include "BlindsApp.h"

#include <Arduino.h>
#include <WiFi.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <Preferences.h>
#include <LittleFS.h>
#include <SPI.h>
#include <FS.h>
#include <Update.h>
#include <Update.h>
#include <esp_system.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <freertos/semphr.h>

#if __has_include(<esp_arduino_version.h>)
#include <esp_arduino_version.h>
#endif
#ifndef ESP_ARDUINO_VERSION_MAJOR
#define ESP_ARDUINO_VERSION_MAJOR 2
#endif

#if ESP_ARDUINO_VERSION_MAJOR >= 3
#include "esp32-hal-rmt.h"
using RmtSymbol = rmt_data_t;
#else
#include <driver/rmt.h>
using RmtSymbol = rmt_item32_t;
#endif

#include "CC1101Radio.h"
#include "ModbusRtuServer.h"
#include "factory_profiles.h"

// ============================================================================
// Hardware configuration: classic 30/38-pin ESP32 Dev Module / WROOM-32
// ============================================================================
static constexpr int PIN_CC1101_CS   = 21;
static constexpr int PIN_CC1101_SCK  = 17;
static constexpr int PIN_CC1101_MISO = 16;
static constexpr int PIN_CC1101_MOSI = 2;
static constexpr int PIN_CC1101_GDO2 = 26; // raw RX output from CC1101
static constexpr int PIN_CC1101_GDO0 = 5;  // raw TX input into CC1101
static constexpr int PIN_RS485_RX = 32;
static constexpr int PIN_RS485_TX = 33;
static constexpr uint32_t MODBUS_BAUD = 9600;
static constexpr uint8_t MODBUS_SLAVE_ID = 1;

// GPIO2 is now the CC1101 MOSI line, so the optional physical activity
// indicator is moved to GPIO4. If no LED is connected, the web indicator works.
static constexpr int PIN_STATUS_LED = 4;
static constexpr bool STATUS_LED_ACTIVE_HIGH = true;

static constexpr uint32_t RF_FREQUENCY_HZ = 433920000UL;
static constexpr uint8_t RF_PA_VALUE = 0xC0;

// ============================================================================
// Open captive Wi-Fi portal
// ============================================================================
static constexpr char AP_SSID[] = "ESP32-Blinds-433";
static const IPAddress AP_IP(192, 168, 4, 1);
static const IPAddress AP_GATEWAY(192, 168, 4, 1);
static const IPAddress AP_SUBNET(255, 255, 255, 0);
static constexpr uint16_t DNS_PORT = 53;

// ============================================================================
// Recording limits
// ============================================================================
static constexpr uint8_t PROFILE_COUNT = 8;
static constexpr uint8_t COMMAND_COUNT = 4;
static constexpr uint16_t MAX_PULSES = 1600;
static constexpr uint16_t MIN_VALID_PULSES = 20;
static constexpr uint32_t MIN_PULSE_US = 60;
static constexpr uint32_t BURST_END_SILENCE_US = 28000;
static constexpr uint32_t LEARN_TIMEOUT_MS = 30000;
static constexpr uint8_t LEARN_SAMPLE_COUNT = 3;
static constexpr uint8_t LEARN_TOLERANCE_PERCENT = 18;
static constexpr uint32_t FILE_MAGIC = 0x33465242UL; // "BRF3"
static constexpr uint16_t FILE_VERSION = 1;

#if ESP_ARDUINO_VERSION_MAJOR < 3
static constexpr rmt_channel_t TX_RMT_CHANNEL = RMT_CHANNEL_0;
#endif

static bool executeModbusCommand(uint8_t profileIndex, uint8_t command);
static uint16_t readModbusRegister(uint16_t address);

CC1101Radio radio(PIN_CC1101_CS, PIN_CC1101_GDO0, PIN_CC1101_GDO2);
Preferences preferences;
DNSServer dnsServer;
WebServer server(80);
HardwareSerial rs485Serial(2);
ModbusRtuServer modbus(
    rs485Serial,
    MODBUS_SLAVE_ID,
    executeModbusCommand,
    readModbusRegister);

SemaphoreHandle_t stateMutex = nullptr;
SemaphoreHandle_t radioMutex = nullptr;
portMUX_TYPE captureMux = portMUX_INITIALIZER_UNLOCKED;

// ============================================================================
// Models
// ============================================================================
enum class CommandSlot : uint8_t {
    Up = 0,
    Stop = 1,
    Down = 2,
    P2 = 3,
    None = 255
};

enum class BindingStage : uint8_t {
    Idle = 0,
    StartDelay,
    P2Hold1,
    Pause1,
    P2Hold2,
    Pause2,
    DirectionHold,
    Complete,
    Cancelled,
    Error
};

struct StoredBurst {
    bool valid = false;
    uint16_t count = 0;
    int16_t pulses[MAX_PULSES]{}; // positive=HIGH, negative=LOW, duration in us
};

struct __attribute__((packed)) BurstFileHeader {
    uint32_t magic;
    uint16_t version;
    uint16_t count;
    uint32_t checksum;
};

struct BindingConfig {
    uint32_t startDelayMs = 0;
    uint32_t p2Hold1Ms = 120;
    uint32_t pauseAfterP21Ms = 500;
    uint32_t p2Hold2Ms = 120;
    uint32_t pauseAfterP22Ms = 500;
    uint32_t directionHoldMs = 120;
    uint32_t repeatGapMs = 30;
    CommandSlot direction = CommandSlot::Up;
};

// Active profile is kept in RAM; all profiles are stored in LittleFS.
static StoredBurst activeCommands[COMMAND_COUNT];
static StoredBurst ioBurst;
static String profileNames[PROFILE_COUNT];
static uint8_t profileCommandMasks[PROFILE_COUNT]{};
static uint8_t activeProfile = 0;
static BindingConfig bindingConfig;

// Capture state shared with ISR.
static volatile int16_t capturePulses[MAX_PULSES];
static volatile uint16_t captureCount = 0;
static volatile uint32_t lastEdgeUs = 0;
static volatile int8_t lastLevel = LOW;
static volatile bool captureStarted = false;
static volatile bool captureOverflow = false;
static volatile uint16_t captureResets = 0;
static volatile bool captureArmed = false;
static volatile bool receiverEnabled = false;
static volatile bool burstPending = false;
static volatile uint32_t captureShortPulses = 0;
static CommandSlot learnTarget = CommandSlot::None;
static uint32_t learnStartedMs = 0;
static StoredBurst learnSamples[LEARN_SAMPLE_COUNT];
static uint8_t learnSamplesAccepted = 0;
static StoredBurst lastObservedBurst;
static bool snifferActive = false;
static String lastCaptureDiagnostic = "Трафик ещё не принят";

static RmtSymbol rmtSymbols[(MAX_PULSES + 1) / 2 + 1];
static bool rmtReady = false;
static bool radioReady = false;
static bool filesystemReady = false;
static bool otaInProgress = false;
static bool otaSucceeded = false;
static uint32_t otaRestartAtMs = 0;
static bool wifiEnabled = false;
static uint32_t wifiDisableAtMs = 0;
static bool txInvert = false;
static volatile bool radioBusy = false;
static volatile bool bindingActive = false;
static volatile bool bindingCancelRequested = false;
static volatile bool bindingPreviewOnly = false;
static volatile BindingStage bindingStage = BindingStage::Idle;
static volatile uint8_t bindingStepIndex = 0;
static volatile uint32_t bindingStageStartedMs = 0;
static volatile uint32_t bindingStageDurationMs = 0;
static String lastEvent = "Запуск...";
static uint8_t modbusLastProfile = 0;
static uint8_t modbusLastCommand = 0;
static uint8_t modbusLastResult = 0;
static uint8_t modbusLastCommandPerProfile[PROFILE_COUNT]{};

// ============================================================================
// Small helpers
// ============================================================================
static const char* slotKey(CommandSlot slot) {
    switch (slot) {
        case CommandSlot::Up: return "up";
        case CommandSlot::Stop: return "stop";
        case CommandSlot::Down: return "down";
        case CommandSlot::P2: return "p2";
        default: return "none";
    }
}

static const char* slotNameRu(CommandSlot slot) {
    switch (slot) {
        case CommandSlot::Up: return "Вверх";
        case CommandSlot::Stop: return "Стоп";
        case CommandSlot::Down: return "Вниз";
        case CommandSlot::P2: return "P2 / PROG";
        default: return "Неизвестно";
    }
}

static const char* bindingStageKey(BindingStage stage) {
    switch (stage) {
        case BindingStage::StartDelay: return "start_delay";
        case BindingStage::P2Hold1: return "p2_1";
        case BindingStage::Pause1: return "pause_1";
        case BindingStage::P2Hold2: return "p2_2";
        case BindingStage::Pause2: return "pause_2";
        case BindingStage::DirectionHold: return "direction";
        case BindingStage::Complete: return "complete";
        case BindingStage::Cancelled: return "cancelled";
        case BindingStage::Error: return "error";
        default: return "idle";
    }
}

static String bindingStageLabel(BindingStage stage, CommandSlot direction) {
    switch (stage) {
        case BindingStage::StartDelay: return "Задержка перед началом";
        case BindingStage::P2Hold1: return "Нажатие P2 №1";
        case BindingStage::Pause1: return "Пауза после P2 №1";
        case BindingStage::P2Hold2: return "Нажатие P2 №2";
        case BindingStage::Pause2: return "Пауза после P2 №2";
        case BindingStage::DirectionHold: return String("Нажатие ") + slotNameRu(direction);
        case BindingStage::Complete: return "Последовательность завершена";
        case BindingStage::Cancelled: return "Последовательность остановлена";
        case BindingStage::Error: return "Ошибка последовательности";
        default: return "Готово";
    }
}

static void setStatusLed(bool on) {
    digitalWrite(PIN_STATUS_LED, STATUS_LED_ACTIVE_HIGH ? (on ? HIGH : LOW) : (on ? LOW : HIGH));
}

static void setBindingStage(BindingStage stage, uint32_t durationMs, uint8_t stepIndex) {
    bindingStage = stage;
    bindingStageDurationMs = durationMs;
    bindingStageStartedMs = millis();
    bindingStepIndex = stepIndex;
    const bool pressing = stage == BindingStage::P2Hold1 || stage == BindingStage::P2Hold2 || stage == BindingStage::DirectionHold;
    setStatusLed(pressing);
}

static int slotIndex(CommandSlot slot) {
    const uint8_t value = static_cast<uint8_t>(slot);
    return value < COMMAND_COUNT ? static_cast<int>(value) : -1;
}

static CommandSlot parseSlot(String value) {
    value.trim();
    value.toLowerCase();
    if (value == "up" || value == "u" || value == "вверх") return CommandSlot::Up;
    if (value == "stop" || value == "s" || value == "стоп") return CommandSlot::Stop;
    if (value == "down" || value == "d" || value == "вниз") return CommandSlot::Down;
    if (value == "p2" || value == "prog" || value == "program") return CommandSlot::P2;
    return CommandSlot::None;
}

static uint32_t clampU32(long value, uint32_t minValue, uint32_t maxValue) {
    if (value < static_cast<long>(minValue)) return minValue;
    if (value > static_cast<long>(maxValue)) return maxValue;
    return static_cast<uint32_t>(value);
}

static void setEvent(const String& message) {
    if (stateMutex) xSemaphoreTake(stateMutex, portMAX_DELAY);
    lastEvent = message;
    if (stateMutex) xSemaphoreGive(stateMutex);
    Serial.println(message);
}

static String getEvent() {
    String value;
    if (stateMutex) xSemaphoreTake(stateMutex, portMAX_DELAY);
    value = lastEvent;
    if (stateMutex) xSemaphoreGive(stateMutex);
    return value;
}

static String jsonEscape(const String& value) {
    String out;
    out.reserve(value.length() + 12);
    for (size_t i = 0; i < value.length(); ++i) {
        const char c = value[i];
        switch (c) {
            case '\\': out += "\\\\"; break;
            case '"': out += "\\\""; break;
            case '\n': out += "\\n"; break;
            case '\r': break;
            case '\t': out += "\\t"; break;
            default:
                if (static_cast<uint8_t>(c) >= 0x20) out += c;
                break;
        }
    }
    return out;
}

static String cppEscape(const String& value) {
    String out;
    out.reserve(value.length() + 12);
    for (size_t i = 0; i < value.length(); ++i) {
        const char c = value[i];
        if (c == '\\' || c == '"') out += '\\';
        if (c == '\n') out += "\\n";
        else if (c != '\r') out += c;
    }
    return out;
}

static String commandPath(uint8_t profile, CommandSlot slot) {
    return String("/p") + String(profile + 1) + "_" + slotKey(slot) + ".rfb";
}

static String transactionPath(uint8_t profile, CommandSlot slot, const char* suffix) {
    return commandPath(profile, slot) + suffix;
}

static uint32_t burstDurationUs(const StoredBurst& burst) {
    uint64_t total = 0;
    for (uint16_t i = 0; i < burst.count; ++i) {
        const int32_t v = burst.pulses[i];
        total += static_cast<uint32_t>(v >= 0 ? v : -v);
    }
    return total > UINT32_MAX ? UINT32_MAX : static_cast<uint32_t>(total);
}

static uint16_t burstMinPulseUs(const StoredBurst& burst) {
    uint16_t result = UINT16_MAX;
    for (uint16_t i = 0; i < burst.count; ++i) {
        const int32_t value = burst.pulses[i];
        const uint16_t duration = static_cast<uint16_t>(value >= 0 ? value : -value);
        if (duration < result) result = duration;
    }
    return result == UINT16_MAX ? 0 : result;
}

static uint16_t burstMaxPulseUs(const StoredBurst& burst) {
    uint16_t result = 0;
    for (uint16_t i = 0; i < burst.count; ++i) {
        const int32_t value = burst.pulses[i];
        const uint16_t duration = static_cast<uint16_t>(value >= 0 ? value : -value);
        if (duration > result) result = duration;
    }
    return result;
}

static uint32_t fnv1a(const uint8_t* data, size_t length) {
    uint32_t hash = 2166136261UL;
    for (size_t i = 0; i < length; ++i) {
        hash ^= data[i];
        hash *= 16777619UL;
    }
    return hash;
}

// ============================================================================
// Base64: used for backups and factory_profiles.h
// ============================================================================
static constexpr char BASE64_TABLE[] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

static String base64Encode(const uint8_t* data, size_t length) {
    if (!data || length == 0) return String();
    String out;
    out.reserve(((length + 2) / 3) * 4);
    for (size_t i = 0; i < length; i += 3) {
        const uint32_t a = data[i];
        const uint32_t b = (i + 1 < length) ? data[i + 1] : 0;
        const uint32_t c = (i + 2 < length) ? data[i + 2] : 0;
        const uint32_t triple = (a << 16) | (b << 8) | c;
        out += BASE64_TABLE[(triple >> 18) & 0x3F];
        out += BASE64_TABLE[(triple >> 12) & 0x3F];
        out += (i + 1 < length) ? BASE64_TABLE[(triple >> 6) & 0x3F] : '=';
        out += (i + 2 < length) ? BASE64_TABLE[triple & 0x3F] : '=';
    }
    return out;
}

static int base64Value(char c) {
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (c == '+') return 62;
    if (c == '/') return 63;
    return -1;
}

static bool base64Decode(const String& input, uint8_t* output, size_t maxOutput, size_t& outputLength) {
    outputLength = 0;
    if (input.isEmpty()) return true;

    int quartet[4];
    uint8_t quartetCount = 0;
    for (size_t i = 0; i < input.length(); ++i) {
        const char c = input[i];
        if (c == ' ' || c == '\r' || c == '\n' || c == '\t') continue;
        if (c == '=') quartet[quartetCount++] = -2;
        else {
            const int value = base64Value(c);
            if (value < 0) return false;
            quartet[quartetCount++] = value;
        }

        if (quartetCount == 4) {
            if (quartet[0] < 0 || quartet[1] < 0) return false;
            const uint32_t triple =
                (static_cast<uint32_t>(quartet[0]) << 18) |
                (static_cast<uint32_t>(quartet[1]) << 12) |
                (static_cast<uint32_t>(quartet[2] < 0 ? 0 : quartet[2]) << 6) |
                static_cast<uint32_t>(quartet[3] < 0 ? 0 : quartet[3]);

            if (outputLength >= maxOutput) return false;
            output[outputLength++] = static_cast<uint8_t>((triple >> 16) & 0xFF);
            if (quartet[2] != -2) {
                if (outputLength >= maxOutput) return false;
                output[outputLength++] = static_cast<uint8_t>((triple >> 8) & 0xFF);
            }
            if (quartet[3] != -2) {
                if (outputLength >= maxOutput) return false;
                output[outputLength++] = static_cast<uint8_t>(triple & 0xFF);
            }
            quartetCount = 0;
        }
    }
    return quartetCount == 0;
}

// ============================================================================
// LittleFS storage
// ============================================================================
static bool saveBurstAtPath(const String& path, const StoredBurst& burst) {
    if (!filesystemReady || !burst.valid || burst.count == 0) return false;
    File file = LittleFS.open(path, "w");
    if (!file) return false;

    BurstFileHeader header{};
    header.magic = FILE_MAGIC;
    header.version = FILE_VERSION;
    header.count = burst.count;
    header.checksum = fnv1a(reinterpret_cast<const uint8_t*>(burst.pulses), burst.count * sizeof(int16_t));
    const size_t bytes = burst.count * sizeof(int16_t);
    const bool ok = file.write(reinterpret_cast<const uint8_t*>(&header), sizeof(header)) == sizeof(header) &&
                    file.write(reinterpret_cast<const uint8_t*>(burst.pulses), bytes) == bytes;
    file.close();
    if (!ok) LittleFS.remove(path);
    return ok;
}

static bool saveBurstToFile(uint8_t profile, CommandSlot slot, const StoredBurst& burst) {
    if (!filesystemReady || profile >= PROFILE_COUNT || slotIndex(slot) < 0 || !burst.valid || burst.count == 0) {
        return false;
    }
    const String path = commandPath(profile, slot);
    const String temporary = path + ".tmp";
    const String backup = path + ".bak";
    LittleFS.remove(temporary);
    if (!saveBurstAtPath(temporary, burst)) return false;
    LittleFS.remove(backup);
    if (LittleFS.exists(path) && !LittleFS.rename(path, backup)) {
        LittleFS.remove(temporary);
        return false;
    }
    if (LittleFS.rename(temporary, path)) {
        LittleFS.remove(backup);
        profileCommandMasks[profile] |= static_cast<uint8_t>(1U << slotIndex(slot));
        return true;
    }
    if (LittleFS.exists(backup)) LittleFS.rename(backup, path);
    LittleFS.remove(temporary);
    return false;
}

static bool loadBurstFromFile(uint8_t profile, CommandSlot slot, StoredBurst& burst) {
    burst = StoredBurst{};
    if (!filesystemReady || profile >= PROFILE_COUNT || slotIndex(slot) < 0) return false;

    File file = LittleFS.open(commandPath(profile, slot), "r");
    if (!file) return false;

    BurstFileHeader header{};
    if (file.read(reinterpret_cast<uint8_t*>(&header), sizeof(header)) != sizeof(header) ||
        header.magic != FILE_MAGIC || header.version != FILE_VERSION ||
        header.count == 0 || header.count > MAX_PULSES) {
        file.close();
        return false;
    }

    const size_t bytes = header.count * sizeof(int16_t);
    if (file.read(reinterpret_cast<uint8_t*>(burst.pulses), bytes) != bytes) {
        file.close();
        burst = StoredBurst{};
        return false;
    }
    file.close();

    const uint32_t actual = fnv1a(reinterpret_cast<const uint8_t*>(burst.pulses), bytes);
    if (actual != header.checksum) {
        burst = StoredBurst{};
        return false;
    }

    burst.valid = true;
    burst.count = header.count;
    return true;
}

static void eraseBurstFile(uint8_t profile, CommandSlot slot) {
    if (!filesystemReady) return;
    LittleFS.remove(commandPath(profile, slot));
    if (profile < PROFILE_COUNT && slotIndex(slot) >= 0) {
        profileCommandMasks[profile] &=
            static_cast<uint8_t>(~(1U << slotIndex(slot)));
    }
}

static void loadActiveProfile() {
    for (uint8_t i = 0; i < COMMAND_COUNT; ++i) {
        loadBurstFromFile(activeProfile, static_cast<CommandSlot>(i), activeCommands[i]);
    }
}

static void refreshProfileCommandMasks() {
    for (uint8_t profile = 0; profile < PROFILE_COUNT; ++profile) {
        uint8_t mask = 0;
        for (uint8_t command = 0; command < COMMAND_COUNT; ++command) {
            if (loadBurstFromFile(profile, static_cast<CommandSlot>(command), ioBurst)) {
                mask |= static_cast<uint8_t>(1U << command);
            }
        }
        profileCommandMasks[profile] = mask;
    }
}

static void saveProfileName(uint8_t profile, const String& name) {
    if (profile >= PROFILE_COUNT) return;
    String clean = name;
    clean.trim();
    if (clean.isEmpty()) clean = String("Пульт ") + String(profile + 1);
    if (clean.length() > 48) clean.remove(48);
    profileNames[profile] = clean;
    const String key = String("name") + String(profile);
    preferences.putString(key.c_str(), clean);
}

static bool decodeBurstB64(const String& encoded, StoredBurst& burst) {
    burst = StoredBurst{};
    if (encoded.isEmpty()) return true;

    size_t decodedLength = 0;
    if (!base64Decode(encoded, reinterpret_cast<uint8_t*>(burst.pulses), sizeof(burst.pulses), decodedLength)) return false;
    if (decodedLength == 0 || (decodedLength % sizeof(int16_t)) != 0) return false;

    const size_t count = decodedLength / sizeof(int16_t);
    if (count > MAX_PULSES || count < 2) return false;
    for (size_t i = 0; i < count; ++i) {
        const int32_t value = burst.pulses[i];
        const int32_t absValue = value >= 0 ? value : -value;
        if (value == 0 || absValue > 32767) return false;
    }
    burst.valid = true;
    burst.count = static_cast<uint16_t>(count);
    return true;
}

static String encodeBurstB64(const StoredBurst& burst) {
    if (!burst.valid || burst.count == 0) return String();
    return base64Encode(reinterpret_cast<const uint8_t*>(burst.pulses), burst.count * sizeof(int16_t));
}

static bool importFactoryProfilesIfNeeded() {
#if FACTORY_DATA_AVAILABLE
    const String storedId = preferences.getString("factory_id", "");
    if (storedId == FACTORY_DATA_ID) return false;

    setEvent("Найдены заводские профили в factory_profiles.h. Импорт...");
    uint8_t nameBuffer[128];
    for (uint8_t p = 0; p < PROFILE_COUNT; ++p) {
        size_t nameLength = 0;
        if (base64Decode(String(FACTORY_PROFILE_NAMES_B64[p]), nameBuffer, sizeof(nameBuffer) - 1, nameLength)) {
            nameBuffer[nameLength] = 0;
            saveProfileName(p, String(reinterpret_cast<char*>(nameBuffer)));
        }
        for (uint8_t s = 0; s < COMMAND_COUNT; ++s) {
            const String encoded = String(FACTORY_COMMANDS_B64[p][s]);
            if (encoded.isEmpty()) {
                eraseBurstFile(p, static_cast<CommandSlot>(s));
                continue;
            }
            if (decodeBurstB64(encoded, ioBurst)) {
                saveBurstToFile(p, static_cast<CommandSlot>(s), ioBurst);
            } else {
                Serial.printf("Factory profile %u slot %u is invalid.\n", p + 1, s);
            }
        }
    }
    preferences.putString("factory_id", FACTORY_DATA_ID);
    setEvent("Заводские профили импортированы из прошивки.");
    return true;
#else
    return false;
#endif
}

// ============================================================================
// Generic raw capture from CC1101 GDO2
// ============================================================================
static void resetCaptureState() {
    portENTER_CRITICAL(&captureMux);
    captureCount = 0;
    captureStarted = false;
    captureOverflow = false;
    captureResets = 0;
    captureShortPulses = 0;
    burstPending = false;
    lastEdgeUs = micros();
    lastLevel = digitalRead(PIN_CC1101_GDO2);
    portEXIT_CRITICAL(&captureMux);
}

void IRAM_ATTR onGdo2Edge() {
    if (!receiverEnabled || !captureArmed || burstPending) return;

    const uint32_t now = micros();
    const int8_t currentLevel = static_cast<int8_t>(
        gpio_get_level(static_cast<gpio_num_t>(PIN_CC1101_GDO2)));

    portENTER_CRITICAL_ISR(&captureMux);
    const uint32_t duration = now - lastEdgeUs;
    const int8_t previousLevel = lastLevel;
    lastEdgeUs = now;
    lastLevel = currentLevel;

    if (!captureStarted) {
        // Ignore the long idle period before the first edge. Recording starts from
        // the level that begins at this edge.
        captureStarted = true;
        portEXIT_CRITICAL_ISR(&captureMux);
        return;
    }

    // A long quiet interval is a packet boundary, not a fatal int16 overflow.
    // Drop any stale noise accumulated before it and start from this new edge.
    if (duration >= BURST_END_SILENCE_US) {
        captureCount = 0;
        captureOverflow = false;
        captureShortPulses = 0;
        ++captureResets;
        portEXIT_CRITICAL_ISR(&captureMux);
        return;
    }

    if (duration >= MIN_PULSE_US) {
        if (captureCount >= MAX_PULSES - 1) {
            // Continuous discriminator chatter can fill the buffer before the
            // real remote starts. Recycle it instead of poisoning the capture;
            // a complete command is much shorter than this buffer.
            captureCount = 0;
            captureOverflow = false;
            captureShortPulses = 0;
            ++captureResets;
        } else {
            capturePulses[captureCount++] = previousLevel == HIGH
                ? static_cast<int16_t>(duration)
                : static_cast<int16_t>(-static_cast<int32_t>(duration));
        }
    } else {
        ++captureShortPulses;
    }
    portEXIT_CRITICAL_ISR(&captureMux);
}

static void stopReceiver() {
    receiverEnabled = false;
    detachInterrupt(digitalPinToInterrupt(PIN_CC1101_GDO2));
    if (radioReady) radio.idle();
}

static void startReceiver() {
    if (!radioReady) return;
    stopReceiver();
    pinMode(PIN_CC1101_GDO2, INPUT);
    resetCaptureState();
    if (!radio.enterReceive(RF_FREQUENCY_HZ)) {
        radioReady = false;
        setEvent("CC1101 обнаружен, но не вошёл в режим приёма. Включён DEMO-режим.");
        return;
    }
    resetCaptureState();
    receiverEnabled = true;
    attachInterrupt(digitalPinToInterrupt(PIN_CC1101_GDO2), onGdo2Edge, CHANGE);
}

static void cancelLearning(const String& reason = String()) {
    captureArmed = false;
    snifferActive = false;
    learnTarget = CommandSlot::None;
    learnSamplesAccepted = 0;
    resetCaptureState();
    if (!reason.isEmpty()) setEvent(reason);
}

static void printRawBurst(const StoredBurst& burst, uint32_t ignoredShortPulses) {
    Serial.printf("RAW_BEGIN count=%u duration_us=%lu min_us=%u max_us=%u ignored_short=%lu checksum=%08lX\n",
                  burst.count, static_cast<unsigned long>(burstDurationUs(burst)),
                  burstMinPulseUs(burst), burstMaxPulseUs(burst),
                  static_cast<unsigned long>(ignoredShortPulses),
                  static_cast<unsigned long>(fnv1a(reinterpret_cast<const uint8_t*>(burst.pulses), burst.count * sizeof(int16_t))));
    for (uint16_t i = 0; i < burst.count; ++i) {
        Serial.print(burst.pulses[i]);
        if (i + 1 < burst.count) Serial.print(',');
        if ((i + 1) % 80 == 0) Serial.println();
    }
    Serial.println("\nRAW_END");
}

// The CC1101 asynchronous output can chatter while no strong OOK carrier is
// present. Real remote frames form a long, strictly alternating HIGH/LOW run;
// ambient chatter contains many same-polarity entries after short glitches are
// rejected. Keep the longest clean run and, when possible, start at a typical
// long HIGH + long LOW frame header.
static uint16_t normalizeCapturedBurst(StoredBurst& burst) {
    if (!burst.valid || burst.count < MIN_VALID_PULSES) return 0;
    uint16_t bestStart = 0;
    uint16_t bestLength = 1;
    uint16_t runStart = 0;
    uint16_t runLength = 1;
    for (uint16_t i = 1; i < burst.count; ++i) {
        const bool previousHigh = burst.pulses[i - 1] > 0;
        const bool currentHigh = burst.pulses[i] > 0;
        if (previousHigh != currentHigh) {
            ++runLength;
        } else {
            if (runLength > bestLength) { bestStart = runStart; bestLength = runLength; }
            runStart = i;
            runLength = 1;
        }
    }
    if (runLength > bestLength) { bestStart = runStart; bestLength = runLength; }
    if (bestLength < MIN_VALID_PULSES) return 0;

    uint16_t frameStart = bestStart;
    const uint16_t runEnd = bestStart + bestLength;
    for (uint16_t i = bestStart; i + MIN_VALID_PULSES < runEnd; ++i) {
        if (burst.pulses[i] >= 2000 && burst.pulses[i + 1] <= -800) {
            frameStart = i;
            break;
        }
    }

    const uint16_t kept = runEnd - frameStart;
    const uint16_t removed = burst.count - kept;
    if (frameStart > 0) {
        memmove(burst.pulses, burst.pulses + frameStart, kept * sizeof(int16_t));
    }
    burst.count = kept;
    // End in a deterministic LOW idle gap without adding consecutive LOW items.
    if (burst.count && burst.pulses[burst.count - 1] < 0) {
        if (burst.pulses[burst.count - 1] > -10000) burst.pulses[burst.count - 1] = -10000;
    } else if (burst.count < MAX_PULSES) {
        burst.pulses[burst.count++] = -10000;
    }
    return removed;
}

static bool burstsConsistent(const StoredBurst& first, const StoredBurst& second) {
    if (!first.valid || !second.valid) return false;
    const uint16_t maxCount = first.count > second.count ? first.count : second.count;
    const uint16_t countDifference = first.count > second.count ? first.count - second.count : second.count - first.count;
    if (countDifference * 100UL > maxCount * LEARN_TOLERANCE_PERCENT) return false;
    const uint32_t firstDuration = burstDurationUs(first);
    const uint32_t secondDuration = burstDurationUs(second);
    const uint32_t maxDuration = firstDuration > secondDuration ? firstDuration : secondDuration;
    const uint32_t durationDifference = firstDuration > secondDuration ? firstDuration - secondDuration : secondDuration - firstDuration;
    return maxDuration > 0 && durationDifference * 100ULL <= static_cast<uint64_t>(maxDuration) * LEARN_TOLERANCE_PERCENT;
}

static uint8_t medianLearnSample() {
    const uint32_t a = burstDurationUs(learnSamples[0]);
    const uint32_t b = burstDurationUs(learnSamples[1]);
    const uint32_t c = burstDurationUs(learnSamples[2]);
    if ((a <= b && b <= c) || (c <= b && b <= a)) return 1;
    if ((b <= a && a <= c) || (c <= a && a <= b)) return 0;
    return 2;
}

static void createDemoBurst(CommandSlot slot, StoredBurst& burst) {
    burst = StoredBurst{};
    burst.valid = true;
    // Deliberately synthetic waveform. It demonstrates storage/UI only and is
    // never claimed to be a real blind protocol.
    const int16_t shortUs = 380 + slotIndex(slot) * 15;
    const int16_t longUs = 760 + slotIndex(slot) * 20;
    uint16_t n = 0;
    burst.pulses[n++] = 4600;
    burst.pulses[n++] = -1500;
    for (uint8_t i = 0; i < 32 && n + 2 < MAX_PULSES; ++i) {
        const bool bit = ((i + slotIndex(slot)) % 3) == 0;
        burst.pulses[n++] = bit ? longUs : shortUs;
        burst.pulses[n++] = bit ? -shortUs : -longUs;
    }
    burst.pulses[n++] = -10000;
    burst.count = n;
}

static bool armLearning(CommandSlot slot) {
    if (bindingActive || radioBusy) {
        setEvent("Сейчас выполняется передача. Дождитесь её завершения.");
        return false;
    }
    if (slotIndex(slot) < 0) return false;

    if (!radioReady) {
        createDemoBurst(slot, activeCommands[slotIndex(slot)]);
        if (saveBurstToFile(activeProfile, slot, activeCommands[slotIndex(slot)])) {
            setEvent(String("DEMO: команда «") + slotNameRu(slot) + "» создана и сохранена в текущем профиле.");
            return true;
        }
        setEvent("DEMO: не удалось сохранить запись. Проверьте раздел LittleFS.");
        return false;
    }

    learnTarget = slot;
    learnStartedMs = millis();
    learnSamplesAccepted = 0;
    for (uint8_t i = 0; i < LEARN_SAMPLE_COUNT; ++i) learnSamples[i] = StoredBurst{};
    resetCaptureState();
    captureArmed = true;
    setEvent(String("Обучение «") + slotNameRu(slot) + "»: выполните короткое нажатие 1 из 3.");
    return true;
}

static void processCompletedBurst() {
    if (!captureArmed || !captureStarted || burstPending) return;
    if (micros() - lastEdgeUs < BURST_END_SILENCE_US) return;

    portENTER_CRITICAL(&captureMux);
    const uint16_t count = captureCount;
    const bool overflow = captureOverflow;
    const uint32_t ignoredShortPulses = captureShortPulses;
    const uint16_t bufferResets = captureResets;
    burstPending = true;
    portEXIT_CRITICAL(&captureMux);

    if (overflow) {
        lastCaptureDiagnostic = String("Переполнение: ") + count + " импульсов, коротких отброшено " + ignoredShortPulses;
        resetCaptureState();
        setEvent("Запись не принята: пакет слишком длинный или содержит паузу больше 32 мс. Нажмите кнопку короче.");
        return;
    }
    if (count < MIN_VALID_PULSES || count >= MAX_PULSES) {
        lastCaptureDiagnostic = String("Недостаточно импульсов: ") + count + ", коротких отброшено " + ignoredShortPulses;
        resetCaptureState();
        setEvent(String("Запись не принята: обнаружено импульсов ") + count + ". Поднесите пульт ближе и повторите.");
        return;
    }
    if (learnTarget == CommandSlot::None && !snifferActive) {
        resetCaptureState();
        return;
    }

    const CommandSlot savedSlot = learnTarget;
    StoredBurst learned{};
    learned.valid = true;
    learned.count = count;

    portENTER_CRITICAL(&captureMux);
    for (uint16_t i = 0; i < count; ++i) learned.pulses[i] = capturePulses[i];
    portEXIT_CRITICAL(&captureMux);
    lastObservedBurst = learned;
    printRawBurst(lastObservedBurst, ignoredShortPulses);
    const uint16_t removedNoisePulses = normalizeCapturedBurst(learned);
    if (learned.count < MIN_VALID_PULSES) {
        lastCaptureDiagnostic = String("Не найден чистый чередующийся кадр; сырых импульсов ") + count;
        resetCaptureState();
        setEvent(lastCaptureDiagnostic);
        return;
    }
    lastCaptureDiagnostic = String("Сырой кадр: ") + count + " имп.; полезный: " + learned.count + " имп.; шум удалён: " + removedNoisePulses + "; коротких отброшено: " + ignoredShortPulses + "; сбросов шума: " + bufferResets;

    if (snifferActive) {
        resetCaptureState();
        learnStartedMs = millis();
        setEvent(String("Сниффер: ") + lastCaptureDiagnostic + ". RAW выведен в Serial.");
        return;
    }

    bool consistent = true;
    for (uint8_t i = 0; i < learnSamplesAccepted; ++i) {
        if (!burstsConsistent(learnSamples[i], learned)) consistent = false;
    }
    learnSamples[learnSamplesAccepted++] = learned;
    resetCaptureState();

    if (learnSamplesAccepted < LEARN_SAMPLE_COUNT) {
        learnStartedMs = millis();
        setEvent(String("Образец ") + learnSamplesAccepted + " из 3 принят" + (consistent ? "." : " (кадр отличается — мульти-режим).") + " Повторите короткое нажатие.");
        return;
    }

    activeCommands[slotIndex(savedSlot)] = learnSamples[medianLearnSample()];
    captureArmed = false;
    learnTarget = CommandSlot::None;
    learnSamplesAccepted = 0;

    if (saveBurstToFile(activeProfile, savedSlot, activeCommands[slotIndex(savedSlot)])) {
        const uint32_t durationMs = burstDurationUs(activeCommands[slotIndex(savedSlot)]) / 1000;
        setEvent(String(slotNameRu(savedSlot)) + ": 3 кадра приняты в мульти-режиме; сохранено " + activeCommands[slotIndex(savedSlot)].count + " импульсов, ≈ " + durationMs + " мс.");
    } else {
        setEvent("Сигнал принят, но сохранить его в LittleFS не удалось.");
    }
}

// ============================================================================
// RMT compatibility for Arduino-ESP32 core 2.x and 3.x
// ============================================================================
static bool initializeRmt() {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
    #if CONFIG_IDF_TARGET_ESP32
    const rmt_reserve_memsize_t mem = RMT_MEM_NUM_BLOCKS_8;
    #else
    const rmt_reserve_memsize_t mem = RMT_MEM_NUM_BLOCKS_2;
    #endif
    if (!rmtInit(PIN_CC1101_GDO0, RMT_TX_MODE, mem, 1000000)) {
        Serial.println("RMT init failed (Arduino core 3.x).");
        return false;
    }
    // The Arduino core defaults the end-of-transmission level to LOW.
    return true;
#else
    rmt_config_t config{};
    config.rmt_mode = RMT_MODE_TX;
    config.channel = TX_RMT_CHANNEL;
    config.gpio_num = static_cast<gpio_num_t>(PIN_CC1101_GDO0);
    config.mem_block_num = 8;
    config.clk_div = 80; // 1 us per tick
    config.tx_config.loop_en = false;
    config.tx_config.carrier_en = false;
    config.tx_config.idle_output_en = true;
    config.tx_config.idle_level = RMT_IDLE_LEVEL_LOW;

    esp_err_t err = rmt_config(&config);
    if (err != ESP_OK) {
        Serial.printf("RMT config failed: %d\n", static_cast<int>(err));
        return false;
    }
    err = rmt_driver_install(TX_RMT_CHANNEL, 0, 0);
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        Serial.printf("RMT driver install failed: %d\n", static_cast<int>(err));
        return false;
    }
    return true;
#endif
}

static uint16_t buildRmtSymbols(const StoredBurst& burst) {
    if (!burst.valid || burst.count == 0) return 0;
    uint16_t symbolCount = 0;
    for (uint16_t i = 0; i < burst.count; i += 2) {
        RmtSymbol item{};
        int32_t first = burst.pulses[i];
        uint32_t firstDuration = static_cast<uint32_t>(first >= 0 ? first : -first);
        bool firstLevel = first > 0;
        if (firstDuration == 0 || firstDuration > 32767) return 0;
        if (txInvert) firstLevel = !firstLevel;
        item.level0 = firstLevel ? 1 : 0;
        item.duration0 = firstDuration;

        if (i + 1 < burst.count) {
            int32_t second = burst.pulses[i + 1];
            uint32_t secondDuration = static_cast<uint32_t>(second >= 0 ? second : -second);
            bool secondLevel = second > 0;
            if (secondDuration == 0 || secondDuration > 32767) return 0;
            if (txInvert) secondLevel = !secondLevel;
            item.level1 = secondLevel ? 1 : 0;
            item.duration1 = secondDuration;
        } else {
            item.level1 = txInvert ? 1 : 0;
            item.duration1 = 1;
        }
        rmtSymbols[symbolCount++] = item;
    }
    return symbolCount;
}

static bool transmitBurstWhileTx(const StoredBurst& burst) {
    const uint16_t symbolCount = buildRmtSymbols(burst);
    if (symbolCount == 0) return false;
#if ESP_ARDUINO_VERSION_MAJOR >= 3
    return rmtWrite(PIN_CC1101_GDO0, rmtSymbols, symbolCount, 2500);
#else
    const esp_err_t err = rmt_write_items(TX_RMT_CHANNEL, rmtSymbols, symbolCount, true);
    if (err != ESP_OK) return false;
    return rmt_wait_tx_done(TX_RMT_CHANNEL, pdMS_TO_TICKS(2500)) == ESP_OK;
#endif
}

static bool beginTxSession() {
    cancelLearning();
    stopReceiver();
    pinMode(PIN_CC1101_GDO0, OUTPUT);
    digitalWrite(PIN_CC1101_GDO0, txInvert ? HIGH : LOW);
    if (!radio.enterTransmit(RF_FREQUENCY_HZ, RF_PA_VALUE)) {
        setEvent("CC1101 не вошёл в режим передачи.");
        startReceiver();
        return false;
    }
    delay(3);
    return true;
}

static void endTxSession() {
    if (radioReady) radio.idle();
    pinMode(PIN_CC1101_GDO0, OUTPUT);
    digitalWrite(PIN_CC1101_GDO0, txInvert ? HIGH : LOW);
    startReceiver();
}

static bool bindingWait(uint32_t durationMs, bool blinkDuringWait = false) {
    const uint32_t started = millis();
    while (millis() - started < durationMs) {
        if (bindingCancelRequested) return false;
        if (blinkDuringWait) setStatusLed(((millis() - started) / 250U) % 2U == 0U);
        const uint32_t elapsed = millis() - started;
        const uint32_t remaining = durationMs > elapsed ? durationMs - elapsed : 0;
        vTaskDelay(pdMS_TO_TICKS(remaining > 20 ? 20 : (remaining > 0 ? remaining : 1)));
    }
    if (blinkDuringWait) setStatusLed(false);
    return !bindingCancelRequested;
}

static bool transmitHeldWhileTx(CommandSlot slot, uint32_t holdMs, uint32_t repeatGapMs) {
    const int index = slotIndex(slot);
    if (index < 0 || !activeCommands[index].valid) return false;
    const uint32_t started = millis();
    bool sent = false;
    do {
        if (bindingCancelRequested) return false;
        if (!transmitBurstWhileTx(activeCommands[index])) return false;
        sent = true;
        if (millis() - started >= holdMs) break;
        const uint32_t gap = repeatGapMs > 0 ? repeatGapMs : 1;
        if (!bindingWait(gap)) return false;
    } while (millis() - started < holdMs);
    return sent && !bindingCancelRequested;
}

static bool sendOneCommand(CommandSlot slot) {
    const int index = slotIndex(slot);
    if (index < 0 || !activeCommands[index].valid) {
        setEvent(String("Сначала запишите команду «") + slotNameRu(slot) + "» в текущий профиль.");
        return false;
    }
    if (bindingActive || radioBusy) {
        setEvent("Радиомодуль занят другой передачей.");
        return false;
    }

    if (!radioReady) {
        setEvent(String("DEMO: воспроизведена команда «") + slotNameRu(slot) + "» из профиля «" + profileNames[activeProfile] + "».");
        return true;
    }
    if (!rmtReady) {
        setEvent("RMT не готов. Проверьте версию пакета ESP32 в Arduino IDE.");
        return false;
    }

    if (xSemaphoreTake(radioMutex, pdMS_TO_TICKS(50)) != pdTRUE) {
        setEvent("Радиомодуль занят.");
        return false;
    }
    radioBusy = true;
    bool ok = beginTxSession();
    if (ok) ok = transmitBurstWhileTx(activeCommands[index]);
    endTxSession();
    radioBusy = false;
    xSemaphoreGive(radioMutex);

    if (ok) setEvent(String("Передано: ") + slotNameRu(slot) + " · " + profileNames[activeProfile]);
    else setEvent("Ошибка аппаратного воспроизведения радиосигнала.");
    return ok;
}

static bool executeModbusCommand(uint8_t profileIndex, uint8_t command) {
    modbusLastProfile = static_cast<uint8_t>(profileIndex + 1);
    modbusLastCommand = command;
    if (profileIndex >= PROFILE_COUNT || command < 1 || command > COMMAND_COUNT) {
        modbusLastResult = 2;
        return false;
    }
    if (bindingActive || radioBusy || captureArmed || otaInProgress) {
        modbusLastResult = 3;
        return false;
    }

    activeProfile = profileIndex;
    loadActiveProfile();
    const CommandSlot slot = static_cast<CommandSlot>(command - 1);
    const bool ok = sendOneCommand(slot);
    modbusLastResult = ok ? 1 : 2;
    if (ok) modbusLastCommandPerProfile[profileIndex] = command;
    return ok;
}

static uint16_t readModbusRegister(uint16_t address) {
    if (address == 0) {
        uint16_t status = 0;
        if (radioReady) status |= 0x0001;
        if (wifiEnabled) status |= 0x0002;
        if (radioBusy || bindingActive) status |= 0x0004;
        if (filesystemReady) status |= 0x0008;
        if (rmtReady) status |= 0x0010;
        return status;
    }
    if (address == 1) return modbusLastProfile;
    if (address == 2) return modbusLastCommand;
    if (address == 3) return modbusLastResult;
    if (address >= 10 && address < 10 + PROFILE_COUNT) {
        return profileCommandMasks[address - 10];
    }
    if (address >= 100 && address < 100 + PROFILE_COUNT) {
        return modbusLastCommandPerProfile[address - 100];
    }
    return 0;
}

// ============================================================================
// Binding sequence with exact holds and release-to-next-press pauses
// ============================================================================
static void saveBindingConfig() {
    preferences.putUInt("b_start", bindingConfig.startDelayMs);
    preferences.putUInt("b_h1", bindingConfig.p2Hold1Ms);
    preferences.putUInt("b_g1", bindingConfig.pauseAfterP21Ms);
    preferences.putUInt("b_h2", bindingConfig.p2Hold2Ms);
    preferences.putUInt("b_g2", bindingConfig.pauseAfterP22Ms);
    preferences.putUInt("b_hd", bindingConfig.directionHoldMs);
    preferences.putUInt("b_rep", bindingConfig.repeatGapMs);
    preferences.putUChar("b_dir", bindingConfig.direction == CommandSlot::Down ? 1 : 0);
}

static void loadBindingConfig() {
    bindingConfig.startDelayMs = preferences.getUInt("b_start", 0);
    bindingConfig.p2Hold1Ms = preferences.getUInt("b_h1", 120);
    bindingConfig.pauseAfterP21Ms = preferences.getUInt("b_g1", 500);
    bindingConfig.p2Hold2Ms = preferences.getUInt("b_h2", 120);
    bindingConfig.pauseAfterP22Ms = preferences.getUInt("b_g2", 500);
    bindingConfig.directionHoldMs = preferences.getUInt("b_hd", 120);
    bindingConfig.repeatGapMs = preferences.getUInt("b_rep", 30);
    bindingConfig.direction = preferences.getUChar("b_dir", 0) ? CommandSlot::Down : CommandSlot::Up;
}

static void bindingTask(void*) {
    const BindingConfig cfg = bindingConfig;
    const bool previewOnly = bindingPreviewOnly;
    bool ok = true;

    if (xSemaphoreTake(radioMutex, pdMS_TO_TICKS(1000)) != pdTRUE) {
        setEvent("Не удалось занять радиомодуль для биндинга.");
        setBindingStage(BindingStage::Error, 0, 0);
        bindingActive = false;
        vTaskDelete(nullptr);
        return;
    }
    radioBusy = true;

    if (cfg.startDelayMs > 0) {
        setBindingStage(BindingStage::StartDelay, cfg.startDelayMs, 0);
        setEvent(String(previewOnly ? "ПРЕДПРОСМОТР: " : "") + "Старт через " + cfg.startDelayMs + " мс.");
        ok = bindingWait(cfg.startDelayMs, true);
    }

    bool txSessionStarted = false;
    if (ok && !previewOnly && radioReady) {
        ok = rmtReady && beginTxSession();
        txSessionStarted = ok;
    }

    if (ok) {
        setBindingStage(BindingStage::P2Hold1, cfg.p2Hold1Ms, 1);
        setEvent(String(previewOnly ? "ПРЕДПРОСМОТР: " : "Биндинг: ") + "P2 №1, удержание " + cfg.p2Hold1Ms + " мс");
        ok = (previewOnly || !radioReady) ? bindingWait(cfg.p2Hold1Ms) : transmitHeldWhileTx(CommandSlot::P2, cfg.p2Hold1Ms, cfg.repeatGapMs);
    }
    if (ok) {
        setBindingStage(BindingStage::Pause1, cfg.pauseAfterP21Ms, 2);
        setEvent(String("Пауза после P2 №1: ") + cfg.pauseAfterP21Ms + " мс");
        ok = bindingWait(cfg.pauseAfterP21Ms);
    }
    if (ok) {
        setBindingStage(BindingStage::P2Hold2, cfg.p2Hold2Ms, 3);
        setEvent(String(previewOnly ? "ПРЕДПРОСМОТР: " : "Биндинг: ") + "P2 №2, удержание " + cfg.p2Hold2Ms + " мс");
        ok = (previewOnly || !radioReady) ? bindingWait(cfg.p2Hold2Ms) : transmitHeldWhileTx(CommandSlot::P2, cfg.p2Hold2Ms, cfg.repeatGapMs);
    }
    if (ok) {
        setBindingStage(BindingStage::Pause2, cfg.pauseAfterP22Ms, 4);
        setEvent(String("Пауза после P2 №2: ") + cfg.pauseAfterP22Ms + " мс");
        ok = bindingWait(cfg.pauseAfterP22Ms);
    }
    if (ok) {
        setBindingStage(BindingStage::DirectionHold, cfg.directionHoldMs, 5);
        setEvent(String(previewOnly ? "ПРЕДПРОСМОТР: " : "Биндинг: ") + slotNameRu(cfg.direction) + ", удержание " + cfg.directionHoldMs + " мс");
        ok = (previewOnly || !radioReady) ? bindingWait(cfg.directionHoldMs) : transmitHeldWhileTx(cfg.direction, cfg.directionHoldMs, cfg.repeatGapMs);
    }

    if (txSessionStarted) endTxSession();
    const bool cancelled = bindingCancelRequested;
    setStatusLed(false);
    radioBusy = false;
    bindingActive = false;
    bindingCancelRequested = false;
    xSemaphoreGive(radioMutex);

    if (cancelled) {
        setBindingStage(BindingStage::Cancelled, 0, bindingStepIndex);
        setEvent("Последовательность биндинга остановлена пользователем.");
    } else if (ok) {
        setBindingStage(BindingStage::Complete, 0, 5);
        setEvent(String(previewOnly ? "Предпросмотр завершён: " : "Последовательность биндинга завершена: ") + "P2 → P2 → " + slotNameRu(cfg.direction));
    } else {
        setBindingStage(BindingStage::Error, 0, bindingStepIndex);
        setEvent("Последовательность биндинга остановлена из-за ошибки передачи.");
    }
    vTaskDelete(nullptr);
}

static bool startBinding(bool previewOnly) {
    if (bindingActive || radioBusy) {
        setEvent("Биндинг или другая передача уже выполняется.");
        return false;
    }
    if (!previewOnly) {
        if (!activeCommands[slotIndex(CommandSlot::P2)].valid) {
            setEvent("Сначала запишите кнопку P2 в текущий профиль.");
            return false;
        }
        if (!activeCommands[slotIndex(bindingConfig.direction)].valid) {
            setEvent(String("Сначала запишите кнопку «") + slotNameRu(bindingConfig.direction) + "».");
            return false;
        }
    }

    cancelLearning();
    bindingCancelRequested = false;
    bindingPreviewOnly = previewOnly;
    setBindingStage(BindingStage::Idle, 0, 0);
    bindingActive = true;
    const BaseType_t created = xTaskCreate(bindingTask, "binding433", 5120, nullptr, 1, nullptr);
    if (created != pdPASS) {
        bindingActive = false;
        setBindingStage(BindingStage::Error, 0, 0);
        setEvent("Не удалось создать задачу биндинга: недостаточно памяти.");
        return false;
    }
    setEvent(previewOnly ? "Предпросмотр последовательности запущен без радиопередачи." : "Последовательность биндинга поставлена на выполнение.");
    return true;
}

static bool requestBindingCancel() {
    if (!bindingActive) {
        setEvent("Последовательность биндинга сейчас не выполняется.");
        return false;
    }
    bindingCancelRequested = true;
    setEvent("Запрошена остановка биндинга…");
    return true;
}

// ============================================================================
// Backups, import, and generated factory header
// ============================================================================
static String buildBackupJson() {
    String json;
    json.reserve(100000);
    json += "{\"format\":\"ESP32_BLINDS_433\",\"version\":3,\"frequency\":433920000,\"profiles\":[";
    for (uint8_t p = 0; p < PROFILE_COUNT; ++p) {
        if (p) json += ',';
        const String nameB64 = base64Encode(reinterpret_cast<const uint8_t*>(profileNames[p].c_str()), profileNames[p].length());
        json += "{\"id\":" + String(p + 1) + ",\"name_b64\":\"" + nameB64 + "\"";
        for (uint8_t s = 0; s < COMMAND_COUNT; ++s) {
            loadBurstFromFile(p, static_cast<CommandSlot>(s), ioBurst);
            json += ",\"" + String(slotKey(static_cast<CommandSlot>(s))) + "\":\"" + encodeBurstB64(ioBurst) + "\"";
        }
        json += '}';
    }
    json += "]}";
    return json;
}

static String findJsonString(const String& text, const String& key, int start, int end) {
    const String token = String("\"") + key + "\":\"";
    int position = text.indexOf(token, start);
    if (position < 0 || (end >= 0 && position >= end)) return String();
    position += token.length();
    const int closing = text.indexOf('"', position);
    if (closing < 0 || (end >= 0 && closing > end)) return String();
    return text.substring(position, closing);
}

static bool validateBackup(const String& body, String& error) {
    if (body.indexOf("\"format\":\"ESP32_BLINDS_433\"") < 0) {
        error = "Неверный формат резервной копии.";
        return false;
    }
    for (uint8_t p = 0; p < PROFILE_COUNT; ++p) {
        const String idToken = String("\"id\":") + String(p + 1);
        const int start = body.indexOf(idToken);
        if (start < 0) {
            error = String("В резервной копии отсутствует профиль ") + String(p + 1) + ".";
            return false;
        }
        int end = body.indexOf("{\"id\":", start + idToken.length());
        if (end < 0) end = body.length();

        const String nameB64 = findJsonString(body, "name_b64", start, end);
        uint8_t nameBuffer[96];
        size_t nameLength = 0;
        if (!base64Decode(nameB64, nameBuffer, sizeof(nameBuffer) - 1, nameLength) || nameLength == 0 || nameLength > 80) {
            error = String("Некорректное имя профиля ") + String(p + 1) + ".";
            return false;
        }

        for (uint8_t s = 0; s < COMMAND_COUNT; ++s) {
            const String encoded = findJsonString(body, slotKey(static_cast<CommandSlot>(s)), start, end);
            if (encoded.isEmpty()) continue; // empty means no learned command
            if (!decodeBurstB64(encoded, ioBurst)) {
                error = String("Повреждена команда ") + slotKey(static_cast<CommandSlot>(s)) + " в профиле " + String(p + 1) + ".";
                return false;
            }
        }
    }
    return true;
}

static bool importBackup(const String& body, String& error) {
    if (!validateBackup(body, error)) return false;
    String stagedNames[PROFILE_COUNT];
    bool stagedCommands[PROFILE_COUNT][COMMAND_COUNT]{};
    bool backedUp[PROFILE_COUNT][COMMAND_COUNT]{};
    bool installed[PROFILE_COUNT][COMMAND_COUNT]{};

    // Phase 1: decode and write every non-empty command under a temporary name.
    // Existing working files remain untouched until the whole backup is staged.
    for (uint8_t p = 0; p < PROFILE_COUNT; ++p) {
        const String idToken = String("\"id\":") + String(p + 1);
        const int start = body.indexOf(idToken);
        int end = body.indexOf("{\"id\":", start + idToken.length());
        if (end < 0) end = body.length();

        const String nameB64 = findJsonString(body, "name_b64", start, end);
        uint8_t nameBuffer[96];
        size_t nameLength = 0;
        base64Decode(nameB64, nameBuffer, sizeof(nameBuffer) - 1, nameLength);
        nameBuffer[nameLength] = 0;
        stagedNames[p] = String(reinterpret_cast<char*>(nameBuffer));

        for (uint8_t s = 0; s < COMMAND_COUNT; ++s) {
            const CommandSlot slot = static_cast<CommandSlot>(s);
            const String temporary = transactionPath(p, slot, ".new");
            LittleFS.remove(temporary);
            const String encoded = findJsonString(body, slotKey(slot), start, end);
            if (!encoded.isEmpty()) {
                decodeBurstB64(encoded, ioBurst);
                if (!saveBurstAtPath(temporary, ioBurst)) {
                    for (uint8_t cp = 0; cp < PROFILE_COUNT; ++cp)
                        for (uint8_t cs = 0; cs < COMMAND_COUNT; ++cs)
                            LittleFS.remove(transactionPath(cp, static_cast<CommandSlot>(cs), ".new"));
                    error = String("Ошибка записи профиля ") + String(p + 1) + " в LittleFS.";
                    return false;
                }
                stagedCommands[p][s] = true;
            }
        }
    }

    // Phase 2: move originals aside, then install the staged set. A failed
    // rename restores every original, avoiding mixed old/new profiles.
    for (uint8_t p = 0; p < PROFILE_COUNT; ++p) {
        for (uint8_t s = 0; s < COMMAND_COUNT; ++s) {
            const CommandSlot slot = static_cast<CommandSlot>(s);
            const String original = commandPath(p, slot);
            const String backup = transactionPath(p, slot, ".bak");
            LittleFS.remove(backup);
            if (LittleFS.exists(original) && !LittleFS.rename(original, backup)) {
                error = "Не удалось подготовить атомарную замену файлов.";
                goto rollbackImport;
            }
            backedUp[p][s] = LittleFS.exists(backup);
        }
    }
    for (uint8_t p = 0; p < PROFILE_COUNT; ++p) {
        for (uint8_t s = 0; s < COMMAND_COUNT; ++s) {
            if (!stagedCommands[p][s]) continue;
            const CommandSlot slot = static_cast<CommandSlot>(s);
            if (!LittleFS.rename(transactionPath(p, slot, ".new"), commandPath(p, slot))) {
                error = "Не удалось завершить атомарную замену файлов.";
                goto rollbackImport;
            }
            installed[p][s] = true;
        }
    }
    for (uint8_t p = 0; p < PROFILE_COUNT; ++p) {
        saveProfileName(p, stagedNames[p]);
        for (uint8_t s = 0; s < COMMAND_COUNT; ++s)
            LittleFS.remove(transactionPath(p, static_cast<CommandSlot>(s), ".bak"));
    }
#if FACTORY_DATA_AVAILABLE
    // Mark the compiled factory image as already handled so a user-imported
    // backup is not overwritten by factory data at the next reboot.
    preferences.putString("factory_id", FACTORY_DATA_ID);
#else
    preferences.remove("factory_id");
#endif
    loadActiveProfile();
    return true;

rollbackImport:
    for (uint8_t p = 0; p < PROFILE_COUNT; ++p) {
        for (uint8_t s = 0; s < COMMAND_COUNT; ++s) {
            const CommandSlot slot = static_cast<CommandSlot>(s);
            const String original = commandPath(p, slot);
            const String backup = transactionPath(p, slot, ".bak");
            if (installed[p][s]) LittleFS.remove(original);
            if (backedUp[p][s] && LittleFS.exists(backup)) LittleFS.rename(backup, original);
            LittleFS.remove(transactionPath(p, slot, ".new"));
        }
    }
    loadActiveProfile();
    return false;
}

static String buildFactoryHeader() {
    const uint32_t randomId = esp_random();
    String header;
    header.reserve(62000);
    header += "#pragma once\n\n";
    header += "// Generated by ESP32-Blinds-433 web interface.\n";
    header += "// Replace the empty factory_profiles.h in the Arduino project with this file.\n\n";
    header += "#define FACTORY_DATA_AVAILABLE 1\n";
    header += "#define FACTORY_DATA_ID \"" + String(randomId, HEX) + "\"\n\n";
    header += "static const char* const FACTORY_PROFILE_NAMES_B64[8] = {\n";
    for (uint8_t p = 0; p < PROFILE_COUNT; ++p) {
        const String nameB64 = base64Encode(reinterpret_cast<const uint8_t*>(profileNames[p].c_str()), profileNames[p].length());
        header += "    \"" + cppEscape(nameB64) + "\"" + String(p < PROFILE_COUNT - 1 ? "," : "") + "\n";
    }
    header += "};\n\nstatic const char* const FACTORY_COMMANDS_B64[8][4] = {\n";
    for (uint8_t p = 0; p < PROFILE_COUNT; ++p) {
        header += "    {";
        for (uint8_t s = 0; s < COMMAND_COUNT; ++s) {
            loadBurstFromFile(p, static_cast<CommandSlot>(s), ioBurst);
            header += "\"" + encodeBurstB64(ioBurst) + "\"";
            if (s < COMMAND_COUNT - 1) header += ", ";
        }
        header += "}";
        if (p < PROFILE_COUNT - 1) header += ',';
        header += '\n';
    }
    header += "};\n";
    return header;
}

// ============================================================================
// Status JSON
// ============================================================================
static String statusJson() {
    String json;
    json.reserve(2600);
    json += '{';
    json += "\"mode\":\"" + String(radioReady ? "RADIO" : "DEMO") + "\"";
    json += ",\"radioReady\":" + String(radioReady ? "true" : "false");
    json += ",\"rmtReady\":" + String(rmtReady ? "true" : "false");
    json += ",\"filesystemReady\":" + String(filesystemReady ? "true" : "false");
    json += ",\"receiverEnabled\":" + String(receiverEnabled ? "true" : "false");
    json += ",\"busy\":" + String((radioBusy || bindingActive) ? "true" : "false");
    json += ",\"bindingActive\":" + String(bindingActive ? "true" : "false");
    const BindingStage stageSnapshot = bindingStage;
    const uint32_t stageDuration = bindingStageDurationMs;
    const uint32_t stageElapsedRaw = bindingActive ? (millis() - bindingStageStartedMs) : 0;
    const uint32_t stageElapsed = stageDuration > 0 && stageElapsedRaw > stageDuration ? stageDuration : stageElapsedRaw;
    const uint32_t stageRemaining = stageDuration > stageElapsed ? stageDuration - stageElapsed : 0;
    const uint32_t stagePercent = stageDuration > 0 ? (stageElapsed * 100UL) / stageDuration : ((stageSnapshot == BindingStage::Complete) ? 100 : 0);
    json += ",\"bindingProgress\":{";
    json += "\"stage\":\"" + String(bindingStageKey(stageSnapshot)) + "\"";
    json += ",\"label\":\"" + jsonEscape(bindingStageLabel(stageSnapshot, bindingConfig.direction)) + "\"";
    json += ",\"step\":" + String(bindingStepIndex);
    json += ",\"totalSteps\":5";
    json += ",\"durationMs\":" + String(stageDuration);
    json += ",\"elapsedMs\":" + String(stageElapsed);
    json += ",\"remainingMs\":" + String(stageRemaining);
    json += ",\"percent\":" + String(stagePercent);
    json += ",\"preview\":" + String(bindingPreviewOnly ? "true" : "false");
    json += "}";
    json += ",\"learning\":\"" + String(captureArmed ? slotKey(learnTarget) : "") + "\"";
    json += ",\"learningSample\":" + String(learnSamplesAccepted);
    json += ",\"snifferActive\":" + String(snifferActive ? "true" : "false");
    json += ",\"captureDiagnostic\":\"" + jsonEscape(lastCaptureDiagnostic) + "\"";
    json += ",\"lastCapture\":{";
    json += "\"valid\":" + String(lastObservedBurst.valid ? "true" : "false");
    json += ",\"count\":" + String(lastObservedBurst.count);
    json += ",\"durationMs\":" + String(lastObservedBurst.valid ? burstDurationUs(lastObservedBurst) / 1000 : 0);
    json += ",\"minPulseUs\":" + String(lastObservedBurst.valid ? burstMinPulseUs(lastObservedBurst) : 0);
    json += ",\"maxPulseUs\":" + String(lastObservedBurst.valid ? burstMaxPulseUs(lastObservedBurst) : 0) + '}';
    json += ",\"invert\":" + String(txInvert ? "true" : "false");
    json += ",\"activeProfile\":" + String(activeProfile + 1);
    json += ",\"wifiEnabled\":" + String(wifiEnabled ? "true" : "false");
    json += ",\"ssid\":\"" + String(AP_SSID) + "\"";
    json += ",\"ip\":\"" + WiFi.softAPIP().toString() + "\"";
    json += ",\"partnum\":" + String(radio.partNumber());
    json += ",\"version\":" + String(radio.version());
    json += ",\"last\":\"" + jsonEscape(getEvent()) + "\"";

    json += ",\"profiles\":[";
    for (uint8_t p = 0; p < PROFILE_COUNT; ++p) {
        if (p) json += ',';
        json += "{\"id\":" + String(p + 1) + ",\"name\":\"" + jsonEscape(profileNames[p]) + "\"}";
    }
    json += ']';

    json += ",\"slots\":{";
    for (uint8_t s = 0; s < COMMAND_COUNT; ++s) {
        if (s) json += ',';
        const StoredBurst& burst = activeCommands[s];
        json += "\"" + String(slotKey(static_cast<CommandSlot>(s))) + "\":{";
        json += "\"valid\":" + String(burst.valid ? "true" : "false");
        json += ",\"count\":" + String(burst.count);
        json += ",\"durationMs\":" + String(burst.valid ? burstDurationUs(burst) / 1000 : 0);
        json += ",\"minPulseUs\":" + String(burst.valid ? burstMinPulseUs(burst) : 0);
        json += ",\"maxPulseUs\":" + String(burst.valid ? burstMaxPulseUs(burst) : 0);
        json += ",\"checksum\":\"" + String(burst.valid ? fnv1a(reinterpret_cast<const uint8_t*>(burst.pulses), burst.count * sizeof(int16_t)) : 0, HEX) + "\"";
        json += '}';
    }
    json += '}';

    json += ",\"binding\":{";
    json += "\"startDelay\":" + String(bindingConfig.startDelayMs);
    json += ",\"p2Hold1\":" + String(bindingConfig.p2Hold1Ms);
    json += ",\"gap1\":" + String(bindingConfig.pauseAfterP21Ms);
    json += ",\"p2Hold2\":" + String(bindingConfig.p2Hold2Ms);
    json += ",\"gap2\":" + String(bindingConfig.pauseAfterP22Ms);
    json += ",\"dirHold\":" + String(bindingConfig.directionHoldMs);
    json += ",\"repeatGap\":" + String(bindingConfig.repeatGapMs);
    json += ",\"direction\":\"" + String(slotKey(bindingConfig.direction)) + "\"}";

    if (filesystemReady) {
        json += ",\"storage\":{\"used\":" + String(LittleFS.usedBytes()) + ",\"total\":" + String(LittleFS.totalBytes()) + '}';
    } else {
        json += ",\"storage\":{\"used\":0,\"total\":0}";
    }
    json += '}';
    return json;
}

static void sendJson(bool ok, const String& message, int code = 200) {
    server.sendHeader("Cache-Control", "no-store, no-cache, must-revalidate");
    const String body = String("{\"ok\":") + (ok ? "true" : "false") +
                        ",\"message\":\"" + jsonEscape(message) + "\"}";
    server.send(code, "application/json; charset=utf-8", body);
}

// ============================================================================
// Web interface
// ============================================================================
static const char INDEX_HTML[] PROGMEM = R"HTML(
<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover,user-scalable=no">
<meta http-equiv="Cache-Control" content="no-store"><title>ESP32 — жалюзи 433</title>
<style>
:root{font-family:system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color-scheme:dark;--bg:#0d1117;--card:#161c24;--line:#2a3442;--muted:#9daabc;--blue:#3478e5;--red:#a9434b;--green:#257a4b;--amber:#9a6a18}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:#edf2f8}main{max-width:980px;margin:auto;padding:16px;padding-bottom:45px}.top{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}.title h1{font-size:1.35rem;margin:0 0 4px}.sub{font-size:.86rem;color:var(--muted)}.badge{padding:8px 11px;border-radius:999px;background:#374151;font-weight:750;font-size:.82rem;white-space:nowrap}.card{margin-top:13px;background:var(--card);border:1px solid var(--line);border-radius:15px;padding:15px;box-shadow:0 8px 24px #0004}h2{font-size:1.08rem;margin:0 0 12px}h3{margin:0 0 8px;font-size:1rem}.log{background:#0b1016;border:1px solid #26303d;border-radius:10px;padding:12px;min-height:48px;white-space:pre-wrap}.profiles{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}.profile{background:#273140;border:1px solid #435066;padding:10px 6px;border-radius:10px;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.profile.active{background:var(--blue);border-color:#6fa3ff}.name-row{display:grid;grid-template-columns:1fr auto;gap:8px;margin-top:10px}.commands{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.cmd{border:1px solid #2f3b4c;background:#1c2430;border-radius:12px;padding:13px}.state{color:var(--muted);font-size:.86rem;min-height:20px;margin-bottom:9px}.row{display:flex;gap:8px;flex-wrap:wrap}button,.button,input,select,textarea{font:inherit;border-radius:9px;border:1px solid #46546a}button,.button{border:none;color:white;background:var(--blue);padding:10px 12px;font-weight:700;cursor:pointer;text-decoration:none;text-align:center}.secondary{background:#374252}.danger{background:var(--red)}.success{background:var(--green)}button:disabled{opacity:.45;cursor:not-allowed}input,select,textarea{background:#0d131b;color:#fff;padding:10px;width:100%}label{display:block;font-size:.84rem;color:#c1cad6}.fields{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}.field input,.field select{margin-top:5px}.warning{background:#292113;border-left:4px solid #d4972b;padding:11px;border-radius:9px;font-size:.9rem}.info{background:#132434;border-left:4px solid #3d8bd6;padding:11px;border-radius:9px;font-size:.9rem}.toggle{display:flex;gap:9px;align-items:center}.toggle input{width:auto}.data-actions{display:grid;grid-template-columns:repeat(3,1fr);gap:9px}.filebox{margin-top:10px}.small{font-size:.82rem;color:var(--muted)}.busy{animation:pulse 1.2s infinite}@keyframes pulse{50%{opacity:.58}}
.bind-visual{margin-top:12px;padding:13px;border-radius:12px;background:#0e151e;border:1px solid #334155}.bind-head{display:flex;justify-content:space-between;gap:10px;align-items:center;margin-bottom:11px}.bind-title{font-weight:800}.countdown{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;color:#cbd5e1}.timeline{display:grid;grid-template-columns:repeat(5,1fr);gap:7px}.bind-step{position:relative;padding:10px 6px;border:1px solid #38465a;border-radius:10px;background:#1a2330;text-align:center;font-size:.76rem;color:#9daabc;min-height:75px}.lamp{width:19px;height:19px;border-radius:50%;margin:0 auto 7px;background:#465264;box-shadow:inset 0 0 0 2px #0005}.bind-step.active{border-color:#72a7ff;color:#fff}.bind-step.active .lamp{background:#45d483;box-shadow:0 0 0 4px #45d48325,0 0 18px #45d483}.bind-step.pause.active .lamp{background:#ffc857;box-shadow:0 0 0 4px #ffc85725,0 0 18px #ffc857}.bind-step.done{border-color:#2f7755;color:#b8e7ca}.bind-step.done .lamp{background:#2f9d62}.bind-step.failed{border-color:#aa4d58}.bind-step.failed .lamp{background:#d65b67}.progress{height:10px;margin-top:11px;border-radius:999px;overflow:hidden;background:#273141}.progress>i{display:block;width:0;height:100%;background:#4b8df8;transition:width .16s linear}.bind-mode{font-size:.78rem;color:var(--muted);margin-top:8px}.bind-actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:11px}dialog{border:1px solid var(--line);border-radius:14px;background:#151b23;color:#fff;width:min(700px,calc(100% - 24px));padding:15px}dialog::backdrop{background:#000a}textarea{min-height:220px;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:.74rem}
@media(max-width:720px){.commands,.fields{grid-template-columns:1fr}.profiles{grid-template-columns:repeat(2,1fr)}.data-actions{grid-template-columns:1fr}.top{flex-direction:column}.name-row{grid-template-columns:1fr}.timeline{grid-template-columns:1fr}.bind-step{min-height:auto;text-align:left;display:flex;align-items:center;gap:9px}.lamp{margin:0;flex:0 0 19px}}
</style></head><body><main>
<div class="top"><div class="title"><h1>ESP32 + CC1101 — ролерные шторы</h1><div class="sub" id="network">Подготовка точки доступа…</div></div><div class="badge" id="mode">Загрузка…</div></div>

<section class="card"><h2>Состояние</h2><div class="log" id="event">Загрузка…</div><div class="small" id="activity"></div></section>

<section class="card"><h2>Профили пультов</h2><div class="profiles" id="profiles"></div><div class="name-row"><input id="profileName" maxlength="48" placeholder="Название профиля"><button onclick="saveProfileName()">Сохранить имя</button></div></section>

<section class="card"><h2>Запись и управление</h2><div class="commands">
<div class="cmd" data-slot="up"><h3>▲ Вверх</h3><div class="state">—</div><div class="row"><button onclick="learn('up')">Записать</button><button class="secondary" onclick="sendOne('up')">Передать</button><button class="danger" onclick="eraseOne('up')">Удалить</button></div></div>
<div class="cmd" data-slot="stop"><h3>■ Стоп</h3><div class="state">—</div><div class="row"><button onclick="learn('stop')">Записать</button><button class="secondary" onclick="sendOne('stop')">Передать</button><button class="danger" onclick="eraseOne('stop')">Удалить</button></div></div>
<div class="cmd" data-slot="down"><h3>▼ Вниз</h3><div class="state">—</div><div class="row"><button onclick="learn('down')">Записать</button><button class="secondary" onclick="sendOne('down')">Передать</button><button class="danger" onclick="eraseOne('down')">Удалить</button></div></div>
<div class="cmd" data-slot="p2"><h3>● P2 / PROG</h3><div class="state">—</div><div class="row"><button onclick="learn('p2')">Записать</button><button class="secondary" onclick="sendOne('p2')">Передать</button><button class="danger" onclick="eraseOne('p2')">Удалить</button></div></div>
</div><div class="row" style="margin-top:11px"><button class="secondary" onclick="cancelLearn()">Отменить обучение</button><button class="danger" onclick="eraseProfile()">Очистить текущий профиль</button></div></section>

<section class="card"><h2>Симуляция биндинга P2 → P2 → UP/DOWN</h2>
<div class="warning"><b>Внимание:</b> последовательность может изменить привязки приёмника. Паузы ниже считаются от окончания предыдущего удержания до начала следующего нажатия.</div>
<div class="fields" style="margin-top:11px">
<label class="field">Задержка перед началом, мс<input id="bStart" type="number" min="0" max="15000" step="10"></label>
<label class="field">P2 №1 — удерживать, мс<input id="bH1" type="number" min="20" max="5000" step="10"></label>
<label class="field">Пауза после P2 №1, мс<input id="bG1" type="number" min="0" max="10000" step="10"></label>
<label class="field">P2 №2 — удерживать, мс<input id="bH2" type="number" min="20" max="5000" step="10"></label>
<label class="field">Пауза после P2 №2, мс<input id="bG2" type="number" min="0" max="10000" step="10"></label>
<label class="field">Последняя кнопка<select id="bDir"><option value="up">UP / Вверх</option><option value="down">DOWN / Вниз</option></select></label>
<label class="field">UP/DOWN — удерживать, мс<input id="bHD" type="number" min="20" max="5000" step="10"></label>
<label class="field">Пауза между повторами пакета, мс<input id="bRep" type="number" min="0" max="1000" step="5"></label>
</div>
<div class="info" style="margin-top:10px">«Удержание» реализовано повторной передачей всей записанной радиопосылки. Если сама запись длится дольше заданного времени, она всё равно будет передана минимум один раз.</div>
<div class="bind-visual" id="bindVisual">
<div class="bind-head"><div class="bind-title" id="bindTitle">Готово к запуску</div><div class="countdown" id="bindCountdown">—</div></div>
<div class="timeline">
<div class="bind-step" data-bind-step="1"><span class="lamp"></span><span>P2 №1</span></div>
<div class="bind-step pause" data-bind-step="2"><span class="lamp"></span><span>Пауза №1</span></div>
<div class="bind-step" data-bind-step="3"><span class="lamp"></span><span>P2 №2</span></div>
<div class="bind-step pause" data-bind-step="4"><span class="lamp"></span><span>Пауза №2</span></div>
<div class="bind-step" data-bind-step="5"><span class="lamp"></span><span id="bindDirLabel">UP / Вверх</span></div>
</div>
<div class="progress"><i id="bindBar"></i></div><div class="bind-mode" id="bindModeText">Веб-индикатор показывает каждое нажатие и паузу. Внешний LED на GPIO4 горит во время нажатия.</div>
</div>
<div class="bind-actions"><button class="secondary" id="previewBindBtn" onclick="runBinding(true)">Предпросмотр без радио</button><button class="success" id="realBindBtn" onclick="runBinding(false)">Запустить реальный биндинг</button><button class="danger" id="cancelBindBtn" onclick="cancelBinding()" disabled>Остановить</button><button class="secondary" onclick="saveBinding()">Только сохранить времена</button></div></section>

<section class="card"><h2>Сохранение и перенос данных</h2>
<div class="data-actions"><a class="button secondary" href="/download/backup.json" download>Скачать резервную копию</a><button onclick="shareBackup()">Поделиться данными</button><a class="button success" href="/download/factory_profiles.h" download>Скачать factory_profiles.h</a></div>
<div class="filebox"><label>Загрузить файл виртуальных пультов из Python-программы<input id="importFile" type="file" accept="application/json,.json,.txt"></label><div class="row" style="margin-top:8px"><button class="success" onclick="importBackup()">Загрузить пульты в ESP32</button><button class="danger" onclick="disableWifi()">Всё готово — выключить Wi‑Fi</button></div></div>
<div class="warning" style="margin-top:10px">После выключения Wi‑Fi страница станет недоступна, но Modbus RTU и CC1101 продолжат работать. Для повторной настройки перезапустите питание ESP32.</div>
<p class="small">Резервная копия переносится через этот же веб-интерфейс. Файл <b>factory_profiles.h</b> можно положить в папку Arduino-проекта перед прошивкой другой ESP32 — профили загрузятся автоматически.</p>
</section>

<section class="card"><h2>Диагностика и сырой трафик</h2><label class="toggle"><input id="invert" type="checkbox" onchange="setInvert(this.checked)">Инвертировать полярность TX</label><div class="row" style="margin-top:10px"><button id="snifferBtn" class="success" onclick="startSniffer()">Слушать эфир 30 секунд</button><button class="secondary" onclick="stopSniffer()">Остановить</button><a class="button secondary" href="/download/live-signal.csv" download>Скачать последний сырой кадр</a></div><div class="log" id="captureDiag" style="margin-top:9px">Трафик ещё не принят</div><div class="row" style="margin-top:10px"><select id="diagSlot" style="width:auto"><option value="up">Вверх</option><option value="stop">Стоп</option><option value="down">Вниз</option><option value="p2">P2 / PROG</option></select><button class="secondary" onclick="downloadSignal()">Скачать сохранённую команду CSV</button><button class="secondary" onclick="retryRadio()">Повторно проверить CC1101</button><a class="button secondary" href="http://192.168.4.1/" target="_blank" rel="external">Открыть в обычном браузере</a></div><div class="small" id="signalStats"></div><div class="small" id="storage"></div></section>

<section class="card"><h2>Обновление прошивки</h2><div class="warning">Загружайте только проверенный файл <b>firmware.bin</b> для ESP32 Dev Module. Во время обновления не отключайте питание.</div><input id="firmwareFile" type="file" accept=".bin,application/octet-stream" style="margin-top:10px"><div class="row" style="margin-top:8px"><button class="success" onclick="uploadFirmware()">Загрузить и перезагрузить</button></div><div class="small" id="otaState"></div></section>

<section class="card"><h2>Восстановление хранилища</h2><p class="small">Форматирование требуется только если LittleFS не монтируется. Оно безвозвратно удалит записанные профили.</p><button class="danger" onclick="formatStorage()">Форматировать LittleFS</button></section>

<section class="card warning">CC1101 питать только от <b>3,3 В</b>. На открытой плате приёмника шторы может присутствовать сетевое напряжение 230 В.</section>
</main>
<dialog id="shareDialog"><h3>Данные для отправки</h3><p class="small">Автоматическое системное меню «Поделиться» недоступно в некоторых гостевых окнах. Тогда выделите текст, скопируйте и вставьте в Telegram, WhatsApp или другой мессенджер.</p><textarea id="shareText" readonly></textarea><div class="row" style="margin-top:9px"><button onclick="copyShareText()">Копировать</button><button class="secondary" onclick="document.getElementById('shareDialog').close()">Закрыть</button></div></dialog>
<script>
const $=s=>document.querySelector(s);let state=null,bindingLoaded=false,lastProfile=0;
async function post(url,body=null,type='text/plain'){try{const r=await fetch(url,{method:'POST',cache:'no-store',headers:body!==null?{'Content-Type':type}:{},body});const j=await r.json();$('#event').textContent=j.message||'Готово';await refresh();return j}catch(e){$('#event').textContent='Ошибка связи: '+e;return{ok:false}}}
function learn(s){post('/api/learn?slot='+encodeURIComponent(s))}function sendOne(s){post('/api/send?slot='+encodeURIComponent(s))}
function eraseOne(s){if(confirm('Удалить запись этой кнопки?'))post('/api/erase?slot='+encodeURIComponent(s))}
function cancelLearn(){post('/api/cancel')}
function chooseProfile(id){post('/api/profile/select?id='+id)}
function saveProfileName(){post('/api/profile/name?id='+state.activeProfile+'&name='+encodeURIComponent($('#profileName').value))}
function eraseProfile(){if(confirm('Удалить все четыре команды текущего профиля?'))post('/api/profile/erase?id='+state.activeProfile)}
function setInvert(v){post('/api/invert?value='+(v?'1':'0'))}function retryRadio(){post('/api/radio/retry')}
function startSniffer(){post('/api/sniffer?run=1')}function stopSniffer(){post('/api/sniffer?run=0')}
function downloadSignal(){const slot=$('#diagSlot').value;if(!state.slots[slot].valid){alert('Эта команда ещё не записана.');return}location.href='/download/signal.csv?slot='+slot}
async function formatStorage(){if(!confirm('Все записанные радиокоманды будут удалены. Продолжить?'))return;if(!confirm('Последнее подтверждение: действительно форматировать LittleFS?'))return;await post('/api/storage/format')}
async function uploadFirmware(){const f=$('#firmwareFile').files[0];if(!f){alert('Выберите firmware.bin.');return}if(!confirm('Начать обновление? После загрузки ESP32 перезагрузится.'))return;const data=new FormData();data.append('firmware',f,f.name);$('#otaState').textContent='Загрузка: 0%';const xhr=new XMLHttpRequest();xhr.open('POST','/api/update');xhr.upload.onprogress=e=>{if(e.lengthComputable)$('#otaState').textContent='Загрузка: '+Math.round(e.loaded*100/e.total)+'%'};xhr.onload=()=>{$('#otaState').textContent=xhr.responseText};xhr.onerror=()=>{$('#otaState').textContent='Ошибка соединения при обновлении.'};xhr.send(data)}
function bindingParams(run,preview=false){const p=new URLSearchParams({start:$('#bStart').value,h1:$('#bH1').value,g1:$('#bG1').value,h2:$('#bH2').value,g2:$('#bG2').value,dir:$('#bDir').value,hd:$('#bHD').value,rep:$('#bRep').value,run:run?'1':'0',preview:preview?'1':'0'});return '/api/binding?'+p.toString()}
function runBinding(preview){const action=preview?'Показать последовательность без радиопередачи?':'Передать P2 → P2 → '+$('#bDir').value.toUpperCase()+' в эфир с указанными временами?';if(confirm(action))post(bindingParams(true,preview))}
function cancelBinding(){post('/api/binding/cancel')}
function saveBinding(){post(bindingParams(false,false))}
function updateBindingVisual(bp,active){const dir=$('#bDir').value==='down'?'DOWN / Вниз':'UP / Вверх';$('#bindDirLabel').textContent=dir;const steps=[...document.querySelectorAll('[data-bind-step]')];for(const el of steps){const n=Number(el.dataset.bindStep);el.classList.remove('active','done','failed');if(bp.stage==='complete'||n<bp.step)el.classList.add('done');if(active&&n===bp.step)el.classList.add('active');if((bp.stage==='error'||bp.stage==='cancelled')&&n===bp.step)el.classList.add('failed')}$('#bindTitle').textContent=bp.label+(bp.preview?' · ПРЕДПРОСМОТР':'');$('#bindCountdown').textContent=active&&bp.durationMs>0?(bp.remainingMs+' мс'):(bp.stage==='complete'?'ГОТОВО':bp.stage==='cancelled'?'ОСТАНОВЛЕНО':bp.stage==='error'?'ОШИБКА':'—');$('#bindBar').style.width=(active?bp.percent:(bp.stage==='complete'?100:0))+'%';$('#previewBindBtn').disabled=active;$('#realBindBtn').disabled=active;$('#cancelBindBtn').disabled=!active;$('#bindModeText').textContent=active?(bp.preview?'Сейчас идёт безопасный предпросмотр без радиопередачи.':'Сейчас CC1101 воспроизводит последовательность в эфир.'):'Веб-индикатор показывает каждое нажатие и паузу. Внешний LED на GPIO4 горит во время нажатия.'}
async function importBackup(){const f=$('#importFile').files[0];if(!f){alert('Сначала выберите файл пультов.');return}if(!confirm('Импорт заменит все восемь профилей на этой ESP32. Продолжить?'))return;const text=await f.text();await post('/api/import',text,'application/json')}
async function disableWifi(){if(!confirm('Вы загрузили и проверили пульты? После отключения Wi‑Fi страница станет недоступна до перезапуска ESP32.'))return;const j=await post('/api/wifi/off');if(j.ok){$('#event').textContent='Пульты сохранены. Wi‑Fi выключается…';$('#mode').textContent='Wi‑Fi выключается…'}}
function fallbackShare(text){$('#shareText').value=text;$('#shareDialog').showModal();$('#shareText').focus();$('#shareText').select()}
async function shareBackup(){try{const text=await (await fetch('/download/backup.json',{cache:'no-store'})).text();const file=new File([text],'esp32-blinds-433-backup.json',{type:'application/json'});if(navigator.canShare&&navigator.canShare({files:[file]})){await navigator.share({title:'ESP32 Blinds 433 backup',files:[file]});return}if(navigator.share){await navigator.share({title:'ESP32 Blinds 433 backup',text});return}fallbackShare(text)}catch(e){$('#event').textContent='Не удалось подготовить данные: '+e}}
function copyShareText(){const t=$('#shareText');t.focus();t.select();let ok=false;try{ok=document.execCommand('copy')}catch(e){}if(ok)$('#event').textContent='Данные скопированы. Вставьте их в мессенджер.';else alert('Выделите текст и скопируйте вручную.')}
function fillBinding(b){$('#bStart').value=b.startDelay;$('#bH1').value=b.p2Hold1;$('#bG1').value=b.gap1;$('#bH2').value=b.p2Hold2;$('#bG2').value=b.gap2;$('#bHD').value=b.dirHold;$('#bRep').value=b.repeatGap;$('#bDir').value=b.direction}
async function refresh(){try{state=await (await fetch('/api/status',{cache:'no-store'})).json();const radio=$('#mode');radio.textContent=state.mode==='RADIO'?'CC1101: РЕАЛЬНЫЙ РЕЖИМ':'DEMO: модуль не найден';radio.style.background=state.mode==='RADIO'?'#257a4b':'#9a6a18';if(state.busy)radio.classList.add('busy');else radio.classList.remove('busy');$('#network').textContent=state.ssid+' · http://'+state.ip;$('#event').textContent=state.last||'—';$('#activity').textContent=state.bindingActive?'Выполняется последовательность биндинга…':state.snifferActive?'Сниффер активен — нажмите кнопку пульта':state.learning?'Обучение: '+state.learning+' — образец '+(state.learningSample+1)+' из 3':'Готово';$('#captureDiag').textContent=state.captureDiagnostic;$('#snifferBtn').disabled=state.snifferActive;$('#invert').checked=!!state.invert;updateBindingVisual(state.bindingProgress,state.bindingActive);
const box=$('#profiles');box.innerHTML='';for(const p of state.profiles){const b=document.createElement('button');b.className='profile'+(p.id===state.activeProfile?' active':'');b.textContent=p.name;b.onclick=()=>chooseProfile(p.id);box.appendChild(b)}if(lastProfile!==state.activeProfile){$('#profileName').value=state.profiles.find(p=>p.id===state.activeProfile).name;lastProfile=state.activeProfile}
for(const k of ['up','stop','down','p2']){const d=state.slots[k],el=document.querySelector('[data-slot="'+k+'"] .state');el.textContent=d.valid?'Записано · '+d.count+' имп. · ≈ '+d.durationMs+' мс · '+d.minPulseUs+'…'+d.maxPulseUs+' мкс':'Не записано'}const dk=$('#diagSlot').value,dv=state.slots[dk];$('#signalStats').textContent=dv.valid?'Диагностика '+dk.toUpperCase()+': '+dv.count+' имп., '+dv.minPulseUs+'…'+dv.maxPulseUs+' мкс, checksum '+dv.checksum:'Выбранная команда не записана';
if(!bindingLoaded){fillBinding(state.binding);bindingLoaded=true}const used=state.storage.used,total=state.storage.total;$('#storage').textContent='LittleFS: '+(used/1024).toFixed(1)+' КБ из '+(total/1024).toFixed(1)+' КБ · Arduino-ESP32 '+(state.rmtReady?'RMT готов':'RMT не готов')
}catch(e){$('#mode').textContent='Нет связи с ESP32'}finally{setTimeout(refresh,state&&(state.busy||state.learning||state.snifferActive)?250:1500)}}
refresh();
</script></body></html>
)HTML";

static void addNoCacheHeaders() {
    server.sendHeader("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0");
    server.sendHeader("Pragma", "no-cache");
    server.sendHeader("Connection", "close");
}

static void handleRoot() {
    addNoCacheHeaders();
    server.send_P(200, "text/html; charset=utf-8", INDEX_HTML);
}

static void redirectToPortal() {
    addNoCacheHeaders();
    server.sendHeader("Location", String("http://") + AP_IP.toString() + "/", true);
    server.send(302, "text/plain; charset=utf-8", "Откройте http://192.168.4.1/");
}

static void handleStatus() {
    addNoCacheHeaders();
    server.send(200, "application/json; charset=utf-8", statusJson());
}

static void handleLearn() {
    const CommandSlot slot = parseSlot(server.arg("slot"));
    if (slot == CommandSlot::None) { sendJson(false, "Неизвестная команда.", 400); return; }
    const bool ok = armLearning(slot);
    sendJson(ok, getEvent(), ok ? 200 : 409);
}

static void handleSend() {
    const CommandSlot slot = parseSlot(server.arg("slot"));
    if (slot == CommandSlot::None) { sendJson(false, "Неизвестная команда.", 400); return; }
    const bool ok = sendOneCommand(slot);
    sendJson(ok, getEvent(), ok ? 200 : 409);
}

static void handleErase() {
    const CommandSlot slot = parseSlot(server.arg("slot"));
    const int index = slotIndex(slot);
    if (index < 0) { sendJson(false, "Неизвестная команда.", 400); return; }
    if (bindingActive || radioBusy) { sendJson(false, "Радиомодуль занят.", 409); return; }
    eraseBurstFile(activeProfile, slot);
    activeCommands[index] = StoredBurst{};
    setEvent(String(slotNameRu(slot)) + ": запись удалена из текущего профиля.");
    sendJson(true, getEvent());
}

static void handleCancel() {
    cancelLearning("Обучение отменено.");
    sendJson(true, getEvent());
}

static void handleProfileSelect() {
    const long requested = server.arg("id").toInt();
    if (requested < 1 || requested > PROFILE_COUNT) { sendJson(false, "Неверный номер профиля.", 400); return; }
    if (bindingActive || radioBusy) { sendJson(false, "Дождитесь окончания передачи.", 409); return; }
    cancelLearning();
    activeProfile = static_cast<uint8_t>(requested - 1);
    preferences.putUChar("active", activeProfile);
    loadActiveProfile();
    setEvent(String("Выбран профиль: ") + profileNames[activeProfile]);
    sendJson(true, getEvent());
}

static void handleProfileName() {
    const long requested = server.arg("id").toInt();
    if (requested < 1 || requested > PROFILE_COUNT) { sendJson(false, "Неверный номер профиля.", 400); return; }
    saveProfileName(static_cast<uint8_t>(requested - 1), server.arg("name"));
    setEvent(String("Название сохранено: ") + profileNames[requested - 1]);
    sendJson(true, getEvent());
}

static void handleProfileErase() {
    const long requested = server.arg("id").toInt();
    if (requested < 1 || requested > PROFILE_COUNT) { sendJson(false, "Неверный номер профиля.", 400); return; }
    if (bindingActive || radioBusy) { sendJson(false, "Дождитесь окончания передачи.", 409); return; }
    const uint8_t profile = static_cast<uint8_t>(requested - 1);
    for (uint8_t s = 0; s < COMMAND_COUNT; ++s) eraseBurstFile(profile, static_cast<CommandSlot>(s));
    if (profile == activeProfile) loadActiveProfile();
    setEvent(String("Профиль «") + profileNames[profile] + "» очищен.");
    sendJson(true, getEvent());
}

static void handleInvert() {
    txInvert = server.arg("value") == "1" || server.arg("value") == "true";
    preferences.putBool("invert", txInvert);
    setEvent(String("Инверсия TX: ") + (txInvert ? "включена" : "выключена"));
    sendJson(true, getEvent());
}

static void handleBinding() {
    bindingConfig.startDelayMs = clampU32(server.arg("start").toInt(), 0, 15000);
    bindingConfig.p2Hold1Ms = clampU32(server.arg("h1").toInt(), 20, 5000);
    bindingConfig.pauseAfterP21Ms = clampU32(server.arg("g1").toInt(), 0, 10000);
    bindingConfig.p2Hold2Ms = clampU32(server.arg("h2").toInt(), 20, 5000);
    bindingConfig.pauseAfterP22Ms = clampU32(server.arg("g2").toInt(), 0, 10000);
    bindingConfig.directionHoldMs = clampU32(server.arg("hd").toInt(), 20, 5000);
    bindingConfig.repeatGapMs = clampU32(server.arg("rep").toInt(), 0, 1000);
    bindingConfig.direction = parseSlot(server.arg("dir"));
    if (bindingConfig.direction != CommandSlot::Up && bindingConfig.direction != CommandSlot::Down) {
        bindingConfig.direction = CommandSlot::Up;
    }
    saveBindingConfig();

    if (server.arg("run") != "1") {
        setEvent("Параметры биндинга сохранены.");
        sendJson(true, getEvent());
        return;
    }
    const bool previewOnly = server.arg("preview") == "1";
    const bool ok = startBinding(previewOnly);
    sendJson(ok, getEvent(), ok ? 202 : 409);
}

static void handleBindingCancel() {
    const bool ok = requestBindingCancel();
    sendJson(ok, getEvent(), ok ? 202 : 409);
}

static void handleRadioRetry() {
    if (bindingActive || radioBusy) { sendJson(false, "Дождитесь окончания передачи.", 409); return; }
    cancelLearning();
    stopReceiver();
    radioReady = radio.begin(PIN_CC1101_SCK, PIN_CC1101_MISO, PIN_CC1101_MOSI);
    if (radioReady && !rmtReady) rmtReady = initializeRmt();
    if (radioReady && rmtReady) {
        startReceiver();
        if (radioReady) setEvent("CC1101 обнаружен. Включён реальный режим приёма и передачи.");
    } else {
        radioReady = false;
        setEvent("CC1101 не найден. Интерфейс продолжает работать в DEMO-режиме.");
    }
    sendJson(true, getEvent());
}

static void handleBackupDownload() {
    if (!filesystemReady) { server.send(503, "text/plain; charset=utf-8", "LittleFS unavailable"); return; }
    const String body = buildBackupJson();
    addNoCacheHeaders();
    server.sendHeader("Content-Disposition", "attachment; filename=esp32-blinds-433-backup.json");
    server.send(200, "application/json; charset=utf-8", body);
}

static void handleFactoryHeaderDownload() {
    if (!filesystemReady) { server.send(503, "text/plain; charset=utf-8", "LittleFS unavailable"); return; }
    const String body = buildFactoryHeader();
    addNoCacheHeaders();
    server.sendHeader("Content-Disposition", "attachment; filename=factory_profiles.h");
    server.send(200, "text/plain; charset=utf-8", body);
}

static void handleSignalDownload() {
    const CommandSlot slot = parseSlot(server.arg("slot"));
    const int index = slotIndex(slot);
    if (index < 0 || !activeCommands[index].valid) {
        server.send(404, "text/plain; charset=utf-8", "Команда не записана.");
        return;
    }
    const StoredBurst& burst = activeCommands[index];
    String csv;
    csv.reserve(80 + burst.count * 18);
    csv += "index,level,duration_us\n";
    for (uint16_t i = 0; i < burst.count; ++i) {
        const int32_t value = burst.pulses[i];
        csv += String(i) + ',' + (value >= 0 ? "HIGH" : "LOW") + ',' + String(value >= 0 ? value : -value) + '\n';
    }
    addNoCacheHeaders();
    server.sendHeader("Content-Disposition", String("attachment; filename=profile-") + String(activeProfile + 1) + '-' + slotKey(slot) + ".csv");
    server.send(200, "text/csv; charset=utf-8", csv);
}

static void handleLiveSignalDownload() {
    if (!lastObservedBurst.valid) {
        server.send(404, "text/plain; charset=utf-8", "Сырой кадр ещё не принят.");
        return;
    }
    String csv;
    csv.reserve(80 + lastObservedBurst.count * 18);
    csv += "index,level,duration_us,signed_us\n";
    for (uint16_t i = 0; i < lastObservedBurst.count; ++i) {
        const int32_t value = lastObservedBurst.pulses[i];
        csv += String(i) + ',' + (value >= 0 ? "HIGH" : "LOW") + ',' + String(value >= 0 ? value : -value) + ',' + String(value) + '\n';
    }
    addNoCacheHeaders();
    server.sendHeader("Content-Disposition", "attachment; filename=cc1101-last-raw.csv");
    server.send(200, "text/csv; charset=utf-8", csv);
}

static void handleSniffer() {
    if (server.arg("run") == "0") {
        cancelLearning("Сниффер остановлен.");
        sendJson(true, getEvent());
        return;
    }
    if (!radioReady || !receiverEnabled) { sendJson(false, "CC1101 не готов к приёму.", 503); return; }
    if (bindingActive || radioBusy || otaInProgress) { sendJson(false, "Радиомодуль занят.", 409); return; }
    cancelLearning();
    snifferActive = true;
    learnTarget = CommandSlot::None;
    learnStartedMs = millis();
    resetCaptureState();
    captureArmed = true;
    setEvent("Сниффер запущен на 30 секунд. Нажмите кнопку пульта; сырые импульсы появятся в Serial и веб-интерфейсе.");
    sendJson(true, getEvent(), 202);
}

static void handleStorageFormat() {
    if (bindingActive || radioBusy || captureArmed || otaInProgress) { sendJson(false, "Устройство занято.", 409); return; }
    LittleFS.end();
    filesystemReady = false;
    if (!LittleFS.format()) { sendJson(false, "Не удалось отформатировать LittleFS.", 500); return; }
    filesystemReady = LittleFS.begin(false);
    if (!filesystemReady) { sendJson(false, "LittleFS отформатирована, но не смонтировалась.", 500); return; }
    for (uint8_t i = 0; i < COMMAND_COUNT; ++i) activeCommands[i] = StoredBurst{};
    preferences.remove("factory_id");
    setEvent("LittleFS отформатирована. Радиокоманды удалены.");
    sendJson(true, getEvent());
}

static void handleUpdateUpload() {
    HTTPUpload& upload = server.upload();
    if (upload.status == UPLOAD_FILE_START) {
        otaInProgress = true;
        otaSucceeded = false;
        cancelLearning();
        if (bindingActive || radioBusy) {
            Update.abort();
            return;
        }
        stopReceiver();
        setEvent(String("OTA: загрузка ") + upload.filename);
        if (!Update.begin(UPDATE_SIZE_UNKNOWN, U_FLASH)) Update.printError(Serial);
    } else if (upload.status == UPLOAD_FILE_WRITE) {
        if (!Update.hasError() && Update.write(upload.buf, upload.currentSize) != upload.currentSize) Update.printError(Serial);
    } else if (upload.status == UPLOAD_FILE_END) {
        otaSucceeded = !Update.hasError() && Update.end(true);
        otaInProgress = false;
        if (otaSucceeded) {
            setEvent(String("OTA: записано ") + upload.totalSize + " байт. Перезагрузка...");
            otaRestartAtMs = millis() + 1200;
        } else {
            Update.printError(Serial);
            setEvent("OTA завершилась ошибкой; прежняя прошивка сохранена.");
            if (radioReady) startReceiver();
        }
    } else if (upload.status == UPLOAD_FILE_ABORTED) {
        Update.abort();
        otaInProgress = false;
        setEvent("OTA отменена.");
        if (radioReady) startReceiver();
    }
}

static void handleUpdateResult() {
    if (otaSucceeded) server.send(200, "text/plain; charset=utf-8", "Прошивка принята. ESP32 перезагружается...");
    else server.send(500, "text/plain; charset=utf-8", "Ошибка OTA. Прежняя прошивка сохранена.");
}

static void handleImport() {
    if (bindingActive || radioBusy || captureArmed) { sendJson(false, "Сначала завершите обучение или передачу.", 409); return; }
    if (!filesystemReady) { sendJson(false, "LittleFS недоступна.", 503); return; }
    const String body = server.arg("plain");
    if (body.isEmpty() || body.length() > 120000) { sendJson(false, "Файл пустой или слишком большой.", 400); return; }
    String error;
    if (!importBackup(body, error)) {
        setEvent(error);
        sendJson(false, error, 400);
        return;
    }
    refreshProfileCommandMasks();
    setEvent("Все восемь профилей импортированы и готовы для Modbus RTU.");
    sendJson(true, getEvent());
}

static void handleWifiOff() {
    if (!wifiEnabled) {
        sendJson(true, "Wi-Fi уже выключен.");
        return;
    }
    if (bindingActive || radioBusy || otaInProgress) {
        sendJson(false, "Дождитесь окончания передачи или обновления.", 409);
        return;
    }
    setEvent("Пульты сохранены. Wi-Fi выключается; Modbus RTU и CC1101 продолжат работу.");
    wifiDisableAtMs = millis() + 1800;
    sendJson(true, getEvent());
}

static void disableWifiNow() {
    dnsServer.stop();
    server.stop();
    WiFi.softAPdisconnect(true);
    WiFi.mode(WIFI_OFF);
    wifiEnabled = false;
    wifiDisableAtMs = 0;
    setEvent("Wi-Fi выключен. Активно автономное управление Modbus RTU → CC1101.");
    Serial.println("Wi-Fi disabled; Modbus RTU and CC1101 remain active.");
}

static void startWebPortal() {
    WiFi.persistent(false);
    WiFi.mode(WIFI_AP);
    WiFi.setSleep(false);
    WiFi.softAPConfig(AP_IP, AP_GATEWAY, AP_SUBNET);
    const bool apOk = WiFi.softAP(AP_SSID); // intentionally open, no password
    if (!apOk) {
        wifiEnabled = false;
        setEvent("Не удалось запустить Wi-Fi точку ESP32.");
        return;
    }
    wifiEnabled = true;

    dnsServer.start(DNS_PORT, "*", AP_IP);

    server.on("/", HTTP_GET, handleRoot);
    server.on("/api/status", HTTP_GET, handleStatus);
    server.on("/api/learn", HTTP_POST, handleLearn);
    server.on("/api/send", HTTP_POST, handleSend);
    server.on("/api/erase", HTTP_POST, handleErase);
    server.on("/api/cancel", HTTP_POST, handleCancel);
    server.on("/api/profile/select", HTTP_POST, handleProfileSelect);
    server.on("/api/profile/name", HTTP_POST, handleProfileName);
    server.on("/api/profile/erase", HTTP_POST, handleProfileErase);
    server.on("/api/invert", HTTP_POST, handleInvert);
    server.on("/api/binding", HTTP_POST, handleBinding);
    server.on("/api/binding/cancel", HTTP_POST, handleBindingCancel);
    server.on("/api/radio/retry", HTTP_POST, handleRadioRetry);
    server.on("/api/import", HTTP_POST, handleImport);
    server.on("/api/wifi/off", HTTP_POST, handleWifiOff);
    server.on("/api/sniffer", HTTP_POST, handleSniffer);
    server.on("/api/storage/format", HTTP_POST, handleStorageFormat);
    server.on("/api/update", HTTP_POST, handleUpdateResult, handleUpdateUpload);
    server.on("/download/backup.json", HTTP_GET, handleBackupDownload);
    server.on("/download/factory_profiles.h", HTTP_GET, handleFactoryHeaderDownload);
    server.on("/download/signal.csv", HTTP_GET, handleSignalDownload);
    server.on("/download/live-signal.csv", HTTP_GET, handleLiveSignalDownload);

    // Apple captive network probes: serving the real page directly is more
    // reliable than returning a plain "Success" page for an offline device AP.
    server.on("/hotspot-detect.html", HTTP_ANY, handleRoot);
    server.on("/library/test/success.html", HTTP_ANY, handleRoot);
    server.on("/success.txt", HTTP_ANY, handleRoot);
    server.on("/canonical.html", HTTP_ANY, handleRoot);

    // Android / Windows captive probes.
    server.on("/generate_204", HTTP_ANY, redirectToPortal);
    server.on("/gen_204", HTTP_ANY, redirectToPortal);
    server.on("/ncsi.txt", HTTP_ANY, redirectToPortal);
    server.on("/connecttest.txt", HTTP_ANY, redirectToPortal);
    server.on("/redirect", HTTP_ANY, redirectToPortal);
    server.on("/fwlink", HTTP_ANY, redirectToPortal);
    server.onNotFound(redirectToPortal);
    server.begin();

    Serial.printf("Open Wi-Fi AP: %s\n", AP_SSID);
    Serial.printf("Portal: http://%s/\n", AP_IP.toString().c_str());
}

// ============================================================================
// Arduino entry points
// ============================================================================
void blindsSetup() {
    Serial.begin(115200);
    delay(400);
    Serial.println("\nESP32 + CC1101 Blinds Web v4.0 (Arduino IDE / Cursor / Codex)");
    Serial.printf("Arduino-ESP32 core major: %d\n", ESP_ARDUINO_VERSION_MAJOR);
    Serial.println("CC1101 VCC must be 3.3 V, never 5 V.");

    pinMode(PIN_STATUS_LED, OUTPUT);
    setStatusLed(false);

    stateMutex = xSemaphoreCreateMutex();
    radioMutex = xSemaphoreCreateMutex();
    modbus.begin(MODBUS_BAUD, PIN_RS485_RX, PIN_RS485_TX);
    Serial.printf(
        "Modbus RTU slave %u: %lu 8N1, RX GPIO%d, TX GPIO%d\n",
        MODBUS_SLAVE_ID,
        static_cast<unsigned long>(MODBUS_BAUD),
        PIN_RS485_RX,
        PIN_RS485_TX);

    preferences.begin("blind433", false);
    txInvert = preferences.getBool("invert", false);
    activeProfile = preferences.getUChar("active", 0);
    if (activeProfile >= PROFILE_COUNT) activeProfile = 0;
    loadBindingConfig();

    for (uint8_t p = 0; p < PROFILE_COUNT; ++p) {
        const String key = String("name") + String(p);
        profileNames[p] = preferences.getString(key.c_str(), String("Пульт ") + String(p + 1));
    }

    filesystemReady = LittleFS.begin(false);
    if (!filesystemReady) {
        setEvent("LittleFS не смонтировалась. Автоформатирование отключено для защиты записей.");
    } else {
        importFactoryProfilesIfNeeded();
        loadActiveProfile();
        refreshProfileCommandMasks();
    }

    startWebPortal();

    radioReady = radio.begin(PIN_CC1101_SCK, PIN_CC1101_MISO, PIN_CC1101_MOSI);
    if (radioReady) rmtReady = initializeRmt();

    if (radioReady && rmtReady) {
        startReceiver();
        if (radioReady) setEvent(String("РЕАЛЬНЫЙ режим готов. Подключитесь к ") + AP_SSID + " или откройте http://192.168.4.1/");
    } else {
        radioReady = false;
        setEvent(String("DEMO-режим: CC1101 не найден. Веб-интерфейс доступен через ") + AP_SSID + ".");
    }
}

void blindsLoop() {
    if (wifiEnabled) {
        dnsServer.processNextRequest();
        server.handleClient();
    }
    modbus.poll();
    processCompletedBurst();

    if (captureArmed && millis() - learnStartedMs > LEARN_TIMEOUT_MS) {
        cancelLearning("Время обучения истекло. Нажмите «Записать» и повторите.");
    }
    if (wifiDisableAtMs && static_cast<int32_t>(millis() - wifiDisableAtMs) >= 0) disableWifiNow();
    if (otaRestartAtMs && static_cast<int32_t>(millis() - otaRestartAtMs) >= 0) ESP.restart();
    delay(1);
}
