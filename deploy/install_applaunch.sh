#!/usr/bin/env bash
# 在 CardputerZero 实机上注册 APPLaunch .desktop 入口与 80x80 图标
set -euo pipefail

APP_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

chmod +x "${APP_ROOT}/deploy/launch_applaunch.sh"
sudo install -m 0644 "${APP_ROOT}/packaging/carputer-stock.desktop" /usr/share/APPLaunch/applications/carputer-stock.desktop
sudo install -m 0644 "${APP_ROOT}/packaging/carputer-stock.png" /usr/share/APPLaunch/share/images/carputer-stock.png

echo "已注册 APPLaunch 入口：/usr/share/APPLaunch/applications/carputer-stock.desktop"
echo "已安装 APPLaunch 图标：/usr/share/APPLaunch/share/images/carputer-stock.png"
