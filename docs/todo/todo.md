# carputerStock 活跃任务清单（todo.md）

> 详细设计与总验收表见 [cardputerzero-stock-monitor-plan.md](../plan/cardputerzero-stock-monitor-plan.md)、[kline-intraday-pixel-ui-plan.md](../plan/kline-intraday-pixel-ui-plan.md) 与 [web-terminal-redesign-plan.md](../plan/web-terminal-redesign-plan.md)。

## 已完成并验证（本机 / 此前实机基线）

- [x] 配置本机 SSH 设备别名并完成 Phase 0 实机只读探测
- [x] 初始化本地 Git 仓库与 `.gitignore`（保护 `data/`、`logs/`、`config/local.json`）
- [x] 完成 `domain/`、`infra/`、`service/`、`ui/`、`web/` 全部分层实现与基线实机验证（25 项基线测试、`/dev/fb0`、`tca8418c`、Pillow 中文渲染）
- [x] **Phase 5.1–5.5（Mac 本机开发、双环境测试与 R1–R8 审计已完成）**：
  - [x] 新增 12 项估值与盘口指标（PE 动/静/TTM、PB、总/流通市值、换手率、振幅、成交量额、涨跌停价，零额外实时请求，ETF 自动隐藏 PE/PB）
  - [x] 新增独立行情缓存库 `data/market_cache.db`（与 `data/ledger.db` 物理分离）、腾讯主源 + 东财备源分时/多周期 K 线适配器、二级缓存与盘后零请求命中
  - [x] 新增 `terminal`（默认）与 `pixel`（Fusion Pixel 12px/10px 1-bit 硬像素）双风格热切（`T` 键）、320×170 分时/K 线/均线/成本线/成交量图表页、Sparkline 列表与 2 页财务/估值详情卡、底部长按 ESC 进度条
  - [x] 局域网 Web 后台新增零 CDN 原生高 DPI Canvas 分时/K 线/十字光标模态框、估值面板、LCD 风格设置与 `market_cache.db` 状态/清理页
  - [x] 53/53 自动化测试（含 Pillow 与无 Pillow 双环境）、`node --check` + Canvas VM 冒烟、25 文件 R1–R8 机械与人工复核全部通过，双风格 2× 预览图目视确认清晰
- [x] **CardputerZero ARM64 实机部署与线上校验已通过**：
  - [x] 已将 Phase 5 代码与 `assets/fonts/` 点阵像素字体同步至 `/home/pi/carputerStock`（完整保留 `data/ledger.db` 与 `config/local.json`）并重启 `carputer-stock.service`
  - [x] 实机 ARM64 53/53 单测通过；验证分时（242 点，二次命中 33.1ms）、日K（160 根，跨重启命中 39.2ms）、ETF 5m（PE/PB 隐藏）及独立 `data/market_cache.db`（1.1MB，命中率 97.1%）
  - [x] 实机修复 `web.ifzq.gtimg.cn/minute/query` 单节点 501 限流（改为 `ifzq.gtimg.cn` 主/`web.ifzq.gtimg.cn` 备双域名回退 + Sparkline 预热 0.8s 节流与连续失败 2 次提前退避）
  - [x] 实机 ARM64 验证 Fusion Pixel 12px/10px 字体加载与 320×170 双风格渲染通过；守护进程实时 RSS ≈ 39.0MB（远低于 90MB 目标）

- [x] **Phase 6 局域网宽屏交易终端重构（本机开发与自动化验证已完成，待提交与部署）**：
  - [x] 将前端从单字符串拆分为模块化原生静态文件（`web/assets/{index.html,styles.css,charts.js,monitor.js,panels.js,app.js}`），零 npm / 零外网 CDN
  - [x] 新增顶部常驻持仓资金 HUD 栏、左侧 6 工作区可折叠导航轨、16:9 / 21:9 双栏布局（行内嵌 96×26 迷你分时 Sparkline + 右侧常驻走势与估值联动面板）
  - [x] 新增服务端持久化多端同步的「多行多列实时监控墙」（支持 1–5 行 × 1–6 列、持仓/自选分组/自定义列表来源、单格独立切周期、批量缓存优先拉取与一键全屏沉浸盯盘）及 Web 双风格热切（专业暗色终端 ↔ 紧凑像素终端）
  - [x] 53/53 Python 测试（含双环境）、4 模块 `node --check`、Node VM Canvas/Monitor 运行时冒烟及 R1–R8 检核全部通过

## 待授权提交、部署与人工目视验收

- [ ] 获用户授权后提交 Phase 6 代码并同步部署至 CardputerZero `/home/pi/carputerStock` 重启服务
- [ ] 在 16:9 与 21:9 桌面浏览器打开 `http://<Zero 的局域网 IP>:8080` 目视验收常驻资金 HUD 栏、行内迷你分时、多行多列实时监控墙、Web 双风格切换与服务端多端同步
- [ ] 在 CardputerZero 320×170 物理屏点开 **Stock Monitor**，目视验收 `terminal` / `pixel` 双风格、`T` 键热切、长按 ESC 退出条与物理按键交互手感
- [ ] 盘中连续运行 1 个交易日，持续观测守护进程 + 前台渲染总常驻内存（目标 < 90MB）与稳定性
