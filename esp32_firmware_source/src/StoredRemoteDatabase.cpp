#include "StoredRemoteDatabase.h"

#include <LittleFS.h>

uint16_t StoredRemoteDatabase::readLe16(const uint8_t* value) {
    return static_cast<uint16_t>(value[0]) |
           static_cast<uint16_t>(value[1] << 8);
}

uint32_t StoredRemoteDatabase::readLe32(const uint8_t* value) {
    return static_cast<uint32_t>(value[0]) |
           (static_cast<uint32_t>(value[1]) << 8) |
           (static_cast<uint32_t>(value[2]) << 16) |
           (static_cast<uint32_t>(value[3]) << 24);
}

uint32_t StoredRemoteDatabase::crc32Update(
    uint32_t crc, const uint8_t* data, size_t length) {
    for (size_t index = 0; index < length; ++index) {
        crc ^= data[index];
        for (uint8_t bit = 0; bit < 8; ++bit) {
            crc = (crc >> 1) ^ (0xEDB88320UL & (0UL - (crc & 1UL)));
        }
    }
    return crc;
}

bool StoredRemoteDatabase::readExact(
    File& file, uint8_t* destination, size_t length) {
    return file.read(destination, length) == length;
}

void StoredRemoteDatabase::clearIndex() {
    valid_ = false;
    length_ = 0;
    crc_ = 0;
    memset(commands_, 0, sizeof(commands_));
    memset(masks_, 0, sizeof(masks_));
}

bool StoredRemoteDatabase::begin() {
    clearIndex();
    // Never auto-format here: a transient mount failure must not erase the
    // virtual-remotes database. Recovery/formatting must be an explicit act.
    if (!LittleFS.begin(false)) return false;
    if (LittleFS.exists(DATABASE_PATH)) inspect(DATABASE_PATH, true);
    return true;
}

bool StoredRemoteDatabase::inspect(const char* path, bool apply) {
    File file = LittleFS.open(path, "r");
    if (!file) return false;
    const uint32_t fileLength = file.size();
    if (fileLength < HEADER_SIZE || fileLength > MAX_DATABASE_BYTES) return false;

    uint8_t header[HEADER_SIZE]{};
    if (!readExact(file, header, sizeof(header))) return false;
    if (memcmp(header, "BLNDB01", 7) != 0 ||
        readLe16(header + 8) != 1 ||
        readLe16(header + 10) == 0 ||
        readLe16(header + 10) > PROFILE_COUNT ||
        readLe32(header + 12) != fileLength) {
        return false;
    }
    const uint32_t expectedBodyCrc = readLe32(header + 16);
    uint32_t bodyCrc = 0xFFFFFFFFUL;
    uint8_t block[256];
    while (file.available()) {
        const size_t received = file.read(block, sizeof(block));
        if (!received) break;
        bodyCrc = crc32Update(bodyCrc, block, received);
    }
    bodyCrc ^= 0xFFFFFFFFUL;
    if (bodyCrc != expectedBodyCrc) return false;

    CommandEntry parsed[PROFILE_COUNT][COMMAND_COUNT]{};
    uint8_t parsedMasks[PROFILE_COUNT]{};
    if (!file.seek(HEADER_SIZE)) return false;
    const uint16_t storedProfileCount = readLe16(header + 10);
    for (uint8_t profile = 0; profile < storedProfileCount; ++profile) {
        uint8_t descriptor[10];
        if (!readExact(file, descriptor, sizeof(descriptor))) return false;
        const uint16_t nameLength = readLe16(descriptor);
        if (nameLength > 160 || static_cast<uint32_t>(file.position()) + nameLength > fileLength) return false;
        if (!file.seek(file.position() + nameLength)) return false;
        for (uint8_t command = 0; command < COMMAND_COUNT; ++command) {
            const uint16_t count = readLe16(descriptor + 2 + command * 2);
            if (count > MAX_PULSES) return false;
            parsed[profile][command].offset = file.position();
            parsed[profile][command].count = count;
            if (count) parsedMasks[profile] |= static_cast<uint8_t>(1U << command);
            const uint32_t byteCount = static_cast<uint32_t>(count) * sizeof(int16_t);
            if (static_cast<uint32_t>(file.position()) + byteCount > fileLength ||
                !file.seek(file.position() + byteCount)) {
                return false;
            }
        }
    }
    if (static_cast<uint32_t>(file.position()) != fileLength) return false;

    if (apply) {
        memcpy(commands_, parsed, sizeof(commands_));
        memcpy(masks_, parsedMasks, sizeof(masks_));
        valid_ = true;
        length_ = fileLength;
        file.seek(0);
        uint32_t wholeCrc = 0xFFFFFFFFUL;
        while (file.available()) {
            const size_t received = file.read(block, sizeof(block));
            if (!received) break;
            wholeCrc = crc32Update(wholeCrc, block, received);
        }
        crc_ = wholeCrc ^ 0xFFFFFFFFUL;
    }
    return true;
}

bool StoredRemoteDatabase::receive(
    Stream& source, uint32_t length, uint32_t expectedCrc, uint32_t timeoutMs) {
    if (length < HEADER_SIZE || length > MAX_DATABASE_BYTES) return false;
    LittleFS.remove(TEMP_PATH);
    File temporary = LittleFS.open(TEMP_PATH, "w");
    if (!temporary) return false;

    uint8_t block[256];
    uint32_t receivedTotal = 0;
    uint32_t crc = 0xFFFFFFFFUL;
    const uint32_t startedMs = millis();
    uint32_t lastDataMs = millis();
    static constexpr uint32_t TOTAL_RECEIVE_DEADLINE_MS = 120000;
    while (receivedTotal < length &&
           static_cast<uint32_t>(millis() - lastDataMs) < timeoutMs &&
           static_cast<uint32_t>(millis() - startedMs) < TOTAL_RECEIVE_DEADLINE_MS) {
        const size_t available = source.available();
        if (!available) {
            delay(1);
            continue;
        }
        const size_t wanted = min(
            static_cast<size_t>(length - receivedTotal),
            min(available, sizeof(block)));
        const size_t received = source.readBytes(reinterpret_cast<char*>(block), wanted);
        if (!received) continue;
        if (temporary.write(block, received) != received) {
            temporary.close();
            LittleFS.remove(TEMP_PATH);
            return false;
        }
        crc = crc32Update(crc, block, received);
        receivedTotal += received;
        lastDataMs = millis();
    }
    temporary.flush();
    temporary.close();
    crc ^= 0xFFFFFFFFUL;
    if (receivedTotal != length || crc != expectedCrc || !inspect(TEMP_PATH, false)) {
        LittleFS.remove(TEMP_PATH);
        return false;
    }

    LittleFS.remove(BACKUP_PATH);
    if (LittleFS.exists(DATABASE_PATH) && !LittleFS.rename(DATABASE_PATH, BACKUP_PATH)) {
        LittleFS.remove(TEMP_PATH);
        return false;
    }
    if (!LittleFS.rename(TEMP_PATH, DATABASE_PATH)) {
        if (LittleFS.exists(BACKUP_PATH)) LittleFS.rename(BACKUP_PATH, DATABASE_PATH);
        return false;
    }
    if (!inspect(DATABASE_PATH, true)) {
        LittleFS.remove(DATABASE_PATH);
        if (LittleFS.exists(BACKUP_PATH)) LittleFS.rename(BACKUP_PATH, DATABASE_PATH);
        inspect(DATABASE_PATH, true);
        return false;
    }
    LittleFS.remove(BACKUP_PATH);
    return true;
}

bool StoredRemoteDatabase::sendTo(Stream& destination) {
    if (!valid_) return false;
    File file = LittleFS.open(DATABASE_PATH, "r");
    if (!file) return false;
    uint8_t block[256];
    while (file.available()) {
        const size_t received = file.read(block, sizeof(block));
        if (!received || destination.write(block, received) != received) return false;
    }
    return true;
}

uint16_t StoredRemoteDatabase::loadCommand(
    uint8_t profile, uint8_t command, int16_t* output, uint16_t capacity) {
    if (!valid_ || profile >= PROFILE_COUNT || command >= COMMAND_COUNT) return 0;
    const CommandEntry entry = commands_[profile][command];
    if (!entry.count || entry.count > capacity) return 0;
    File file = LittleFS.open(DATABASE_PATH, "r");
    if (!file || !file.seek(entry.offset)) return 0;
    const size_t bytes = static_cast<size_t>(entry.count) * sizeof(int16_t);
    return file.read(reinterpret_cast<uint8_t*>(output), bytes) == bytes ? entry.count : 0;
}

uint8_t StoredRemoteDatabase::commandMask(uint8_t profile) const {
    return profile < PROFILE_COUNT ? masks_[profile] : 0;
}
