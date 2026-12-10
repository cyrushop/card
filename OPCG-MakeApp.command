#!/bin/bash
# OPCG 卡庫 — 建立 Mac App。在 Finder 按兩下即可。
# 在「應用程式」建立「OPCG 卡庫.app」：按兩下即開啟程式，不用再開終端機。
cd "$(dirname "$0")" || exit 1
bash tools/make_mac_app.sh
printf '\n按 Enter 關閉…'; read -r _
