#!/usr/bin/env python3
"""Record raw CC1101 traffic streamed by the ESP32 Serial Recorder firmware."""

from __future__ import annotations

import argparse
import csv
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    print("Не найден pyserial. Установите: python -m pip install pyserial", file=sys.stderr)
    raise SystemExit(2)


CH340_IDS = {(0x1A86, 0x7523), (0x1A86, 0x5523)}


def available_ports() -> list:
    return list(list_ports.comports())


def choose_port(explicit: str | None) -> str:
    if explicit:
        return explicit
    ports = available_ports()
    preferred = [p for p in ports if (p.vid, p.pid) in CH340_IDS]
    candidates = preferred or ports
    if not candidates:
        raise RuntimeError("Последовательные порты не найдены.")
    if len(candidates) > 1:
        names = ", ".join(f"{p.device} ({p.description})" for p in candidates)
        raise RuntimeError(f"Найдено несколько портов: {names}. Укажите --port COMx.")
    return candidates[0].device


def longest_alternating_run(values: list[int]) -> tuple[int, int]:
    if not values:
        return 0, 0
    best_start = run_start = 0
    best_length = run_length = 1
    for index in range(1, len(values)):
        if (values[index - 1] > 0) != (values[index] > 0):
            run_length += 1
        else:
            if run_length > best_length:
                best_start, best_length = run_start, run_length
            run_start, run_length = index, 1
    if run_length > best_length:
        best_start, best_length = run_start, run_length
    return best_start, best_length


def clean_signal(values: list[int]) -> tuple[list[int], int]:
    start, length = longest_alternating_run(values)
    if length < 20:
        return [], len(values)
    end = start + length
    frame_start = start
    for index in range(start, max(start, end - 20)):
        if values[index] >= 2000 and values[index + 1] <= -800:
            frame_start = index
            break
    cleaned = values[frame_start:end]
    return cleaned, len(values) - len(cleaned)


def write_csv(path: Path, values: list[int]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(("index", "level", "duration_us", "signed_us"))
        for index, value in enumerate(values):
            writer.writerow((index, "HIGH" if value > 0 else "LOW", abs(value), value))


def parse_data(line: str) -> list[int]:
    fields = line.split(",")[1:]
    return [int(field) for field in fields if field]


def main() -> int:
    parser = argparse.ArgumentParser(description="Запись сырого трафика CC1101 с ESP32 в CSV")
    parser.add_argument("--port", help="COM-порт; без параметра CH340 определяется автоматически")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--seconds", type=float, default=0, help="остановиться через N секунд; 0 — до Ctrl+C")
    parser.add_argument("--output", type=Path, help="папка результатов")
    parser.add_argument("--list", action="store_true", help="показать порты и завершить работу")
    args = parser.parse_args()

    if args.list:
        for port in available_ports():
            print(f"{port.device}: {port.description} VID={port.vid!s} PID={port.pid!s}")
        return 0

    try:
        port_name = choose_port(args.port)
    except RuntimeError as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 2

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output = args.output or Path("captures") / stamp
    output.mkdir(parents=True, exist_ok=True)
    summary_path = output / "summary.csv"
    summary_exists = summary_path.exists()

    print(f"Порт: {port_name} @ {args.baud}")
    print(f"Результаты: {output.resolve()}")
    print("Нажимайте кнопки пульта. Остановка: Ctrl+C")

    current_number: int | None = None
    metadata: list[str] = []
    started = time.monotonic()

    try:
        with serial.Serial(port_name, args.baud, timeout=0.25) as connection, \
             summary_path.open("a", newline="", encoding="utf-8-sig") as summary_handle:
            summary = csv.writer(summary_handle)
            if not summary_exists:
                summary.writerow(("packet", "timestamp", "raw_pulses", "clean_pulses", "removed_noise", "ignored_short", "buffer_resets", "raw_file", "clean_file"))

            connection.reset_input_buffer()
            while not args.seconds or time.monotonic() - started < args.seconds:
                raw_line = connection.readline()
                if not raw_line:
                    continue
                line = raw_line.decode("ascii", errors="replace").strip()
                if line.startswith("@BEGIN,"):
                    metadata = line.split(",")
                    current_number = int(metadata[1])
                elif line.startswith("@DATA,") and current_number is not None:
                    try:
                        values = parse_data(line)
                    except ValueError as error:
                        print(f"Повреждённый пакет пропущен: {error}", file=sys.stderr)
                        current_number = None
                        continue
                    cleaned, removed = clean_signal(values)
                    raw_name = f"packet_{current_number:05d}_raw.csv"
                    clean_name = f"packet_{current_number:05d}_clean.csv"
                    write_csv(output / raw_name, values)
                    if cleaned:
                        write_csv(output / clean_name, cleaned)
                    ignored_short = metadata[4] if len(metadata) > 4 else ""
                    buffer_resets = metadata[5] if len(metadata) > 5 else ""
                    summary.writerow((current_number, datetime.now().isoformat(timespec="milliseconds"), len(values), len(cleaned), removed, ignored_short, buffer_resets, raw_name, clean_name if cleaned else ""))
                    summary_handle.flush()
                    print(f"Пакет {current_number}: raw={len(values)}, clean={len(cleaned)}, шум={removed}")
                elif line.startswith("@ERROR,"):
                    print(f"ESP32: {line}", file=sys.stderr)
                elif line.startswith("@READY,") or line.startswith("@BOOT,") or line.startswith("@GDO0TEST,"):
                    print(f"ESP32: {line}")
    except KeyboardInterrupt:
        print("\nЗапись остановлена.")
    except serial.SerialException as error:
        print(f"Ошибка COM-порта: {error}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
