#!/usr/bin/env bash
# 将运行代码、安装文件和测试同步至 CardputerZero；个人配置和账本留在各自的机器上。
set -euo pipefail

TARGET_HOST="${1:-cardputerzero}"
REMOTE_DIR="${2:-/home/pi/carputerStock}"

cd "$(dirname "$0")/.."
shopt -s nullglob
payload=(
    pyproject.toml config/local.example.json
    src/carputer_stock/*.py src/carputer_stock/*/*.py
    src/carputer_stock/web/assets/*.html src/carputer_stock/web/assets/*.css src/carputer_stock/web/assets/*.js
    assets/fonts/*.otf assets/fonts/OFL.txt
    packaging/app-builder.json packaging/carputer-stock.desktop packaging/carputer-stock.png
    deploy/*.sh deploy/*.service tests/*.py tests/*.cjs tools/*.py
)
# 在开发工作区只发送已纳入 Git 的代码；干净源码归档也可按上方文件清单部署。
if [[ -e .git ]]; then
    tracked=$(git ls-files -- "${payload[@]}")
    payload=()
    while IFS= read -r path; do
        if [[ -n "$path" && -f "$path" ]]; then
            payload+=("$path")
        fi
    done <<< "$tracked"
fi
for document in LICENSE README.md README.en.md; do
    if [[ -f "$document" ]]; then
        payload+=("$document")
    fi
done

ssh -o BatchMode=yes "${TARGET_HOST}" "mkdir -p '${REMOTE_DIR}'"
COPYFILE_DISABLE=1 tar -czf - "${payload[@]}" | ssh -o BatchMode=yes "${TARGET_HOST}" "tar -xzf - -C '${REMOTE_DIR}'"

echo "同步完成。如需注册到 CardputerZero APPLaunch 主菜单（需要交互输入 sudo 密码）："
echo "  ssh -t ${TARGET_HOST} 'bash ${REMOTE_DIR}/deploy/install_applaunch.sh'"
