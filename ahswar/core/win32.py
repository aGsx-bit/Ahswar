from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import shutil
import subprocess
import sys
import winreg

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
try:
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
    psapi.EmptyWorkingSet.restype = wintypes.BOOL
except OSError:
    psapi = None
try:
    dwmapi = ctypes.WinDLL("dwmapi")
except OSError:
    dwmapi = None

kernel32.GetCurrentProcess.restype = wintypes.HANDLE

kernel32.GetLogicalDrives.restype = wintypes.DWORD
kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
kernel32.GetDriveTypeW.restype = wintypes.UINT
shell32.IsUserAnAdmin.restype = wintypes.BOOL
shell32.ShellExecuteW.argtypes = [
    wintypes.HWND,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    ctypes.c_int,
]
shell32.ShellExecuteW.restype = wintypes.HINSTANCE
shell32.ShellExecuteExW.argtypes = [ctypes.c_void_p]
shell32.ShellExecuteExW.restype = wintypes.BOOL
shell32.SHFileOperationW.argtypes = [ctypes.c_void_p]
shell32.SHFileOperationW.restype = ctypes.c_int

DRIVE_FIXED = 3
DRIVE_REMOVABLE = 2
SEE_MASK_INVOKEIDLIST = 0x0000000C
FO_DELETE = 3
FOF_ALLOWUNDO = 0x0040
FOF_NOCONFIRMATION = 0x0010
FOF_SILENT = 0x0004

class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]

class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]

def is_admin() -> bool:
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False

def relaunch_as_admin(extra_args: list[str] | None = None) -> bool:
    extra = list(extra_args or [])
    if getattr(sys, "frozen", False):
        exe = sys.executable
        args = [a for a in sys.argv[1:] if a not in ("--background", "--minimized", "--elevated")] + extra
        params = " ".join(f'"{a}"' for a in args)
    else:
        exe = sys.executable
        entry = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "run_ahswar.py"))
        args = [a for a in sys.argv[1:] if a not in ("--background", "--minimized", "--elevated")] + extra
        params = f'"{entry}" ' + " ".join(f'"{a}"' for a in args)

    saved_env = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith(("_PYI_", "_MEI"))}
    try:
        ret = shell32.ShellExecuteW(None, "runas", exe, params.strip(), os.getcwd(), 1)
    finally:
        if ret <= 32:
            os.environ.update(saved_env)
    return ret > 32

def get_fixed_drives() -> tuple[str, ...]:
    mask = kernel32.GetLogicalDrives()
    drives: list[str] = []
    for i in range(26):
        if mask & (1 << i):
            root = f"{chr(65 + i)}:\\"
            dtype = kernel32.GetDriveTypeW(root)
            if dtype == DRIVE_FIXED:
                drives.append(root)
    return tuple(drives)

def open_item(path: str) -> None:
    os.startfile(os.path.normpath(path))

def open_in_explorer(path: str) -> None:
    norm = os.path.normpath(path)
    if os.path.exists(norm):
        subprocess.Popen(["explorer.exe", f"/select,{norm}"])
    else:
        parent = os.path.dirname(norm)
        if os.path.isdir(parent):
            os.startfile(parent)

def open_terminal_here(path: str) -> None:
    norm = os.path.normpath(path)
    target_dir = norm if os.path.isdir(norm) else os.path.dirname(norm)
    if not os.path.isdir(target_dir):
        return
    pwsh = shutil.which("pwsh") or shutil.which("powershell") or "cmd.exe"
    subprocess.Popen([pwsh], cwd=target_dir, creationflags=subprocess.CREATE_NEW_CONSOLE)

def show_properties(path: str) -> bool:
    norm = os.path.normpath(path)
    sei = SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
    sei.fMask = SEE_MASK_INVOKEIDLIST
    sei.lpVerb = "properties"
    sei.lpFile = norm
    sei.nShow = 1
    return bool(shell32.ShellExecuteExW(ctypes.byref(sei)))

def send_to_recycle_bin(paths: list[str]) -> bool:
    if not paths:
        return False
    joined = "\0".join(os.path.normpath(p) for p in paths) + "\0\0"
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = joined
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
    res = shell32.SHFileOperationW(ctypes.byref(op))
    return res == 0 and not op.fAnyOperationsAborted

def apply_dark_titlebar(hwnd: int, border_hex: str = "#662D91") -> None:
    if dwmapi is None or not hwnd:
        return
    try:
        dark = ctypes.c_int(1)
        for attr in (20, 19):
            dwmapi.DwmSetWindowAttribute(wintypes.HWND(hwnd), attr, ctypes.byref(dark), ctypes.sizeof(dark))
        hx = border_hex.lstrip("#")
        if len(hx) == 6:
            r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
            colorref = ctypes.c_uint32((b << 16) | (g << 8) | r)
            dwmapi.DwmSetWindowAttribute(wintypes.HWND(hwnd), 34, ctypes.byref(colorref), ctypes.sizeof(colorref))
    except Exception:
        pass

def set_app_user_model_id(app_id: str) -> None:
    try:
        shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:
        pass

_RUN_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_VALUE = "Ahswar"

def startup_command(start_minimized: bool = True) -> str:
    flag = " --background" if start_minimized else ""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"{flag}'
    entry = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "run_ahswar.py"))
    py_exe = sys.executable
    pyw_exe = py_exe[:-10] + "pythonw.exe" if py_exe.lower().endswith("python.exe") else py_exe
    launcher = pyw_exe if os.path.isfile(pyw_exe) else py_exe
    return f'"{launcher}" "{entry}"{flag}'

def is_startup_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_SUBKEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, _RUN_VALUE)
            return bool(val)
    except OSError:
        return False

def set_startup_enabled(enabled: bool, start_minimized: bool = True) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_SUBKEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, _RUN_VALUE, 0, winreg.REG_SZ, startup_command(start_minimized))
        else:
            try:
                winreg.DeleteValue(key, _RUN_VALUE)
            except FileNotFoundError:
                pass

def trim_process_memory() -> None:
    if psapi is not None:
        try:
            psapi.EmptyWorkingSet(kernel32.GetCurrentProcess())
        except Exception:
            pass
