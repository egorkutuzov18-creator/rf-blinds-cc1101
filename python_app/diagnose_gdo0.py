import time

import serial


def main() -> int:
    with serial.Serial("COM4", 115200, timeout=0.2) as port:
        port.dtr = False
        port.rts = True
        time.sleep(0.15)
        port.rts = False
        time.sleep(0.8)

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            line = port.readline().decode("utf-8", errors="replace").strip()
            if line:
                print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
