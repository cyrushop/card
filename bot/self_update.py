#!/usr/bin/env python3
"""Program update for the computer version: checks GitHub for a newer version of this app and,
when asked, replaces the program files with it. Your data (the data/ folder: collection, card
list, pictures, prices) is never touched.

    python3 bot/self_update.py --check   # show this version and the latest one
    python3 bot/self_update.py           # update to the latest version

Standard library only.
"""
import argparse
import io
import os
import re
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import net  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
REPO = "cyrushop/card"
VERSION_URL = f"https://raw.githubusercontent.com/{REPO}/main/app/version.js"
ZIP_URL = f"https://github.com/{REPO}/archive/refs/heads/main.zip"
VERSION_RE = re.compile(r"number:\s*'([^']+)'.*?date:\s*'([^']+)'", re.S)
KEEP = ("data/", ".git/")  # never written by an update


def parse_version(text):
    """version.js text -> ('1.35', '2026-11-25'), or ('', '') when it cannot be read."""
    m = VERSION_RE.search(text or "")
    return (m.group(1), m.group(2)) if m else ("", "")


def version_key(number):
    """'1.35' -> (1, 35), for comparing versions."""
    return tuple(int(p) for p in re.findall(r"\d+", number or "")) or (0,)


def local_version(root=ROOT):
    try:
        with open(os.path.join(root, "app", "version.js"), encoding="utf-8") as f:
            return parse_version(f.read())
    except OSError:
        return ("", "")


def program_files(zip_bytes):
    """The files in a GitHub archive (card-main/...), as {relative path: (bytes, unix mode)}.
    Skips the data folder and anything that would land outside the program folder."""
    out = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        for info in z.infolist():
            if info.is_dir() or "/" not in info.filename:
                continue
            rel = info.filename.split("/", 1)[1]
            parts = rel.split("/")
            if not rel or rel.startswith(KEEP) or rel.startswith("/") or ".." in parts or "\\" in rel:
                continue
            mode = (info.external_attr >> 16) & 0o777
            out[rel] = (z.read(info), mode)
    return out


def install(files, root=ROOT):
    """Write the files into the program folder (each written whole, then put in place).
    Returns the paths that changed."""
    changed = []
    for rel, (data, mode) in sorted(files.items()):
        path = os.path.join(root, *rel.split("/"))
        try:
            with open(path, "rb") as f:
                if f.read() == data:
                    continue
        except OSError:
            pass
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        if mode & 0o111:
            os.chmod(tmp, 0o755)
        os.replace(tmp, path)
        changed.append(rel)
    return changed


def main(argv=None, root=ROOT):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="only show whether a newer version exists")
    ap.add_argument("--force", action="store_true", help="update even a folder that is a git checkout")
    args = ap.parse_args(argv)

    here, here_date = local_version(root)
    latest, latest_date = parse_version(net.get(VERSION_URL, delay=0))
    if not latest:
        print("讀不到最新版本號，請稍後再試。", file=sys.stderr)
        return 1
    newer = version_key(latest) > version_key(here)
    print(f"目前版本：{here or '未知'}（{here_date or '-'}）")
    print(f"最新版本：{latest}（{latest_date}）")
    if args.check:
        print("更新結果：" + (f"有新版本 {latest}，按「更新程式」即可更新。" if newer else "已是最新版本。"))
        return 0
    if not newer:
        print("更新結果：已是最新版本，不用更新。")
        return 0
    if os.path.isdir(os.path.join(root, ".git")) and not args.force:
        print("這個資料夾是 git 程式庫，請用 git pull 更新（以免覆蓋未提交的改動）。", file=sys.stderr)
        return 2
    print(f"下載 {ZIP_URL}")
    files = program_files(net.get(ZIP_URL, delay=0, binary=True))
    if "app/version.js" not in files or "serve.py" not in files:
        print("下載的檔案不完整，沒有更新。", file=sys.stderr)
        return 1
    changed = install(files, root)
    restart = any(p == "serve.py" for p in changed)
    print(f"更新結果：已由 {here or '未知'} 更新至 {latest}（{len(changed)} 個檔案）。"
          + ("請關閉並重新開啟程式。" if restart else "重新整理頁面即可使用。"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as e:  # network problems: one clear line instead of a traceback
        print(f"\nError: {e}", file=sys.stderr)
        sys.exit(1)
