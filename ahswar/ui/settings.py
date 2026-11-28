from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
)

from ..core.settings import AppSettings
from ..core.win32 import get_fixed_drives, is_startup_enabled, set_startup_enabled
from .theme import ACCENT_PRESETS

class SettingsDialog(QDialog):
    def __init__(self, settings: AppSettings, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Ahswar Options")
        self.setMinimumSize(540, 560)
        self._settings = settings
        self._selected_accent = settings.accent_color
        self._drive_checks: dict[str, QCheckBox] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(12)

        theme_box = QGroupBox("Appearance & Accent Color")
        theme_lay = QVBoxLayout(theme_box)

        preset_row = QHBoxLayout()
        for label, hex_val in ACCENT_PRESETS:
            btn = QPushButton(label.split(" ")[0])
            btn.setToolTip(f"{label} ({hex_val})")
            btn.setStyleSheet(
                f"background-color: {hex_val}; color: #FFFFFF; border-radius: 5px; padding: 5px 10px; font-weight: 600;"
            )
            btn.clicked.connect(lambda _=False, h=hex_val: self._set_accent(h))
            preset_row.addWidget(btn)

        custom_btn = QPushButton("Custom...")
        custom_btn.setProperty("class", "SecondaryBtn")
        custom_btn.clicked.connect(self._pick_custom_color)
        preset_row.addWidget(custom_btn)
        theme_lay.addLayout(preset_row)

        hex_row = QHBoxLayout()
        hex_row.addWidget(QLabel("Active Hex:"))
        self._accent_input = QLineEdit(self._selected_accent)
        self._accent_input.setMaxLength(7)
        self._accent_input.textChanged.connect(self._on_hex_typed)
        hex_row.addWidget(self._accent_input)
        self._accent_swatch = QLabel("  ")
        self._accent_swatch.setFixedSize(28, 24)
        self._refresh_swatch()
        hex_row.addWidget(self._accent_swatch)
        theme_lay.addLayout(hex_row)
        root.addWidget(theme_box)

        drives_box = QGroupBox("Indexed Drives")
        drives_lay = QHBoxLayout(drives_box)
        available = sorted(set(get_fixed_drives()) | set(self._settings.drives))
        for drv in available:
            cb = QCheckBox(drv)
            cb.setChecked(drv in self._settings.drives)
            self._drive_checks[drv] = cb
            drives_lay.addWidget(cb)
        drives_lay.addStretch(1)
        root.addWidget(drives_box)

        excl_box = QGroupBox("Excluded Folder Substrings")
        excl_lay = QVBoxLayout(excl_box)
        self._excl_list = QListWidget()
        for ex in self._settings.excludes:
            self._excl_list.addItem(ex)
        excl_lay.addWidget(self._excl_list)

        excl_btns = QHBoxLayout()
        add_btn = QPushButton("Add Exclusion")
        add_btn.setProperty("class", "SecondaryBtn")
        add_btn.clicked.connect(self._add_exclusion)
        rem_btn = QPushButton("Remove Selected")
        rem_btn.setProperty("class", "SecondaryBtn")
        rem_btn.clicked.connect(self._remove_exclusion)
        excl_btns.addWidget(add_btn)
        excl_btns.addWidget(rem_btn)
        excl_btns.addStretch(1)
        excl_lay.addLayout(excl_btns)
        root.addWidget(excl_box)

        beh_box = QGroupBox("Behavior & Indexing")
        beh_lay = QVBoxLayout(beh_box)
        self._startup_cb = QCheckBox("Start Ahswar on system startup")
        self._startup_cb.setChecked(self._settings.start_with_windows or is_startup_enabled())
        self._bg_boot_cb = QCheckBox("Start minimized in background (system tray) on startup")
        self._bg_boot_cb.setChecked(self._settings.start_in_background)
        self._ntfs_cb = QCheckBox("Use direct NTFS MFT + USN Journal automatically when running as Admin")
        self._ntfs_cb.setChecked(self._settings.prefer_ntfs_mft)
        self._tray_cb = QCheckBox("Minimize to system tray on close")
        self._tray_cb.setChecked(self._settings.minimize_to_tray)
        beh_lay.addWidget(self._startup_cb)
        beh_lay.addWidget(self._bg_boot_cb)
        beh_lay.addWidget(self._ntfs_cb)
        beh_lay.addWidget(self._tray_cb)
        root.addWidget(beh_box)

        actions = QHBoxLayout()
        actions.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setProperty("class", "SecondaryBtn")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save & Apply")
        save_btn.setProperty("class", "PrimaryBtn")
        save_btn.clicked.connect(self._save_and_accept)
        actions.addWidget(cancel_btn)
        actions.addWidget(save_btn)
        root.addLayout(actions)

    def _set_accent(self, hex_val: str) -> None:
        self._selected_accent = hex_val.upper()
        self._accent_input.setText(self._selected_accent)
        self._refresh_swatch()

    def _on_hex_typed(self, text: str) -> None:
        if QColor(text).isValid():
            self._selected_accent = text.upper()
            self._refresh_swatch()

    def _refresh_swatch(self) -> None:
        self._accent_swatch.setStyleSheet(
            f"background-color: {self._selected_accent}; border: 1px solid #444; border-radius: 4px;"
        )

    def _pick_custom_color(self) -> None:
        chosen = QColorDialog.getColor(QColor(self._selected_accent), self, "Select Accent Color")
        if chosen.isValid():
            self._set_accent(chosen.name())

    def _add_exclusion(self) -> None:
        text, ok = QInputDialog.getText(self, "Add Exclusion", "Folder name or relative path substring:")
        if ok and text.strip():
            self._excl_list.addItem(text.strip())

    def _remove_exclusion(self) -> None:
        row = self._excl_list.currentRow()
        if row >= 0:
            self._excl_list.takeItem(row)

    def _save_and_accept(self) -> None:
        chosen_drives = [drv for drv, cb in self._drive_checks.items() if cb.isChecked()]
        if chosen_drives:
            self._settings.drives = chosen_drives
        self._settings.excludes = [self._excl_list.item(i).text() for i in range(self._excl_list.count())]
        if QColor(self._selected_accent).isValid():
            self._settings.accent_color = self._selected_accent
        self._settings.prefer_ntfs_mft = self._ntfs_cb.isChecked()
        self._settings.minimize_to_tray = self._tray_cb.isChecked()
        self._settings.start_with_windows = self._startup_cb.isChecked()
        self._settings.start_in_background = self._bg_boot_cb.isChecked()
        set_startup_enabled(self._settings.start_with_windows, self._settings.start_in_background)
        self._settings.save()
        self.accept()
