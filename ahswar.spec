from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

a = Analysis(
    ["run_ahswar.py"],
    pathex=["."],
    binaries=[],
    datas=[("assets", "assets"), ("ahswar/core/ntfs_fast.dll", "ahswar/core")],
    hiddenimports=collect_submodules("ahswar"),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "unittest"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Ahswar",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/ahswar.ico",
)
