from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .win32 import get_fixed_drives

def config_path() -> Path:
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    folder = Path(local_app) / "Ahswar"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "settings.json"

_V2_DEFAULT_EXCLUDES = [
    "$Recycle.Bin",
    "System Volume Information",
    "Windows\\WinSxS",
    "Windows\\Installer",
    "Windows\\servicing",
    "Microsoft\\Windows\\Containers",
    "AppData\\Local\\Temp",
]

@dataclass
class AppSettings:
    accent_color: str = "#662D91"
    drives: list[str] = field(default_factory=lambda: list(get_fixed_drives()))
    excludes: list[str] = field(default_factory=lambda: list(_V2_DEFAULT_EXCLUDES))
    prefer_ntfs_mft: bool = True
    minimize_to_tray: bool = True
    start_with_windows: bool = False
    start_in_background: bool = True
    show_filter_bar: bool = True
    show_status_bar: bool = True
    match_case: bool = False
    match_whole_word: bool = False
    match_path: bool = False
    use_regex: bool = False
    last_filter: str = "Everything"
    bookmarks: list[dict[str, str]] = field(default_factory=list)
    config_version: int = 2

    def save(self) -> None:
        p = config_path()
        p.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    @classmethod
    def load(cls) -> "AppSettings":
        p = config_path()
        if not p.is_file():
            cfg = cls()
            cfg.save()
            return cfg
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            defaults = cls()
            for key, val in data.items():
                if hasattr(defaults, key):
                    setattr(defaults, key, val)
            if not defaults.drives:
                defaults.drives = list(get_fixed_drives())
            if data.get("config_version", 1) < 2:
                lowered = {e.lower() for e in defaults.excludes}
                for item in _V2_DEFAULT_EXCLUDES:
                    if item.lower() not in lowered:
                        defaults.excludes.append(item)
                defaults.config_version = 2
                defaults.save()
            return defaults
        except Exception:
            return cls()
