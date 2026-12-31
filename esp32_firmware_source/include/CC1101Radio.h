#pragma once

#include <Arduino.h>
#include <SPI.h>

class CC1101Radio {
public:
    CC1101Radio(int csPin, int gdo0Pin, int gdo2Pin);

    bool begin(int sckPin, int misoPin, int mosiPin);
    bool testGdo0Connection(bool& lowLevelOk, bool& highLevelOk);
    bool enterReceive(uint32_t frequencyHz = 433920000UL);
    bool enterTransmit(uint32_t frequencyHz = 433920000UL, uint8_t paValue = 0xC0);
    void idle();
    void powerDown();

    bool detected() const { return initialized_; }
    uint8_t partNumber() const { return partNumber_; }
    uint8_t version() const { return version_; }
    uint8_t marcState();

private:
    enum Register : uint8_t {
        IOCFG2    = 0x00,
        IOCFG1    = 0x01,
        IOCFG0    = 0x02,
        FIFOTHR   = 0x03,
        SYNC1     = 0x04,
        SYNC0     = 0x05,
        PKTLEN    = 0x06,
        PKTCTRL1  = 0x07,
        PKTCTRL0  = 0x08,
        ADDR      = 0x09,
        CHANNR    = 0x0A,
        FSCTRL1   = 0x0B,
        FSCTRL0   = 0x0C,
        FREQ2     = 0x0D,
        FREQ1     = 0x0E,
        FREQ0     = 0x0F,
        MDMCFG4   = 0x10,
        MDMCFG3   = 0x11,
        MDMCFG2   = 0x12,
        MDMCFG1   = 0x13,
        MDMCFG0   = 0x14,
        DEVIATN   = 0x15,
        MCSM2     = 0x16,
        MCSM1     = 0x17,
        MCSM0     = 0x18,
        FOCCFG    = 0x19,
        BSCFG     = 0x1A,
        AGCCTRL2  = 0x1B,
        AGCCTRL1  = 0x1C,
        AGCCTRL0  = 0x1D,
        FREND1    = 0x21,
        FREND0    = 0x22,
        FSCAL3    = 0x23,
        FSCAL2    = 0x24,
        FSCAL1    = 0x25,
        FSCAL0    = 0x26,
        PARTNUM   = 0x30,
        VERSION   = 0x31,
        MARCSTATE = 0x35,
        PATABLE   = 0x3E,
    };

    enum Strobe : uint8_t {
        SRES  = 0x30,
        SCAL  = 0x33,
        SRX   = 0x34,
        STX   = 0x35,
        SIDLE = 0x36,
        SPWD  = 0x39,
        SFRX  = 0x3A,
        SFTX  = 0x3B,
    };

    bool resetChip();
    void configureCommon(uint32_t frequencyHz);
    void setFrequency(uint32_t frequencyHz);
    void writeRegister(uint8_t address, uint8_t value);
    uint8_t readStatus(uint8_t address);
    void writePaTable(uint8_t value);
    uint8_t strobe(uint8_t command);
    bool waitMisoLow(uint32_t timeoutUs = 5000);
    bool waitMarcState(uint8_t expected, uint32_t timeoutMs);

    int csPin_;
    int gdo0Pin_;
    int gdo2Pin_;
    int misoPin_ = -1;
    SPISettings spiSettings_{1000000, MSBFIRST, SPI_MODE0};
    uint8_t partNumber_ = 0xFF;
    uint8_t version_ = 0xFF;
    bool initialized_ = false;
};
