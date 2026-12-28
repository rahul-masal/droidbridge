# PyInstaller spec for droidbridge -> a single self-contained executable.
# Build:  pyinstaller droidbridge.spec   (output in ./dist)
# The embedded web UI is pure Python strings, so no data files are needed.

block_cipher = None

a = Analysis(
    ['droidbridge_launcher.py'],
    pathex=['.'],
    binaries=[],
    datas=[],
    hiddenimports=[
        'droidbridge', 'droidbridge.cli', 'droidbridge.core', 'droidbridge.acquire',
        'droidbridge.apps', 'droidbridge.scan', 'droidbridge.mirror', 'droidbridge.webui',
        'droidbridge.util',
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=['tkinter', 'test', 'unittest'],
    cipher=block_cipher,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz, a.scripts, a.binaries, a.zipfiles, a.datas, [],
    name='droidbridge',
    debug=False,
    strip=False,
    upx=True,
    console=True,
)
