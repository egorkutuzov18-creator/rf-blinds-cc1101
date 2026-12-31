"""Binary remote database exchanged with the ESP32 over USB Serial."""

from __future__ import annotations

import struct
import zlib

from remote_bundle import COMMAND_KEYS, MAX_DEVICE_PROFILES


MAGIC = b"BLNDB01\0"
VERSION = 1
HEADER = struct.Struct("<8sHHII")
MAX_DATABASE_BYTES = 512 * 1024


def encode_name(name: str, max_bytes: int = 160) -> bytes:
    """Encode a name without cutting a multi-byte UTF-8 character."""
    encoded = str(name).encode("utf-8")
    if len(encoded) <= max_bytes:
        return encoded
    return encoded[:max_bytes].decode("utf-8", errors="ignore").encode("utf-8")


def build_remote_database(profiles: dict[str, dict]) -> bytes:
    items = list(profiles.values())[:MAX_DEVICE_PROFILES]
    body = bytearray()
    for index in range(MAX_DEVICE_PROFILES):
        profile = items[index] if index < len(items) else {}
        name = encode_name(profile.get("name", f"Свободный слот {index + 1}"))
        commands = profile.get("commands", {})
        encoded_commands: list[bytes] = []
        counts: list[int] = []
        for key in COMMAND_KEYS:
            values = [max(-32768, min(32767, int(value))) for value in commands.get(key, [])]
            if len(values) > 4096:
                raise ValueError(f"Команда {key} пульта {index + 1} длиннее 4096 импульсов")
            counts.append(len(values))
            encoded_commands.append(struct.pack(f"<{len(values)}h", *values) if values else b"")
        body.extend(struct.pack("<5H", len(name), *counts))
        body.extend(name)
        for encoded in encoded_commands:
            body.extend(encoded)
    total_length = HEADER.size + len(body)
    if total_length > MAX_DATABASE_BYTES:
        raise ValueError(
            f"База пультов занимает {total_length} байт; допустимо не более "
            f"{MAX_DATABASE_BYTES} байт"
        )
    body_crc = zlib.crc32(body) & 0xFFFFFFFF
    return HEADER.pack(MAGIC, VERSION, MAX_DEVICE_PROFILES, total_length, body_crc) + body


def parse_remote_database(blob: bytes) -> list[dict]:
    if len(blob) < HEADER.size:
        raise ValueError("База ESP32 слишком короткая")
    magic, version, count, total_length, expected_crc = HEADER.unpack_from(blob)
    if magic != MAGIC or version != VERSION or not (1 <= count <= MAX_DEVICE_PROFILES):
        raise ValueError("Неверный формат базы ESP32")
    if total_length != len(blob) or (zlib.crc32(blob[HEADER.size:]) & 0xFFFFFFFF) != expected_crc:
        raise ValueError("Повреждена контрольная сумма базы ESP32")
    offset = HEADER.size
    result: list[dict] = []
    for index in range(count):
        if offset + 10 > len(blob):
            raise ValueError("Повреждён дескриптор пульта")
        name_length, *counts = struct.unpack_from("<5H", blob, offset)
        offset += 10
        if offset + name_length > len(blob):
            raise ValueError("Повреждено имя пульта")
        name = blob[offset:offset + name_length].decode("utf-8")
        offset += name_length
        commands: dict[str, list[int]] = {}
        for key, pulse_count in zip(COMMAND_KEYS, counts):
            byte_count = pulse_count * 2
            if offset + byte_count > len(blob):
                raise ValueError("Повреждены импульсы пульта")
            if pulse_count:
                commands[key] = list(struct.unpack_from(f"<{pulse_count}h", blob, offset))
            offset += byte_count
        result.append({"name": name or f"Пульт {index + 1}", "commands": commands})
    while len(result) < MAX_DEVICE_PROFILES:
        index = len(result) + 1
        result.append({"name": f"Свободный слот {index}", "commands": {}})
    if offset != len(blob):
        raise ValueError("В конце базы ESP32 обнаружены лишние данные")
    return result
