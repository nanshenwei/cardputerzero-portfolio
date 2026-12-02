#!/usr/bin/env bash
# 在 CardputerZero 实机上注册 APPLaunch 入口/无框图标，并安装开机常驻后台守护服务
set -euo pipefail

APP_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

chmod +x "${APP_ROOT}/deploy/launch_applaunch.sh"
sudo install -m 0644 "${APP_ROOT}/packaging/carputer-stock.desktop" /usr/share/APPLaunch/applications/carputer-stock.desktop
sudo install -m 0644 "${APP_ROOT}/packaging/carputer-stock.png" /usr/share/APPLaunch/share/images/carputer-stock.png
sudo install -m 0644 "${APP_ROOT}/deploy/carputer-stock.service" /etc/systemd/system/carputer-stock.service

# 若当前有旧的前台进程占用 8080 端口，先平滑释放再拉起常驻守护进程
pkill -f "python3 -m carputer_stock" || true
sleep 0.5

sudo systemctl daemon-reload
sudo systemctl enable carputer-stock.service
sudo systemctl restart carputer-stock.service

echo "已注册 APPLaunch 入口：/usr/share/APPLaunch/applications/carputer-stock.desktop"
echo "已更新 APPLaunch 无框图标：/usr/share/APPLaunch/share/images/carputer-stock.png"
echo "已启用常驻后台服务：carputer-stock.service（开机自启，Web 后台 24h 在线）"
sudo systemctl --no-pager --lines=5 status carputer-stock.service || true
