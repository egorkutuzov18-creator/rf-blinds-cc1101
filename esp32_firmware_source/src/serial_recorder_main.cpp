#include <Arduino.h>
#include <driver/gpio.h>
#include <driver/rmt.h>
#ifdef ENABLE_WIFI_CONTROLLER
#include <Update.h>
#endif

#ifdef ENABLE_CONTROLLER
#include "ModbusRtuServer.h"
#include "StoredRemoteDatabase.h"
#endif
#ifdef ENABLE_WIFI_CONTROLLER
#include "ControllerWifiService.h"
#endif

#ifndef USE_DIRECT_OOK
#include "CC1101Radio.h"
#endif

// ESP32 Dev Module + CC1101 wiring used by the assembled controller.
static constexpr int PIN_CC1101_CS = 21;
static constexpr int PIN_CC1101_SCK = 17;
static constexpr int PIN_CC1101_MISO = 16;
static constexpr int PIN_CC1101_MOSI = 2;
#ifndef CC1101_GDO2_PIN
#define CC1101_GDO2_PIN 26
#endif
#ifndef CC1101_GDO0_PIN
#define CC1101_GDO0_PIN 5
#endif
static constexpr int PIN_CC1101_GDO2 = CC1101_GDO2_PIN;
static constexpr int PIN_CC1101_GDO0 = CC1101_GDO0_PIN;
#ifdef DUAL_RADIO_MODE
static constexpr int PIN_OOK_RX = 26;
static constexpr int PIN_OOK_TX = 27;
#endif
#ifndef CAPTURE_INPUT_PIN
#define CAPTURE_INPUT_PIN CC1101_GDO2_PIN
#endif
static constexpr int PIN_CAPTURE_INPUT_DEFAULT = CAPTURE_INPUT_PIN;
static constexpr int PIN_LED = 4;
#ifdef ENABLE_CONTROLLER
static constexpr int PIN_RS485_RX = 32;
static constexpr int PIN_RS485_TX = 33;
static constexpr uint8_t MODBUS_SLAVE_ID = 1;
static constexpr uint32_t MODBUS_BAUD = 9600;
#endif

static constexpr uint32_t RF_FREQUENCY_HZ = 433920000UL;
static constexpr const char* FIRMWARE_BUILD = "USB_WIFI_OTA_CC1101_20260803_8";
static constexpr size_t MAX_COMMAND_LINE_BYTES = 384;
#ifndef CC1101_PA_VALUE
#define CC1101_PA_VALUE 0xC0
#endif
static constexpr uint32_t PACKET_SILENCE_US = 28000;
static constexpr uint32_t MIN_EDGE_US = 40;
static constexpr uint16_t MAX_PULSES = 4096;
static constexpr uint16_t MIN_PACKET_PULSES = 4;
static constexpr rmt_channel_t TX_RMT_CHANNEL = RMT_CHANNEL_0;

#ifndef USE_DIRECT_OOK
CC1101Radio radio(PIN_CC1101_CS, PIN_CC1101_GDO0, PIN_CC1101_GDO2);
#endif
portMUX_TYPE captureMux = portMUX_INITIALIZER_UNLOCKED;

static volatile int16_t pulses[MAX_PULSES];
static int16_t txPulses[MAX_PULSES];
static rmt_item32_t txItems[(MAX_PULSES + 1) / 2 + 1];
static volatile uint16_t pulseCount = 0;
static volatile uint32_t lastEdgeUs = 0;
static volatile int8_t lastLevel = LOW;
static volatile bool captureStarted = false;
static volatile bool packetReady = false;
static volatile uint32_t ignoredShort = 0;
static volatile uint32_t bufferResets = 0;
static uint32_t packetNumber = 0;
static bool receiverReady = false;
static bool rmtReady = false;
static int activeCapturePin = PIN_CAPTURE_INPUT_DEFAULT;
static int activeTransmitPin = PIN_CC1101_GDO0;
#ifdef ENABLE_CONTROLLER
static bool executeStoredCommand(uint8_t profileIndex, uint8_t command);
static uint16_t readControllerRegister(uint16_t address);
StoredRemoteDatabase remoteDatabase;
HardwareSerial rs485Serial(2);
ModbusRtuServer modbus(
    rs485Serial, MODBUS_SLAVE_ID, executeStoredCommand, readControllerRegister);
static bool controllerTransmitting = false;
static uint16_t controllerLastProfile = 0;
static uint16_t controllerLastCommand = 0;
static uint16_t controllerLastResult = 0;
static uint16_t controllerLastCommands[StoredRemoteDatabase::PROFILE_COUNT]{};
#endif
#ifdef ENABLE_WIFI_CONTROLLER
ControllerWifiService wifiService;
static Stream* activeCommandStream = &Serial;
static String wifiCommandBuffer;
static uint32_t lastUsbAppHeartbeatMs = 0;
static constexpr uint32_t USB_APP_TIMEOUT_MS = 12000;
static constexpr uint32_t OTA_ARM_WINDOW_MS = 60000;
static constexpr uint32_t OTA_RECEIVE_TIMEOUT_MS = 60000;
static constexpr const char* OTA_PIN = "87654321";
static uint32_t otaArmedUntilMs = 0;
#endif
static String usbCommandBuffer;
#ifdef DUAL_RADIO_MODE
enum class RadioMode : uint8_t { OOK, CC1101 };
static RadioMode activeMode = RadioMode::OOK;
static bool cc1101Ready = false;
#endif

static void resetCapture() {
    portENTER_CRITICAL(&captureMux);
    pulseCount = 0;
    ignoredShort = 0;
    bufferResets = 0;
    captureStarted = false;
    packetReady = false;
    lastEdgeUs = micros();
    lastLevel = digitalRead(activeCapturePin);
    portEXIT_CRITICAL(&captureMux);
}

static Stream& commandIo() {
#ifdef ENABLE_WIFI_CONTROLLER
    return *activeCommandStream;
#else
    return Serial;
#endif
}

#ifdef ENABLE_WIFI_CONTROLLER
static bool usbAppConnected() {
    return lastUsbAppHeartbeatMs != 0 &&
        static_cast<uint32_t>(millis() - lastUsbAppHeartbeatMs) <= USB_APP_TIMEOUT_MS;
}

static const char* noteConnectionActivity(Stream& input) {
    if (&input == static_cast<Stream*>(&Serial)) {
        lastUsbAppHeartbeatMs = millis();
        return "USB";
    }
    return "WIFI";
}
#endif

static void emitPacketTo(Print& output, uint16_t count, uint32_t shortCount, uint32_t resetCount) {
    output.printf("@BEGIN,%lu,%u,%lu,%lu,%lu\n",
                  static_cast<unsigned long>(packetNumber), count,
                  static_cast<unsigned long>(micros()),
                  static_cast<unsigned long>(shortCount),
                  static_cast<unsigned long>(resetCount));
    output.print("@DATA,");
    for (uint16_t i = 0; i < count; ++i) {
        output.print(pulses[i]);
        if (i + 1 < count) output.print(',');
    }
    output.println();
    output.printf("@END,%lu\n", static_cast<unsigned long>(packetNumber));
}

void IRAM_ATTR onRadioEdge() {
    if (!receiverReady || packetReady) return;
    const uint32_t now = micros();
    const int8_t currentLevel = static_cast<int8_t>(gpio_get_level(static_cast<gpio_num_t>(activeCapturePin)));

    portENTER_CRITICAL_ISR(&captureMux);
    const uint32_t duration = now - lastEdgeUs;
    const int8_t previousLevel = lastLevel;
    lastEdgeUs = now;
    lastLevel = currentLevel;

    if (!captureStarted) {
        captureStarted = true;
        portEXIT_CRITICAL_ISR(&captureMux);
        return;
    }

    // A long pause separates packets. If the main loop was busy printing the
    // previous packet, discard stale chatter and begin at this fresh edge.
    if (duration >= PACKET_SILENCE_US) {
        pulseCount = 0;
        ignoredShort = 0;
        ++bufferResets;
        portEXIT_CRITICAL_ISR(&captureMux);
        return;
    }

    if (duration < MIN_EDGE_US) {
        ++ignoredShort;
    } else if (duration <= 32767) {
        if (pulseCount >= MAX_PULSES) {
            pulseCount = 0;
            ignoredShort = 0;
            ++bufferResets;
        }
        pulses[pulseCount++] = previousLevel == HIGH
            ? static_cast<int16_t>(duration)
            : static_cast<int16_t>(-static_cast<int32_t>(duration));
    }
    portEXIT_CRITICAL_ISR(&captureMux);
}

static void emitPacket() {
    uint16_t count;
    uint32_t shortCount;
    uint32_t resetCount;
    portENTER_CRITICAL(&captureMux);
    count = pulseCount;
    shortCount = ignoredShort;
    resetCount = bufferResets;
    packetReady = true;
    portEXIT_CRITICAL(&captureMux);

    if (count >= MIN_PACKET_PULSES) {
        ++packetNumber;
        digitalWrite(PIN_LED, HIGH);
        emitPacketTo(Serial, count, shortCount, resetCount);
        Serial.flush();
#ifdef ENABLE_WIFI_CONTROLLER
        if (wifiService.hasClient() && wifiService.streamEnabled()) {
            emitPacketTo(wifiService.client(), count, shortCount, resetCount);
            wifiService.client().flush();
        }
#endif
        digitalWrite(PIN_LED, LOW);
    }
    resetCapture();
}

static bool initializeRmt(int transmitPin) {
    rmt_config_t config{};
    config.rmt_mode = RMT_MODE_TX;
    config.channel = TX_RMT_CHANNEL;
    config.gpio_num = static_cast<gpio_num_t>(transmitPin);
    config.mem_block_num = 8;
    config.clk_div = 80; // 1 microsecond ticks with the 80 MHz APB clock
    config.tx_config.loop_en = false;
    config.tx_config.carrier_en = false;
    config.tx_config.idle_output_en = true;
    config.tx_config.idle_level = RMT_IDLE_LEVEL_LOW;
    if (rmt_config(&config) != ESP_OK) return false;
    return rmt_driver_install(TX_RMT_CHANNEL, 0, 0) == ESP_OK;
}

static void stopRmt() {
    if (rmtReady) {
        rmt_wait_tx_done(TX_RMT_CHANNEL, pdMS_TO_TICKS(100));
        rmt_driver_uninstall(TX_RMT_CHANNEL);
        rmtReady = false;
    }
    pinMode(activeTransmitPin, OUTPUT);
    digitalWrite(activeTransmitPin, LOW);
}

#ifdef DUAL_RADIO_MODE
static const char* modeName() {
    return activeMode == RadioMode::OOK ? "OOK" : "CC1101";
}

static int blockedTransmitPin() {
    return activeMode == RadioMode::OOK ? PIN_CC1101_GDO0 : PIN_OOK_TX;
}

static bool transmitInterlockOk() {
    return digitalRead(blockedTransmitPin()) == LOW;
}

static void printHardwareStatus() {
    const int blockedPin = blockedTransmitPin();
    const int blockedLow = digitalRead(blockedPin) == LOW ? 1 : 0;
    if (activeMode == RadioMode::CC1101) {
        const uint8_t state = radio.marcState();
        Serial.printf(
            "@STATUS,MODE=%s,ACTIVE_RX=%d,ACTIVE_TX=%d,BLOCKED_TX=%d,BLOCKED_LOW=%d,"
            "CC_DETECTED=%d,CC_PART=%02X,CC_VERSION=%02X,CC_STATE=%02X,FW=%s\n",
            modeName(), activeCapturePin, activeTransmitPin, blockedPin, blockedLow,
            cc1101Ready ? 1 : 0, radio.partNumber(), radio.version(), state, FIRMWARE_BUILD);
    } else {
        // Do not access SPI here: selecting CC1101 over SPI would wake it from
        // SPWD.  SLEEP is guaranteed by selectRadioMode() before GPIO32 is
        // clamped LOW by the ESP32.
        Serial.printf(
            "@STATUS,MODE=%s,ACTIVE_RX=%d,ACTIVE_TX=%d,BLOCKED_TX=%d,BLOCKED_LOW=%d,"
            "CC_DETECTED=%d,CC_PART=%02X,CC_VERSION=%02X,CC_STATE=SLEEP,FW=%s\n",
            modeName(), activeCapturePin, activeTransmitPin, blockedPin, blockedLow,
            cc1101Ready ? 1 : 0, radio.partNumber(), radio.version(), FIRMWARE_BUILD);
    }
    Serial.flush();
}

static bool selectRadioMode(RadioMode requested) {
    receiverReady = false;
    detachInterrupt(digitalPinToInterrupt(activeCapturePin));
    stopRmt();

    // This line is the central anti-jamming interlock: the inexpensive OOK
    // transmitter is never allowed to float while CC1101 is selected.
    pinMode(PIN_OOK_TX, OUTPUT);
    digitalWrite(PIN_OOK_TX, LOW);

    if (requested == RadioMode::CC1101) {
        if (!cc1101Ready) return false;
        activeMode = RadioMode::CC1101;
        activeCapturePin = PIN_CC1101_GDO2;
        activeTransmitPin = PIN_CC1101_GDO0;
        pinMode(activeCapturePin, INPUT);
        if (!radio.enterReceive(RF_FREQUENCY_HZ)) return false;
    } else {
        activeMode = RadioMode::OOK;
        radio.powerDown();
        activeCapturePin = PIN_OOK_RX;
        activeTransmitPin = PIN_OOK_TX;
        pinMode(PIN_CC1101_GDO0, OUTPUT);
        digitalWrite(PIN_CC1101_GDO0, LOW);
        pinMode(activeCapturePin, INPUT);
    }

    rmtReady = initializeRmt(activeTransmitPin);
    if (!rmtReady) return false;
    if (!transmitInterlockOk()) {
        Serial.printf("@ERROR,TX_INTERLOCK_FAILED,GPIO_%d\n", blockedTransmitPin());
        return false;
    }
    resetCapture();
    receiverReady = true;
    attachInterrupt(digitalPinToInterrupt(activeCapturePin), onRadioEdge, CHANGE);
    Serial.printf("@MODE,OK,%s,RX_%d,TX_%d\n", modeName(), activeCapturePin, activeTransmitPin);
    Serial.flush();
    return true;
}
#endif

static uint16_t buildTxItems(const int16_t* values, uint16_t count, bool invert) {
    uint16_t itemCount = 0;
    for (uint16_t index = 0; index < count; index += 2) {
        const int32_t first = values[index];
        uint32_t firstDuration = static_cast<uint32_t>(first >= 0 ? first : -first);
        if (!firstDuration) firstDuration = 1;
        if (firstDuration > 32767) firstDuration = 32767;
        bool firstLevel = first >= 0;
        if (invert) firstLevel = !firstLevel;

        uint32_t secondDuration = 1;
        bool secondLevel = false;
        if (index + 1 < count) {
            const int32_t second = values[index + 1];
            secondDuration = static_cast<uint32_t>(second >= 0 ? second : -second);
            if (!secondDuration) secondDuration = 1;
            if (secondDuration > 32767) secondDuration = 32767;
            secondLevel = second >= 0;
            if (invert) secondLevel = !secondLevel;
        }
        txItems[itemCount].level0 = firstLevel ? 1 : 0;
        txItems[itemCount].duration0 = firstDuration;
        txItems[itemCount].level1 = secondLevel ? 1 : 0;
        txItems[itemCount].duration1 = secondDuration;
        ++itemCount;
    }
    return itemCount;
}

static void resumeReceiver() {
    resetCapture();
#ifdef ENABLE_WIFI_CONTROLLER
    if (wifiService.modbusOnly()) {
        detachInterrupt(digitalPinToInterrupt(activeCapturePin));
        radio.idle();
        receiverReady = false;
        return;
    }
#endif
#ifdef DUAL_RADIO_MODE
    if (activeMode == RadioMode::CC1101 && !radio.enterReceive(RF_FREQUENCY_HZ)) {
        commandIo().println("@ERROR,CC1101_RX_RESUME_FAILED");
        receiverReady = false;
        return;
    }
#elif !defined(USE_DIRECT_OOK)
    if (!radio.enterReceive(RF_FREQUENCY_HZ)) {
        commandIo().println("@ERROR,CC1101_RX_RESUME_FAILED");
        receiverReady = false;
        return;
    }
#endif
    receiverReady = true;
    attachInterrupt(digitalPinToInterrupt(activeCapturePin), onRadioEdge, CHANGE);
}

static void handleTransmitCommand(const String& line) {
    unsigned requestedCount = 0;
    unsigned requestedInvert = 0;
    unsigned long requestedFrequency = RF_FREQUENCY_HZ;
    const int parsed = sscanf(line.c_str(), "@TXBIN,%u,%u,%lu", &requestedCount, &requestedInvert, &requestedFrequency);
    if (parsed < 2 ||
        requestedCount < 2 || requestedCount > MAX_PULSES) {
        commandIo().println("@TXERROR,BAD_HEADER");
        return;
    }
#ifdef ENABLE_CONTROLLER
    controllerTransmitting = true;
#endif

    receiverReady = false;
    detachInterrupt(digitalPinToInterrupt(activeCapturePin));
#ifdef DUAL_RADIO_MODE
    if (activeMode == RadioMode::CC1101) radio.idle();
#elif !defined(USE_DIRECT_OOK)
    radio.idle();
#endif
    commandIo().printf("@TXREADY,%u\n", requestedCount);
    commandIo().flush();

    const size_t expected = requestedCount * sizeof(int16_t);
    commandIo().setTimeout(4000);
    const size_t received = commandIo().readBytes(reinterpret_cast<char*>(txPulses), expected);
    if (received != expected) {
        commandIo().printf("@TXERROR,SHORT_DATA,%u,%u\n", static_cast<unsigned>(received), static_cast<unsigned>(expected));
#ifdef ENABLE_CONTROLLER
        controllerTransmitting = false;
#endif
        resumeReceiver();
        return;
    }

    const uint16_t itemCount = buildTxItems(txPulses, static_cast<uint16_t>(requestedCount), requestedInvert != 0);
    if (requestedFrequency < 430000000UL || requestedFrequency > 440000000UL) requestedFrequency = RF_FREQUENCY_HZ;
#ifdef MONITOR_CC1101_TX
    resetCapture();
    receiverReady = true;
    attachInterrupt(digitalPinToInterrupt(PIN_CAPTURE_INPUT), onRadioEdge, CHANGE);
#endif
    bool ok = rmtReady;
#ifdef DUAL_RADIO_MODE
    if (activeMode == RadioMode::CC1101) ok = ok && radio.enterTransmit(requestedFrequency, CC1101_PA_VALUE);
#elif !defined(USE_DIRECT_OOK)
    ok = ok && radio.enterTransmit(requestedFrequency, CC1101_PA_VALUE);
#endif
#ifdef DUAL_RADIO_MODE
    const int blockedPin = blockedTransmitPin();
    const int blockedLow = digitalRead(blockedPin) == LOW ? 1 : 0;
    if (activeMode == RadioMode::CC1101) {
        Serial.printf(
            "@TXPATH,MODE=%s,TX=%d,BLOCKED_TX=%d,BLOCKED_LOW=%d,CC_DETECTED=%d,CC_STATE=%02X,FW=%s\n",
            modeName(), activeTransmitPin, blockedPin, blockedLow,
            cc1101Ready ? 1 : 0, radio.marcState(), FIRMWARE_BUILD);
    } else {
        Serial.printf(
            "@TXPATH,MODE=%s,TX=%d,BLOCKED_TX=%d,BLOCKED_LOW=%d,CC_DETECTED=%d,CC_STATE=SLEEP,FW=%s\n",
            modeName(), activeTransmitPin, blockedPin, blockedLow,
            cc1101Ready ? 1 : 0, FIRMWARE_BUILD);
    }
    Serial.flush();
    ok = ok && blockedLow == 1;
#endif
    if (ok) ok = rmt_write_items(TX_RMT_CHANNEL, txItems, itemCount, true) == ESP_OK;
    if (ok) ok = rmt_wait_tx_done(TX_RMT_CHANNEL, pdMS_TO_TICKS(10000)) == ESP_OK;
#ifdef DUAL_RADIO_MODE
    if (activeMode == RadioMode::CC1101) radio.idle();
#elif !defined(USE_DIRECT_OOK)
    radio.idle();
#endif
    digitalWrite(activeTransmitPin, LOW);
#ifdef MONITOR_CC1101_TX
    delay((PACKET_SILENCE_US / 1000) + 8);
    receiverReady = false;
    detachInterrupt(digitalPinToInterrupt(PIN_CAPTURE_INPUT));
    if (captureStarted && pulseCount >= MIN_PACKET_PULSES) {
        Serial.printf("@TXMONITOR,%u\n", pulseCount);
        emitPacket();
    } else {
        Serial.println("@TXMONITOR,0");
    }
#endif
    commandIo().printf("@TXDONE,%u,%u,%lu\n", ok ? 1 : 0, requestedCount, requestedFrequency);
    commandIo().flush();
#ifdef ENABLE_CONTROLLER
    controllerTransmitting = false;
#endif
    resumeReceiver();
}

#ifdef ENABLE_CONTROLLER
static bool executeStoredCommand(uint8_t profileIndex, uint8_t command) {
    controllerLastProfile = profileIndex + 1;
    controllerLastCommand = command;
    if (profileIndex >= StoredRemoteDatabase::PROFILE_COUNT || command < 1 || command > 4) {
        controllerLastResult = 2;
        return false;
    }
    if (!rmtReady || controllerTransmitting) {
        controllerLastResult = 3;
        return false;
    }
    const uint16_t pulseCount = remoteDatabase.loadCommand(
        profileIndex, command - 1, txPulses, MAX_PULSES);
    if (!pulseCount) {
        controllerLastResult = 4;
        return false;
    }

    controllerTransmitting = true;
    receiverReady = false;
    detachInterrupt(digitalPinToInterrupt(activeCapturePin));
    radio.idle();
    digitalWrite(PIN_LED, HIGH);
    const uint16_t itemCount = buildTxItems(txPulses, pulseCount, false);
    bool ok = radio.enterTransmit(RF_FREQUENCY_HZ, CC1101_PA_VALUE);
    if (ok) ok = rmt_write_items(TX_RMT_CHANNEL, txItems, itemCount, true) == ESP_OK;
    if (ok) ok = rmt_wait_tx_done(TX_RMT_CHANNEL, pdMS_TO_TICKS(10000)) == ESP_OK;
    radio.idle();
    digitalWrite(activeTransmitPin, LOW);
    digitalWrite(PIN_LED, LOW);
    resumeReceiver();
    controllerTransmitting = false;
    controllerLastResult = ok ? 1 : 5;
    if (ok) controllerLastCommands[profileIndex] = command;
    return ok;
}

static uint16_t readControllerRegister(uint16_t address) {
    if (address == 0) {
        uint16_t flags = 0;
        if (radio.detected()) flags |= 1U << 0;
        if (rmtReady) flags |= 1U << 1;
        if (controllerTransmitting) flags |= 1U << 2;
        if (remoteDatabase.valid()) flags |= 1U << 3;
        return flags;
    }
    if (address == 1) return controllerLastProfile;
    if (address == 2) return controllerLastCommand;
    if (address == 3) return controllerLastResult;
    if (address >= 10 && address < 10 + StoredRemoteDatabase::PROFILE_COUNT) {
        return remoteDatabase.commandMask(address - 10);
    }
    if (address >= 100 && address < 100 + StoredRemoteDatabase::PROFILE_COUNT) {
        return controllerLastCommands[address - 100];
    }
    return 0;
}

static void handleDatabasePut(const String& line) {
    unsigned long requestedLength = 0;
    unsigned long requestedCrc = 0;
    if (sscanf(line.c_str(), "@DBPUT,%lu,%lx", &requestedLength, &requestedCrc) != 2 ||
        requestedLength > StoredRemoteDatabase::MAX_DATABASE_BYTES) {
        commandIo().println("@DBERROR,BAD_HEADER");
        return;
    }
    receiverReady = false;
    detachInterrupt(digitalPinToInterrupt(activeCapturePin));
    commandIo().printf("@DBREADY,%lu\n", requestedLength);
    commandIo().flush();
    commandIo().setTimeout(1000);
    const bool ok = remoteDatabase.receive(
        commandIo(), static_cast<uint32_t>(requestedLength),
        static_cast<uint32_t>(requestedCrc));
    commandIo().printf(
        "@DBDONE,%u,%lu,%08lX\n",
        ok ? 1 : 0,
        static_cast<unsigned long>(remoteDatabase.length()),
        static_cast<unsigned long>(remoteDatabase.crc()));
    commandIo().flush();
    resumeReceiver();
}

static void handleDatabaseInfo() {
    commandIo().printf(
        "@DBINFO,%u,%lu,%08lX\n",
        remoteDatabase.valid() ? 1 : 0,
        static_cast<unsigned long>(remoteDatabase.length()),
        static_cast<unsigned long>(remoteDatabase.crc()));
    commandIo().flush();
}

static void handleDatabaseGet() {
    if (!remoteDatabase.valid()) {
        commandIo().println("@DBERROR,EMPTY");
        return;
    }
    receiverReady = false;
    detachInterrupt(digitalPinToInterrupt(activeCapturePin));
    commandIo().printf(
        "@DBDATA,%lu,%08lX\n",
        static_cast<unsigned long>(remoteDatabase.length()),
        static_cast<unsigned long>(remoteDatabase.crc()));
    commandIo().flush();
    const bool ok = remoteDatabase.sendTo(commandIo());
    commandIo().printf("\n@DBEND,%u\n", ok ? 1 : 0);
    commandIo().flush();
    resumeReceiver();
}
#endif

static int hexNibble(char value) {
    if (value >= '0' && value <= '9') return value - '0';
    if (value >= 'a' && value <= 'f') return value - 'a' + 10;
    if (value >= 'A' && value <= 'F') return value - 'A' + 10;
    return -1;
}

static bool decodeHex(const String& encoded, String& decoded) {
    decoded = "";
    if (encoded.length() % 2 != 0) return false;
    decoded.reserve(encoded.length() / 2);
    for (size_t i = 0; i < encoded.length(); i += 2) {
        const int high = hexNibble(encoded[i]);
        const int low = hexNibble(encoded[i + 1]);
        if (high < 0 || low < 0) return false;
        decoded += static_cast<char>((high << 4) | low);
    }
    return true;
}

static void handleWifiConfig(const String& line) {
#ifdef ENABLE_WIFI_CONTROLLER
    const int firstComma = line.indexOf(',');
    const int secondComma = line.indexOf(',', firstComma + 1);
    if (firstComma < 0 || secondComma < 0) {
        commandIo().println("@WIFICONFIG,ERROR,BAD_HEADER");
        return;
    }
    String ssid;
    String password;
    if (!decodeHex(line.substring(firstComma + 1, secondComma), ssid) ||
        !decodeHex(line.substring(secondComma + 1), password) ||
        ssid.isEmpty() || ssid.length() > 32 ||
        (!password.isEmpty() && (password.length() < 8 || password.length() > 63))) {
        commandIo().println("@WIFICONFIG,ERROR,BAD_VALUE");
        return;
    }
    wifiService.configure(ssid, password);
    commandIo().println("@WIFICONFIG,OK");
    wifiService.writeStatus(commandIo());
#else
    commandIo().println("@WIFICONFIG,ERROR,UNSUPPORTED");
#endif
}

#ifdef ENABLE_WIFI_CONTROLLER
static bool otaIsArmed() {
    return otaArmedUntilMs != 0 &&
        static_cast<int32_t>(otaArmedUntilMs - millis()) > 0;
}

static void handleOtaArm(Stream& input, const String& line) {
    if (&input != static_cast<Stream*>(&wifiService.client())) {
        commandIo().println("@OTAARM,ERROR,WIFI_ONLY");
        return;
    }
    const int comma = line.indexOf(',');
    if (comma < 0 || line.substring(comma + 1) != OTA_PIN) {
        otaArmedUntilMs = 0;
        commandIo().println("@OTAARM,ERROR,DENIED");
        return;
    }
    otaArmedUntilMs = millis() + OTA_ARM_WINDOW_MS;
    commandIo().printf("@OTAARM,OK,%lu\n", static_cast<unsigned long>(OTA_ARM_WINDOW_MS / 1000));
    commandIo().flush();
}

static void handleOtaBegin(Stream& input, const String& line) {
    if (&input != static_cast<Stream*>(&wifiService.client())) {
        commandIo().println("@OTAERROR,WIFI_ONLY");
        return;
    }
    if (!otaIsArmed()) {
        commandIo().println("@OTAERROR,NOT_ARMED");
        return;
    }
    otaArmedUntilMs = 0; // Every upload requires a fresh explicit authorization.

    unsigned long requestedLength = 0;
    char requestedMd5[33]{};
    if (sscanf(line.c_str(), "@OTABEGIN,%lu,%32[0-9a-fA-F]", &requestedLength, requestedMd5) != 2 ||
        requestedLength < 65536 || requestedLength > ESP.getFreeSketchSpace() ||
        strlen(requestedMd5) != 32) {
        commandIo().println("@OTAERROR,BAD_HEADER");
        return;
    }
    if (!Update.begin(static_cast<size_t>(requestedLength), U_FLASH)) {
        commandIo().printf("@OTAERROR,BEGIN_%u\n", Update.getError());
        return;
    }
    if (!Update.setMD5(requestedMd5)) {
        Update.abort();
        commandIo().println("@OTAERROR,BAD_MD5");
        return;
    }

    receiverReady = false;
    detachInterrupt(digitalPinToInterrupt(activeCapturePin));
    wifiService.setStreamEnabled(false);
    commandIo().printf("@OTAREADY,%lu\n", requestedLength);
    commandIo().flush();
    input.setTimeout(4000);

    uint8_t buffer[2048];
    size_t total = 0;
    uint32_t lastDataMs = millis();
    bool writeOk = true;
    while (total < requestedLength &&
           static_cast<uint32_t>(millis() - lastDataMs) < OTA_RECEIVE_TIMEOUT_MS) {
        const size_t wanted = min(sizeof(buffer), static_cast<size_t>(requestedLength - total));
        const size_t received = input.readBytes(reinterpret_cast<char*>(buffer), wanted);
        if (!received) {
            delay(1);
            continue;
        }
        lastDataMs = millis();
        if (Update.write(buffer, received) != received) {
            writeOk = false;
            break;
        }
        total += received;
        delay(0);
    }

    const bool complete = writeOk && total == requestedLength;
    const bool installed = complete && Update.end(false) && Update.isFinished();
    if (!installed) {
        const uint8_t error = Update.getError();
        Update.abort();
        commandIo().printf("@OTAERROR,WRITE_%u,%u,%lu,%lu\n",
                           error, complete ? 1 : 0,
                           static_cast<unsigned long>(total), requestedLength);
        commandIo().flush();
        resumeReceiver();
        return;
    }

    commandIo().printf("@OTADONE,1,%lu,%s\n", requestedLength, requestedMd5);
    commandIo().flush();
    delay(500);
    ESP.restart();
}
#endif

static void dispatchCommand(Stream& input, const String& line) {
#ifdef ENABLE_WIFI_CONTROLLER
    activeCommandStream = &input;
    const bool wifiInput = &input == static_cast<Stream*>(&wifiService.client());
    const bool housekeeping = line.startsWith("@PING") ||
        line.startsWith("@NETSTATUS?") || line.startsWith("@WORKMODE?") ||
        line == "@STREAM,0";
    if (wifiInput && !housekeeping) wifiService.noteControlActivity();
#endif
    if (line.startsWith("@TXBIN,")) handleTransmitCommand(line);
    else if (line.startsWith("@PING")) {
#ifdef ENABLE_WIFI_CONTROLLER
        const char* transport = noteConnectionActivity(input);
        commandIo().printf("@PONG,TRANSPORT=%s\n", transport);
#else
        commandIo().println("@PONG");
#endif
    }
#ifdef ENABLE_CONTROLLER
    else if (line.startsWith("@DBPUT,")) handleDatabasePut(line);
    else if (line.startsWith("@DBINFO?")) handleDatabaseInfo();
    else if (line.startsWith("@DBGET")) handleDatabaseGet();
#endif
#ifdef ENABLE_WIFI_CONTROLLER
    else if (line.startsWith("@WIFICONFIG,")) handleWifiConfig(line);
    else if (line.startsWith("@WORKMODE,MODBUS")) {
        commandIo().println("@WORKMODE,OK,MODBUS_ONLY");
        commandIo().flush();
        wifiService.requestModbusOnly();
    } else if (line.startsWith("@WORKMODE?")) {
        commandIo().printf("@WORKMODE,OK,%s\n", wifiService.modbusOnly() ? "MODBUS_ONLY" : "COMMISSIONING");
    }
    else if (line.startsWith("@OTAARM,")) handleOtaArm(input, line);
    else if (line.startsWith("@OTABEGIN,")) handleOtaBegin(input, line);
    else if (line.startsWith("@WIFICLEAR")) {
        wifiService.clearCredentials();
        commandIo().println("@WIFICLEAR,OK");
        wifiService.writeStatus(commandIo());
    } else if (line.startsWith("@NETSTATUS?")) {
        const char* transport = noteConnectionActivity(input);
        wifiService.writeStatus(commandIo(), usbAppConnected(), transport);
    } else if (line.startsWith("@STREAM,")) {
        const bool enabled = line.substring(8).toInt() != 0;
        if (enabled) resetCapture();
        wifiService.setStreamEnabled(enabled);
        commandIo().printf("@STREAM,OK,%u\n", enabled ? 1 : 0);
        commandIo().flush();
    }
#endif
#ifdef DUAL_RADIO_MODE
    else if (line.startsWith("@MODE,OOK")) {
        if (!selectRadioMode(RadioMode::OOK)) Serial.println("@MODE,ERROR,OOK");
    } else if (line.startsWith("@MODE,CC1101")) {
        if (!selectRadioMode(RadioMode::CC1101)) Serial.println("@MODE,ERROR,CC1101");
    } else if (line.startsWith("@MODE?")) {
        Serial.printf("@MODE,OK,%s,RX_%d,TX_%d\n", modeName(), activeCapturePin, activeTransmitPin);
    } else if (line.startsWith("@STATUS?")) {
        printHardwareStatus();
    }
#endif
#ifdef ENABLE_WIFI_CONTROLLER
    activeCommandStream = &Serial;
#endif
}

static void processCommand(Stream& input, String& buffer) {
    // Only consume bytes already present. A client that sends half a command
    // can no longer hold the main loop and Modbus polling inside
    // readStringUntil() for several seconds.
    while (input.available()) {
        const int value = input.read();
        if (value < 0) return;
        const char character = static_cast<char>(value);
        if (character == '\r') continue;
        if (character == '\n') {
            if (!buffer.isEmpty()) {
                const String line = buffer;
                buffer = "";
                dispatchCommand(input, line);
                // A dispatched command may synchronously consume a following
                // binary body, so re-evaluate available bytes next loop pass.
                return;
            }
            continue;
        }
        if (buffer.length() >= MAX_COMMAND_LINE_BYTES) {
            buffer = "";
#ifdef ENABLE_WIFI_CONTROLLER
            activeCommandStream = &input;
#endif
            commandIo().println("@ERROR,COMMAND_LINE_TOO_LONG");
            commandIo().flush();
#ifdef ENABLE_WIFI_CONTROLLER
            activeCommandStream = &Serial;
#endif
            return;
        }
        buffer += character;
    }
}

#ifdef ENABLE_WIFI_CONTROLLER
static void sendNetworkHandshake() {
    WiFiClient& client = wifiService.client();
    client.printf("@BOOT,ESP32_CC1101_USB_WIFI_MODBUS_CONTROLLER,2,FW_%s\n", FIRMWARE_BUILD);
    client.printf(
        "@CONTROLLER,STORAGE_%u,DATABASE_%u,DBLEN_%lu,MODBUS_%u_%lu,RX_%d,TX_%d,WIFI_1,TCP_%u\n",
        remoteDatabase.valid() ? 1 : 0,
        remoteDatabase.valid() ? 1 : 0,
        static_cast<unsigned long>(remoteDatabase.length()),
        MODBUS_SLAVE_ID,
        static_cast<unsigned long>(MODBUS_BAUD),
        PIN_RS485_RX,
        PIN_RS485_TX,
        ControllerWifiService::TCP_PORT);
    wifiService.writeStatus(client);
#ifndef USE_DIRECT_OOK
    client.printf("@READY,%lu,PARTNUM_%02X,VERSION_%02X\n",
                  static_cast<unsigned long>(RF_FREQUENCY_HZ),
                  radio.partNumber(), radio.version());
#endif
    client.flush();
}
#endif

void setup() {
    Serial.begin(115200);
    delay(500);
    pinMode(PIN_LED, OUTPUT);
    digitalWrite(PIN_LED, LOW);
    pinMode(activeCapturePin, INPUT);

    #ifdef DUAL_RADIO_MODE
    Serial.printf("@BOOT,ESP32_DUAL_RADIO_RECORDER,2,FW_%s\n", FIRMWARE_BUILD);
    pinMode(PIN_OOK_TX, OUTPUT);
    digitalWrite(PIN_OOK_TX, LOW);
    cc1101Ready = radio.begin(PIN_CC1101_SCK, PIN_CC1101_MISO, PIN_CC1101_MOSI);
    if (!cc1101Ready) Serial.println("@ERROR,CC1101_NOT_DETECTED");
    else radio.powerDown();
    if (!selectRadioMode(RadioMode::OOK)) {
        Serial.println("@ERROR,OOK_MODE_INIT_FAILED");
        return;
    }
    Serial.printf("@READY,%lu,DUAL,MODE_OOK,OOK_RX_%d,OOK_TX_%d,CC_RX_%d,CC_TX_%d\n",
                  static_cast<unsigned long>(RF_FREQUENCY_HZ),
                  PIN_OOK_RX, PIN_OOK_TX, PIN_CC1101_GDO2, PIN_CC1101_GDO0);
    return;
    #elif defined(USE_DIRECT_OOK)
    Serial.println("@BOOT,ESP32_DIRECT_OOK_RECORDER,1");
    #else
    #ifdef ENABLE_CONTROLLER
    #ifdef ENABLE_WIFI_CONTROLLER
    Serial.printf("@BOOT,ESP32_CC1101_USB_WIFI_MODBUS_CONTROLLER,2,FW_%s\n", FIRMWARE_BUILD);
    #else
    Serial.println("@BOOT,ESP32_CC1101_USB_MODBUS_CONTROLLER,1");
    #endif
    #else
    Serial.println("@BOOT,ESP32_CC1101_SERIAL_RECORDER,1");
    #endif
    if (!radio.begin(PIN_CC1101_SCK, PIN_CC1101_MISO, PIN_CC1101_MOSI)) {
        Serial.println("@ERROR,CC1101_NOT_DETECTED");
        return;
    }
    bool gdo0LowOk = false;
    bool gdo0HighOk = false;
    const bool gdo0LinkOk = radio.testGdo0Connection(gdo0LowOk, gdo0HighOk);
    Serial.printf("@GDO0TEST,%u,LOW_%u,HIGH_%u\n",
                  gdo0LinkOk ? 1 : 0, gdo0LowOk ? 1 : 0, gdo0HighOk ? 1 : 0);
    if (!radio.enterReceive(RF_FREQUENCY_HZ)) {
        Serial.println("@ERROR,CC1101_RX_FAILED");
        return;
    }
    #endif

    rmtReady = initializeRmt(activeTransmitPin);
    if (!rmtReady) {
        Serial.println("@ERROR,RMT_INIT_FAILED");
        return;
    }

    resetCapture();
#ifdef ENABLE_CONTROLLER
    const bool storageReady = remoteDatabase.begin();
    modbus.begin(MODBUS_BAUD, PIN_RS485_RX, PIN_RS485_TX);
    Serial.printf(
        "@CONTROLLER,STORAGE_%u,DATABASE_%u,DBLEN_%lu,MODBUS_%u_%lu,RX_%d,TX_%d,WIFI_%u,TCP_%u\n",
        storageReady ? 1 : 0,
        remoteDatabase.valid() ? 1 : 0,
        static_cast<unsigned long>(remoteDatabase.length()),
        MODBUS_SLAVE_ID,
        static_cast<unsigned long>(MODBUS_BAUD),
        PIN_RS485_RX,
        PIN_RS485_TX,
#ifdef ENABLE_WIFI_CONTROLLER
        1,
        ControllerWifiService::TCP_PORT);
#else
        0,
        0);
#endif
#endif
    receiverReady = true;
    attachInterrupt(digitalPinToInterrupt(activeCapturePin), onRadioEdge, CHANGE);
    #ifdef USE_DIRECT_OOK
    Serial.printf("@READY,%lu,OOK_DIRECT,GPIO_RX_%d,GPIO_TX_%d\n",
                  static_cast<unsigned long>(RF_FREQUENCY_HZ),
                  activeCapturePin, activeTransmitPin);
    #else
    Serial.printf("@READY,%lu,PARTNUM_%02X,VERSION_%02X\n",
                  static_cast<unsigned long>(RF_FREQUENCY_HZ),
                  radio.partNumber(), radio.version());
    #endif
#ifdef ENABLE_WIFI_CONTROLLER
    wifiService.begin();
    wifiService.writeStatus(Serial);
#endif
}

void loop() {
#ifdef ENABLE_WIFI_CONTROLLER
    wifiService.poll();
    if (wifiService.modbusOnly() && receiverReady) {
        detachInterrupt(digitalPinToInterrupt(activeCapturePin));
        resetCapture();
        radio.idle();
        receiverReady = false;
    }
    if (wifiService.takeJustConnected()) {
        wifiCommandBuffer = "";
        sendNetworkHandshake();
    }
#endif
    processCommand(Serial, usbCommandBuffer);
#ifdef ENABLE_WIFI_CONTROLLER
    if (wifiService.hasClient()) processCommand(wifiService.client(), wifiCommandBuffer);
#endif
#ifdef ENABLE_CONTROLLER
    modbus.poll();
#endif
    if (receiverReady && captureStarted && !packetReady &&
        static_cast<uint32_t>(micros() - lastEdgeUs) >= PACKET_SILENCE_US) {
        emitPacket();
    }
    delay(1);
}
