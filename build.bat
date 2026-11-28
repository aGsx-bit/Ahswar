@echo off
setlocal
if exist .venv\Scripts\activate.bat call .venv\Scripts\activate.bat
where gcc >nul 2>&1 && (
    gcc -O3 -shared -Wall -Wextra -Werror -static-libgcc ahswar\core\_ntfs_fast.c -o ahswar\core\ntfs_fast.dll -lkernel32 -luser32
    if errorlevel 1 exit /b 1
)
python -c "from pathlib import Path; from ahswar.ui.icons import export_icon_assets; export_icon_assets(Path('assets'), '#662D91')"
if errorlevel 1 exit /b 1
pyinstaller --clean --noconfirm ahswar.spec
if errorlevel 1 exit /b 1
echo Built dist\Ahswar.exe
