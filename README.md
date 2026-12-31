# Roller Blinds RF Module (ESP32 + CC1101, 433.92 MHz) — GOLD v3.0

Пульт для **рулонных штор** на 433,92 МГц: ESP32 + радиомодуль **CC1101**
(ASK/OOK). Модуль обучается у штатных пультов (записывает RF-команды кнопок),
хранит до 50 виртуальных пультов и передаёт **UP / STOP / DOWN / P2**.
Управление с Windows-программы (Python, RU/EN) через **USB/COM**, **Wi-Fi** и
**Modbus RTU RS-485**; обновление прошивки ESP32 по Wi-Fi (OTA).

Зафиксированная стабильная версия **RF Module 3.0** (04.08.2026) — последняя
рабочая сборка для рулонных штор **до** экспериментов с окном 868,3 МГц
(Roto/Becker EC541-II Centronic). Материалы по 868 МГц в этот репозиторий не
входят.

## Состав

| Папка | Что внутри |
|---|---|
| `firmware_ESP32/` | прошивка ESP32: `firmware.bin` (844 КБ, OTA/app), `ESP32_CC1101_USB_WIFI_CONTROLLER_FULL.bin` и `ESP32_CC1101_USB_WIFI_FULL.bin` (полный образ для записи с `0x0`), `bootloader.bin`, `partitions.bin`, `boot_app0.bin` |
| `python_app/` | Python-программа для Windows: `cc1101_virtual_remotes_gui.py` (основной GUI, виртуальные пульты), `cc1101_gui.py`, `live_cc1101.py`, `capture_cc1101.py`, `ota_update.py`, `remote_bundle.py`, `remote_database.py`, `transport.py`, `ui_i18n.py`, `requirements.txt`, `.cmd`-лаунчеры, `README_RU.md`, `MODBUS_RS485_RU.md`, `OTA_README_RU.md`, история версий |
| `esp32_firmware_source/` | исходники прошивки ESP32 (C++/PlatformIO): `src/` (`BlindsApp.cpp`, `CC1101Radio.cpp`, `ControllerWifiService.cpp`, `ModbusRtuServer.cpp`, `StoredRemoteDatabase.cpp`, `serial_recorder_main.cpp`, `standalone_modbus_main.cpp`), `include/`, `platformio.ini` |
| `windows_exe/` | готовая сборка `RF Module 3.0.exe` для запуска без Python |
| `RF_MODULE_3.0_RELEASE_RU.md`, `RF_MODULE_3.0_HASHES.txt` | описание релиза и контрольные суммы |

## Возможности (v3.0)

- до 50 виртуальных пультов CC1101;
- управление через **USB**, **Wi-Fi** и **Modbus RTU RS-485**;
- **OTA-обновление ESP32 по Wi-Fi**;
- автоматическое переподключение приложения;
- поиск Wi-Fi сетей с окном выбора SSID;
- переключение интерфейса **Русский/English** без перезапуска;
- автовыключение Wi-Fi ESP32 через 30 минут без действий и переход в Modbus-only;
- экспорт/импорт пультов, автоматические резервные копии, таблица Modbus.

## Железо и подключение

CC1101 (питание только **3,3 В**):

| CC1101 | ESP32 |
|---|---:|
| VCC | 3V3 |
| GND | GND |
| SCK | GPIO17 |
| MISO / GDO1 | GPIO16 |
| MOSI | GPIO2 |
| CSN | GPIO21 |
| GDO0 | GPIO5 |
| GDO2 | GPIO26 |

TTL-RS485: `TXD → GPIO32 (RX ESP32)`, `RXD → GPIO33 (TX ESP32)`, GND общий.
Modbus RTU: Slave ID 1, 9600 бод, 8N1 (см. `python_app/MODBUS_RS485_RU.md`).

## Запуск

**Готовая программа:** `windows_exe/RF Module 3.0.exe` (рядом должна лежать
папка `captures` с рабочей базой пультов — создаётся/копируется рядом с exe).

**Из исходников Python:**

```powershell
cd python_app
python -m pip install -r requirements.txt
START_VIRTUAL_REMOTES_GUI.cmd
```

**Прошивка ESP32:** полный образ `firmware_ESP32/ESP32_CC1101_USB_WIFI_CONTROLLER_FULL.bin`
записывается с адреса `0x0` (или `firmware.bin` — обновление по Wi-Fi/OTA).
Контрольные суммы — в `RF_MODULE_3.0_HASHES.txt`.

## Что не включено

- Записи реальных пультов (`captures/`, `esp32_database_*.bin`) — личные коды
  штор конкретного объекта.
- Папки экспериментов 868,3 МГц (RF Module 3.1 / 3.1 OTA / 3.2, Centronic
  Roto/Becker) — отдельная нестабильная ветка, оставлена в локальном архиве.
- Каталоги сборки (`.pio`), бэкапы и служебные промпты.

Исходные файлы на диске не изменялись.
