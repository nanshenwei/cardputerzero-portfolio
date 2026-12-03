# carputerStock 活跃任务清单（todo.md）

> 详细设计与总验收表见 [cardputerzero-stock-monitor-plan.md](../plan/cardputerzero-stock-monitor-plan.md) 与 [kline-intraday-pixel-ui-plan.md](../plan/kline-intraday-pixel-ui-plan.md)。

## 已完成并验证（本机 / 此前实机基线）

- [x] 配置本机 SSH 设备别名并完成 Phase 0 实机只读探测
- [x] 初始化本地 Git 仓库与 `.gitignore`（保护 `data/`、`logs/`、`config/local.json`）
- [x] 完成 `domain/`、`infra/`、`service/`、`ui/`、`web/` 全部分层实现与基线实机验证（25 项基线测试、`/dev/fb0`、`tca8418c`、Pillow 中文渲染）
- [x] **Phase 5.1–5.5（Mac 本机开发、双环境测试与 R1–R8 审计已完成）**：
  - [x] 新增 12 项估值与盘口指标（PE 动/静/TTM、PB、总/流通市值、换手率、振幅、成交量额、涨跌停价，零额外实时请求，ETF 自动隐藏 PE/PB）
  - [x] 新增独立行情缓存库 `data/market_cache.db`（与 `data/ledger.db` 物理分离）、腾讯主源 + 东财备源分时/多周期 K 线适配器、二级缓存与盘后零请求命中
  - [x] 新增 `terminal`（默认）与 `pixel`（Fusion Pixel 12px/10px 1-bit 硬像素）双风格热切（`T` 键）、320×170 分时/K 线/均线/成本线/成交量图表页、Sparkline 列表与 2 页财务/估值详情卡、底部长按 ESC 进度条
  - [x] 局域网 Web 后台新增零 CDN 原生高 DPI Canvas 分时/K 线/十字光标模态框、估值面板、LCD 风格设置与 `market_cache.db` 状态/清理页
  - [x] 52/52 自动化测试（含 Pillow 与无 Pillow 双环境）、`node --check` + Canvas VM 冒烟、25 文件 R1–R8 机械与人工复核全部通过，双风格 2× 预览图目视确认清晰

## 待用户授权部署与 CardputerZero 实机验收

- [ ] 获用户明确授权后，同步 Phase 5 代码与 `assets/fonts/` 点阵像素字体至 CardputerZero `/home/pi/carputerStock` 并重启服务
- [ ] 在 CardputerZero 实机验收：直连拉取分时/K 线落库 `data/market_cache.db` 与二次缓存命中、320×170 物理屏 `terminal`/`pixel` 双风格与长按 ESC 退出条、按键交互延迟
- [ ] 使用 Mac 与手机真机浏览器访问 `http://<Zero 的局域网 IP>:8080` 目视联调走势图弹窗、触屏十字光标、风格切换与缓存清理
- [ ] 盘中连续运行 1 个交易日，观测守护进程 + 前台渲染常驻内存（目标 < 90MB）与稳定性
- [ ] （如尚未安装桌面入口）在本机终端执行 `ssh -t cardputerzero 'bash /home/pi/carputerStock/deploy/install_applaunch.sh'` 注册 `APPLaunch` 图标
