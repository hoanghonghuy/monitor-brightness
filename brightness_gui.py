#!/usr/bin/env python3
"""GUI điều chỉnh độ sáng màn hình ngoài qua ddcutil (không block UI)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

APPLY_DEBOUNCE_MS = 700


def _resolve_ddcutil() -> Path:
    home_bin = Path.home() / ".local/bin/ddcutil-run"
    found = shutil.which("ddcutil-run")
    if found:
        return Path(found)
    return home_bin


DDCUTIL = _resolve_ddcutil()
CACHE_DIR = Path.home() / ".config/monitor-brightness"
DISPLAY_CACHE = CACHE_DIR / "displays.json"
_ddc_lock = threading.Lock()


@dataclass
class DisplayInfo:
    number: int
    connector: str
    monitor: str


def run_ddcutil(*args: str) -> str:
    with _ddc_lock:
        cmd = [str(DDCUTIL), *args]
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        stderr = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(stderr or f"Lệnh thất bại: {' '.join(cmd)}")
    return result.stdout


def parse_detect(text: str) -> list[DisplayInfo]:
    displays: list[DisplayInfo] = []
    current: DisplayInfo | None = None

    for line in text.splitlines():
        match = re.match(r"Display\s+(\d+)", line.strip())
        if match:
            if current is not None:
                displays.append(current)
            current = DisplayInfo(int(match.group(1)), "", "")
            continue
        if current is None:
            continue
        if "DRM connector:" in line:
            current.connector = line.split(":", 1)[1].strip()
        elif line.strip().startswith("Monitor:"):
            current.monitor = line.split(":", 1)[1].strip()

    if current is not None:
        displays.append(current)

    return displays


def load_cached_displays() -> list[DisplayInfo]:
    if not DISPLAY_CACHE.exists():
        return []
    try:
        raw = json.loads(DISPLAY_CACHE.read_text())
        return [
            DisplayInfo(int(item["number"]), item.get("connector", ""), item.get("monitor", ""))
            for item in raw
        ]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return []


def save_cached_displays(displays: list[DisplayInfo]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    payload = [
        {"number": d.number, "connector": d.connector, "monitor": d.monitor}
        for d in displays
    ]
    DISPLAY_CACHE.write_text(json.dumps(payload, indent=2))


def detect_displays() -> list[DisplayInfo]:
    displays = parse_detect(run_ddcutil("detect", "--brief"))
    if displays:
        save_cached_displays(displays)
    return displays


def get_brightness(display: int) -> int:
    output = run_ddcutil("--display", str(display), "getvcp", "10", "--brief")
    parts = output.split()
    if len(parts) < 4:
        raise RuntimeError(f"Không đọc được độ sáng màn {display}: {output.strip()}")
    return int(parts[3])


def set_brightness(display: int, value: int) -> None:
    value = max(0, min(100, value))
    run_ddcutil("--display", str(display), "setvcp", "10", str(value))


def run_in_thread(work, on_done) -> None:
    def worker() -> None:
        try:
            result = work()
            GLib.idle_add(on_done, result, None)
        except Exception as exc:  # noqa: BLE001 — hiển thị lỗi DDC cho user
            GLib.idle_add(on_done, None, exc)

    threading.Thread(target=worker, daemon=True).start()


class DisplayRow:
    def __init__(self, info: DisplayInfo, on_applied) -> None:
        self.info = info
        self.on_applied = on_applied
        self._block = False
        self._applying = False
        self._debounce_id: int | None = None

        label_text = info.connector or f"Display {info.number}"
        if info.monitor:
            label_text = f"{label_text} — {info.monitor}"

        self.label = Gtk.Label(label=label_text, xalign=0)
        self.value_label = Gtk.Label(label="—%", xalign=1)

        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.scale.set_hexpand(True)
        self.scale.set_draw_value(False)
        self.scale.connect("value-changed", self._on_value_changed)

        # drag-end hoạt động ổn định hơn GestureClick trên Gtk.Scale
        drag = Gtk.GestureDrag()
        drag.connect("drag-end", self._on_drag_end)
        self.scale.add_controller(drag)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.append(self.label)
        header.append(self.value_label)

        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.box.append(header)
        self.box.append(self.scale)

    def set_value(self, value: int, apply_now: bool = False, from_sync: bool = False) -> None:
        self._block = True
        self.scale.set_value(value)
        self.value_label.set_text(f"{value}%")
        self._block = False
        if apply_now:
            self._apply(value, from_sync=from_sync)

    def get_value(self) -> int:
        return int(self.scale.get_value())

    def _on_value_changed(self, _scale) -> None:
        if self._block:
            return
        value = int(self.scale.get_value())
        self.value_label.set_text(f"{value}%")
        if self._debounce_id is not None:
            GLib.source_remove(self._debounce_id)
        self._debounce_id = GLib.timeout_add(
            APPLY_DEBOUNCE_MS, self._debounced_apply, value
        )

    def _debounced_apply(self, value: int) -> int:
        self._debounce_id = None
        self._apply(value)
        return GLib.SOURCE_REMOVE

    def _on_drag_end(self, _gesture, _offset_x, _offset_y) -> None:
        if self._block or self._applying:
            return
        if self._debounce_id is not None:
            GLib.source_remove(self._debounce_id)
            self._debounce_id = None
        self._apply(int(self.scale.get_value()))

    def _apply(self, value: int, from_sync: bool = False) -> None:
        if self._applying:
            return
        self._applying = True
        display = self.info.number
        run_in_thread(
            lambda: set_brightness(display, value),
            lambda _result, error: self._on_apply_done(display, value, error, from_sync),
        )

    def _on_apply_done(
        self, display: int, value: int, error: Exception | None, from_sync: bool
    ) -> None:
        self._applying = False
        self.on_applied(display, value, str(error) if error else None, from_sync)


class BrightnessApp(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id="local.monitor-brightness")
        self.rows: list[DisplayRow] = []
        self.sync_enabled = False
        self.status_label: Gtk.Label | None = None
        self.window: Gtk.ApplicationWindow | None = None
        self._load_errors = 0

    def do_activate(self) -> None:
        self.window = Gtk.ApplicationWindow(application=self, title="Độ sáng màn hình")
        self.window.set_default_size(520, 360)

        displays = load_cached_displays()
        if not displays:
            displays = [
                DisplayInfo(1, "card1-HDMI-A-3", "HDMI"),
                DisplayInfo(2, "card1-DP-2", "DP"),
            ]

        self._build_ui(displays)
        self.window.present()

        run_in_thread(detect_displays, self._on_detect_done)
        for row in self.rows:
            self._load_brightness(row)

    def _build_ui(self, displays: list[DisplayInfo]) -> None:
        content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            margin_top=16,
            margin_bottom=16,
            margin_start=16,
            margin_end=16,
        )

        title = Gtk.Label(label="Điều chỉnh độ sáng (ddcutil)", xalign=0)
        title.add_css_class("title-4")
        content.append(title)

        hint = Gtk.Label(
            label="Kéo slider (tự áp dụng sau ~0.7s) hoặc bấm Áp dụng / +/-.",
            xalign=0,
            wrap=True,
        )
        hint.add_css_class("dim-label")
        content.append(hint)

        sync_switch = Gtk.Switch(active=False)
        sync_switch.connect("state-set", self._on_sync_toggle)
        sync_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sync_box.append(Gtk.Label(label="Đồng bộ cả 2 màn", xalign=0))
        sync_box.append(sync_switch)
        content.append(sync_box)

        for info in displays:
            row = DisplayRow(info, self._on_display_applied)
            row.set_value(50)
            self.rows.append(row)
            content.append(row.box)

        button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, homogeneous=True)
        minus_btn = Gtk.Button(label="Giảm 10%")
        minus_btn.connect("clicked", lambda *_: self._step_all(-10))
        plus_btn = Gtk.Button(label="Tăng 10%")
        plus_btn.connect("clicked", lambda *_: self._step_all(10))
        apply_btn = Gtk.Button(label="Áp dụng")
        apply_btn.connect("clicked", self._on_apply_all)
        refresh_btn = Gtk.Button(label="Đọc lại")
        refresh_btn.connect("clicked", self._on_refresh)
        button_box.append(minus_btn)
        button_box.append(plus_btn)
        button_box.append(apply_btn)
        button_box.append(refresh_btn)
        content.append(button_box)

        self.status_label = Gtk.Label(label="Đang đọc độ sáng…", xalign=0)
        self.status_label.add_css_class("dim-label")
        content.append(self.status_label)

        if self.window:
            self.window.set_child(content)

    def _on_detect_done(self, displays: list[DisplayInfo] | None, error: Exception | None) -> None:
        if error:
            if self.status_label:
                self.status_label.set_text(f"Detect: {error}")
            return
        if not displays or len(displays) != len(self.rows):
            return
        for row, info in zip(self.rows, displays, strict=False):
            row.info.connector = info.connector
            row.info.monitor = info.monitor
            label_text = info.connector or f"Display {info.number}"
            if info.monitor:
                label_text = f"{label_text} — {info.monitor}"
            row.label.set_text(label_text)

    def _load_brightness(self, row: DisplayRow) -> None:
        display = row.info.number
        run_in_thread(
            lambda: get_brightness(display),
            lambda value, error: self._on_brightness_loaded(row, value, error),
        )

    def _on_brightness_loaded(
        self, row: DisplayRow, value: int | None, error: Exception | None
    ) -> None:
        if error is not None:
            self._load_errors += 1
            if self.status_label:
                self.status_label.set_text(f"Màn {row.info.number}: {error}")
            return
        if value is not None:
            row.set_value(value)
        if self.status_label and self._load_errors == 0:
            self.status_label.set_text("Sẵn sàng")

    def _on_sync_toggle(self, switch, _state) -> bool:
        self.sync_enabled = switch.get_active()
        return False

    def _on_display_applied(
        self, display: int, value: int, error: str | None, from_sync: bool
    ) -> None:
        if error:
            if self.status_label:
                self.status_label.set_text(f"Màn {display}: {error}")
            return

        if self.sync_enabled and not from_sync:
            for row in self.rows:
                if row.info.number != display:
                    row.set_value(value, apply_now=True, from_sync=True)

        if self.status_label:
            self.status_label.set_text(f"Màn {display} → {value}%")

    def _on_apply_all(self, _button) -> None:
        for row in self.rows:
            row._apply(row.get_value())

    def _on_refresh(self, _button) -> None:
        self._load_errors = 0
        if self.status_label:
            self.status_label.set_text("Đang đọc lại…")
        for row in self.rows:
            self._load_brightness(row)

    def _step_all(self, delta: int) -> None:
        for row in self.rows:
            value = max(0, min(100, row.get_value() + delta))
            row.set_value(value, apply_now=True)


def main() -> None:
    if not DDCUTIL.exists():
        raise SystemExit(
            f"Không tìm thấy ddcutil-run tại {DDCUTIL}. Chạy: install.sh"
        )
    app = BrightnessApp()
    app.run(None)


if __name__ == "__main__":
    main()
