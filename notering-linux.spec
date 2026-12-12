# Linux one-file build. Keep GTK's bundled resources small; the target still
# needs GTK 4 runtime libraries installed by the host distribution.
import os

project_dir = SPECPATH

a = Analysis(
    [os.path.join(project_dir, "notering.py")],
    pathex=[project_dir],
    binaries=[],
    datas=[],
    hiddenimports=["notering_gtk"],
    hookspath=[],
    hooksconfig={
        "gi": {
            "icons": ["Adwaita"],
            "themes": ["Adwaita"],
            "languages": ["en"],
            "module-versions": {"Gtk": "4.0", "Gdk": "4.0"},
        }
    },
    runtime_hooks=[],
    excludes=["tkinter", "_tkinter"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Notering",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
