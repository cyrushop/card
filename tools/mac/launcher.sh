#!/bin/bash
# OPCG 卡庫.app — Contents/MacOS/OPCG. Runs when the app is opened.
#   * The program is copied out of the app to ~/Library/Application Support/OPCG 卡庫/program the
#     first time (and when the app carries a newer version), so 「更新程式」 can update it there.
#   * Your data: ~/Library/Application Support/OPCG 卡庫/data. If ~/card-main/data exists (the
#     folder from OPCG-Start.command), the app uses that same data instead.
#   * Starts the local server if it is not running, opens the app window, and exits; the server
#     keeps running until 「設定 → 程式版本 → 關閉程式」.

HERE="$(cd "$(dirname "$0")" && pwd)"
BUNDLED="$HERE/../Resources/card"
SUPPORT="${OPCG_HOME:-$HOME/Library/Application Support/OPCG 卡庫}"
PROG="$SUPPORT/program"
DATA="$SUPPORT/data"
PORT="${OPCG_PORT:-8765}"
URL="http://localhost:$PORT/app/"

say() {  # a message the user can see (a dialog on a Mac, else the terminal)
  osascript -e "display dialog \"$1\" buttons {\"好\"} default button 1 with icon caution" >/dev/null 2>&1 || echo "$1" >&2
}
minor() {  # app/version.js '1.37' -> 37 (0 when missing)
  sed -n "s/.*number: '[0-9]*\.\([0-9]*\)'.*/\1/p" "$1" 2>/dev/null | head -1 | grep . || echo 0
}
up() { curl -s -o /dev/null --max-time 1 "$URL"; }

mkdir -p "$SUPPORT" || { say "未能建立 $SUPPORT"; exit 1; }

# 1. The program: install, or update when this app carries a newer version than the copy there.
if [ ! -f "$PROG/serve.py" ] || [ "$(minor "$BUNDLED/app/version.js")" -gt "$(minor "$PROG/app/version.js")" ]; then
  mkdir -p "$PROG" && cp -R "$BUNDLED/." "$PROG/" || { say "未能安裝程式到 $PROG"; exit 1; }
fi

# 2. Data: the card-main folder's data when there is one, else a new folder.
if [ ! -e "$DATA" ]; then
  if [ -d "$HOME/card-main/data" ]; then ln -s "$HOME/card-main/data" "$DATA"; else mkdir -p "$DATA"; fi
fi

# 3. Start the server unless it is running already.
if ! up; then
  PY=""
  for p in python3 /usr/local/bin/python3 /opt/homebrew/bin/python3 /usr/bin/python3; do
    if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
      PY="$(command -v "$p")"; break
    fi
  done
  if [ -z "$PY" ]; then
    xcode-select --install >/dev/null 2>&1
    say "OPCG 卡庫需要 Python 3。Mac 會詢問是否安裝「Command Line Developer Tools」，請按「安裝」，完成後再開啟 OPCG 卡庫。"
    exit 1
  fi
  OPCG_DATA="$DATA" nohup "$PY" -u "$PROG/serve.py" --port "$PORT" >> "$SUPPORT/server.log" 2>&1 < /dev/null &
  for _ in $(seq 1 60); do up && break; sleep 0.25; done
  if ! up; then
    say "OPCG 卡庫未能啟動。請查看 $SUPPORT/server.log。"
    exit 1
  fi
fi

# 4. The window: Chrome app window (no tabs or address bar) when Chrome is installed, else the default browser.
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
if [ -x "$CHROME" ]; then
  "$CHROME" --app="$URL" >/dev/null 2>&1 &
else
  open "$URL"
fi
exit 0
