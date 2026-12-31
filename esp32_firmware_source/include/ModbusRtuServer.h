#pragma once

#include <Arduino.h>

class ModbusRtuServer {
public:
    using ExecuteCallback = bool (*)(uint8_t profileIndex, uint8_t command);
    using ReadRegisterCallback = uint16_t (*)(uint16_t address);

    ModbusRtuServer(
        HardwareSerial& serial,
        uint8_t slaveId,
        ExecuteCallback execute,
        ReadRegisterCallback readRegister);

    void begin(uint32_t baud, int8_t rxPin, int8_t txPin);
    void poll();

private:
    static constexpr size_t BUFFER_SIZE = 256;
    static constexpr uint32_t FRAME_GAP_US = 5000;

    HardwareSerial& serial_;
    uint8_t slaveId_;
    ExecuteCallback execute_;
    ReadRegisterCallback readRegister_;
    uint8_t buffer_[BUFFER_SIZE]{};
    size_t length_ = 0;
    uint32_t lastByteUs_ = 0;

    static uint16_t crc16(const uint8_t* data, size_t length);
    void processFrame();
    void sendFrame(const uint8_t* data, size_t length);
    void sendException(uint8_t function, uint8_t code);
    bool decodeCommandAddress(uint16_t address, uint8_t& profile, uint8_t& command) const;
};
