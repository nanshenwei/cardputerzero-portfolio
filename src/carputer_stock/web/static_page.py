"""局域网 Web 管理后台单页 HTML/CSS/JS 资源（零前端构建依赖）。

职责：提供 Mac 与手机浏览器自适应的持仓看板、记买卖成交（自动算税费）、快照校准、
      券商表导入、截图 OCR 草稿核对与费率备份界面。
边界：纯静态前端页面模板，通过同源 /api/* 与本地后端通信。
"""


INDEX_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>carputerStock 持仓管理后台</title>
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
    .wrap { max-width: 1020px; margin: 0 auto; padding: 14px; }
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
    .table-wrap { overflow-x: auto; }
    .form-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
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
    .msg { margin-top: 8px; font-size: 13px; min-height: 18px; }
    .msg.err { color: var(--up); }
    .msg.ok { color: var(--down); }
    .diff-ADD { color: var(--down); font-weight: 700; }
    .diff-UPDATE { color: var(--warn); font-weight: 700; }
    .diff-REMOVE { color: var(--up); font-weight: 700; }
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
        <input id="pinInput" type="password" placeholder="写入 PIN (若已设置)" style="width:155px;padding:6px 8px;" />
        <button class="ghost" onclick="togglePrivacy()">脱敏</button>
        <button class="ghost" onclick="triggerRefresh()">立即刷新行情</button>
      </div>
    </div>

    <div class="grid">
      <div class="card">
        <div class="label">当日盈亏（固定日初分母）</div>
        <div id="dailyPnl" class="value">--</div>
        <div id="dailyRate" class="sub">--</div>
      </div>
      <div class="card">
        <div class="label">总资产</div>
        <div id="totalAsset" class="value">--</div>
        <div id="cashInfo" class="sub">可用 --</div>
      </div>
      <div class="card">
        <div class="label">持仓浮盈（移动加权均价）</div>
        <div id="holdPnl" class="value">--</div>
        <div id="holdRate" class="sub">--</div>
      </div>
      <div class="card">
        <div class="label">实时仓位 & 累计落袋</div>
        <div id="posRatio" class="value">--</div>
        <div id="realizedInfo" class="sub">已实现 --</div>
      </div>
    </div>

    <div class="card">
      <div class="label" style="margin-bottom:8px;">实时持仓明细（减仓不改变剩余仓位持仓均价，摊薄保本价单独列示）</div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>证券</th>
              <th>现价</th>
              <th>涨跌幅</th>
              <th>当日盈亏</th>
              <th>持仓均价</th>
              <th>摊薄保本</th>
              <th>持仓浮盈</th>
              <th>已实现</th>
              <th>股数</th>
              <th>仓位</th>
            </tr>
          </thead>
          <tbody id="posBody"></tbody>
        </table>
      </div>
    </div>

    <div class="tabs">
      <button class="tab-btn active" onclick="switchTab('trade', this)">记一笔买卖</button>
      <button class="tab-btn" onclick="switchTab('calibrate', this)">持仓快照校准</button>
      <button class="tab-btn" onclick="switchTab('import', this)">导表 / 截图OCR</button>
      <button class="tab-btn" onclick="switchTab('settings', this)">费率模板 & 备份</button>
    </div>

    <div id="panel-trade" class="card panel active">
      <div class="label" style="margin-bottom:8px;">只需输入代码、成交价、股数，系统按费率模板自动预填总费用（可手工覆写）</div>
      <div class="form-grid">
        <label class="field">证券代码<input id="tSymbol" placeholder="如 600519 或 510300" oninput="previewFee()" /></label>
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
      <hr style="border:none;border-top:1px solid var(--border);margin:14px 0;" />
      <div class="form-grid">
        <label class="field">银证转账金额(正为转入，负为转出)<input id="transferAmt" type="number" step="0.01" placeholder="例如 10000 或 -5000" /></label>
      </div>
      <button class="ghost" onclick="submitTransfer()">记录银证转账</button>
      <div id="tradeMsg" class="msg"></div>
    </div>

    <div id="panel-calibrate" class="card panel">
      <div class="label" style="margin-bottom:8px;">直接核对并覆盖当前资金与持仓（用于首次录入或尾差校准）</div>
      <div class="form-grid">
        <label class="field">可用资金(元)<input id="cCashAvail" type="number" step="0.01" /></label>
        <label class="field">冻结资金(元)<input id="cCashFrozen" type="number" step="0.01" value="0" /></label>
        <label class="field">昨收总资产基准(可选)<input id="cPrevAsset" type="number" step="0.01" placeholder="留空保持当前" /></label>
      </div>
      <div id="calRows"></div>
      <div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap;">
        <button class="ghost" onclick="addCalRow()">+ 添加持仓行</button>
        <button class="primary" onclick="submitCalibrate()">保存校准快照</button>
      </div>
      <div id="calMsg" class="msg"></div>
    </div>

    <div id="panel-import" class="card panel">
      <div class="form-grid">
        <label class="field">导入长江证券汇智版/同花顺 CSV/TSV 持仓表
          <input id="brokerFile" type="file" accept=".csv,.tsv,.txt" />
        </label>
        <label class="field">上传长江e号持仓截图（需配置 OCR 接口）
          <input id="ocrFile" type="file" accept="image/*" />
        </label>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;">
        <button class="ghost" onclick="uploadBrokerFile()">解析持仓导出表</button>
        <button class="ghost" onclick="uploadOcrImage()">识别持仓截图</button>
      </div>
      <div id="draftArea" style="margin-top:12px;display:none;">
        <div class="label" style="margin-bottom:6px;">识别草稿与当前账本差异（请人工核对后再点击确认覆盖）</div>
        <div id="draftWarnings" class="sub" style="color:var(--warn);margin-bottom:6px;"></div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>变更</th><th>代码</th><th>名称</th><th>原股数</th><th>新股数</th><th>原均价</th><th>新均价</th></tr></thead>
            <tbody id="draftBody"></tbody>
          </table>
        </div>
        <div style="margin-top:10px;">
          <button class="primary" onclick="applyPendingDraft()">确认无误，应用到账本</button>
        </div>
      </div>
      <div id="importMsg" class="msg"></div>
    </div>

    <div id="panel-settings" class="card panel">
      <div class="label" style="margin-bottom:8px;">长江证券个人费率模板（设置一次后，记买卖自动预填总费用）</div>
      <div class="form-grid">
        <label class="field">股票佣金率(如 0.00015=万1.5)<input id="fStockRate" step="0.00001" /></label>
        <label class="field">股票最低佣金(元，免5填0)<input id="fStockMin" step="0.01" /></label>
        <label class="field">ETF 佣金率<input id="fEtfRate" step="0.00001" /></label>
        <label class="field">ETF 最低佣金(元)<input id="fEtfMin" step="0.01" /></label>
        <label class="field">卖出印花税率(默认 0.0005)<input id="fStampRate" step="0.00001" /></label>
        <label class="field">过户费率(默认 0.00001)<input id="fTransferRate" step="0.000001" /></label>
      </div>
      <button class="primary" onclick="saveFeeProfile()">保存费率模板</button>
      <hr style="border:none;border-top:1px solid var(--border);margin:14px 0;" />
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
        <a href="/api/export" download="ledger_backup.json"><button class="ghost" type="button">下载 JSON 完整备份</button></a>
        <input id="jsonRestoreFile" type="file" accept=".json" style="width:auto;" />
        <button class="ghost" onclick="restoreJsonBackup()">恢复 JSON 备份</button>
      </div>
      <div id="settingsMsg" class="msg"></div>
    </div>
  </div>

  <script>
    let privacyMode = false;
    let pendingDraft = null;
    let latestLedger = null;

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
    }

    function switchTab(name, btn) {
      document.querySelectorAll(".panel").forEach((el) => el.classList.remove("active"));
      document.querySelectorAll(".tab-btn").forEach((el) => el.classList.remove("active"));
      document.getElementById("panel-" + name).classList.add("active");
      btn.classList.add("active");
      if (name === "calibrate" || name === "settings") {
        loadLedger();
      }
    }

    async function loadSnapshot() {
      const res = await fetch("/api/snapshot");
      const data = await res.json();
      document.getElementById("sessionBadge").textContent = data.session_label + " · " + (data.generated_at || "").slice(11, 19);
      const hb = document.getElementById("healthBadge");
      hb.textContent = data.sync_health + (data.active_source ? " (" + data.active_source + ")" : "");
      hb.className = "badge" + (data.sync_health === "HEALTHY" ? "" : " warn");

      const dEl = document.getElementById("dailyPnl");
      dEl.textContent = fmtMoney(data.daily_pnl, true);
      dEl.className = "value " + dirClass(data.daily_pnl);
      document.getElementById("dailyRate").textContent = fmtPct(data.daily_pnl_rate, true);

      document.getElementById("totalAsset").textContent = fmtMoney(data.total_asset, false);
      document.getElementById("cashInfo").textContent = "可用 " + fmtMoney(data.cash_available, false);

      const hEl = document.getElementById("holdPnl");
      hEl.textContent = fmtMoney(data.total_holding_pnl, true);
      hEl.className = "value " + dirClass(data.total_holding_pnl);
      document.getElementById("holdRate").textContent = fmtPct(data.total_holding_pnl_rate, true);

      document.getElementById("posRatio").textContent = fmtPct(data.position_ratio, false);
      document.getElementById("realizedInfo").textContent = "已实现 " + fmtMoney(data.total_realized_pnl, true);

      const tbody = document.getElementById("posBody");
      tbody.innerHTML = "";
      (data.positions || []).forEach((p) => {
        const tr = document.createElement("tr");
        tr.innerHTML =
          `<td><strong>${p.name}</strong><div class="sub">${p.symbol} · ${p.security_type}</div></td>` +
          `<td>${Number(p.last_price).toFixed(3)}</td>` +
          `<td class="${dirClass(p.change_percent)}">${fmtPct(p.change_percent, true)}</td>` +
          `<td class="${dirClass(p.daily_pnl)}">${fmtMoney(p.daily_pnl, true)}<div class="sub">${fmtPct(p.daily_pnl_rate, true)}</div></td>` +
          `<td>${Number(p.avg_cost_price).toFixed(4)}</td>` +
          `<td style="color:var(--muted)">${Number(p.diluted_cost_price).toFixed(4)}</td>` +
          `<td class="${dirClass(p.holding_pnl)}">${fmtMoney(p.holding_pnl, true)}<div class="sub">${fmtPct(p.holding_pnl_rate, true)}</div></td>` +
          `<td class="${dirClass(p.realized_pnl_cum)}">${fmtMoney(p.realized_pnl_cum, true)}</td>` +
          `<td>${p.quantity}</td>` +
          `<td>${fmtPct(p.weight_ratio, false)}</td>`;
        tbody.appendChild(tr);
      });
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
        document.getElementById("feePreview").textContent =
          `自动预估总费用：¥${data.total}（佣金 ¥${data.commission} + 印花税 ¥${data.stamp_duty} + 过户费 ¥${data.transfer_fee}）`;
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
    }

    async function submitTransfer() {
      const amount = document.getElementById("transferAmt").value.trim();
      const res = await fetch("/api/cash-transfer", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ amount }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("tradeMsg", data.message || "记录失败", true);
        return;
      }
      setMsg("tradeMsg", "银证转账已入账并更新可用资金", false);
      document.getElementById("transferAmt").value = "";
      loadSnapshot();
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
    }

    function renderDraft(draft) {
      pendingDraft = draft;
      document.getElementById("draftArea").style.display = "block";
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
      renderDraft(data.draft);
      setMsg("importMsg", `已解析（编码 ${data.draft.detected_encoding}），请核对下方差异后确认`, false);
    }

    async function uploadOcrImage() {
      const file = document.getElementById("ocrFile").files[0];
      if (!file) {
        setMsg("importMsg", "请先选择持仓截图", true);
        return;
      }
      const imageBase64 = await readFileBase64(file);
      const res = await fetch("/api/import/ocr", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ image_base64: imageBase64, mime_type: file.type || "image/png" }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("importMsg", data.message || "OCR 识别失败", true);
        return;
      }
      renderDraft(data.draft);
      setMsg("importMsg", "OCR 识别完成，请逐项核对差异后再确认覆盖", false);
    }

    async function applyPendingDraft() {
      if (!pendingDraft) {
        return;
      }
      const res = await fetch("/api/calibrate", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({
          cash_available: pendingDraft.cash_available,
          cash_frozen: "0",
          positions: pendingDraft.positions,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        setMsg("importMsg", data.message || "应用失败", true);
        return;
      }
      pendingDraft = null;
      document.getElementById("draftArea").style.display = "none";
      setMsg("importMsg", "草稿已确认并同步至账本与屏幕", false);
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
    }

    async function triggerRefresh() {
      await fetch("/api/refresh", { method: "POST", headers: authHeaders() });
      setTimeout(loadSnapshot, 600);
    }

    loadSnapshot();
    loadLedger();
    setInterval(loadSnapshot, 4000);
  </script>
</body>
</html>
"""
