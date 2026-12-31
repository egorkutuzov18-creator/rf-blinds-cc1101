#include <Arduino.h>
#include <driver/rmt.h>
#include <mbedtls/base64.h>

#include "CC1101Radio.h"
#include "ModbusRtuServer.h"
#include "generated_virtual_remotes.h"

// Final assembled controller wiring.
static constexpr int PIN_CC1101_CS = 21;
static constexpr int PIN_CC1101_SCK = 17;
static constexpr int PIN_CC1101_MISO = 16;
static constexpr int PIN_CC1101_MOSI = 2;
static constexpr int PIN_CC1101_GDO0 = 5;
static constexpr int PIN_CC1101_GDO2 = 26;
static constexpr int PIN_LED = 4;
static constexpr int PIN_RS485_RX = 32;
static constexpr int PIN_RS485_TX = 33;

static constexpr uint32_t RF_FREQUENCY_HZ = 433920000UL;
static constexpr uint8_t CC1101_PA_VALUE = 0xC0;
static constexpr uint8_t MODBUS_SLAVE_ID = 1;
static constexpr uint32_t MODBUS_BAUD = 9600;
static constexpr uint16_t MAX_PULSES = 4096;
static constexpr rmt_channel_t TX_RMT_CHANNEL = RMT_CHANNEL_0;

CC1101Radio radio(PIN_CC1101_CS, PIN_CC1101_GDO0, PIN_CC1101_GDO2);
HardwareSerial rs485Serial(2);

static int16_t txPulses[MAX_PULSES];
static uint8_t decodedBytes[MAX_PULSES * 2];
static rmt_item32_t txItems[(MAX_PULSES + 1) / 2 + 1];
static bool radioReady = false;
static bool rmtReady = false;
static bool transmitting = false;
static uint16_t lastProfile = 0;
static uint16_t lastCommand = 0;
static uint16_t lastResult = 0;
static uint16_t lastCommands[GENERATED_REMOTE_COUNT]{};

static uint16_t buildTxItems(const int16_t* values, uint16_t count) {
    uint16_t itemCount = 0;
    for (uint16_t index = 0; index < count; index += 2) {
        const int32_t first = values[index];
        uint32_t firstDuration = static_cast<uint32_t>(first >= 0 ? first : -first);
        if (!firstDuration) firstDuration = 1;
        if (firstDuration > 32767) firstDuration = 32767;

        uint32_t secondDuration = 1;
        bool secondLevel = false;
        if (index + 1 < count) {
            const int32_t second = values[index + 1];
            secondDuration = static_cast<uint32_t>(second >= 0 ? second : -second);
            if (!secondDuration) secondDuration = 1;
            if (secondDuration > 32767) secondDuration = 32767;
            secondLevel = second >= 0;
        }
        txItems[itemCount].level0 = first >= 0 ? 1 : 0;
        txItems[itemCount].duration0 = firstDuration;
        txItems[itemCount].level1 = secondLevel ? 1 : 0;
        txItems[itemCount].duration1 = secondDuration;
        ++itemCount;
    }
    return itemCount;
}

static bool initializeRmt() {
    rmt_config_t config{};
    config.rmt_mode = RMT_MODE_TX;
    config.channel = TX_RMT_CHANNEL;
    config.gpio_num = static_cast<gpio_num_t>(PIN_CC1101_GDO0);
    config.mem_block_num = 8;
    config.clk_div = 80;  // One RMT tick is one microsecond.
    config.tx_config.loop_en = false;
    config.tx_config.carrier_en = false;
    config.tx_config.idle_output_en = true;
    config.tx_config.idle_level = RMT_IDLE_LEVEL_LOW;
    return rmt_config(&config) == ESP_OK &&
           rmt_driver_install(TX_RMT_CHANNEL, 0, 0) == ESP_OK;
}

static uint16_t decodeCommand(uint8_t profileIndex, uint8_t command) {
    if (profileIndex >= GENERATED_REMOTE_COUNT || command < 1 || command > 4) return 0;
    const char* encoded = GENERATED_COMMANDS_B64[profileIndex][command - 1];
    if (!encoded || !encoded[0]) return 0;

    size_t decodedLength = 0;
    const size_t encodedLength = strlen(encoded);
    const int result = mbedtls_base64_decode(
        decodedBytes, sizeof(decodedBytes), &decodedLength,
        reinterpret_cast<const unsigned char*>(encoded), encodedLength);
    if (result != 0 || decodedLength < 4 || (decodedLength & 1) != 0) return 0;
    const size_t pulseCount = decodedLength / 2;
    if (pulseCount > MAX_PULSES) return 0;
    for (size_t index = 0; index < pulseCount; ++index) {
        const uint16_t raw =
            static_cast<uint16_t>(decodedBytes[index * 2]) |
            static_cast<uint16_t>(decodedBytes[index * 2 + 1] << 8);
        txPulses[index] = static_cast<int16_t>(raw);
    }
    return static_cast<uint16_t>(pulseCount);
}

static bool executeModbusCommand(uint8_t profileIndex, uint8_t command) {
    lastProfile = static_cast<uint16_t>(profileIndex + 1);
    lastCommand = command;
    if (profileIndex >= GENERATED_REMOTE_COUNT || command < 1 || command > 4) {
        lastResult = 2;
        return false;
    }
    if (!radioReady || !rmtReady || transmitting) {
        lastResult = 3;
        return false;
    }
    const uint16_t pulseCount = decodeCommand(profileIndex, command);
    if (!pulseCount) {
        lastResult = 4;
        return false;
    }

    transmitting = true;
    digitalWrite(PIN_LED, HIGH);
    const uint16_t itemCount = buildTxItems(txPulses, pulseCount);
    bool ok = radio.enterTransmit(RF_FREQUENCY_HZ, CC1101_PA_VALUE);
    if (ok) ok = rmt_write_items(TX_RMT_CHANNEL, txItems, itemCount, true) == ESP_OK;
    if (ok) ok = rmt_wait_tx_done(TX_RMT_CHANNEL, pdMS_TO_TICKS(10000)) == ESP_OK;
    radio.idle();
    digitalWrite(PIN_CC1101_GDO0, LOW);
    radio.enterReceive(RF_FREQUENCY_HZ);
    digitalWrite(PIN_LED, LOW);
    transmitting = false;

    lastResult = ok ? 1 : 5;
    if (ok) lastCommands[profileIndex] = command;
    Serial.printf(
        "MODBUS_TX profile=%u command=%u pulses=%u result=%u\n",
        profileIndex + 1, command, pulseCount, lastResult);
    return ok;
}

static uint16_t readModbusRegister(uint16_t address) {
    if (address == 0) {
        uint16_t flags = 0;
        if (radioReady) flags |= 1U << 0;
        if (rmtReady) flags |= 1U << 1;
        if (transmitting) flags |= 1U << 2;
        bool hasData = false;
        for (uint8_t index = 0; index < GENERATED_REMOTE_COUNT; ++index) {
            hasData = hasData || GENERATED_COMMAND_MASKS[index] != 0;
        }
        if (hasData) flags |= 1U << 3;
        return flags;
    }
    if (address == 1) return lastProfile;
    if (address == 2) return lastCommand;
    if (address == 3) return lastResult;
    if (address >= 10 && address < 10 + GENERATED_REMOTE_COUNT) {
        return GENERATED_COMMAND_MASKS[address - 10];
    }
    if (address >= 100 && address < 100 + GENERATED_REMOTE_COUNT) {
        return lastCommands[address - 100];
    }
    return 0;
}

ModbusRtuServer modbus(
    rs485Serial, MODBUS_SLAVE_ID, executeModbusCommand, readModbusRegister);

void setup() {
    Serial.begin(115200);
    delay(400);
    pinMode(PIN_LED, OUTPUT);
    digitalWrite(PIN_LED, LOW);

    radioReady = radio.begin(PIN_CC1101_SCK, PIN_CC1101_MISO, PIN_CC1101_MOSI);
    rmtReady = initializeRmt();
    if (radioReady) radio.enterReceive(RF_FREQUENCY_HZ);
    modbus.begin(MODBUS_BAUD, PIN_RS485_RX, PIN_RS485_TX);

    Serial.printf(
        "ESP32_BLINDS_MODBUS_READY data=%s slave=%u baud=%lu "
        "CC1101=%u RMT=%u RS485_RX=%d RS485_TX=%d WIFI=DISABLED\n",
        GENERATED_REMOTE_DATA_ID, MODBUS_SLAVE_ID,
        static_cast<unsigned long>(MODBUS_BAUD),
        radioReady ? 1 : 0, rmtReady ? 1 : 0, PIN_RS485_RX, PIN_RS485_TX);
}

void loop() {
    modbus.poll();
    delay(1);
}
