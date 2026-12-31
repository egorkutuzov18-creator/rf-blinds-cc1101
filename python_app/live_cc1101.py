#!/usr/bin/env python3
"""Live CC1101 viewer, simple OOK decoder and interactive replay console."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import statistics
import struct
import sys
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

try:
    import serial
except ImportError:
    print("Не найден pyserial. Установите: python -m pip install pyserial", file=sys.stderr)
    raise SystemExit(2)

from capture_cc1101 import choose_port, clean_signal, parse_data, write_csv
from transport import open_transport


class LiveRecorder:
    PROTOCOL_COMMANDS = {
        # Verified from the user's original remote captures.  The first
        # 32 bits identify the remote/channel; the final byte is the action.
        "up": (0x33, 0x3C),
        "down": (0x11, 0x1E),
        "stop": (0x55, None),
        "p2": (0xCC, None),
    }

    def __init__(self, port: str, baud: int, output: Path, tx_enabled: bool, invert: bool, show_noise: bool):
        self.endpoint = port
        self.connection = open_transport(port, baud, timeout=0.25, write_timeout=5)
        self.output = output
        self.output.mkdir(parents=True, exist_ok=True)
        self.tx_enabled = tx_enabled
        self.invert = invert
        self.tx_frequency_hz = 433_920_000
        self.show_noise = show_noise
        self.noise_packets = 0
        self.last_noise_report = time.monotonic()
        self.last_raw: list[int] = []
        self.last_clean: list[int] = []
        self.last_analysis: dict = {}
        self.packet_sequence = 0
        self.last_lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.tx_ready = threading.Event()
        self.tx_done = threading.Event()
        self.tx_result = False
        self.pong = threading.Event()
        self.mode_changed = threading.Event()
        self.radio_mode = "OOK"
        self.mode_result = False
        self.status_changed = threading.Event()
        self.hardware_status: dict[str, str] = {}
        self.network_status_changed = threading.Event()
        self.network_status: dict[str, str] = {}
        self.wifi_config_changed = threading.Event()
        self.wifi_config_result = False
        self.stream_changed = threading.Event()
        self.stream_result: bool | None = None
        self.work_mode_changed = threading.Event()
        self.work_mode_result = ""
        self.last_tx_path: dict[str, str] = {}
        self.pending_metadata: list[str] = []
        self.commands_path = self.output.parent / "commands.json"
        self.profiles, self.active_profile_id = self.load_profiles()
        for profile in self.profiles.values():
            commands = profile["commands"]
            if "stopsave stop" in commands and "stop" not in commands:
                commands["stop"] = commands.pop("stopsave stop")
            profile["commands"] = {
                name: (self.canonicalize_frames(values) or values)
                for name, values in commands.items()
            }
        self.save_commands()
        self.pending_label: str | None = None
        self.learning_error: str = ""
        self.reader = threading.Thread(target=self.read_loop, name="cc1101-reader", daemon=True)

    @property
    def commands(self) -> dict[str, list[int]]:
        return self.profiles[self.active_profile_id]["commands"]

    def load_profiles(self) -> tuple[dict[str, dict], str]:
        if not self.commands_path.exists():
            return {"p1": {"name": "Пульт 1", "commands": {}}}, "p1"
        try:
            data = json.loads(self.commands_path.read_text(encoding="utf-8"))
            if data.get("format") == "ESP32_BLINDS_DESKTOP" and isinstance(data.get("profiles"), dict):
                profiles: dict[str, dict] = {}
                for profile_id, profile in data["profiles"].items():
                    commands = profile.get("commands", {})
                    profiles[str(profile_id)] = {
                        "name": str(profile.get("name", profile_id)),
                        "commands": {
                            str(name): [int(value) for value in values]
                            for name, values in commands.items()
                        },
                    }
                if profiles:
                    active = str(data.get("active_profile", next(iter(profiles))))
                    return profiles, active if active in profiles else next(iter(profiles))

            # Version 1 was a flat command dictionary. Preserve it verbatim
            # before converting it to the first profile.
            legacy_path = self.commands_path.with_name("commands.before_profiles.json")
            if not legacy_path.exists():
                legacy_path.write_text(self.commands_path.read_text(encoding="utf-8"), encoding="utf-8")
            commands = {str(name): [int(value) for value in values] for name, values in data.items()}
            return {"p1": {"name": "Пульт 1 (сохранённый)", "commands": commands}}, "p1"
        except (OSError, ValueError, TypeError):
            return {"p1": {"name": "Пульт 1", "commands": {}}}, "p1"

    def save_commands(self) -> None:
        payload = {
            "format": "ESP32_BLINDS_DESKTOP",
            "version": 2,
            "active_profile": self.active_profile_id,
            "profiles": self.profiles,
        }
        temporary = self.commands_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.commands_path)

    def profile_list(self) -> list[tuple[str, str]]:
        return [(profile_id, str(profile["name"])) for profile_id, profile in self.profiles.items()]

    def select_profile(self, profile_id: str) -> bool:
        if profile_id not in self.profiles:
            return False
        with self.last_lock:
            self.pending_label = None
            self.active_profile_id = profile_id
        self.save_commands()
        return True

    def create_profile(self, name: str, commands: dict[str, list[int]] | None = None) -> str:
        profile_id = "p_" + secrets.token_hex(4)
        self.profiles[profile_id] = {
            "name": name.strip() or f"Пульт {len(self.profiles) + 1}",
            "commands": commands or {},
        }
        self.active_profile_id = profile_id
        self.save_commands()
        return profile_id

    def rename_profile(self, profile_id: str, name: str) -> bool:
        if profile_id not in self.profiles or not name.strip():
            return False
        self.profiles[profile_id]["name"] = name.strip()
        self.save_commands()
        return True

    def delete_profile(self, profile_id: str) -> bool:
        if profile_id not in self.profiles or len(self.profiles) <= 1:
            return False
        del self.profiles[profile_id]
        self.active_profile_id = next(iter(self.profiles))
        self.save_commands()
        return True

    def create_virtual_profile(self, name: str, channel: int = 1) -> str:
        remote_id = secrets.randbits(28) or 1
        commands: dict[str, list[int]] = {}
        for command_name, (pressed, released) in self.PROTOCOL_COMMANDS.items():
            values = self.build_protocol_frame(remote_id, channel, pressed) * 6
            if released is not None:
                values += self.build_protocol_frame(remote_id, channel, released) * 6
            commands[command_name] = values
        return self.create_profile(name, commands)

    @staticmethod
    def _decode_frame(values: list[int], start: int, end: int) -> tuple[str, int]:
        bits: list[str] = []
        index = start + 2
        frame_end = 0
        while index + 1 < end:
            high, low = values[index], values[index + 1]
            if high <= 0 or low >= 0:
                break
            if abs(low) > 3000:
                # The low part of the last bit merges with the inter-frame
                # pause. Its high duration still unambiguously carries bit 40.
                bits.append("1" if abs(high) > 550 else "0")
                frame_end = index + 2
                break
            bits.append("1" if abs(high) > abs(low) else "0")
            index += 2
        return "".join(bits), frame_end

    @staticmethod
    def decode_frames(values: list[int]) -> dict:
        headers = [index for index in range(len(values) - 1)
                   if values[index] >= 2000 and values[index + 1] <= -800]
        frames: list[str] = []
        timings: list[int] = []
        for header_index, start in enumerate(headers):
            end = headers[header_index + 1] if header_index + 1 < len(headers) else len(values)
            bit_string, _ = LiveRecorder._decode_frame(values, start, end)
            if len(bit_string) >= 8:
                frames.append(bit_string)
            index = start + 2
            while index + 1 < end and abs(values[index + 1]) <= 3000:
                timings.extend((abs(values[index]), abs(values[index + 1])))
                index += 2

        most_common = Counter(frames).most_common(1)
        bit_string = most_common[0][0] if most_common else ""
        repeats = most_common[0][1] if most_common else 0
        hex_width = (len(bit_string) + 3) // 4
        hex_value = f"0x{int(bit_string, 2):0{hex_width}X}" if bit_string else "—"
        short = long = 0
        useful_timings = [value for value in timings if value < 2000]
        if useful_timings:
            ordered = sorted(useful_timings)
            middle = statistics.median(ordered)
            lower = [value for value in ordered if value <= middle]
            upper = [value for value in ordered if value > middle]
            short = round(statistics.median(lower)) if lower else 0
            long = round(statistics.median(upper)) if upper else 0
        return {
            "headers": len(headers), "frames": len(frames), "matching_repeats": repeats,
            "bits": bit_string, "hex": hex_value, "short_us": short, "long_us": long,
        }

    @staticmethod
    def canonicalize_frames(values: list[int]) -> list[int]:
        headers = [index for index in range(len(values) - 1)
                   if values[index] >= 2000 and values[index + 1] <= -800]
        decoded: list[tuple[str, list[int]]] = []
        for start in headers:
            bit_string, frame_end = LiveRecorder._decode_frame(values, start, len(values))
            if len(bit_string) >= 8 and frame_end:
                decoded.append((bit_string, values[start:frame_end]))
        if not decoded:
            return []
        majority = Counter(bits for bits, _ in decoded).most_common(1)[0][0]
        matching = [frame for bits, frame in decoded if bits == majority]
        return [pulse for frame in matching[:8] for pulse in frame]

    def protocol_identity(self, profile_id: str | None = None) -> tuple[int, int] | None:
        identities: list[tuple[int, int]] = []
        profile_id = profile_id or self.active_profile_id
        profile = self.profiles.get(profile_id)
        if not profile:
            return None
        for values in profile["commands"].values():
            bits = self.decode_frames(values).get("bits", "")
            if len(bits) != 40:
                continue
            word = int(bits, 2)
            identities.append((word >> 12, (word >> 8) & 0x0F))
        return Counter(identities).most_common(1)[0][0] if identities else None

    def decoded_command(self, name: str, profile_id: str | None = None) -> tuple[int, int, int] | None:
        """Return (remote id, channel, command byte) only for a complete frame."""
        profile_id = profile_id or self.active_profile_id
        profile = self.profiles.get(profile_id)
        if not profile:
            return None
        values = profile["commands"].get(name, [])
        analysis = self.decode_frames(values)
        bits = analysis.get("bits", "")
        if len(bits) != 40 or analysis.get("matching_repeats", 0) < 2:
            return None
        word = int(bits, 2)
        return word >> 12, (word >> 8) & 0x0F, word & 0xFF

    def command_is_valid(self, name: str, profile_id: str | None = None) -> bool:
        return self.decoded_command(name, profile_id) is not None

    @staticmethod
    def build_protocol_frame(remote_id: int, channel: int, command: int) -> list[int]:
        word = ((remote_id & 0x0FFFFFFF) << 12) | ((channel & 0x0F) << 8) | (command & 0xFF)
        result = [4900, -1520]
        for shift in range(39, -1, -1):
            if word & (1 << shift):
                result.extend((730, -365))
            else:
                result.extend((365, -730))
        result[-1] = -8250
        return result

    def build_named_protocol(self, name: str) -> list[int]:
        return self.build_named_protocol_for(self.active_profile_id, name)

    def build_named_protocol_for(self, profile_id: str, name: str) -> list[int]:
        identity = self.protocol_identity(profile_id)
        command_pair = self.PROTOCOL_COMMANDS.get(name)
        if identity is None or command_pair is None:
            return []
        remote_id, channel = identity
        pressed, released = command_pair
        learned = self.decoded_command(name, profile_id)
        if learned and learned[:2] == identity:
            # A correctly learned physical button always wins over a fallback
            # table.  This also supports compatible remotes with other codes.
            pressed = learned[2]
            release_by_press = {0x33: 0x3C, 0x11: 0x1E}
            released = release_by_press.get(pressed)
        press_repeats = 6
        result = self.build_protocol_frame(remote_id, channel, pressed) * press_repeats
        if released is not None:
            result += self.build_protocol_frame(remote_id, channel, released) * 6
        elif name == "p2" and learned:
            # P2 is used for pairing and must be exceptionally reliable. Add
            # the measured frames from the original remote after the clean,
            # synthesized frames; the receiver accepts both as one long press.
            measured = self.profiles[profile_id]["commands"].get(name, [])
            if measured:
                result += measured
        return result

    def start(self) -> None:
        self.connection.reset_input_buffer()
        self.reader.start()
        if self.endpoint.lower().startswith("tcp://") and not self.set_stream_enabled(False):
            self.stop_event.set()
            self.connection.close()
            raise ConnectionError("ESP32 не подтвердила начальное состояние STREAM OFF")
        with self.write_lock:
            self.connection.write(b"@PING\n")
            self.connection.flush()

    def set_stream_enabled(self, enabled: bool) -> bool:
        if not self.endpoint.lower().startswith("tcp://"):
            return True
        self.stream_changed.clear()
        self.stream_result = None
        with self.write_lock:
            self.connection.write(f"@STREAM,{1 if enabled else 0}\n".encode("ascii"))
            self.connection.flush()
        if not self.stream_changed.wait(2.0):
            return False
        return self.stream_result is enabled

    def read_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                raw_line = self.connection.readline()
            except (serial.SerialException, OSError, ConnectionError) as error:
                print(f"\nОшибка соединения с ESP32: {error}")
                self.stop_event.set()
                return
            if not raw_line:
                continue
            line = raw_line.decode("ascii", errors="replace").strip()
            if line.startswith("@BEGIN,"):
                self.pending_metadata = line.split(",")
            elif line.startswith("@DATA,"):
                try:
                    values = parse_data(line)
                except ValueError as error:
                    print(f"\nПовреждённый радиопакет пропущен: {error}")
                    continue
                self.handle_packet(values)
            elif line.startswith("@TXREADY,"):
                self.tx_ready.set()
            elif line.startswith("@TXDONE,"):
                fields = line.split(",")
                self.tx_result = len(fields) > 1 and fields[1] == "1"
                self.tx_done.set()
            elif line.startswith("@TXPATH,"):
                self.last_tx_path = self._parse_key_values(line)
            elif line.startswith("@STATUS,"):
                self.hardware_status = self._parse_key_values(line)
                if self.hardware_status.get("MODE"):
                    self.radio_mode = self.hardware_status["MODE"]
                self.status_changed.set()
            elif line.startswith("@NETSTATUS,"):
                self.network_status = self._parse_key_values(line)
                self.network_status_changed.set()
            elif line.startswith("@WIFICONFIG,"):
                fields = line.split(",")
                self.wifi_config_result = len(fields) > 1 and fields[1] == "OK"
                self.wifi_config_changed.set()
            elif line.startswith("@STREAM,OK,"):
                fields = line.split(",")
                self.stream_result = len(fields) > 2 and fields[2] == "1"
                self.stream_changed.set()
            elif line.startswith("@WORKMODE,OK,"):
                fields = line.split(",", 2)
                self.work_mode_result = fields[2] if len(fields) > 2 else ""
                self.work_mode_changed.set()
            elif line.startswith("@TXERROR,") or line.startswith("@ERROR,"):
                print(f"\nESP32: {line}")
                self.tx_result = False
                self.tx_ready.set()
                self.tx_done.set()
            elif line.startswith("@PONG"):
                self.pong.set()
            elif line.startswith("@MODE,OK,"):
                fields = line.split(",")
                if len(fields) >= 3:
                    self.radio_mode = fields[2]
                    self.mode_result = True
                self.mode_changed.set()
            elif line.startswith("@MODE,ERROR,"):
                self.mode_result = False
                self.mode_changed.set()
            elif line.startswith("@BOOT,") or line.startswith("@READY,") or line.startswith("@GDO0TEST,"):
                print(f"\nESP32: {line}")

    @staticmethod
    def _parse_key_values(line: str) -> dict[str, str]:
        result: dict[str, str] = {}
        for field in line.split(",")[1:]:
            key, separator, value = field.partition("=")
            if separator:
                result[key] = value
        return result

    def handle_packet(self, raw: list[int]) -> None:
        cleaned, removed = clean_signal(raw)
        canonical = self.canonicalize_frames(cleaned)
        if canonical:
            removed += len(cleaned) - len(canonical)
            cleaned = canonical
        if not cleaned and not self.show_noise:
            self.noise_packets += 1
            if time.monotonic() - self.last_noise_report >= 5:
                print(f"\n[эфир] подавлено шумовых пакетов: {self.noise_packets}\n> ", end="", flush=True)
                self.last_noise_report = time.monotonic()
            return
        analysis = self.decode_frames(cleaned)
        number = self.pending_metadata[1] if len(self.pending_metadata) > 1 else datetime.now().strftime("%H%M%S%f")
        write_csv(self.output / f"packet_{int(number):05d}_raw.csv", raw)
        if cleaned:
            write_csv(self.output / f"packet_{int(number):05d}_clean.csv", cleaned)
        with self.last_lock:
            self.packet_sequence += 1
            self.last_raw = raw
            self.last_clean = cleaned
            self.last_analysis = analysis
            automatic_label = self.pending_label
            if automatic_label:
                bits = analysis.get("bits", "")
                repeats = analysis.get("matching_repeats", 0)
                learned_identity = None
                if len(bits) == 40:
                    word = int(bits, 2)
                    learned_identity = (word >> 12, (word >> 8) & 0x0F)
                expected_identity = self.protocol_identity()
                if len(bits) != 40 or repeats < 2:
                    self.learning_error = (
                        f"Отклонён обрезанный сигнал: {len(bits)} из 40 бит, "
                        f"совпавших кадров {repeats}. Нажмите кнопку ещё раз коротко."
                    )
                    automatic_label = None
                elif expected_identity and learned_identity != expected_identity:
                    self.learning_error = (
                        f"Отклонён другой пульт: ожидался ID {expected_identity[0]:07X}, "
                        f"получен {learned_identity[0]:07X}."
                    )
                    automatic_label = None
                else:
                    self.commands[automatic_label] = list(cleaned)
                    self.pending_label = None
                    self.learning_error = ""
        if automatic_label:
            self.save_commands()
        bits = analysis["bits"]
        preview = bits[:64] + ("…" if len(bits) > 64 else "")
        print(
            f"\nПАКЕТ {number}: raw={len(raw)} clean={len(cleaned)} шум={removed} | "
            f"кадров={analysis['frames']} совпало={analysis['matching_repeats']} | "
            f"T~{analysis['short_us']}/{analysis['long_us']} мкс\n"
            f"BITS[{len(bits)}]: {preview or 'не распознаны'}\nHEX: {analysis['hex']}\n> ",
            end="", flush=True,
        )
        if automatic_label:
            print(f"\nАВТОСОХРАНЕНИЕ: команда «{automatic_label}» — {len(cleaned)} импульсов.\n> ", end="", flush=True)

    def show_last(self) -> None:
        with self.last_lock:
            if not self.last_clean:
                print("Пока нет полезного пакета.")
                return
            data = dict(self.last_analysis)
            print(f"clean={len(self.last_clean)}, frames={data['frames']}, bits={data['bits']}, hex={data['hex']}")

    def store_last(self, name: str) -> None:
        with self.last_lock:
            if not self.last_clean:
                print("Нет полезного пакета для сохранения.")
                return
            self.commands[name] = list(self.last_clean)
        self.save_commands()
        print(f"Команда «{name}» сохранена: {len(self.commands[name])} импульсов.")

    def send(self, values: list[int]) -> bool:
        if not self.tx_enabled:
            print("Передача выключена. Перезапустите с параметром --enable-tx.")
            return False
        if len(values) < 2 or len(values) > 4096:
            print("Некорректная длина команды.")
            return False
        self.tx_ready.clear()
        self.tx_done.clear()
        self.tx_result = False
        self.last_tx_path = {}
        header = f"@TXBIN,{len(values)},{1 if self.invert else 0},{self.tx_frequency_hz}\n".encode("ascii")
        with self.write_lock:
            self.connection.write(header)
            self.connection.flush()
            if not self.tx_ready.wait(3):
                print("ESP32 не подтвердила готовность к передаче.")
                return False
            self.connection.write(struct.pack(f"<{len(values)}h", *values))
            self.connection.flush()
        if not self.tx_done.wait(12):
            print("Нет подтверждения окончания передачи.")
            return False
        print("Передача завершена." if self.tx_result else "ESP32 сообщила об ошибке передачи.")
        return self.tx_result

    def set_radio_mode(self, mode: str) -> bool:
        mode = mode.upper()
        if mode not in {"OOK", "CC1101"}:
            return False
        self.mode_changed.clear()
        self.mode_result = False
        with self.write_lock:
            self.connection.write(f"@MODE,{mode}\n".encode("ascii"))
            self.connection.flush()
        if not self.mode_changed.wait(3):
            return False
        if not self.mode_result or self.radio_mode != mode:
            return False
        status = self.request_hardware_status()
        if not status or status.get("MODE") != mode or status.get("BLOCKED_LOW") != "1":
            return False
        if mode == "CC1101":
            return status.get("CC_DETECTED") == "1" and status.get("CC_STATE") == "0D"
        return status.get("CC_STATE") == "SLEEP"

    def request_hardware_status(self) -> dict[str, str]:
        self.status_changed.clear()
        with self.write_lock:
            self.connection.write(b"@STATUS?\n")
            self.connection.flush()
        if not self.status_changed.wait(3):
            return {}
        return dict(self.hardware_status)

    def request_network_status(self) -> dict[str, str]:
        self.network_status_changed.clear()
        for _attempt in range(3):
            with self.write_lock:
                self.connection.write(b"@NETSTATUS?\n")
                self.connection.flush()
            if self.network_status_changed.wait(4):
                return dict(self.network_status)
        return {}

    def configure_wifi(self, ssid: str, password: str) -> tuple[bool, dict[str, str]]:
        ssid_bytes = ssid.encode("utf-8")
        password_bytes = password.encode("utf-8")
        if not (1 <= len(ssid_bytes) <= 32):
            raise ValueError("SSID должен занимать от 1 до 32 байт")
        if password_bytes and not (8 <= len(password_bytes) <= 63):
            raise ValueError("Пароль должен занимать 8–63 байта или быть пустым")
        command = f"@WIFICONFIG,{ssid_bytes.hex().upper()},{password_bytes.hex().upper()}\n".encode("ascii")
        self.wifi_config_changed.clear()
        self.wifi_config_result = False
        with self.write_lock:
            self.connection.write(command)
            self.connection.flush()
        if not self.wifi_config_changed.wait(6):
            return False, {}
        time.sleep(0.2)
        return self.wifi_config_result, self.request_network_status()

    def enter_modbus_only(self) -> bool:
        """Turn the ESP32 Wi-Fi radio off until its next power cycle/reset."""
        self.work_mode_changed.clear()
        self.work_mode_result = ""
        with self.write_lock:
            self.connection.write(b"@WORKMODE,MODBUS\n")
            self.connection.flush()
        return self.work_mode_changed.wait(3) and self.work_mode_result == "MODBUS_ONLY"

    def close(self) -> None:
        self.stop_event.set()
        self.reader.join(timeout=1)
        self.connection.close()


def print_help() -> None:
    print("""
Команды:
  show              показать декодирование последнего пакета
  learn NAME        сохранить следующий полезный пакет под именем NAME
  save NAME         сохранить последний пакет, например save up
  list              показать сохранённые команды
  send NAME         передать сохранённую команду
  send-last         передать последний принятый пакет
  delete NAME       удалить сохранённую команду
  rename OLD NEW    переименовать сохранённую команду
  invert on|off     изменить полярность следующей передачи
  help              показать эту справку
  quit              завершить работу
""".strip())


def main() -> int:
    parser = argparse.ArgumentParser(description="Живой просмотр, декодирование и передача CC1101")
    parser.add_argument("--port")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--enable-tx", action="store_true", help="разрешить команды передачи")
    parser.add_argument("--invert", action="store_true", help="инвертировать уровень при передаче")
    parser.add_argument("--show-noise", action="store_true", help="показывать и сохранять короткие шумовые пакеты")
    args = parser.parse_args()

    try:
        port = choose_port(args.port)
    except RuntimeError as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 2
    output = args.output or Path("captures") / datetime.now().strftime("live_%Y%m%d_%H%M%S")
    try:
        app = LiveRecorder(port, args.baud, output, args.enable_tx, args.invert, args.show_noise)
    except serial.SerialException as error:
        print(f"Не удалось открыть {port}: {error}", file=sys.stderr)
        return 3

    print(f"CC1101 Live: {port} @ {args.baud}; файлы: {output.resolve()}")
    print(f"Передача: {'РАЗРЕШЕНА' if args.enable_tx else 'выключена'}")
    print_help()
    app.start()
    try:
        while not app.stop_event.is_set():
            command = input("> ").strip()
            if not command:
                continue
            verb, _, argument = command.partition(" ")
            verb = verb.lower()
            argument = argument.strip()
            if verb in {"quit", "exit", "q"}:
                break
            if verb == "help":
                print_help()
            elif verb == "show":
                app.show_last()
            elif verb == "learn" and argument:
                with app.last_lock:
                    app.pending_label = argument
                print(f"Ожидание команды «{argument}». Теперь один раз нажмите нужную кнопку пульта.")
            elif verb == "save" and argument:
                app.store_last(argument)
            elif verb == "list":
                print("Сохранено: " + (", ".join(sorted(app.commands)) or "ничего"))
            elif verb == "delete" and argument:
                app.commands.pop(argument, None)
                app.save_commands()
                print(f"Команда «{argument}» удалена.")
            elif verb == "rename" and argument:
                old, separator, new = argument.partition(" ")
                if not separator or old not in app.commands:
                    print("Использование: rename OLD NEW")
                else:
                    app.commands[new] = app.commands.pop(old)
                    app.save_commands()
                    print(f"Команда «{old}» переименована в «{new}».")
            elif verb == "invert" and argument.lower() in {"on", "off"}:
                app.invert = argument.lower() == "on"
                print(f"Инверсия передачи: {'включена' if app.invert else 'выключена'}.")
            elif verb == "send" and argument:
                values = app.commands.get(argument)
                if values is None:
                    print(f"Команда «{argument}» не найдена.")
                else:
                    app.send(values)
            elif verb == "send-last":
                with app.last_lock:
                    values = list(app.last_clean)
                app.send(values)
            else:
                print("Неизвестная команда. Введите help.")
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        app.close()
    print("Работа завершена.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
