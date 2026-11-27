#!/usr/bin/env bash
# 将 carputerStock 同步至 CardputerZero（排除个人 data/logs/local.json）
set -euo pipefail

TARGET_HOST="${1:-cardputerzero}"
REMOTE_DIR="${2:-/home/pi/carputerStock}"

ssh -o BatchMode=yes "${TARGET_HOST}" "mkdir -p '${REMOTE_DIR}'"
COPYFILE_DISABLE=1 tar \
    --exclude=".git" \
    --exclude="__pycache__" \
    --exclude=".DS_Store" \
    --exclude="data" \
    --exclude="logs" \
    --exclude="config/local.json" \
    -czf - . | ssh -o BatchMode=yes "${TARGET_HOST}" "tar -xzf - -C '${REMOTE_DIR}'"

echo "同步完成。如需注册到 CardputerZero APPLaunch 主菜单（需要交互输入 sudo 密码）："
echo "  ssh -t ${TARGET_HOST} 'bash ${REMOTE_DIR}/deploy/install_applaunch.sh'"
