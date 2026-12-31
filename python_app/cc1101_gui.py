#!/usr/bin/env python3
"""Button-driven Windows HMI for the ESP32 CC1101 Serial Recorder."""

from __future__ import annotations

import queue
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, simpledialog

import serial

from capture_cc1101 import choose_port
from live_cc1101 import LiveRecorder


BG = "#eef3f8"
CARD = "#ffffff"
CARD_2 = "#e8eef6"
LINE = "#d5deea"
TEXT = "#172033"
MUTED = "#66758a"
BLUE = "#2563eb"
GREEN = "#15945f"
RED = "#d9485f"
AMBER = "#d78318"
NAVY = "#28466f"
TEAL = "#087f78"

COMMANDS = (
    ("up", "▲  Вверх"),
    ("stop", "■  Стоп"),
    ("down", "▼  Вниз"),
    ("p2", "●  P2 / PROG / JOG"),
)


class RoundedButton(tk.Canvas):
    """High-contrast rounded button drawn consistently on Windows."""

    def __init__(
        self, parent, text, command, color, *, padx=18, pady=10, min_width=108,
        foreground=None, outline=None,
    ):
        self.button_text = text
        self.command = command
        self.color = color
        self.state = "normal"
        self.custom_foreground = foreground
        self.foreground = foreground or (TEXT if color == CARD_2 else "white")
        self.outline_color = outline
        self.focused = False
        self.disabled_foreground = "#8793a5"
        width = max(min_width, len(text) * 9 + padx * 2)
        height = 30 + pady * 2
        super().__init__(
            parent, width=width, height=height, bg=parent.cget("bg"),
            highlightthickness=0, bd=0, cursor="hand2", takefocus=1,
        )
        self.bind("<Configure>", lambda _event: self._draw())
        self.bind("<Button-1>", self._click)
        self.bind("<Enter>", lambda _event: self._draw(hover=True))
        self.bind("<Leave>", lambda _event: self._draw())
        self.bind("<FocusIn>", lambda _event: self._set_focus(True))
        self.bind("<FocusOut>", lambda _event: self._set_focus(False))
        self.bind("<Return>", self._click)
        self.bind("<space>", self._click)
        self._draw()

    def _set_focus(self, focused: bool):
        self.focused = focused
        self._draw()

    @staticmethod
    def _rounded_points(width: int, height: int, radius: int) -> list[int]:
        return [
            radius, 1, width - radius, 1, width - 1, 1, width - 1, radius,
            width - 1, height - radius, width - 1, height - 1,
            width - radius, height - 1, radius, height - 1, 1, height - 1,
            1, height - radius, 1, radius, 1, 1,
        ]

    @staticmethod
    def _shade(color: str, factor: float) -> str:
        if not color.startswith("#") or len(color) != 7:
            return color
        channels = [int(color[index:index + 2], 16) for index in (1, 3, 5)]
        return "#" + "".join(f"{max(0, min(255, round(value * factor))):02x}" for value in channels)

    def _draw(self, hover: bool = False):
        self.delete("all")
        width = max(2, self.winfo_width())
        height = max(2, self.winfo_height())
        disabled = self.state == "disabled"
        if disabled:
            fill = "#e7ecf3"
        elif self.outline_color:
            fill = "#f5f8fc" if hover else CARD
        else:
            fill = self._shade(self.color, 0.92 if hover else 1.0)
        foreground = self.disabled_foreground if disabled else self.foreground
        radius = min(14, max(4, height // 3))
        self.create_polygon(
            self._rounded_points(width, height, radius), smooth=True,
            splinesteps=24, fill=fill,
            outline=BLUE if self.focused else (self.outline_color or ""),
            width=2 if self.focused else (1 if self.outline_color else 0),
        )
        self.create_text(
            width // 2, height // 2, text=self.button_text,
            fill=foreground, font=("Segoe UI", 11, "bold"),
        )

    def _click(self, _event):
        if self.state != "disabled" and self.command:
            self.focus_set()
            self.command()

    def configure(self, cnf=None, **kwargs):
        options = dict(cnf or {})
        options.update(kwargs)
        if "bg" in options:
            self.color = options.pop("bg")
            if self.custom_foreground is None:
                self.foreground = TEXT if self.color == CARD_2 else "white"
        if "fg" in options:
            self.custom_foreground = options.pop("fg")
            self.foreground = self.custom_foreground
        if "state" in options:
            self.state = options.pop("state")
            super().configure(cursor="arrow" if self.state == "disabled" else "hand2")
        if "disabledforeground" in options:
            self.disabled_foreground = options.pop("disabledforeground")
        if "text" in options:
            self.button_text = options.pop("text")
        if options:
            super().configure(**options)
        self._draw()

    config = configure


class CC1101Gui:
    def __init__(self, root: tk.Tk, port: str):
        self.root = root
        self.port = port
        self.root.title("433 МГц — управление шторами")
        self.root.geometry("1080x780")
        self.root.minsize(880, 660)
        self.root.configure(bg=BG)

        output = Path("captures") / datetime.now().strftime("gui_%Y%m%d_%H%M%S")
        self.radio = LiveRecorder(port, 115200, output, True, False, False)
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.last_packet_sequence = -1
        self.command_state_labels: dict[str, tk.Label] = {}
        self.send_buttons: dict[str, RoundedButton] = {}
        self.mode_buttons: dict[str, RoundedButton] = {}
        self.sending = False
        self.switching_mode = False
        self.learning_backup: tuple[str, str, list[int]] | None = None
        self.learning_target: str | None = None
        self.log_entries: list[tuple[str, str, str]] = []
        self.signal_valid = False
        self.last_raw_log_at = 0.0
        self.unrecognized_streak = 0
        self.raw_details_visible = False
        self.last_user_action_at = 0.0

        self.status_var = tk.StringVar(value=f"●  {port} · 433,92 МГц")
        self.rx_status_var = tk.StringVar(value="●  RX запускается…")
        self.mode_var = tk.StringVar(value="OOK")
        self.mode_description_var = tk.StringVar(value="Простые модули · RX GPIO26 · TX GPIO27 · CC1101 выключен")
        self.hardware_proof_var = tk.StringVar(value="Аппаратная проверка: ожидание ответа ESP32…")
        self.tx_path_var = tk.StringVar(value="Последняя передача: —")
        self.event_var = tk.StringVar(value="Готово. Нажмите «Записать», затем кнопку на пульте.")
        self.hex_var = tk.StringVar(value="HEX: —")
        self.bits_var = tk.StringVar(value="Биты: —")
        self.signal_var = tk.StringVar(value="Полезный радиопакет ещё не получен")
        self.last_signal_time_var = tk.StringVar(value="Последний сигнал: нет данных")
        self.invert_var = tk.BooleanVar(value=False)
        self.frequency_var = tk.StringVar(value="433,92")
        self.repeat_var = tk.IntVar(value=1)
        self.profile_var = tk.StringVar()
        self.profile_identity_var = tk.StringVar(value="ID пульта: —")
        self.profile_technical_var = tk.StringVar(value="Активный пульт: данные не распознаны")
        self.learn_command_var = tk.StringVar(value=dict(COMMANDS)["up"])
        self.learning_status_var = tk.StringVar(value="Ожидание записи не запущено")
        self.diagnostic_hint_var = tk.StringVar(value="RX активен. Ожидание сигнала.")
        self.log_filter_var = tk.StringVar(value="Все события")
        self.profile_display_to_id: dict[str, str] = {}

        self.build_interface()
        self.refresh_command_states()
        self.radio.start()
        self.log("ESP32 подключена. Безопасный режим OOK запускается.")
        self.root.after(350, lambda: self.switch_radio_mode("OOK"))
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(150, self.poll)

    def label(self, parent, text="", *, size=11, color=TEXT, bold=False, **kwargs):
        return tk.Label(
            parent, text=text, bg=kwargs.pop("bg", parent.cget("bg")), fg=color,
            font=("Segoe UI", size, "bold" if bold else "normal"), **kwargs,
        )

    def button(self, parent, text, command, color=BLUE, **kwargs):
        padx = kwargs.pop("padx", 14)
        pady = kwargs.pop("pady", 10)
        min_width = kwargs.pop("min_width", 108)
        foreground = kwargs.pop("foreground", None)
        outline = kwargs.pop("outline", None)
        return RoundedButton(
            parent, text, command, color, padx=padx, pady=pady, min_width=min_width,
            foreground=foreground, outline=outline,
        )

    def card(self, parent, **kwargs):
        return tk.Frame(parent, bg=CARD, highlightbackground=LINE, highlightthickness=1, **kwargs)

    def build_interface(self):
        shell = tk.Frame(self.root, bg=BG)
        shell.pack(fill="both", expand=True)
        self.scroll_canvas = tk.Canvas(shell, bg=BG, highlightthickness=0, bd=0)
        scrollbar = tk.Scrollbar(shell, orient="vertical", command=self.scroll_canvas.yview)
        self.scroll_canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.scroll_canvas.pack(side="left", fill="both", expand=True)
        outer = tk.Frame(self.scroll_canvas, bg=BG, padx=20, pady=18)
        self.scroll_window = self.scroll_canvas.create_window((0, 0), window=outer, anchor="nw")
        outer.bind("<Configure>", lambda _event: self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox("all")))
        self.scroll_canvas.bind("<Configure>", lambda event: self.scroll_canvas.itemconfigure(self.scroll_window, width=event.width))
        self.root.bind_all("<MouseWheel>", self.on_mousewheel)

        header = tk.Frame(outer, bg=BG)
        header.pack(fill="x", pady=(0, 12))
        self.label(header, "Шторы 433 МГц", size=24, bold=True).pack(anchor="w")
        self.label(header, "Управление и настройка радиопультов", size=11, color=MUTED).pack(anchor="w", pady=(3, 0))
        status_stack = tk.Frame(header, bg=BG)
        status_stack.place(relx=1, rely=0, anchor="ne")
        self.label(status_stack, textvariable=self.status_var, size=10, color="white", bold=True, bg=NAVY, padx=12, pady=6).pack(anchor="e")
        self.label(status_stack, textvariable=self.rx_status_var, size=9, color="#17633f", bold=True, bg="#dff5e9", padx=10, pady=4).pack(anchor="e", pady=(4, 0))

        tabs = tk.Frame(outer, bg=BG)
        tabs.pack(fill="x", pady=(0, 12))
        control_tab = self.button(tabs, "Управление", lambda: self.show_tab("control"), BLUE, padx=26, pady=7)
        control_tab.pack(side="left", padx=(0, 8))
        debug_tab = self.button(tabs, "Расширенные настройки", lambda: self.show_tab("debug"), CARD_2, padx=24, pady=7)
        debug_tab.pack(side="left")
        self.tab_buttons = {"control": control_tab, "debug": debug_tab}

        self.page_host = tk.Frame(outer, bg=BG)
        self.page_host.pack(fill="both", expand=True)
        self.control_page = tk.Frame(self.page_host, bg=BG)
        self.debug_page = tk.Frame(self.page_host, bg=BG)

        event_card = self.card(self.control_page)
        event_card.pack(fill="x", pady=(0, 12))
        self.label(event_card, "Последнее действие", size=11, bold=True).pack(anchor="w", padx=16, pady=(10, 2))
        self.event_label = self.label(event_card, textvariable=self.event_var, size=10, color=TEXT, bg="#f6f9fc", anchor="w", justify="left", wraplength=950, padx=12, pady=9)
        self.event_label.pack(fill="x", padx=16, pady=(2, 11))

        profiles = self.card(self.control_page)
        profiles.pack(fill="x", pady=(0, 12))
        self.label(profiles, "Выберите штору", size=13, bold=True).pack(anchor="w", padx=16, pady=(12, 5))
        profile_row = tk.Frame(profiles, bg=CARD)
        profile_row.pack(fill="x", padx=16, pady=(2, 7))
        self.profile_menu = tk.OptionMenu(profile_row, self.profile_var, "")
        self.profile_menu.configure(bg="#eef5ff", fg=TEXT, activebackground="#eef5ff", activeforeground=TEXT, relief="flat", bd=0, highlightbackground="#94b8ea", highlightthickness=1, font=("Segoe UI", 11, "bold"), anchor="w")
        self.profile_menu["menu"].configure(bg=CARD_2, fg=TEXT, activebackground=BLUE, activeforeground="white")
        self.profile_menu.pack(side="left", fill="x", expand=True)
        self.button(profile_row, "+ С пульта", self.new_empty_profile, CARD, pady=6, padx=8, min_width=96, foreground=BLUE, outline="#8bb2e8").pack(side="left", padx=(7, 0))
        self.button(profile_row, "+ Виртуальный", self.new_virtual_profile, CARD, pady=6, padx=8, min_width=112, foreground=BLUE, outline="#8bb2e8").pack(side="left", padx=(7, 0))
        self.button(profile_row, "Переименовать", self.rename_current_profile, CARD_2, pady=6, padx=8, min_width=112).pack(side="left", padx=(7, 0))
        self.button(profile_row, "Удалить…", self.delete_current_profile, CARD, pady=6, padx=8, min_width=88, foreground=RED, outline="#e4a1ad").pack(side="left", padx=(7, 0))
        self.label(profiles, textvariable=self.profile_identity_var, size=10, color=BLUE, bold=True).pack(anchor="w", padx=16, pady=(0, 12))

        commands_frame = self.card(self.control_page, padx=17, pady=15)
        commands_frame.pack(fill="x")
        self.label(commands_frame, "Команды", size=14, bold=True).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 12))
        for index, (key, title) in enumerate(COMMANDS):
            commands_frame.grid_columnconfigure(index, weight=1, uniform="commands")
            cell = tk.Frame(commands_frame, bg=CARD)
            cell.grid(row=1, column=index, sticky="nsew", padx=(0 if index == 0 else 6, 0 if index == 3 else 6))
            send_color = AMBER if key == "p2" else (RED if key == "stop" else TEAL)
            send = self.button(cell, title, lambda name=key: self.send(name), send_color, pady=20)
            send.pack(fill="x")
            state = self.label(cell, "Команда не настроена", size=9, color=MUTED, anchor="center", justify="center", wraplength=220)
            state.pack(fill="x", pady=(8, 2))
            self.command_state_labels[key] = state
            self.send_buttons[key] = send
        self.label(
            commands_frame,
            "⚠  P2 / PROG / JOG меняет привязку пульта. Перед передачей потребуется подтверждение.",
            size=10, color="#8a5709",
        ).grid(row=2, column=0, columnspan=4, sticky="w", pady=(12, 0))

        hint = self.card(self.control_page)
        hint.pack(fill="x", pady=(12, 0))
        self.label(hint, "Как добавить новую штору", size=12, bold=True).pack(anchor="w", padx=16, pady=(11, 3))
        self.label(
            hint,
            "① Создайте профиль  →  ② Откройте «Расширенные настройки»  →  ③ Запишите эталон с родного пульта.",
            size=10, color=MUTED,
        ).pack(anchor="w", padx=16, pady=(2, 12))
        event_card.pack_forget()
        event_card.pack(fill="x", pady=(12, 0), before=hint)

        mode_card = self.card(self.debug_page)
        mode_card.pack(fill="x", pady=(0, 12))
        mode_left = tk.Frame(mode_card, bg=CARD)
        mode_left.pack(side="left", fill="both", expand=True, padx=18, pady=14)
        self.label(mode_left, "Радиомодуль", size=13, bold=True).pack(anchor="w")
        self.label(mode_left, textvariable=self.mode_description_var, size=10, color=MUTED).pack(anchor="w", pady=(4, 0))
        self.label(mode_left, "Аппаратная проверка", size=9, color=MUTED).pack(anchor="w", pady=(8, 2))
        proof_badge = tk.Frame(mode_left, bg="#f2f5f9", highlightbackground="#d8e0ea", highlightthickness=1)
        proof_badge.pack(fill="x", anchor="w")
        self.label(proof_badge, textvariable=self.hardware_proof_var, size=9, color="#30506f", bg="#f2f5f9", wraplength=650, justify="left", padx=9, pady=7).pack(anchor="w")
        self.label(mode_left, textvariable=self.tx_path_var, size=9, color=BLUE, wraplength=660, justify="left").pack(anchor="w", pady=(3, 0))
        self.label(mode_left, textvariable=self.profile_technical_var, size=9, color=MUTED).pack(anchor="w", pady=(3, 0))
        mode_actions = tk.Frame(mode_card, bg=CARD)
        mode_actions.pack(side="right", padx=16, pady=12)
        ook_button = self.button(mode_actions, "Простые модули", lambda: self.switch_radio_mode("OOK"), NAVY, padx=18)
        ook_button.pack(side="left", padx=(0, 7))
        cc_button = self.button(mode_actions, "CC1101", lambda: self.switch_radio_mode("CC1101"), CARD_2, padx=20)
        cc_button.pack(side="left")
        self.verify_button = self.button(mode_actions, "Проверить", self.verify_hardware, CARD_2, pady=6, min_width=92)
        self.verify_button.pack(side="left", padx=(7, 0))
        self.mode_buttons = {"OOK": ook_button, "CC1101": cc_button}

        learning = self.card(self.debug_page)
        learning.pack(fill="x", pady=(0, 12))
        self.label(learning, "Обучение команд", size=13, bold=True).pack(anchor="w", padx=16, pady=(12, 3))
        self.label(learning, "1. Выберите команду  →  2. Начните запись  →  3. Один раз коротко нажмите соответствующую кнопку родного пульта.", size=9, color=MUTED).pack(anchor="w", padx=16)
        learn_row = tk.Frame(learning, bg=CARD)
        learn_row.pack(fill="x", padx=16, pady=(9, 13))
        learn_menu = tk.OptionMenu(learn_row, self.learn_command_var, *[title for _, title in COMMANDS])
        learn_menu.configure(bg=CARD_2, fg=TEXT, activebackground=CARD_2, activeforeground=TEXT, relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 10), width=22, anchor="w")
        learn_menu["menu"].configure(bg=CARD_2, fg=TEXT, activebackground=BLUE, activeforeground="white")
        learn_menu.grid(row=0, column=0, sticky="ew")
        self.learn_button = self.button(learn_row, "Начать запись…", self.learn_selected, NAVY, pady=6, padx=12)
        self.learn_button.grid(row=0, column=1, padx=8)
        self.undo_learn_button = self.button(learn_row, "Отменить замену", self.undo_learning, CARD_2, pady=6, padx=10)
        self.undo_learn_button.configure(state="disabled")
        self.undo_learn_button.grid(row=0, column=2)
        learn_row.grid_columnconfigure(0, weight=1)
        self.label(learning, textvariable=self.learning_status_var, size=9, color="#30506f", bg="#f2f5f9", anchor="w", padx=10, pady=7).pack(fill="x", padx=16, pady=(0, 13))

        diagnostics = self.card(self.debug_page)
        diagnostics.pack(fill="x", pady=(0, 12))
        top = tk.Frame(diagnostics, bg=CARD)
        top.pack(fill="x", padx=16, pady=(12, 3))
        self.label(top, "РФ-анализатор", size=13, bold=True).pack(side="left")
        self.label(top, textvariable=self.last_signal_time_var, size=9, color=MUTED).pack(side="right")
        self.label(diagnostics, textvariable=self.signal_var, color=MUTED, size=10).pack(anchor="w", padx=16, pady=(5, 2))
        self.label(diagnostics, textvariable=self.diagnostic_hint_var, color="#30506f", size=9).pack(anchor="w", padx=16, pady=(2, 5))
        self.raw_details = tk.Frame(diagnostics, bg="#f7f9fc", highlightbackground=LINE, highlightthickness=1)
        self.label(self.raw_details, textvariable=self.hex_var, color=BLUE, bg="#f7f9fc", size=13, bold=True).pack(anchor="w", padx=11, pady=(8, 1))
        self.label(self.raw_details, textvariable=self.bits_var, color="#475569", bg="#f7f9fc", size=9, wraplength=920, justify="left").pack(anchor="w", padx=11, pady=(1, 8))
        signal_actions = tk.Frame(diagnostics, bg=CARD)
        self.signal_actions = signal_actions
        signal_actions.pack(fill="x", padx=16, pady=(0, 13))
        self.raw_toggle_button = self.button(signal_actions, "Показать сырые данные", self.toggle_raw_details, CARD_2, pady=6)
        self.raw_toggle_button.pack(side="left")
        self.send_last_button = self.button(signal_actions, "Передать распознанную команду", self.send_last, CARD_2, pady=6)
        self.send_last_button.configure(state="disabled")
        self.send_last_button.pack(side="left", padx=8)
        self.button(signal_actions, "Автотест частоты…", self.start_frequency_scan, NAVY, pady=6).pack(side="left", padx=8)

        settings = self.card(self.debug_page)
        settings.pack(fill="x", pady=(0, 12))
        settings_row = tk.Frame(settings, bg=CARD)
        settings_row.pack(fill="x", padx=16, pady=12)
        self.label(settings_row, "Частота передачи", size=10, bold=True).grid(row=0, column=0, sticky="w")
        frequency = tk.OptionMenu(settings_row, self.frequency_var, "433,82", "433,87", "433,92", "433,97", "434,02", command=lambda _: self.change_frequency())
        frequency.configure(bg=CARD_2, fg=TEXT, activebackground=CARD_2, activeforeground=TEXT, relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 10), width=8)
        frequency["menu"].configure(bg=CARD_2, fg=TEXT, activebackground=BLUE, activeforeground="white")
        frequency.grid(row=0, column=1, padx=(8, 8), sticky="w")
        self.label(settings_row, "МГц · диапазон 433,82–434,02", size=9, color=MUTED).grid(row=0, column=2, sticky="w")
        self.label(settings_row, "Повторы команды", size=10, bold=True).grid(row=0, column=3, padx=(30, 6), sticky="w")
        tk.Spinbox(settings_row, from_=1, to=4, textvariable=self.repeat_var, width=4, bg=CARD_2, fg=TEXT, buttonbackground=CARD_2, relief="flat", bd=0, font=("Segoe UI", 10), justify="center").grid(row=0, column=4, sticky="w")
        self.label(settings_row, "Количество повторений при одном нажатии (1–4)", size=8, color=MUTED).grid(row=1, column=3, columnspan=2, sticky="w", padx=(30, 0), pady=(3, 0))
        invert_check = tk.Checkbutton(
            settings_row, text="Инвертировать TX", variable=self.invert_var, command=self.change_invert,
            bg=CARD, fg=TEXT, activebackground=CARD, activeforeground=TEXT,
            selectcolor="white", font=("Segoe UI", 10), cursor="hand2",
        )
        invert_check.grid(row=0, column=5, rowspan=2, sticky="e", padx=(24, 0))
        settings_row.grid_columnconfigure(2, weight=1)

        log_card = self.card(self.debug_page)
        log_card.pack(fill="both", expand=True)
        log_header = tk.Frame(log_card, bg=CARD)
        log_header.pack(fill="x", padx=14, pady=(10, 5))
        self.label(log_header, "Журнал событий", size=12, bold=True).pack(side="left")
        self.button(log_header, "Очистить…", self.clear_log, CARD, pady=4, padx=7, min_width=82, foreground=RED, outline="#e4a1ad").pack(side="right")
        log_filter = tk.OptionMenu(log_header, self.log_filter_var, "Все события", "Передача", "Приём", "Ошибки", command=lambda _: self.refresh_log_view())
        log_filter.configure(bg=CARD_2, fg=TEXT, relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 9), width=12)
        log_filter.pack(side="right", padx=7)
        self.log_box = tk.Text(
            log_card, height=7, bg="#f7f9fc", fg="#344054", insertbackground=TEXT,
            relief="flat", bd=0, font=("Consolas", 9), padx=10, pady=8, state="disabled",
        )
        self.log_box.tag_configure("INFO", foreground="#526174")
        self.log_box.tag_configure("RX", foreground="#17633f")
        self.log_box.tag_configure("TX", foreground="#1d4f91")
        self.log_box.tag_configure("ERROR", foreground=RED)
        self.log_box.pack(fill="both", expand=True, padx=14, pady=(0, 13))
        self.show_tab("control")

    def show_tab(self, name: str):
        if name not in {"control", "debug"}:
            return
        self.control_page.pack_forget()
        self.debug_page.pack_forget()
        page = self.control_page if name == "control" else self.debug_page
        page.pack(fill="both", expand=True)
        self.tab_buttons["control"].configure(bg=BLUE if name == "control" else CARD_2)
        self.tab_buttons["debug"].configure(bg=BLUE if name == "debug" else CARD_2)
        self.scroll_canvas.yview_moveto(0)

    def toggle_raw_details(self):
        self.raw_details_visible = not self.raw_details_visible
        if self.raw_details_visible:
            self.raw_details.pack(fill="x", padx=16, pady=(0, 8), before=self.signal_actions)
            self.raw_toggle_button.configure(text="Скрыть сырые данные")
        else:
            self.raw_details.pack_forget()
            self.raw_toggle_button.configure(text="Показать сырые данные")

    def learn_selected(self):
        title_to_key = {title: key for key, title in COMMANDS}
        name = title_to_key.get(self.learn_command_var.get())
        if name:
            self.learn(name)

    def learn(self, name: str):
        title = dict(COMMANDS)[name]
        existing = list(self.radio.commands.get(name, []))
        warning = (
            f"Заменить эталон команды «{title}»?\n\n"
            "После успешной записи прежний эталон можно будет восстановить кнопкой «Отменить замену»."
        )
        if name == "p2":
            warning += "\n\nP2 используется для привязки. Нажимайте кнопку родного пульта только один раз коротко."
        if existing and not messagebox.askyesno("Замена эталона", warning, parent=self.root):
            return
        self.learning_backup = (self.radio.active_profile_id, name, existing)
        self.learning_target = name
        self.radio.learning_error = ""
        with self.radio.last_lock:
            self.radio.pending_label = name
        self.learn_button.configure(state="disabled")
        self.last_user_action_at = time.monotonic()
        self.event_var.set(f"Ожидание «{title}». Один раз коротко нажмите эту кнопку на родном пульте.")
        self.learning_status_var.set(f"● Ожидание сигнала: коротко нажмите на родном пульте «{title}»")
        self.log(f"Обучение {name}: ожидание радиопакета.")

    def undo_learning(self):
        if not self.learning_backup:
            return
        profile_id, name, values = self.learning_backup
        if profile_id not in self.radio.profiles:
            return
        commands = self.radio.profiles[profile_id]["commands"]
        if values:
            commands[name] = list(values)
        else:
            commands.pop(name, None)
        self.radio.save_commands()
        self.learning_backup = None
        self.undo_learn_button.configure(state="disabled")
        self.learning_status_var.set(f"Предыдущий эталон «{dict(COMMANDS)[name]}» восстановлен")
        self.refresh_command_states()
        self.event_var.set(f"Предыдущий эталон «{dict(COMMANDS)[name]}» восстановлен.")
        self.log(f"Отмена обучения: восстановлен эталон {name}.")

    def switch_radio_mode(self, mode: str):
        mode = mode.upper()
        if mode not in {"OOK", "CC1101"} or self.switching_mode or self.sending:
            return
        self.switching_mode = True
        self.last_user_action_at = time.monotonic()
        self.event_var.set(
            "Переключение на простые OOK-модули…"
            if mode == "OOK" else "Переключение на CC1101…"
        )
        self.event_label.configure(bg="#eef4ff", fg="#1e4fa3")
        for button in self.mode_buttons.values():
            button.configure(state="disabled")
        for button in self.send_buttons.values():
            button.configure(state="disabled")
        threading.Thread(target=self.mode_worker, args=(mode,), daemon=True).start()

    def mode_worker(self, mode: str):
        ok = self.radio.set_radio_mode(mode)
        self.events.put(("mode", mode if ok else f"ERROR:{mode}"))

    def verify_hardware(self):
        if self.sending or self.switching_mode:
            return
        self.hardware_proof_var.set("Аппаратная проверка: запрос к ESP32…")
        self.verify_button.configure(state="disabled")
        threading.Thread(target=self.hardware_worker, daemon=True).start()

    def hardware_worker(self):
        self.events.put(("hardware", self.radio.request_hardware_status()))

    def update_hardware_proof(self, status: dict[str, str]):
        if not status:
            self.hardware_proof_var.set("Аппаратная проверка не пройдена: ESP32 не вернула STATUS.")
            return
        mode = status.get("MODE", "?")
        active_tx = status.get("ACTIVE_TX", "?")
        blocked_tx = status.get("BLOCKED_TX", "?")
        blocked_ok = status.get("BLOCKED_LOW") == "1"
        firmware = status.get("FW", "")
        checked = ""
        if firmware.startswith("DUAL_VERIFY_") and len(firmware) >= 20:
            stamp = firmware[12:20]
            checked = f" · проверка {stamp[6:8]}.{stamp[4:6]}.{stamp[0:4]}"
        if mode == "CC1101":
            cc_ok = status.get("CC_DETECTED") == "1" and status.get("CC_STATE") == "0D"
            verdict = "ПРОВЕРЕНО" if blocked_ok and cc_ok else "ОШИБКА"
            self.hardware_proof_var.set(
                f"{verdict}: CC1101 отвечает по SPI и находится в RX; TX GPIO{active_tx}; "
                f"простой TX GPIO{blocked_tx}=LOW{checked}"
            )
        else:
            sleeping = status.get("CC_STATE") == "SLEEP"
            verdict = "ПРОВЕРЕНО" if blocked_ok and sleeping else "ОШИБКА"
            self.hardware_proof_var.set(
                f"{verdict}: простой TX GPIO{active_tx}; CC1101 усыплён; "
                f"его TX GPIO{blocked_tx}=LOW{checked}"
            )

    def apply_mode_visual(self):
        mode = self.mode_var.get()
        self.mode_buttons["OOK"].configure(bg=NAVY if mode == "OOK" else CARD_2, state="normal")
        self.mode_buttons["CC1101"].configure(bg=BLUE if mode == "CC1101" else CARD_2, state="normal")
        if mode == "OOK":
            self.mode_description_var.set("Простые модули · RX GPIO26 · TX GPIO27 · CC1101 выключен")
        else:
            self.mode_description_var.set("CC1101 · RX GPIO33 · TX GPIO32 · простой TX GPIO27 заблокирован LOW")
        self.status_var.set(f"●  {self.port} · {mode} · 433,92 МГц")
        self.rx_status_var.set(f"●  RX активен · {mode}")

    def refresh_profiles(self):
        self.profile_display_to_id.clear()
        menu = self.profile_menu["menu"]
        menu.delete(0, "end")
        selected_display = ""
        for profile_id, name in self.radio.profile_list():
            display = name
            suffix = 2
            while display in self.profile_display_to_id:
                display = f"{name} ({suffix})"
                suffix += 1
            self.profile_display_to_id[display] = profile_id
            menu.add_command(label=display, command=lambda value=display: self.select_profile_display(value))
            if profile_id == self.radio.active_profile_id:
                selected_display = display
        self.profile_var.set(selected_display)
        identity = self.radio.protocol_identity()
        self.profile_identity_var.set(
            f"Пульт готов · ID {identity[0]:07X}{identity[1]:X}"
            if identity else "ID пульта пока не распознан"
        )
        self.profile_technical_var.set(
            f"Активный пульт: ID {identity[0]:07X}{identity[1]:X} · канал {identity[1]}"
            if identity else "Активный пульт: ID и канал пока не распознаны"
        )

    def select_profile_display(self, display: str):
        profile_id = self.profile_display_to_id.get(display)
        if not profile_id or not self.radio.select_profile(profile_id):
            return
        self.profile_var.set(display)
        self.refresh_command_states()
        self.refresh_profiles()
        self.event_var.set(f"Выбран профиль: {self.radio.profiles[profile_id]['name']}")

    def new_empty_profile(self):
        name = simpledialog.askstring("Новый пульт", "Название шторы или комнаты:", parent=self.root)
        if name is None:
            return
        self.radio.create_profile(name)
        self.refresh_profiles()
        self.refresh_command_states()
        self.event_var.set("Создан пустой профиль. По очереди запишите четыре кнопки родного пульта.")

    def new_virtual_profile(self):
        name = simpledialog.askstring("Новый виртуальный пульт", "Название шторы или комнаты:", parent=self.root)
        if name is None:
            return
        channel = simpledialog.askinteger("Канал", "Канал виртуального пульта (0–15):", initialvalue=1, minvalue=0, maxvalue=15, parent=self.root)
        if channel is None:
            return
        profile_id = self.radio.create_virtual_profile(name, channel)
        identity = self.radio.protocol_identity(profile_id)
        self.refresh_profiles()
        self.refresh_command_states()
        self.event_var.set(f"Создан виртуальный пульт ID {identity[0]:07X}, канал {identity[1]}. Теперь выполните биндинг.")

    def rename_current_profile(self):
        current = self.radio.profiles[self.radio.active_profile_id]["name"]
        name = simpledialog.askstring("Переименовать", "Новое название:", initialvalue=current, parent=self.root)
        if name and self.radio.rename_profile(self.radio.active_profile_id, name):
            self.refresh_profiles()

    def delete_current_profile(self):
        if len(self.radio.profiles) <= 1:
            messagebox.showwarning("Нельзя удалить", "Должен остаться хотя бы один профиль.")
            return
        name = self.radio.profiles[self.radio.active_profile_id]["name"]
        if messagebox.askyesno(
            "Удалить профиль?",
            f"Удалить профиль «{name}» и все записанные команды?\n\nЭто действие нельзя отменить.",
            icon="warning",
            parent=self.root,
        ):
            self.radio.delete_profile(self.radio.active_profile_id)
            self.refresh_profiles()
            self.refresh_command_states()

    def open_binding_dialog(self):
        profiles = self.radio.profile_list()
        if len(profiles) < 2:
            messagebox.showinfo(
                "Нужны два профиля",
                "Сначала создайте новый виртуальный пульт. Исходным должен быть уже работающий родной пульт этой шторы.",
            )
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Автоматический биндинг")
        dialog.configure(bg=CARD)
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.resizable(False, False)
        displays = [f"{name}  [{profile_id[-4:]}]" for profile_id, name in profiles]
        ids = {display: profile_id for display, (profile_id, _) in zip(displays, profiles)}
        source_var = tk.StringVar(value=displays[0])
        target_var = tk.StringVar(value=next((display for display in displays if ids[display] == self.radio.active_profile_id), displays[-1]))
        direction_var = tk.StringVar(value="up")
        gap_var = tk.IntVar(value=500)
        self.label(dialog, "Привязка нового пульта к выбранной шторе", size=14, bold=True).pack(anchor="w", padx=18, pady=(16, 5))
        self.label(dialog, "Источник — уже работающий родной пульт. Цель — новый виртуальный пульт.", color=MUTED, wraplength=560, justify="left").pack(anchor="w", padx=18, pady=(0, 12))
        form = tk.Frame(dialog, bg=CARD)
        form.pack(fill="x", padx=18)
        self.label(form, "Работающий пульт с записанным P2/Jog", color=MUTED).grid(row=0, column=0, sticky="w", pady=5)
        tk.OptionMenu(form, source_var, *displays).grid(row=0, column=1, sticky="ew", padx=(12, 0), pady=5)
        self.label(form, "Новый пульт", color=MUTED).grid(row=1, column=0, sticky="w", pady=5)
        tk.OptionMenu(form, target_var, *displays).grid(row=1, column=1, sticky="ew", padx=(12, 0), pady=5)
        self.label(form, "Последняя команда", color=MUTED).grid(row=2, column=0, sticky="w", pady=5)
        tk.OptionMenu(form, direction_var, "up", "down").grid(row=2, column=1, sticky="ew", padx=(12, 0), pady=5)
        self.label(form, "Пауза между шагами, мс", color=MUTED).grid(row=3, column=0, sticky="w", pady=5)
        tk.Spinbox(form, from_=100, to=3000, increment=50, textvariable=gap_var, width=10).grid(row=3, column=1, sticky="w", padx=(12, 0), pady=5)
        form.grid_columnconfigure(1, weight=1)

        def start_binding():
            source = ids[source_var.get()]
            target = ids[target_var.get()]
            if source == target:
                messagebox.showwarning("Проверьте профили", "Источник и новый пульт должны быть разными.", parent=dialog)
                return
            if not self.radio.build_named_protocol_for(source, "p2"):
                messagebox.showwarning("Нет P2/Jog", "В исходном профиле не записана или не распознана кнопка P2/Jog.", parent=dialog)
                return
            dialog.destroy()
            self.event_var.set("Биндинг: P2/Jog №1 → P2/Jog №2 → команда нового пульта…")
            threading.Thread(
                target=self.binding_worker,
                args=(source, target, direction_var.get(), max(100, gap_var.get()) / 1000),
                daemon=True,
            ).start()

        buttons = tk.Frame(dialog, bg=CARD)
        buttons.pack(fill="x", padx=18, pady=16)
        self.button(buttons, "Запустить биндинг", start_binding, GREEN).pack(side="left")
        self.button(buttons, "Отмена", dialog.destroy, CARD_2).pack(side="right")

    def binding_worker(self, source: str, target: str, direction: str, gap_seconds: float):
        sequence = (
            ("P2/Jog №1", self.radio.build_named_protocol_for(source, "p2")),
            ("P2/Jog №2", self.radio.build_named_protocol_for(source, "p2")),
            (direction.upper(), self.radio.build_named_protocol_for(target, direction)),
        )
        for index, (label, values) in enumerate(sequence):
            self.events.put(("binding", f"Биндинг {index + 1}/3: {label}"))
            if not values or not self.radio.send(values):
                self.events.put(("binding_done", f"Биндинг остановлен на шаге «{label}»."))
                return
            if index + 1 < len(sequence):
                time.sleep(gap_seconds)
        self.events.put(("binding_done", "Последовательность биндинга завершена. Проверьте кнопки нового пульта."))

    def send(self, name: str):
        if self.sending:
            return
        if name == "p2" and not messagebox.askyesno(
            "Передать P2 / PROG / JOG?",
            "Эта команда используется для привязки пульта и может изменить настройку приёмника шторы.\n\n"
            "Передать P2 сейчас?",
            icon="warning",
            parent=self.root,
        ):
            return
        self.last_user_action_at = time.monotonic()
        values = self.radio.commands.get(name)
        protocol_values = self.radio.build_named_protocol(name)
        if protocol_values:
            identity = self.radio.protocol_identity()
            remote_text = f"ID {identity[0]:07X}{identity[1]:X}, канал {identity[1]}" if identity else "40 бит"
            code = self.radio.PROTOCOL_COMMANDS[name][0]
            profile_name = self.radio.profiles[self.radio.active_profile_id]["name"]
            self.event_var.set(f"Передача: {dict(COMMANDS)[name]} · {profile_name} · {remote_text} · код 0x{code:02X}")
            self.event_label.configure(bg="#fff8e8", fg="#7a4b08")
            self.log(f"TX START: профиль={profile_name}; {remote_text}; команда={name}; код=0x{code:02X}; импульсов={len(protocol_values)}")
            self.start_send_worker(name, protocol_values, "точный протокол")
        elif values:
            self.event_var.set(f"Передача сырой записи «{dict(COMMANDS)[name]}»...")
            self.start_send_worker(name, list(values), "сырая запись")
        else:
            messagebox.showwarning(
                "ID пульта не распознан",
                "Сначала запишите любую кнопку родного пульта — лучше P2. "
                "После распознавания ID остальные команды будут построены автоматически.",
            )

    def send_last(self):
        with self.radio.last_lock:
            values = list(self.radio.last_clean)
            bits = str(self.radio.last_analysis.get("bits", ""))
        if not values:
            messagebox.showwarning("Нет сигнала", "Сначала примите полезный пакет от пульта.")
            return
        command_by_code = {
            0x33: "up", 0x3C: "up",
            0x11: "down", 0x1E: "down",
            0x55: "stop", 0xCC: "p2",
        }
        if len(bits) == 40:
            name = command_by_code.get(int(bits[-8:], 2))
            if name:
                self.send(name)
                return
        self.event_var.set("Неизвестный протокол: передача сырой записи...")
        self.start_send_worker("неизвестный пакет", values, "сырая запись")

    def start_send_worker(self, name: str, values: list[int], mode: str):
        self.sending = True
        for button in self.send_buttons.values():
            button.configure(state="disabled")
        repeats = max(1, min(4, int(self.repeat_var.get())))
        frequency = self.radio.tx_frequency_hz
        inverted = self.radio.invert
        threading.Thread(target=self.send_worker, args=(name, values * repeats, repeats, frequency, inverted, mode), daemon=True).start()

    def send_worker(self, name: str, expanded: list[int], repeats: int, frequency: int, inverted: bool, mode: str):
        ok = self.radio.send(expanded)
        frequency_text = f"{frequency / 1_000_000:.2f}".replace(".", ",")
        details = f"{mode}, {frequency_text} МГц, x{repeats}, {'INV' if inverted else 'NORMAL'}"
        display_name = dict(COMMANDS).get(name, name)
        self.events.put(("send", f"Команда «{display_name}» успешно отправлена ({details})." if ok else f"Ошибка передачи «{display_name}» ({details})."))

    def start_frequency_scan(self):
        identity = self.radio.protocol_identity()
        if identity is None:
            messagebox.showwarning("Нет ID пульта", "Сначала запишите любую кнопку родного пульта.")
            return
        if not messagebox.askokcancel(
            "Автотест радиоканала",
            "В течение примерно 20 секунд штора может несколько раз коротко дёрнуться.\n\n"
            "Следите за мотором или реле и после теста сообщите, была ли хоть одна реакция.",
        ):
            return
        self.event_var.set("Автотест: перебор частот 433,52–434,32 МГц...")
        self.log("Запущен автотест частоты: UP → STOP на каждой точке.")
        threading.Thread(target=self.frequency_scan_worker, args=(identity,), daemon=True).start()

    def frequency_scan_worker(self, identity: tuple[int, int]):
        remote_id, channel = identity
        original_frequency = self.radio.tx_frequency_hz
        original_invert = self.radio.invert
        frequencies = list(range(433_520_000, 434_320_001, 40_000))
        try:
            self.radio.invert = False
            up_code, up_release = self.radio.PROTOCOL_COMMANDS["up"]
            stop_code, _ = self.radio.PROTOCOL_COMMANDS["stop"]
            up = self.radio.build_protocol_frame(remote_id, channel, up_code) * 4
            if up_release is not None:
                up += self.radio.build_protocol_frame(remote_id, channel, up_release) * 4
            stop = self.radio.build_protocol_frame(remote_id, channel, stop_code) * 4
            for index, frequency in enumerate(frequencies, 1):
                self.radio.tx_frequency_hz = frequency
                frequency_text = f"{frequency / 1_000_000:.3f}".replace(".", ",")
                self.events.put(("scan", f"Автотест {index}/{len(frequencies)}: {frequency_text} МГц"))
                if not self.radio.send(up):
                    self.events.put(("scan_done", "Автотест остановлен: ошибка передачи."))
                    return
                if not self.radio.send(stop):
                    self.events.put(("scan_done", "Автотест остановлен: ошибка передачи STOP."))
                    return
        finally:
            self.radio.tx_frequency_hz = original_frequency
            self.radio.invert = original_invert
        self.events.put(("scan_done", "Автотест завершён. Была ли реакция реле или мотора хотя бы на одной частоте?"))

    def change_invert(self):
        self.radio.invert = self.invert_var.get()
        state = "включена" if self.radio.invert else "выключена"
        self.log(f"Инверсия TX {state}.")

    def change_frequency(self):
        try:
            normalized = self.frequency_var.get().replace(",", ".")
            frequency_mhz = float(normalized)
            if not 433.82 <= frequency_mhz <= 434.02:
                raise ValueError
            self.radio.tx_frequency_hz = int(frequency_mhz * 1_000_000)
            self.log(f"Частота TX: {self.frequency_var.get()} МГц.")
        except ValueError:
            self.frequency_var.set("433,92")
            self.radio.tx_frequency_hz = 433_920_000

    def refresh_command_states(self):
        identity = self.radio.protocol_identity()
        for key, _ in COMMANDS:
            label = self.command_state_labels.get(key)
            button = self.send_buttons.get(key)
            if label:
                learned = self.radio.decoded_command(key)
                if learned:
                    state_text = "Готово · записано с родного пульта"
                    state_color = "#24543f"
                elif identity:
                    state_text = "Готово · создано автоматически по ID"
                    state_color = "#4b5f7a"
                else:
                    state_text = "Не настроено · запишите сигнал пульта"
                    state_color = MUTED
                label.configure(text=state_text, fg=state_color)
            if button:
                button.configure(
                    state="normal" if identity and not self.sending and not self.switching_mode else "disabled",
                    disabledforeground="#748091",
                )
        if hasattr(self, "profile_menu"):
            self.refresh_profiles()

    @staticmethod
    def classify_unrecognized_signal(clean_count: int, frames: int, matching: int) -> str:
        if clean_count < 48:
            return "короткая радиопомеха"
        if frames == 0 and clean_count < 160:
            return "неполный пакет"
        if frames == 0:
            return "сигнал неизвестного протокола"
        if matching == 0:
            return "повреждённый пакет без повторов"
        return "неизвестная команда"

    def poll(self):
        try:
            while True:
                kind, message = self.events.get_nowait()
                if kind == "send":
                    message = str(message)
                    self.last_user_action_at = time.monotonic()
                    self.event_var.set(message)
                    self.log(message, "TX" if not message.startswith("Ошибка") else "ERROR")
                    tx_path = self.radio.last_tx_path
                    if tx_path:
                        path_mode = tx_path.get("MODE", "?")
                        tx_pin = tx_path.get("TX", "?")
                        blocked_pin = tx_path.get("BLOCKED_TX", "?")
                        blocked_low = tx_path.get("BLOCKED_LOW") == "1"
                        self.tx_path_var.set(
                            f"Последняя передача: {path_mode} через GPIO{tx_pin}; "
                            f"другой TX GPIO{blocked_pin}={'LOW (заблокирован)' if blocked_low else 'ОШИБКА'}"
                        )
                        self.log(self.tx_path_var.get())
                    self.sending = False
                    self.event_label.configure(bg="#eaf8f1" if not message.startswith("Ошибка") else "#fff0f2", fg="#17633f" if not message.startswith("Ошибка") else RED)
                    self.refresh_command_states()
                elif kind == "mode":
                    message = str(message)
                    self.last_user_action_at = time.monotonic()
                    self.switching_mode = False
                    if message.startswith("ERROR:"):
                        failed_mode = message.split(":", 1)[1]
                        self.event_var.set(f"Не удалось включить {failed_mode}. Оставлен безопасный режим {self.mode_var.get()}.")
                        self.event_label.configure(bg="#fff0f2", fg=RED)
                        self.log(self.event_var.get())
                    else:
                        self.mode_var.set(message)
                        self.apply_mode_visual()
                        self.update_hardware_proof(self.radio.hardware_status)
                        self.event_var.set(f"Активирован радиомодуль {message}. Второй передатчик аппаратно заблокирован.")
                        self.event_label.configure(bg="#eaf8f1", fg="#17633f")
                        self.log(self.event_var.get())
                    self.apply_mode_visual()
                    self.refresh_command_states()
                elif kind == "hardware":
                    self.verify_button.configure(state="normal")
                    self.update_hardware_proof(message if isinstance(message, dict) else {})
                    self.log(self.hardware_proof_var.get())
                elif kind == "scan":
                    message = str(message)
                    self.event_var.set(message)
                    self.log(message)
                elif kind == "scan_done":
                    message = str(message)
                    self.event_var.set(message)
                    self.log(message)
                    messagebox.showinfo("Автотест завершён", message)
                elif kind == "binding":
                    message = str(message)
                    self.event_var.set(message)
                    self.log(message)
                elif kind == "binding_done":
                    message = str(message)
                    self.event_var.set(message)
                    self.log(message)
                    messagebox.showinfo("Автоматический биндинг", message)
        except queue.Empty:
            pass

        with self.radio.last_lock:
            sequence = self.radio.packet_sequence
            analysis = dict(self.radio.last_analysis)
            clean_count = len(self.radio.last_clean)
            pending = self.radio.pending_label
        if sequence != self.last_packet_sequence:
            self.last_packet_sequence = sequence
            bits = analysis.get("bits", "")
            frames = int(analysis.get("frames", 0))
            matching = int(analysis.get("matching_repeats", 0))
            decoded = len(bits) == 40 and frames > 0 and matching > 0
            signal_kind = "распознанная команда" if decoded else self.classify_unrecognized_signal(clean_count, frames, matching)
            known_codes = {0x11, 0x1E, 0x33, 0x3C, 0x55, 0xCC}
            self.signal_valid = decoded and int(bits[-8:], 2) in known_codes
            now_text = datetime.now().strftime("%H:%M:%S")
            self.last_signal_time_var.set(f"Последний сигнал: {now_text}")
            self.hex_var.set(f"HEX: {analysis.get('hex', '—') if decoded else 'не определён'}")
            self.bits_var.set(f"Биты: {bits} (40)" if decoded else f"Биты: нет распознанных данных ({len(bits)})")
            self.signal_var.set(
                f"{clean_count} импульсов · кадров {frames} · "
                f"совпало {matching} · "
                f"тайминги ≈ {analysis.get('short_us', 0)}/{analysis.get('long_us', 0)} мкс"
            )
            self.send_last_button.configure(state="normal" if self.signal_valid and not self.sending else "disabled")
            if decoded:
                self.unrecognized_streak = 0
                self.diagnostic_hint_var.set("Команда распознана. Сырые данные доступны по кнопке ниже.")
                self.log(f"Распознан пакет {analysis.get('hex', '—')}, {clean_count} импульсов.", "RX")
            elif time.monotonic() - self.last_raw_log_at >= 5:
                self.unrecognized_streak += 1
                self.diagnostic_hint_var.set(f"Классификация: {signal_kind}. Проверьте частоту или сравните запись с эталоном.")
                self.last_raw_log_at = time.monotonic()
                self.log(f"{signal_kind.capitalize()}: {clean_count} импульсов. Повторные события за 5 секунд скрыты.", "RX")
            elif not decoded:
                self.unrecognized_streak += 1
            if pending is None:
                if self.learning_target and not self.radio.learning_error:
                    learned_title = dict(COMMANDS)[self.learning_target]
                    self.event_var.set(f"Эталон «{learned_title}» успешно записан.")
                    self.learning_status_var.set(f"✓ Эталон «{learned_title}» записан и проверен")
                    self.learning_target = None
                    self.learn_button.configure(state="normal")
                    self.undo_learn_button.configure(state="normal")
                    self.event_label.configure(bg="#eaf8f1", fg="#17633f")
                elif decoded:
                    self.event_var.set(f"Сигнал пульта распознан · {analysis.get('hex', '—')} · {now_text}")
                    self.event_label.configure(bg="#eaf8f1", fg="#17633f")
                elif time.monotonic() - self.last_user_action_at >= 4:
                    if self.unrecognized_streak >= 3:
                        self.event_var.set(
                            f"RX активен · подряд не распознано сигналов: {self.unrecognized_streak}. "
                            "Если родной пульт не определяется, откройте расширенные настройки и запустите автотест частоты."
                        )
                        self.event_label.configure(bg="#fff8e8", fg="#7a4b08")
                    else:
                        self.event_var.set(f"RX активен · обнаружена {signal_kind}. Управление шторами доступно.")
                        self.event_label.configure(bg="#f6f9fc", fg="#526174")
                self.refresh_command_states()
            elif self.radio.learning_error:
                self.event_var.set(self.radio.learning_error)
                self.learning_status_var.set(f"Ошибка записи: {self.radio.learning_error}")
                self.event_label.configure(bg="#fff8e8", fg="#7a4b08")
                self.log(self.radio.learning_error)
        self.root.after(150, self.poll)

    def log(self, message: str, level: str | None = None):
        timestamp = datetime.now().strftime("%H:%M:%S")
        if level is None:
            lowered = message.lower()
            if "ошиб" in lowered or "не удалось" in lowered:
                level = "ERROR"
            elif "передач" in lowered or message.startswith("TX"):
                level = "TX"
            elif "пакет" in lowered or "сигнал" in lowered:
                level = "RX"
            else:
                level = "INFO"
        self.log_entries.append((level, timestamp, message))
        self.refresh_log_view()

    def refresh_log_view(self):
        selected = self.log_filter_var.get()
        wanted = {"Передача": "TX", "Приём": "RX", "Ошибки": "ERROR"}.get(selected)
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        for level, timestamp, message in self.log_entries:
            if wanted is None or level == wanted:
                self.log_box.insert("end", f"[{timestamp}] [{level}] {message}\n", level)
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def on_mousewheel(self, event):
        self.scroll_canvas.yview_scroll(int(-event.delta / 120), "units")

    def clear_log(self):
        if self.log_entries and not messagebox.askyesno(
            "Очистить журнал?",
            "Удалить все события из текущего журнала?",
            parent=self.root,
        ):
            return
        self.log_entries.clear()
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def close(self):
        self.root.unbind_all("<MouseWheel>")
        self.radio.close()
        self.root.destroy()


def main() -> int:
    root = tk.Tk()
    root.withdraw()
    try:
        port = choose_port(None)
        gui = CC1101Gui(root, port)
    except (RuntimeError, serial.SerialException) as error:
        messagebox.showerror("CC1101", f"Не удалось подключиться к ESP32:\n{error}")
        root.destroy()
        return 2
    root.deiconify()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
