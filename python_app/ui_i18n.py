"""Runtime Russian/English localization for RF Module."""

from __future__ import annotations

import tkinter as tk


_language = "ru"


EXACT = {
    "▲ Вверх": "▲ Up", "■ Стоп": "■ Stop", "▼ Вниз": "▼ Down",
    "Выберите USB/COM, адрес ESP32 в роутере или её резервную точку.": "Select USB/COM, the ESP32 address on the router, or its fallback access point.",
    "Точка ESP32: ESP32-Blinds-433 · пароль 87654321 · TCP-порт 3333": "ESP32 AP: ESP32-Blinds-433 · password 87654321 · TCP port 3333",
    "ESP32: проверка соединения…": "ESP32: checking connection…",
    "Канал программы определяется": "Detecting application channel",
    "Создайте виртуальный пульт или запишите команды родного пульта.": "Create a virtual remote or capture commands from the original remote.",
    "Состояние Wi-Fi ESP32 ещё не запрошено": "ESP32 Wi-Fi status has not been requested yet",
    "ID пульта: —": "Remote ID: —", "Эфир: ожидание сигнала": "RF: waiting for signal",
    "Готово к работе": "Ready", "● STREAM OFF · приём обучения выключен": "● STREAM OFF · learning receiver disabled",
    "USB: проверка…": "USB: checking…", "Wi-Fi: проверка…": "Wi-Fi: checking…",
    "AP: проверка…": "AP: checking…", "Modbus: проверка…": "Modbus: checking…",
    "Не настроено": "Not configured", "Состояние": "Status",
    "Связь с ESP32 через локальный роутер": "ESP32 connection through local router",
    "Найти сети": "Find networks", "Поиск…": "Scanning…", "Пароль:": "Password:",
    "Доступные Wi-Fi сети": "Available Wi-Fi networks", "Выберите сеть:": "Select a network:",
    "Выбрать": "Select", "Отмена": "Cancel", "English": "English", "Русский": "Russian",
    "Сохранить сеть в ESP32": "Save network to ESP32", "Обновить состояние": "Refresh status",
    "Переподключиться": "Reconnect", "+ Виртуальный": "+ Virtual",
    "+ С родного пульта": "+ From original remote", "Переименовать": "Rename", "Удалить": "Delete",
    "Команды активного пульта": "Active remote commands", "Записать с пульта": "Capture from remote",
    "Отменить обучение": "Cancel learning", "База пультов ESP32 через USB или Wi-Fi": "ESP32 remote database via USB or Wi-Fi",
    "Выгрузить все пульты…": "Export all remotes…", "Загрузить пульты из файла…": "Import remotes from file…",
    "Таблица Modbus 485": "Modbus 485 table", "Записать текущие пульты в ESP32": "Write current remotes to ESP32",
    "Есть изменения — записать в ESP32": "Changes pending — write to ESP32",
    "Прочитать пульты из ESP32": "Read remotes from ESP32", "Обновить прошивку ESP32 по Wi-Fi…": "Update ESP32 firmware over Wi-Fi…",
    "Завершить настройку — только Modbus": "Finish setup — Modbus only", "Журнал": "Log",
    "Автопрокрутка": "Auto-scroll", "Только ошибки": "Errors only", "Очистить журнал": "Clear log",
    "Сохранить журнал…": "Save log…", "Не настроен": "Not configured", "Готов": "Ready",
    "Таблица Modbus RTU — RS-485": "Modbus RTU table — RS-485", "Пульт": "Remote",
    "Штора / помещение": "Blind / room", "Coil Вверх": "Coil Up", "Coil Стоп": "Coil Stop",
    "Coil Вниз": "Coil Down", "Holding команда": "Holding command", "Записанные команды": "Captured commands",
    "Статус": "Status", "Экспортировать таблицу CSV…": "Export table to CSV…",
    "USB: нет данных": "USB: no data", "Wi-Fi: нет данных": "Wi-Fi: no data",
    "AP: нет данных": "AP: no data", "Modbus: нет данных": "Modbus: no data",
    "USB: подключён": "USB: connected", "USB: отключён": "USB: disconnected",
    "Wi-Fi: отключён": "Wi-Fi: disconnected", "AP: выключена": "AP: off",
    "Modbus: готов · 9600 8N1": "Modbus: ready · 9600 8N1", "✓ Записано": "✓ Captured",
    "Ожидание пульта…": "Waiting for remote…", "Операция занята": "Operation in progress",
    "Сначала завершите текущую операцию.": "Finish the current operation first.",
    "Сначала завершите передачу или обучение.": "Finish transmission or learning first.",
    "Сначала создайте виртуальный пульт или запишите команду.": "Create a virtual remote or capture a command first.",
    "Сначала завершите или отмените текущую запись команды.": "Finish or cancel the current command capture first.",
    "Сначала дождитесь завершения текущей передачи, обучения, операции с базой или OTA.": "Wait for the current transmission, learning, database operation, or OTA to finish.",
    "ESP32 не вернула состояние Wi-Fi": "ESP32 did not return Wi-Fi status",
    "Режим: только Modbus RTU · радио Wi-Fi выключено до перезагрузки": "Mode: Modbus RTU only · Wi-Fi radio is off until restart",
    "ESP32: НЕ ПОДКЛЮЧЕНА": "ESP32: DISCONNECTED", "ESP32: ПОДКЛЮЧЕНА · проверка состояния…": "ESP32: CONNECTED · checking status…",
    "Сохранить сеть в ESP32?": "Save network to ESP32?", "Компьютер ищет доступные точки Wi-Fi…": "Computer is scanning for Wi-Fi networks…",
    "Поиск Wi-Fi сетей компьютером…": "Scanning Wi-Fi networks with the computer…",
    "Перейти в режим только Modbus?": "Switch to Modbus-only mode?", "Передать P2?": "Send P2?",
    "P2 может изменить привязку шторы. Передать команду?": "P2 may change blind pairing. Send the command?",
    "Нет команды": "No command", "Экспорт": "Export", "Импорт": "Import", "Файл готов": "File ready",
    "Лимит": "Limit", "Канал": "Channel", "Удаление": "Deletion", "Удалить пульт?": "Delete remote?",
    "Обучение": "Learning", "Заменить команду?": "Replace command?", "База ESP32": "ESP32 database",
    "Нет ни одного пульта с командами.": "There are no remotes with commands.",
    "Записать базу в ESP32?": "Write database to ESP32?", "Прочитать базу ESP32?": "Read ESP32 database?",
    "OTA по Wi-Fi": "OTA over Wi-Fi", "Обновить ESP32 по Wi-Fi?": "Update ESP32 over Wi-Fi?",
    "Подготовка OTA-обновления…": "Preparing OTA update…", "OTA: подготовка…": "OTA: preparing…",
    "OTA завершено": "OTA completed", "Ошибка OTA": "OTA error", "Ошибка соединения": "Connection error",
    "Только Modbus": "Modbus only", "Готово": "Done", "Свободный слот": "Free slot",
    "Все файлы": "All files", "Текстовый журнал": "Text log", "Таблица CSV": "CSV table",
    "Файлы пультов": "Remote files", "Прошивка ESP32": "ESP32 firmware",
}


FRAGMENTS = {
    " — виртуальные пульты CC1101": " — CC1101 virtual remotes",
    " — подключение к ESP32": " — ESP32 connection",
    "Подключено: ": "Connected: ", "ESP32 подключена через ": "ESP32 connected via ",
    "Единая прошивка": "Unified firmware", "Показывает наличие активного приложения по USB/COM.": "Shows whether an application is active over USB/COM.",
    "Показывает соединение ESP32 с роутером и Python-приложением.": "Shows ESP32 connection to the router and Python application.",
    "Резервная точка ESP32 работает только в 60-секундное окно настройки.": "The fallback ESP32 AP is available only during the 60-second setup window.",
    "Сохраняет SSID и пароль во внутренней памяти ESP32. Пароль в журнал не записывается.": "Stores the SSID and password in ESP32 memory. The password is never written to the log.",
    "Запрашивает активный канал связи, IP, RSSI, точку доступа и режим Wi-Fi.": "Requests the active channel, IP, RSSI, access point, and Wi-Fi mode.",
    "Закрывает старый канал и немедленно создаёт новое соединение с выбранной ESP32.": "Closes the old channel and immediately opens a new connection to the selected ESP32.",
    "Компьютер сканирует доступные точки Wi-Fi. Выберите SSID из списка и введите пароль.": "The computer scans available Wi-Fi networks. Select an SSID and enter its password.",
    "Пульты для штор — до ": "Blind remotes — up to ", "Команда «": "Command “", "Выбран пульт «": "Selected remote “",
    "ID пульта: ": "Remote ID: ", " · канал ": " · channel ", "ID пульта: пока не распознан": "Remote ID: not recognized yet",
    "Готово · код 0x": "Ready · code 0x", "Готово · ": "Ready · ", " имп.": " pulses",
    "● STREAM ON · ждём пульт · осталось ": "● STREAM ON · waiting for remote · ", " с · отклонено ": " s left · rejected ",
    "Название шторы или помещения:": "Blind or room name:", "Новое название:": "New name:",
    "Новый виртуальный пульт": "New virtual remote", "Пульт с объекта": "On-site remote",
    "Канал пульта (0–15):": "Remote channel (0–15):", "Можно создать не более ": "You can create no more than ", " пультов.": " remotes.",
    "Создан виртуальный пульт «": "Created virtual remote “", "Создан пустой пульт «": "Created empty remote “",
    "Создан профиль для обучения: ": "Created learning profile: ", "Удалён пульт: ": "Deleted remote: ",
    "Удалить «": "Delete “", "» и все его команды?": "” and all its commands?",
    "Заменить сохранённую команду «": "Replace saved command “", "Подготовка приёмника для «": "Preparing receiver for “",
    "Ожидание «": "Waiting for “", "»: коротко нажмите кнопку родного пульта.": "”: briefly press the original remote button.",
    "Передача «": "Transmitting “", "Передача RF: ": "RF transmission: ", "Передача команды ": "Command transmission ", " начата.": " started.",
    "режим настройки · точка ESP32: ": "setup mode · ESP32 AP: ", ", клиентов: ": ", clients: ", "роутер: ": "router: ",
    "автовыключение Wi-Fi без действий через ": "Wi-Fi auto-off after inactivity in ",
    "USB-кабель": "USB cable", "Wi-Fi через собственную точку ESP32": "Wi-Fi through ESP32 access point",
    "Wi-Fi через локальный роутер/модем": "Wi-Fi through local router/modem", " — есть": " — yes", " — нет": " — no",
    "Wi-Fi: приложение подключено · ": "Wi-Fi: application connected · ",
    "Wi-Fi: роутер · ": "Wi-Fi: router · ", "AP: включена · клиентов ": "AP: on · clients ",
    " · режим только Modbus": " · Modbus-only mode", "ESP32: ПОДКЛЮЧЕНА · текущий канал: ": "ESP32: CONNECTED · current channel: ",
    "Внутри ESP32: USB-приложение — ": "Inside ESP32: USB application — ", "; Wi-Fi-приложение — ": "; Wi-Fi application — ",
    "; роутер — ": "; router — ", "Последняя проверка: ": "Last check: ",
    "соединение закрыто; ожидается ESP32": "connection closed; waiting for ESP32", "соединение потеряно": "connection lost",
    "ожидание ESP32": "waiting for ESP32", "SSID должен занимать от 1 до 32 байт": "SSID must be 1 to 32 bytes",
    "Пароль должен занимать 8–63 байта": "Password must be 8–63 bytes", "Передаю настройки сети «": "Sending network settings for “",
    "» в ESP32…": "” to ESP32…", "Сохранение настроек Wi-Fi…": "Saving Wi-Fi settings…",
    "Сеть «": "Network “", "» сохранена. ESP32 подключается к роутеру.": "” saved. ESP32 is connecting to the router.",
    "Найдено Wi-Fi сетей: ": "Wi-Fi networks found: ", ". Выберите SSID и введите пароль.": ". Select an SSID and enter the password.",
    "Компьютер не нашёл доступных Wi-Fi сетей. SSID можно ввести вручную.": "The computer found no Wi-Fi networks. You can enter the SSID manually.",
    "Переключение ESP32 в режим только Modbus…": "Switching ESP32 to Modbus-only mode…",
    "Выгружено пультов: ": "Exported remotes: ", "Пульты выгружены: ": "Remotes exported: ", "Сохранено пультов: ": "Saved remotes: ",
    "Импортировано пультов: ": "Imported remotes: ", "Импортирован файл: ": "Imported file: ",
    "Экспортировать таблицу Modbus": "Export Modbus table", "Таблица Modbus экспортирована: ": "Modbus table exported: ",
    "Слот ": "Slot ", " пока свободен.": " is free.", " выбран из таблицы Modbus.": " selected from the Modbus table.",
    "Перед записью автоматически создаётся резервный JSON-файл текущей базы.": "A backup JSON file of the current database is created automatically before writing.",
    "Автоматическая резервная копия создана: ": "Automatic backup created: ",
    "Передача базы пультов через ": "Remote database transfer via ", "Запись базы в ESP32…": "Writing database to ESP32…",
    "Чтение базы из ESP32…": "Reading database from ESP32…", "Начата операция с базой ESP32: ": "ESP32 database operation started: ",
    "ESP32: ПЕРЕПОДКЛЮЧЕНИЕ · попытка ": "ESP32: RECONNECTING · attempt ", "Переподключение к ESP32 · попытка ": "Reconnecting to ESP32 · attempt ",
    "Связь с ESP32 автоматически восстановлена.": "Connection to ESP32 restored automatically.",
    "ESP32 снова подключена и готова к работе.": "ESP32 is connected again and ready.",
    "ESP32 пока недоступна; следующая попытка через ": "ESP32 is unavailable; next attempt in ",
    "Ожидание появления ESP32…": "Waiting for ESP32…", "» успешно передана.": "” transmitted successfully.",
    "Настройки Wi-Fi не сохранены: ": "Wi-Fi settings were not saved: ",
    "База пультов записана в ESP32 без перепрошивки.": "Remote database written to ESP32 without reflashing.",
    "База пультов прочитана из ESP32.": "Remote database read from ESP32.",
    "Операция с базой ESP32 не выполнена: ": "ESP32 database operation failed: ",
    "OTA-обновление ESP32: ": "ESP32 OTA update: ", "OTA: передано ": "OTA: transferred ",
    "Прошивка передана и проверена (": "Firmware transferred and verified (", " байт, MD5 ": " bytes, MD5 ",
    "). ESP32 перезагружается; переподключение займёт несколько секунд.": "). ESP32 is restarting; reconnection will take a few seconds.",
    "Эфир: ": "RF: ", " бит · совпавших кадров ": " bits · matching frames ", "» записана.": "” captured.",
    "Команда записана, но ESP32 не подтвердила STREAM OFF.": "Command captured, but ESP32 did not confirm STREAM OFF.",
    " не распознана. Обучение продолжается": " was not recognized. Learning continues", "Внутренняя ошибка GUI: ": "Internal GUI error: ",
    "Журнал сохранён: ": "Log saved: ", "Сохранить журнал": "Save log",
    "МГц": "MHz", " бод": " baud", " байт": " bytes", "; канал: ": "; channel: ",
    ", канал ": ", channel ", " секунд": " seconds", " из ": " of ",
}


EXACT.update({
    "есть": "yes", "нет": "no", " с": " s",
    "После запуска ESP32 ждёт подключение Python-программы по TCP 60 секунд. Если подключения нет, Wi-Fi полностью выключается. После первого подключения Wi-Fi также выключится через 30 минут без пользовательских действий; служебная проверка статуса таймер не продлевает. После перезагрузки окно настройки появляется снова.": "After startup, ESP32 waits 60 seconds for the Python application to connect over TCP. If no connection is made, Wi-Fi turns off completely. After the first connection, Wi-Fi also turns off after 30 minutes without user actions; service status checks do not extend the timer. Restarting ESP32 opens the setup window again.",
    "P2 / PROG используется для привязки и служебных настроек приёмника шторы.": "P2 / PROG is used for pairing and service settings of the blind receiver.",
    "Записывает радиокоманду P2 с физического пульта. Режим ожидания длится 45 секунд.": "Captures the P2 radio command from a physical remote. Waiting mode lasts 45 seconds.",
    "Запись команды отменена пользователем.": "Command capture cancelled by user.",
    "Кнопка записи меняет только базу пультов, без перепрошивки ESP32. Во время настройки USB, Wi-Fi и Modbus RTU работают одновременно; после завершения можно полностью выключить Wi-Fi и оставить Modbus RTU.": "The write button changes only the remote database without reflashing ESP32. During setup, USB, Wi-Fi, and Modbus RTU work simultaneously; afterward Wi-Fi can be turned off while Modbus RTU remains active.",
    "Показывает Coil и Holding-адреса всех 50 пультов. Двойной клик выбирает пульт.": "Shows Coil and Holding addresses for all 50 remotes. Double-click selects a remote.",
    "Передаёт выбранный firmware.bin по Wi-Fi с проверкой MD5. По USB OTA не выполняется.": "Transfers the selected firmware.bin over Wi-Fi with MD5 verification. OTA is not available over USB.",
    "Полностью выключает радио Wi-Fi до следующей перезагрузки ESP32. CC1101 и Modbus RTU продолжают работать.": "Completely turns off Wi-Fi until the next ESP32 restart. CC1101 and Modbus RTU continue working.",
    "Сохранение журнала": "Saving log", "Wi-Fi: выключен · только Modbus": "Wi-Fi: off · Modbus only",
    "Wi-Fi: приложение подключено · ": "Wi-Fi: application connected · ", "Wi-Fi: роутер · ": "Wi-Fi: router · ",
    "AP: включена · клиентов ": "AP: on · clients ", "Создан виртуальный пульт: ": "Created virtual remote: ",
    "». Запишите любую кнопку, лучше P2.": "”. Capture any button, preferably P2.",
    "Должен остаться хотя бы один пульт.": "At least one remote must remain.", "Включение RF-приёма: ": "Enabling RF receiver: ",
    "ESP32 не подтвердила включение RF-приёма. Выполняется переподключение.": "ESP32 did not confirm RF receiver activation. Reconnecting.",
    "нет подтверждения STREAM ON": "STREAM ON not confirmed",
    "»: коротко нажмите кнопку родного пульта. Если сигнал не распознан, обучение останется включённым.": "”: briefly press the original remote button. If the signal is not recognized, learning will remain active.",
    "Обучение: ": "Learning: ", "Обучение ": "Learning ", ": RF-приём подтверждён, ожидание пакета.": ": RF receiver confirmed, waiting for packet.",
    "нет ответа": "no response", "Запись команды отменена: за ": "Command capture cancelled: no suitable signal received in ",
    " секунд подходящий сигнал не получен.": " seconds.",
    "Wi-Fi выключен; ожидается Reset или повторная подача питания ESP32": "Wi-Fi is off; waiting for ESP32 Reset or power cycle",
    "ESP32 сохранит сеть «": "ESP32 will save network “", "» и сразу попробует подключиться.\n\nПароль не показывается и не записывается в журнал программы.": "” and immediately try to connect.\n\nThe password is neither displayed nor written to the application log.",
    "ESP32 полностью выключит радио Wi-Fi до следующего отключения питания или перезагрузки. CC1101 и Modbus RTU продолжат работать.\n\nЕсли программа подключена по Wi-Fi, соединение сразу закроется. Продолжить?": "ESP32 will completely turn off Wi-Fi until the next power cycle or restart. CC1101 and Modbus RTU will continue working.\n\nIf the application is connected over Wi-Fi, the connection will close immediately. Continue?",
    "ESP32 не подтвердила новый режим": "ESP32 did not confirm the new mode", "ручное переподключение": "manual reconnection",
    "Выгрузить виртуальные пульты": "Export virtual remotes", "Текстовый файл пультов": "Remote text file",
    "\n\nЭто резервная копия. Для записи пультов в контроллер нажмите «Записать текущие пульты в ESP32».": "\n\nThis is a backup. To write remotes to the controller, click “Write current remotes to ESP32”.",
    "Загрузить виртуальные пульты": "Import virtual remotes", "Заменить локальные пульты?": "Replace local remotes?",
    "Импорт заменит текущий список пультов в Python-программе.": "Import will replace the current remote list in the Python application.",
    "Не удалось загрузить файл:\n": "Could not load file:\n", "Частично ": "Partial ",
    "Modbus RTU: Slave ID 1 · 9600 бод · 8N1 · ESP32 RX GPIO32 · TX GPIO33. Coil записывается импульсом ON; Holding принимает 1=Вверх, 2=Стоп, 3=Вниз, 4=P2.": "Modbus RTU: Slave ID 1 · 9600 baud · 8N1 · ESP32 RX GPIO32 · TX GPIO33. A Coil is written as an ON pulse; Holding accepts 1=Up, 2=Stop, 3=Down, 4=P2.",
    "Modbus RTU: Slave ID 1, 9600 бод, 8N1, RX GPIO32, TX GPIO33.": "Modbus RTU: Slave ID 1, 9600 baud, 8N1, RX GPIO32, TX GPIO33.",
    "Название": "Name", "Выбран пульт ": "Selected remote ", "Пульт ": "Remote ",
    "Через выбранное соединение будут записаны данные ": "The selected connection will write data for ",
    " пульт(а/ов).\n\nПрошивка не меняется. Данные используются Modbus RTU независимо от USB и Wi-Fi.": " remote(s).\n\nFirmware is not changed. The data is used by Modbus RTU independently of USB and Wi-Fi.",
    "Резервная копия": "Backup", "Запись в ESP32 отменена: не удалось создать резервную копию.\n\n": "Writing to ESP32 cancelled: backup creation failed.\n\n",
    "Пульты из ESP32 заменят текущий список в Python-программе.": "Remotes from ESP32 will replace the current list in the Python application.",
    "Сейчас программа подключена через USB. Перезапустите её и выберите адрес tcp://esp32-blinds.local:3333 либо tcp://192.168.4.1:3333.": "The application is currently connected over USB. Restart it and select tcp://esp32-blinds.local:3333 or tcp://192.168.4.1:3333.",
    "Выберите firmware.bin для ESP32": "Select firmware.bin for ESP32",
    "Будет обновлена только программа ESP32. База виртуальных пультов останется на месте.\n\nНе отключайте питание до сообщения об успешном завершении. Продолжить?": "Only ESP32 firmware will be updated. The virtual remote database will remain intact.\n\nDo not disconnect power until success is reported. Continue?",
    "OTA: выбран файл ": "OTA: selected file ", "ESP32 не ответила строкой ": "ESP32 did not respond with line ",
    "Получено ": "Received ", "CRC полученной базы не совпадает": "Received database CRC does not match",
    "Обучение отменено из-за потери связи с ESP32.": "Learning cancelled because connection to ESP32 was lost.",
    "Соединение восстановлено через ": "Connection restored via ", "ESP32 после OTA снова подключена и готова к работе.": "ESP32 reconnected after OTA and is ready.",
    "ESP32 обновлена и снова подключена.": "ESP32 updated and reconnected.", "Переподключение к ESP32, попытка ": "Reconnecting to ESP32, attempt ",
    "Ошибка передачи «": "Transmission error for “", "ESP32 перезагружена; снова доступно 60-секундное окно настройки.": "ESP32 restarted; the 60-second setup window is available again.",
    "ESP32 не ответила": "ESP32 did not respond", "ESP32 не отвечает на проверку состояния": "ESP32 does not respond to status check",
    "Не удалось получить состояние Wi-Fi: ": "Could not obtain Wi-Fi status: ", "нет подтверждения ESP32": "ESP32 confirmation missing",
    "ESP32 переведена в рабочий режим: Wi-Fi выключен, CC1101 и Modbus RTU активны.": "ESP32 switched to operating mode: Wi-Fi off, CC1101 and Modbus RTU active.",
    "Режим только Modbus не включён: ": "Modbus-only mode was not enabled: ", " · переподключение после операции с базой": " · reconnecting after database operation",
    "операция с базой завершена": "database operation completed", "операция с базой завершилась ошибкой": "database operation failed",
    "OTA завершена, ожидание ESP32…": "OTA completed, waiting for ESP32…", "OTA не выполнено: ": "OTA failed: ",
    "Восстановление соединения после ошибки OTA…": "Restoring connection after OTA error…", "TCP/USB-канал закрыт": "TCP/USB channel closed",
    "Команда ": "Command ", " записана.": " captured.", "Попытка ": "Attempt ",
    " не распознана. Обучение продолжается — коротко нажмите кнопку пульта ещё раз.": " was not recognized. Learning continues — briefly press the remote button again.",
    "Обучение продолжается · отклонено: ": "Learning continues · rejected: ", "RF-пакет отклонён, обучение продолжено: ": "RF packet rejected, learning continues: ",
    "ожидание перезапуска ESP32 после OTA": "waiting for ESP32 restart after OTA", "Не удалось подключиться к ESP32:\n": "Could not connect to ESP32:\n",
})


def set_language(language: str) -> None:
    global _language
    _language = "en" if language == "en" else "ru"


def get_language() -> str:
    return _language


def tr(value: object) -> str:
    text = str(value)
    if _language != "en" or not text:
        return text
    if text in EXACT:
        return EXACT[text]
    result = text
    for source, target in sorted(FRAGMENTS.items(), key=lambda item: len(item[0]), reverse=True):
        result = result.replace(source, target)
    return EXACT.get(result, result)


class LocalizedStringVar(tk.StringVar):
    """StringVar retaining its Russian source so language switching is reversible."""

    def __init__(self, *args, value: object = "", **kwargs):
        self.source_value = str(value)
        super().__init__(*args, value=tr(self.source_value), **kwargs)

    def set(self, value: object) -> None:
        self.source_value = str(value)
        super().set(tr(self.source_value))

    def refresh_language(self) -> None:
        super().set(tr(self.source_value))
