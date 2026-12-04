# K 线分时走势、估值指标、独立行情缓存库与像素风 UI 升级规划文档（Phase 5）

- **状态**：规划定稿（待用户审阅确认后按阶段实施）
- **创建日期**：2026-12-03
- **前置主规划**：[cardputerzero-stock-monitor-plan.md](cardputerzero-stock-monitor-plan.md)（Phase 0–4 已完成）
- **设计参考**：`ChrisOr-Dev/zero-stocks`（MIT 协议，重点借鉴其 320×170 无边框高对比终端布局、1px 点阵虚线、3px 蜡烛图、Sparkline 与长按退出进度条）
- **适用设备**：CardputerZero（ARM64 Linux / 512MB RAM / 320×170 LCD / 46 键）+ 同局域网 Mac / 手机浏览器
- **关联规范**：[AGENTS.md](../../AGENTS.md)

---

## 1. 需求范围与核心目标

本期升级在不破坏现有个人持仓账本（总资产、当日盈亏、移动加权平均成本、摊薄保本价、表头排序、自选分组、隐私脱敏、SQLite 流水与 OCR 查重）的前提下，完成以下 5 项完整能力交付：

1. **个股估值与盘口指标补全**：
   - 零额外网络请求，从腾讯实时行情报文同步解析并透传 **市盈率 PE（动态 / 静态 / TTM 滚动）、市净率 PB、总市值、流通市值、换手率、振幅、成交量、成交额、涨跌停价**；
   - 在 LCD 个股走势页、个股详情卡及 Web 端走势弹窗清晰展示（ETF 无 PE/PB 显式标 `--`，亏损股正确显示负 PE）。
2. **个股分时走势与多周期 K 线图（LCD + Web 双端）**：
   - 支持 **`分时` | `5m` | `15m` | `30m` | `60m` | `日K` | `周K` | `月K`** 共 8 个周期；
   - 分时图按 A 股常规时段（`09:30–11:30 / 13:00–15:00`，241 分钟）等比展开，含**现价折线 + 黄色均价线（VWAP）+ 昨收 1px 虚线 + 下方分时成交量柱**；
   - K 线图采用前复权（`qfq`）数据，支持 **3px 实体 + 1px 影线 + 半亮度成交量柱 + 可选 MA5/MA10/MA20 均线 + 可选持仓成本参考虚线**（脱敏模式自动隐藏持仓成本线与股数金额）；
   - **默认交互**：在持仓列表或自选股列表按 `Enter` **直接进入个股走势图表页（`CHART`）**，在图表页内按 `Enter` 无缝切换至财务与估值详情卡（`DETAIL` / `WATCHLIST_DETAIL`），再按 `Enter` 返回图表；`W/S` 直接在图表页切换上下只股票。
3. **独立 SQLite 历史行情缓存库（`data/market_cache.db`）**：
   - 与个人账本库 `data/ledger.db` **彻底物理隔离**，不污染账本备份与完整性校验；
   - 历史日/周/月 K 线永久增量缓存、分钟 K 与当日分时按交易时段智能 TTL 缓存，**盘后/周末/休市 100% 命中本地缓存零网络请求**；带自动数据裁剪上限，控制磁盘与内存开销适配 512MB RAM。
4. **像素风 UI 视觉升级 + 双风格热切换（`terminal` ↔ `pixel`）**：
   - **`terminal`（像素终端风，默认）**：沿用系统预装 `JetBrainsMono` + `Montserrat-Bold` + `AlibabaPuHuiTi`，吸收 `zero-stocks` 无厚框深空黑底、1px 分割线/点阵虚线、实心涨跌胶囊、列表行迷你分时 Sparkline 与长按 ESC 退出倒计时条；
   - **`pixel`（纯正点阵像素风）**：引入开源中文像素字体 **Fusion Pixel 12px / 10px（SIL OFL 1.1）** + Pillow `1-bit` 无抗锯齿点阵渲染 + 直角像素边框/胶囊/图标；缺失字体文件时安全回退不崩溃；
   - 支持在 CardputerZero 机身快捷键（`T` 键）、Web 设置页及 `config/local.json` 实时切换并持久化。
5. **局域网 Mac / 手机 Web 后台同步支持走势图与估值面板**：
   - 零 npm / 零外网 CDN，纯原生 HTML5 `<canvas>` 高 DPI 绘制分时图与多周期 K 线图，支持桌面鼠标悬停与手机触屏滑动十字光标（Crosshair）读取 OHLCV 数值，以及估值指标卡片、均线/成本线开关、LCD 风格切换与行情缓存管理。

---

## 2. 总体架构与模块边界（遵循规范 §3.1 / 附录 B）

### 2.1 数据流与双数据库拓扑

```text
[公开免费 A 股数据源]
  ├── 实时行情+估值: 腾讯 qt.gtimg.cn (主) / 新浪 hq.sinajs.cn (备)
  └── 分时与 K 线:  腾讯 ifzq.gtimg.cn (主) / 东方财富 push2his.eastmoney.com (备)
            │
            ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                CardputerZero 后台守护进程 (carputer-stock)                │
│                                                                         │
│  ┌──────────────────────┐         ┌──────────────────────────────────┐  │
│  │  MarketSyncService   │         │      MarketChartService          │  │
│  │  (实时价+PE/PB/市值)  │         │  (按需拉取+增量缓存+Sparkline预热) │  │
│  └──────────┬───────────┘         └───────────────┬──────────────────┘  │
│             ▼                                     ▼                     │
│  ┌──────────────────────┐         ┌──────────────────────────────────┐  │
│  │   PortfolioService   │         │      SqliteMarketCacheStore      │  │
│  │  ◄─► data/ledger.db  │         │     ◄─► data/market_cache.db     │  │
│  │   (个人实盘账本隔离)   │         │      (独立行情历史缓存库 WAL)      │  │
│  └──────────┬───────────┘         └───────────────┬──────────────────┘  │
│             └──────────────────┬──────────────────┘                     │
│                                ▼                                        │
│                   StockWebServer (0.0.0.0:8080)                         │
│     /api/ui-state · /api/chart · /api/sparklines · /api/market-cache/*  │
└───────────────────┬───────────────────────────────┬─────────────────────┘
                    │ (loopback HTTP 异步拉取)        │ (LAN HTTP)
                    ▼                               ▼
    ┌───────────────────────────────┐    ┌──────────────────────────────┐
    │ CardputerZero 前台 LCD 客户端  │    │ Mac / 手机浏览器管理后台       │
    │ DaemonSnapshotClient          │    │ 原生 Canvas 分时/K线+估值弹窗  │
    │ (只读快照渲染，零磁盘/零阻塞IO)  │    │ 主题风格切换 + 缓存状态管理    │
    └───────────────────────────────┘    └──────────────────────────────┘
```

### 2.2 分层职责与文件变更清单

| 分层 | 文件（新增/修改） | 职责与边界 |
| :--- | :--- | :--- |
| **领域层 `domain/`** | `[修改] models.py` | 扩展 `Quote` / `PositionSnapshot` / `WatchlistItemSnapshot` 估值与盘口字段；扩展 `RuntimeSettings` 新增 `ui_style`、`chart_default_period`、`chart_show_ma`、`chart_show_cost_line`；新增不可变 `ChartPeriod`、`KlineBar`、`IntradayPoint`、`ChartSnapshot`、`SparklineSnapshot`、`MarketCacheStats` |
| **领域层 `domain/`** | `[新增] indicators.py` | 纯计算无 IO：计算简单移动平均线（MA5/MA10/MA20）、分时 241 分钟槽位映射、当日实时 `Quote` 合成到末根日/周/月 K 线逻辑、Y 轴对称区间计算 |
| **领域层 `domain/`** | `[修改] calculator.py` | 将 `Quote` 的 PE/PB/市值/换手/振幅/成交量额/涨跌停价透传到 `PositionSnapshot` 与 `WatchlistItemSnapshot`（对 ETF 估值指标做防误显处理） |
| **基础设施层 `infra/`** | `[修改] quote_provider.py` | `TencentQuoteProvider` 解析已实测验证的 PE(TTM/动/静)、PB、总/流通市值、换手率、振幅、成交量额、涨跌停价；新增有符号可选 `Decimal` 解析器支持亏损股负 PE |
| **基础设施层 `infra/`** | `[新增] chart_provider.py` | 定义 `ChartProvider` 抽象接口，实现 `TencentChartProvider`（主：分时 + 前复权日周月K + 分钟K）与 `EastMoneyChartProvider`（备：trends2 + kline），全部字段严格校验与异常隔离 |
| **基础设施层 `infra/`** | `[新增] market_cache_store.py` | 独立 SQLite 缓存库 `SqliteMarketCacheStore`（`data/market_cache.db`，WAL 模式）：增量 upsert、范围读取、元数据追踪、按保留上限自动 prune、库统计与清空重建 |
| **协调层 `service/`** | `[新增] market_chart_service.py` | 线程安全图表协调服务：二级缓存（内存 LRU + SQLite）、交易时段感知 TTL 与盘后零请求命中、主备源切换与退避、实时 `Quote` 融合末根 K 线、后台低速 Sparkline 预热、可观测计数埋点 |
| **协调层 `service/`** | `[修改] daemon_client.py` | 扩展 `deserialize_snapshot` 透传估值字段；新增非阻塞异步拉取 `/api/chart` 与 `/api/sparklines` 的内存缓存池，保障 LCD 渲染帧零阻塞 |
| **配置与平台 `config.py` / `platform/`** | `[修改] config.py`、`hardware.py`、`linux_zero.py`、`simulator.py` | 新增 `market_cache_db_path`、`pixel_font_dir`、`ui_style`；新增 `KeyAction.TOGGLE_MA`（`M`）、`KeyAction.TOGGLE_LIST_STYLE`（`V`）、`KeyAction.TOGGLE_UI_STYLE`（`T`）；在 `EscHoldTracker` 暴露按住进度 `0.0..1.0` 供底部倒计时条绘制 |
| **表现层 `ui/`** | `[修改] theme.py`、`controller.py`、`renderer.py`<br>`[新增] chart_renderer.py`、`pixel_font.py` | 集中式双风格主题（`terminal` / `pixel`）；`UiView.CHART` 状态机与默认 `Enter` 进图交互；拆分 `chart_renderer.py` 专责 1px 点阵虚线、分时图、3px 蜡烛图、量柱、均线、成本线、Sparkline 与长按退出条 |
| **Web 层 `web/`** | `[修改] server.py`、`static_page.py` | 新增 `/api/chart`、`/api/sparklines`、`/api/market-cache/stats`、`/api/market-cache/clear`；Web 端新增原生 Canvas 走势图+估值详情弹窗、LCD 风格切换、缓存统计与清理 |
| **入口与工具** | `[修改] __main__.py`、`tools/render_preview.py`、`deploy/` | 装配 `SqliteMarketCacheStore` 与 `MarketChartService`；升级离线视觉预览导出 `terminal` 与 `pixel` 双风格全套截图；部署脚本支持同步像素字体资源 |

---

## 3. 已实测验证的数据协议与接口契约

> 以下外部接口字段均已于 **2026-12-03** 通过真实网络探测（标的：`sh600519`、`sz300750`、`sh510300`、`bj430047`）交叉比对腾讯与东方财富实盘响应确认。

### 3.1 实时行情与估值指标字段契约（腾讯 `qt.gtimg.cn`）

无需新增额外 HTTP 请求，在现有 `TencentQuoteProvider.parse_response_bytes()` 中按 `~` 分隔增量提取以下字段：

| 领域模型字段 | 腾讯索引 | 类型 | 实测对照（`sh600519` / `sz300750`） | 边界与防御校验规则 |
| :--- | :---: | :---: | :--- | :--- |
| `volume_lots` | `[36]` | `int \| None` | `39828` / `740387`（手） | 非负整数；失败置 `None` |
| `amount_wan` | `[57]` 回退 `[37]` | `Decimal \| None` | `589755.64` / `1569404.97`（万元） | 非负有限 `Decimal` |
| `turnover_rate` | `[38]` | `Decimal \| None` | `0.32` / `1.74`（%） | 非负有限 `Decimal`；ETF 保留原值 |
| `pe_ttm` | `[39]` | `Decimal \| None` | `22.55` / `11.23`（对标东财 `f164`） | **允许负值**（亏损股）；ETF 或空串置 `None` |
| `amplitude` | `[43]` | `Decimal \| None` | `2.21` / `6.00`（%） | 非负有限 `Decimal` |
| `float_market_cap` | `[44]` | `Decimal \| None` | `18523.46` / `9066.59`（亿元） | `> 0` 有效，否则 `None` |
| `total_market_cap` | `[45]` | `Decimal \| None` | `18523.46` / `9846.79`（亿元） | `> 0` 有效，否则 `None` |
| `pb` | `[46]` | `Decimal \| None` | `6.83` / `2.55`（对标东财 `f167`） | 股票 `!= 0` 有效；**ETF 返回 `0.00` 须强制置 `None`** |
| `limit_up_price` | `[47]` | `Decimal \| None` | `1629.17` / `264.00` | `<= 0`（如北交所/新股 `-1`）置 `None` |
| `limit_down_price` | `[48]` | `Decimal \| None` | `1332.95` / `176.00` | `<= 0` 置 `None` |
| `pe_dynamic` | `[52]` | `Decimal \| None` | `21.55` / `11.44`（对标东财 `f162`） | **允许负值**；ETF 或空串置 `None` |
| `pe_static` | `[53]` | `Decimal \| None` | `22.50` / `13.64`（对标东财 `f163`） | **允许负值**；ETF 或空串置 `None` |

- **备用行情源兼容**：`SinaQuoteProvider` 报文不含 PE/PB 字段，对应估值字段默认 `None`；当行情源由腾讯短暂切换至新浪时，`PortfolioService` 可保留同一交易日内最后一次有效的估值快照（价格与涨跌幅始终用实时源），避免切备源时估值瞬间全变 `--`。

### 3.2 分时走势与多周期 K 线外部接口契约（主：腾讯 / 备：东方财富）

| 周期枚举 (`ChartPeriod`) | 腾讯主源端点 | 东方财富备源端点 | 关键解析注意事项（已实测踩坑点） |
| :--- | :--- | :--- | :--- |
| `INTRADAY`（分时） | `https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={sym}` | `https://push2his.eastmoney.com/api/qt/stock/trends2/get?secid={secid}&fields1=f1,f2,f3,f4,f5,f6,f7,f8&fields2=f51,f52,f53,f54,f55,f56,f57,f58&ndays=1` | 1. 腾讯点格式 `HHMM price cum_vol cum_amt`，**含 `15:05–15:30` 盘后定价点**，必须过滤仅保留 `09:30–11:30` 与 `13:00–15:00`（≤241点）；<br>2. 分时均价 累计量随标的按股或手返回。比较 `cum_amt / cum_vol` 与同期成交价判断单位，按股时 `avg_price = cum_amt / cum_vol`，按手时 `avg_price = cum_amt / (cum_vol * 100)`。缺少累计量或成交额时回退 `price`。分时量保留源序列的累计量和单分钟差值；<br>3. 东财含 `09:15–09:29` 集合竞价点，同样过滤为常规时段，直接取末列 `avg_price` |
| `M5 / M15 / M30 / M60` | `https://ifzq.gtimg.cn/appstock/app/kline/mkline?param={sym},{m5\|m15\|m30\|m60},,{count}` | `https://push2his.eastmoney.com/api/qt/stock/kline/get?secid={secid}&klt={5\|15\|30\|60}&fqt=1&end=20500101&lmt={count}&fields1=f1..f6&fields2=f51..f58` | 1. **腾讯与东财字段顺序均为 `[time, open, close, high, low, volume]`（OCHL，非 OHLC）**，解析器须显式命名字段避免高开低收错位；<br>2. 腾讯时间格式 `YYYYMMDDHHMM`，统一规范化为 `YYYY-MM-DD HH:MM` 入库 |
| `D1 / W1 / MN1`（日/周/月K） | `https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},{day\|week\|month},,,{count},qfq` | 同上，`klt={101\|102\|103}&fqt=1` | 1. 腾讯返回键优先取 `qfq{day\|week\|month}`，无复权记录（如新股/部分 ETF/北交所）自动回退 `{day\|week\|month}`；<br>2. 东财 `secid` 映射：`sh -> 1.{code}`，`sz -> 0.{code}`，`bj -> 0.{code}` |

分时缓存按交易日记录来源，换源时仍可保留其他来源的分钟点。读取旧缓存时，图表服务在内存中校正符合百倍偏差特征的均价并返回到快照，保留 SQLite 中的原始记录。盘后和离线仍可直接读取已有缓存。

---

## 4. 独立历史行情数据库设计（`data/market_cache.db`）

### 4.1 隔离原则与路径
- 路径：`AppConfig.market_cache_db_path` 默认 `data/market_cache.db`（已受 `.gitignore` 保护）。
- 与 `data/ledger.db` 完全分离：
  - 不进入 `ledger.db` 的每日滚动备份与导出包；
  - 发生损坏或结构升级时支持自动重建空库，绝不阻塞主程序启动或影响任何持仓数据。
- 连接策略：短生命周期连接 + `PRAGMA journal_mode=WAL` + `PRAGMA synchronous=NORMAL` + `PRAGMA busy_timeout=5000`，由 `MarketChartService` 内部锁与事务保护并发安全。

### 4.2 表结构（Schema v1）

```sql
CREATE TABLE IF NOT EXISTS cache_schema (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- 多周期 K 线表（5m / 15m / 30m / 60m / 1D / 1W / 1M，统一前复权 qfq）
CREATE TABLE IF NOT EXISTS kline_bars (
    symbol TEXT NOT NULL,
    period TEXT NOT NULL,           -- '5m' | '15m' | '30m' | '60m' | '1D' | '1W' | '1M'
    bar_time TEXT NOT NULL,         -- 'YYYY-MM-DD' 或 'YYYY-MM-DD HH:MM'
    open_price TEXT NOT NULL,
    high_price TEXT NOT NULL,
    low_price TEXT NOT NULL,
    close_price TEXT NOT NULL,
    volume TEXT NOT NULL,           -- 手
    amount TEXT NOT NULL DEFAULT '0',
    PRIMARY KEY (symbol, period, bar_time)
);
CREATE INDEX IF NOT EXISTS idx_kline_lookup
    ON kline_bars(symbol, period, bar_time DESC);

-- 当日/近几日分时走势点（仅保留常规交易时段 09:30-11:30, 13:00-15:00）
CREATE TABLE IF NOT EXISTS intraday_points (
    symbol TEXT NOT NULL,
    trading_date TEXT NOT NULL,     -- 'YYYY-MM-DD'
    minute_hhmm TEXT NOT NULL,      -- '09:30' .. '15:00'
    price TEXT NOT NULL,
    avg_price TEXT NOT NULL,
    volume TEXT NOT NULL,           -- 该分钟成交量增量，沿用上游累计量单位
    cum_volume TEXT NOT NULL DEFAULT '0',
    PRIMARY KEY (symbol, trading_date, minute_hhmm)
);
CREATE INDEX IF NOT EXISTS idx_intraday_lookup
    ON intraday_points(symbol, trading_date, minute_hhmm ASC);

-- 分时元数据（含昨收基准价，支持无实时报价时独立绘制分时图）
CREATE TABLE IF NOT EXISTS intraday_meta (
    symbol TEXT NOT NULL,
    trading_date TEXT NOT NULL,
    prev_close TEXT NOT NULL,
    last_fetched_epoch REAL NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    is_final INTEGER NOT NULL DEFAULT 0,   -- 收盘后标记 1，盘后不再重复拉取
    PRIMARY KEY (symbol, trading_date)
);

-- K 线缓存元数据（用于判断是否命中、何时增量刷新、何时除权全量校对）
CREATE TABLE IF NOT EXISTS kline_meta (
    symbol TEXT NOT NULL,
    period TEXT NOT NULL,
    adjust_type TEXT NOT NULL DEFAULT 'qfq',
    last_bar_time TEXT NOT NULL DEFAULT '',
    last_fetched_epoch REAL NOT NULL,
    last_full_sync_date TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (symbol, period)
);
```

### 4.3 分级缓存与增量刷新策略（省流量、秒开、防爆盘）

| 数据类型 | 首次拉取量 | 盘中（`CALL_AUCTION / TRADING`）刷新策略 | 非交易时段（`MIDDAY / POST_CLOSE / WEEKEND`） | 裁剪保留上限 |
| :--- | :---: | :--- | :--- | :---: |
| **`1D / 1W / 1M`** | `1D`: 160 根<br>`1W`: 120 根<br>`1M`: 80 根 | 已有历史直接读库；若 `last_fetched_epoch` 超过 **120s**，仅拉取最近 **5 根增量** upsert；**每次读取时用内存最新实时 `Quote`（开/高/低/现价/量）实时合成当日末根蜡烛**，做到 K 线随盘中报价跳动而无需高频请求历史接口！ | 若 `last_bar_time` 已覆盖最近有效交易日且距上次拉取处于盘后完成态：**100% 命中本地 SQLite，0 次网络请求**。每周首次或按 `R` 强制刷新时拉取全量 160 根以自动对齐除权除息。 | 单票单周期 ≤ **260 根** |
| **`5m / 15m / 30m / 60m`** | 各 120 根 | 按周期 TTL 增量拉取最近 20 根：`5m` 60s、`15m` 120s、`30m/60m` 180s | 若已含最近交易日 `15:00` 末根：**100% 命中本地缓存，0 次网络请求** | 单票单周期 ≤ **240 根** |
| **`INTRADAY`（分时 & Sparkline）** | 当日完整分钟序列 | 当前正在查看图表页的标的：每 **30s** 刷新；列表 Sparkline 后台预热：每 **90s** 轮转一批（间隔节流，不并发洪泛）；展示时用最新实时 `Quote` 追加/更新当前分钟末点 | 交易日收盘且 `minute_hhmm >= '15:00'` 时标记 `is_final = 1`：**盘后、晚间、周末 100% 零请求秒出图** | 单票仅保留最近 **5 个交易日** |

- **内存与存储预算**：假设用户持仓 + 自选共 40 只股票，每只 7 个 K 线周期 + 5 日分时，总行数约 6–8 万行，SQLite 文件体积仅 **~4–6 MB**；内存侧仅维护有界 LRU（最多 32 个 `ChartSnapshot` + 60 个 `SparklineSnapshot`，< 1.5 MB）。

---

## 5. 双风格像素 UI 与 320×170 布局融合设计

### 5.1 双视觉风格切换机制（`terminal` ↔ `pixel`）

在 [theme.py](../../src/carputer_stock/ui/theme.py) 集中管理视觉风格枚举 `UiStyle`（遵循附录 B.4），并在 `RuntimeSettings`（持久化于 `ledger.db`）与 `AppConfig` 中同步支持：

| 维度 | `terminal`（像素终端风 · 默认） | `pixel`（纯正点阵像素风） |
| :--- | :--- | :--- |
| **字体组合** | 系统预装 `JetBrainsMono-Bold/Regular`（10–13px）+ `Montserrat-Bold`（22px）+ `AlibabaPuHuiTi`（中文） | 开源 **Fusion Pixel 12px Monospaced**（主正文/中文/数字）+ **Fusion Pixel 10px Monospaced**（轴标签/底栏/周期条）+ `12px` 2×整数倍缩放（Hero 大字，严格 `Image.NEAREST` 零模糊） |
| **光栅化模式** | 标准灰度抗锯齿（`L` 掩码缓存），文字圆润锐利 | **1-bit 点阵光栅化（`font.getmask2(text, mode="1")`）**，彻底消除抗锯齿灰边，呈现纯正掌机像素点阵感 |
| **图元几何** | 圆角 `radius=3` 实心胶囊、1px 点阵虚线、3px 蜡烛、极简选中条 | **0px 直角像素矩形 / 切角像素框**、1px 硬边像素虚线、3px 蜡烛、硬边像素电池/方向三角/像素进度条 |
| **配色基底** | 吸收 `zero-stocks` 高对比深空黑 `BG=(12, 15, 22)`、`SEL=(30, 40, 58)`、`LINE=(36, 44, 58)`、`ACCENT=(110, 180, 255)`，沿用 A 股红涨 `(232, 72, 72)` 绿跌 `(38, 186, 120)`（同时兼容 `color_scheme="us"`） | 同高对比深空黑色板，并可强化高亮对比度确保 1-bit 笔画清晰不刺眼 |
| **缺失字体兜底** | 已有系统字体候选链 + `ImageFont.load_default()` | 若 `assets/fonts/fusion-pixel-*.ttf` 未部署，自动回退系统字体并启用 `1-bit` 阈值化 + 直角像素几何，记录 warn 日志，绝不崩溃 |

- **字体资源与许可证合规**：选用 `Fusion Pixel Font`（`fusion-pixel-12px-monospaced-zh_hans.ttf` 与 `10px`，SIL OFL 1.1 开源协议），放置于 `assets/fonts/` 并附带 `OFL.txt` 版权说明，或提供一键校验/下载脚本，由 `deploy/deploy_to_zero.sh` 一并同步到 CardputerZero。
- **实时切换入口**：
  1. CardputerZero 机身任意非输入态按 **`T` 键**，即时在 `terminal` ↔ `pixel` 间切换并写回运行设置；
  2. Web 后台「运行与息屏设置」卡片下拉切换，秒级推送至屏幕。

### 5.2 各页面 320×170 精确分区布局

#### ① 顶栏与底栏统一规范（全主视图共享）
- **顶栏（`y=0..22`）**：去掉旧版厚重色块底，改为透明 `BG` + 底部 `y=22` 1px 细分割线 `LINE`；左段像素电池 + 交易状态圆点与短签（`交易中`/`午休`/`休市`）+ 告警徽标，中段固定起点的精简硬件遥测（`C/M/温度/电压`），右段对齐时间（`HH:MM`，脱敏态显 `密 HH:MM`）。
- **底栏（`y=156..169`）**：14px 轻量化状态提示（左：数据源/更新时间/缓存态；右：当前页面最常用快捷键提示）。
- **长按 `ESC` 退出条**：参考 [hold_exit.py](https://github.com/ChrisOr-Dev/zero-stocks/blob/main/hold_exit.py)，在任意主页面持续按住 `ESC` 超过 `0.2s` 时，底部 `y=150..169` 覆盖绘制像素红色进度条 `长按 ESC 退出 1.1s`，松手即取消，满 1.5s 退出回 APPLaunch。

#### ② 总览页（`HOME`）
- 保留全部现有资金与盈亏指标，应用新视觉语言：
  - `y=26..72`：当日盈亏大字（`Montserrat-Bold 22px` 或 `pixel 2x`）+ 右侧**实心红/绿胶囊**显示当日盈亏率；
  - `y=76..98`：总资产大字 + 右侧 `仓 78.2%` + 下方 `y=96..100` 一条 4px 高的**像素分段仓位条**；
  - `y=104..152`：三列无厚框轻分区（1px 竖向微分割线），展示 **持仓浮盈（额/率）、累计总盈亏（额/率）、可用资金（+落袋）**；
  - `y=156..169`：底栏提示 `1-4切页  H脱敏  T像素风`。

#### ③ 持仓列表页（`POSITIONS`）—— 双视图模式（`V` 键一键切）
- **模式 1：盈亏账本紧凑模式（默认，一屏 4 只）**：
  - `y=24..40`：精简排序表头（`持仓(N)` + `市值` / `今日额▼` / `持仓额`，保留 `O` 聚焦表头、`I` 反序、`5–9` 直达）；
  - `y=42..154`：去掉厚卡片外框，改为 **28px 行高 × 4 行**，行间 1px 暗点虚线，选中行整条 `SEL` 高亮底色；三列完整保留「简称+仓位 / 现价+涨跌%」「今日盈亏额/率」「持仓盈亏额/率」；右侧 2px 滚动条。
- **模式 2：迷你分时 Sparkline 行情模式（按 `V` 切换，一屏 5–6 只）**：
  - `y=26..154`：行高 `21px × 6 行`，对齐 `zero-stocks` 极清爽四列布局：`股票简称` | **`56px 当日分时 Sparkline (+昨收虚线)`** | `现价` | **`实心涨跌%胶囊`**，专供盘中快速扫多只持仓走势！

#### ④ 自选股页（`WATCHLIST`）—— 默认 Sparkline 高密度模式（一屏 5–6 只）
- `y=24..38`：`自选 · <分组名> (1/N)` + 右侧 `G切组`；
- `y=40..154`：行高 `22px × 5 行`，去外框卡片，每行展示：
  `股票简称(持仓股名前带 3px 青色小方块)` | **`56px 当日迷你分时折线 (+昨收1px虚线)`** | `现价` | **`实心涨跌%胶囊`**；
- 右侧 2px 滚动条，底栏 `Enter走势  G切组  W/S选股`。

#### ⑤ 全新「个股走势图表页（`CHART`）」（列表按 `Enter` 默认直达）
- **`y=3..18`（标题行）**：股票名称（亮白）+ 6 位代码（暗灰）+ 持仓简标（持仓股显示 `持 +3.69%`，脱敏时仅留 `持`）+ 右上角 1px 描边交易时段小框（`交易中` / `午休` / `休市`）。
- **`y=20..46`（现价与核心估值/盘口区）**：
  - 左侧：大号现价（`22px`）+ 紧跟两行涨跌额与涨跌幅；
  - 右侧两行（精确右对齐，等宽不抖动）：
    - 第 1 行：`高 1494.7  低 1462.0`
    - 第 2 行：股票显 **`PE动 21.6  PB 6.83`**（ETF 自动切换为 `额 43.0亿  换 1.86%`，保证信息始终有价值无空白！）。
- **`y=49..124`（主图区，宽 `262px` × 高 `75px`，右侧 `x=270..319` 为 `50px` 价格轴）**：
  - **分时图（`分时`）**：
    - 1px 暗虚线绘制 09:30 / 11:30(13:00) / 15:00 纵分线与 上/中(昨收)/下 三条横网格；
    - Y 轴以 `prev_close` 居中对称（上下等距取最大偏离）；
    - 绘制亮白/涨跌色现价折线 + **黄色均价线 (`#FACC15`)**；
    - 开启 `M` 且为持仓股（非脱敏）时，叠加 1px 青色虚线标出**移动加权持仓均价线**（落在视口内时显示左侧小签 `本`）。
  - **K 线图（`5m / 15m / 30m / 60m / 日K / 周K / 月K`）**：
    - `CANDLE_W = 5`（3px 实体 + 1px 影线 + 2px 间距），一屏精准绘制最近 **52 根** K 线；
    - 开启 `M` 时叠加 1px **MA5（白/黄）、MA10（洋红/紫）、MA20（青）** 与可选持仓成本虚线；
    - 右侧价格轴标出区间 `hi` / `lo` + 横穿全图的现价 1px 虚线 + 实心红/绿现价标签块（避免遮挡极值，沿用 `abs(vy - ly) > 12` 避让算法）。
- **`y=126..138`（副图成交量区，`12px`）**：对应每根 K 线/每分时槽的半亮度红绿像素柱。
- **`y=141..153`（周期切换条）**：`分时 5m 15m 30m 60m 日K 周K 月K`（选中周期实心 `ACCENT` 胶囊反白字），右对齐显示当前视图日期范围（如 `09/18-12/02` 或 `12/02 09:30-15:00`）。
- **`y=156..169`（极简底栏）**：左侧缓存状态（`缓存 14:35` / `拉取中...` / `离线缓存`），右侧 `A/D周期 W/S切股 Ent详情`。

#### ⑥ 增强「个股财务与估值详情卡（`DETAIL` / `WATCHLIST_DETAIL`）」（在图表页按 `Enter` 切换）
- **持仓股详情（`DETAIL`）**：保留原有 4 张持仓核心卡（持仓均价/保本价、持仓浮盈、当日盈亏、已实现/股数仓位），并在顶部或支持按 `W/S` 翻一页展示 **完整估值与盘口卡片页**（2×2 卡片）：
  1. `市盈率 PE`：主显 `动 21.55`，副显 `静 22.50 · TTM 22.55`
  2. `市净率 PB / 市值`：主显 `PB 6.83`，副显 `总 1.85万亿 · 流 1.85万亿`
  3. `盘口高低 / 开收`：主显 `高 1494.7 / 低 1462.0`，副显 `开 1470.6 · 昨 1481.1`
  4. `交投活跃 / 涨跌停`：主显 `换 0.32% · 振 2.21%`，副显 `额 58.98亿`（或涨跌停价）
- **自选股详情（`WATCHLIST_DETAIL`）**：直接展示上述完整估值 + 盘口 2×2 卡片（现价/涨跌、PE 动/静/TTM、PB/总流市值、高低开收/换手振幅），信息密度拉满且一目了然！

### 5.3 物理键盘交互映射汇总（46 键零符号免 Fn）

| 场景 | 按键 | 动作 |
| :--- | :--- | :--- |
| 全局 | `1–4` / `A·D`（主列表） | 切主视图（总览 / 持仓 / 自选 / 状态） |
| 全局 | `H` / `P` | 一键脱敏隐藏金额、股数与持仓成本线 |
| 全局 | **`T`** | **一键切换界面风格：`像素终端风 (terminal)` ↔ `纯正点阵像素风 (pixel)`** |
| 全局 | `B` / `R` | 循环调背光 / 强制刷新（图表页同时强制刷新当前图表缓存） |
| 持仓 / 自选列表 | `W·S` | 上下选股 |
| 持仓列表 | **`V`** | **切换「盈亏账本视图」↔「迷你分时 Sparkline 视图」** |
| 持仓 / 自选列表 | **`Enter`** | **默认直接进入选中股票的走势图表页（`CHART`）** |
| 走势图表页（`CHART`） | `A·D`（或 `Z·C`） | 切换周期（`分时 / 5m / 15m / 30m / 60m / 日K / 周K / 月K`） |
| 走势图表页（`CHART`） | `W·S` | 直接切换当前列表中的上一只 / 下一只股票 |
| 走势图表页（`CHART`） | **`Enter`** | 切换至个股详情卡（`DETAIL` / `WATCHLIST_DETAIL`） |
| 走势图表页（`CHART`） | **`M`** | 开关均线（MA5/10/20）与持仓成本参考虚线 |
| 详情卡（`DETAIL`） | `Enter` / `W·S` | `Enter` 切回走势图表页；持仓详情页 `W·S` 切换「持仓账本页 / 估值基本面页」 |
| 任意子页 / 主页 | 短按 `ESC` / 长按 `ESC` 1.5s | 短按逐级返回（详情→图表→列表→总览）；主列表长按显示红色进度条退出 |

---

## 6. 局域网 Web 后台升级设计（Mac & 手机浏览器）

遵循零前端构建依赖、零公网 CDN 原则，在 [server.py](../../src/carputer_stock/web/server.py) 与 [static_page.py](../../src/carputer_stock/web/static_page.py) 增量扩展：

### 6.1 新增 HTTP API 契约
1. `GET /api/chart?symbol=sh600519&period=intraday&force=0`
   - 返回：`{ ok, symbol, name, period, source, cache_hit, fetched_at, prev_close, avg_cost_price, valuation: { pe_dynamic, pe_static, pe_ttm, pb, total_market_cap, float_market_cap, turnover_rate, amplitude, volume_lots, amount_wan, limit_up_price, limit_down_price }, intraday_points: [...], bars: [...], ma: { ma5, ma10, ma20 } }`
2. `GET /api/sparklines?symbols=sh600519,sz300750`（或无参数默认返回全部已追踪标的）
   - 返回：`{ ok, trading_date, items: { "sh600519": { prev_close, points: [[hhmm, price], ...] } } }`
3. `GET /api/market-cache/stats`
   - 返回 `market_cache.db` 文件大小（KB/MB）、缓存标的数、K 线条数、分时条数、命中率指标。
4. `POST /api/market-cache/clear`（受 PIN 写保护）
   - 清空 `data/market_cache.db` 并重建空表，不影响 `data/ledger.db`。
5. 扩展现有 `POST /api/settings`：支持更新 `ui_style`（`"terminal" | "pixel"`）、`chart_default_period`、`chart_show_ma`、`chart_show_cost_line`。

### 6.2 Web 前端交互与视觉设计
1. **持仓表 & 自选表联动入口**：
   - 股票名称设为可点击链接（带小图标），并可选在表格增列展示简要 `PE动 / PB`；点击即弹出**全屏自适应走势图与估值抽屉/模态框**（手机竖屏铺满宽，Mac 居中大面板）。
2. **个股走势与估值模态框**：
   - **顶部估值网格卡**：并排展示现价/涨跌、`PE(动态)`、`PE(静态)`、`PE(TTM)`、`市净率 PB`、`总市值 / 流通市值`、`换手率 / 振幅`、`今开 / 最高 / 最低 / 涨跌停`；
   - **周期与指标工具条**：`分时 / 5m / 15m / 30m / 60m / 日K / 周K / 月K` 按钮组 + `MA均线` 勾选 + `成本线` 勾选（仅持仓股显示）+ `强制刷新` + `缓存命中 / 实时拉取` 状态徽标；
   - **原生高 DPI `<canvas>` 绘图引擎**（`devicePixelRatio` 适配 Retina 屏）：
     - 分时图：09:30–15:00 时间轴、昨收虚线、现价折线 + 半透明渐变填充 + 黄色均价线 + 下方成交量柱；
     - K 线图：红涨绿跌蜡烛 + MA5/10/20 彩色细线 + 持仓成本虚线 + 下方成交量柱 + 右侧价格刻度；
     - **交互十字光标（Crosshair）**：PC 鼠标移动 / 手机单指按住滑动时，实时高亮对应时间点的十字虚线并在顶部浮动条显示精确 `时间 / 开 / 高 / 低 / 收 / 涨跌% / 成交量`（或分时 `时间 / 价格 / 均价 / 量`）。
3. **系统设置页增强**：
   - 新增「CardputerZero 屏幕风格」单选切换（**像素终端风** / **纯正点阵像素风**）与「默认图表周期 / 均线 / 成本线」开关；
   - 新增「独立行情缓存库（`market_cache.db`）」面板，展示库体量、条数、命中率与「清空行情缓存」按钮。

---

## 7. 关键架构决策记录（ADR-lite，遵循规范 §3.7）

| 编号 | 决策 | 核心理由 | 影响与替代方案 |
| :--- | :--- | :--- | :--- |
| **ADR-8** | 历史 K 线与分时走势使用**独立 SQLite 数据库 `data/market_cache.db`**，与 `data/ledger.db` 物理分离 | 个人账本需要严格单文件热备份与完整性校验；行情历史属于可重建缓存，分库可避免账本备份膨胀及相互锁竞争 | 需多维护一个极轻量的 `SqliteMarketCacheStore`，但故障隔离与清理能力显著提升 |
| **ADR-9** | A 股分时与 K 线采用**腾讯主源 + 东方财富备源**，放弃 `zero-stocks` 的 Yahoo Finance | 大陆直连 Yahoo 易 403/不通且缺 A 股分时均价、新 ETF 与部分标的；腾讯与现有实时源同源毫秒级，东财字段完备 | 需封装腾讯 OCHL 顺序差异及 15:05–15:30 盘后定价点过滤逻辑，全部隔离在 `infra/chart_provider.py` |
| **ADR-10** | PE（动/静/TTM）、PB、市值等估值指标**直接从既有腾讯实时行情报文解析** | 实测 `qt.gtimg.cn` 已携带全部准确估值字段（与东财一致），零额外 HTTP 请求、零延迟增加 | 切新浪备源时缺估值字段，通过同交易日缓存保留上次有效估值 + ETF 强过滤规避误显 |
| **ADR-11** | 点阵像素风采用 **Fusion Pixel 12px/10px（SIL OFL）+ Pillow 1-bit 光栅化**，与默认 `terminal` 风格共存可热切 | `terminal` 零外部字体依赖、中文可读性最高；`pixel` 满足纯正掌机点阵审美，双模式切换不锁死用户偏好 | 字体缺失时自动降级系统字体，保证跨平台单测与未同步字体环境均不报错 |
| **ADR-12** | Web 端走势图使用**零依赖原生 HTML5 Canvas**，不引入 ECharts / Lightweight-Charts | 保持零 npm 构建、纯局域网完全离线可用（无需外网 CDN）且不增加几百 KB 静态资源拖慢 CardputerZero 内存与响应 | 绘图代码精简可控（~250 行原生 JS），仅覆盖分时/K线/均线/量柱/十字光标，满足高频看盘刚需 |

---

## 8. 分阶段实施路线与验收清单（进度表）

### Phase 5.1：估值字段扩展 + 独立行情缓存库 + A 股图表源适配器（后端基础层）
- [x] `domain/models.py`、`domain/calculator.py`、`domain/indicators.py`：新增估值字段、图表周期/K线/分时/Sparkline/缓存统计不可变契约、`RuntimeSettings` 风格与图表配置、MA5/10/20 与末根实时 K 线融合纯逻辑
- [x] `infra/quote_provider.py`：扩展 `TencentQuoteProvider` 解析 PE(TTM/动/静)、PB、总/流通市值、换手率、振幅、成交量额、涨跌停价（支持负 PE、ETF 过滤）
- [x] `infra/chart_provider.py`：实现 `TencentChartProvider`（主）+ `EastMoneyChartProvider`（备），覆盖分时（过滤 09:30–15:00 + 算均价）、5m/15m/30m/60m、前复权日/周/月 K
- [x] `infra/market_cache_store.py`：实现 `SqliteMarketCacheStore`（`data/market_cache.db`，WAL 模式、增量 upsert、读取、prune 裁剪、统计与清空重建）
- [x] **阶段验证**：Mac 本机单元测试 49/49 通过，覆盖估值解析（含亏损负 PE、ETF、截断报文）、OCHL 解析、盘后定价点过滤、SQLite 增量读写/除权跳变检测/裁剪/损坏自愈、MA 计算与实时末根融合

### Phase 5.2：图表协调服务 + 守护进程 API + 薄客户端异步拉取（服务层打通）
- [x] `service/market_chart_service.py`：实现二级缓存（内存 LRU + SQLite）、交易时段感知 TTL（盘后零请求）、主备切换退避、实时 `Quote` 融合、温和后台 Sparkline 预热与 `MetricsRegistry` 缓存命中计数
- [x] `service/portfolio_service.py` & `web/server.py`：挂载 `MarketChartService`，新增 `/api/chart`、`/api/sparklines`、`/api/market-cache/stats`、`/api/market-cache/clear`，并透传新估值字段与设置项（含同日切备源估值保活与局部设置增量合并）
- [x] `service/daemon_client.py` & `__main__.py`：薄客户端新增非阻塞异步图表与 Sparkline 拉取缓存，确保渲染帧零阻塞；兼容独立运行与守护附着双模式
- [x] **阶段验证**：50/50 单元测试与无套接字 Web API 集成测试全部通过，覆盖盘后零请求命中、主备源切换、估值保活、PIN 校验清空缓存与 Daemon 反序列化往返

### Phase 5.3：双风格像素主题（`terminal` / `pixel`）+ 320×170 图表渲染器与 UI 交互升级（LCD 端）
- [x] `ui/theme.py` & `ui/pixel_font.py`：落地 `terminal` / `pixel` 双主题色板、1-bit 点阵光栅化缓存与 Fusion Pixel 12px/10px 字体加载/回退机制（已纳入 `assets/fonts/` 及 `OFL.txt` 开源许可证）
- [x] `ui/controller.py` & `platform/`：新增 `UiView.CHART`、默认 `Enter` 进走势图再按切详情、`W/S` 图表内切股、`A/D` 切周期、`M` 开关均线与成本线、`V` 持仓列表视图切换、`T` 切视觉风格；升级 `EscHoldTracker` 暴露长按退出进度
- [x] `ui/chart_renderer.py` & `ui/renderer.py`：实现 1px 点阵虚线、分时图（现价+黄均价+昨收+量柱+成本线）、K 线图（3px 蜡烛+MA+量柱+右轴现价胶囊）、列表 Sparkline、无边框紧凑列表、估值与财务详情页及底部长按退出进度条
- [x] `tools/render_preview.py`：升级导出 `terminal` 与 `pixel` 两套风格的完整 6 视图 2×3 对比预览图，完成 Mac 端逐像素目视审阅
- [x] **阶段验证**：51/51 全量测试（含 Pillow 双风格 RGB 渲染）通过；Mac 端 2× 六宫格预览图目视核对无裁切、无重叠、双风格清晰锐利

### Phase 5.4：局域网 Web 后台走势图、估值面板与缓存设置（Web 端）
- [x] `web/static_page.py`：持仓、自选与已清仓表新增 `PE动 / PB` 估值列及点击证券名称打开「走势与估值模态框」；实现零依赖高 DPI 原生 Canvas 分时/K 线/均线/成本线/成交量绘图与鼠标/触屏十字光标交互
- [x] `web/static_page.py`：在系统设置页新增 LCD 风格切换（`terminal` / `pixel`）、默认图表周期/均线/成本线设置与 `market_cache.db` 状态查看/PIN 保护一键清理
- [x] **阶段验证（自动化与语法运行时验证）**：52/52 单测与无套接字 Web API 集成测试通过，确认零外网 CDN 引用、`node --check` 语法与 Node VM Canvas 分时/K 线/十字光标/ETF 估值运行时冒烟通过、PIN 保护与缓存清理生效（真机浏览器交互目视联调待启动实机服务后核对）

### Phase 5.5：代码规范自检与 CardputerZero ARM64 实机验收
- [x] 按 `engineering-guidelines.md` §2.8 执行 R1–R8 可读性与契约自检（机械与人工分开记录）：
  - **机械检查**（25 个 Phase 5 涉及文件）：Python `py_compile`/AST 检核、UTF-8/LF/末尾换行/零 Tab/零行尾空白/零分号多语句/全文件 ≤120 列（已修复 66 处超宽行，最终 0 违例）、零 `print()`、零分层越界导入、`node --check` 与 Node VM Canvas 运行时冒烟通过、52/52 单测（含 Pillow 与无 Pillow 双环境）全部通过；
  - **人工核对**（`domain/indicators.py`、`infra/market_cache_store.py`、`service/market_chart_service.py`、`ui/pixel_font.py`、`ui/chart_renderer.py`、`ui/renderer.py`、`web/static_page.py`）：复核模块职责边界、锁外网络请求线程安全、本地变量命名（已同步收紧 `ui/renderer.py` 局部字体变量命名）与注释契约一致性（已修正 `ui/pixel_font.py` 文件头回退描述并移除未用 `fallback_cjk` 键）；重新生成并目视确认 `terminal` / `pixel` 双风格 2× 预览图无回归。
- [x] 同步代码与像素字体至 CardputerZero 实机（已获授权部署至 `/home/pi/carputerStock` 并重启 `carputer-stock.service`，保留原 `data/ledger.db`）：
  - [x] ARM64 实机 53/53 单测通过（2.69s）；直连腾讯 `ifzq.gtimg.cn` 拉取分时（242 点，218.9ms → 二次缓存命中 33.1ms）、日K（160 根 + MA20，跨重启缓存命中 39.2ms）与 ETF 5m（120 根且 PE/PB 隐藏，35.0ms），独立 `data/market_cache.db` 落库 1.1MB（32 标的、7502 分时点、命中率 97.1%）；同步修复了实机探测到的 `web.ifzq.gtimg.cn/minute/query` 单节点 501 限流（新增双域名故障转移 + 预热 0.8s 节流与连续失败 2 次提前退避）；
  - [x] ARM64 Pillow 11.1.0 加载 Fusion Pixel 12px/10px 字体（`has_pixel_font=True`）与 320×170 双风格离屏渲染验证通过；重启后守护进程稳定运行，实时 RSS ≈ 39.0MB（远低于 90MB 目标）；
  - [ ] 320×170 物理屏目视验收 `terminal` 与 `pixel` 双风格清晰度、`T` 键热切、长按 ESC 退出条与物理按键手感（待用户实机操作确认）；
  - [ ] Mac / 手机真机浏览器访问 `http://<Zero 的局域网 IP>:8080` 目视核对分时/K 线弹窗、触屏十字光标与缓存清理（待用户浏览器确认）；
  - [ ] 盘中连续运行 1 个交易日叠加前台开屏持续观测总常驻内存（目标 < 90MB）与稳定性。

---

## 9. 风险清单与应对

| 风险 | 影响 | 缓解策略 |
| :--- | :--- | :--- |
| 盘中 Sparkline 预热对几十只自选股高频请求触发腾讯限流 | 接口 403/超时影响实时报价 | 仅预热持仓 + 当前激活自选组，单线程串行节流（每票间隔 ≥ 250ms，90s 周期），与实时报价线程完全解耦，失败指数退避 |
| 历史前复权 K 线因股票分红送转产生价格台阶偏差 | 旧缓存价格与新拉取价格不一致 | 在 `kline_meta` 记录 `last_full_sync_date`，每 7 天或按 `R` 强制全量覆盖同步 160 根；检测到最新前复权与库中前一日收盘价偏差 > 1% 自动触发单票全量重刷 |
| `Fusion Pixel` 点阵字体在 CardputerZero 缺失或未同步 | 点阵风格无法加载或报错 | 缺失字体文件时按目录优先级自动降级为系统 `AlibabaPuHuiTi` 等字体，保证跨平台单测与未同步字体环境均不报错；内置开源 Fusion Pixel 12px/10px 简中全字库覆盖常用 A 股简称 |
| 320×170 屏幕塞入过多估值与均线信息导致画面发糊 | 丧失 `zero-stocks` 的清爽通透感 | 图表页顶部仅留核心 2 项（`PE动 / PB`），完整 10+ 项估值放详情卡与 Web 端；MA 均线默认可一键 `M` 开关，保主图纯净 |
| 512MB RAM 在频繁切股渲染和 Web 查看时内存飙升 | 触发 systemd `MemoryMax=160M` 限制 | 内存图表缓存严格有界 LRU（≤32 图 + ≤60 Sparkline）；文本光栅缓存有界 512 项；SQLite 定期自动 prune 过期分钟与历史分时 |

### 成交标记与时间精度

Web 与 Zero 图表共用账本成交分组。日 K 按交易日和买卖方向合并，周/月 K 按该根蜡烛覆盖的期间与方向合并。均价按股数加权，明细保留每笔的日期、实际成交时间、股数和原始成交价。复权 K 线的 B/S 标记依附蜡烛，成交明细仍用账本原价。

手工记账及 OCR 草稿可以填写实际成交时间，精度可到分钟或秒。旧 SQLite 与 JSON 账本按时间未知读取。分时按实际分钟定位，分钟 K 按各交易时段收盘端点归组。缺少成交时间、缺少对应分钟柱、时刻在连续竞价时段之外，或分钟精度恰好跨两根柱的成交，在该日期的摘要中展示。记账时间与成交价均不用于推断买卖发生的时刻。
