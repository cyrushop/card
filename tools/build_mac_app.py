#!/usr/bin/env python3
"""Builds the downloadable Mac app: OPCG-Mac.zip holding "OPCG 卡庫.app".

    python3 tools/build_mac_app.py [output.zip]     # default: dist/OPCG-Mac.zip

Runs anywhere with Python 3 (no Mac needed): the app is a plain bundle whose program is a shell
script (tools/mac/launcher.sh), with the program files in Contents/Resources/card. The icon is
made from tools/mac/icon.png when Pillow is installed.
"""
import io
import os
import plistlib
import re
import sys
import zipfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
APP = "OPCG 卡庫.app"
# What the app needs to run, update and keep itself up to date; tests, deploy files and data stay out.
INCLUDE = ["serve.py", "README.md", "app", "bot", "tools", "OPCG-Start.command", "OPCG-Phone.command", "OPCG-MakeApp.command"]
SKIP_DIRS = {"__pycache__", "data", ".git"}


def version():
    with open(os.path.join(ROOT, "app", "version.js"), encoding="utf-8") as f:
        m = re.search(r"number:\s*'([^']+)'", f.read())
    return m.group(1) if m else "1.0"


def program_files():
    """(path in the program folder, path on disk) for every file the app carries."""
    out = []
    for item in INCLUDE:
        src = os.path.join(ROOT, item)
        if os.path.isfile(src):
            out.append((item, src))
            continue
        for dirpath, dirnames, filenames in os.walk(src):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for name in sorted(filenames):
                if name.endswith((".pyc", ".part")):
                    continue
                full = os.path.join(dirpath, name)
                out.append((os.path.relpath(full, ROOT).replace(os.sep, "/"), full))
    return out


def info_plist(ver):
    return plistlib.dumps({
        "CFBundleName": "OPCG 卡庫",
        "CFBundleDisplayName": "OPCG 卡庫",
        "CFBundleIdentifier": "com.cyrushop.opcg-card",
        "CFBundleExecutable": "OPCG",
        "CFBundleIconFile": "AppIcon",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": ver,
        "CFBundleVersion": ver,
        "LSMinimumSystemVersion": "10.13",
        # Opens the window and exits: no Dock icon of its own (drag the app to the Dock to keep it there).
        "LSUIElement": True,
    })


def icns():
    try:
        from PIL import Image
    except ImportError:
        return None
    buf = io.BytesIO()
    Image.open(os.path.join(ROOT, "tools", "mac", "icon.png")).save(buf, "ICNS")
    return buf.getvalue()


def add(z, name, data, executable=False):
    info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
    info.create_system = 3  # Unix, so Finder keeps the permissions below
    info.external_attr = ((0o755 if executable else 0o644) | 0o100000) << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    z.writestr(info, data)


def build(out_path):
    ver = version()
    contents = APP + "/Contents/"
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with zipfile.ZipFile(out_path, "w") as z:
        add(z, contents + "Info.plist", info_plist(ver))
        with open(os.path.join(ROOT, "tools", "mac", "launcher.sh"), "rb") as f:
            add(z, contents + "MacOS/OPCG", f.read(), executable=True)
        icon = icns()
        if icon:
            add(z, contents + "Resources/AppIcon.icns", icon)
        for rel, src in program_files():
            with open(src, "rb") as f:
                add(z, contents + "Resources/card/" + rel, f.read(), executable=os.access(src, os.X_OK))
    return ver


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    out = argv[0] if argv else os.path.join(ROOT, "dist", "OPCG-Mac.zip")
    ver = build(out)
    print(f"已建立 {out}（OPCG 卡庫 {ver}，{os.path.getsize(out) // 1024} KB）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
