# carputerStock 局域网宽屏交易终端重构规划（Phase 6）

> **规划目标**：将局域网 Web 后台从单一竖排管理页（`max-width: 1060px`）全面重构为面向 **16:9 / 21:9 宽屏桌面显示器**（同时向下兼容平板与手机端）的多工作区实时看盘交易终端，实现：**常驻持仓资金 HUD 栏**、**持仓/自选行内嵌当日迷你分时曲线（Sparkline）**、**可自由定制行列与数据源的多图实时监控墙（服务端持久化多端同步）**，以及**专业深色终端风 ↔ 紧凑像素终端风**一键热切。

---

## 1. 背景与已确认需求边界

1. **屏幕与空间利用率痛点**：原有单页单列布局在 16:9（1920×1080+）与 21:9（2560×1080 / 3440×1440）宽屏下左右留白巨大，查看个股走势需反复开关弹窗，无法同屏并行盯多只持仓或自选分组。
2. **核心需求清单（已与用户确认）**：
   - **常驻固定资金 HUD 栏**：页面顶部全局固定，切换任意工作区均实时展示当日盈亏（额/率）、总资产与仓位进度、可用资金、持仓浮盈、累计总盈亏与净值、行情源健康状态及脱敏/刷新/风格切换控件；
   - **持仓与自选行默认内嵌迷你分时曲线**：无需点击即可在列表直接一眼扫视每只标的当日分时形态；宽屏下右侧联动展示选中标的的大图分时/K 线与 8 项估值详情；
   - **多行多列实时监控墙（Monitor Wall）**：
     - 自由设置行列布局（快捷 `2×2`、`3×2`、`4×2`、`3×3`、`4×3`、`5×3` 及自定义 `1–5 行 × 1–6 列`），支持一键全屏沉浸盯盘；
     - 灵活标的来源：实时跟随「全部持仓」、实时跟随「指定自选分组」、或「自定义股票列表」（支持手工输入代码批量添加、从持仓或任意自选分组一键导入、单格拖拽/移动排序与移除）；
     - 每个监控格支持完整分时（现价 + 黄色均价线 + 昨收虚线 + 成本线 + 量柱）与 7 周期 K 线（`5m/15m/30m/60m/日K/周K/月K` + MA5/10/20），支持「全局统一切周期」与「单格独立切周期覆盖」及鼠标/触屏十字光标；
   - **配置全部存服务端（多端同步）**：监控墙多套预设方案（含行列数、数据源、股票与单格周期覆盖）及 Web 风格全部持久化在 CardputerZero 服务端，多台电脑与浏览器打开即同步一致；
   - **Web 双风格热切**：默认 **专业深色交易终端风（`terminal`）**，支持一键切换 **紧凑像素终端风（`pixel`）**（硬直角、点阵虚线、等宽像素终端质感，与 CardputerZero 掌机呼应）。
3. **非目标与硬约束**：
   - 坚持 **零前端构建工具（无 npm/Node 打包）、零公网 CDN 依赖**，纯局域网完全离线可用；
   - 不改动既有账本财务计算口径，不破坏任何既有 `/api/*` 接口契约，保护 CardputerZero 512MB RAM 与上游免费行情接口防限流边界；
   - 保持对手机窄屏（`<768px`）的可用降级（侧边导航转底部/顶部紧凑栏，双栏自动堆叠）。

---

## 2. 架构升级与关键决策（ADR-lite）

| 编号 | 决策 | 核心理由 | 影响与取舍 |
| :--- | :--- | :--- | :--- |
| **ADR-13** | 将 Web 前端从 `web/static_page.py` 单字符串拆分为 `src/carputer_stock/web/assets/` 下独立原生文件（`index.html`、`styles.css`、`charts.js`、`monitor.js`、`panels.js`、`app.js`） | 单文件超过 3500 行后难以维护且易引入引号转义与语法风险；原生模块化拆分仍保持零 npm/零 CDN，且支持直接 `node --check` 逐文件校验 | `WebApiRouter` 新增白名单 `/assets/<name>` 静态路由；`static_page.py` 保留从 `assets/index.html` 装配的兼容属性 `INDEX_HTML`，零破坏既有测试 |
| **ADR-14** | 服务端监控墙配置与 Web 风格（`WebMonitorConfig`）合入 `PortfolioLedger` 热状态（`SqliteLedgerStore` `meta` 表 + `LedgerStore` JSON） | 与自选分组、`RuntimeSettings` 同生命周期：自动享受原子事务、单文件 SQLite 备份恢复与旧账本向后兼容，无需新建第三张数据库文件 | 扩展 `PortfolioLedger.to_hot_state_dict()` 与 `from_dict()`（缺省字段自动生成默认双预设），同时 `get_tracked_symbols()` 纳入活跃监控墙自定义标的以便自动推送实时行情与估值 |
| **ADR-15** | 监控墙多图加载采用「服务端批量缓存优先接口 `GET /api/charts/batch` + 客户端错峰分页拉取」 | 4×3 监控墙同时展示 12 张图时，若前端瞬间并发 12 次公网请求易触发腾讯 501 限流且拉高 CardputerZero 瞬时内存；服务端批量接口优先零开销命中 `market_cache.db` 与内存 LRU，未命中标的按单线程温和节流补齐 | 批量接口单次限流上限 20 只，避免恶意大包拖垮 ARM64 内存；每张图仍保留单独强制刷新能力 |

---

## 3. 服务端数据模型与 API 契约

### 3.1 领域模型扩展（`domain/models.py`）
- `MonitorTileConfig`（不可变 dataclass）：
  - `symbol: str`（规范化 6 位市场代码如 `sh600519`）
  - `period: str = ""`（空串表示跟随方案 `default_period`，否则为有效 `ChartPeriod` 值）
  - `note: str = ""`
- `MonitorWallPreset`（不可变 dataclass）：
  - `preset_id: str`
  - `name: str`（1–24 字）
  - `source_mode: str`（`"positions"` | `"watchlist_group"` | `"custom"`）
  - `watchlist_group_id: str = "default"`
  - `rows: int = 2`（范围 `1..5`）
  - `cols: int = 3`（范围 `1..6`）
  - `default_period: str = "intraday"`
  - `show_ma: bool = True`
  - `show_cost_line: bool = True`
  - `tiles: tuple[MonitorTileConfig, ...] = ()`（最多 24 个自定义格）
- `WebMonitorConfig`（不可变 dataclass）：
  - `active_preset_id: str = "preset_positions"`
  - `web_theme: str = "terminal"`（`"terminal"` | `"pixel"`）
  - `presets: tuple[MonitorWallPreset, ...]`（1–10 套方案；默认内置「持仓实时墙 3×2」与「自选观察墙 4×2」）

### 3.2 新增与增强 HTTP 路由（`web/server.py`）
1. `GET /assets/<filename>`
   - 白名单文件：`styles.css`、`charts.js`、`monitor.js`、`panels.js`、`app.js`，拒绝目录穿越，返回正确 `Content-Type` 与 `Cache-Control: no-store`。
2. `GET /api/monitor-config`
   - 返回：`{ ok: true, monitor_config: { active_preset_id, web_theme, presets: [...] } }`。
3. `POST /api/monitor-config`（PIN 写保护）
   - 接收完整或局部更新后的 `monitor_config` JSON，经 `WebMonitorConfig.from_dict()` 严格校验后原子落盘，唤醒行情同步线程并返回持久化结果。
4. `GET /api/charts/batch?items=sh600519:intraday,sz300750:1D&force=0`
   - 支持单次最多 20 项 `symbol[:period]` 混合周期请求（缺省 `period` 取查询参数 `period` 或 `intraday`）；
   - 每项返回与 `GET /api/chart` 同构的快照、持仓均价与实时估值字典，复用二级缓存确保 95%+ 场景毫秒级返回。

---

## 4. 宽屏多工作区信息架构与视觉规范

### 4.1 全局固定框架（App Shell）
- **顶部固定持仓资金 HUD 栏（`54px` Sticky）**：
  - 始终置顶，跨全部 6 个工作区零遮挡实时跳动：
    - 品牌与运行状态徽标（交易时段 + 数据源健康）
    - 4 组高对比核心资金指标：`当日盈亏(额/率)`、`总资产(可用/仓位进度微条)`、`持仓浮盈(额/率)`、`累计总盈亏(率/净值)`
    - 右侧全局工具：`终端风 / 像素风` 一键切换、`脱敏`、`立即刷新`、`PIN`（按需显隐）
- **左侧导航栏（宽屏 `176px` 可折叠为 `56px` 图标轨；窄屏 `<820px` 转顶部横向胶囊栏）**：
  1. **总览看板（`dashboard`）**：16:9 / 21:9 下双栏布局（左主表：持仓明细 + **每行内嵌 96×26px 当日迷你分时 Sparkline** + PE动/PB + 实时盈亏 + 底部可折叠历史已清仓；右常驻联动详情面板：`420px–520px` 实时显示当前选中标的的大图分时/8 周期 K 线 + 8 项完整估值卡 + 一键推入监控墙/全屏放大）。
  2. **实时监控墙（`monitor`）**：铺满整个宽屏主视口（支持 21:9 `4×2 / 4×3 / 5×3` 与 16:9 `2×2 / 3×2 / 3×3`）+ 一键全屏沉浸模式（隐藏侧栏与多余 chrome，仅保留极薄顶栏资金条 + 监控矩阵！）。支持方案切换/新建/重命名/删除、数据源切换（全部持仓 / 任意自选分组 / 自定义股票）、从持仓或自选分组批量导入、手工输入代码追加、单格独立切周期/调序/放大/删除、全局一键统一切周期与均线/成本线开关。
  3. **自选股 & 分组（`watchlist`）**：宽屏双栏（左：分组筛选 + 每行内嵌迷你分时 Sparkline 的自选表 + 「整组送入监控墙」 + 批量添加/JSON 导入导出；右：选中自选股实时走势与完整估值联动预览）。
  4. **交易与流水（`trade`）**：宽屏双栏（左：记买卖/实时费率预估 + 银证转账 + 可切换的持仓快照校准；右：分页成交与资金历史流水 + 条件筛选）。
  5. **AI 识图 / 导表（`import`）**：宽屏双栏（左：Cmd+V 剪贴板粘贴/拖拽图片预览 + 识别类型 + 券商导出表上传；右：交易流水/持仓/自选草稿 Diff 核对与入账）。
  6. **系统设置（`settings`）**：自适应多列卡片网格（AI 视觉接口、运行策略/息屏与 CardputerZero LCD 风格、长江费率模板、独立行情缓存库 `market_cache.db` 状态与清理、SQLite/JSON 备份恢复）。

### 4.2 Web 双风格主题设计
- **`terminal`（专业深色交易终端风，默认）**：深曜石底 `#080c14`、极细 `1px` 分割线 `#1e293b`、微圆角 `6–8px`、清晰层级与通透呼吸感、高可读等宽对齐数字（`tabular-nums`）。
- **`pixel`（紧凑像素终端风）**：深黑高对比底 `#05070c`、`0px` 硬直角边框、等宽字体优先、1px 点阵虚线分隔、实心高对比红绿涨跌胶囊与更紧凑行高，风格与 CardputerZero 掌机高度统一。

---

## 5. 分阶段实施路线与验收清单

### Phase 6.1：服务端监控墙持久化模型、批量图表 API 与静态资源路由器
- [x] `domain/models.py`：新增 `MonitorTileConfig`、`MonitorWallPreset`、`WebMonitorConfig` 及 `PortfolioLedger` 兼容序列化/反序列化
- [x] `service/portfolio_service.py`：新增 `get_web_monitor_config` / `update_web_monitor_config`，并将活跃监控墙自定义标的并入 `get_tracked_symbols()`
- [x] `web/server.py` & `pyproject.toml`：新增白名单 `/assets/*` 静态资源路由、`/api/monitor-config` 读写接口（PIN 写保护）与 `/api/charts/batch` 缓存优先批量图表接口
- [x] **阶段验证**：单测覆盖新模型边界校验、旧账本向后兼容、SQLite 跨重启持久化、PIN 写保护、批量混合周期图表与静态资源路径穿越拦截

### Phase 6.2：宽屏 App Shell、固定资金 HUD 栏、双风格样式与可复用 Canvas 引擎
- [x] `web/assets/index.html` & `web/assets/styles.css`：实现全屏 16:9 / 21:9 自适应骨架、固定顶部持仓资金 HUD 栏、可折叠左侧导航栏、双风格（`terminal` / `pixel`）变量与手机端响应式降级
- [x] `web/assets/charts.js`：重构高 DPI 原生 Canvas 引擎，统一支持列表行内嵌迷你 Sparkline、监控墙实时走势格、右侧联动大图与全屏大图（均支持鼠标/触屏十字光标、分时 VWAP、K 线 MA5/10/20、成本线与量柱）
- [x] `web/assets/app.js`：实现全局状态同步、常驻资金 HUD 刷新、`sparklines` 轮询、工作区切换、Web 双风格服务端同步与键盘快捷键

### Phase 6.3：多行多列实时监控墙（Monitor Wall）
- [x] `web/assets/monitor.js`：实现多方案预设 CRUD（服务端持久化）、快捷/自定义行列矩阵、三种来源模式（全部持仓 / 自选分组 / 自定义列表）、从自选组或持仓一键导入、单格独立周期覆盖/调序/放大/移除、全屏沉浸看盘模式与批量错峰刷新

### Phase 6.4：全量工作区宽屏迁移与完整功能回归
- [x] `web/assets/panels.js` & `web/static_page.py`：完成总览双栏（含行内 Sparkline + 右侧常驻走势估值 Inspector）、自选股双栏（含行内 Sparkline + 整组推入监控墙）、交易与流水双栏、AI 识图双栏与多列设置页全部既有功能无缝迁移
- [x] **阶段验证**：全部 4 个模块化 JS `node --check` 语法校验通过 + Node VM Canvas/Sparkline/Monitor/双风格运行时冒烟通过 + 53/53 全量 Python 单测（含 Pillow 与无 Pillow 双环境）通过 + 零外网 CDN 校验通过

### Phase 6.5：R1–R8 规范审计与文档同步
- [x] 执行 R1–R8 机械检查（5 个 Python 文件 `py_compile`/AST/≤120 列/零 Tab/零分号/文档串 0 违例）与人工可读性/边界核对（补齐监控墙首屏快照延迟到达自动重建逻辑），同步更新规划与 `todo.md`
- [ ] 待用户授权后执行 Git 提交、同步部署至 CardputerZero 并于 16:9 / 21:9 真实浏览器目视验收
