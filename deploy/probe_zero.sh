#!/usr/bin/env bash
# Phase 0 实机只读环境探测脚本（在 CardputerZero 在线后运行）
set -euo pipefail

TARGET_HOST="${1:-cardputerzero}"

ssh -o ConnectTimeout=5 "${TARGET_HOST}" '
echo "=== OS & Kernel ==="
uname -a
head -n 5 /etc/os-release || true

echo "=== Python & Memory ==="
python3 --version
free -m
df -h /

echo "=== Display & Framebuffer ==="
ls -la /dev/fb* /dev/dri* /dev/spidev* 2>&1 || true
for fb in /sys/class/graphics/fb*; do
    if [ -d "$fb" ]; then
        echo "--- $fb ---"
        cat "$fb/virtual_size" 2>/dev/null || true
        cat "$fb/bits_per_pixel" 2>/dev/null || true
        cat "$fb/name" 2>/dev/null || true
    fi
done

echo "=== Input Devices (Keyboard) ==="
grep -E "Name=|Handlers=" /proc/bus/input/devices || true

echo "=== Backlight & Battery ==="
ls -la /sys/class/backlight/ /sys/class/power_supply/ 2>&1 || true

echo "=== CJK Fonts & Pillow ==="
fc-list :lang=zh 2>/dev/null | head -n 10 || true
python3 -c "import PIL; print(\"PIL:\", PIL.__version__)" 2>&1 || true
'
