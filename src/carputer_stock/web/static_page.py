"""局域网 Web 管理后台单页 HTML/CSS/JS 资源（零前端构建依赖）。

职责：提供 Mac 与手机浏览器自适应的持仓看板、自选股分组管理、原生 Canvas 分时/K 线走势与
      估值详情弹窗、记买卖成交、快照校准、多模式 AI 截图解析、LCD 显示风格与独立行情缓存管理。
边界：纯静态前端页面模板，零外部 CDN 依赖，通过同源 /api/* 与本地后端通信。
"""


INDEX_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>carputerStock 持仓与自选管理后台</title>
  <style>
    :root {
      --bg: #0c1018;
      --card: #161d2b;
      --border: #2a364d;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --up: #ef4444;
      --down: #22c55e;
      --warn: #facc15;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
    }
    .wrap { max-width: 1060px; margin: 0 auto; padding: 14px; }
    .topbar {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      margin-bottom: 14px;
    }
    .brand { font-size: 18px; font-weight: 700; color: var(--accent); }
    .badge {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 12px;
      background: #1e293b;
      color: var(--muted);
      margin-left: 6px;
    }
    .badge.warn { color: var(--warn); }
    .badge.accent { color: var(--accent); border: 1px solid #0ea5e955; }
    .toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 10px;
      margin-bottom: 14px;
    }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px;
    }
    .label { font-size: 12px; color: var(--muted); }
    .value { font-size: 20px; font-weight: 700; margin-top: 4px; font-variant-numeric: tabular-nums; }
    .sub { font-size: 12px; color: var(--muted); margin-top: 2px; font-variant-numeric: tabular-nums; }
    .up { color: var(--up); }
    .down { color: var(--down); }
    .tabs { display: flex; flex-wrap: wrap; gap: 8px; margin: 14px 0; }
    .tab-btn {
      background: var(--card);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 7px 14px;
      cursor: pointer;
      font-size: 13px;
    }
    .tab-btn.active { border-color: var(--accent); color: var(--accent); }
    .panel { display: none; }
    .panel.active { display: block; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; }
    th, td { padding: 8px 6px; border-bottom: 1px solid var(--border); text-align: right; white-space: nowrap; }
    th:first-child, td:first-child { text-align: left; }
    th.sortable { cursor: pointer; user-select: none; }
    th.sortable:hover { color: var(--accent); }
    th.sortable.active { color: var(--accent); }
    .sort-arrow { font-size: 10px; margin-left: 3px; opacity: 0.7; }
    .table-wrap { overflow-x: auto; }
    .form-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(155px, 1fr));
      gap: 10px;
      margin-bottom: 10px;
    }
    label.field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
    input, select, textarea {
      background: #0f172a;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px;
      font-size: 14px;
      width: 100%;
    }
    input[type="checkbox"] { width: auto; }
    button.primary {
      background: var(--accent);
      color: #082f49;
      border: none;
      border-radius: 6px;
      padding: 8px 14px;
      font-weight: 700;
      cursor: pointer;
    }
    button.ghost {
      background: transparent;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 6px 10px;
      cursor: pointer;
      font-size: 12px;
    }
    button:disabled { opacity: 0.55; cursor: not-allowed; }
    .pill-row { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; align-items: center; }
    .chk-pill {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 4px 8px;
      border-radius: 6px;
      border: 1px solid var(--border);
      background: #0f172a;
      font-size: 12px;
      color: var(--text);
      cursor: pointer;
    }
    .grp-tags { display: flex; flex-wrap: wrap; gap: 4px; justify-content: flex-start; white-space: normal; max-width: 240px; }
    .grp-tag {
      display: inline-block;
      padding: 1px 6px;
      border-radius: 4px;
      font-size: 11px;
      background: #1e293b;
      color: var(--accent);
      border: 1px solid #38bdf833;
    }
    .msg { margin-top: 8px; font-size: 13px; min-height: 18px; }
    .msg.err { color: var(--up); }
    .msg.ok { color: var(--down); }
    .diff-ADD { color: var(--down); font-weight: 700; }
    .diff-UPDATE { color: var(--warn); font-weight: 700; }
    .diff-REMOVE { color: var(--up); font-weight: 700; }
    .dup-row { opacity: 0.62; background: #1e293b66; }
    .act-pill {
      display: inline-block;
      padding: 1px 7px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 700;
    }
    .act-BUY { background: #ef444422; color: #f87171; border: 1px solid #ef444455; }
    .act-SELL { background: #22c55e22; color: #4ade80; border: 1px solid #22c55e55; }
    .act-CASH_IN { background: #38bdf822; color: #38bdf8; border: 1px solid #38bdf855; }
    .act-CASH_OUT { background: #facc1522; color: #facc15; border: 1px solid #facc1555; }
    .paste-zone {
      border: 1px dashed var(--border);
      border-radius: 8px;
      background: #0f172a;
      padding: 12px;
      margin-bottom: 10px;
      outline: none;
      transition: border-color 0.15s ease, background 0.15s ease;
    }
    .paste-zone:focus,
    .paste-zone.dragover {
      border-color: var(--accent);
      background: #132036;
    }
    .paste-hint { font-size: 12px; color: var(--muted); }
    .paste-preview {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px;
      margin-top: 8px;
    }
    .paste-preview img {
      max-height: 96px;
      max-width: 180px;
      border-radius: 6px;
      border: 1px solid var(--border);
      object-fit: contain;
      background: #020617;
    }
    .paste-meta { display: flex; flex-direction: column; gap: 6px; align-items: flex-start; }
    hr.sep { border: none; border-top: 1px solid var(--border); margin: 14px 0; }
    .sym-btn {
      background: transparent;
      border: none;
      color: var(--text);
      padding: 0;
      margin: 0;
      text-align: left;
      cursor: pointer;
      font: inherit;
      display: inline-flex;
      flex-direction: column;
      align-items: flex-start;
    }
    .sym-btn strong { transition: color 0.12s ease; }
    .sym-btn:hover strong { color: var(--accent); text-decoration: underline; }
    .sym-chart-tag {
      display: inline-block;
      margin-left: 5px;
      padding: 0 5px;
      border-radius: 4px;
      font-size: 10px;
      font-weight: 600;
      color: var(--accent);
      background: #0ea5e91f;
      border: 1px solid #38bdf844;
      vertical-align: middle;
    }
    .chart-modal-backdrop {
      position: fixed;
      inset: 0;
      z-index: 1000;
      background: rgba(2, 6, 23, 0.8);
      display: none;
      align-items: center;
      justify-content: center;
      padding: 12px;
      overflow-y: auto;
    }
    .chart-modal-backdrop.open { display: flex; }
    .chart-modal {
      width: 100%;
      max-width: 920px;
      max-height: 94vh;
      overflow-y: auto;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 14px;
      box-shadow: 0 22px 54px rgba(0, 0, 0, 0.6);
    }
    .chart-modal-head {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: flex-start;
      gap: 10px;
      margin-bottom: 10px;
    }
    .chart-title-row { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; }
    .chart-title { font-size: 18px; font-weight: 700; }
    .chart-price-row {
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      gap: 10px;
      margin-top: 4px;
      font-variant-numeric: tabular-nums;
    }
    .chart-price-big { font-size: 24px; font-weight: 800; line-height: 1.1; }
    .chart-chg-big { font-size: 14px; font-weight: 700; }
    .val-grid {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 6px;
      margin: 10px 0;
    }
    .val-cell {
      background: #0f172a;
      border: 1px solid var(--border);
      border-radius: 7px;
      padding: 6px 8px;
      font-variant-numeric: tabular-nums;
    }
    .val-k { font-size: 11px; color: var(--muted); }
    .val-v { font-size: 13px; font-weight: 700; margin-top: 2px; color: var(--text); }
    .val-s { font-size: 11px; color: var(--muted); margin-top: 1px; }
    .period-bar {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin: 10px 0 8px 0;
    }
    .period-group { display: flex; flex-wrap: wrap; gap: 4px; }
    .period-btn {
      background: #0f172a;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 5px 10px;
      font-size: 12px;
      cursor: pointer;
    }
    .period-btn:hover { border-color: var(--accent); color: var(--accent); }
    .period-btn.active {
      background: var(--accent);
      border-color: var(--accent);
      color: #082f49;
      font-weight: 700;
    }
    .chart-opts { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    .crosshair-bar {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 6px;
      padding: 6px 8px;
      margin-bottom: 6px;
      border-radius: 6px;
      background: #0b1220;
      border: 1px solid var(--border);
      font-size: 12px;
      font-variant-numeric: tabular-nums;
    }
    .chart-legend { display: flex; flex-wrap: wrap; gap: 8px; font-size: 11px; color: var(--muted); }
    .leg-ma5 { color: #facc15; }
    .leg-ma10 { color: #d87cff; }
    .leg-ma20 { color: #38bdf8; }
    .leg-cost { color: #22d3ee; }
    .chart-canvas-wrap {
      position: relative;
      width: 100%;
      height: 340px;
      background: #070b12;
      border: 1px solid var(--border);
      border-radius: 8px;
      overflow: hidden;
    }
    #stockChartCanvas {
      width: 100%;
      height: 100%;
      display: block;
      cursor: crosshair;
      touch-action: none;
    }
    .chart-overlay-msg {
      position: absolute;
      inset: 0;
      display: none;
      align-items: center;
      justify-content: center;
      background: rgba(7, 11, 18, 0.72);
      color: var(--muted);
      font-size: 13px;
      padding: 16px;
      text-align: center;
      pointer-events: none;
    }
    .chart-modal-foot {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 6px;
      margin-top: 8px;
      font-size: 11px;
      color: var(--muted);
    }
    .cache-stat-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 8px;
      margin-bottom: 10px;
    }
    @media (max-width: 640px) {
      .chart-modal-backdrop { padding: 4px; align-items: flex-start; }
      .chart-modal { padding: 10px; border-radius: 10px; max-height: 98vh; }
      .val-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .chart-canvas-wrap { height: 280px; }
      .chart-price-big { font-size: 20px; }
    }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="topbar">
      <div>
        <span class="brand">carputerStock</span>
        <span id="sessionBadge" class="badge">加载中</span>
        <span id="healthBadge" class="badge">-</span>
      </div>
      <div class="toolbar">
        <input id="pinInput" type="password" placeholder="输入写入 PIN" autocomplete="off" data-1p-ignore="true" data-lpignore="true" disabled style="display:none;width:140px;padding:6px 8px;" />
        <button class="ghost" onclick="togglePrivacy()">脱敏</button>
        <button class="ghost" onclick="triggerRefresh()">立即刷新行情</button>
      </div>
    </div>

    <div class="grid">
      <div class="card">
        <div class="label">当日盈亏</div>
        <div id="dailyPnl" class="value">--</div>
        <div id="dailyRate" class="sub">--</div>
      </div>
      <div class="card">
        <div class="label">总资产</div>
        <div id="totalAsset" class="value">--</div>
        <div id="cashInfo" class="sub">可用 -- · 仓位 --</div>
      </div>
      <div class="card">
        <div class="label">持仓浮盈（移动加权均价）</div>
        <div id="holdPnl" class="value">--</div>
        <div id="holdRate" class="sub">--</div>
      </div>
      <div class="card">
        <div class="label">累计总盈亏（净值法）</div>
        <div id="cumPnl" class="value">--</div>
        <div id="realizedInfo" class="sub">已落袋 --</div>
      </div>
    </div>

    <div class="card">
      <div class="label" style="margin-bottom:8px;">实时持仓明细（点击证券名称可查看分时 / K 线走势与完整估值；减仓不改变剩余仓位持仓均价）</div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr id="posHead">
              <th class="sortable" data-key="name" data-type="text" onclick="togglePosSort(this)">证券<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="last_price" data-type="num" onclick="togglePosSort(this)">现价<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="change_percent" data-type="num" onclick="togglePosSort(this)">涨跌幅<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="pe_dynamic" data-type="nullable_num" onclick="togglePosSort(this)">PE动 / PB<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="daily_pnl" data-alt-key="daily_pnl_rate" data-type="num" onclick="togglePosSort(this)">当日盈亏<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="avg_cost_price" data-type="num" onclick="togglePosSort(this)">持仓均价<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="diluted_cost_price" data-type="num" onclick="togglePosSort(this)">摊薄保本<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="holding_pnl" data-alt-key="holding_pnl_rate" data-type="num" onclick="togglePosSort(this)">持仓浮盈<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="realized_pnl_cum" data-type="num" onclick="togglePosSort(this)">已实现<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="quantity" data-type="num" onclick="togglePosSort(this)">股数<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="weight_ratio" data-type="num" onclick="togglePosSort(this)">仓位<span class="sort-arrow"></span></th>
            </tr>
          </thead>
          <tbody id="posBody"></tbody>
        </table>
      </div>
    </div>

    <div id="clearedCard" class="card" style="margin-top:10px;">
      <div class="topbar" style="margin-bottom:0;">
        <div>
          <span class="label" style="font-size:13px;color:var(--text);font-weight:700;">历史已清仓股票（已落袋复盘）</span>
          <span id="clearedSummary" class="badge">加载中</span>
        </div>
        <button id="clearedToggleBtn" class="ghost" onclick="toggleClearedCollapse()">展开</button>
      </div>
      <div id="clearedTableWrap" class="table-wrap" style="display:none;margin-top:8px;">
        <table>
          <thead>
            <tr id="clearedHead">
              <th class="sortable" data-key="name" data-type="text" onclick="toggleClearedSort(this)">证券<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="last_sell_date" data-type="text" onclick="toggleClearedSort(this)">清仓日期<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="avg_buy_price" data-type="num" onclick="toggleClearedSort(this)">买入均价<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="avg_sell_price" data-type="num" onclick="toggleClearedSort(this)">卖出均价<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="realized_pnl" data-alt-key="realized_pnl_rate" data-type="num" onclick="toggleClearedSort(this)">已实现盈亏<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="total_fees" data-type="num" onclick="toggleClearedSort(this)">累计费用<span class="sort-arrow"></span></th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody id="clearedBody"></tbody>
        </table>
      </div>
    </div>

    <div class="tabs">
      <button class="tab-btn active" onclick="switchTab('trade', this)">记一笔买卖</button>
      <button class="tab-btn" onclick="switchTab('activity', this)">成交与资金流水</button>
      <button class="tab-btn" onclick="switchTab('watchlist', this)">自选股 & 分组</button>
      <button class="tab-btn" onclick="switchTab('import', this)">AI 识图 / 导表</button>
      <button class="tab-btn" onclick="switchTab('calibrate', this)">持仓快照校准</button>
      <button class="tab-btn" onclick="switchTab('settings', this)">AI接口 / 费率 / 设置</button>
    </div>

    <div id="panel-trade" class="card panel active">
      <div class="label" style="margin-bottom:8px;">只需输入代码、成交价、股数，系统按费率模板自动预填总费用（可手工覆写）</div>
      <div class="form-grid">
        <label class="field">证券代码<input id="tSymbol" placeholder="如 600519 或 589560" oninput="previewFee()" /></label>
        <label class="field">方向
          <select id="tSide" onchange="previewFee()">
            <option value="BUY">买入</option>
            <option value="SELL">卖出</option>
          </select>
        </label>
        <label class="field">成交价(元)<input id="tPrice" type="number" step="0.001" placeholder="70.00" oninput="previewFee()" /></label>
        <label class="field">成交股数<input id="tQty" type="number" step="100" placeholder="100" oninput="previewFee()" /></label>
        <label class="field">总费用(留空自动估算)<input id="tFee" type="number" step="0.01" placeholder="自动估算" /></label>
        <label class="field">简称(可选)<input id="tName" placeholder="自动拉取" /></label>
      </div>
      <div id="feePreview" class="sub" style="margin-bottom:8px;">费用预估：请输入代码、成交价与股数</div>
      <button class="primary" onclick="submitTrade()">提交成交</button>
      <hr class="sep" />
      <div class="form-grid">
        <label class="field">银证转账金额(正为转入，负为转出)<input id="transferAmt" type="number" step="0.01" placeholder="例如 50000 或 -5000" /></label>
        <label class="field">转账备注(可选)<input id="transferNote" placeholder="例如 招行转入 / 盈利提取" /></label>
      </div>
      <button class="ghost" onclick="submitTransfer()">记录银证转账</button>
      <div id="tradeMsg" class="msg"></div>
    </div>

    <div id="panel-activity" class="card panel">
      <div class="label" style="margin-bottom:8px;">买卖成交与银证转账历史流水（SQLite 索引分页查询，按时间倒序）</div>
      <div class="form-grid">
        <label class="field">流水类型
          <select id="logActionFilter" onchange="loadActivityLog(1)">
            <option value="">全部记录</option>
            <option value="TRADE">仅买卖成交</option>
            <option value="TRANSFER">仅银证转账</option>
            <option value="BUY">买入 (BUY)</option>
            <option value="SELL">卖出 (SELL)</option>
            <option value="CASH_IN">银证转入</option>
            <option value="CASH_OUT">银证转出</option>
          </select>
        </label>
        <label class="field">代码或名称筛选
          <input id="logSymbolFilter" placeholder="如 600519 或 茅台" onkeydown="if(event.key==='Enter')loadActivityLog(1)" />
        </label>
        <label class="field">起始日期<input id="logDateFrom" type="date" onchange="loadActivityLog(1)" /></label>
        <label class="field">结束日期<input id="logDateTo" type="date" onchange="loadActivityLog(1)" /></label>
        <label class="field">每页显示行数
          <select id="logPageSize" onchange="loadActivityLog(1)">
            <option value="25" selected>25 行/页</option>
            <option value="50">50 行/页</option>
            <option value="100">100 行/页</option>
            <option value="200">200 行/页</option>
          </select>
        </label>
      </div>
      <div class="pill-row">
        <button class="primary" onclick="loadActivityLog(1)">查询流水</button>
        <button class="ghost" onclick="resetActivityFilter()">重置筛选</button>
        <span id="logSummary" class="sub">加载中...</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>日期 / 时间</th>
              <th style="text-align:left;">类型</th>
              <th style="text-align:left;">证券 / 说明</th>
              <th>股数</th>
              <th>成交价</th>
              <th>成交/转账金额</th>
              <th>费用</th>
            </tr>
          </thead>
          <tbody id="activityLogBody"></tbody>
        </table>
      </div>
      <div class="pill-row" style="margin-top:10px;margin-bottom:0;justify-content:flex-end;">
        <button id="logPrevBtn" class="ghost" onclick="stepActivityPage(-1)">上一页</button>
        <span id="logPageInfo" class="sub">1 / 1</span>
        <button id="logNextBtn" class="ghost" onclick="stepActivityPage(1)">下一页</button>
      </div>
    </div>

    <div id="panel-watchlist" class="card panel">
      <div class="label" style="margin-bottom:8px;">自选股分组管理（支持一只股票同时归属多个分组；Zero 按 3 进入自选页、按 G 切换分组）</div>
      <div id="wlGroupPills" class="pill-row"></div>
      <div class="form-grid">
        <label class="field">新建/重命名分组名称<input id="wlNewGroupName" placeholder="如：AI算力 / 红利ETF / 待建仓" /></label>
        <label class="field">手动添加自选股（支持逗号/空格批量填多个代码）
          <input id="wlBatchCodes" placeholder="例如 600519 300750 589560" />
        </label>
        <label class="field">备注(可选)<input id="wlNote" placeholder="如：回调关注" /></label>
      </div>
      <div class="label" style="margin-bottom:6px;">选择加入的目标分组（可多选，一只股票可同时属于多个分组）：</div>
      <div id="wlAddGroupChecks" class="pill-row"></div>
      <div class="pill-row">
        <button class="ghost" onclick="createWatchlistGroup()">+ 新建分组</button>
        <button class="ghost" onclick="renameCurrentGroup()">重命名当前组</button>
        <button class="ghost" onclick="deleteCurrentGroup()">删除当前组</button>
        <button class="primary" onclick="addManualWatchlist()">添加到已选分组</button>
      </div>
      <div id="wlItemGroupEditor" class="card" style="display:none;margin:10px 0;background:#0f172a;">
        <div id="wlEditorTitle" class="label" style="color:var(--accent);margin-bottom:8px;">编辑分组归属</div>
        <div id="wlEditorChecks" class="pill-row"></div>
        <div class="pill-row" style="margin-bottom:0;">
          <button class="primary" onclick="saveItemGroups()">保存多分组归属</button>
          <button class="ghost" onclick="closeItemGroupEditor()">取消</button>
        </div>
      </div>
      <div class="table-wrap" style="margin-top:8px;">
        <table>
          <thead>
            <tr id="wlHead">
              <th class="sortable" data-key="name" data-type="text" onclick="toggleWlSort(this)">证券<span class="sort-arrow"></span></th>
              <th style="text-align:left;">所属分组</th>
              <th class="sortable" data-key="is_held" data-type="num" onclick="toggleWlSort(this)">状态<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="last_price" data-type="num" onclick="toggleWlSort(this)">现价<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="change_percent" data-type="num" onclick="toggleWlSort(this)">涨跌幅<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="pe_dynamic" data-type="nullable_num" onclick="toggleWlSort(this)">PE动 / PB<span class="sort-arrow"></span></th>
              <th class="sortable" data-key="note" data-type="text" onclick="toggleWlSort(this)">备注<span class="sort-arrow"></span></th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody id="wlBody"></tbody>
        </table>
      </div>
      <hr class="sep" />
      <div class="label" style="margin-bottom:8px;">自选股分组 JSON 批量导入 / 导出（仅更新自选股与分组，绝不影响持仓与资金）</div>
      <div class="pill-row">
        <input id="wlJsonFile" type="file" accept=".json" style="width:auto;" />
        <select id="wlImportMode" style="width:auto;">
          <option value="false">合并导入（保留现有分组并去重）</option>
          <option value="true">替换全部自选分组（保留持仓与资金）</option>
        </select>
        <button class="primary" onclick="importWatchlistJson()">导入自选 JSON</button>
        <a href="/api/watchlist/export" download="watchlist_groups.json"><button class="ghost" type="button">导出自选 JSON</button></a>
      </div>
      <div id="wlMsg" class="msg"></div>
    </div>

    <div id="panel-import" class="card panel">
      <div class="label" style="margin-bottom:8px;">AI 自动解析图片（支持交易流水截图、持仓截图、自选股截图；请先在「设置」页配置 OpenRouter 等视觉接口）</div>
      <div class="form-grid">
        <label class="field">截图识别类型
          <select id="ocrMode" onchange="toggleOcrTargetGroup()">
            <option value="trades">交易流水 / 交割单截图（自动反算精确手续费）</option>
            <option value="holdings">持仓汇总截图（生成差异 Diff 校准）</option>
            <option value="watchlist">自选股列表截图（导入指定自选分组）</option>
          </select>
        </label>
        <label class="field" id="ocrGroupWrap" style="display:none;">导入目标自选分组
          <select id="ocrTargetGroup"></select>
        </label>
        <label class="field">选择截图图片（或直接下方粘贴）
          <input id="ocrFile" type="file" accept="image/*" onchange="onOcrFileInputChange(event)" />
        </label>
      </div>
      <div id="ocrPasteZone" class="paste-zone" tabindex="0">
        <div id="ocrPasteHint" class="paste-hint">支持直接按 Cmd+V / Ctrl+V 粘贴剪贴板截图，或将图片拖入此区域（无需先保存成文件）</div>
        <div id="ocrPreviewWrap" class="paste-preview" style="display:none;">
          <img id="ocrPreviewImg" alt="待识别截图预览" />
          <div class="paste-meta">
            <div id="ocrImageInfo" class="sub"></div>
            <button class="ghost" type="button" onclick="clearOcrImage()">清除图片</button>
          </div>
        </div>
      </div>
      <div class="pill-row">
        <button id="ocrSubmitBtn" class="primary" onclick="uploadOcrImage()">AI 自动解析截图</button>
        <button id="ocrReadClipboardBtn" class="ghost" type="button" style="display:none;" onclick="readClipboardImage()">从剪贴板读取</button>
        <span id="ocrStatusHint" class="sub"></span>
      </div>

      <div id="tradesDraftArea" style="display:none;margin-top:12px;">
        <div class="label" style="margin-bottom:6px;">识别出的交易流水草稿（已自动过滤配号/逆回购并反算手续费，可勾选核对）</div>
        <div id="tradesWarnings" class="sub" style="color:var(--warn);margin-bottom:6px;"></div>
        <div class="form-grid">
          <label class="field">入账方式
            <select id="batchResetMode">
              <option value="false" selected>追加记入当前账本（默认·日常增量成交）</option>
              <option value="true">清空原持仓与历史，仅按此流水从头重算（慎用）</option>
            </select>
          </label>
          <label class="field">末行可用资金校准(留空按流水推算)
            <input id="batchFinalCash" type="number" step="0.01" placeholder="自动识别末行本次金额" />
          </label>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr><th>选</th><th>日期</th><th>操作</th><th>状态</th><th>代码</th><th>名称</th><th>股数</th><th>均价</th><th>费用/金额</th></tr>
            </thead>
            <tbody id="tradesDraftBody"></tbody>
          </table>
        </div>
        <div style="margin-top:10px;">
          <button class="primary" onclick="applyTradesBatch()">确认勾选记录并批量入账</button>
        </div>
      </div>

      <div id="holdingsDraftArea" style="display:none;margin-top:12px;">
        <div class="label" style="margin-bottom:6px;">持仓草稿与当前账本差异（请核对后再确认覆盖）</div>
        <div id="draftWarnings" class="sub" style="color:var(--warn);margin-bottom:6px;"></div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>变更</th><th>代码</th><th>名称</th><th>原股数</th><th>新股数</th><th>原均价</th><th>新均价</th></tr></thead>
            <tbody id="draftBody"></tbody>
          </table>
        </div>
        <div style="margin-top:10px;">
          <button class="primary" onclick="applyPendingHoldingsDraft()">确认无误，应用到账本</button>
        </div>
      </div>

      <div id="wlDraftArea" style="display:none;margin-top:12px;">
        <div class="label" style="margin-bottom:6px;">识别出的自选股草稿（核对后一键加入所选分组）</div>
        <div id="wlDraftWarnings" class="sub" style="color:var(--warn);margin-bottom:6px;"></div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>选</th><th>代码</th><th>名称</th><th>类型</th></tr></thead>
            <tbody id="wlDraftBody"></tbody>
          </table>
        </div>
        <div style="margin-top:10px;">
          <button class="primary" onclick="applyWatchlistDraft()">确认导入到自选分组</button>
        </div>
      </div>

      <hr class="sep" />
      <div class="form-grid">
        <label class="field">或导入长江证券汇智版 / 同花顺 CSV/TSV 持仓导出表
          <input id="brokerFile" type="file" accept=".csv,.tsv,.txt" />
        </label>
      </div>
      <button class="ghost" onclick="uploadBrokerFile()">解析持仓导出表</button>
      <div id="importMsg" class="msg"></div>
    </div>

    <div id="panel-calibrate" class="card panel">
      <div class="label" style="margin-bottom:8px;">直接核对并覆盖当前资金与持仓（用于首次录入或尾差校准）</div>
      <div class="form-grid">
        <label class="field">可用资金(元)<input id="cCashAvail" type="number" step="0.01" /></label>
        <label class="field">冻结资金(元)<input id="cCashFrozen" type="number" step="0.01" value="0" /></label>
        <label class="field">昨收总资产基准(可选)<input id="cPrevAsset" type="number" step="0.01" placeholder="留空保持当前" /></label>
      </div>
      <div id="calRows"></div>
      <div class="pill-row" style="margin-top:8px;">
        <button class="ghost" onclick="addCalRow()">+ 添加持仓行</button>
        <button class="primary" onclick="submitCalibrate()">保存校准快照</button>
      </div>
      <div id="calMsg" class="msg"></div>
    </div>

    <div id="panel-settings" class="card panel">
      <div class="label" style="margin-bottom:8px;">AI 视觉解析接口配置（保存于设备本地 config/local.json，绝不随账本导出）</div>
      <div class="pill-row">
        <button class="ghost" type="button" onclick="applyOcrPreset('openrouter')">一键填入 OpenRouter（推荐识图）</button>
        <button class="ghost" type="button" onclick="applyOcrPreset('deepseek')">填入 DeepSeek 端点</button>
        <button class="ghost" type="button" onclick="applyOcrPreset('custom')">自定义 OpenAI 兼容</button>
      </div>
      <div class="sub" style="margin-bottom:8px;">提示：图片自动解析需要支持多模态视觉的模型（如 OpenRouter 的 <code>google/gemini-2.5-flash</code>、<code>openai/gpt-4o-mini</code> 或 <code>qwen/qwen2.5-vl-72b-instruct</code>；DeepSeek 官方纯文本模型暂不支持直接传图）。</div>
      <div class="form-grid">
        <label class="field">API Endpoint URL<input id="oEndpoint" placeholder="https://openrouter.ai/api/v1/chat/completions" /></label>
        <label class="field">模型名称 Model<input id="oModel" placeholder="google/gemini-2.5-flash" /></label>
        <label class="field">API Key（已保存时留空保持不变）<input id="oApiKey" type="password" autocomplete="new-password" data-1p-ignore="true" placeholder="sk-or-v1-..." /></label>
        <label class="field">超时(秒)<input id="oTimeout" type="number" min="5" max="120" value="30" /></label>
      </div>
      <button class="primary" onclick="saveOcrConfig()">保存 AI 视觉接口配置</button>

      <hr class="sep" />
      <div class="label" style="margin-bottom:8px;">运行策略、自动息屏与定时开关屏（即时生效；开启定时后，亮屏时段内保持常亮，时段外无操作按息屏超时自动关屏）</div>
      <div class="form-grid">
        <label class="field">盘中行情刷新间隔(秒，推荐 2.5~4)<input id="sTradingPoll" type="number" step="0.5" min="1" max="60" /></label>
        <label class="field">休市行情刷新间隔(秒，默认 60)<input id="sIdlePoll" type="number" step="5" min="5" max="600" /></label>
        <label class="field">无操作自动关屏(秒，0=关闭，如 300)<input id="sScreenOffIdle" type="number" step="30" min="0" max="86400" /></label>
        <label class="field">定时自动开关屏
          <select id="sScreenScheduleEnabled">
            <option value="false">关闭</option>
            <option value="true">开启（按设定时刻自动亮屏/关屏）</option>
          </select>
        </label>
        <label class="field">自动亮屏时间(如开盘前 09:10)<input id="sScreenWakeTime" type="time" value="09:10" /></label>
        <label class="field">自动关屏时间(如休市后 15:30)<input id="sScreenSleepTime" type="time" value="15:30" /></label>
        <label class="field">定时开关屏生效日期
          <select id="sScreenTradingOnly">
            <option value="true">仅工作日/交易日（周末不自动亮屏）</option>
            <option value="false">每天</option>
          </select>
        </label>
        <label class="field">正常/唤醒亮度(10~100%)<input id="sBacklightActive" type="number" min="10" max="100" /></label>
        <label class="field">盘后自动调暗（不完全关屏）
          <select id="sBacklightTakeover">
            <option value="false">关闭</option>
            <option value="true">开启（收盘无操作后降为调暗亮度）</option>
          </select>
        </label>
        <label class="field">盘后调暗亮度(0=息屏)<input id="sBacklightDim" type="number" min="0" max="100" /></label>
        <label class="field">收盘无操作调暗超时(秒)<input id="sBacklightTimeout" type="number" min="10" max="3600" /></label>
        <label class="field">CardputerZero 屏幕风格（物理机也可按 T 热切）
          <select id="sUiStyle">
            <option value="terminal">像素终端风（JetBrainsMono + 普惠体，默认）</option>
            <option value="pixel">纯正点阵像素风（Fusion Pixel 1-bit 无抗锯齿）</option>
          </select>
        </label>
        <label class="field">走势图默认周期
          <select id="sChartDefaultPeriod">
            <option value="intraday">分时走势</option>
            <option value="5m">5分钟 K 线</option>
            <option value="15m">15分钟 K 线</option>
            <option value="30m">30分钟 K 线</option>
            <option value="60m">60分钟 K 线</option>
            <option value="1D">日 K 线</option>
            <option value="1W">周 K 线</option>
            <option value="1M">月 K 线</option>
          </select>
        </label>
        <label class="field">K 线默认叠加均线（MA5/10/20）
          <select id="sChartShowMa">
            <option value="true">开启</option>
            <option value="false">关闭</option>
          </select>
        </label>
        <label class="field">走势图默认显示持仓成本线
          <select id="sChartShowCostLine">
            <option value="true">开启（脱敏时自动隐藏）</option>
            <option value="false">关闭</option>
          </select>
        </label>
      </div>
      <button class="primary" onclick="saveRuntimeSettings()">保存运行、显示与图表设置</button>

      <hr class="sep" />
      <div class="label" style="margin-bottom:8px;">独立股票历史行情缓存库（<code>data/market_cache.db</code>，与个人账本库完全物理隔离）</div>
      <div class="cache-stat-grid">
        <div class="val-cell"><div class="val-k">缓存库大小</div><div id="mcDbSize" class="val-v">--</div><div id="mcDbPath" class="val-s">-</div></div>
        <div class="val-cell"><div class="val-k">已缓存标的数量</div><div id="mcSymbolCount" class="val-v">--</div><div class="val-s">持仓 + 自选 + 查询过</div></div>
        <div class="val-cell"><div class="val-k">历史 K 线 / 分时条数</div><div id="mcBarCount" class="val-v">--</div><div id="mcIntradayCount" class="val-s">分时 -- 条</div></div>
        <div class="val-cell"><div class="val-k">缓存命中率</div><div id="mcHitRate" class="val-v">--</div><div id="mcHitDetail" class="val-s">命中 0 / 未命中 0</div></div>
      </div>
      <div class="pill-row">
        <button class="ghost" type="button" onclick="loadMarketCacheStats()">刷新缓存统计</button>
        <button class="ghost" type="button" onclick="clearMarketCache()" style="border-color:#ef444466;color:#f87171;">清空历史行情缓存</button>
        <span class="sub">清空仅重置 <code>market_cache.db</code>，绝不影响 <code>ledger.db</code> 账本与资金记录</span>
      </div>

      <hr class="sep" />
      <div class="label" style="margin-bottom:8px;">长江证券个人费率模板（参考长江证券 2025-07-04 费用公示，记买卖自动预填总费用）</div>
      <div class="form-grid">
        <label class="field">股票佣金率(如 0.0002154)<input id="fStockRate" step="0.0000001" /></label>
        <label class="field">股票最低佣金(元，起点5)<input id="fStockMin" step="0.01" /></label>
        <label class="field">ETF 佣金率<input id="fEtfRate" step="0.0000001" /></label>
        <label class="field">ETF 最低佣金(元，起点5)<input id="fEtfMin" step="0.01" /></label>
        <label class="field">卖出印花税率(默认 0.0005)<input id="fStampRate" step="0.00001" /></label>
        <label class="field">过户费率(默认 0.00001)<input id="fTransferRate" step="0.000001" /></label>
        <label class="field">佣金口径（全佣 vs 净佣）
          <select id="fInclReg">
            <option value="true">全佣模式（佣金已含经手费+证管费）</option>
            <option value="false">净佣模式（另收规费 0.0541‰）</option>
          </select>
        </label>
        <label class="field">规费率(经手0.0341‰+证管0.02‰)<input id="fRegRate" step="0.0000001" /></label>
      </div>
      <button class="primary" onclick="saveFeeProfile()">保存费率模板</button>

      <hr class="sep" />
      <div class="label" style="margin-bottom:8px;">账本完整备份与恢复（推荐 SQLite 单文件备份；同时兼容 JSON 完整导入导出）</div>
      <div id="dbBackupRow" class="pill-row">
        <a href="/api/export/db" download="ledger_backup.db"><button class="primary" type="button">下载 SQLite 单文件备份 (.db)</button></a>
        <input id="dbRestoreFile" type="file" accept=".db,.sqlite,.sqlite3" style="width:auto;" />
        <button class="ghost" onclick="restoreDbBackup()">恢复 SQLite 备份</button>
      </div>
      <div class="pill-row">
        <a href="/api/export" download="ledger_backup.json"><button class="ghost" type="button">下载 JSON 完整备份</button></a>
        <input id="jsonRestoreFile" type="file" accept=".json" style="width:auto;" />
        <button class="ghost" onclick="restoreJsonBackup()">恢复 JSON 备份</button>
      </div>
      <div id="settingsMsg" class="msg"></div>
    </div>
  </div>

  <div id="chartModalBackdrop" class="chart-modal-backdrop" onclick="onChartBackdropClick(event)">
    <div class="chart-modal" role="dialog" aria-modal="true" aria-labelledby="chartModalTitle">
      <div class="chart-modal-head">
        <div>
          <div class="chart-title-row">
            <span id="chartModalTitle" class="chart-title">--</span>
            <span id="chartModalCode" class="badge">--</span>
            <span id="chartModalType" class="badge">--</span>
            <span id="chartModalCacheBadge" class="badge">--</span>
          </div>
          <div class="chart-price-row">
            <span id="chartModalPrice" class="chart-price-big">--</span>
            <span id="chartModalChg" class="chart-chg-big">--</span>
            <span id="chartModalCostHint" class="sub"></span>
          </div>
        </div>
        <button class="ghost" type="button" onclick="closeChartModal()">关闭 ×</button>
      </div>

      <div id="chartValGrid" class="val-grid"></div>

      <div class="period-bar">
        <div id="chartPeriodBtns" class="period-group">
          <button class="period-btn" type="button" data-period="intraday" onclick="switchChartPeriod('intraday')">分时</button>
          <button class="period-btn" type="button" data-period="5m" onclick="switchChartPeriod('5m')">5m</button>
          <button class="period-btn" type="button" data-period="15m" onclick="switchChartPeriod('15m')">15m</button>
          <button class="period-btn" type="button" data-period="30m" onclick="switchChartPeriod('30m')">30m</button>
          <button class="period-btn" type="button" data-period="60m" onclick="switchChartPeriod('60m')">60m</button>
          <button class="period-btn" type="button" data-period="1D" onclick="switchChartPeriod('1D')">日K</button>
          <button class="period-btn" type="button" data-period="1W" onclick="switchChartPeriod('1W')">周K</button>
          <button class="period-btn" type="button" data-period="1M" onclick="switchChartPeriod('1M')">月K</button>
        </div>
        <div class="chart-opts">
          <label class="chk-pill"><input id="chartToggleMa" type="checkbox" checked onchange="onChartOptChanged()" />MA均线</label>
          <label id="chartCostWrap" class="chk-pill"><input id="chartToggleCost" type="checkbox" checked onchange="onChartOptChanged()" />持仓成本线</label>
          <button class="ghost" type="button" onclick="refreshActiveChart(true)">强制刷新</button>
        </div>
      </div>

      <div class="crosshair-bar">
        <div id="chartReadout">移动鼠标或单指在图上滑动查看精确价量</div>
        <div id="chartLegend" class="chart-legend"></div>
      </div>

      <div class="chart-canvas-wrap">
        <canvas id="stockChartCanvas"></canvas>
        <div id="chartCanvasMsg" class="chart-overlay-msg">加载走势数据中...</div>
      </div>

      <div class="chart-modal-foot">
        <span id="chartSourceFoot">数据源：--</span>
        <span>快捷键：ESC 关闭 · ←/→ 切换周期</span>
      </div>
    </div>
  </div>

  <script>
    const MAX_OCR_IMAGE_BYTES = 10 * 1024 * 1024;
    let privacyMode = false;
    let latestSnapshot = null;
    let latestLedger = null;
    let activeWatchlistGroupId = "__ALL__";
    let selectedAddGroupIds = new Set();
    let wlGroupSignature = "";
    let editingWlSymbol = null;
    let pendingHoldingsDraft = null;
    let pendingTradesDraft = null;
    let pendingWatchlistDraft = null;
    let pendingOcrImageFile = null;
    let pendingOcrPreviewUrl = "";
    let isOcrSubmitting = false;
    let posSort = { key: "weight_ratio", type: "num", dir: -1 };
    let wlSort = { key: "change_percent", type: "num", dir: -1 };
    let clearedSort = { key: "last_sell_date", type: "text", dir: -1 };
    let latestClearedData = null;
    let clearedCollapsed = true;
    let activityPage = 1;
    let activityTotalPages = 1;

    function escapeHtml(raw) {
      return String(raw ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function sortItems(list, state) {
      const copied = list.slice();
      if (!state.key) {
        return copied;
      }
      copied.sort((a, b) => {
        if (state.type === "text") {
          const sa = String(a[state.key] || "");
          const sb = String(b[state.key] || "");
          return sa.localeCompare(sb, "zh-CN") * state.dir;
        }
        if (state.type === "nullable_num") {
          const va = a[state.key];
          const vb = b[state.key];
          const aEmpty = va === null || va === undefined || va === "" || Number.isNaN(Number(va));
          const bEmpty = vb === null || vb === undefined || vb === "" || Number.isNaN(Number(vb));
          if (aEmpty && bEmpty) {
            return 0;
          }
          if (aEmpty) {
            return 1;
          }
          if (bEmpty) {
            return -1;
          }
          return (Number(va) - Number(vb)) * state.dir;
        }
        const na = Number(a[state.key] || 0);
        const nb = Number(b[state.key] || 0);
        return (na - nb) * state.dir;
      });
      return copied;
    }

    function updateSortHeaderIcons(rowId, state) {
      const row = document.getElementById(rowId);
      if (!row) {
        return;
      }
      row.querySelectorAll("th.sortable").forEach((th) => {
        const arrow = th.querySelector(".sort-arrow");
        const primaryKey = th.dataset.key;
        const altKey = th.dataset.altKey || "";
        const isPrimary = primaryKey === state.key;
        const isAlt = Boolean(altKey) && altKey === state.key;
        const isActive = isPrimary || isAlt;
        th.classList.toggle("active", isActive);
        if (arrow) {
          if (!isActive) {
            arrow.textContent = "";
          } else if (altKey) {
            const prefix = isAlt ? "%" : "额";
            arrow.textContent = prefix + (state.dir < 0 ? "▼" : "▲");
          } else {
            arrow.textContent = state.dir < 0 ? "▼" : "▲";
          }
        }
      });
    }

    function togglePosSort(th) {
      const primaryKey = th.dataset.key;
      const altKey = th.dataset.altKey || "";
      const type = th.dataset.type || "num";
      if (altKey) {
        // 双维度列（当日盈亏 / 持仓浮盈）：金额降序 -> 金额升序 -> 百分比降序 -> 百分比升序 循环切换
        if (posSort.key === primaryKey && posSort.dir < 0) {
          posSort = { key: primaryKey, type, dir: 1 };
        } else if (posSort.key === primaryKey && posSort.dir > 0) {
          posSort = { key: altKey, type, dir: -1 };
        } else if (posSort.key === altKey && posSort.dir < 0) {
          posSort = { key: altKey, type, dir: 1 };
        } else {
          posSort = { key: primaryKey, type, dir: -1 };
        }
      } else if (posSort.key === primaryKey) {
        posSort.dir = -posSort.dir;
      } else {
        posSort = { key: primaryKey, type, dir: type === "text" ? 1 : -1 };
      }
      renderPositionsView();
    }

    function toggleWlSort(th) {
      const key = th.dataset.key;
      const type = th.dataset.type || "num";
      if (wlSort.key === key) {
        wlSort.dir = -wlSort.dir;
      } else {
        wlSort = { key, type, dir: type === "text" ? 1 : -1 };
      }
      renderWatchlistView();
    }

    function authHeaders() {
      const pin = document.getElementById("pinInput").value.trim();
      const headers = { "Content-Type": "application/json" };
      if (pin) {
        headers["X-Write-Pin"] = pin;
      }
      return headers;
    }

    function fmtMoney(v, signed) {
      if (privacyMode) {
        return "****";
      }
      const n = Number(v || 0);
      const absStr = Math.abs(n).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
      if (signed) {
        return (n > 0 ? "+" : n < 0 ? "-" : "") + absStr;
      }
      return (n < 0 ? "-" : "") + absStr;
    }

    function fmtQty(v, suffix) {
      if (privacyMode) {
        return "****";
      }
      const n = Number(v || 0);
      if (n <= 0) {
        return "-";
      }
      return String(n) + (suffix || "");
    }

    function fmtPct(v, signed) {
      const n = Number(v || 0) * 100;
      const prefix = signed && n > 0 ? "+" : "";
      return prefix + n.toFixed(2) + "%";
    }

    function dirClass(v) {
      const n = Number(v || 0);
      return n > 0 ? "up" : n < 0 ? "down" : "";
    }

    function setMsg(id, text, isErr) {
      const el = document.getElementById(id);
      el.textContent = text;
      el.className = "msg " + (isErr ? "err" : "ok");
    }

    function togglePrivacy() {
      privacyMode = !privacyMode;
      loadSnapshot();
      renderClearedPositionsView();
      if (document.getElementById("panel-activity").classList.contains("active")) {
        loadActivityLog(activityPage);
      }
      if (chartState.open && chartState.data) {
        renderChartHeaderAndValuation(chartState.data);
        drawStockChart();
      }
    }

    function switchTab(name, btn) {
      document.querySelectorAll(".panel").forEach((el) => el.classList.remove("active"));
      document.querySelectorAll(".tab-btn").forEach((el) => el.classList.remove("active"));
      document.getElementById("panel-" + name).classList.add("active");
      btn.classList.add("active");
      if (name === "activity") {
        loadActivityLog(activityPage);
      }
      if (name === "calibrate" || name === "settings") {
        loadLedger();
        loadOcrConfig();
      }
      if (name === "settings") {
        loadMarketCacheStats();
      }
      if (name === "import") {
        loadOcrConfig();
        populateOcrGroupSelect();
      }
    }

    function toggleOcrTargetGroup() {
      const mode = document.getElementById("ocrMode").value;
      document.getElementById("ocrGroupWrap").style.display = mode === "watchlist" ? "flex" : "none";
      populateOcrGroupSelect();
    }

    function populateOcrGroupSelect() {
      const sel = document.getElementById("ocrTargetGroup");
      if (!latestSnapshot) {
        return;
      }
      const groups = latestSnapshot.watchlist_groups || [];
      const prev = sel.value || activeWatchlistGroupId;
      sel.innerHTML = "";
      groups.forEach((g) => {
        const opt = document.createElement("option");
        opt.value = g.group_id;
        opt.textContent = g.name;
        if (g.group_id === prev) {
          opt.selected = true;
        }
        sel.appendChild(opt);
      });
    }

    function syncAddGroupCheckboxes(groups, forceResetToActive) {
      const sig = groups.map((g) => `${g.group_id}:${g.name}`).join("|");
      const wrap = document.getElementById("wlAddGroupChecks");
      if (!forceResetToActive && sig === wlGroupSignature && wrap.children.length === groups.length) {
        return;
      }
      wlGroupSignature = sig;
      const validIds = new Set(groups.map((g) => g.group_id));
      selectedAddGroupIds = new Set([...selectedAddGroupIds].filter((id) => validIds.has(id)));
      if (forceResetToActive && activeWatchlistGroupId !== "__ALL__" && validIds.has(activeWatchlistGroupId)) {
        selectedAddGroupIds = new Set([activeWatchlistGroupId]);
      } else if (selectedAddGroupIds.size === 0 && groups.length > 0) {
        const fallback = activeWatchlistGroupId !== "__ALL__" && validIds.has(activeWatchlistGroupId)
          ? activeWatchlistGroupId
          : groups[0].group_id;
        selectedAddGroupIds.add(fallback);
      }

      wrap.innerHTML = "";
      groups.forEach((g) => {
        const label = document.createElement("label");
        label.className = "chk-pill";
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.value = g.group_id;
        chk.checked = selectedAddGroupIds.has(g.group_id);
        chk.onchange = () => {
          if (chk.checked) {
            selectedAddGroupIds.add(g.group_id);
          } else {
            selectedAddGroupIds.delete(g.group_id);
          }
        };
        label.appendChild(chk);
        label.appendChild(document.createTextNode(g.name));
        wrap.appendChild(label);
      });
    }

    function buildSymbolGroupsMap(groups) {
      const map = new Map();
      groups.forEach((g) => {
        (g.items || []).forEach((item) => {
          if (!map.has(item.symbol)) {
            map.set(item.symbol, []);
          }
          map.get(item.symbol).push({ group_id: g.group_id, name: g.name });
        });
      });
      return map;
    }

    function openItemGroupEditor(symbol, name) {
      const groups = (latestSnapshot && latestSnapshot.watchlist_groups) || [];
      const symMap = buildSymbolGroupsMap(groups);
      const currentIds = new Set((symMap.get(symbol) || []).map((g) => g.group_id));
      editingWlSymbol = { symbol, name };
      document.getElementById("wlEditorTitle").textContent = `编辑多分组归属：${name} (${symbol})`;
      const wrap = document.getElementById("wlEditorChecks");
      wrap.innerHTML = "";
      groups.forEach((g) => {
        const label = document.createElement("label");
        label.className = "chk-pill";
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.className = "wl-edit-grp-chk";
        chk.value = g.group_id;
        chk.checked = currentIds.has(g.group_id);
        label.appendChild(chk);
        label.appendChild(document.createTextNode(g.name));
        wrap.appendChild(label);
      });
      document.getElementById("wlItemGroupEditor").style.display = "block";
    }

    function closeItemGroupEditor() {
      editingWlSymbol = null;
      document.getElementById("wlItemGroupEditor").style.display = "none";
    }

    async function saveItemGroups() {
      if (!editingWlSymbol) {
        return;
      }
      const chosenIds = [];
      document.querySelectorAll(".wl-edit-grp-chk").forEach((chk) => {
        if (chk.checked) {
          chosenIds.push(chk.value);
        }
      });
      const res = await fetch("/api/watchlist/item-groups", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({
          symbol: editingWlSymbol.symbol,
          name: editingWlSymbol.name,
          group_ids: chosenIds,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("wlMsg", data.message || "更新分组归属失败", true);
        return;
      }
      setMsg("wlMsg", `已更新 ${editingWlSymbol.name} 的分组归属（共 ${chosenIds.length} 个分组）`, false);
      closeItemGroupEditor();
      loadSnapshot();
    }

    function renderWatchlistView() {
      const groups = (latestSnapshot && latestSnapshot.watchlist_groups) || [];
      if (
        activeWatchlistGroupId !== "__ALL__" &&
        groups.length &&
        !groups.some((g) => g.group_id === activeWatchlistGroupId)
      ) {
        activeWatchlistGroupId = "__ALL__";
      }

      const symGroupsMap = buildSymbolGroupsMap(groups);
      const uniqueAllItems = [];
      const seenAll = new Set();
      groups.forEach((g) => {
        (g.items || []).forEach((item) => {
          if (!seenAll.has(item.symbol)) {
            seenAll.add(item.symbol);
            uniqueAllItems.push(item);
          }
        });
      });

      const pills = document.getElementById("wlGroupPills");
      pills.innerHTML = "";
      const allBtn = document.createElement("button");
      allBtn.className = "tab-btn" + (activeWatchlistGroupId === "__ALL__" ? " active" : "");
      allBtn.textContent = `全部自选 (${uniqueAllItems.length})`;
      allBtn.onclick = () => {
        activeWatchlistGroupId = "__ALL__";
        renderWatchlistView();
      };
      pills.appendChild(allBtn);

      groups.forEach((g) => {
        const btn = document.createElement("button");
        btn.className = "tab-btn" + (g.group_id === activeWatchlistGroupId ? " active" : "");
        btn.textContent = `${g.name} (${g.items.length})`;
        btn.onclick = () => {
          activeWatchlistGroupId = g.group_id;
          syncAddGroupCheckboxes(groups, true);
          renderWatchlistView();
        };
        pills.appendChild(btn);
      });

      syncAddGroupCheckboxes(groups, false);

      let displayItems = uniqueAllItems;
      if (activeWatchlistGroupId !== "__ALL__") {
        const activeGroup = groups.find((g) => g.group_id === activeWatchlistGroupId) || { items: [] };
        displayItems = activeGroup.items || [];
      }
      const sortedItems = sortItems(displayItems, wlSort);
      updateSortHeaderIcons("wlHead", wlSort);
      const tbody = document.getElementById("wlBody");
      tbody.innerHTML = "";
      sortedItems.forEach((item) => {
        const decimals = item.security_type === "ETF" ? 3 : 2;
        const itemGroups = symGroupsMap.get(item.symbol) || [];
        const tagsHtml = itemGroups.map((g) => `<span class="grp-tag">${escapeHtml(g.name)}</span>`).join("");
        const safeSym = sanitizeSymbolAttr(item.symbol);
        const safeName = String(item.name || "").replace(/'/g, "");
        const removeBtn = activeWatchlistGroupId !== "__ALL__"
          ? ` <button class="ghost" onclick="removeWatchlistItem('${safeSym}')">移出本组</button>`
          : "";
        const valCellHtml = formatCompactValuationCell(item);
        const tr = document.createElement("tr");
        tr.innerHTML =
          `<td><button class="sym-btn" type="button" onclick="openChartModal('${safeSym}')">` +
          `<span><strong>${escapeHtml(item.name)}</strong><span class="sym-chart-tag">走势</span></span>` +
          `<div class="sub">${escapeHtml(item.symbol)} · ${escapeHtml(item.security_type)}</div></button></td>` +
          `<td style="text-align:left;"><div class="grp-tags">${tagsHtml}</div></td>` +
          `<td>${item.is_held ? '<span class="badge accent">已持仓</span>' : '<span class="badge">自选</span>'}</td>` +
          `<td>${Number(item.last_price).toFixed(decimals)}</td>` +
          `<td class="${dirClass(item.change_percent)}">${fmtPct(item.change_percent, true)}</td>` +
          `<td>${valCellHtml}</td>` +
          `<td>${escapeHtml(item.note || "-")}</td>` +
          `<td><button class="ghost" onclick="openItemGroupEditor('${safeSym}','${escapeHtml(safeName)}')">编组</button>${removeBtn}</td>`;
        tbody.appendChild(tr);
      });
      populateOcrGroupSelect();
    }

    function renderPositionsView() {
      const positions = (latestSnapshot && latestSnapshot.positions) || [];
      const sortedPositions = sortItems(positions, posSort);
      updateSortHeaderIcons("posHead", posSort);
      const tbody = document.getElementById("posBody");
      tbody.innerHTML = "";
      sortedPositions.forEach((p) => {
        const decimals = p.security_type === "ETF" ? 3 : 2;
        const safeSym = sanitizeSymbolAttr(p.symbol);
        const valCellHtml = formatCompactValuationCell(p);
        const tr = document.createElement("tr");
        tr.innerHTML =
          `<td><button class="sym-btn" type="button" onclick="openChartModal('${safeSym}')">` +
          `<span><strong>${escapeHtml(p.name)}</strong><span class="sym-chart-tag">走势</span></span>` +
          `<div class="sub">${escapeHtml(p.symbol)} · ${escapeHtml(p.security_type)}</div></button></td>` +
          `<td>${Number(p.last_price).toFixed(decimals)}</td>` +
          `<td class="${dirClass(p.change_percent)}">${fmtPct(p.change_percent, true)}</td>` +
          `<td>${valCellHtml}</td>` +
          `<td class="${dirClass(p.daily_pnl)}">${fmtMoney(p.daily_pnl, true)}<div class="sub">${fmtPct(p.daily_pnl_rate, true)}</div></td>` +
          `<td>${Number(p.avg_cost_price).toFixed(4)}</td>` +
          `<td style="color:var(--muted)">${Number(p.diluted_cost_price).toFixed(4)}</td>` +
          `<td class="${dirClass(p.holding_pnl)}">${fmtMoney(p.holding_pnl, true)}<div class="sub">${fmtPct(p.holding_pnl_rate, true)}</div></td>` +
          `<td class="${dirClass(p.realized_pnl_cum)}">${fmtMoney(p.realized_pnl_cum, true)}</td>` +
          `<td>${fmtQty(p.quantity)}</td>` +
          `<td>${fmtPct(p.weight_ratio, false)}</td>`;
        tbody.appendChild(tr);
      });
    }

    async function loadSnapshot() {
      const res = await fetch("/api/snapshot");
      const data = await res.json();
      latestSnapshot = data;
      document.getElementById("sessionBadge").textContent = data.session_label + " · " + (data.generated_at || "").slice(11, 19);
      const hb = document.getElementById("healthBadge");
      hb.textContent = data.sync_health + (data.active_source ? " (" + data.active_source + ")" : "");
      hb.className = "badge" + (data.sync_health === "HEALTHY" ? "" : " warn");

      const dEl = document.getElementById("dailyPnl");
      dEl.textContent = fmtMoney(data.daily_pnl, true);
      dEl.className = "value " + dirClass(data.daily_pnl);
      document.getElementById("dailyRate").textContent = fmtPct(data.daily_pnl_rate, true);

      document.getElementById("totalAsset").textContent = fmtMoney(data.total_asset, false);
      document.getElementById("cashInfo").textContent =
        "可用 " + fmtMoney(data.cash_available, false) + " · 仓位 " + fmtPct(data.position_ratio, false);

      const hEl = document.getElementById("holdPnl");
      hEl.textContent = fmtMoney(data.total_holding_pnl, true);
      hEl.className = "value " + dirClass(data.total_holding_pnl);
      document.getElementById("holdRate").textContent = fmtPct(data.total_holding_pnl_rate, true);

      const cEl = document.getElementById("cumPnl");
      cEl.textContent = fmtMoney(data.total_cum_pnl, true);
      cEl.className = "value " + dirClass(data.total_cum_pnl);
      const navStr = Number(data.unit_nav || 1).toFixed(4);
      document.getElementById("realizedInfo").textContent =
        fmtPct(data.total_cum_pnl_rate, true) + " · 净值 " + navStr + " · 落袋 " + fmtMoney(data.total_realized_pnl, true);

      renderPositionsView();
      renderWatchlistView();
    }

    async function loadLedger() {
      const res = await fetch("/api/ledger");
      latestLedger = await res.json();
      document.getElementById("cCashAvail").value = latestLedger.account.cash_available;
      document.getElementById("cCashFrozen").value = latestLedger.account.cash_frozen;
      document.getElementById("cPrevAsset").value = latestLedger.account.prev_close_total_asset || "";

      const rowsEl = document.getElementById("calRows");
      rowsEl.innerHTML = "";
      (latestLedger.positions || []).filter((p) => p.quantity > 0).forEach((p) => addCalRow(p));

      const fp = latestLedger.fee_profile;
      document.getElementById("fStockRate").value = fp.stock_commission_rate;
      document.getElementById("fStockMin").value = fp.stock_min_commission;
      document.getElementById("fEtfRate").value = fp.etf_commission_rate;
      document.getElementById("fEtfMin").value = fp.etf_min_commission;
      document.getElementById("fStampRate").value = fp.stamp_duty_rate;
      document.getElementById("fTransferRate").value = fp.transfer_fee_rate;
      document.getElementById("fRegRate").value = fp.regulatory_fee_rate ?? "0.0000541";
      document.getElementById("fInclReg").value = fp.commission_includes_regulatory === false ? "false" : "true";

      const rs = latestLedger.runtime_settings || {};
      document.getElementById("sTradingPoll").value = rs.trading_poll_seconds ?? 3.0;
      document.getElementById("sIdlePoll").value = rs.idle_poll_seconds ?? 60.0;
      document.getElementById("sScreenOffIdle").value = rs.screen_off_idle_seconds ?? 0;
      document.getElementById("sScreenScheduleEnabled").value = rs.screen_schedule_enabled ? "true" : "false";
      document.getElementById("sScreenWakeTime").value = rs.screen_wake_time || "09:10";
      document.getElementById("sScreenSleepTime").value = rs.screen_sleep_time || "15:30";
      document.getElementById("sScreenTradingOnly").value = rs.screen_schedule_trading_days_only === false ? "false" : "true";
      document.getElementById("sBacklightTakeover").value = rs.backlight_takeover ? "true" : "false";
      document.getElementById("sBacklightActive").value = rs.backlight_active_percent ?? 80;
      document.getElementById("sBacklightDim").value = rs.backlight_dim_percent ?? 15;
      document.getElementById("sBacklightTimeout").value = rs.backlight_idle_timeout_seconds ?? 300;
      document.getElementById("sUiStyle").value = rs.ui_style || "terminal";
      document.getElementById("sChartDefaultPeriod").value = rs.chart_default_period || "intraday";
      document.getElementById("sChartShowMa").value = rs.chart_show_ma === false ? "false" : "true";
      document.getElementById("sChartShowCostLine").value = rs.chart_show_cost_line === false ? "false" : "true";
    }

    async function loadOcrConfig() {
      const res = await fetch("/api/ocr-config");
      const data = await res.json();
      const ocr = data.ocr || {};
      document.getElementById("oEndpoint").value = ocr.endpoint_url || "";
      document.getElementById("oModel").value = ocr.model || "google/gemini-2.5-flash";
      document.getElementById("oTimeout").value = ocr.timeout_seconds || 30;
      document.getElementById("oApiKey").value = "";
      document.getElementById("oApiKey").placeholder = ocr.has_api_key ? `已保存(${ocr.api_key_masked})，留空不变` : "填写 API Key";
      const hint = document.getElementById("ocrStatusHint");
      hint.textContent = ocr.is_configured ? `当前已配置：${ocr.model}` : "尚未配置 AI 视觉接口（请先在「设置」页配置）";
    }

    function applyOcrPreset(kind) {
      if (kind === "openrouter") {
        document.getElementById("oEndpoint").value = "https://openrouter.ai/api/v1/chat/completions";
        document.getElementById("oModel").value = "google/gemini-2.5-flash";
      } else if (kind === "deepseek") {
        document.getElementById("oEndpoint").value = "https://api.deepseek.com/v1/chat/completions";
        document.getElementById("oModel").value = "deepseek-chat";
      } else {
        document.getElementById("oEndpoint").value = "";
        document.getElementById("oModel").value = "qwen2.5vl";
      }
    }

    async function saveOcrConfig() {
      const payload = {
        endpoint_url: document.getElementById("oEndpoint").value.trim(),
        model: document.getElementById("oModel").value.trim(),
        api_key: document.getElementById("oApiKey").value.trim(),
        timeout_seconds: document.getElementById("oTimeout").value.trim() || "30",
      };
      const res = await fetch("/api/ocr-config", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("settingsMsg", data.message || "保存失败", true);
        return;
      }
      setMsg("settingsMsg", "AI 视觉接口配置已保存并即时生效", false);
      loadOcrConfig();
    }

    async function createWatchlistGroup() {
      const name = document.getElementById("wlNewGroupName").value.trim();
      if (!name) {
        setMsg("wlMsg", "请输入分组名称", true);
        return;
      }
      const groupId = "grp_" + Date.now();
      const res = await fetch("/api/watchlist/groups", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ group_id: groupId, name }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("wlMsg", data.message || "新建失败", true);
        return;
      }
      activeWatchlistGroupId = groupId;
      document.getElementById("wlNewGroupName").value = "";
      setMsg("wlMsg", `已新建分组「${name}」`, false);
      loadSnapshot();
    }

    async function renameCurrentGroup() {
      if (activeWatchlistGroupId === "__ALL__") {
        setMsg("wlMsg", "请先点击选中一个具体分组再重命名", true);
        return;
      }
      const name = document.getElementById("wlNewGroupName").value.trim();
      if (!name) {
        setMsg("wlMsg", "请先输入新分组名称", true);
        return;
      }
      const res = await fetch("/api/watchlist/groups", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ group_id: activeWatchlistGroupId, name }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("wlMsg", data.message || "重命名失败", true);
        return;
      }
      document.getElementById("wlNewGroupName").value = "";
      setMsg("wlMsg", `已重命名为「${name}」`, false);
      loadSnapshot();
    }

    async function deleteCurrentGroup() {
      if (activeWatchlistGroupId === "__ALL__") {
        setMsg("wlMsg", "请先点击选中一个具体分组再删除", true);
        return;
      }
      const res = await fetch("/api/watchlist/groups/delete", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ group_id: activeWatchlistGroupId }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("wlMsg", data.message || "删除失败", true);
        return;
      }
      setMsg("wlMsg", "分组已删除", false);
      loadSnapshot();
    }

    async function addManualWatchlist() {
      const raw = document.getElementById("wlBatchCodes").value.trim();
      const note = document.getElementById("wlNote").value.trim();
      if (!raw) {
        setMsg("wlMsg", "请输入至少一个股票或 ETF 代码", true);
        return;
      }
      const targetGroupIds = [...selectedAddGroupIds];
      if (!targetGroupIds.length) {
        setMsg("wlMsg", "请至少勾选一个目标自选分组", true);
        return;
      }
      const codes = raw.split(/[\s,，;；]+/).filter(Boolean);
      const items = codes.map((c) => ({ symbol: c, note }));
      const res = await fetch("/api/watchlist/items", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ group_ids: targetGroupIds, items }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("wlMsg", data.message || "添加失败", true);
        return;
      }
      document.getElementById("wlBatchCodes").value = "";
      document.getElementById("wlNote").value = "";
      setMsg("wlMsg", `已将 ${items.length} 只自选股加入 ${targetGroupIds.length} 个分组并触发刷新`, false);
      loadSnapshot();
    }

    async function importWatchlistJson() {
      const file = document.getElementById("wlJsonFile").files[0];
      if (!file) {
        setMsg("wlMsg", "请先选择自选股分组 JSON 文件", true);
        return;
      }
      const jsonText = await file.text();
      const replaceAll = document.getElementById("wlImportMode").value === "true";
      const res = await fetch("/api/watchlist/import", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ json_text: jsonText, replace_all: replaceAll }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("wlMsg", data.message || "自选股 JSON 导入失败", true);
        return;
      }
      const groupCount = (data.snapshot && data.snapshot.watchlist_groups || []).length;
      document.getElementById("wlJsonFile").value = "";
      setMsg("wlMsg", `已成功导入自选股分组（当前共 ${groupCount} 个分组，已触发行情同步）`, false);
      loadSnapshot();
    }

    async function removeWatchlistItem(symbol) {
      const res = await fetch("/api/watchlist/items/remove", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ group_id: activeWatchlistGroupId, symbol }),
      });
      if (res.ok) {
        setMsg("wlMsg", `已移除 ${symbol}`, false);
        loadSnapshot();
      }
    }

    function addCalRow(pos) {
      const container = document.getElementById("calRows");
      const div = document.createElement("div");
      div.className = "form-grid cal-row";
      div.innerHTML =
        `<input class="cal-sym" placeholder="代码如 600519" value="${pos ? pos.symbol : ""}" />` +
        `<input class="cal-name" placeholder="名称" value="${pos ? pos.name : ""}" />` +
        `<input class="cal-qty" type="number" placeholder="股数" value="${pos ? pos.quantity : ""}" />` +
        `<input class="cal-cost" type="number" step="0.0001" placeholder="移动加权均价" value="${pos ? pos.avg_cost_price : ""}" />` +
        `<button class="ghost" type="button" onclick="this.parentElement.remove()">删除</button>`;
      container.appendChild(div);
    }

    async function previewFee() {
      const symbol = document.getElementById("tSymbol").value.trim();
      const side = document.getElementById("tSide").value;
      const price = document.getElementById("tPrice").value;
      const qty = parseInt(document.getElementById("tQty").value, 10);
      if (!symbol || !price || !qty || qty <= 0) {
        return;
      }
      const res = await fetch("/api/fee-estimate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ symbol, side, price, quantity: qty }),
      });
      const data = await res.json();
      if (data.ok) {
        const regPart = Number(data.regulatory_fee || 0) > 0 ? ` + 规费 ¥${data.regulatory_fee}` : "";
        document.getElementById("feePreview").textContent =
          `自动预估总费用：¥${data.total}（佣金 ¥${data.commission}${regPart} + 印花税 ¥${data.stamp_duty} + 过户费 ¥${data.transfer_fee}）`;
      }
    }

    async function submitTrade() {
      const payload = {
        symbol: document.getElementById("tSymbol").value.trim(),
        side: document.getElementById("tSide").value,
        price: document.getElementById("tPrice").value,
        quantity: parseInt(document.getElementById("tQty").value, 10),
        fee_override: document.getElementById("tFee").value.trim(),
        name: document.getElementById("tName").value.trim(),
      };
      const res = await fetch("/api/trades", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("tradeMsg", data.message || "提交失败", true);
        return;
      }
      setMsg("tradeMsg", `已记录 ${data.trade.side} ${data.trade.symbol} ${data.trade.quantity}股，费用 ¥${data.trade.fee_total}`, false);
      document.getElementById("tFee").value = "";
      loadSnapshot();
      loadActivityLog(1);
      loadClearedPositions();
    }

    async function submitTransfer() {
      const amount = document.getElementById("transferAmt").value.trim();
      const note = document.getElementById("transferNote").value.trim();
      const res = await fetch("/api/cash-transfer", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ amount, note }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("tradeMsg", data.message || "记录失败", true);
        return;
      }
      setMsg("tradeMsg", "银证转账已入账并写入流水", false);
      document.getElementById("transferAmt").value = "";
      document.getElementById("transferNote").value = "";
      loadSnapshot();
      loadActivityLog(1);
    }

    function actionBadgeHtml(action) {
      const labels = {
        BUY: "买入",
        SELL: "卖出",
        CASH_IN: "银证转入",
        CASH_OUT: "银证转出",
      };
      const label = labels[action] || escapeHtml(action);
      return `<span class="act-pill act-${escapeHtml(action)}">${label}</span>`;
    }

    async function loadActivityLog(page) {
      const targetPage = Math.max(1, Number(page || 1));
      const pageSizeEl = document.getElementById("logPageSize");
      const pageSize = pageSizeEl ? Number(pageSizeEl.value || 25) : 25;
      const params = new URLSearchParams();
      params.set("page", String(targetPage));
      params.set("page_size", String(pageSize));
      const action = document.getElementById("logActionFilter").value.trim();
      const symbol = document.getElementById("logSymbolFilter").value.trim();
      const dateFrom = document.getElementById("logDateFrom").value.trim();
      const dateTo = document.getElementById("logDateTo").value.trim();
      if (action) {
        params.set("action", action);
      }
      if (symbol) {
        params.set("symbol", symbol);
      }
      if (dateFrom) {
        params.set("date_from", dateFrom);
      }
      if (dateTo) {
        params.set("date_to", dateTo);
      }

      const res = await fetch("/api/activity-log?" + params.toString());
      const data = await res.json();
      if (!res.ok || !data.ok) {
        document.getElementById("logSummary").textContent = data.message || "流水加载失败";
        return;
      }

      activityPage = data.page || 1;
      activityTotalPages = data.total_pages || 1;
      document.getElementById("logSummary").textContent = `共 ${data.total} 条记录 · 第 ${activityPage} / ${activityTotalPages} 页`;
      document.getElementById("logPageInfo").textContent = `${activityPage} / ${activityTotalPages}`;
      document.getElementById("logPrevBtn").disabled = activityPage <= 1;
      document.getElementById("logNextBtn").disabled = activityPage >= activityTotalPages;

      const tbody = document.getElementById("activityLogBody");
      tbody.innerHTML = "";
      const items = data.items || [];
      if (!items.length) {
        const emptyTr = document.createElement("tr");
        emptyTr.innerHTML = `<td colspan="7" style="text-align:center;color:var(--muted);padding:18px;">暂无匹配的成交或银证转账记录</td>`;
        tbody.appendChild(emptyTr);
        return;
      }

      items.forEach((item) => {
        const tr = document.createElement("tr");
        const timePart = (item.timestamp || "").length >= 19 ? item.timestamp.slice(11, 19) : "";
        const dateHtml = `<strong>${escapeHtml(item.trade_date || "-")}</strong>` + (timePart ? `<div class="sub">${escapeHtml(timePart)}</div>` : "");
        const targetHtml = item.record_type === "TRADE"
          ? `<strong>${escapeHtml(item.name || item.symbol)}</strong><div class="sub">${escapeHtml(item.symbol)}</div>`
          : `<strong>${escapeHtml(item.name || "-")}</strong><div class="sub">资金流水</div>`;
        const qtyStr = item.record_type === "TRADE" ? fmtQty(item.quantity) : "-";
        const priceStr = item.record_type === "TRADE" ? Number(item.price || 0).toFixed(3) : "-";
        const amountStr = fmtMoney(item.amount, false);
        const feeStr = item.record_type === "TRADE"
          ? (privacyMode ? "****" : `¥${Number(item.fee_total || 0).toFixed(2)}` + (item.fee_is_estimated ? '<div class="sub">估算</div>' : ""))
          : "-";

        tr.innerHTML =
          `<td>${dateHtml}</td>` +
          `<td style="text-align:left;">${actionBadgeHtml(item.action)}</td>` +
          `<td style="text-align:left;">${targetHtml}</td>` +
          `<td>${qtyStr}</td>` +
          `<td>${priceStr}</td>` +
          `<td>${amountStr}</td>` +
          `<td>${feeStr}</td>`;
        tbody.appendChild(tr);
      });
    }

    function stepActivityPage(delta) {
      const next = activityPage + delta;
      if (next >= 1 && next <= activityTotalPages) {
        loadActivityLog(next);
      }
    }

    function resetActivityFilter() {
      document.getElementById("logActionFilter").value = "";
      document.getElementById("logSymbolFilter").value = "";
      document.getElementById("logDateFrom").value = "";
      document.getElementById("logDateTo").value = "";
      loadActivityLog(1);
    }

    async function submitCalibrate() {
      const positions = [];
      document.querySelectorAll(".cal-row").forEach((row) => {
        const sym = row.querySelector(".cal-sym").value.trim();
        const qty = parseInt(row.querySelector(".cal-qty").value, 10);
        const cost = row.querySelector(".cal-cost").value.trim();
        const name = row.querySelector(".cal-name").value.trim();
        if (sym && qty > 0) {
          positions.push({ symbol: sym, name, quantity: qty, avg_cost_price: cost || "0" });
        }
      });
      const res = await fetch("/api/calibrate", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({
          cash_available: document.getElementById("cCashAvail").value || "0",
          cash_frozen: document.getElementById("cCashFrozen").value || "0",
          prev_close_total_asset: document.getElementById("cPrevAsset").value.trim(),
          positions,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("calMsg", data.message || "校准失败", true);
        return;
      }
      setMsg("calMsg", "快照校准已原子保存并同步至屏幕", false);
      loadSnapshot();
      loadClearedPositions();
    }

    function hideAllDraftAreas() {
      document.getElementById("tradesDraftArea").style.display = "none";
      document.getElementById("holdingsDraftArea").style.display = "none";
      document.getElementById("wlDraftArea").style.display = "none";
    }

    function renderHoldingsDraft(draft) {
      hideAllDraftAreas();
      pendingHoldingsDraft = draft;
      document.getElementById("holdingsDraftArea").style.display = "block";
      document.getElementById("draftWarnings").textContent = (draft.warnings || []).join("；");
      const tbody = document.getElementById("draftBody");
      tbody.innerHTML = "";
      (draft.diff || []).forEach((item) => {
        const tr = document.createElement("tr");
        tr.innerHTML =
          `<td class="diff-${item.action}">${item.action}</td>` +
          `<td>${item.symbol}</td><td>${item.name}</td>` +
          `<td>${item.old_quantity ?? "-"}</td><td>${item.new_quantity ?? "-"}</td>` +
          `<td>${item.old_cost ?? "-"}</td><td>${item.new_cost ?? "-"}</td>`;
        tbody.appendChild(tr);
      });
    }

    function renderTradesDraft(draft) {
      hideAllDraftAreas();
      pendingTradesDraft = draft;
      document.getElementById("tradesDraftArea").style.display = "block";
      document.getElementById("tradesWarnings").textContent = (draft.warnings || []).join("；");
      document.getElementById("batchFinalCash").value = draft.final_cash_balance || "";
      document.getElementById("batchResetMode").value = "false";
      const tbody = document.getElementById("tradesDraftBody");
      tbody.innerHTML = "";
      (draft.entries || []).forEach((e, idx) => {
        const tr = document.createElement("tr");
        if (e.is_duplicate) {
          tr.className = "dup-row";
        }
        const detailVal = (e.action === "CASH_IN" || e.action === "CASH_OUT") ? `¥${escapeHtml(e.amount)}` : `费 ¥${escapeHtml(e.fee_total || "估算")}`;
        let statusHtml = '<span class="badge">新记录</span>';
        if (e.action === "IGNORE") {
          statusHtml = '<span class="badge">已忽略</span>';
        } else if (e.is_duplicate) {
          statusHtml = `<span class="badge warn" title="${escapeHtml(e.duplicate_reason || "账本已有相同记录")}">疑似已记</span>`;
        }
        tr.innerHTML =
          `<td><input type="checkbox" class="trade-chk" data-idx="${idx}" ${e.selected ? "checked" : ""} /></td>` +
          `<td>${escapeHtml(e.trade_date || "-")}</td>` +
          `<td>${escapeHtml(e.action)}</td>` +
          `<td>${statusHtml}</td>` +
          `<td>${escapeHtml(e.symbol || "-")}</td><td>${escapeHtml(e.name || "-")}</td>` +
          `<td>${escapeHtml(e.quantity || "-")}</td><td>${escapeHtml(e.price || "-")}</td><td>${detailVal}</td>`;
        tbody.appendChild(tr);
      });
    }

    function renderWatchlistDraft(draft) {
      hideAllDraftAreas();
      pendingWatchlistDraft = draft;
      document.getElementById("wlDraftArea").style.display = "block";
      document.getElementById("wlDraftWarnings").textContent = (draft.warnings || []).join("；");
      const tbody = document.getElementById("wlDraftBody");
      tbody.innerHTML = "";
      (draft.items || []).forEach((item, idx) => {
        const tr = document.createElement("tr");
        tr.innerHTML =
          `<td><input type="checkbox" class="wl-chk" data-idx="${idx}" checked /></td>` +
          `<td>${item.symbol}</td><td>${item.name}</td><td>${item.security_type}</td>`;
        tbody.appendChild(tr);
      });
    }

    function readFileBase64(file) {
      return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
        reader.onerror = reject;
        reader.readAsDataURL(file);
      });
    }

    async function uploadBrokerFile() {
      const file = document.getElementById("brokerFile").files[0];
      if (!file) {
        setMsg("importMsg", "请先选择导出的持仓表文件", true);
        return;
      }
      const contentBase64 = await readFileBase64(file);
      const res = await fetch("/api/import/broker-table", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ content_base64: contentBase64 }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("importMsg", data.message || "解析失败", true);
        return;
      }
      renderHoldingsDraft(data.draft);
      setMsg("importMsg", `已解析（编码 ${data.draft.detected_encoding}），请核对下方差异后确认`, false);
    }

    function formatByteSize(byteCount) {
      const size = Number(byteCount || 0);
      if (size < 1024 * 1024) {
        return `${(size / 1024).toFixed(1)} KB`;
      }
      return `${(size / (1024 * 1024)).toFixed(2)} MB`;
    }

    /** 清空待识别截图缓存并释放本地预览 ObjectURL。 */
    function clearOcrImage() {
      pendingOcrImageFile = null;
      if (pendingOcrPreviewUrl) {
        URL.revokeObjectURL(pendingOcrPreviewUrl);
        pendingOcrPreviewUrl = "";
      }

      const fileInput = document.getElementById("ocrFile");
      if (fileInput) {
        fileInput.value = "";
      }

      const previewWrap = document.getElementById("ocrPreviewWrap");
      const previewImg = document.getElementById("ocrPreviewImg");
      const infoEl = document.getElementById("ocrImageInfo");
      if (previewImg) {
        previewImg.removeAttribute("src");
      }
      if (previewWrap) {
        previewWrap.style.display = "none";
      }
      if (infoEl) {
        infoEl.textContent = "";
      }
    }

    /** 校验并载入待识别图片（来自剪贴板粘贴、拖拽或文件选择），同时刷新缩略图预览。 */
    function setOcrImageFile(file, sourceLabel) {
      if (!file) {
        return false;
      }

      const mimeType = String(file.type || "").toLowerCase();
      const fileName = String(file.name || "");
      const hasImageExt = /\.(png|jpe?g|webp|gif|bmp)$/i.test(fileName);
      if (!mimeType.startsWith("image/") && !hasImageExt) {
        setMsg("importMsg", "仅支持图片格式（PNG / JPG / WebP 等）", true);
        return false;
      }

      if (file.size <= 0) {
        setMsg("importMsg", "图片内容为空，请重新截图或选择文件", true);
        return false;
      }

      if (file.size > MAX_OCR_IMAGE_BYTES) {
        setMsg("importMsg", `图片超过 ${formatByteSize(MAX_OCR_IMAGE_BYTES)} 上限，请裁剪后重试`, true);
        return false;
      }

      if (pendingOcrPreviewUrl) {
        URL.revokeObjectURL(pendingOcrPreviewUrl);
        pendingOcrPreviewUrl = "";
      }

      pendingOcrImageFile = file;
      pendingOcrPreviewUrl = URL.createObjectURL(file);

      const previewImg = document.getElementById("ocrPreviewImg");
      const previewWrap = document.getElementById("ocrPreviewWrap");
      const infoEl = document.getElementById("ocrImageInfo");
      if (previewImg) {
        previewImg.src = pendingOcrPreviewUrl;
      }
      if (previewWrap) {
        previewWrap.style.display = "flex";
      }
      if (infoEl) {
        const displayMime = mimeType || "image/png";
        infoEl.textContent = `来源：${sourceLabel} · ${displayMime} · ${formatByteSize(file.size)}`;
      }

      setMsg("importMsg", `已载入${sourceLabel}，可直接点击「AI 自动解析截图」`, false);
      return true;
    }

    function onOcrFileInputChange(event) {
      const selectedFile = event.target && event.target.files ? event.target.files[0] : null;
      if (!selectedFile) {
        clearOcrImage();
        return;
      }
      const label = selectedFile.name ? `本地文件（${selectedFile.name}）` : "本地图片";
      setOcrImageFile(selectedFile, label);
    }

    /** 从 ClipboardEvent 或 DragEvent 的 DataTransfer 中提取首张图片文件。 */
    function extractImageFromDataTransfer(dataTransfer) {
      if (!dataTransfer) {
        return null;
      }

      const items = dataTransfer.items;
      if (items && items.length) {
        for (let i = 0; i < items.length; i += 1) {
          const item = items[i];
          if (item.kind === "file" && String(item.type || "").toLowerCase().startsWith("image/")) {
            const file = item.getAsFile();
            if (file) {
              return file;
            }
          }
        }
      }

      const files = dataTransfer.files;
      if (files && files.length) {
        for (let i = 0; i < files.length; i += 1) {
          const file = files[i];
          if (String(file.type || "").toLowerCase().startsWith("image/")) {
            return file;
          }
        }
      }

      return null;
    }

    /** 在「AI 识图 / 导表」页签激活时响应全局 Cmd+V / Ctrl+V 图片粘贴（LAN HTTP 同样可用）。 */
    function handleOcrPaste(event) {
      const importPanel = document.getElementById("panel-import");
      if (!importPanel || !importPanel.classList.contains("active")) {
        return;
      }

      const pastedImage = extractImageFromDataTransfer(event.clipboardData);
      if (pastedImage) {
        event.preventDefault();
        const fileInput = document.getElementById("ocrFile");
        if (fileInput) {
          fileInput.value = "";
        }
        setOcrImageFile(pastedImage, "剪贴板截图");
        return;
      }

      const pasteZone = document.getElementById("ocrPasteZone");
      if (pasteZone && pasteZone.contains(event.target)) {
        event.preventDefault();
        setMsg("importMsg", "剪贴板中未检测到图片，请先截图或复制图片后再粘贴", true);
      }
    }

    /** 安全上下文（localhost / HTTPS）下主动读取系统剪贴板图片。 */
    async function readClipboardImage() {
      if (!navigator.clipboard || typeof navigator.clipboard.read !== "function") {
        setMsg("importMsg", "当前地址请直接按 Cmd+V / Ctrl+V 粘贴截图", true);
        return;
      }

      try {
        const clipboardItems = await navigator.clipboard.read();
        for (const item of clipboardItems) {
          const imageType = (item.types || []).find((mime) => String(mime).startsWith("image/"));
          if (imageType) {
            const blob = await item.getType(imageType);
            const fileInput = document.getElementById("ocrFile");
            if (fileInput) {
              fileInput.value = "";
            }
            setOcrImageFile(blob, "剪贴板截图");
            return;
          }
        }
        setMsg("importMsg", "剪贴板中未检测到图片，请先截图或复制图片", true);
      } catch (err) {
        setMsg("importMsg", "读取剪贴板失败（可能未授权），可直接按 Cmd+V / Ctrl+V 粘贴", true);
      }
    }

    function initOcrPasteAndDrop() {
      document.addEventListener("paste", handleOcrPaste);

      const pasteZone = document.getElementById("ocrPasteZone");
      if (pasteZone) {
        pasteZone.addEventListener("dragover", (event) => {
          event.preventDefault();
          pasteZone.classList.add("dragover");
        });
        pasteZone.addEventListener("dragleave", () => {
          pasteZone.classList.remove("dragover");
        });
        pasteZone.addEventListener("drop", (event) => {
          event.preventDefault();
          pasteZone.classList.remove("dragover");
          const droppedImage = extractImageFromDataTransfer(event.dataTransfer);
          if (!droppedImage) {
            setMsg("importMsg", "拖入的文件不是图片格式", true);
            return;
          }
          const fileInput = document.getElementById("ocrFile");
          if (fileInput) {
            fileInput.value = "";
          }
          const label = droppedImage.name ? `拖入图片（${droppedImage.name}）` : "拖入图片";
          setOcrImageFile(droppedImage, label);
        });
      }

      const readBtn = document.getElementById("ocrReadClipboardBtn");
      const canAsyncRead = Boolean(
        window.isSecureContext && navigator.clipboard && typeof navigator.clipboard.read === "function"
      );
      if (readBtn && canAsyncRead) {
        readBtn.style.display = "inline-block";
      }
    }

    async function uploadOcrImage() {
      if (isOcrSubmitting) {
        return;
      }

      const fileInput = document.getElementById("ocrFile");
      const file = pendingOcrImageFile || (fileInput && fileInput.files ? fileInput.files[0] : null);
      if (!file) {
        setMsg("importMsg", "请先按 Cmd+V / Ctrl+V 粘贴截图、拖入图片或选择截图文件", true);
        return;
      }

      if (file.size > MAX_OCR_IMAGE_BYTES) {
        setMsg("importMsg", `图片超过 ${formatByteSize(MAX_OCR_IMAGE_BYTES)} 上限，请裁剪后重试`, true);
        return;
      }

      const mode = document.getElementById("ocrMode").value;
      const submitBtn = document.getElementById("ocrSubmitBtn");
      isOcrSubmitting = true;
      if (submitBtn) {
        submitBtn.disabled = true;
      }

      setMsg("importMsg", "正在调用 AI 视觉模型解析图片，请稍候...", false);
      try {
        const imageBase64 = await readFileBase64(file);
        const res = await fetch("/api/import/ocr", {
          method: "POST",
          headers: authHeaders(),
          body: JSON.stringify({
            image_base64: imageBase64,
            mime_type: file.type || "image/png",
            mode,
          }),
        });
        const data = await res.json();
        if (!res.ok) {
          setMsg("importMsg", data.message || "AI 识图失败", true);
          return;
        }

        if (mode === "trades") {
          renderTradesDraft(data.draft);
          setMsg("importMsg", `AI 已提取 ${(data.draft.entries || []).length} 条流水，请核对勾选后批量入账`, false);
        } else if (mode === "watchlist") {
          renderWatchlistDraft(data.draft);
          setMsg("importMsg", `AI 已识别 ${(data.draft.items || []).length} 只自选股，请确认导入`, false);
        } else {
          renderHoldingsDraft(data.draft);
          setMsg("importMsg", "AI 持仓识别完成，请核对差异后确认覆盖", false);
        }
      } catch (err) {
        setMsg("importMsg", `图片上传或解析请求失败：${err && err.message ? err.message : "网络异常"}`, true);
      } finally {
        isOcrSubmitting = false;
        if (submitBtn) {
          submitBtn.disabled = false;
        }
      }
    }

    async function applyTradesBatch() {
      if (!pendingTradesDraft) {
        return;
      }

      const selectedEntries = [];
      document.querySelectorAll(".trade-chk").forEach((chk) => {
        if (chk.checked) {
          selectedEntries.push(pendingTradesDraft.entries[Number(chk.dataset.idx)]);
        }
      });
      if (selectedEntries.length === 0) {
        setMsg("importMsg", "请至少勾选一条要入账的流水记录", true);
        return;
      }

      const shouldResetLedger = document.getElementById("batchResetMode").value === "true";
      if (shouldResetLedger) {
        const warnText =
          "危险操作确认：你选择了「清空原持仓与历史，仅按此流水从头重算」！\n\n" +
          "该操作会清除当前全部持仓、历史买卖流水与已清仓记录，仅保留本次勾选的 " +
          `${selectedEntries.length} 条流水。\n` +
          "如果只是补记今日或近期成交，请取消并改选「追加记入当前账本」。\n\n" +
          "确定仍要清空重建吗？";
        if (!window.confirm(warnText)) {
          return;
        }
      }

      const res = await fetch("/api/trades/batch", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({
          entries: selectedEntries,
          reset_ledger: shouldResetLedger,
          final_cash_balance: document.getElementById("batchFinalCash").value.trim(),
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("importMsg", data.message || "批量入账失败", true);
        return;
      }
      pendingTradesDraft = null;
      hideAllDraftAreas();
      setMsg("importMsg", `已成功入账 ${selectedEntries.length} 条流水并重算移动加权平均成本`, false);
      loadSnapshot();
      loadActivityLog(1);
      loadClearedPositions();
    }

    async function applyPendingHoldingsDraft() {
      if (!pendingHoldingsDraft) {
        return;
      }
      const res = await fetch("/api/calibrate", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({
          cash_available: pendingHoldingsDraft.cash_available,
          cash_frozen: "0",
          positions: pendingHoldingsDraft.positions,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("importMsg", data.message || "应用失败", true);
        return;
      }
      pendingHoldingsDraft = null;
      hideAllDraftAreas();
      setMsg("importMsg", "草稿已确认并同步至账本与屏幕", false);
      loadSnapshot();
      loadClearedPositions();
    }

    async function applyWatchlistDraft() {
      if (!pendingWatchlistDraft) {
        return;
      }
      const chosen = [];
      document.querySelectorAll(".wl-chk").forEach((chk) => {
        if (chk.checked) {
          chosen.push(pendingWatchlistDraft.items[Number(chk.dataset.idx)]);
        }
      });
      const groupId = document.getElementById("ocrTargetGroup").value || activeWatchlistGroupId;
      const res = await fetch("/api/watchlist/items", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ group_id: groupId, items: chosen }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("importMsg", data.message || "自选股导入失败", true);
        return;
      }
      pendingWatchlistDraft = null;
      hideAllDraftAreas();
      setMsg("importMsg", `已导入 ${chosen.length} 只自选股至目标分组`, false);
      loadSnapshot();
    }

    async function saveFeeProfile() {
      const payload = {
        stock_commission_rate: document.getElementById("fStockRate").value.trim(),
        stock_min_commission: document.getElementById("fStockMin").value.trim(),
        etf_commission_rate: document.getElementById("fEtfRate").value.trim(),
        etf_min_commission: document.getElementById("fEtfMin").value.trim(),
        stamp_duty_rate: document.getElementById("fStampRate").value.trim(),
        transfer_fee_rate: document.getElementById("fTransferRate").value.trim(),
        regulatory_fee_rate: document.getElementById("fRegRate").value.trim(),
        commission_includes_regulatory: document.getElementById("fInclReg").value === "true",
      };
      const res = await fetch("/api/fee-profile", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("settingsMsg", data.message || "保存失败", true);
        return;
      }
      setMsg("settingsMsg", "费率模板已保存", false);
    }

    async function saveRuntimeSettings() {
      const payload = {
        trading_poll_seconds: document.getElementById("sTradingPoll").value.trim(),
        idle_poll_seconds: document.getElementById("sIdlePoll").value.trim(),
        screen_off_idle_seconds: document.getElementById("sScreenOffIdle").value.trim() || "0",
        screen_schedule_enabled: document.getElementById("sScreenScheduleEnabled").value === "true",
        screen_wake_time: document.getElementById("sScreenWakeTime").value.trim() || "09:10",
        screen_sleep_time: document.getElementById("sScreenSleepTime").value.trim() || "15:30",
        screen_schedule_trading_days_only: document.getElementById("sScreenTradingOnly").value === "true",
        backlight_takeover: document.getElementById("sBacklightTakeover").value === "true",
        backlight_active_percent: document.getElementById("sBacklightActive").value.trim(),
        backlight_dim_percent: document.getElementById("sBacklightDim").value.trim(),
        backlight_idle_timeout_seconds: document.getElementById("sBacklightTimeout").value.trim(),
        ui_style: document.getElementById("sUiStyle").value,
        chart_default_period: document.getElementById("sChartDefaultPeriod").value,
        chart_show_ma: document.getElementById("sChartShowMa").value === "true",
        chart_show_cost_line: document.getElementById("sChartShowCostLine").value === "true",
      };
      const res = await fetch("/api/settings", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("settingsMsg", data.message || "保存失败", true);
        return;
      }
      if (latestLedger && data.runtime_settings) {
        latestLedger.runtime_settings = data.runtime_settings;
      }
      setMsg("settingsMsg", "运行频率、显示风格与图表设置已保存并实时生效", false);
    }

    async function restoreDbBackup() {
      const file = document.getElementById("dbRestoreFile").files[0];
      if (!file) {
        setMsg("settingsMsg", "请先选择 SQLite .db 备份文件", true);
        return;
      }
      const contentBase64 = await readFileBase64(file);
      const res = await fetch("/api/import/db", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ content_base64: contentBase64 }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("settingsMsg", data.message || "SQLite 备份恢复失败", true);
        return;
      }
      document.getElementById("dbRestoreFile").value = "";
      setMsg("settingsMsg", "SQLite 单文件账本备份已校验并恢复", false);
      loadSnapshot();
      loadLedger();
      loadActivityLog(1);
      loadClearedPositions();
    }

    async function restoreJsonBackup() {
      const file = document.getElementById("jsonRestoreFile").files[0];
      if (!file) {
        setMsg("settingsMsg", "请先选择 JSON 备份文件", true);
        return;
      }
      const text = await file.text();
      const res = await fetch("/api/import/json", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ json_text: text }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("settingsMsg", data.message || "恢复失败", true);
        return;
      }
      setMsg("settingsMsg", "账本备份已恢复", false);
      loadSnapshot();
      loadLedger();
      loadActivityLog(1);
      loadClearedPositions();
    }

    async function triggerRefresh() {
      await fetch("/api/refresh", { method: "POST", headers: authHeaders() });
      setTimeout(loadSnapshot, 600);
    }

    async function loadHealth() {
      const res = await fetch("/api/health");
      const data = await res.json();
      const pinEl = document.getElementById("pinInput");
      if (data.pin_enabled) {
        pinEl.disabled = false;
        pinEl.style.display = "inline-block";
      } else {
        pinEl.value = "";
        pinEl.disabled = true;
        pinEl.style.display = "none";
      }
      const dbRow = document.getElementById("dbBackupRow");
      if (dbRow) {
        dbRow.style.display = data.db_backup_supported === false ? "none" : "flex";
      }
    }

    function toggleClearedCollapse() {
      clearedCollapsed = !clearedCollapsed;
      document.getElementById("clearedTableWrap").style.display = clearedCollapsed ? "none" : "block";
      document.getElementById("clearedToggleBtn").textContent = clearedCollapsed ? "展开" : "收起";
    }

    function toggleClearedSort(th) {
      const primaryKey = th.dataset.key;
      const altKey = th.dataset.altKey || "";
      const type = th.dataset.type || "num";
      if (altKey) {
        if (clearedSort.key === primaryKey && clearedSort.dir < 0) {
          clearedSort = { key: primaryKey, type, dir: 1 };
        } else if (clearedSort.key === primaryKey && clearedSort.dir > 0) {
          clearedSort = { key: altKey, type, dir: -1 };
        } else if (clearedSort.key === altKey && clearedSort.dir < 0) {
          clearedSort = { key: altKey, type, dir: 1 };
        } else {
          clearedSort = { key: primaryKey, type, dir: -1 };
        }
      } else if (clearedSort.key === primaryKey) {
        clearedSort.dir = -clearedSort.dir;
      } else {
        clearedSort = { key: primaryKey, type, dir: type === "text" ? -1 : -1 };
      }
      renderClearedPositionsView();
    }

    function inspectSymbolActivity(symbol) {
      const tabBtns = document.querySelectorAll(".tab-btn");
      let activityBtn = null;
      tabBtns.forEach((btn) => {
        if (btn.textContent.includes("成交与资金流水")) {
          activityBtn = btn;
        }
      });
      if (activityBtn) {
        switchTab("activity", activityBtn);
      }
      document.getElementById("logActionFilter").value = "TRADE";
      document.getElementById("logSymbolFilter").value = symbol;
      document.getElementById("logDateFrom").value = "";
      document.getElementById("logDateTo").value = "";
      loadActivityLog(1);
      const panel = document.getElementById("panel-activity");
      if (panel && panel.scrollIntoView) {
        panel.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    }

    function renderClearedPositionsView() {
      const data = latestClearedData;
      const summaryEl = document.getElementById("clearedSummary");
      const tbody = document.getElementById("clearedBody");
      if (!data || !tbody) {
        return;
      }
      const items = data.items || [];
      if (!items.length) {
        summaryEl.textContent = "暂无历史已清仓记录";
        summaryEl.className = "badge";
        tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--muted);padding:16px;">暂无历史已清仓股票</td></tr>`;
        return;
      }

      const pnlText = fmtMoney(data.total_realized_pnl, true);
      const winPct = fmtPct(data.win_rate, false);
      summaryEl.textContent = `共 ${data.count} 只 · 累计落袋 ${pnlText} · 胜率 ${winPct} (${data.win_count}/${data.count})`;
      summaryEl.className = "badge " + dirClass(data.total_realized_pnl);

      const sorted = sortItems(items, clearedSort);
      updateSortHeaderIcons("clearedHead", clearedSort);
      tbody.innerHTML = "";
      sorted.forEach((item) => {
        const decimals = item.security_type === "ETF" ? 3 : 2;
        const tr = document.createElement("tr");
        const dateSub = item.trade_count > 0
          ? `共 ${item.trade_count} 笔 · 始于 ${escapeHtml(item.first_trade_date || "-")}`
          : "快照归档";
        const buyPriceStr = Number(item.avg_buy_price || 0) > 0 ? Number(item.avg_buy_price).toFixed(decimals) : "-";
        const sellPriceStr = Number(item.avg_sell_price || 0) > 0 ? Number(item.avg_sell_price).toFixed(decimals) : "-";
        const feeStr = privacyMode ? "****" : `¥${Number(item.total_fees || 0).toFixed(2)}`;
        const safeSym = sanitizeSymbolAttr(item.symbol);
        tr.innerHTML =
          `<td><button class="sym-btn" type="button" onclick="openChartModal('${safeSym}')">` +
          `<span><strong>${escapeHtml(item.name || item.symbol)}</strong><span class="sym-chart-tag">走势</span></span>` +
          `<div class="sub">${escapeHtml(item.symbol)} · ${escapeHtml(item.security_type)}</div></button></td>` +
          `<td><strong>${escapeHtml(item.last_sell_date || "-")}</strong><div class="sub">${dateSub}</div></td>` +
          `<td>${buyPriceStr}<div class="sub">${fmtQty(item.total_buy_qty, " 股")}</div></td>` +
          `<td>${sellPriceStr}<div class="sub">${fmtQty(item.total_sell_qty, " 股")}</div></td>` +
          `<td class="${dirClass(item.realized_pnl)}">${fmtMoney(item.realized_pnl, true)}<div class="sub">${fmtPct(item.realized_pnl_rate, true)}</div></td>` +
          `<td>${feeStr}</td>` +
          `<td><button class="ghost" onclick="inspectSymbolActivity('${safeSym}')">查流水</button></td>`;
        tbody.appendChild(tr);
      });
    }

    async function loadClearedPositions() {
      const res = await fetch("/api/cleared-positions");
      const data = await res.json();
      if (res.ok && data.ok) {
        latestClearedData = data;
        renderClearedPositionsView();
      }
    }

    const CHART_PERIODS = ["intraday", "5m", "15m", "30m", "60m", "1D", "1W", "1M"];
    const chartState = {
      open: false,
      symbol: "",
      name: "",
      period: "intraday",
      showMa: true,
      showCost: true,
      data: null,
      hoverIdx: -1,
      loading: false,
      reqSeq: 0,
      hasOpenedOnce: false,
      renderMeta: null,
    };

    function sanitizeSymbolAttr(rawSym) {
      return String(rawSym || "").replace(/[^a-zA-Z0-9]/g, "");
    }

    function fmtOptNum(raw, digits) {
      if (raw === null || raw === undefined || raw === "") {
        return "--";
      }
      const num = Number(raw);
      return Number.isFinite(num) ? num.toFixed(digits) : "--";
    }

    function fmtMarketCapYi(rawYi) {
      if (rawYi === null || rawYi === undefined || rawYi === "") {
        return "--";
      }
      const num = Number(rawYi);
      if (!Number.isFinite(num) || num <= 0) {
        return "--";
      }
      return num >= 10000 ? (num / 10000).toFixed(2) + "万亿" : num.toFixed(1) + "亿";
    }

    function fmtAmountWan(rawWan) {
      if (rawWan === null || rawWan === undefined || rawWan === "") {
        return "--";
      }
      const num = Number(rawWan);
      if (!Number.isFinite(num) || num <= 0) {
        return "--";
      }
      return num >= 10000 ? (num / 10000).toFixed(2) + "亿" : num.toFixed(0) + "万";
    }

    function fmtVolumeLots(rawLots) {
      if (rawLots === null || rawLots === undefined || rawLots === "") {
        return "--";
      }
      const num = Number(rawLots);
      if (!Number.isFinite(num) || num <= 0) {
        return "--";
      }
      return num >= 10000 ? (num / 10000).toFixed(2) + "万手" : Math.round(num) + "手";
    }

    function fmtChartVol(rawVal) {
      const num = Number(rawVal || 0);
      if (!Number.isFinite(num) || num <= 0) {
        return "0";
      }
      if (num >= 100000000) {
        return (num / 100000000).toFixed(2) + "亿";
      }
      if (num >= 10000) {
        return (num / 10000).toFixed(2) + "万";
      }
      return String(Math.round(num));
    }

    function formatCompactValuationCell(item) {
      if (!item || item.security_type === "ETF") {
        const amt = fmtAmountWan(item ? item.amount_wan : null);
        return `<span style="color:var(--muted)">--</span><div class="sub">额 ${amt}</div>`;
      }
      const pe = fmtOptNum(item.pe_dynamic, 1);
      const pb = fmtOptNum(item.pb, 2);
      return `${pe === "--" ? '<span style="color:var(--muted)">--</span>' : pe}<div class="sub">PB ${pb}</div>`;
    }

    function lookupSymbolName(symbol) {
      if (latestSnapshot) {
        const pos = (latestSnapshot.positions || []).find((p) => p.symbol === symbol);
        if (pos && pos.name) {
          return pos.name;
        }
        for (const g of latestSnapshot.watchlist_groups || []) {
          const hit = (g.items || []).find((it) => it.symbol === symbol);
          if (hit && hit.name) {
            return hit.name;
          }
        }
      }
      if (latestClearedData && Array.isArray(latestClearedData.items)) {
        const cl = latestClearedData.items.find((it) => it.symbol === symbol);
        if (cl && cl.name) {
          return cl.name;
        }
      }
      return symbol;
    }

    function minuteToSlot(hhmm) {
      const text = String(hhmm || "").trim();
      const parts = text.split(":");
      if (parts.length < 2) {
        return 0;
      }
      const mins = Number(parts[0]) * 60 + Number(parts[1]);
      if (!Number.isFinite(mins)) {
        return 0;
      }
      const amStart = 9 * 60 + 30;
      const amEnd = 11 * 60 + 30;
      const pmStart = 13 * 60;
      const pmEnd = 15 * 60;
      if (mins <= amStart) {
        return 0;
      }
      if (mins <= amEnd) {
        return mins - amStart;
      }
      if (mins < pmStart) {
        return 120;
      }
      if (mins <= pmEnd) {
        return 120 + (mins - pmStart);
      }
      return 240;
    }

    function syncChartPeriodButtons() {
      document.querySelectorAll("#chartPeriodBtns .period-btn").forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.period === chartState.period);
      });
    }

    function setChartOverlayMessage(text) {
      const el = document.getElementById("chartCanvasMsg");
      if (!el) {
        return;
      }
      if (text) {
        el.textContent = text;
        el.style.display = "flex";
      } else {
        el.style.display = "none";
      }
    }

    function openChartModal(symbol) {
      const sym = sanitizeSymbolAttr(symbol);
      if (!sym) {
        return;
      }
      if (!chartState.hasOpenedOnce) {
        const rs = (latestLedger && latestLedger.runtime_settings) || {};
        chartState.period = CHART_PERIODS.includes(rs.chart_default_period) ? rs.chart_default_period : "intraday";
        chartState.showMa = rs.chart_show_ma !== false;
        chartState.showCost = rs.chart_show_cost_line !== false;
        chartState.hasOpenedOnce = true;
      }
      chartState.open = true;
      chartState.symbol = sym;
      chartState.name = lookupSymbolName(sym);
      chartState.hoverIdx = -1;
      chartState.data = null;

      document.getElementById("chartToggleMa").checked = chartState.showMa;
      document.getElementById("chartToggleCost").checked = chartState.showCost;
      document.getElementById("chartModalTitle").textContent = chartState.name;
      document.getElementById("chartModalCode").textContent = sym;
      document.getElementById("chartModalType").textContent = "--";
      document.getElementById("chartModalCacheBadge").textContent = "加载中";
      document.getElementById("chartModalPrice").textContent = "--";
      document.getElementById("chartModalChg").textContent = "--";
      document.getElementById("chartModalCostHint").textContent = "";
      document.getElementById("chartValGrid").innerHTML = "";
      document.getElementById("chartReadout").textContent = "正在加载走势数据...";
      document.getElementById("chartLegend").innerHTML = "";
      syncChartPeriodButtons();

      const backdrop = document.getElementById("chartModalBackdrop");
      backdrop.classList.add("open");
      document.body.style.overflow = "hidden";
      setChartOverlayMessage("加载走势数据中...");
      refreshActiveChart(false);
    }

    function closeChartModal() {
      chartState.open = false;
      chartState.hoverIdx = -1;
      document.getElementById("chartModalBackdrop").classList.remove("open");
      document.body.style.overflow = "";
    }

    function onChartBackdropClick(ev) {
      if (ev.target && ev.target.id === "chartModalBackdrop") {
        closeChartModal();
      }
    }

    function switchChartPeriod(period) {
      if (!CHART_PERIODS.includes(period) || !chartState.open) {
        return;
      }
      chartState.period = period;
      chartState.hoverIdx = -1;
      syncChartPeriodButtons();
      refreshActiveChart(false);
    }

    function onChartOptChanged() {
      chartState.showMa = document.getElementById("chartToggleMa").checked;
      chartState.showCost = document.getElementById("chartToggleCost").checked;
      if (chartState.open && chartState.data) {
        drawStockChart();
      }
    }

    async function refreshActiveChart(forceRefresh) {
      if (!chartState.open || !chartState.symbol) {
        return;
      }
      const seq = ++chartState.reqSeq;
      chartState.loading = true;
      setChartOverlayMessage(forceRefresh ? "正在强制刷新最新走势..." : "加载走势数据中...");
      try {
        const url =
          `/api/chart?symbol=${encodeURIComponent(chartState.symbol)}` +
          `&period=${encodeURIComponent(chartState.period)}` +
          `&force=${forceRefresh ? "1" : "0"}`;
        const res = await fetch(url);
        const data = await res.json();
        if (seq !== chartState.reqSeq || !chartState.open) {
          return;
        }
        chartState.loading = false;
        if (!res.ok || !data.ok) {
          setChartOverlayMessage(data.message || "走势数据获取失败");
          document.getElementById("chartModalCacheBadge").textContent = "获取失败";
          return;
        }
        chartState.data = data;
        chartState.hoverIdx = -1;
        renderChartHeaderAndValuation(data);
        drawStockChart();
        loadMarketCacheStats();
      } catch (err) {
        if (seq !== chartState.reqSeq || !chartState.open) {
          return;
        }
        chartState.loading = false;
        setChartOverlayMessage("网络异常，未能读取本地行情接口");
      }
    }

    function resolveChartPriceDecimals(data) {
      return data && data.security_type === "ETF" ? 3 : 2;
    }

    function renderChartHeaderAndValuation(data) {
      const decimals = resolveChartPriceDecimals(data);
      const val = data.valuation || {};
      const isEtf = data.security_type === "ETF";
      const displayName = data.name || chartState.name || data.symbol;
      document.getElementById("chartModalTitle").textContent = displayName;
      document.getElementById("chartModalCode").textContent = data.symbol;
      document.getElementById("chartModalType").textContent = isEtf ? "ETF" : "A股";

      const cacheBadge = document.getElementById("chartModalCacheBadge");
      if (data.is_stale) {
        cacheBadge.textContent = "离线缓存";
        cacheBadge.className = "badge warn";
      } else if (data.cache_hit) {
        cacheBadge.textContent = "本地缓存命中";
        cacheBadge.className = "badge accent";
      } else {
        cacheBadge.textContent = "实时拉取入库";
        cacheBadge.className = "badge";
      }

      // 优先使用实时估值现价，否则回退至分时或 K 线末点收盘价
      let lastPrice = Number(val.last_price);
      if (!Number.isFinite(lastPrice) || lastPrice <= 0) {
        const pts = data.intraday_points || [];
        const bars = data.bars || [];
        if (pts.length) {
          lastPrice = Number(pts[pts.length - 1].price);
        } else if (bars.length) {
          lastPrice = Number(bars[bars.length - 1].close);
        }
      }
      const prevClose = Number(val.prev_close || data.prev_close || 0);
      const priceEl = document.getElementById("chartModalPrice");
      const chgEl = document.getElementById("chartModalChg");
      if (Number.isFinite(lastPrice) && lastPrice > 0) {
        priceEl.textContent = lastPrice.toFixed(decimals);
        if (prevClose > 0) {
          const diff = lastPrice - prevClose;
          const pct = (diff / prevClose) * 100;
          const sign = diff > 0 ? "+" : "";
          const cls = diff > 0 ? "up" : diff < 0 ? "down" : "";
          priceEl.className = "chart-price-big " + cls;
          chgEl.className = "chart-chg-big " + cls;
          chgEl.textContent = `${sign}${diff.toFixed(decimals)} (${sign}${pct.toFixed(2)}%)`;
        } else {
          priceEl.className = "chart-price-big";
          chgEl.className = "chart-chg-big";
          chgEl.textContent = "--";
        }
      } else {
        priceEl.textContent = "--";
        priceEl.className = "chart-price-big";
        chgEl.textContent = "--";
        chgEl.className = "chart-chg-big";
      }

      const avgCost = Number(data.avg_cost_price);
      const hasCost = Number.isFinite(avgCost) && avgCost > 0;
      const costWrap = document.getElementById("chartCostWrap");
      const costHint = document.getElementById("chartModalCostHint");
      costWrap.style.display = hasCost && !privacyMode ? "inline-flex" : "none";
      if (hasCost && !privacyMode) {
        costHint.textContent = `持仓均价 ${avgCost.toFixed(4)}`;
      } else if (hasCost && privacyMode) {
        costHint.textContent = "已持仓（脱敏隐藏成本）";
      } else {
        costHint.textContent = "";
      }

      const peDyn = isEtf ? "--" : fmtOptNum(val.pe_dynamic, 2);
      const peStatic = isEtf ? "--" : fmtOptNum(val.pe_static, 2);
      const peTtm = isEtf ? "--" : fmtOptNum(val.pe_ttm, 2);
      const pbStr = isEtf ? "--" : fmtOptNum(val.pb, 2);
      const turnoverStr = val.turnover_rate !== null && val.turnover_rate !== undefined && val.turnover_rate !== ""
        ? fmtOptNum(val.turnover_rate, 2) + "%"
        : "--";
      const ampStr = val.amplitude !== null && val.amplitude !== undefined && val.amplitude !== ""
        ? fmtOptNum(val.amplitude, 2) + "%"
        : "--";
      const limUp = fmtOptNum(val.limit_up_price, decimals);
      const limDn = fmtOptNum(val.limit_down_price, decimals);

      const cells = [
        { k: "市盈率 PE (动态)", v: peDyn, s: isEtf ? "ETF 不适用市盈率" : `静态 ${peStatic} · TTM ${peTtm}` },
        { k: "市净率 PB", v: pbStr, s: isEtf ? "ETF 不适用市净率" : `总市值 ${fmtMarketCapYi(val.total_market_cap)}` },
        { k: "总市值 / 流通市值", v: fmtMarketCapYi(val.total_market_cap), s: `流通 ${fmtMarketCapYi(val.float_market_cap)}` },
        { k: "换手率 / 振幅", v: turnoverStr, s: `振幅 ${ampStr}` },
        { k: "今开 / 昨收", v: fmtOptNum(val.open_price, decimals), s: `昨收 ${fmtOptNum(val.prev_close || data.prev_close, decimals)}` },
        { k: "最高 / 最低", v: fmtOptNum(val.high_price, decimals), s: `最低 ${fmtOptNum(val.low_price, decimals)}` },
        { k: "成交额 / 成交量", v: fmtAmountWan(val.amount_wan), s: fmtVolumeLots(val.volume_lots) },
        { k: "涨停 / 跌停价", v: `<span class="up">${limUp}</span>`, s: `跌停 <span class="down">${limDn}</span>`, rawHtml: true },
      ];
      document.getElementById("chartValGrid").innerHTML = cells
        .map((c) => {
          const valHtml = c.rawHtml ? c.v : escapeHtml(c.v);
          const subHtml = c.rawHtml ? c.s : escapeHtml(c.s);
          return `<div class="val-cell"><div class="val-k">${escapeHtml(c.k)}</div><div class="val-v">${valHtml}</div><div class="val-s">${subHtml}</div></div>`;
        })
        .join("");

      const srcLabel = data.source ? data.source : "本地缓存";
      const timeText = data.fetched_at ? data.fetched_at.replace("T", " ").slice(0, 19) : "--";
      const errNote = data.error_message ? ` · 提示：${data.error_message}` : "";
      document.getElementById("chartSourceFoot").textContent =
        `数据源：${srcLabel} · 更新：${timeText}${errNote}`;
    }

    function drawDashedLine(ctx, x1, y1, x2, y2, color, dash) {
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.setLineDash(dash || [3, 3]);
      ctx.beginPath();
      ctx.moveTo(Math.round(x1) + 0.5, Math.round(y1) + 0.5);
      ctx.lineTo(Math.round(x2) + 0.5, Math.round(y2) + 0.5);
      ctx.stroke();
      ctx.restore();
    }

    function drawRightPricePill(ctx, x, y, width, text, bgColor, textColor) {
      const h = 16;
      const top = Math.max(2, Math.min(ctx.canvas.clientHeight - h - 2, Math.round(y - h / 2)));
      ctx.save();
      ctx.fillStyle = bgColor;
      ctx.fillRect(x, top, width, h);
      ctx.fillStyle = textColor || "#ffffff";
      ctx.font = "bold 11px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      ctx.fillText(text, x + width - 4, top + h / 2 + 0.5);
      ctx.restore();
    }

    function drawStockChart() {
      const data = chartState.data;
      const canvas = document.getElementById("stockChartCanvas");
      if (!data || !canvas) {
        return;
      }
      const rect = canvas.getBoundingClientRect();
      if (rect.width < 40 || rect.height < 40) {
        return;
      }
      const dpr = Math.max(1, Math.min(window.devicePixelRatio || 1, 3));
      const cssW = Math.floor(rect.width);
      const cssH = Math.floor(rect.height);
      if (canvas.width !== Math.floor(cssW * dpr) || canvas.height !== Math.floor(cssH * dpr)) {
        canvas.width = Math.floor(cssW * dpr);
        canvas.height = Math.floor(cssH * dpr);
      }
      const ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, cssW, cssH);
      ctx.fillStyle = "#070b12";
      ctx.fillRect(0, 0, cssW, cssH);

      const layout = {
        w: cssW,
        h: cssH,
        padLeft: 10,
        padRight: 64,
        padTop: 12,
        padBottom: 22,
      };
      layout.plotW = Math.max(40, cssW - layout.padLeft - layout.padRight);
      const totalPlotH = Math.max(60, cssH - layout.padTop - layout.padBottom);
      layout.mainTop = layout.padTop;
      layout.mainH = Math.floor(totalPlotH * 0.72);
      layout.mainBottom = layout.mainTop + layout.mainH;
      layout.volTop = layout.mainBottom + 10;
      layout.volBottom = layout.padTop + totalPlotH;
      layout.volH = Math.max(16, layout.volBottom - layout.volTop);

      if (data.period === "intraday") {
        drawIntradayCanvas(ctx, data, layout);
      } else {
        drawKlineCanvas(ctx, data, layout);
      }
    }

    function drawIntradayCanvas(ctx, data, layout) {
      const points = data.intraday_points || [];
      const decimals = resolveChartPriceDecimals(data);
      if (!points.length) {
        chartState.renderMeta = null;
        setChartOverlayMessage(data.error_message || "暂无当日分时走势数据");
        document.getElementById("chartReadout").textContent = "暂无分时数据";
        document.getElementById("chartLegend").innerHTML = "";
        return;
      }
      setChartOverlayMessage("");

      let prevClose = Number(data.prev_close || 0);
      if (!Number.isFinite(prevClose) || prevClose <= 0) {
        prevClose = Number(points[0].price || 1);
      }
      let maxDiff = 0;
      let maxVol = 1;
      const parsed = points.map((pt) => {
        const price = Number(pt.price);
        const avg = Number(pt.avg_price || pt.price);
        const vol = Math.max(0, Number(pt.volume || 0));
        const slot = minuteToSlot(pt.minute);
        maxDiff = Math.max(maxDiff, Math.abs(price - prevClose), Math.abs(avg - prevClose));
        maxVol = Math.max(maxVol, vol);
        return { minute: pt.minute, price, avg, vol, slot };
      });
      const halfSpan = Math.max(maxDiff * 1.08, prevClose * 0.005, 0.01);
      const yMax = prevClose + halfSpan;
      const yMin = prevClose - halfSpan;
      const yRange = Math.max(yMax - yMin, 0.0001);
      const priceToY = (p) => layout.mainTop + ((yMax - p) / yRange) * layout.mainH;
      const slotToX = (s) => layout.padLeft + (s / 240) * layout.plotW;

      // 网格与时间分界线（09:30 / 10:30 / 11:30-13:00 / 14:00 / 15:00）
      const gridLevels = [
        { p: yMax, color: "#1e293b", pctColor: "#ef4444" },
        { p: prevClose, color: "#475569", pctColor: "#94a3b8" },
        { p: yMin, color: "#1e293b", pctColor: "#22c55e" },
      ];
      ctx.font = "11px ui-monospace, SFMono-Regular, Menlo, monospace";
      gridLevels.forEach((lv) => {
        const gy = priceToY(lv.p);
        drawDashedLine(ctx, layout.padLeft, gy, layout.padLeft + layout.plotW, gy, lv.color, [2, 3]);
        ctx.fillStyle = lv.pctColor;
        ctx.textAlign = "right";
        ctx.textBaseline = "middle";
        ctx.fillText(lv.p.toFixed(decimals), layout.w - 4, gy);
        const pct = prevClose > 0 ? ((lv.p - prevClose) / prevClose) * 100 : 0;
        ctx.textAlign = "left";
        ctx.fillText((pct > 0 ? "+" : "") + pct.toFixed(2) + "%", layout.padLeft + 3, gy - (lv.p === yMin ? 7 : -8));
      });

      const timeMarks = [
        { slot: 0, label: "09:30" },
        { slot: 60, label: "10:30" },
        { slot: 120, label: "11:30/13:00" },
        { slot: 180, label: "14:00" },
        { slot: 240, label: "15:00" },
      ];
      timeMarks.forEach((tm, i) => {
        const gx = slotToX(tm.slot);
        if (i > 0 && i < timeMarks.length - 1) {
          drawDashedLine(ctx, gx, layout.mainTop, gx, layout.volBottom, tm.slot === 120 ? "#334155" : "#1e293b", [2, 3]);
        }
        ctx.fillStyle = "#94a3b8";
        ctx.textAlign = i === 0 ? "left" : i === timeMarks.length - 1 ? "right" : "center";
        ctx.textBaseline = "top";
        ctx.fillText(tm.label, gx, layout.volBottom + 5);
      });

      // 成交量底部分隔线与量柱
      drawDashedLine(ctx, layout.padLeft, layout.volTop - 4, layout.padLeft + layout.plotW, layout.volTop - 4, "#1e293b", [2, 2]);
      const barW = Math.max(1.5, layout.plotW / 260);
      parsed.forEach((pt, idx) => {
        const vx = slotToX(pt.slot);
        const vh = Math.max(1, (pt.vol / maxVol) * layout.volH);
        const prevPrice = idx > 0 ? parsed[idx - 1].price : prevClose;
        ctx.fillStyle = pt.price >= prevPrice ? "rgba(239, 68, 68, 0.55)" : "rgba(34, 197, 94, 0.55)";
        ctx.fillRect(vx - barW / 2, layout.volBottom - vh, barW, vh);
      });

      // 现价折线与渐变填充
      const lastPt = parsed[parsed.length - 1];
      const isUp = lastPt.price >= prevClose;
      const lineColor = isUp ? "#f87171" : "#4ade80";
      const grad = ctx.createLinearGradient(0, layout.mainTop, 0, layout.mainBottom);
      grad.addColorStop(0, isUp ? "rgba(239, 68, 68, 0.24)" : "rgba(34, 197, 94, 0.24)");
      grad.addColorStop(1, "rgba(7, 11, 18, 0.0)");

      ctx.beginPath();
      parsed.forEach((pt, idx) => {
        const px = slotToX(pt.slot);
        const py = priceToY(pt.price);
        if (idx === 0) {
          ctx.moveTo(px, py);
        } else {
          ctx.lineTo(px, py);
        }
      });
      ctx.lineTo(slotToX(lastPt.slot), layout.mainBottom);
      ctx.lineTo(slotToX(parsed[0].slot), layout.mainBottom);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      ctx.beginPath();
      parsed.forEach((pt, idx) => {
        const px = slotToX(pt.slot);
        const py = priceToY(pt.price);
        if (idx === 0) {
          ctx.moveTo(px, py);
        } else {
          ctx.lineTo(px, py);
        }
      });
      ctx.strokeStyle = lineColor;
      ctx.lineWidth = 1.8;
      ctx.stroke();

      if (parsed.length === 1) {
        ctx.fillStyle = lineColor;
        ctx.beginPath();
        ctx.arc(slotToX(parsed[0].slot), priceToY(parsed[0].price), 2.5, 0, Math.PI * 2);
        ctx.fill();
      }

      // 黄色分时均价线 (VWAP)
      ctx.beginPath();
      parsed.forEach((pt, idx) => {
        const px = slotToX(pt.slot);
        const py = priceToY(pt.avg);
        if (idx === 0) {
          ctx.moveTo(px, py);
        } else {
          ctx.lineTo(px, py);
        }
      });
      ctx.strokeStyle = "#facc15";
      ctx.lineWidth = 1.25;
      ctx.stroke();

      // 可选持仓成本参考虚线（落在视口内才绘线，避免压缩分时振幅）
      const avgCost = Number(data.avg_cost_price);
      const showCostLine = chartState.showCost && !privacyMode && Number.isFinite(avgCost) && avgCost > 0;
      if (showCostLine && avgCost >= yMin && avgCost <= yMax) {
        const cy = priceToY(avgCost);
        drawDashedLine(ctx, layout.padLeft, cy, layout.padLeft + layout.plotW, cy, "#22d3ee", [4, 3]);
        ctx.fillStyle = "#22d3ee";
        ctx.textAlign = "left";
        ctx.textBaseline = "bottom";
        ctx.fillText(`本 ${avgCost.toFixed(decimals)}`, layout.padLeft + 4, cy - 2);
      }

      // 右侧现价实心胶囊
      const lastY = priceToY(lastPt.price);
      drawRightPricePill(
        ctx,
        layout.padLeft + layout.plotW + 2,
        lastY,
        layout.padRight - 4,
        lastPt.price.toFixed(decimals),
        isUp ? "#dc2626" : "#16a34a",
        "#ffffff",
      );

      // 十字光标与读数条
      const activeIdx =
        chartState.hoverIdx >= 0 && chartState.hoverIdx < parsed.length
          ? chartState.hoverIdx
          : parsed.length - 1;
      const activePt = parsed[activeIdx];
      if (chartState.hoverIdx >= 0 && chartState.hoverIdx < parsed.length) {
        const hx = slotToX(activePt.slot);
        const hy = priceToY(activePt.price);
        drawDashedLine(ctx, hx, layout.mainTop, hx, layout.volBottom, "#94a3b8", [3, 3]);
        drawDashedLine(ctx, layout.padLeft, hy, layout.padLeft + layout.plotW, hy, "#94a3b8", [3, 3]);
        ctx.fillStyle = "#ffffff";
        ctx.beginPath();
        ctx.arc(hx, hy, 3, 0, Math.PI * 2);
        ctx.fill();
        drawRightPricePill(
          ctx,
          layout.padLeft + layout.plotW + 2,
          hy,
          layout.padRight - 4,
          activePt.price.toFixed(decimals),
          "#38bdf8",
          "#082f49",
        );
      }

      const pctVal = prevClose > 0 ? ((activePt.price - prevClose) / prevClose) * 100 : 0;
      const pctSign = pctVal > 0 ? "+" : "";
      const pctCls = pctVal > 0 ? "up" : pctVal < 0 ? "down" : "";
      document.getElementById("chartReadout").innerHTML =
        `时间 <strong>${escapeHtml(activePt.minute)}</strong> · ` +
        `价格 <strong class="${pctCls}">${activePt.price.toFixed(decimals)} (${pctSign}${pctVal.toFixed(2)}%)</strong> · ` +
        `均价 <span class="leg-ma5">${activePt.avg.toFixed(decimals)}</span> · ` +
        `量 ${fmtChartVol(activePt.vol)}`;
      document.getElementById("chartLegend").innerHTML =
        `<span style="color:${lineColor}">— 现价</span>` +
        `<span class="leg-ma5">— 均价</span>` +
        (showCostLine ? `<span class="leg-cost">--- 成本 ${avgCost.toFixed(decimals)}</span>` : "");

      chartState.renderMeta = {
        mode: "intraday",
        layout,
        xs: parsed.map((pt) => slotToX(pt.slot)),
      };
    }

    function drawKlineCanvas(ctx, data, layout) {
      const rawBars = data.bars || [];
      const decimals = resolveChartPriceDecimals(data);
      if (!rawBars.length) {
        chartState.renderMeta = null;
        setChartOverlayMessage(data.error_message || "暂无该周期 K 线数据");
        document.getElementById("chartReadout").textContent = "暂无 K 线数据";
        document.getElementById("chartLegend").innerHTML = "";
        return;
      }
      setChartOverlayMessage("");

      const maxVisible = layout.plotW < 420 ? 55 : 90;
      const startIdx = Math.max(0, rawBars.length - maxVisible);
      const bars = rawBars.slice(startIdx).map((b) => ({
        time: b.bar_time,
        open: Number(b.open),
        high: Number(b.high),
        low: Number(b.low),
        close: Number(b.close),
        vol: Math.max(0, Number(b.volume || 0)),
      }));
      const maObj = data.ma || {};
      const sliceMa = (arr) =>
        Array.isArray(arr)
          ? arr.slice(startIdx).map((v) => (v === null || v === undefined ? null : Number(v)))
          : [];
      const ma5 = sliceMa(maObj.ma5);
      const ma10 = sliceMa(maObj.ma10);
      const ma20 = sliceMa(maObj.ma20);

      let yMax = -Infinity;
      let yMin = Infinity;
      let maxVol = 1;
      bars.forEach((b, idx) => {
        yMax = Math.max(yMax, b.high);
        yMin = Math.min(yMin, b.low);
        maxVol = Math.max(maxVol, b.vol);
        if (chartState.showMa) {
          [ma5[idx], ma10[idx], ma20[idx]].forEach((mv) => {
            if (mv !== null && Number.isFinite(mv)) {
              yMax = Math.max(yMax, mv);
              yMin = Math.min(yMin, mv);
            }
          });
        }
      });
      if (!Number.isFinite(yMax) || !Number.isFinite(yMin)) {
        return;
      }
      const rawRange = Math.max(yMax - yMin, yMax * 0.01, 0.01);
      yMax += rawRange * 0.06;
      yMin = Math.max(0, yMin - rawRange * 0.06);
      const yRange = Math.max(yMax - yMin, 0.0001);
      const priceToY = (p) => layout.mainTop + ((yMax - p) / yRange) * layout.mainH;

      const count = bars.length;
      const step = layout.plotW / Math.max(count, 1);
      const candleW = Math.max(2, Math.min(12, Math.floor(step * 0.66)));
      const barCenterX = (i) => layout.padLeft + (i + 0.5) * step;

      // 横向价格网格
      ctx.font = "11px ui-monospace, SFMono-Regular, Menlo, monospace";
      const midPrice = (yMax + yMin) / 2;
      [yMax, midPrice, yMin].forEach((lv) => {
        const gy = priceToY(lv);
        drawDashedLine(ctx, layout.padLeft, gy, layout.padLeft + layout.plotW, gy, "#1e293b", [2, 3]);
        ctx.fillStyle = "#94a3b8";
        ctx.textAlign = "right";
        ctx.textBaseline = "middle";
        ctx.fillText(lv.toFixed(decimals), layout.w - 4, gy);
      });

      // 成交量分隔线与底部日期刻度
      drawDashedLine(ctx, layout.padLeft, layout.volTop - 4, layout.padLeft + layout.plotW, layout.volTop - 4, "#1e293b", [2, 2]);
      const tickIndices = [...new Set([0, Math.floor(count / 3), Math.floor((count * 2) / 3), count - 1])];
      tickIndices.forEach((ti) => {
        const tx = barCenterX(ti);
        const rawTime = String(bars[ti].time || "");
        const shortLabel = rawTime.length > 10 ? rawTime.slice(5, 16) : rawTime.slice(2);
        ctx.fillStyle = "#94a3b8";
        ctx.textAlign = ti === 0 ? "left" : ti === count - 1 ? "right" : "center";
        ctx.textBaseline = "top";
        ctx.fillText(shortLabel, tx, layout.volBottom + 5);
      });

      // K 线蜡烛与下方量柱
      bars.forEach((b, idx) => {
        const cx = barCenterX(idx);
        const isUp = b.close >= b.open;
        const color = isUp ? "#ef4444" : "#22c55e";
        const yHigh = priceToY(b.high);
        const yLow = priceToY(b.low);
        const yOpen = priceToY(b.open);
        const yClose = priceToY(b.close);

        ctx.strokeStyle = color;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(Math.round(cx) + 0.5, yHigh);
        ctx.lineTo(Math.round(cx) + 0.5, yLow);
        ctx.stroke();

        const bodyTop = Math.min(yOpen, yClose);
        const bodyH = Math.max(1, Math.abs(yClose - yOpen));
        ctx.fillStyle = color;
        ctx.fillRect(Math.round(cx - candleW / 2), Math.round(bodyTop), candleW, Math.round(bodyH));

        const vh = Math.max(1, (b.vol / maxVol) * layout.volH);
        ctx.fillStyle = isUp ? "rgba(239, 68, 68, 0.52)" : "rgba(34, 197, 94, 0.52)";
        ctx.fillRect(Math.round(cx - candleW / 2), layout.volBottom - vh, candleW, vh);
      });

      // MA5 / MA10 / MA20 均线
      if (chartState.showMa) {
        const drawMaSeries = (series, color) => {
          ctx.beginPath();
          let started = false;
          series.forEach((mv, idx) => {
            if (mv === null || !Number.isFinite(mv)) {
              started = false;
              return;
            }
            const mx = barCenterX(idx);
            const my = priceToY(mv);
            if (!started) {
              ctx.moveTo(mx, my);
              started = true;
            } else {
              ctx.lineTo(mx, my);
            }
          });
          ctx.strokeStyle = color;
          ctx.lineWidth = 1.25;
          ctx.stroke();
        };
        drawMaSeries(ma5, "#facc15");
        drawMaSeries(ma10, "#d87cff");
        drawMaSeries(ma20, "#38bdf8");
      }

      // 持仓成本参考线
      const avgCost = Number(data.avg_cost_price);
      const showCostLine = chartState.showCost && !privacyMode && Number.isFinite(avgCost) && avgCost > 0;
      if (showCostLine && avgCost >= yMin && avgCost <= yMax) {
        const cy = priceToY(avgCost);
        drawDashedLine(ctx, layout.padLeft, cy, layout.padLeft + layout.plotW, cy, "#22d3ee", [4, 3]);
        ctx.fillStyle = "#22d3ee";
        ctx.textAlign = "left";
        ctx.textBaseline = "bottom";
        ctx.fillText(`本 ${avgCost.toFixed(decimals)}`, layout.padLeft + 4, cy - 2);
      }

      // 现价虚线 + 右轴现价胶囊
      const lastBar = bars[bars.length - 1];
      const lastY = priceToY(lastBar.close);
      drawDashedLine(ctx, layout.padLeft, lastY, layout.padLeft + layout.plotW, lastY, "#475569", [2, 4]);
      drawRightPricePill(
        ctx,
        layout.padLeft + layout.plotW + 2,
        lastY,
        layout.padRight - 4,
        lastBar.close.toFixed(decimals),
        lastBar.close >= lastBar.open ? "#dc2626" : "#16a34a",
        "#ffffff",
      );

      // 十字光标与读数条
      const activeIdx =
        chartState.hoverIdx >= 0 && chartState.hoverIdx < bars.length ? chartState.hoverIdx : bars.length - 1;
      const activeBar = bars[activeIdx];
      if (chartState.hoverIdx >= 0 && chartState.hoverIdx < bars.length) {
        const hx = barCenterX(activeIdx);
        const hy = priceToY(activeBar.close);
        drawDashedLine(ctx, hx, layout.mainTop, hx, layout.volBottom, "#94a3b8", [3, 3]);
        drawDashedLine(ctx, layout.padLeft, hy, layout.padLeft + layout.plotW, hy, "#94a3b8", [3, 3]);
        drawRightPricePill(
          ctx,
          layout.padLeft + layout.plotW + 2,
          hy,
          layout.padRight - 4,
          activeBar.close.toFixed(decimals),
          "#38bdf8",
          "#082f49",
        );
      }

      const prevRef = activeIdx > 0 ? bars[activeIdx - 1].close : activeBar.open;
      const chgPct = prevRef > 0 ? ((activeBar.close - prevRef) / prevRef) * 100 : 0;
      const chgSign = chgPct > 0 ? "+" : "";
      const chgCls = chgPct > 0 ? "up" : chgPct < 0 ? "down" : "";
      document.getElementById("chartReadout").innerHTML =
        `<strong>${escapeHtml(activeBar.time)}</strong> · ` +
        `开 ${activeBar.open.toFixed(decimals)} · ` +
        `高 <span class="up">${activeBar.high.toFixed(decimals)}</span> · ` +
        `低 <span class="down">${activeBar.low.toFixed(decimals)}</span> · ` +
        `收 <strong class="${chgCls}">${activeBar.close.toFixed(decimals)} (${chgSign}${chgPct.toFixed(2)}%)</strong> · ` +
        `量 ${fmtChartVol(activeBar.vol)}`;

      const legParts = [];
      if (chartState.showMa) {
        legParts.push(`<span class="leg-ma5">MA5 ${fmtOptNum(ma5[activeIdx], decimals)}</span>`);
        legParts.push(`<span class="leg-ma10">MA10 ${fmtOptNum(ma10[activeIdx], decimals)}</span>`);
        legParts.push(`<span class="leg-ma20">MA20 ${fmtOptNum(ma20[activeIdx], decimals)}</span>`);
      }
      if (showCostLine) {
        legParts.push(`<span class="leg-cost">成本 ${avgCost.toFixed(decimals)}</span>`);
      }
      document.getElementById("chartLegend").innerHTML = legParts.join("");

      chartState.renderMeta = {
        mode: "kline",
        layout,
        count,
        step,
      };
    }

    function updateChartCrosshairByClientX(clientX) {
      const meta = chartState.renderMeta;
      const canvas = document.getElementById("stockChartCanvas");
      if (!meta || !canvas || !chartState.open) {
        return;
      }
      const rect = canvas.getBoundingClientRect();
      const relX = clientX - rect.left;
      let nextIdx = -1;
      if (meta.mode === "intraday" && Array.isArray(meta.xs) && meta.xs.length) {
        let bestDist = Infinity;
        meta.xs.forEach((px, idx) => {
          const dist = Math.abs(px - relX);
          if (dist < bestDist) {
            bestDist = dist;
            nextIdx = idx;
          }
        });
      } else if (meta.mode === "kline" && meta.count > 0) {
        const rawIdx = Math.floor((relX - meta.layout.padLeft) / meta.step);
        nextIdx = Math.max(0, Math.min(meta.count - 1, rawIdx));
      }
      if (nextIdx !== chartState.hoverIdx) {
        chartState.hoverIdx = nextIdx;
        drawStockChart();
      }
    }

    function initChartInteractions() {
      const canvas = document.getElementById("stockChartCanvas");
      if (!canvas) {
        return;
      }
      canvas.addEventListener("mousemove", (ev) => {
        updateChartCrosshairByClientX(ev.clientX);
      });
      canvas.addEventListener("mouseleave", () => {
        if (chartState.hoverIdx !== -1) {
          chartState.hoverIdx = -1;
          drawStockChart();
        }
      });
      canvas.addEventListener(
        "touchstart",
        (ev) => {
          if (ev.touches && ev.touches.length) {
            updateChartCrosshairByClientX(ev.touches[0].clientX);
          }
        },
        { passive: true },
      );
      canvas.addEventListener(
        "touchmove",
        (ev) => {
          if (ev.touches && ev.touches.length) {
            ev.preventDefault();
            updateChartCrosshairByClientX(ev.touches[0].clientX);
          }
        },
        { passive: false },
      );
      canvas.addEventListener("touchend", () => {
        if (chartState.hoverIdx !== -1) {
          chartState.hoverIdx = -1;
          drawStockChart();
        }
      });
      window.addEventListener("resize", () => {
        if (chartState.open && chartState.data) {
          drawStockChart();
        }
      });
      document.addEventListener("keydown", (ev) => {
        if (!chartState.open) {
          return;
        }
        if (ev.key === "Escape") {
          closeChartModal();
        } else if (ev.key === "ArrowLeft" || ev.key === "ArrowRight") {
          const curIdx = CHART_PERIODS.indexOf(chartState.period);
          if (curIdx >= 0) {
            const delta = ev.key === "ArrowRight" ? 1 : -1;
            const nextIdx = (curIdx + delta + CHART_PERIODS.length) % CHART_PERIODS.length;
            switchChartPeriod(CHART_PERIODS[nextIdx]);
          }
        }
      });
    }

    function renderMarketCacheStats(stats) {
      if (!stats) {
        return;
      }
      const sizeKb = Number(stats.db_size_kb || 0);
      document.getElementById("mcDbSize").textContent =
        sizeKb >= 1024 ? (sizeKb / 1024).toFixed(2) + " MB" : sizeKb.toFixed(1) + " KB";
      document.getElementById("mcDbPath").textContent = stats.db_path || "data/market_cache.db";
      document.getElementById("mcSymbolCount").textContent = String(stats.symbol_count ?? 0) + " 只";
      document.getElementById("mcBarCount").textContent = String(stats.kline_bar_count ?? 0) + " 根 K 线";
      document.getElementById("mcIntradayCount").textContent =
        "分时 " + String(stats.intraday_point_count ?? 0) + " 点";
      const hitRate = Number(stats.hit_rate_percent || 0);
      document.getElementById("mcHitRate").textContent = hitRate.toFixed(1) + "%";
      document.getElementById("mcHitDetail").textContent =
        `命中 ${stats.cache_hit_count ?? 0} / 未命中 ${stats.cache_miss_count ?? 0}`;
    }

    async function loadMarketCacheStats() {
      try {
        const res = await fetch("/api/market-cache/stats");
        const data = await res.json();
        if (res.ok && data.ok && data.stats) {
          renderMarketCacheStats(data.stats);
        }
      } catch (err) {
        // 缓存服务未启用时静默忽略
      }
    }

    async function clearMarketCache() {
      if (!confirm("确认清空独立历史行情缓存库（data/market_cache.db）？\n不会影响您的持仓账本、流水与资金记录。")) {
        return;
      }
      const res = await fetch("/api/market-cache/clear", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({}),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("settingsMsg", data.message || "清空行情缓存失败", true);
        return;
      }
      if (data.stats) {
        renderMarketCacheStats(data.stats);
      }
      setMsg("settingsMsg", "独立历史行情缓存库已清空重建（个人账本未受任何影响）", false);
    }

    initOcrPasteAndDrop();
    initChartInteractions();
    loadHealth();
    loadSnapshot();
    loadLedger();
    loadOcrConfig();
    loadClearedPositions();
    loadMarketCacheStats();
    setInterval(loadSnapshot, 4000);
  </script>
</body>
</html>
"""
