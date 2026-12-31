#include "CC1101Radio.h"

namespace {
constexpr uint8_t READ_BURST  = 0xC0;
constexpr uint8_t WRITE_BURST = 0x40;
constexpr uint8_t MARCSTATE_IDLE = 0x01;
constexpr uint8_t MARCSTATE_RX   = 0x0D;
constexpr uint8_t MARCSTATE_TX   = 0x13;
}

CC1101Radio::CC1101Radio(int csPin, int gdo0Pin, int gdo2Pin)
    : csPin_(csPin), gdo0Pin_(gdo0Pin), gdo2Pin_(gdo2Pin) {}

bool CC1101Radio::begin(int sckPin, int misoPin, int mosiPin) {
    initialized_ = false;
    partNumber_ = 0xFF;
    version_ = 0xFF;
    misoPin_ = misoPin;

    pinMode(csPin_, OUTPUT);
    digitalWrite(csPin_, HIGH);
    pinMode(misoPin_, INPUT);
    pinMode(gdo0Pin_, INPUT);
    pinMode(gdo2Pin_, INPUT);

    SPI.begin(sckPin, misoPin, mosiPin, -1);
    if (!resetChip()) {
        Serial.println("CC1101 reset failed: MISO did not become LOW.");
        return false;
    }

    partNumber_ = readStatus(PARTNUM);
    version_ = readStatus(VERSION);
    Serial.printf("CC1101 PARTNUM=0x%02X VERSION=0x%02X\n", partNumber_, version_);

    initialized_ = (partNumber_ == 0x00 && version_ != 0x00 && version_ != 0xFF);
    if (!initialized_) {
        Serial.println("CC1101 not detected. Firmware will continue in DEMO mode.");
    }
    return initialized_;
}

bool CC1101Radio::resetChip() {
    digitalWrite(csPin_, HIGH);
    delayMicroseconds(5);
    digitalWrite(csPin_, LOW);
    delayMicroseconds(10);
    digitalWrite(csPin_, HIGH);
    delayMicroseconds(45);

    digitalWrite(csPin_, LOW);
    if (!waitMisoLow()) {
        digitalWrite(csPin_, HIGH);
        return false;
    }
    SPI.beginTransaction(spiSettings_);
    SPI.transfer(SRES);
    SPI.endTransaction();
    if (!waitMisoLow()) {
        digitalWrite(csPin_, HIGH);
        return false;
    }
    digitalWrite(csPin_, HIGH);
    delay(1);
    return true;
}

bool CC1101Radio::testGdo0Connection(bool& lowLevelOk, bool& highLevelOk) {
    lowLevelOk = false;
    highLevelOk = false;
    if (!initialized_) return false;

    strobe(SIDLE);
    waitMarcState(MARCSTATE_IDLE, 30);

    // Drive a constant LOW from the CC1101 and verify that the ESP32 sees it.
    // The weak opposite pull makes an open/missing GDO0 wire fail the test.
    pinMode(gdo0Pin_, INPUT_PULLUP);
    writeRegister(IOCFG0, 0x2F);
    delay(2);
    lowLevelOk = digitalRead(gdo0Pin_) == LOW;

    // IOCFGx bit 6 inverts the selected signal: 0x6F is constant HIGH.
    pinMode(gdo0Pin_, INPUT_PULLDOWN);
    writeRegister(IOCFG0, 0x6F);
    delay(2);
    highLevelOk = digitalRead(gdo0Pin_) == HIGH;

    writeRegister(IOCFG0, 0x2E); // high impedance after the diagnostic
    pinMode(gdo0Pin_, INPUT);
    return lowLevelOk && highLevelOk;
}

void CC1101Radio::configureCommon(uint32_t frequencyHz) {
    // Conservative raw OOK settings for common 433.92 MHz remotes.
    // Packet framing, sync filtering, CRC and whitening are disabled.
    writeRegister(FIFOTHR,  0x07);
    writeRegister(SYNC1,    0xD3);
    writeRegister(SYNC0,    0x91);
    writeRegister(PKTLEN,   0xFF);
    writeRegister(PKTCTRL1, 0x00);
    writeRegister(PKTCTRL0, 0x30);  // asynchronous serial mode
    writeRegister(ADDR,     0x00);
    writeRegister(CHANNR,   0x00);
    writeRegister(FSCTRL1,  0x06);
    writeRegister(FSCTRL0,  0x00);
    setFrequency(frequencyHz);

    writeRegister(MDMCFG4,  0x78);  // approximately 101 kHz RX bandwidth
    writeRegister(MDMCFG3,  0x93);
    writeRegister(MDMCFG2,  0x30);  // ASK/OOK, no sync filtering
    writeRegister(MDMCFG1,  0x00);
    writeRegister(MDMCFG0,  0xF8);
    writeRegister(DEVIATN,  0x00);

    writeRegister(MCSM2,    0x07);
    writeRegister(MCSM1,    0x00);  // deterministic IDLE after TX/RX, no CCA gate
    writeRegister(MCSM0,    0x18);
    writeRegister(FOCCFG,   0x16);
    writeRegister(BSCFG,    0x6C);
    writeRegister(AGCCTRL2, 0x03);
    writeRegister(AGCCTRL1, 0x40);
    writeRegister(AGCCTRL0, 0x91);
    writeRegister(FREND1,   0x56);
    // ASK/OOK must be allowed to move between PATABLE[0] (carrier off)
    // and PATABLE[1] (carrier on). PA_POWER=0 pins the ramp counter to
    // entry zero and produces no data envelope; PA_POWER=1 enables OOK.
    writeRegister(FREND0,   0x11);
    writeRegister(FSCAL3,   0xE9);
    writeRegister(FSCAL2,   0x2A);
    writeRegister(FSCAL1,   0x00);
    writeRegister(FSCAL0,   0x1F);
}

bool CC1101Radio::enterReceive(uint32_t frequencyHz) {
    if (!initialized_) return false;

    strobe(SIDLE);
    waitMarcState(MARCSTATE_IDLE, 30);
    configureCommon(frequencyHz);

    writeRegister(IOCFG2, 0x0D); // asynchronous serial data output on GDO2
    writeRegister(IOCFG1, 0x2E); // high impedance
    writeRegister(IOCFG0, 0x2F); // constant LOW / avoid contention

    strobe(SFRX);
    strobe(SCAL);
    delay(1);
    strobe(SRX);
    const bool ok = waitMarcState(MARCSTATE_RX, 60);
    Serial.printf("CC1101 RX: %s, MARCSTATE=0x%02X\n", ok ? "OK" : "FAILED", marcState());
    return ok;
}

bool CC1101Radio::enterTransmit(uint32_t frequencyHz, uint8_t paValue) {
    if (!initialized_) return false;

    strobe(SIDLE);
    if (!waitMarcState(MARCSTATE_IDLE, 30)) return false;
    configureCommon(frequencyHz);

    writeRegister(IOCFG2, 0x2F);
    writeRegister(IOCFG1, 0x2E);
    // In asynchronous TX, GDO0 automatically becomes the serial data input.
    // Keep its CC1101 output driver high-impedance before STX so it cannot
    // contend with the ESP32/RMT signal wired to the same pin.
    writeRegister(IOCFG0, 0x2E);
    writeRegister(PKTCTRL0, 0x30);
    writePaTable(paValue);

    strobe(SFTX);
    strobe(SCAL);
    delay(1);
    strobe(STX);
    const bool ok = waitMarcState(MARCSTATE_TX, 60);
    Serial.printf("CC1101 TX: %s, MARCSTATE=0x%02X\n", ok ? "OK" : "FAILED", marcState());
    return ok;
}

void CC1101Radio::idle() {
    if (!initialized_) return;
    strobe(SIDLE);
    waitMarcState(MARCSTATE_IDLE, 30);
}

void CC1101Radio::powerDown() {
    if (!initialized_) return;
    idle();
    writePaTable(0x00);
    writeRegister(IOCFG0, 0x2E);
    writeRegister(IOCFG1, 0x2E);
    writeRegister(IOCFG2, 0x2E);
    strobe(SPWD);
    pinMode(gdo0Pin_, INPUT);
    pinMode(gdo2Pin_, INPUT);
}

void CC1101Radio::setFrequency(uint32_t frequencyHz) {
    const uint32_t word = static_cast<uint32_t>(
        (static_cast<uint64_t>(frequencyHz) << 16) / 26000000ULL);
    writeRegister(FREQ2, static_cast<uint8_t>((word >> 16) & 0xFF));
    writeRegister(FREQ1, static_cast<uint8_t>((word >> 8) & 0xFF));
    writeRegister(FREQ0, static_cast<uint8_t>(word & 0xFF));
}

bool CC1101Radio::waitMisoLow(uint32_t timeoutUs) {
    const uint32_t started = micros();
    while (digitalRead(misoPin_) == HIGH) {
        if (micros() - started > timeoutUs) return false;
        delayMicroseconds(2);
    }
    return true;
}

void CC1101Radio::writeRegister(uint8_t address, uint8_t value) {
    digitalWrite(csPin_, LOW);
    if (!waitMisoLow()) {
        digitalWrite(csPin_, HIGH);
        return;
    }
    SPI.beginTransaction(spiSettings_);
    SPI.transfer(address);
    SPI.transfer(value);
    SPI.endTransaction();
    digitalWrite(csPin_, HIGH);
}

uint8_t CC1101Radio::readStatus(uint8_t address) {
    digitalWrite(csPin_, LOW);
    if (!waitMisoLow()) {
        digitalWrite(csPin_, HIGH);
        return 0xFF;
    }
    SPI.beginTransaction(spiSettings_);
    SPI.transfer(address | READ_BURST);
    const uint8_t result = SPI.transfer(0x00);
    SPI.endTransaction();
    digitalWrite(csPin_, HIGH);
    return result;
}

void CC1101Radio::writePaTable(uint8_t value) {
    digitalWrite(csPin_, LOW);
    if (!waitMisoLow()) {
        digitalWrite(csPin_, HIGH);
        return;
    }
    SPI.beginTransaction(spiSettings_);
    SPI.transfer(PATABLE | WRITE_BURST);
    // Logic zero is carrier-off and logic one uses the selected output power.
    // FREND0.PA_POWER=1 allows the ASK ramp counter to select both entries.
    SPI.transfer(0x00);
    SPI.transfer(value);
    for (int i = 2; i < 8; ++i) SPI.transfer(0x00);
    SPI.endTransaction();
    digitalWrite(csPin_, HIGH);
}

uint8_t CC1101Radio::strobe(uint8_t command) {
    digitalWrite(csPin_, LOW);
    if (!waitMisoLow()) {
        digitalWrite(csPin_, HIGH);
        return 0xFF;
    }
    SPI.beginTransaction(spiSettings_);
    const uint8_t status = SPI.transfer(command);
    SPI.endTransaction();
    digitalWrite(csPin_, HIGH);
    return status;
}

uint8_t CC1101Radio::marcState() {
    return readStatus(MARCSTATE) & 0x1F;
}

bool CC1101Radio::waitMarcState(uint8_t expected, uint32_t timeoutMs) {
    const uint32_t started = millis();
    while (millis() - started < timeoutMs) {
        if (marcState() == expected) return true;
        delayMicroseconds(100);
    }
    return marcState() == expected;
}
