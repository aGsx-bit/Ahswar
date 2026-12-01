# Ahswar

Fast local file search for Windows built with Python, PyQt6, and a native Win32 C helper (`ntfs_fast.dll`). Styled with a Royal Purple (`#662D91`) dark UI and named after the old Indo-Iranian root **aswar** (*"swift tracker"*).

Created by **Mahamad** ([`@aGsx-bit`](https://github.com/aGsx-bit)).

## Features

- **Virtual Results Table:** Handles millions of indexed paths in a compact UTF-8 byte arena with virtual `Ctrl+A` selection and smooth scrolling.
- **Native Win32 C Accelerator (`ntfs_fast.dll`):** Optional C DLL (`ahswar/core/_ntfs_fast.c`) for fast NTFS record packing and GIL-free multi-column sorting, with automatic pure-Python fallback.
- **Dual Indexing Modes:**
  - **Fast Scan + Live Watch (Standard User):** Multi-threaded `os.scandir` indexer paired with overlapped Win32 `ReadDirectoryChangesW` directory monitoring.
  - **NTFS MFT Turbo (Administrator):** Direct `FSCTL_ENUM_USN_DATA` indexing and `FSCTL_READ_USN_JOURNAL` delta updates.
- **Binary Cache:** Compressed `AHDB` snapshot stored in `%LOCALAPPDATA%\Ahswar\ahswar.db` for fast startup without re-scanning drives on every launch.
- **Search Syntax:**
  - `term1 term2`: AND match
  - `jpg|png|webp`: OR match
  - `!node_modules`: exclude term
  - `"exact phrase"`: quoted phrase
  - `*.py`, `setup_*.exe`: wildcards
  - `ext:py;js;ts`: extension filter
  - `file:` / `folder:`: files or folders only
  - `size:>10mb`, `size:empty`: size filter
  - `dm:today`, `dm:last7d`, `dm:24h`, `dm:2026-11`, `dm:>2026-01-01`: date modified filter
  - `parent:desktop`, `depth:<=2`, `len:>24`: parent folder, path depth, and filename length filters
  - `path:desktop`, `regex:^foo.*`: path and regex matching
- **Desktop Integration:** System tray minimize/restore, single-instance IPC pipe, optional Windows startup (`--background`), CSV/JSON/EFU export, Recycle Bin, Properties, and Open Terminal Here.
- **Theme Support:** Dark theme with Royal Purple (`#662D91`) default accent and custom hex support under `Tools -> Options`.

## Quick Start

```powershell
git clone https://github.com/aGsx-bit/Ahswar.git
cd Ahswar
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run_ahswar.py
```

## Build Standalone EXE

```powershell
.\build.bat
```

Outputs `dist\Ahswar.exe` via PyInstaller (`ntfs_fast.dll` is recompiled automatically if `gcc` is on `PATH`).

## Running Tests

```powershell
pytest
```

## License

MIT - see [LICENSE](LICENSE).
