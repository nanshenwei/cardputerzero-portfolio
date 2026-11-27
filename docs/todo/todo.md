# carputerStock 活跃任务清单（todo.md）

> 详细设计与总验收表见 [cardputerzero-stock-monitor-plan.md](../plan/cardputerzero-stock-monitor-plan.md)。

## 已完成并验证

- [x] 配置本机 SSH 设备别名并完成 Phase 0 实机只读探测
- [x] 初始化本地 Git 仓库与 `.gitignore`（保护 `data/`、`logs/`、`config/local.json`）
- [x] 完成 `domain/`、`infra/`、`service/`、`ui/`、`web/` 全部分层实现与 25 项自动化测试
- [x] 按实机 `APPLaunch` 规范升级 `/dev/fb0`（`ioctl + mmap` + `numpy` 加速）、`tca8418c` 键盘（长按 ESC 1.5s 退出）、`AlibabaPuHuiTi` 中文字体与 `.desktop` / 80×80 图标 / 安装脚本
- [x] 已将代码同步部署至 CardputerZero `/home/pi/carputerStock`，在 ARM64 实机验证通过：25/25 测试、腾讯+新浪实时行情、`/dev/fb0` ioctl（`320×170@16bpp`）、`tca8418c` evdev 权限、Pillow 320×170 中文渲染
- [x] 完成 R1–R5 机械规范审计与人工可读性/契约复核

## 待交互完成与最终实机目视验收

- [ ] 在本机终端执行 `ssh -t cardputerzero 'bash /home/pi/carputerStock/deploy/install_applaunch.sh'`（输入 `pi` 的 sudo 密码以写入 `/usr/share/APPLaunch/`）
- [ ] 在 CardputerZero `APPLaunch` 主菜单点开 **Stock Monitor**，实机目视验收 320×170 中文显示、按键翻页/脱敏、长按 ESC 返回启动器与手机/Mac 浏览器访问 `http://<Zero 的局域网 IP>:8080`
- [ ] 盘中连续运行 1 个交易日，记录常驻内存与稳定性观测数据
