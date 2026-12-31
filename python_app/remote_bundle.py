"""Text bundle shared by the wired CC1101 tool and standalone ESP32 firmware."""

from __future__ import annotations

import base64
import hashlib
import json
import struct
from pathlib import Path
from typing import Callable


BUNDLE_FORMAT = "ESP32_BLINDS_433"
BUNDLE_VERSION = 3
MAX_DEVICE_PROFILES = 50
COMMAND_KEYS = ("up", "stop", "down", "p2")
COMMAND_TITLES = ("Вверх", "Стоп", "Вниз", "P2 / PROG")


def _limit_utf8(text: str, maximum_bytes: int = 80) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= maximum_bytes:
        return text
    encoded = encoded[:maximum_bytes]
    while encoded:
        try:
            return encoded.decode("utf-8").rstrip()
        except UnicodeDecodeError:
            encoded = encoded[:-1]
    return "Пульт"


def _encode_pulses(values: list[int]) -> str:
    if not values:
        return ""
    checked = [max(-32768, min(32767, int(value))) for value in values]
    raw = struct.pack(f"<{len(checked)}h", *checked)
    return base64.b64encode(raw).decode("ascii")


def _decode_pulses(encoded: str) -> list[int]:
    if not encoded:
        return []
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) % 2:
        raise ValueError("Длина массива импульсов не кратна двум байтам")
    count = len(raw) // 2
    return list(struct.unpack(f"<{count}h", raw))


def build_device_bundle(
    profiles: dict[str, dict],
    active_profile_id: str,
    identity_for: Callable[[str], tuple[int, int] | None],
    frequency_hz: int = 433_920_000,
) -> dict:
    if len(profiles) > MAX_DEVICE_PROFILES:
        raise ValueError(
            f"Автономная ESP32 поддерживает не более {MAX_DEVICE_PROFILES} пультов; "
            f"сейчас создано {len(profiles)}."
        )

    exported: list[dict] = []
    for index, (profile_id, profile) in enumerate(profiles.items(), start=1):
        name = _limit_utf8(
            str(profile.get("name", f"Пульт {index}")).strip() or f"Пульт {index}"
        )
        commands = profile.get("commands", {})
        identity = identity_for(profile_id)
        item = {
            "id": index,
            "desktop_id": str(profile_id),
            "name": name,
            "name_b64": base64.b64encode(name.encode("utf-8")).decode("ascii"),
            "virtual_remote": identity is not None,
            "remote_id_hex": f"{identity[0]:07X}" if identity else "",
            "channel": identity[1] if identity else None,
            "commands_info": {},
            "modbus": {
                "slave_id": 1,
                "coil_up": (index - 1) * 4,
                "coil_stop": (index - 1) * 4 + 1,
                "coil_down": (index - 1) * 4 + 2,
                "coil_p2": (index - 1) * 4 + 3,
                "holding_command": 99 + index,
            },
        }
        for key in COMMAND_KEYS:
            values = [int(value) for value in commands.get(key, [])]
            item[key] = _encode_pulses(values)
            item["commands_info"][key] = {
                "pulse_count": len(values),
                "stored": bool(values),
            }
        exported.append(item)

    while len(exported) < MAX_DEVICE_PROFILES:
        index = len(exported) + 1
        name = f"Свободный слот {index}"
        exported.append(
            {
                "id": index,
                "desktop_id": "",
                "name": name,
                "name_b64": base64.b64encode(name.encode("utf-8")).decode("ascii"),
                "virtual_remote": False,
                "remote_id_hex": "",
                "channel": None,
                "commands_info": {
                    key: {"pulse_count": 0, "stored": False} for key in COMMAND_KEYS
                },
                "modbus": {
                    "slave_id": 1,
                    "coil_up": (index - 1) * 4,
                    "coil_stop": (index - 1) * 4 + 1,
                    "coil_down": (index - 1) * 4 + 2,
                    "coil_p2": (index - 1) * 4 + 3,
                    "holding_command": 99 + index,
                },
                **{key: "" for key in COMMAND_KEYS},
            }
        )

    active_index = 1
    for index, profile_id in enumerate(profiles, start=1):
        if profile_id == active_profile_id:
            active_index = index
            break

    return {
        "format": BUNDLE_FORMAT,
        "version": BUNDLE_VERSION,
        "encoding": "UTF-8; signed int16 little-endian pulses in Base64",
        "frequency": int(frequency_hz),
        "active_profile": active_index,
        "profile_limit": MAX_DEVICE_PROFILES,
        "profiles": exported,
        "modbus": {
            "mode": "RTU",
            "slave_id": 1,
            "baud": 9600,
            "serial": "8N1",
            "rx_gpio": 32,
            "tx_gpio": 33,
        },
    }


def save_device_bundle(path: Path, payload: dict) -> None:
    # Keep the file readable while retaining the no-space key/value form used
    # by the allocation-light parser in the ESP32 firmware.
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, separators=(",", ":")),
        encoding="utf-8",
    )


def modbus_table(payload: dict) -> list[dict]:
    """Return the fixed, human-readable Modbus map for all remote slots."""
    rows: list[dict] = []
    profiles = payload.get("profiles", [])
    for index in range(MAX_DEVICE_PROFILES):
        item = profiles[index] if index < len(profiles) else {}
        base = index * 4
        rows.append(
            {
                "remote": index + 1,
                "name": str(item.get("name", f"Свободный слот {index + 1}")),
                "coil_up": base,
                "coil_stop": base + 1,
                "coil_down": base + 2,
                "coil_p2": base + 3,
                "holding": 100 + index,
            }
        )
    return rows


def write_firmware_header(path: Path, payload: dict) -> str:
    """Generate the compile-time remote database used by USB flashing."""
    profiles = list(payload.get("profiles", []))[:MAX_DEVICE_PROFILES]
    while len(profiles) < MAX_DEVICE_PROFILES:
        profiles.append({})
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    data_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16].upper()

    names = []
    command_rows = []
    availability = []
    for item in profiles:
        name_b64 = str(item.get("name_b64", ""))
        names.append(f'    "{name_b64}"')
        values = [str(item.get(key, "")) for key in COMMAND_KEYS]
        command_rows.append("    {" + ",".join(f'"{value}"' for value in values) + "}")
        mask = sum((1 << position) for position, value in enumerate(values) if value)
        availability.append(f"0x{mask:02X}")

    text = (
        "#pragma once\n\n"
        "// Generated by the Python USB provisioning tool. Do not edit manually.\n"
        f'#define GENERATED_REMOTE_DATA_ID "{data_id}"\n'
        f"#define GENERATED_REMOTE_COUNT {MAX_DEVICE_PROFILES}\n\n"
        "static const char* const GENERATED_PROFILE_NAMES_B64[GENERATED_REMOTE_COUNT] = {\n"
        + ",\n".join(names)
        + "\n};\n\n"
        "static const char* const GENERATED_COMMANDS_B64[GENERATED_REMOTE_COUNT][4] = {\n"
        + ",\n".join(command_rows)
        + "\n};\n\n"
        "static const unsigned char GENERATED_COMMAND_MASKS[GENERATED_REMOTE_COUNT] = {"
        + ",".join(availability)
        + "};\n"
    )
    path.write_text(text, encoding="ascii")
    return data_id


def load_device_bundle(path: Path) -> tuple[dict[str, dict], str, int]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if data.get("format") != BUNDLE_FORMAT:
        raise ValueError("Это не файл виртуальных пультов ESP32_BLINDS_433")
    items = data.get("profiles")
    if not isinstance(items, list):
        raise ValueError("В файле отсутствует список profiles")

    profiles: dict[str, dict] = {}
    source_ids: list[str] = []
    for index, item in enumerate(items[:MAX_DEVICE_PROFILES], start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Профиль {index} имеет неверную структуру")
        commands = {key: _decode_pulses(str(item.get(key, ""))) for key in COMMAND_KEYS}
        commands = {key: values for key, values in commands.items() if values}
        desktop_id = str(item.get("desktop_id", "")).strip()
        if not commands and not desktop_id:
            continue
        profile_id = desktop_id or f"imported_{index}"
        while profile_id in profiles:
            profile_id += "_copy"
        name = str(item.get("name", "")).strip()
        if not name:
            encoded_name = str(item.get("name_b64", ""))
            name = base64.b64decode(encoded_name).decode("utf-8")
        profiles[profile_id] = {"name": name or f"Пульт {index}", "commands": commands}
        source_ids.append(profile_id)

    if not profiles:
        raise ValueError("В файле нет ни одного настроенного пульта")
    active_number = max(1, int(data.get("active_profile", 1)))
    active_id = source_ids[min(active_number - 1, len(source_ids) - 1)]
    return profiles, active_id, int(data.get("frequency", 433_920_000))
