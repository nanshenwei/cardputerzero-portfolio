#!/usr/bin/env bash
# APPLaunch 启动入口脚本：由 M5CardputerZero-APPLaunch 通过 .desktop 调用
set -euo pipefail

APP_ROOT="/home/pi/carputerStock"
cd "${APP_ROOT}"

export PYTHONPATH="${APP_ROOT}/src"

exec /usr/bin/python3 -m carputer_stock \
    --config "${APP_ROOT}/config/local.json" \
    --mode fb \
    --evdev "/dev/input/by-path/platform-3f804000.i2c-event"
