#!/usr/bin/env python3
"""CC1101-only desktop tool for creating and exporting virtual blind remotes."""

from __future__ import annotations

import csv
import queue
import subprocess
import sys
import threading
import time
import zlib
from collections import deque
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import serial
from serial.tools import list_ports

from live_cc1101 import LiveRecorder
from ota_update import perform_ota
from remote_database import build_remote_database, parse_remote_database
from transport import endpoint_label, normalize_endpoint, open_transport
from ui_i18n import LocalizedStringVar, get_language, set_language, tr
from remote_bundle import (
    COMMAND_KEYS,
    MAX_DEVICE_PROFILES,
    build_device_bundle,
    load_device_bundle,
    modbus_table,
    save_device_bundle,
)


COMMAND_NAMES = {
    "up": "▲ Вверх",
    "stop": "■ Стоп",
    "down": "▼ Вниз",
    "p2": "● P2 / PROG",
}
APP_VERSION = "RF Module 3.0"
RECONNECT_INTERVAL_SECONDS = 3.0
LEARNING_TIMEOUT_SECONDS = 45
MAX_LOG_LINES = 1000


def _install_localized_dialog_wrappers() -> None:
    """Translate standard dialogs at call time without rewriting every caller."""
    if getattr(messagebox, "_rf_i18n_installed", False):
        return
    for name in ("showinfo", "showwarning", "showerror", "askyesno", "askokcancel"):
        original = getattr(messagebox, name)

        def localized_message(*args, _original=original, **kwargs):
            localized = list(args)
            for index in range(min(2, len(localized))):
                localized[index] = tr(localized[index])
            return _original(*localized, **kwargs)

        setattr(messagebox, name, localized_message)
    for name in ("askstring", "askinteger"):
        original = getattr(simpledialog, name)

        def localized_simple(*args, _original=original, **kwargs):
            localized = list(args)
            for index in range(min(2, len(localized))):
                localized[index] = tr(localized[index])
            return _original(*localized, **kwargs)

        setattr(simpledialog, name, localized_simple)
    for name in ("askopenfilename", "asksaveasfilename"):
        original = getattr(filedialog, name)

        def localized_file(*args, _original=original, **kwargs):
            if "title" in kwargs:
                kwargs["title"] = tr(kwargs["title"])
            if "filetypes" in kwargs:
                kwargs["filetypes"] = [(tr(label), pattern) for label, pattern in kwargs["filetypes"]]
            return _original(*args, **kwargs)

        setattr(filedialog, name, localized_file)
    messagebox._rf_i18n_installed = True


_install_localized_dialog_wrappers()


def current_windows_ssid() -> str:
    try:
        result = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            timeout=5,
        )
        text = result.stdout.decode("oem", errors="replace")
        for line in text.splitlines():
            key, separator, value = line.partition(":")
            if separator and key.strip().upper() == "SSID":
                return value.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def available_windows_ssids() -> list[str]:
    """Return visible Wi-Fi network names using the native Windows scanner."""
    try:
        result = subprocess.run(
            ["netsh", "wlan", "show", "networks", "mode=bssid"],
            capture_output=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        text = result.stdout.decode("oem", errors="replace")
        networks: set[str] = set()
        for line in text.splitlines():
            key, separator, value = line.partition(":")
            normalized_key = key.strip().upper()
            if separator and normalized_key.startswith("SSID ") and not normalized_key.startswith("BSSID "):
                ssid = value.strip()
                if ssid:
                    networks.add(ssid)
        current = current_windows_ssid()
        ordered = sorted(networks, key=str.casefold)
        if current in ordered:
            ordered.remove(current)
            ordered.insert(0, current)
        return ordered
    except (OSError, subprocess.SubprocessError):
        return []


class ConnectionDialog(simpledialog.Dialog):
    def body(self, master):
        self.title(f"{APP_VERSION} — подключение к ESP32")
        ttk.Label(
            master,
            text="Выберите USB/COM, адрес ESP32 в роутере или её резервную точку.",
            wraplength=470,
        ).grid(row=0, column=0, sticky="w", padx=8, pady=(8, 5))
        ports = [item.device for item in list_ports.comports()]
        values = ports + ["tcp://esp32-blinds.local:3333", "tcp://192.168.4.1:3333"]
        self.endpoint = ttk.Combobox(master, values=values, width=52)
        self.endpoint.grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 5))
        self.endpoint.set(ports[0] if ports else "tcp://esp32-blinds.local:3333")
        ttk.Label(
            master,
            text="Точка ESP32: ESP32-Blinds-433 · пароль 87654321 · TCP-порт 3333",
            foreground="#526174",
        ).grid(row=2, column=0, sticky="w", padx=8, pady=(0, 8))
        master.columnconfigure(0, weight=1)
        return self.endpoint

    def apply(self):
        self.result = normalize_endpoint(self.endpoint.get())


class ToolTip:
    """Small dependency-free tooltip suitable for ttk widgets."""

    def __init__(self, widget: tk.Widget, text: str):
        self.widget = widget
        self.text = text
        self.window: tk.Toplevel | None = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _show(self, _event=None) -> None:
        if self.window or not self.text:
            return
        x = self.widget.winfo_rootx() + 14
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self.window = tk.Toplevel(self.widget)
        self.window.wm_overrideredirect(True)
        self.window.wm_geometry(f"+{x}+{y}")
        tk.Label(
            self.window, text=tr(self.text), justify="left", wraplength=380,
            background="#fffbea", foreground="#344054", relief="solid",
            borderwidth=1, padx=7, pady=5,
        ).pack()

    def _hide(self, _event=None) -> None:
        if self.window:
            self.window.destroy()
            self.window = None


class VirtualRemotesGui:
    def __init__(self, root: tk.Tk, port: str):
        self.root = root
        self.port = normalize_endpoint(port)
        self.root.title(f"{APP_VERSION} — CC1101 / ESP32")
        self.root.geometry("1040x820")
        self.root.minsize(900, 700)

        output = Path("captures") / datetime.now().strftime("virtual_%Y%m%d_%H%M%S")
        self.radio = LiveRecorder(self.port, 115200, output, True, False, False)
        self.connected = True
        self.transferring_database = False
        self.network_operation = False
        self.ota_in_progress = False
        self.ota_last_success = False
        self.ota_reconnect_attempts = 0
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.profile_ids: list[str] = []
        self.learning_target: str | None = None
        self.learning_started_at = 0.0
        self.learning_rejection_count = 0
        self.last_packet_sequence = -1
        self.sending = False
        self.last_connection_ok = 0.0
        self.database_dirty = False
        self.busy_active = False
        self.closing = False
        self.reconnecting = False
        self.reconnect_attempt = 0
        self.next_reconnect_at = 0.0
        self.status_failure_count = 0
        self.intentional_modbus_only = False
        self.wifi_scan_active = False
        self.log_records: deque[tuple[str, str, str]] = deque(maxlen=MAX_LOG_LINES)

        self.status_var = LocalizedStringVar(value=f"Подключено: {endpoint_label(self.port)} · CC1101 + Modbus RTU · 433,92 МГц")
        self.connection_var = LocalizedStringVar(value="ESP32: проверка соединения…")
        self.connection_detail_var = LocalizedStringVar(value="Канал программы определяется")
        self.event_var = LocalizedStringVar(value="Создайте виртуальный пульт или запишите команды родного пульта.")
        self.wifi_ssid_var = tk.StringVar(value=current_windows_ssid())
        self.wifi_password_var = tk.StringVar()
        self.network_var = LocalizedStringVar(value="Состояние Wi-Fi ESP32 ещё не запрошено")
        self.identity_var = LocalizedStringVar(value="ID пульта: —")
        self.signal_var = LocalizedStringVar(value="Эфир: ожидание сигнала")
        self.busy_var = LocalizedStringVar(value="Готово к работе")
        self.log_autoscroll_var = tk.BooleanVar(value=True)
        self.log_errors_only_var = tk.BooleanVar(value=False)
        self.stream_var = LocalizedStringVar(value="● STREAM OFF · приём обучения выключен")
        self.usb_badge_var = LocalizedStringVar(value="USB: проверка…")
        self.wifi_badge_var = LocalizedStringVar(value="Wi-Fi: проверка…")
        self.ap_badge_var = LocalizedStringVar(value="AP: проверка…")
        self.modbus_badge_var = LocalizedStringVar(value="Modbus: проверка…")
        self.command_vars = {
            key: LocalizedStringVar(value="Не настроено") for key in COMMAND_KEYS
        }
        self.command_labels: dict[str, ttk.Label] = {}
        self.send_buttons: dict[str, ttk.Button] = {}
        self.learn_buttons: dict[str, ttk.Button] = {}

        self._build()
        self._refresh_profiles()
        self.radio.start()
        self._log(f"ESP32 подключена через {endpoint_label(self.port)}. Единая прошивка: USB + Wi-Fi + CC1101 + Modbus RTU.")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(150, self.poll)
        self.root.after(800, self.refresh_network_status)
        self.root.after(3000, self._heartbeat_tick)

    def _build(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Connection.Warn.TLabel", foreground="#9a6700", background="#fef7e0")
        style.configure("Connection.Ok.TLabel", foreground="#146c43", background="#e6f4ea")
        style.configure("Connection.Error.TLabel", foreground="#b42318", background="#fce8e6")
        style.configure("Event.Neutral.TLabel", foreground="#526174")
        style.configure("Event.Learning.TLabel", foreground="#1a56db", background="#eef2ff")
        style.configure("Signal.Neutral.TLabel", foreground="#526174")
        style.configure("Signal.Rx.TLabel", foreground="#146c43", background="#e6f4ea")
        style.configure("Command.Ready.TLabel", foreground="#146c43")
        style.configure("Command.Empty.TLabel", foreground="#8a94a3")
        style.configure("Command.Learning.TLabel", foreground="#9a6700", background="#fff8e8")
        style.configure("Command.Success.TLabel", foreground="#146c43", background="#e6f4ea")
        style.configure("Command.TButton")
        style.configure("Command.Tx.TButton", background="#fff4e0", foreground="#9a6700")
        style.configure("Command.Success.TButton", background="#dff5e9", foreground="#146c43")
        style.map("Command.Tx.TButton", background=[("disabled", "#fff4e0")])
        style.map("Command.Success.TButton", background=[("!disabled", "#dff5e9")])
        style.configure("Stream.Off.TLabel", foreground="#667085", background="#f2f4f7", padding=(6, 3))
        style.configure("Stream.On.TLabel", foreground="#1a56db", background="#eef2ff", padding=(6, 3))
        style.configure("Database.Clean.TButton", foreground="#2456a6")
        style.configure("Database.Dirty.TButton", foreground="#9a6700", font=("Segoe UI", 9, "bold"))
        style.configure("Badge.Ok.TLabel", foreground="#146c43", background="#e6f4ea", padding=(6, 3))
        style.configure("Badge.Warn.TLabel", foreground="#9a6700", background="#fff8e8", padding=(6, 3))
        style.configure("Badge.Off.TLabel", foreground="#667085", background="#f2f4f7", padding=(6, 3))
        style.configure("Badge.Error.TLabel", foreground="#b42318", background="#fce8e6", padding=(6, 3))

        page = ttk.Frame(self.root)
        page.pack(fill="both", expand=True)
        self.form_canvas = tk.Canvas(page, highlightthickness=0, borderwidth=0)
        form_scrollbar = ttk.Scrollbar(page, orient="vertical", command=self.form_canvas.yview)
        self.form_canvas.configure(yscrollcommand=form_scrollbar.set)
        form_scrollbar.pack(side="right", fill="y")
        self.form_canvas.pack(side="left", fill="both", expand=True)

        outer = ttk.Frame(self.form_canvas, padding=12)
        form_window = self.form_canvas.create_window((0, 0), window=outer, anchor="nw")
        outer.bind(
            "<Configure>",
            lambda _event: self.form_canvas.configure(scrollregion=self.form_canvas.bbox("all")),
        )
        self.form_canvas.bind(
            "<Configure>",
            lambda event: self.form_canvas.itemconfigure(form_window, width=event.width),
        )
        self.root.bind_all(
            "<MouseWheel>",
            lambda event: self.form_canvas.yview_scroll(-int(event.delta / 120), "units"),
        )

        header = ttk.Frame(outer)
        header.pack(fill="x")
        ttk.Label(
            header,
            text=f"{APP_VERSION} — виртуальные пульты CC1101",
            font=("Segoe UI", 17, "bold"),
        ).pack(side="left", anchor="w")
        self.language_button = ttk.Button(header, text="English", command=self.toggle_language)
        self.language_button.pack(side="right", padx=(8, 0))
        self.connection_label = ttk.Label(
            outer, textvariable=self.connection_var, style="Connection.Warn.TLabel",
            font=("Segoe UI", 10, "bold"),
        )
        self.connection_label.pack(anchor="w", pady=(3, 0))
        ttk.Label(outer, textvariable=self.connection_detail_var, foreground="#526174").pack(anchor="w", pady=(1, 7))

        badges = ttk.Frame(outer)
        badges.pack(fill="x", pady=(0, 7))
        self.transport_badges = {}
        for key, variable in (
            ("usb", self.usb_badge_var),
            ("wifi", self.wifi_badge_var),
            ("ap", self.ap_badge_var),
            ("modbus", self.modbus_badge_var),
        ):
            label = ttk.Label(badges, textvariable=variable, style="Badge.Off.TLabel")
            label.pack(side="left", padx=(0, 6))
            self.transport_badges[key] = label
        ToolTip(self.transport_badges["usb"], "Показывает наличие активного приложения по USB/COM.")
        ToolTip(self.transport_badges["wifi"], "Показывает соединение ESP32 с роутером и Python-приложением.")
        ToolTip(self.transport_badges["ap"], "Резервная точка ESP32 работает только в 60-секундное окно настройки.")
        ToolTip(self.transport_badges["modbus"], "Modbus RTU: Slave ID 1, 9600 бод, 8N1, RX GPIO32, TX GPIO33.")

        event = ttk.LabelFrame(outer, text="Состояние", padding=8)
        event.pack(fill="x", pady=(0, 6))
        self.event_label = ttk.Label(
            event, textvariable=self.event_var, wraplength=900, style="Event.Neutral.TLabel"
        )
        self.event_label.pack(anchor="w")
        self.signal_label = ttk.Label(
            event, textvariable=self.signal_var, style="Signal.Neutral.TLabel"
        )
        self.signal_label.pack(anchor="w", pady=(4, 0))
        self.stream_label = ttk.Label(event, textvariable=self.stream_var, style="Stream.Off.TLabel")
        self.stream_label.pack(anchor="w", pady=(5, 0))
        busy_row = ttk.Frame(event)
        busy_row.pack(fill="x", pady=(7, 0))
        ttk.Label(busy_row, textvariable=self.busy_var, foreground="#526174").pack(side="left")
        self.busy_progress = ttk.Progressbar(busy_row, mode="indeterminate", length=210)
        self.busy_progress.pack(side="right", fill="x", expand=True, padx=(12, 0))
        self.busy_progress.pack_forget()

        network = ttk.LabelFrame(outer, text="Связь с ESP32 через локальный роутер", padding=8)
        network.pack(fill="x", pady=(0, 6))
        netrow = ttk.Frame(network)
        netrow.pack(fill="x")
        ttk.Label(netrow, text="SSID:").pack(side="left")
        self.wifi_ssid_combo = ttk.Combobox(netrow, textvariable=self.wifi_ssid_var, width=22)
        self.wifi_ssid_combo.pack(side="left", padx=(5, 5))
        self.wifi_scan_button = ttk.Button(netrow, text="Найти сети", command=self.scan_wifi_networks)
        self.wifi_scan_button.pack(side="left", padx=(0, 10))
        ToolTip(
            self.wifi_scan_button,
            "Компьютер сканирует доступные точки Wi-Fi. Выберите SSID из списка и введите пароль.",
        )
        ttk.Label(netrow, text="Пароль:").pack(side="left")
        self.wifi_password_entry = ttk.Entry(netrow, textvariable=self.wifi_password_var, show="●", width=20)
        self.wifi_password_entry.pack(side="left", padx=5)
        self.save_wifi_button = ttk.Button(netrow, text="Сохранить сеть в ESP32", command=self.configure_wifi)
        self.save_wifi_button.pack(side="left", padx=(7, 0))
        ToolTip(self.save_wifi_button, "Сохраняет SSID и пароль во внутренней памяти ESP32. Пароль в журнал не записывается.")
        refresh_button = ttk.Button(netrow, text="Обновить состояние", command=self.refresh_network_status)
        refresh_button.pack(side="left", padx=6)
        ToolTip(refresh_button, "Запрашивает активный канал связи, IP, RSSI, точку доступа и режим Wi-Fi.")
        reconnect_button = ttk.Button(netrow, text="Переподключиться", command=self.reconnect_now)
        reconnect_button.pack(side="left", padx=(0, 6))
        ToolTip(reconnect_button, "Закрывает старый канал и немедленно создаёт новое соединение с выбранной ESP32.")
        ttk.Label(network, textvariable=self.network_var, foreground="#526174").pack(anchor="w", pady=(6, 0))
        ttk.Label(
            network,
            text=(
                "После запуска ESP32 ждёт подключение Python-программы по TCP 60 секунд. "
                "Если подключения нет, Wi-Fi полностью выключается. После первого подключения Wi-Fi также "
                "выключится через 30 минут без пользовательских действий; служебная проверка статуса таймер не продлевает. "
                "После перезагрузки окно настройки появляется снова."
            ),
            foreground="#667085", wraplength=900,
        ).pack(anchor="w", pady=(4, 0))

        profile_frame = ttk.LabelFrame(outer, text=f"Пульты для штор — до {MAX_DEVICE_PROFILES}", padding=8)
        profile_frame.pack(fill="x", pady=(0, 6))
        row = ttk.Frame(profile_frame)
        row.pack(fill="x")
        self.profile_combo = ttk.Combobox(row, state="readonly")
        self.profile_combo.pack(side="left", fill="x", expand=True)
        self.profile_combo.bind("<<ComboboxSelected>>", self._select_profile)
        ttk.Button(row, text="+ Виртуальный", command=self.new_virtual).pack(side="left", padx=(8, 0))
        ttk.Button(row, text="+ С родного пульта", command=self.new_learned).pack(side="left", padx=(6, 0))
        ttk.Button(row, text="Переименовать", command=self.rename_profile).pack(side="left", padx=(6, 0))
        ttk.Button(row, text="Удалить", command=self.delete_profile).pack(side="left", padx=(6, 0))
        ttk.Label(profile_frame, textvariable=self.identity_var, foreground="#2456a6").pack(anchor="w", pady=(7, 0))

        commands = ttk.LabelFrame(outer, text="Команды активного пульта", padding=8)
        commands.pack(fill="x", pady=(0, 6))
        for column, key in enumerate(COMMAND_KEYS):
            commands.columnconfigure(column, weight=1)
            cell = ttk.Frame(commands)
            cell.grid(row=0, column=column, sticky="nsew", padx=4)
            send_button = ttk.Button(
                cell, text=COMMAND_NAMES[key], command=lambda name=key: self.send(name),
                style="Command.TButton",
            )
            send_button.pack(fill="x")
            learn_button = ttk.Button(cell, text="Записать с пульта", command=lambda name=key: self.learn(name))
            learn_button.pack(fill="x", pady=(5, 0))
            self.send_buttons[key] = send_button
            self.learn_buttons[key] = learn_button
            if key == "p2":
                ToolTip(send_button, "P2 / PROG используется для привязки и служебных настроек приёмника шторы.")
                ToolTip(learn_button, "Записывает радиокоманду P2 с физического пульта. Режим ожидания длится 45 секунд.")
            command_label = ttk.Label(
                cell,
                textvariable=self.command_vars[key],
                anchor="center",
                style="Command.Empty.TLabel",
            )
            command_label.pack(fill="x", pady=(5, 0))
            self.command_labels[key] = command_label
        self.cancel_learning_button = ttk.Button(
            commands, text="Отменить обучение", command=lambda: self._cancel_learning("Запись команды отменена пользователем."),
            state="disabled",
        )
        self.cancel_learning_button.grid(row=1, column=0, columnspan=4, pady=(8, 0))

        transfer = ttk.LabelFrame(outer, text="База пультов ESP32 через USB или Wi-Fi", padding=8)
        transfer.pack(fill="x", pady=(0, 6))
        ttk.Label(
            transfer,
            text=(
                "Кнопка записи меняет только базу пультов, без перепрошивки ESP32. "
                "Во время настройки USB, Wi-Fi и Modbus RTU работают одновременно; "
                "после завершения можно полностью выключить Wi-Fi и оставить Modbus RTU."
            ),
            wraplength=900,
        ).pack(anchor="w")
        buttons = ttk.Frame(transfer)
        buttons.pack(fill="x", pady=(8, 0))
        ttk.Button(buttons, text="Выгрузить все пульты…", command=self.export_bundle).pack(side="left")
        ttk.Button(buttons, text="Загрузить пульты из файла…", command=self.import_bundle).pack(side="left", padx=(7, 0))
        modbus_table_button = ttk.Button(buttons, text="Таблица Modbus 485", command=self.show_modbus_table)
        modbus_table_button.pack(side="left", padx=(7, 0))
        ToolTip(modbus_table_button, "Показывает Coil и Holding-адреса всех 50 пультов. Двойной клик выбирает пульт.")
        database_buttons = ttk.Frame(transfer)
        database_buttons.pack(fill="x", pady=(8, 0))
        self.write_database_button = ttk.Button(
            database_buttons,
            text="Записать текущие пульты в ESP32",
            command=self.write_database_to_esp32,
            style="Database.Clean.TButton",
        )
        self.write_database_button.pack(side="left")
        ToolTip(self.write_database_button, "Перед записью автоматически создаётся резервный JSON-файл текущей базы.")
        self.read_database_button = ttk.Button(
            database_buttons, text="Прочитать пульты из ESP32", command=self.read_database_from_esp32
        )
        self.read_database_button.pack(side="left", padx=(7, 0))
        self.ota_button = ttk.Button(
            database_buttons,
            text="Обновить прошивку ESP32 по Wi-Fi…",
            command=self.update_firmware_ota,
        )
        self.ota_button.pack(side="left", padx=(7, 0))
        ToolTip(self.ota_button, "Передаёт выбранный firmware.bin по Wi-Fi с проверкой MD5. По USB OTA не выполняется.")
        self.modbus_only_button = ttk.Button(
            database_buttons,
            text="Завершить настройку — только Modbus",
            command=self.enter_modbus_only_mode,
        )
        self.modbus_only_button.pack(side="left", padx=(7, 0))
        ToolTip(
            self.modbus_only_button,
            "Полностью выключает радио Wi-Fi до следующей перезагрузки ESP32. CC1101 и Modbus RTU продолжают работать.",
        )

        log_frame = ttk.LabelFrame(outer, text="Журнал", padding=8)
        log_frame.pack(fill="both", expand=True)
        log_toolbar = ttk.Frame(log_frame)
        log_toolbar.pack(fill="x", pady=(0, 5))
        ttk.Checkbutton(
            log_toolbar,
            text="Автопрокрутка",
            variable=self.log_autoscroll_var,
        ).pack(side="left")
        ttk.Checkbutton(
            log_toolbar,
            text="Только ошибки",
            variable=self.log_errors_only_var,
            command=self._render_log,
        ).pack(side="left", padx=(10, 0))
        ttk.Button(log_toolbar, text="Очистить журнал", command=self.clear_log).pack(side="right")
        ttk.Button(log_toolbar, text="Сохранить журнал…", command=self.save_log).pack(side="right", padx=(0, 6))
        log_body = ttk.Frame(log_frame)
        log_body.pack(fill="both", expand=True)
        self.log_box = tk.Text(log_body, height=10, state="disabled", wrap="word", font=("Consolas", 9))
        log_scrollbar = ttk.Scrollbar(log_body, orient="vertical", command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=log_scrollbar.set)
        log_scrollbar.pack(side="right", fill="y")
        self.log_box.pack(side="left", fill="both", expand=True)

    def _translate_widget_tree(self, widget: tk.Misc) -> None:
        if isinstance(widget, (tk.Tk, tk.Toplevel)):
            source_title = getattr(widget, "_i18n_source_title", None)
            if source_title is None:
                source_title = widget.title()
                widget._i18n_source_title = source_title
            widget.title(tr(source_title))
        try:
            source_text = getattr(widget, "_i18n_source_text", None)
            if source_text is None:
                source_text = widget.cget("text")
                widget._i18n_source_text = source_text
            widget.configure(text=tr(source_text))
        except (tk.TclError, AttributeError, TypeError):
            pass
        for child in widget.winfo_children():
            self._translate_widget_tree(child)

    def toggle_language(self) -> None:
        set_language("en" if get_language() == "ru" else "ru")
        self._translate_widget_tree(self.root)
        localized_vars = [
            self.status_var, self.connection_var, self.connection_detail_var,
            self.event_var, self.network_var, self.identity_var, self.signal_var,
            self.busy_var, self.stream_var, self.usb_badge_var,
            self.wifi_badge_var, self.ap_badge_var, self.modbus_badge_var,
            *self.command_vars.values(),
        ]
        for variable in localized_vars:
            variable.refresh_language()
        self.language_button.configure(text="Русский" if get_language() == "en" else "English")
        self._render_log()

    def _show_wifi_network_picker(self, networks: list[str]) -> None:
        picker = tk.Toplevel(self.root)
        picker.title("Доступные Wi-Fi сети")
        picker.transient(self.root)
        picker.resizable(False, True)
        body = ttk.Frame(picker, padding=12)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Выберите сеть:").pack(anchor="w", pady=(0, 6))
        list_frame = ttk.Frame(body)
        list_frame.pack(fill="both", expand=True)
        network_list = tk.Listbox(list_frame, width=48, height=min(12, max(4, len(networks))), exportselection=False)
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=network_list.yview)
        network_list.configure(yscrollcommand=scrollbar.set)
        network_list.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        for ssid in networks:
            network_list.insert("end", ssid)
        selected_index = networks.index(self.wifi_ssid_var.get()) if self.wifi_ssid_var.get() in networks else 0
        network_list.selection_set(selected_index)
        network_list.see(selected_index)

        def choose() -> None:
            selection = network_list.curselection()
            if not selection:
                return
            self.wifi_ssid_var.set(network_list.get(selection[0]))
            picker.destroy()
            self.wifi_password_entry.focus_set()

        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(9, 0))
        ttk.Button(buttons, text="Выбрать", command=choose).pack(side="right")
        ttk.Button(buttons, text="Отмена", command=picker.destroy).pack(side="right", padx=(0, 7))
        network_list.bind("<Double-Button-1>", lambda _event: choose())
        picker.protocol("WM_DELETE_WINDOW", picker.destroy)
        picker.grab_set()
        self._translate_widget_tree(picker)
        picker.update_idletasks()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - picker.winfo_width()) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - picker.winfo_height()) // 3)
        picker.geometry(f"+{x}+{y}")
        network_list.focus_set()

    def _log(self, message: str, level: str = "info") -> None:
        colors = {
            "info": "#526174",
            "success": "#1b5e20",
            "error": "#b42318",
            "warning": "#9a6700",
            "tx": "#9a6700",
            "rx": "#146c43",
        }
        timestamp = f"{datetime.now():%H:%M:%S}"
        was_full = len(self.log_records) == MAX_LOG_LINES
        self.log_records.append((timestamp, message, level))
        if was_full:
            self._render_log()
            return
        if self.log_errors_only_var.get() and level != "error":
            return
        self._insert_log_record(timestamp, message, level, colors)

    def _insert_log_record(
        self, timestamp: str, message: str, level: str,
        colors: dict[str, str] | None = None,
    ) -> None:
        colors = colors or {
            "info": "#526174", "success": "#1b5e20", "error": "#b42318",
            "warning": "#9a6700", "tx": "#9a6700", "rx": "#146c43",
        }
        self.log_box.configure(state="normal")
        tag = f"level_{level}"
        if tag not in self.log_box.tag_names():
            self.log_box.tag_configure(tag, foreground=colors.get(level, colors["info"]))
        self.log_box.insert("end", f"{timestamp}  {tr(message)}\n", tag)
        if self.log_autoscroll_var.get():
            self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _render_log(self) -> None:
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")
        errors_only = self.log_errors_only_var.get()
        for timestamp, message, level in self.log_records:
            if not errors_only or level == "error":
                self._insert_log_record(timestamp, message, level)

    def clear_log(self) -> None:
        self.log_records.clear()
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def save_log(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Сохранить журнал",
            defaultextension=".txt",
            filetypes=[("Текстовый журнал", "*.txt"), ("Все файлы", "*.*")],
            initialfile=f"cc1101-log-{datetime.now():%Y%m%d-%H%M}.txt",
        )
        if not path:
            return
        try:
            content = "".join(
                f"{timestamp}  {message}\n"
                for timestamp, message, _level in self.log_records
            )
            Path(path).write_text(content, encoding="utf-8-sig")
        except OSError as error:
            messagebox.showerror("Сохранение журнала", str(error), parent=self.root)
            return
        self._log(f"Журнал сохранён: {path}", "success")

    def _set_busy(self, text: str | None = None, percent: int | None = None) -> None:
        if text is None:
            if self.busy_active:
                self.busy_progress.stop()
            self.busy_active = False
            self.busy_progress.configure(mode="indeterminate", value=0)
            self.busy_progress.pack_forget()
            self.busy_var.set("Готово к работе")
            return
        self.busy_var.set(text)
        if not self.busy_progress.winfo_manager():
            self.busy_progress.pack(side="right", fill="x", expand=True, padx=(12, 0))
        if percent is None:
            self.busy_progress.stop()
            self.busy_progress.configure(mode="indeterminate")
            self.busy_progress.start(12)
        else:
            if self.busy_active:
                self.busy_progress.stop()
            self.busy_progress.configure(mode="determinate", maximum=100, value=max(0, min(100, percent)))
        self.busy_active = True

    def _set_database_dirty(self, dirty: bool) -> None:
        self.database_dirty = dirty
        if dirty:
            self.write_database_button.configure(
                text=tr("Есть изменения — записать в ESP32"),
                style="Database.Dirty.TButton",
            )
        else:
            self.write_database_button.configure(
                text=tr("Записать текущие пульты в ESP32"),
                style="Database.Clean.TButton",
            )

    def _update_transport_badges(self, status: dict[str, str] | None) -> None:
        if not status:
            self.usb_badge_var.set("USB: нет данных")
            self.wifi_badge_var.set("Wi-Fi: нет данных")
            self.ap_badge_var.set("AP: нет данных")
            self.modbus_badge_var.set("Modbus: нет данных")
            for label in self.transport_badges.values():
                label.configure(style="Badge.Error.TLabel")
            return

        modbus_only = status.get("WORKMODE") == "MODBUS_ONLY"
        usb_ok = status.get("USB_APP") == "CONNECTED"
        tcp_ok = status.get("TCP_APP") == "CONNECTED"
        station_ok = status.get("STA") == "CONNECTED"
        ap_on = status.get("AP") == "ON"
        try:
            ap_clients = int(status.get("APCLIENTS", status.get("AP_CLIENTS", "0")) or 0)
        except ValueError:
            ap_clients = 0
        ip = status.get("IP", "-")
        rssi = status.get("RSSI", "0")

        self.usb_badge_var.set("USB: подключён" if usb_ok else "USB: отключён")
        self.transport_badges["usb"].configure(style="Badge.Ok.TLabel" if usb_ok else "Badge.Off.TLabel")

        if modbus_only:
            self.wifi_badge_var.set("Wi-Fi: выключен · только Modbus")
            wifi_style = "Badge.Off.TLabel"
        elif tcp_ok:
            self.wifi_badge_var.set(f"Wi-Fi: приложение подключено · {ip}")
            wifi_style = "Badge.Ok.TLabel"
        elif station_ok:
            self.wifi_badge_var.set(f"Wi-Fi: роутер · {ip} · {rssi} dBm")
            wifi_style = "Badge.Warn.TLabel"
        else:
            self.wifi_badge_var.set("Wi-Fi: отключён")
            wifi_style = "Badge.Off.TLabel"
        self.transport_badges["wifi"].configure(style=wifi_style)

        if ap_on:
            self.ap_badge_var.set(f"AP: включена · клиентов {ap_clients}")
            ap_style = "Badge.Ok.TLabel" if ap_clients else "Badge.Warn.TLabel"
        else:
            self.ap_badge_var.set("AP: выключена")
            ap_style = "Badge.Off.TLabel"
        self.transport_badges["ap"].configure(style=ap_style)

        self.modbus_badge_var.set("Modbus: готов · 9600 8N1")
        self.transport_badges["modbus"].configure(style="Badge.Ok.TLabel")

    def _set_connection_color(self, state: str) -> None:
        styles = {
            "ok": "Connection.Ok.TLabel",
            "warn": "Connection.Warn.TLabel",
            "error": "Connection.Error.TLabel",
        }
        self.connection_label.configure(style=styles.get(state, "Connection.Warn.TLabel"))

    def _set_event_color(self, learning: bool) -> None:
        self.event_label.configure(style="Event.Learning.TLabel" if learning else "Event.Neutral.TLabel")

    def _flash_signal(self) -> None:
        self.signal_label.configure(style="Signal.Rx.TLabel")
        self.root.after(600, lambda: self.signal_label.configure(style="Signal.Neutral.TLabel"))

    def _flash_command_success(self, key: str) -> None:
        label = self.command_labels.get(key)
        if not label:
            return
        self.command_vars[key].set("✓ Записано")
        label.configure(style="Command.Success.TLabel")
        self.root.after(1200, self._refresh_profiles)

    def _set_stream_indicator(self, enabled: bool) -> None:
        if enabled and self.learning_target:
            elapsed = time.monotonic() - self.learning_started_at
            remaining = max(0, int(LEARNING_TIMEOUT_SECONDS - elapsed + 0.999))
            self.stream_var.set(
                f"● STREAM ON · ждём пульт · осталось {remaining} с · "
                f"отклонено {self.learning_rejection_count}"
            )
            self.stream_label.configure(style="Stream.On.TLabel")
            self.cancel_learning_button.configure(state="normal")
        else:
            self.stream_var.set("● STREAM OFF · приём обучения выключен")
            self.stream_label.configure(style="Stream.Off.TLabel")
            self.cancel_learning_button.configure(state="disabled")

    def _set_send_button_state(self, key: str, state: str) -> None:
        button = self.send_buttons.get(key)
        if not button:
            return
        if state == "tx":
            button.configure(style="Command.Tx.TButton", state="disabled", cursor="watch")
        elif state == "success":
            button.configure(style="Command.Success.TButton", state="normal", cursor="")
            self.root.after(350, lambda name=key: self._set_send_button_state(name, "normal"))
        else:
            button.configure(style="Command.TButton", state="normal", cursor="")

    def _restore_send_buttons(self) -> None:
        for key in self.send_buttons:
            self._set_send_button_state(key, "normal")

    def _apply_workmode_ui(self, modbus_only: bool) -> None:
        state = "disabled" if modbus_only else "normal"
        for button in self.send_buttons.values():
            button.configure(state=state)
        for button in self.learn_buttons.values():
            button.configure(state=state)
        self.write_database_button.configure(state=state)
        self.read_database_button.configure(state=state)
        self.ota_button.configure(state=state)
        self.save_wifi_button.configure(state=state)
        self.modbus_only_button.configure(state="disabled" if modbus_only else "normal")

    def _editing_blocked(self) -> bool:
        if not (
            self.transferring_database
            or self.ota_in_progress
            or self.sending
            or self.learning_target
            or self.reconnecting
            or not self.connected
        ):
            return False
        messagebox.showinfo(
            "Операция занята",
            "Сначала дождитесь завершения текущей передачи, обучения, операции с базой или OTA.",
            parent=self.root,
        )
        return True

    def _refresh_profiles(self) -> None:
        self.profile_ids = list(self.radio.profiles)
        names = [str(self.radio.profiles[profile_id]["name"]) for profile_id in self.profile_ids]
        self.profile_combo["values"] = names
        if self.radio.active_profile_id not in self.profile_ids:
            self.radio.active_profile_id = self.profile_ids[0]
        index = self.profile_ids.index(self.radio.active_profile_id)
        self.profile_combo.current(index)
        identity = self.radio.protocol_identity()
        self.identity_var.set(
            f"ID пульта: {identity[0]:07X} · канал {identity[1]}"
            if identity else "ID пульта: пока не распознан"
        )
        for key in COMMAND_KEYS:
            values = self.radio.commands.get(key, [])
            decoded = self.radio.decoded_command(key)
            if self.learning_target == key:
                self.command_vars[key].set("Ожидание пульта…")
                style = "Command.Learning.TLabel"
            elif decoded:
                self.command_vars[key].set(f"Готово · код 0x{decoded[2]:02X}")
                style = "Command.Ready.TLabel"
            elif values:
                self.command_vars[key].set(f"Готово · {len(values)} имп.")
                style = "Command.Ready.TLabel"
            else:
                self.command_vars[key].set("Не настроено")
                style = "Command.Empty.TLabel"
            self.command_labels[key].configure(style=style)

    def _select_profile(self, _event=None) -> None:
        if (
            self.transferring_database
            or self.ota_in_progress
            or self.sending
            or self.reconnecting
            or not self.connected
        ):
            messagebox.showinfo("Операция занята", "Сначала завершите текущую операцию.", parent=self.root)
            self._refresh_profiles()
            return
        self._cancel_learning()
        index = self.profile_combo.current()
        if 0 <= index < len(self.profile_ids):
            self.radio.select_profile(self.profile_ids[index])
            self.learning_target = None
            self._refresh_profiles()
            self.event_var.set(f"Выбран пульт «{self.profile_combo.get()}».")

    def _new_name(self, title: str) -> str | None:
        if len(self.radio.profiles) >= MAX_DEVICE_PROFILES:
            messagebox.showwarning("Лимит", f"Можно создать не более {MAX_DEVICE_PROFILES} пультов.")
            return None
        return simpledialog.askstring(title, "Название шторы или помещения:", parent=self.root)

    def new_virtual(self) -> None:
        if self._editing_blocked():
            return
        self._cancel_learning()
        name = self._new_name("Новый виртуальный пульт")
        if not name:
            return
        channel = simpledialog.askinteger(
            "Канал", "Канал пульта (0–15):", initialvalue=1, minvalue=0, maxvalue=15, parent=self.root
        )
        if channel is None:
            return
        self.radio.create_virtual_profile(name, channel)
        self._refresh_profiles()
        self._set_database_dirty(True)
        self.event_var.set(f"Создан виртуальный пульт «{name}».")
        self._log(f"Создан виртуальный пульт: {name}, канал {channel}.")

    def new_learned(self) -> None:
        if self._editing_blocked():
            return
        self._cancel_learning()
        name = self._new_name("Пульт с объекта")
        if not name:
            return
        self.radio.create_profile(name)
        self._refresh_profiles()
        self._set_database_dirty(True)
        self.event_var.set(f"Создан пустой пульт «{name}». Запишите любую кнопку, лучше P2.")
        self._log(f"Создан профиль для обучения: {name}.")

    def rename_profile(self) -> None:
        if self._editing_blocked():
            return
        current = str(self.radio.profiles[self.radio.active_profile_id]["name"])
        name = simpledialog.askstring("Переименовать", "Новое название:", initialvalue=current, parent=self.root)
        if name and self.radio.rename_profile(self.radio.active_profile_id, name):
            self._refresh_profiles()
            self._set_database_dirty(True)

    def delete_profile(self) -> None:
        if self._editing_blocked():
            return
        if len(self.radio.profiles) <= 1:
            messagebox.showwarning("Удаление", "Должен остаться хотя бы один пульт.")
            return
        name = str(self.radio.profiles[self.radio.active_profile_id]["name"])
        if messagebox.askyesno("Удалить пульт?", f"Удалить «{name}» и все его команды?", parent=self.root):
            self.radio.delete_profile(self.radio.active_profile_id)
            self._refresh_profiles()
            self._set_database_dirty(True)
            self._log(f"Удалён пульт: {name}.")

    def learn(self, key: str) -> None:
        if (
            self.transferring_database
            or self.ota_in_progress
            or self.sending
            or self.network_operation
            or self.reconnecting
            or not self.connected
        ):
            messagebox.showinfo("Операция занята", "Сначала завершите текущую операцию.", parent=self.root)
            return
        if self.learning_target:
            if self.learning_target == key:
                self._cancel_learning("Запись команды отменена пользователем.")
            else:
                messagebox.showinfo("Обучение", "Сначала завершите или отмените текущую запись команды.")
            return
        if key in self.radio.commands and not messagebox.askyesno(
            "Заменить команду?", f"Заменить сохранённую команду «{COMMAND_NAMES[key]}»?", parent=self.root
        ):
            return
        with self.radio.last_lock:
            self.radio.learning_error = ""
            self.radio.pending_label = key
        self.learning_target = key
        self.learning_started_at = time.monotonic()
        self.learning_rejection_count = 0
        self._set_stream_indicator(True)
        self._set_event_color(True)
        self.event_var.set(f"Подготовка приёмника для «{COMMAND_NAMES[key]}»…")
        self._set_busy(f"Включение RF-приёма: {COMMAND_NAMES[key]}")
        self._refresh_profiles()
        try:
            stream_ready = self.radio.set_stream_enabled(True)
        except (serial.SerialException, OSError, ConnectionError) as error:
            stream_ready = False
            self.connected = False
            self._set_connection_offline(str(error))
        if not stream_ready:
            self.connected = False
            with self.radio.last_lock:
                self.radio.pending_label = None
                self.radio.learning_error = ""
            self.learning_target = None
            self.learning_started_at = 0.0
            self.learning_rejection_count = 0
            self._set_stream_indicator(False)
            self._set_event_color(False)
            self._set_busy()
            self._refresh_profiles()
            text = "ESP32 не подтвердила включение RF-приёма. Выполняется переподключение."
            self.event_var.set(text)
            self._log(text, "error")
            self._request_reconnect("нет подтверждения STREAM ON")
            return
        self.event_var.set(
            f"Ожидание «{COMMAND_NAMES[key]}»: коротко нажмите кнопку родного пульта. "
            "Если сигнал не распознан, обучение останется включённым."
        )
        self._set_busy(f"Обучение: {COMMAND_NAMES[key]}")
        self._set_stream_indicator(True)
        self._log(f"Обучение {key}: RF-приём подтверждён, ожидание пакета.", "rx")

    def _cancel_learning(self, message: str | None = None) -> None:
        if not self.learning_target:
            return
        with self.radio.last_lock:
            self.radio.pending_label = None
            self.radio.learning_error = ""
        self.learning_target = None
        self.learning_started_at = 0.0
        self.learning_rejection_count = 0
        try:
            self.radio.set_stream_enabled(False)
        except (serial.SerialException, OSError, ConnectionError):
            self.connected = False
        self._set_event_color(False)
        self._set_stream_indicator(False)
        self._set_busy()
        self._refresh_profiles()
        if message:
            self.event_var.set(message)
            self._log(message)

    def send(self, key: str) -> None:
        if (
            self.sending
            or self.transferring_database
            or self.ota_in_progress
            or self.learning_target
            or self.network_operation
            or self.reconnecting
            or not self.connected
        ):
            if not self.sending:
                messagebox.showinfo("Операция занята", "Сначала завершите текущую операцию.", parent=self.root)
            return
        if key == "p2" and not messagebox.askyesno(
            "Передать P2?", "P2 может изменить привязку шторы. Передать команду?", parent=self.root
        ):
            return
        values = self.radio.build_named_protocol(key) or list(self.radio.commands.get(key, []))
        if not values:
            messagebox.showwarning("Нет команды", "Сначала создайте виртуальный пульт или запишите команду.")
            return
        self.sending = True
        self._set_send_button_state(key, "tx")
        self.event_var.set(f"Передача «{COMMAND_NAMES[key]}»…")
        self._set_busy(f"Передача RF: {COMMAND_NAMES[key]}")
        self._log(f"Передача команды {key} начата.", "tx")
        threading.Thread(target=self._send_worker, args=(key, values), daemon=True).start()

    def _send_worker(self, key: str, values: list[int]) -> None:
        try:
            ok = self.radio.send(values)
            self.events.put(("send", (key, ok, "")))
        except Exception as error:
            # The UI thread always receives a completion event and therefore
            # cannot remain stuck forever with self.sending == True.
            self.events.put(("send", (key, False, str(error))))

    @staticmethod
    def _network_status_text(status: dict[str, str]) -> str:
        if not status:
            return "ESP32 не вернула состояние Wi-Fi"
        if status.get("WORKMODE") == "MODBUS_ONLY":
            return "Режим: только Modbus RTU · радио Wi-Fi выключено до перезагрузки"
        ap_state = status.get("AP", "?")
        ap_clients = status.get("APCLIENTS", status.get("AP_CLIENTS", "0"))
        sta_state = status.get("STA", "?")
        sta_ssid = status.get("SSID", "")
        sta_ip = status.get("IP", "-")
        parts = [f"режим настройки · точка ESP32: {ap_state}, клиентов: {ap_clients}"]
        if sta_ssid:
            parts.append(f"роутер: {sta_state} ({sta_ssid}), IP: {sta_ip}")
        else:
            parts.append(f"роутер: {sta_state}, IP: {sta_ip}")
        idle_left = status.get("IDLE_LEFT", "")
        if idle_left.isdigit() and int(idle_left) > 0:
            minutes, seconds = divmod(int(idle_left), 60)
            parts.append(f"автовыключение Wi-Fi без действий через {minutes:02d}:{seconds:02d}")
        return " · ".join(parts)

    def _connection_status_text(self, status: dict[str, str]) -> tuple[str, str]:
        request = status.get("REQUEST", "")
        if request == "USB":
            channel = "USB-кабель"
        elif request == "WIFI":
            endpoint = self.port.lower()
            channel = (
                "Wi-Fi через собственную точку ESP32"
                if "192.168.4.1" in endpoint
                else "Wi-Fi через локальный роутер/модем"
            )
        else:
            channel = endpoint_label(self.port)
        usb = "есть" if status.get("USB_APP") == "CONNECTED" else "нет"
        wifi = "есть" if status.get("TCP_APP") == "CONNECTED" else "нет"
        router = status.get("STA", "?")
        ip = status.get("IP", "0.0.0.0")
        mode_suffix = " · режим только Modbus" if status.get("WORKMODE") == "MODBUS_ONLY" else ""
        title = f"ESP32: ПОДКЛЮЧЕНА · текущий канал: {channel}{mode_suffix}"
        detail = f"Внутри ESP32: USB-приложение — {usb}; Wi-Fi-приложение — {wifi}; роутер — {router}; IP — {ip}"
        return title, detail

    def _set_connection_offline(self, reason: str = "нет ответа") -> None:
        self.connection_var.set("ESP32: НЕ ПОДКЛЮЧЕНА")
        self.connection_detail_var.set(f"Последняя проверка: {reason}")
        self._set_connection_color("error")
        self._update_transport_badges(None)

    def _heartbeat_tick(self) -> None:
        if self.closing:
            return
        if self.learning_target:
            self._set_stream_indicator(True)
        if self.learning_target and time.monotonic() - self.learning_started_at >= LEARNING_TIMEOUT_SECONDS:
            self._cancel_learning(
                f"Запись команды отменена: за {LEARNING_TIMEOUT_SECONDS} секунд подходящий сигнал не получен."
            )
        if self.radio.stop_event.is_set():
            self.connected = False
            self.network_operation = False
            self.sending = False
            if self.intentional_modbus_only:
                self._set_connection_offline("Wi-Fi выключен; ожидается Reset или повторная подача питания ESP32")
            else:
                self._set_connection_offline("соединение закрыто; ожидается ESP32")
            if not self.transferring_database and not self.ota_in_progress:
                self._request_reconnect("соединение потеряно")
        if (
            self.connected
            and not self.transferring_database
            and not self.network_operation
            and not self.sending
            and not self.learning_target
            and not self.ota_in_progress
        ):
            self.refresh_network_status()
        elif not self.connected and not self.transferring_database and not self.ota_in_progress:
            self._request_reconnect("ожидание ESP32")
        self.root.after(3000, self._heartbeat_tick)

    def configure_wifi(self) -> None:
        if (
            self.network_operation
            or self.transferring_database
            or self.sending
            or self.learning_target
            or self.ota_in_progress
            or self.reconnecting
            or not self.connected
        ):
            if self.sending or self.learning_target:
                messagebox.showinfo("Операция занята", "Сначала завершите передачу или обучение.", parent=self.root)
            return
        ssid = self.wifi_ssid_var.get()
        password = self.wifi_password_var.get()
        try:
            ssid_length = len(ssid.encode("utf-8"))
            password_length = len(password.encode("utf-8"))
            if not 1 <= ssid_length <= 32:
                raise ValueError("SSID должен занимать от 1 до 32 байт")
            if password and not 8 <= password_length <= 63:
                raise ValueError("Пароль должен занимать 8–63 байта")
        except ValueError as error:
            messagebox.showerror("Wi-Fi ESP32", str(error), parent=self.root)
            return
        if not messagebox.askyesno(
            "Сохранить сеть в ESP32?",
            f"ESP32 сохранит сеть «{ssid}» и сразу попробует подключиться.\n\n"
            "Пароль не показывается и не записывается в журнал программы.",
            parent=self.root,
        ):
            return
        self.network_operation = True
        self.event_var.set(f"Передаю настройки сети «{ssid}» в ESP32…")
        self._set_busy("Сохранение настроек Wi-Fi…")
        threading.Thread(target=self._configure_wifi_worker, args=(ssid, password), daemon=True).start()

    def scan_wifi_networks(self) -> None:
        if self.closing or self.wifi_scan_active:
            return
        self.wifi_scan_active = True
        self.wifi_scan_button.configure(state="disabled", text=tr("Поиск…"))
        self.event_var.set("Компьютер ищет доступные точки Wi-Fi…")
        self._set_busy("Поиск Wi-Fi сетей компьютером…")
        threading.Thread(target=self._wifi_scan_worker, name="wifi-network-scan", daemon=True).start()

    def _wifi_scan_worker(self) -> None:
        networks = available_windows_ssids()
        self.events.put(("wifi_scan", networks))

    def enter_modbus_only_mode(self) -> None:
        if (
            self.network_operation or self.transferring_database or self.sending
            or self.learning_target or self.ota_in_progress or self.reconnecting
            or not self.connected
        ):
            messagebox.showinfo("Операция занята", "Сначала завершите текущую операцию.", parent=self.root)
            return
        if not messagebox.askyesno(
            "Перейти в режим только Modbus?",
            "ESP32 полностью выключит радио Wi-Fi до следующего отключения питания "
            "или перезагрузки. CC1101 и Modbus RTU продолжат работать.\n\n"
            "Если программа подключена по Wi-Fi, соединение сразу закроется. Продолжить?",
            parent=self.root,
        ):
            return
        self.network_operation = True
        self.modbus_only_button.configure(state="disabled")
        self._set_busy("Переключение ESP32 в режим только Modbus…")
        threading.Thread(target=self._modbus_only_worker, daemon=True).start()

    def _modbus_only_worker(self) -> None:
        try:
            ok = self.radio.enter_modbus_only()
            self.events.put(("modbus_only_done", (ok, "" if ok else "ESP32 не подтвердила новый режим")))
        except (serial.SerialException, OSError, ConnectionError) as error:
            self.events.put(("modbus_only_done", (False, str(error))))

    def _configure_wifi_worker(self, ssid: str, password: str) -> None:
        try:
            ok, status = self.radio.configure_wifi(ssid, password)
            self.events.put(("wifi_config", (ok, status, "")))
        except Exception as error:
            self.events.put(("wifi_config", (False, {}, str(error))))

    def refresh_network_status(self) -> None:
        if (
            self.network_operation
            or self.transferring_database
            or self.sending
            or self.learning_target
            or self.ota_in_progress
            or not self.connected
        ):
            return
        self.network_operation = True
        threading.Thread(target=self._network_status_worker, daemon=True).start()

    def reconnect_now(self) -> None:
        if self.closing or self.reconnecting or self.transferring_database or self.ota_in_progress:
            return
        self.intentional_modbus_only = False
        self.next_reconnect_at = 0.0
        self.connected = False
        self.network_operation = False
        self._apply_workmode_ui(False)
        self._request_reconnect("ручное переподключение")

    def _network_status_worker(self) -> None:
        try:
            status = self.radio.request_network_status()
            self.events.put(("network_status", (status, "")))
        except Exception as error:
            self.events.put(("network_status", ({}, str(error))))

    def export_bundle(self) -> None:
        try:
            payload = build_device_bundle(
                self.radio.profiles,
                self.radio.active_profile_id,
                self.radio.protocol_identity,
                self.radio.tx_frequency_hz,
            )
        except ValueError as error:
            messagebox.showerror("Экспорт", str(error), parent=self.root)
            return
        path = filedialog.asksaveasfilename(
            title="Выгрузить виртуальные пульты",
            defaultextension=".json",
            filetypes=[("Текстовый файл пультов", "*.json"), ("Все файлы", "*.*")],
            initialfile=f"virtual-remotes-{datetime.now():%Y%m%d-%H%M}.json",
        )
        if not path:
            return
        save_device_bundle(Path(path), payload)
        self.event_var.set(f"Выгружено пультов: {len(self.radio.profiles)}.")
        self._log(f"Пульты выгружены: {path}")
        messagebox.showinfo(
            "Файл готов",
            f"Сохранено пультов: {len(self.radio.profiles)}\n\n{path}\n\n"
            "Это резервная копия. Для записи пультов в контроллер нажмите "
            "«Записать текущие пульты в ESP32».",
            parent=self.root,
        )

    def _create_automatic_backup(self) -> Path:
        backup_dir = Path("backups")
        backup_dir.mkdir(parents=True, exist_ok=True)
        path = backup_dir / f"virtual-remotes-before-write-{datetime.now():%Y%m%d-%H%M%S}.json"
        save_device_bundle(path, self._current_payload())
        return path.resolve()

    def import_bundle(self) -> None:
        if self._editing_blocked():
            return
        path = filedialog.askopenfilename(
            title="Загрузить виртуальные пульты",
            filetypes=[("Файлы пультов", "*.json *.txt"), ("Все файлы", "*.*")],
        )
        if not path:
            return
        if not messagebox.askyesno(
            "Заменить локальные пульты?", "Импорт заменит текущий список пультов в Python-программе.", parent=self.root
        ):
            return
        try:
            profiles, active_id, frequency = load_device_bundle(Path(path))
        except (OSError, ValueError) as error:
            messagebox.showerror("Импорт", f"Не удалось загрузить файл:\n{error}", parent=self.root)
            return
        self.radio.profiles = profiles
        self.radio.active_profile_id = active_id
        self.radio.tx_frequency_hz = frequency
        self.radio.save_commands()
        self._refresh_profiles()
        self._set_database_dirty(True)
        self.event_var.set(f"Импортировано пультов: {len(profiles)}.")
        self._log(f"Импортирован файл: {path}")

    def _current_payload(self) -> dict:
        return build_device_bundle(
            self.radio.profiles,
            self.radio.active_profile_id,
            self.radio.protocol_identity,
            self.radio.tx_frequency_hz,
        )

    def _modbus_rows(self) -> list[dict]:
        payload = self._current_payload()
        rows = modbus_table(payload)
        profiles = list(payload.get("profiles", []))
        for index, row in enumerate(rows):
            item = profiles[index] if index < len(profiles) else {}
            info = item.get("commands_info", {})
            stored = [bool(info.get(key, {}).get("stored")) for key in COMMAND_KEYS]
            marks = [
                f"{title} {'✓' if ready else '—'}"
                for title, ready in zip(("UP", "STOP", "DOWN", "P2"), stored)
            ]
            count = sum(stored)
            if count == len(COMMAND_KEYS):
                state = "Готов"
            elif count:
                state = f"Частично {count}/4"
            else:
                state = "Не настроен"
            row["commands"] = " · ".join(marks)
            row["status"] = state
            row["free"] = not str(item.get("desktop_id", "")).strip() and count == 0
        return rows

    def show_modbus_table(self) -> None:
        try:
            rows = self._modbus_rows()
        except ValueError as error:
            messagebox.showerror("Modbus", str(error), parent=self.root)
            return
        window = tk.Toplevel(self.root)
        window.title("Таблица Modbus RTU — RS-485")
        window_width = 1120
        window_height = 410
        self.root.update_idletasks()
        window_x = max(0, self.root.winfo_x() + (self.root.winfo_width() - window_width) // 2)
        window_y = max(0, self.root.winfo_y() + (self.root.winfo_height() - window_height) // 2)
        window.geometry(f"{window_width}x{window_height}+{window_x}+{window_y}")
        window.minsize(980, 360)
        window.transient(self.root)
        frame = ttk.Frame(window, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text=(
                "Modbus RTU: Slave ID 1 · 9600 бод · 8N1 · ESP32 RX GPIO32 · TX GPIO33. "
                "Coil записывается импульсом ON; Holding принимает 1=Вверх, 2=Стоп, 3=Вниз, 4=P2."
            ),
            wraplength=850,
        ).pack(anchor="w", pady=(0, 8))
        columns = ("remote", "name", "up", "stop", "down", "p2", "holding", "commands", "status")
        tree_frame = ttk.Frame(frame)
        tree_frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(tree_frame, columns=columns, show="headings", height=10)
        headings = {
            "remote": "Пульт",
            "name": "Штора / помещение",
            "up": "Coil Вверх",
            "stop": "Coil Стоп",
            "down": "Coil Вниз",
            "p2": "Coil P2",
            "holding": "Holding команда",
            "commands": "Записанные команды",
            "status": "Статус",
        }
        for key in columns:
            tree.heading(key, text=tr(headings[key]))
            widths = {"name": 190, "commands": 250, "status": 100}
            tree.column(key, width=widths.get(key, 70), anchor="center")
        tree.tag_configure("free", foreground="#9aa3b8")
        tree.tag_configure("ready", background="#f0faf3")
        for row in rows:
            tree.insert(
                "", "end",
                values=(
                    row["remote"], row["name"], row["coil_up"], row["coil_stop"],
                    row["coil_down"], row["coil_p2"], row["holding"],
                    tr(row["commands"]), tr(row["status"]),
                ),
                tags=("free",) if row["free"] else (("ready",) if row["status"] == "Готов" else ()),
            )
        tree_scrollbar = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=tree_scrollbar.set)
        tree_scrollbar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        tree.bind("<Double-1>", lambda event: self._select_modbus_remote(tree, event))
        ttk.Button(
            frame, text="Экспортировать таблицу CSV…",
            command=lambda: self.export_modbus_table(rows),
        ).pack(anchor="e", pady=(8, 0))
        self._translate_widget_tree(window)

    def _select_modbus_remote(self, tree: ttk.Treeview, event: tk.Event) -> None:
        item_id = tree.identify_row(event.y)
        if not item_id:
            return
        values = tree.item(item_id, "values")
        if not values:
            return
        try:
            index = int(values[0]) - 1
        except (TypeError, ValueError):
            return
        if not (0 <= index < len(self.profile_ids)):
            self.event_var.set(f"Слот {index + 1} пока свободен.")
            return
        profile_id = self.profile_ids[index]
        if self.radio.select_profile(profile_id):
            self._refresh_profiles()
            self.event_var.set(f"Выбран пульт {index + 1}: {self.radio.profiles[profile_id]['name']}")
            self._log(f"Пульт {index + 1} выбран из таблицы Modbus.")

    def export_modbus_table(self, rows: list[dict] | None = None) -> None:
        try:
            rows = rows or self._modbus_rows()
        except ValueError as error:
            messagebox.showerror("Modbus", str(error), parent=self.root)
            return
        path = filedialog.asksaveasfilename(
            title="Экспортировать таблицу Modbus",
            defaultextension=".csv",
            filetypes=[("Таблица CSV", "*.csv"), ("Все файлы", "*.*")],
            initialfile=f"modbus-map-{datetime.now():%Y%m%d-%H%M}.csv",
        )
        if not path:
            return
        with Path(path).open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream, delimiter=";")
            writer.writerow(
                [
                    tr("Пульт"), tr("Название"), tr("Coil Вверх"), tr("Coil Стоп"), tr("Coil Вниз"),
                    "Coil P2", tr("Holding команда"), tr("Записанные команды"), tr("Статус"),
                ]
            )
            for row in rows:
                writer.writerow(
                    [
                        row["remote"], row["name"], row["coil_up"], row["coil_stop"],
                        row["coil_down"], row["coil_p2"], row["holding"],
                        row["commands"], row["status"],
                    ]
                )
        self._log(f"Таблица Modbus экспортирована: {path}")

    def write_database_to_esp32(self) -> None:
        if (
            self.transferring_database
            or self.ota_in_progress
            or self.sending
            or self.learning_target
            or self.network_operation
            or self.reconnecting
            or not self.connected
        ):
            messagebox.showinfo("Операция занята", "Сначала завершите текущую операцию.", parent=self.root)
            return
        try:
            blob = build_remote_database(self.radio.profiles)
        except ValueError as error:
            messagebox.showerror("База ESP32", str(error), parent=self.root)
            return
        configured = sum(
            1 for profile in self.radio.profiles.values()
            if any(profile.get("commands", {}).get(key) for key in COMMAND_KEYS)
        )
        if configured == 0:
            messagebox.showwarning("База ESP32", "Нет ни одного пульта с командами.", parent=self.root)
            return
        if not messagebox.askyesno(
            "Записать базу в ESP32?",
            f"Через выбранное соединение будут записаны данные {configured} пульт(а/ов).\n\n"
            "Прошивка не меняется. Данные используются Modbus RTU независимо от USB и Wi-Fi.",
            parent=self.root,
        ):
            return
        try:
            backup_path = self._create_automatic_backup()
        except (OSError, ValueError) as error:
            messagebox.showerror(
                "Резервная копия",
                f"Запись в ESP32 отменена: не удалось создать резервную копию.\n\n{error}",
                parent=self.root,
            )
            return
        self._log(f"Автоматическая резервная копия создана: {backup_path}", "success")
        self._start_database_transfer("write", blob)

    def read_database_from_esp32(self) -> None:
        if (
            self.transferring_database
            or self.ota_in_progress
            or self.sending
            or self.learning_target
            or self.network_operation
            or self.reconnecting
            or not self.connected
        ):
            messagebox.showinfo("Операция занята", "Сначала завершите текущую операцию.", parent=self.root)
            return
        if not messagebox.askyesno(
            "Прочитать базу ESP32?",
            "Пульты из ESP32 заменят текущий список в Python-программе.",
            parent=self.root,
        ):
            return
        self._start_database_transfer("read", None)

    def update_firmware_ota(self) -> None:
        if (
            self.ota_in_progress
            or self.transferring_database
            or self.sending
            or self.learning_target
            or self.reconnecting
            or not self.connected
        ):
            if self.sending or self.learning_target:
                messagebox.showinfo("Операция занята", "Сначала завершите передачу или обучение.", parent=self.root)
            return
        if not self.port.lower().startswith("tcp://"):
            messagebox.showwarning(
                "OTA по Wi-Fi",
                "Сейчас программа подключена через USB. Перезапустите её и выберите адрес "
                "tcp://esp32-blinds.local:3333 либо tcp://192.168.4.1:3333.",
                parent=self.root,
            )
            return
        path = filedialog.askopenfilename(
            title="Выберите firmware.bin для ESP32",
            filetypes=[("Прошивка ESP32", "*.bin"), ("Все файлы", "*.*")],
            initialfile="firmware.bin",
        )
        if not path:
            return
        if not messagebox.askyesno(
            "Обновить ESP32 по Wi-Fi?",
            "Будет обновлена только программа ESP32. База виртуальных пультов останется на месте.\n\n"
            "Не отключайте питание до сообщения об успешном завершении. Продолжить?",
            parent=self.root,
        ):
            return
        self.ota_in_progress = True
        self.ota_button.configure(state="disabled")
        self.event_var.set("Подготовка OTA-обновления…")
        self._set_busy("OTA: подготовка…", 0)
        self._log(f"OTA: выбран файл {path}")
        if self.connected:
            self._cancel_learning()
            self.radio.set_stream_enabled(False)
            self.radio.close()
            self.connected = False
        threading.Thread(target=self._ota_worker, args=(path,), daemon=True).start()

    def _ota_worker(self, path: str) -> None:
        try:
            length, digest = perform_ota(
                self.port,
                path,
                lambda percent: self.events.put(("ota_progress", percent)),
            )
            self.events.put(("ota_done", (True, length, digest, "")))
        except Exception as error:
            self.events.put(("ota_done", (False, 0, "", str(error))))

    def _start_database_transfer(self, action: str, blob: bytes | None) -> None:
        self.transferring_database = True
        self.write_database_button.configure(state="disabled")
        self.read_database_button.configure(state="disabled")
        self.event_var.set(f"Передача базы пультов через {endpoint_label(self.port)}…")
        self._set_busy("Запись базы в ESP32…" if action == "write" else "Чтение базы из ESP32…")
        self._log(f"Начата операция с базой ESP32: {action}.")
        threading.Thread(
            target=self._database_worker, args=(action, blob), daemon=True
        ).start()

    @staticmethod
    def _wait_serial_line(connection, prefix: bytes, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            line = connection.readline().strip()
            if line.startswith(prefix):
                return line
        raise TimeoutError(f"ESP32 не ответила строкой {prefix.decode(errors='replace')}")

    @staticmethod
    def _read_exact(connection, length: int, timeout: float) -> bytes:
        data = bytearray()
        deadline = time.monotonic() + timeout
        while len(data) < length and time.monotonic() < deadline:
            chunk = connection.read(min(4096, length - len(data)))
            if chunk:
                data.extend(chunk)
        if len(data) != length:
            raise TimeoutError(f"Получено {len(data)} из {length} байт")
        return bytes(data)

    def _database_worker(self, action: str, blob: bytes | None) -> None:
        try:
            if self.connected:
                self.radio.close()
                self.connected = False
            time.sleep(0.3)
            with open_transport(self.port, 115200, timeout=0.25, write_timeout=5) as connection:
                time.sleep(1.5 if self.port.upper().startswith("COM") else 0.2)
                connection.reset_input_buffer()
                if action == "write":
                    assert blob is not None
                    crc = zlib.crc32(blob) & 0xFFFFFFFF
                    connection.write(f"@DBPUT,{len(blob)},{crc:08X}\n".encode("ascii"))
                    connection.flush()
                    self._wait_serial_line(connection, b"@DBREADY,", 5)
                    for offset in range(0, len(blob), 256):
                        connection.write(blob[offset:offset + 256])
                        time.sleep(0.003)
                    connection.flush()
                    result = self._wait_serial_line(connection, b"@DBDONE,", 130)
                    fields = result.decode("ascii").split(",")
                    if len(fields) < 2 or fields[1] != "1":
                        raise RuntimeError(result.decode("ascii", errors="replace"))
                    returned_blob = None
                else:
                    connection.write(b"@DBGET\n")
                    connection.flush()
                    header = self._wait_serial_line(connection, b"@DBDATA,", 5)
                    fields = header.decode("ascii").split(",")
                    length = int(fields[1])
                    expected_crc = int(fields[2], 16)
                    returned_blob = self._read_exact(connection, length, 130)
                    if (zlib.crc32(returned_blob) & 0xFFFFFFFF) != expected_crc:
                        raise ValueError("CRC полученной базы не совпадает")
            self.events.put(("database_done", (action, True, returned_blob, "")))
        except Exception as error:
            self.events.put(("database_done", (action, False, None, str(error))))

    @staticmethod
    def _close_recorder_quietly(recorder: LiveRecorder) -> None:
        try:
            recorder.stop_event.set()
        except Exception:
            pass
        try:
            recorder.connection.close()
        except Exception:
            pass
        try:
            if recorder.reader.is_alive():
                recorder.reader.join(timeout=0.25)
        except Exception:
            pass

    def _request_reconnect(self, reason: str) -> None:
        if (
            self.closing
            or self.reconnecting
            or self.connected
            or time.monotonic() < self.next_reconnect_at
        ):
            return
        if self.learning_target:
            try:
                with self.radio.last_lock:
                    self.radio.pending_label = None
                    self.radio.learning_error = ""
            except Exception:
                pass
            self.learning_target = None
            self.learning_started_at = 0.0
            self._set_event_color(False)
            self._set_stream_indicator(False)
            self._log("Обучение отменено из-за потери связи с ESP32.", "error")
        self.sending = False
        self._restore_send_buttons()
        self.network_operation = False
        self.reconnecting = True
        self.reconnect_attempt += 1
        self._set_connection_color("warn")
        self.connection_var.set(f"ESP32: ПЕРЕПОДКЛЮЧЕНИЕ · попытка {self.reconnect_attempt}")
        self.connection_detail_var.set(f"{reason}; канал: {endpoint_label(self.port)}")
        self._set_busy(f"Переподключение к ESP32 · попытка {self.reconnect_attempt}")
        old_radio = self.radio
        threading.Thread(
            target=self._reconnect_worker,
            args=(old_radio,),
            name="esp32-reconnect",
            daemon=True,
        ).start()

    def _reconnect_worker(self, old_radio: LiveRecorder) -> None:
        self._close_recorder_quietly(old_radio)
        new_radio = None
        try:
            output = Path("captures") / datetime.now().strftime("virtual_%Y%m%d_%H%M%S")
            new_radio = LiveRecorder(self.port, 115200, output, True, False, False)
            new_radio.start()
            if self.closing:
                self._close_recorder_quietly(new_radio)
                return
            self.events.put(("reconnect_done", (True, new_radio, "")))
        except (RuntimeError, serial.SerialException, OSError, ConnectionError, ValueError) as error:
            if new_radio is not None:
                self._close_recorder_quietly(new_radio)
            if not self.closing:
                self.events.put(("reconnect_done", (False, None, str(error))))

    def _poll_once(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "reconnect_done":
                    ok, new_radio, error = payload
                    self.reconnecting = False
                    if ok and new_radio is not None:
                        self.radio = new_radio
                        self.connected = True
                        self.reconnect_attempt = 0
                        self.next_reconnect_at = 0.0
                        self.status_failure_count = 0
                        self.last_packet_sequence = -1
                        self.status_var.set(
                            f"Подключено: {endpoint_label(self.port)} · CC1101 + Modbus · 433,92 МГц"
                        )
                        self.connection_var.set("ESP32: ПОДКЛЮЧЕНА · проверка состояния…")
                        self.connection_detail_var.set(f"Соединение восстановлено через {endpoint_label(self.port)}")
                        self._set_connection_color("ok")
                        self._set_busy()
                        self._refresh_profiles()
                        self._log("Связь с ESP32 автоматически восстановлена.", "success")
                        if self.ota_last_success:
                            self.ota_last_success = False
                            self.event_var.set("ESP32 после OTA снова подключена и готова к работе.")
                            messagebox.showinfo(
                                "OTA завершено",
                                "ESP32 обновлена и снова подключена.",
                                parent=self.root,
                            )
                        else:
                            self.event_var.set("ESP32 снова подключена и готова к работе.")
                        self.root.after(350, self.refresh_network_status)
                    else:
                        delay = RECONNECT_INTERVAL_SECONDS if self.reconnect_attempt < 10 else 6.0
                        self.next_reconnect_at = time.monotonic() + delay
                        self._set_connection_offline(
                            f"ESP32 пока недоступна; следующая попытка через {int(delay)} с"
                        )
                        self._set_busy()
                        self.event_var.set("Ожидание появления ESP32…")
                        if self.reconnect_attempt == 1 or self.reconnect_attempt % 5 == 0:
                            self._log(
                                f"Переподключение к ESP32, попытка {self.reconnect_attempt}: {error}",
                                "error",
                            )
                elif kind == "send":
                    key, ok, error = payload
                    self.sending = False
                    self._set_busy()
                    self._set_send_button_state(key, "success" if ok else "normal")
                    text = (
                        f"Команда «{COMMAND_NAMES[key]}» успешно передана."
                        if ok else f"Ошибка передачи «{COMMAND_NAMES[key]}»{': ' + error if error else '.'}"
                    )
                    self.event_var.set(text)
                    self._log(text, "tx" if ok else "error")
                elif kind == "network_status":
                    status, error = payload
                    self.network_operation = False
                    text = self._network_status_text(status)
                    self.network_var.set(text)
                    if status:
                        reported_modbus_only = status.get("WORKMODE") == "MODBUS_ONLY"
                        if self.intentional_modbus_only and not reported_modbus_only:
                            self.intentional_modbus_only = False
                            self._apply_workmode_ui(False)
                            self._log("ESP32 перезагружена; снова доступно 60-секундное окно настройки.", "success")
                        elif reported_modbus_only:
                            self.intentional_modbus_only = True
                            self._apply_workmode_ui(True)
                        self.status_failure_count = 0
                        title, detail = self._connection_status_text(status)
                        self.connection_var.set(title)
                        self.connection_detail_var.set(detail)
                        self._set_connection_color("ok")
                        self._update_transport_badges(status)
                        self.last_connection_ok = time.monotonic()
                    else:
                        self.status_failure_count += 1
                        self._set_connection_offline(error or "ESP32 не ответила")
                        if self.status_failure_count >= 1:
                            self.connected = False
                            self._request_reconnect(error or "ESP32 не отвечает на проверку состояния")
                    if error:
                        self._log(f"Не удалось получить состояние Wi-Fi: {error}")
                elif kind == "wifi_scan":
                    networks = list(payload)
                    self.wifi_scan_active = False
                    self.wifi_scan_button.configure(state="normal", text=tr("Найти сети"))
                    self._set_busy()
                    self.wifi_ssid_combo.configure(values=networks)
                    if networks:
                        if self.wifi_ssid_var.get() not in networks:
                            self.wifi_ssid_var.set(networks[0])
                        text = f"Найдено Wi-Fi сетей: {len(networks)}. Выберите SSID и введите пароль."
                        self.event_var.set(text)
                        self._log(text, "success")
                        self._show_wifi_network_picker(networks)
                    else:
                        text = "Компьютер не нашёл доступных Wi-Fi сетей. SSID можно ввести вручную."
                        self.event_var.set(text)
                        self._log(text, "error")
                elif kind == "wifi_config":
                    ok, status, error = payload
                    self.network_operation = False
                    self._set_busy()
                    self.network_var.set(self._network_status_text(status))
                    if status:
                        title, detail = self._connection_status_text(status)
                        self.connection_var.set(title)
                        self.connection_detail_var.set(detail)
                        self._set_connection_color("ok")
                        self._update_transport_badges(status)
                    if ok:
                        ssid = self.wifi_ssid_var.get()
                        self.wifi_password_var.set("")
                        text = f"Сеть «{ssid}» сохранена. ESP32 подключается к роутеру."
                        self.event_var.set(text)
                        self._log(text, "success")
                        messagebox.showinfo("Wi-Fi ESP32", text, parent=self.root)
                        self.root.after(2500, self.refresh_network_status)
                    else:
                        text = f"Настройки Wi-Fi не сохранены: {error or 'нет подтверждения ESP32'}"
                        self.event_var.set(text)
                        self._log(text, "error")
                        messagebox.showerror("Wi-Fi ESP32", text, parent=self.root)
                elif kind == "modbus_only_done":
                    ok, error = payload
                    self.network_operation = False
                    self._set_busy()
                    if ok:
                        self.intentional_modbus_only = True
                        self._apply_workmode_ui(True)
                        self.network_var.set(
                            "Режим: только Modbus RTU · радио Wi-Fi выключено до перезагрузки"
                        )
                        self.wifi_badge_var.set("Wi-Fi: выключен · только Modbus")
                        self.ap_badge_var.set("AP: выключена")
                        self.transport_badges["wifi"].configure(style="Badge.Off.TLabel")
                        self.transport_badges["ap"].configure(style="Badge.Off.TLabel")
                        text = "ESP32 переведена в рабочий режим: Wi-Fi выключен, CC1101 и Modbus RTU активны."
                        self.event_var.set(text)
                        self._log(text, "success")
                        messagebox.showinfo("Только Modbus", text, parent=self.root)
                    else:
                        self.modbus_only_button.configure(state="normal")
                        text = f"Режим только Modbus не включён: {error}"
                        self.event_var.set(text)
                        self._log(text, "error")
                        messagebox.showerror("Только Modbus", text, parent=self.root)
                elif kind == "database_done":
                    action, ok, returned_blob, error = payload
                    self.transferring_database = False
                    self.write_database_button.configure(state="normal")
                    self.read_database_button.configure(state="normal")
                    if ok and action == "read":
                        items = parse_remote_database(returned_blob)
                        profiles = {}
                        for index, item in enumerate(items, start=1):
                            if not item["commands"] and item["name"].startswith("Свободный слот"):
                                continue
                            profiles[f"esp_{index}"] = item
                        if profiles:
                            self.radio.profiles = profiles
                            self.radio.active_profile_id = next(iter(profiles))
                            self.radio.save_commands()
                    self.connected = False
                    self.status_var.set(f"{endpoint_label(self.port)} · переподключение после операции с базой")
                    if ok:
                        text = (
                            "База пультов записана в ESP32 без перепрошивки."
                            if action == "write"
                            else "База пультов прочитана из ESP32."
                        )
                        self.event_var.set(text)
                        self._log(text)
                        self._refresh_profiles()
                        self._set_database_dirty(False)
                        self._request_reconnect("операция с базой завершена")
                        messagebox.showinfo("Готово", text, parent=self.root)
                    else:
                        text = f"Операция с базой ESP32 не выполнена: {error}"
                        self.event_var.set(text)
                        self._log(text)
                        self._request_reconnect("операция с базой завершилась ошибкой")
                        messagebox.showerror("Ошибка соединения", text, parent=self.root)
                elif kind == "ota_progress":
                    percent = int(payload)
                    self.event_var.set(f"OTA-обновление ESP32: {percent}%")
                    self._set_busy(f"OTA-обновление ESP32: {percent}%", percent)
                    if percent == 0 or percent == 100 or percent % 10 == 0:
                        self._log(f"OTA: передано {percent}%")
                elif kind == "ota_done":
                    ok, length, digest, error = payload
                    self.ota_in_progress = False
                    self.ota_last_success = ok
                    self.ota_reconnect_attempts = 0
                    self.ota_button.configure(state="normal")
                    if ok:
                        text = (
                            f"Прошивка передана и проверена ({length} байт, MD5 {digest}). "
                            "ESP32 перезагружается; переподключение займёт несколько секунд."
                        )
                        self.event_var.set(text)
                        self._set_busy("OTA завершена, ожидание ESP32…")
                        self._log(text)
                        self.root.after(8000, self._finish_ota_reconnect)
                    else:
                        text = f"OTA не выполнено: {error}"
                        self.event_var.set(text)
                        self._set_busy("Восстановление соединения после ошибки OTA…")
                        self._log(text)
                        self.root.after(1000, self._finish_ota_reconnect)
                        messagebox.showerror("Ошибка OTA", text, parent=self.root)
        except queue.Empty:
            pass

        if (
            self.radio.stop_event.is_set() and self.connected
            and not self.transferring_database and not self.ota_in_progress
        ):
            self.connected = False
            self.network_operation = False
            self.sending = False
            self._restore_send_buttons()
            reason = (
                "Wi-Fi выключен; ожидается Reset или повторная подача питания ESP32"
                if self.intentional_modbus_only
                else "TCP/USB-канал закрыт"
            )
            self._set_connection_offline(reason)
            self._request_reconnect(reason)

        if self.learning_target:
            self._set_stream_indicator(True)

        with self.radio.last_lock:
            sequence = self.radio.packet_sequence
            analysis = dict(self.radio.last_analysis)
            pending = self.radio.pending_label
            learning_error = self.radio.learning_error
            if self.learning_target and learning_error:
                self.radio.learning_error = ""
        if sequence != self.last_packet_sequence:
            self.last_packet_sequence = sequence
            bits = str(analysis.get("bits", ""))
            self.signal_var.set(
                f"Эфир: {analysis.get('hex', '—')} · {len(bits)} бит · "
                f"совпавших кадров {analysis.get('matching_repeats', 0)}"
            )
            self._flash_signal()
            if self.learning_target and pending is None:
                key = self.learning_target
                self.learning_target = None
                self.learning_started_at = 0.0
                self.learning_rejection_count = 0
                try:
                    stream_stopped = self.radio.set_stream_enabled(False)
                except (serial.SerialException, OSError, ConnectionError):
                    stream_stopped = False
                self._set_event_color(False)
                self._set_stream_indicator(False)
                self._set_busy()
                self.event_var.set(f"Команда «{COMMAND_NAMES[key]}» записана.")
                self._log(f"Команда {key} записана.")
                if not stream_stopped:
                    self._log("Команда записана, но ESP32 не подтвердила STREAM OFF.", "error")
                self._set_database_dirty(True)
                self._refresh_profiles()
                self._flash_command_success(key)
            elif self.learning_target and learning_error:
                self.learning_rejection_count += 1
                self._set_stream_indicator(True)
                self.event_var.set(
                    f"Попытка {self.learning_rejection_count} не распознана. "
                    "Обучение продолжается — коротко нажмите кнопку пульта ещё раз."
                )
                self._set_busy(
                    f"Обучение продолжается · отклонено: {self.learning_rejection_count}"
                )
                if self.learning_rejection_count == 1 or self.learning_rejection_count % 5 == 0:
                    self._log(
                        f"RF-пакет отклонён, обучение продолжено: {learning_error}",
                        "warning",
                    )

    def poll(self) -> None:
        try:
            self._poll_once()
        except Exception as error:
            try:
                self._log(f"Внутренняя ошибка GUI: {error}", "error")
            except Exception:
                pass
        finally:
            try:
                if not self.closing and self.root.winfo_exists():
                    self.root.after(150, self.poll)
            except tk.TclError:
                pass

    def _finish_ota_reconnect(self) -> None:
        if self.closing or self.connected or self.reconnecting:
            return
        self.connected = False
        self._request_reconnect("ожидание перезапуска ESP32 после OTA")

    def close(self) -> None:
        if self.closing:
            return
        self.closing = True
        self.connected = False
        recorder = self.radio
        try:
            self.root.destroy()
        finally:
            threading.Thread(
                target=self._close_recorder_quietly,
                args=(recorder,),
                name="esp32-close",
                daemon=True,
            ).start()


def main() -> int:
    root = tk.Tk()
    root.withdraw()
    try:
        if len(sys.argv) > 1:
            port = normalize_endpoint(sys.argv[1])
        else:
            dialog = ConnectionDialog(root)
            port = dialog.result
            if not port:
                root.destroy()
                return 0
        app = VirtualRemotesGui(root, port)
    except (RuntimeError, serial.SerialException, OSError, ConnectionError, ValueError) as error:
        messagebox.showerror("CC1101", f"Не удалось подключиться к ESP32:\n{error}")
        root.destroy()
        return 2
    root.deiconify()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
