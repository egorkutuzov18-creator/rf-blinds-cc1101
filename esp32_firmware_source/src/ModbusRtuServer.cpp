#include "ModbusRtuServer.h"

namespace {
constexpr uint16_t REMOTE_PROFILE_COUNT = 50;
constexpr uint16_t COMMAND_COIL_COUNT = REMOTE_PROFILE_COUNT * 4;

bool isReadableHoldingRegister(uint32_t address) {
    return address <= 3 ||
        (address >= 10 && address < 10 + REMOTE_PROFILE_COUNT) ||
        (address >= 100 && address < 100 + REMOTE_PROFILE_COUNT);
}
}

ModbusRtuServer::ModbusRtuServer(
    HardwareSerial& serial,
    uint8_t slaveId,
    ExecuteCallback execute,
    ReadRegisterCallback readRegister)
    : serial_(serial),
      slaveId_(slaveId),
      execute_(execute),
      readRegister_(readRegister) {}

void ModbusRtuServer::begin(uint32_t baud, int8_t rxPin, int8_t txPin) {
    serial_.begin(baud, SERIAL_8N1, rxPin, txPin);
    length_ = 0;
    lastByteUs_ = micros();
}

uint16_t ModbusRtuServer::crc16(const uint8_t* data, size_t length) {
    uint16_t crc = 0xFFFF;
    for (size_t i = 0; i < length; ++i) {
        crc ^= data[i];
        for (uint8_t bit = 0; bit < 8; ++bit) {
            crc = (crc & 1) ? static_cast<uint16_t>((crc >> 1) ^ 0xA001) : static_cast<uint16_t>(crc >> 1);
        }
    }
    return crc;
}

void ModbusRtuServer::poll() {
    while (serial_.available()) {
        const int value = serial_.read();
        if (value < 0) break;
        if (length_ < BUFFER_SIZE) {
            buffer_[length_++] = static_cast<uint8_t>(value);
        } else {
            length_ = 0;
        }
        lastByteUs_ = micros();
    }
    if (length_ && static_cast<uint32_t>(micros() - lastByteUs_) >= FRAME_GAP_US) {
        if (length_ >= 4) processFrame();
        length_ = 0;
    }
}

void ModbusRtuServer::sendFrame(const uint8_t* data, size_t length) {
    const uint16_t crc = crc16(data, length);
    serial_.write(data, length);
    serial_.write(static_cast<uint8_t>(crc & 0xFF));
    serial_.write(static_cast<uint8_t>(crc >> 8));
    serial_.flush();
}

void ModbusRtuServer::sendException(uint8_t function, uint8_t code) {
    const uint8_t response[] = {slaveId_, static_cast<uint8_t>(function | 0x80), code};
    sendFrame(response, sizeof(response));
}

bool ModbusRtuServer::decodeCommandAddress(
    uint16_t address,
    uint8_t& profile,
    uint8_t& command) const {
    if (address < COMMAND_COIL_COUNT) {
        profile = static_cast<uint8_t>(address / 4);
        command = static_cast<uint8_t>((address % 4) + 1);
        return true;
    }
    return false;
}

void ModbusRtuServer::processFrame() {
    if (length_ < 4) return;
    const uint16_t receivedCrc =
        static_cast<uint16_t>(buffer_[length_ - 2]) |
        static_cast<uint16_t>(buffer_[length_ - 1] << 8);
    if (crc16(buffer_, length_ - 2) != receivedCrc) return;

    const uint8_t address = buffer_[0];
    const bool broadcast = address == 0;
    if (!broadcast && address != slaveId_) return;
    const uint8_t function = buffer_[1];

    if (function == 0x01) {
        if (broadcast || length_ != 8) return;
        const uint16_t start = static_cast<uint16_t>(buffer_[2] << 8) | buffer_[3];
        const uint16_t count = static_cast<uint16_t>(buffer_[4] << 8) | buffer_[5];
        if (count == 0 || count > COMMAND_COIL_COUNT || start + count > COMMAND_COIL_COUNT) {
            sendException(function, 0x02);
            return;
        }
        const uint8_t byteCount = static_cast<uint8_t>((count + 7) / 8);
        uint8_t response[3 + 25]{};
        response[0] = slaveId_;
        response[1] = function;
        response[2] = byteCount;
        // Command coils are momentary and therefore always read back as OFF.
        sendFrame(response, static_cast<size_t>(3 + byteCount));
        return;
    }

    if (function == 0x03) {
        if (broadcast || length_ != 8) return;
        const uint16_t start = static_cast<uint16_t>(buffer_[2] << 8) | buffer_[3];
        const uint16_t count = static_cast<uint16_t>(buffer_[4] << 8) | buffer_[5];
        if (count == 0 || count > 32) {
            sendException(function, 0x03);
            return;
        }
        const uint32_t end = static_cast<uint32_t>(start) + count;
        for (uint32_t address = start; address < end; ++address) {
            if (!isReadableHoldingRegister(address)) {
                sendException(function, 0x02);
                return;
            }
        }
        uint8_t response[3 + 64]{};
        response[0] = slaveId_;
        response[1] = function;
        response[2] = static_cast<uint8_t>(count * 2);
        for (uint16_t i = 0; i < count; ++i) {
            const uint16_t value = readRegister_ ? readRegister_(start + i) : 0;
            response[3 + i * 2] = static_cast<uint8_t>(value >> 8);
            response[4 + i * 2] = static_cast<uint8_t>(value & 0xFF);
        }
        sendFrame(response, static_cast<size_t>(3 + count * 2));
        return;
    }

    if (function == 0x05) {
        if (length_ != 8) return;
        const uint16_t coil = static_cast<uint16_t>(buffer_[2] << 8) | buffer_[3];
        const uint16_t value = static_cast<uint16_t>(buffer_[4] << 8) | buffer_[5];
        uint8_t profile = 0;
        uint8_t command = 0;
        if (!decodeCommandAddress(coil, profile, command) || (value != 0xFF00 && value != 0x0000)) {
            if (!broadcast) sendException(function, 0x02);
            return;
        }
        // Control commands are deliberately unicast-only. In particular, a
        // Modbus broadcast must never trigger P2/pairing without an addressed
        // response from this controller.
        if (broadcast) return;
        sendFrame(buffer_, 6);
        if (value == 0xFF00 && execute_) execute_(profile, command);
        return;
    }

    if (function == 0x06) {
        if (length_ != 8) return;
        const uint16_t reg = static_cast<uint16_t>(buffer_[2] << 8) | buffer_[3];
        const uint16_t value = static_cast<uint16_t>(buffer_[4] << 8) | buffer_[5];
        if (reg < 100 || reg >= 100 + REMOTE_PROFILE_COUNT || value < 1 || value > 4) {
            if (!broadcast) sendException(function, 0x02);
            return;
        }
        if (broadcast) return;
        sendFrame(buffer_, 6);
        if (execute_) execute_(static_cast<uint8_t>(reg - 100), static_cast<uint8_t>(value));
        return;
    }

    if (!broadcast) sendException(function, 0x01);
}
