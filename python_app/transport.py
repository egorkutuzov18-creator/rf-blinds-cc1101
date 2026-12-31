"""Serial-like transports for the ESP32 controller: USB COM or TCP/IP."""

from __future__ import annotations

import select
import socket
import time
from urllib.parse import urlparse

import serial


DEFAULT_TCP_PORT = 3333


class SocketSerial:
    def __init__(self, host: str, port: int = DEFAULT_TCP_PORT, timeout: float = 0.25):
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self.write_timeout = 5.0
        self._socket = socket.create_connection((self.host, self.port), timeout=5)
        self._socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._socket.settimeout(self.timeout)
        self._buffer = bytearray()

    @property
    def in_waiting(self) -> int:
        if self._buffer:
            return len(self._buffer)
        readable, _, _ = select.select([self._socket], [], [], 0)
        if not readable:
            return 0
        try:
            data = self._socket.recv(65536, socket.MSG_PEEK)
            return len(data)
        except (BlockingIOError, OSError):
            return 0

    def setTimeout(self, timeout_ms: int) -> None:
        self.timeout = timeout_ms / 1000.0
        self._socket.settimeout(self.timeout)

    def write(self, data: bytes | bytearray) -> int:
        payload = bytes(data)
        self._socket.settimeout(self.write_timeout)
        try:
            self._socket.sendall(payload)
        finally:
            self._socket.settimeout(self.timeout)
        return len(payload)

    def flush(self) -> None:
        return None

    def read(self, size: int = 1) -> bytes:
        if size <= 0:
            return b""
        deadline = time.monotonic() + self.timeout
        while len(self._buffer) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._socket.settimeout(remaining)
            try:
                chunk = self._socket.recv(max(4096, size - len(self._buffer)))
            except socket.timeout:
                break
            if not chunk:
                raise ConnectionError("ESP32 закрыла TCP-соединение")
            self._buffer.extend(chunk)
        result = bytes(self._buffer[:size])
        del self._buffer[:size]
        self._socket.settimeout(self.timeout)
        return result

    def readline(self, size: int = -1) -> bytes:
        deadline = time.monotonic() + self.timeout
        while True:
            newline = self._buffer.find(b"\n")
            if newline >= 0:
                length = newline + 1
                if size >= 0:
                    length = min(length, size)
                result = bytes(self._buffer[:length])
                del self._buffer[:length]
                return result
            if size >= 0 and len(self._buffer) >= size:
                result = bytes(self._buffer[:size])
                del self._buffer[:size]
                return result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # TCP may split one protocol line across several packets.
                # Keep an incomplete line until its terminating newline arrives.
                self._socket.settimeout(self.timeout)
                return b""
            self._socket.settimeout(remaining)
            try:
                chunk = self._socket.recv(4096)
            except socket.timeout:
                # Returning a partial line would make the protocol parser lose
                # both this fragment and the continuation received later.
                self._socket.settimeout(self.timeout)
                return b""
            if not chunk:
                raise ConnectionError("ESP32 закрыла TCP-соединение")
            self._buffer.extend(chunk)

    def reset_input_buffer(self) -> None:
        self._buffer.clear()
        self._socket.setblocking(False)
        try:
            while True:
                try:
                    if not self._socket.recv(65536):
                        break
                except BlockingIOError:
                    break
        finally:
            self._socket.setblocking(True)
            self._socket.settimeout(self.timeout)

    def close(self) -> None:
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._socket.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False


def normalize_endpoint(value: str) -> str:
    endpoint = value.strip()
    if not endpoint:
        raise ValueError("Не указан COM-порт или IP ESP32")
    if endpoint.lower().startswith("tcp://"):
        return endpoint
    if endpoint.upper().startswith("COM"):
        return endpoint.upper()
    if ":" in endpoint and endpoint.rsplit(":", 1)[1].isdigit():
        return "tcp://" + endpoint
    return f"tcp://{endpoint}:{DEFAULT_TCP_PORT}"


def open_transport(endpoint: str, baud: int = 115200, timeout: float = 0.25, write_timeout: float = 5.0):
    normalized = normalize_endpoint(endpoint)
    if normalized.lower().startswith("tcp://"):
        parsed = urlparse(normalized)
        if not parsed.hostname:
            raise ValueError("Неверный TCP-адрес ESP32")
        connection = SocketSerial(parsed.hostname, parsed.port or DEFAULT_TCP_PORT, timeout)
        connection.write_timeout = write_timeout
        return connection
    return serial.Serial(normalized, baud, timeout=timeout, write_timeout=write_timeout)


def endpoint_label(endpoint: str) -> str:
    normalized = normalize_endpoint(endpoint)
    if normalized.lower().startswith("tcp://"):
        return "Wi-Fi " + normalized[6:]
    return "USB " + normalized
