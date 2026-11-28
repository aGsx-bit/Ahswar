from __future__ import annotations

from PyQt6.QtGui import QColor

ACCENT_PRESETS: list[tuple[str, str]] = [
    ("Royal Purple (Default)", "#662D91"),
    ("Electric Violet", "#8B5CF6"),
    ("Cyber Cyan", "#0891B2"),
    ("Crimson", "#DC2626"),
    ("Emerald", "#059669"),
]

def _mix(hex_a: str, hex_b: str, t: float) -> str:
    ca = QColor(hex_a)
    cb = QColor(hex_b)
    r = int(ca.red() + (cb.red() - ca.red()) * t)
    g = int(ca.green() + (cb.green() - ca.green()) * t)
    b = int(ca.blue() + (cb.blue() - ca.blue()) * t)
    return f"#{r:02x}{g:02x}{b:02x}"

def build_stylesheet(accent: str = "#662D91") -> str:
    base_accent = accent if QColor(accent).isValid() else "#662D91"
    accent_hover = _mix(base_accent, "#FFFFFF", 0.16)
    accent_bright = _mix(base_accent, "#FFFFFF", 0.34)
    accent_soft = _mix(base_accent, "#0B0B10", 0.62)
    accent_row = _mix(base_accent, "#0B0B10", 0.45)

    return f"""
QMainWindow, QDialog {{
    background-color: #09090D;
    color: #EAE8F2;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}}

QMenuBar {{
    background-color: #0D0C12;
    color: #CFCBD9;
    border-bottom: 1px solid #1C1A26;
    padding: 2px 6px;
}}
QMenuBar::item {{
    background: transparent;
    padding: 4px 9px;
    border-radius: 4px;
}}
QMenuBar::item:selected {{
    background-color: {accent_soft};
    color: #FFFFFF;
}}
QMenu {{
    background-color: #111018;
    color: #EAE8F2;
    border: 1px solid #292538;
    padding: 5px;
}}
QMenu::item {{
    padding: 6px 26px 6px 14px;
    border-radius: 4px;
}}
QMenu::item:selected {{
    background-color: {base_accent};
    color: #FFFFFF;
}}
QMenu::separator {{
    height: 1px;
    background: #232030;
    margin: 4px 8px;
}}

QWidget#SearchBarWrap {{
    background-color: #0D0C13;
    border-bottom: 1px solid #1E1B2B;
}}

QLineEdit#SearchInput {{
    background-color: #13121B;
    color: #F6F4FB;
    border: 1px solid #2A253A;
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 13px;
    selection-background-color: {base_accent};
}}
QLineEdit#SearchInput:focus {{
    border: 1.5px solid {accent_bright};
    background-color: #151420;
}}

QPushButton.FlagBtn {{
    background-color: #14131E;
    color: #9D97B0;
    border: 1px solid #262235;
    border-radius: 5px;
    padding: 4px 8px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton.FlagBtn:hover {{
    border-color: {accent_hover};
    color: #FFFFFF;
}}
QPushButton.FlagBtn:checked {{
    background-color: {base_accent};
    border-color: {accent_bright};
    color: #FFFFFF;
}}

QComboBox {{
    background-color: #14131E;
    color: #EAE8F2;
    border: 1px solid #262235;
    border-radius: 6px;
    padding: 6px 12px;
    min-width: 112px;
    font-size: 12px;
    font-weight: 600;
}}
QComboBox:hover {{
    border-color: {accent_hover};
}}
QComboBox::drop-down {{
    border: none;
    width: 20px;
}}
QComboBox QAbstractItemView {{
    background-color: #121119;
    color: #EAE8F2;
    border: 1px solid {base_accent};
    selection-background-color: {base_accent};
    outline: 0;
}}

QTableView#ResultsTable {{
    background-color: #09090D;
    alternate-background-color: #0D0C14;
    color: #E7E4F0;
    gridline-color: transparent;
    border: none;
    selection-background-color: transparent;
    selection-color: #E7E4F0;
    outline: 0;
}}
QTableView#ResultsTable::item {{
    padding: 1px 6px;
    border: none;
}}

QHeaderView::section {{
    background-color: #100F17;
    color: #B4AEC7;
    border: none;
    border-right: 1px solid #1E1C2A;
    border-bottom: 1px solid #252234;
    padding: 6px 8px;
    font-size: 12px;
    font-weight: 600;
}}
QHeaderView::section:hover {{
    background-color: #181624;
    color: #FFFFFF;
}}

QScrollBar:vertical {{
    background: #0B0A10;
    width: 11px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: #2C2740;
    min-height: 28px;
    border-radius: 5px;
    margin: 2px;
}}
QScrollBar::handle:vertical:hover {{
    background: {base_accent};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar:horizontal {{
    background: #0B0A10;
    height: 11px;
}}
QScrollBar::handle:horizontal {{
    background: #2C2740;
    min-width: 28px;
    border-radius: 5px;
    margin: 2px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {base_accent};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0;
}}

QStatusBar {{
    background-color: #0D0C12;
    color: #A7A1BA;
    border-top: 1px solid #1D1A28;
    font-size: 12px;
}}
QStatusBar::item {{
    border: none;
}}

QPushButton#ModeBtn {{
    background-color: {accent_soft};
    color: #F2ECFA;
    border: 1px solid {base_accent};
    border-radius: 4px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#ModeBtn:hover {{
    background-color: {base_accent};
    color: #FFFFFF;
}}

QPushButton.PrimaryBtn {{
    background-color: {base_accent};
    color: #FFFFFF;
    border: 1px solid {accent_bright};
    border-radius: 6px;
    padding: 6px 16px;
    font-weight: 600;
}}
QPushButton.PrimaryBtn:hover {{
    background-color: {accent_hover};
}}

QPushButton.SecondaryBtn {{
    background-color: #161521;
    color: #DDD9EA;
    border: 1px solid #2A263C;
    border-radius: 6px;
    padding: 6px 14px;
}}
QPushButton.SecondaryBtn:hover {{
    border-color: {accent_hover};
    color: #FFFFFF;
}}

QGroupBox {{
    border: 1px solid #232033;
    border-radius: 7px;
    margin-top: 12px;
    padding: 12px;
    font-weight: 600;
    color: #DCD7EA;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 6px;
}}

QListWidget, QLineEdit {{
    background-color: #13121B;
    color: #EAE8F2;
    border: 1px solid #292539;
    border-radius: 5px;
    padding: 4px 8px;
}}
QCheckBox {{
    color: #DEDAE9;
    spacing: 8px;
}}
QCheckBox::indicator {{
    width: 15px;
    height: 15px;
    border-radius: 4px;
    border: 1px solid #3A3550;
    background: #14131D;
}}
QCheckBox::indicator:checked {{
    background: {base_accent};
    border-color: {accent_bright};
}}
"""
