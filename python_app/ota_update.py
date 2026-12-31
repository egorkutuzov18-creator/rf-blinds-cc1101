"""Safe firmware upload to the ESP32 controller over its TCP/Wi-Fi protocol."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Callable

from transport import normalize_endpoint, open_transport


OTA_PIN = "87654321"
MIN_FIRMWARE_SIZE = 65536
MAX_FIRMWARE_SIZE = 0x140000


def _wait_line(connection, prefixes: tuple[bytes, ...], timeout: float) -> bytes:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            line = connection.readline().strip()
        except ConnectionError as error:
            expected = ", ".join(prefix.decode("ascii", errors="replace") for prefix in prefixes)
            raise ConnectionError(
                f"ESP32 закрыла соединение при ожидании {expected}; "
                "возможно, устройство уже перезагружается"
            ) from error
        if line.startswith(prefixes):
            return line
    expected = ", ".join(prefix.decode("ascii", errors="replace") for prefix in prefixes)
    raise TimeoutError(f"ESP32 не ответила: ожидалось {expected}")


def _open_authorized_connection(endpoint: str, ota_pin: str):
    last_error: Exception | None = None
    for attempt in range(3):
        connection = None
        try:
            connection = open_transport(endpoint, timeout=0.5, write_timeout=10)
            time.sleep(0.1)
            connection.reset_input_buffer()
            connection.write(f"@OTAARM,{ota_pin}\n".encode("ascii"))
            connection.flush()
            answer = _wait_line(connection, (b"@OTAARM,OK", b"@OTAARM,ERROR"), 5)
            if not answer.startswith(b"@OTAARM,OK"):
                raise PermissionError(answer.decode("ascii", errors="replace"))
            return connection
        except PermissionError:
            if connection is not None:
                connection.close()
            raise
        except (OSError, ConnectionError, TimeoutError) as error:
            last_error = error
            if connection is not None:
                connection.close()
            if attempt < 2:
                time.sleep(0.5 * (attempt + 1))
    raise ConnectionError(f"Не удалось открыть авторизованную OTA-сессию после 3 попыток: {last_error}")


def perform_ota(
    endpoint: str,
    firmware_path: str | Path,
    progress: Callable[[int], None] | None = None,
    ota_pin: str = OTA_PIN,
) -> tuple[int, str]:
    normalized = normalize_endpoint(endpoint)
    if not normalized.lower().startswith("tcp://"):
        raise ValueError("OTA выполняется только через Wi-Fi/TCP, не через COM-порт")

    path = Path(firmware_path)
    payload = path.read_bytes()
    if not MIN_FIRMWARE_SIZE <= len(payload) <= MAX_FIRMWARE_SIZE:
        raise ValueError(f"Недопустимый размер firmware.bin: {len(payload)} байт")
    digest = hashlib.md5(payload).hexdigest()

    with _open_authorized_connection(normalized, ota_pin) as connection:
        connection.write(f"@OTABEGIN,{len(payload)},{digest}\n".encode("ascii"))
        connection.flush()
        answer = _wait_line(connection, (b"@OTAREADY,", b"@OTAERROR,"), 8)
        if not answer.startswith(b"@OTAREADY,"):
            raise RuntimeError(answer.decode("ascii", errors="replace"))

        if progress:
            progress(0)
        last_percent = 0
        for offset in range(0, len(payload), 4096):
            connection.write(payload[offset:offset + 4096])
            percent = min(100, int((offset + 4096) * 100 / len(payload)))
            if progress and percent != last_percent:
                progress(percent)
                last_percent = percent
        connection.flush()
        answer = _wait_line(connection, (b"@OTADONE,", b"@OTAERROR,"), 35)
        if not answer.startswith(b"@OTADONE,1,"):
            raise RuntimeError(answer.decode("ascii", errors="replace"))
    return len(payload), digest.upper()
