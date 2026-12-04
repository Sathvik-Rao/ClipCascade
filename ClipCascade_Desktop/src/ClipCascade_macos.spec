# -*- mode: python ; coding: utf-8 -*-

import certifi
import importlib.util
import re
import subprocess

# PyInstaller rewrites dylib paths inside the bundle. A dynamically linked
# cryptography can then resolve to Python's different OpenSSL with the same
# filename, even when imports in the unfrozen environment succeed.
rust_binding = importlib.util.find_spec('cryptography.hazmat.bindings._rust')
if rust_binding is None or not rust_binding.origin:
    raise SystemExit('cryptography Rust binding is missing; install requirements_mac.txt')
linked_libraries = subprocess.check_output(
    ['otool', '-L', rust_binding.origin], text=True
)
if re.search(r'/lib(?:ssl|crypto)[^/\s]*\.dylib', linked_libraries):
    raise SystemExit(
        'cryptography links to a shared OpenSSL library, which can collide with '
        'the bundled Python OpenSSL. Reinstall official wheels in a fresh venv: '
        'python3 -m pip install --no-cache-dir -r requirements_mac.txt\n'
        + linked_libraries
    )

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[(certifi.where(), 'certifi')],
    hiddenimports=['tkinter'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=['packaging/macos_self_test.py'],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

# One-folder bundle, not one-file. A one-file app unpacks itself into $TMPDIR
# at launch and runs from there; macOS deletes files under $TMPDIR that have
# not been read for a few days, so a client left running for days lost its
# bundled CA file and could no longer reconnect ("[Errno 2] No such file or
# directory"). A one-folder bundle runs from inside the .app instead.
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ClipCascade',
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
    icon=['../../logo/logo.icns'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='ClipCascade',
)
app = BUNDLE(
    coll,
    name='ClipCascade.app',
    icon='../../logo/logo.icns',
    bundle_identifier=None,
    info_plist={
        'LSUIElement': True,
    },
)
