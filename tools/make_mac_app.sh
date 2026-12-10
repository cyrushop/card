#!/bin/bash
# Builds "OPCG 卡庫.app" in ~/Applications: a Mac app that starts this program's local server
# (serve.py, with your data in this folder's data/) and opens it in an app window.
#   * Google Chrome installed: a window of its own (no tabs or address bar).
#   * Otherwise: a tab in your default browser.
# Quitting the app (Dock → 結束) stops the server. Run this again after moving this folder.
# Needs macOS (osacompile, sips and iconutil come with it) and Python 3.9 or later.

cd "$(dirname "$0")/.." || exit 1
ROOT="$(pwd)"
APP="$HOME/Applications/OPCG 卡庫.app"

if ! command -v osacompile >/dev/null 2>&1; then
  echo "這個腳本只可以在 Mac 上執行。"; exit 1
fi

# Python 3.9 or later, by its full path (apps do not see the Terminal's PATH).
PY=""
for p in python3 /usr/local/bin/python3 /opt/homebrew/bin/python3 /usr/bin/python3; do
  if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
    PY="$(command -v "$p")"; break
  fi
done
if [ -z "$PY" ]; then
  echo "找不到 Python 3（需要 3.9 或以上版本）。請先按兩下 OPCG-Start.command，它會說明安裝方法。"; exit 1
fi

# Card pictures compressed (asked once).
. tools/mac_pillow.sh && offer_pillow "$PY"

# Text for an AppleScript string: escape \ and ".
as_str() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
cat > "$TMP/opcg.applescript" <<EOF
-- OPCG 卡庫: starts the local server when needed and opens the app window.
property serverPID : ""
property appRoot : "$(as_str "$ROOT")"
property pythonPath : "$(as_str "$PY")"
property appURL : "http://localhost:8765/app/"

on run
	if not serverUp() then
		set serverPID to do shell script "cd " & quoted form of appRoot & " && mkdir -p data && { nohup " & quoted form of pythonPath & " -u serve.py --port 8765 > data/app-server.log 2>&1 < /dev/null & echo \$!; }"
		repeat 40 times
			if serverUp() then exit repeat
			delay 0.25
		end repeat
	end if
	if serverUp() then
		openWindow()
	else
		display dialog "OPCG 卡庫未能啟動。請查看 data/app-server.log，或按兩下 OPCG-Start.command 查看原因。" buttons {"好"} default button 1 with icon caution
	end if
end run

on reopen
	openWindow()
end reopen

on quit
	if serverPID is not "" then
		try
			do shell script "kill " & serverPID & " >/dev/null 2>&1 || true"
		end try
		set serverPID to ""
	end if
	continue quit
end quit

on serverUp()
	try
		do shell script "curl -s -o /dev/null --max-time 1 " & quoted form of appURL
		return true
	on error
		return false
	end try
end serverUp

on openWindow()
	set chrome to "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
	try
		do shell script "test -x " & quoted form of chrome
		do shell script quoted form of chrome & " --app=" & quoted form of appURL & " >/dev/null 2>&1 &"
	on error
		open location appURL
	end try
end openWindow
EOF

mkdir -p "$HOME/Applications"
rm -rf "$APP"
if ! osacompile -s -o "$APP" "$TMP/opcg.applescript"; then
  echo "未能建立 App（osacompile 出錯）。"; exit 1
fi

# Icon: tools/mac/icon.png -> applet.icns (skipped quietly if the tools are missing).
if command -v sips >/dev/null 2>&1 && command -v iconutil >/dev/null 2>&1; then
  SET="$TMP/icon.iconset"; mkdir -p "$SET"
  for s in 16 32 128 256 512; do
    sips -z $s $s tools/mac/icon.png --out "$SET/icon_${s}x${s}.png" >/dev/null 2>&1
    sips -z $((s * 2)) $((s * 2)) tools/mac/icon.png --out "$SET/icon_${s}x${s}@2x.png" >/dev/null 2>&1
  done
  if iconutil -c icns "$SET" -o "$TMP/applet.icns" 2>/dev/null; then
    cp "$TMP/applet.icns" "$APP/Contents/Resources/applet.icns"
    touch "$APP"
  fi
fi

echo
echo "已建立：$APP"
echo "可在「應用程式」或 Launchpad 找到「OPCG 卡庫」，亦可把它拖到 Dock。"
echo "結束：在 Dock 的「OPCG 卡庫」按右鍵 →「結束」，伺服器會一併停止。"
echo "如移動了這個資料夾（$ROOT），請再執行一次本腳本。"
open -R "$APP" 2>/dev/null || true
