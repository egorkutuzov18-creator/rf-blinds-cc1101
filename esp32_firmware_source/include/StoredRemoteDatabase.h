#pragma once

#include <Arduino.h>
#include <FS.h>

class StoredRemoteDatabase {
public:
    static constexpr uint8_t PROFILE_COUNT = 50;
    static constexpr uint8_t COMMAND_COUNT = 4;
    static constexpr uint16_t MAX_PULSES = 4096;
    // LittleFS is 0x160000 bytes. Keeping this below half the partition lets
    // /remotes.bin and /remotes.tmp coexist for transactional replacement.
    static constexpr uint32_t MAX_DATABASE_BYTES = 524288;

    bool begin();
    bool receive(Stream& source, uint32_t length, uint32_t expectedCrc, uint32_t timeoutMs = 15000);
    bool sendTo(Stream& destination);
    uint16_t loadCommand(uint8_t profile, uint8_t command, int16_t* output, uint16_t capacity);

    bool valid() const { return valid_; }
    uint32_t length() const { return length_; }
    uint32_t crc() const { return crc_; }
    uint8_t commandMask(uint8_t profile) const;

    static uint32_t crc32Update(uint32_t crc, const uint8_t* data, size_t length);

private:
    struct CommandEntry {
        uint32_t offset = 0;
        uint16_t count = 0;
    };

    static constexpr const char* DATABASE_PATH = "/remotes.bin";
    static constexpr const char* TEMP_PATH = "/remotes.tmp";
    static constexpr const char* BACKUP_PATH = "/remotes.old";
    static constexpr uint32_t HEADER_SIZE = 20;

    bool valid_ = false;
    uint32_t length_ = 0;
    uint32_t crc_ = 0;
    CommandEntry commands_[PROFILE_COUNT][COMMAND_COUNT]{};
    uint8_t masks_[PROFILE_COUNT]{};

    bool inspect(const char* path, bool apply);
    void clearIndex();
    static bool readExact(File& file, uint8_t* destination, size_t length);
    static uint16_t readLe16(const uint8_t* value);
    static uint32_t readLe32(const uint8_t* value);
};
