/* carputerStock 宽屏终端主控制器（常驻资金 HUD + 工作区切换 + 右侧联动大图 + 模态框 + 全局轮询） */

let privacyMode = false;
let latestSnapshot = null;
let latestLedger = null;
let latestSparklines = {};
let activeWorkspace = "dashboard";
let posSort = { key: "weight_ratio", type: "num", dir: -1 };
let wlSort = { key: "change_percent", type: "num", dir: -1 };
let clearedSort = { key: "last_sell_date", type: "text", dir: -1 };

const CHART_PREFS_STORAGE_KEY = "carputerStock.chartViewPrefs";
const chartViewPrefs = (() => {
  const defaults = { yScale: "auto", yZoom: 1, snapCrosshair: true };
  try {
    const raw = window.localStorage && window.localStorage.getItem(CHART_PREFS_STORAGE_KEY);
    if (!raw) {
      return defaults;
    }
    const parsed = JSON.parse(raw);
    return {
      yScale: normalizeYScaleOption(parsed && parsed.yScale),
      yZoom: normalizeYZoomOption(parsed && parsed.yZoom),
      snapCrosshair: parsed && typeof parsed.snapCrosshair === "boolean" ? parsed.snapCrosshair : true,
    };
  } catch (err) {
    return defaults;
  }
})();

const inspectorState = {
  symbol: "",
  period: "intraday",
  showMa: true,
  showCost: true,
  data: null,
  hoverIdx: -1,
  hoverPoint: null,
  klineVisibleBars: null,
  klinePanOffset: 0,
  renderMeta: null,
  reqSeq: 0,
  hasInit: false,
};

const modalChartState = {
  open: false,
  symbol: "",
  period: "intraday",
  showMa: true,
  showCost: true,
  data: null,
  hoverIdx: -1,
  hoverPoint: null,
  klineVisibleBars: null,
  klinePanOffset: 0,
  renderMeta: null,
  reqSeq: 0,
};

function saveChartViewPrefs() {
  try {
    if (window.localStorage) {
      window.localStorage.setItem(CHART_PREFS_STORAGE_KEY, JSON.stringify(chartViewPrefs));
    }
  } catch (err) {
    // 忽略无痕模式等存储限制
  }
}

function redrawActiveCharts() {
  if (inspectorState.data) {
    drawInspectorChart();
  }
  if (modalChartState.open && modalChartState.data) {
    drawModalChart();
  }
  if (activeWorkspace === "monitor") {
    redrawAllMonitorTiles();
  }
}

function syncChartViewControls() {
  for (const group of document.querySelectorAll("[data-y-controls]")) {
      const target = group.dataset.yControls;
      const meta = target === "monitor" ? null : resolveKlineTarget(target).state.renderMeta;
      syncYControls(group, meta);
  }
  document.querySelectorAll("[data-snap-btn]").forEach((btn) => {
    const snap = chartViewPrefs.snapCrosshair;
    btn.textContent = snap ? "吸附:开" : "吸附:关(自由)";
    btn.classList.toggle("active", snap);
    btn.classList.toggle("free-mode", !snap);
  });
}

function syncYControls(group, meta) {
    const intraday = !meta || meta.mode !== "kline";
    group.style.display = intraday ? "" : "none";
    const scale = meta?.yScale ?? chartViewPrefs.yScale;
    const zoom = meta?.yZoom ?? chartViewPrefs.yZoom;
    group.querySelectorAll("[data-yscale]").forEach(btn => {
        btn.classList.toggle("active", btn.dataset.yscale === scale);
    });
    const badge = group.querySelector("[data-yzoom-badge]");
    badge.textContent = `${zoom.toFixed(2)}×`;
    badge.style.display = Math.abs(zoom - 1) > 0.001 ? "inline-block" : "none";
}

// 工具栏设置全局分时偏好，滚轮和双击仅覆盖指针所在画布。
function clearLocalYOverrides() {
    document.querySelectorAll("canvas.chart-canvas, #monGrid canvas").forEach(canvas => {
        const view = intradayViews.get(canvas);
        if (view) {
            delete view.yScale;
            delete view.yZoom;
        }
    });
}

function setChartYScale(scale) {
  clearLocalYOverrides();
  chartViewPrefs.yScale = normalizeYScaleOption(scale);
  chartViewPrefs.yZoom = 1;
  saveChartViewPrefs();
  syncChartViewControls();
  redrawActiveCharts();
}

function stepChartYZoom(dir, button) {
  const target = button.closest("[data-y-controls]").dataset.yControls;
  const meta = target === "monitor" ? null : resolveKlineTarget(target).state.renderMeta;
  const startingZoom = meta?.yZoom ?? chartViewPrefs.yZoom;
  chartViewPrefs.yScale = meta?.yScale ?? chartViewPrefs.yScale;
  clearLocalYOverrides();
  chartViewPrefs.yZoom = normalizeYZoomOption(startingZoom * WHEEL_ZOOM_RATIO ** dir);
  saveChartViewPrefs();
  syncChartViewControls();
  redrawActiveCharts();
}

function resetChartView(targetName) {
    const ctx = resolveKlineTarget(targetName);
    if (ctx.state.period === "intraday") {
        resetIntradayView(document.getElementById(ctx.canvasId));
        ctx.redraw();
    } else {
        resetKlineViewport(targetName);
    }
}

function toggleChartSnap() {
  chartViewPrefs.snapCrosshair = !chartViewPrefs.snapCrosshair;
  saveChartViewPrefs();
  syncChartViewControls();
  redrawActiveCharts();
}

function resolveKlineTarget(targetName) {
  if (targetName === "modal") {
    return {
      state: modalChartState,
      groupId: "modalKlineRangeGroup",
      resetBtnId: "modalKlineResetBtn",
      canvasId: "stockChartCanvas",
      redraw: drawModalChart,
    };
  }
  return {
    state: inspectorState,
    groupId: "inspKlineRangeGroup",
    resetBtnId: "inspKlineResetBtn",
    canvasId: "inspectorChartCanvas",
    redraw: drawInspectorChart,
  };
}

function syncKlineRangeControls(targetName) {
  const ctx = resolveKlineTarget(targetName);
  const meta = ctx.state.renderMeta;
  syncYControls(document.querySelector(`[data-y-controls="${targetName}"]`), meta);
  const isKline = Boolean(meta && meta.mode === "kline" && !meta.empty);
  const groupEl = document.getElementById(ctx.groupId);
  if (groupEl) {
    groupEl.style.display = isKline ? "inline-flex" : "none";
  }
  const canvasEl = document.getElementById(ctx.canvasId);
  if (canvasEl) {
    canvasEl.classList.toggle("kline-pannable", isKline);
  }
  const resetBtn = document.getElementById(ctx.resetBtnId);
  if (resetBtn && isKline) {
    const customBars = ctx.state.klineVisibleBars !== null && meta.visibleCount !== meta.defaultVisible;
    const isPanned = meta.panOffset > 0;
    if (customBars || isPanned) {
      resetBtn.textContent = isPanned ? `${meta.visibleCount}根 -${meta.panOffset} 复位` : `${meta.visibleCount}根 复位`;
      resetBtn.style.display = "inline-block";
      resetBtn.classList.toggle("active", isPanned);
    } else {
      resetBtn.style.display = "none";
    }
  } else if (resetBtn) {
    resetBtn.style.display = "none";
  }
}

function zoomKlineViewport(targetName, dir) {
  const ctx = resolveKlineTarget(targetName);
  const meta = ctx.state.renderMeta;
  if (!meta || meta.mode !== "kline" || meta.empty) {
    return;
  }
  const total = Math.max(1, meta.totalBars || 1);
  const cur = ctx.state.klineVisibleBars || meta.visibleCount || meta.defaultVisible || 60;
  const factor = dir > 0 ? 0.75 : 1.35;
  let next = Math.round(cur * factor);
  if (next === cur) {
    next = dir > 0 ? cur - 2 : cur + 2;
  }
  const minBars = Math.min(total, 12);
  next = Math.max(minBars, Math.min(total, next));
  ctx.state.klineVisibleBars = next;
  const maxPan = Math.max(0, total - next);
  ctx.state.klinePanOffset = Math.max(0, Math.min(maxPan, ctx.state.klinePanOffset || 0));
  ctx.redraw();
}

function panKlineViewport(targetName, dirOrBars, explicitBars) {
  const ctx = resolveKlineTarget(targetName);
  const meta = ctx.state.renderMeta;
  if (!meta || meta.mode !== "kline" || meta.empty) {
    return;
  }
  const step = explicitBars ? dirOrBars : Math.round(Math.max(2, (meta.visibleCount || 40) * 0.25)) * dirOrBars;
  const maxPan = Math.max(0, meta.maxPan || 0);
  const nextPan = Math.max(0, Math.min(maxPan, (meta.panOffset || 0) + step));
  if (nextPan !== ctx.state.klinePanOffset) {
    ctx.state.klinePanOffset = nextPan;
    ctx.redraw();
  }
}

function resetKlineViewport(targetName) {
  const ctx = resolveKlineTarget(targetName);
  ctx.state.klineVisibleBars = null;
  ctx.state.klinePanOffset = 0;
  if (ctx.state.data) {
    ctx.redraw();
  }
}

function authHeaders() {
  const pinEl = document.getElementById("pinInput");
  const pin = pinEl ? pinEl.value.trim() : "";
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
  if (!el) {
    return;
  }
  el.textContent = text;
  el.className = "msg " + (isErr ? "err" : "ok");
}

function isWebPixelTheme() {
  return document.documentElement.getAttribute("data-web-theme") === "pixel";
}

function applyWebThemeDom(themeName) {
  const clean = themeName === "pixel" ? "pixel" : "terminal";
  document.documentElement.setAttribute("data-web-theme", clean);
  const btn = document.getElementById("webThemeBtn");
  if (btn) {
    btn.textContent = clean === "pixel" ? "像素风" : "终端风";
    btn.classList.toggle("active", clean === "pixel");
  }
  const redrawAll = () => {
    redrawVisibleSparklines();
    if (inspectorState.data) {
      drawInspectorChart();
    }
    if (modalChartState.open && modalChartState.data) {
      drawModalChart();
    }
    if (activeWorkspace === "monitor") {
      redrawAllMonitorTiles();
    }
  };
  redrawAll();
  if (clean === "pixel" && document.fonts && typeof document.fonts.load === "function") {
    Promise.all([
      document.fonts.load('12px "FusionPixel12"'),
      document.fonts.load('10px "FusionPixel10"'),
    ])
      .then(redrawAll)
      .catch(() => {});
  }
}

function toggleWebTheme() {
  const nextTheme = isWebPixelTheme() ? "terminal" : "pixel";
  applyWebThemeDom(nextTheme);
  monitorState.config.web_theme = nextTheme;
  persistMonitorConfig({ web_theme: nextTheme }, `界面风格已切换为${nextTheme === "pixel" ? "像素终端风" : "专业暗色终端风"}`);
}

function toggleSidebarCollapse() {
  const shell = document.getElementById("appShell");
  if (!shell) {
    return;
  }
  shell.classList.toggle("nav-collapsed");
  setTimeout(() => {
    if (activeWorkspace === "monitor") {
      redrawAllMonitorTiles();
    }
    if (inspectorState.data) {
      drawInspectorChart();
    }
  }, 180);
}

function togglePrivacy() {
  privacyMode = !privacyMode;
  const btn = document.getElementById("privacyBtn");
  if (btn) {
    btn.classList.toggle("active", privacyMode);
  }
  if (latestSnapshot) {
    renderTopHud(latestSnapshot);
    renderPositionsView();
    renderWatchlistView();
  }
  renderClearedPositionsView();
  if (activeWorkspace === "trade") {
    loadActivityLog(activityPage);
  }
  if (inspectorState.data) {
    renderInspectorMeta(inspectorState.data);
    drawInspectorChart();
  }
  if (modalChartState.open && modalChartState.data) {
    renderModalMeta(modalChartState.data);
    drawModalChart();
  }
  if (activeWorkspace === "monitor") {
    redrawAllMonitorTiles();
  }
}

function mountInspectorIntoWorkspace(wsName) {
  const inspector = document.querySelector(".inspector-pane");
  if (!inspector) {
    return;
  }
  if (wsName === "watchlist") {
    const host = document.getElementById("wlInspectorHost");
    if (host && inspector.parentElement !== host) {
      host.appendChild(inspector);
    }
  } else if (wsName === "dashboard") {
    const dashSplit = document.querySelector("#ws-dashboard .split-terminal");
    if (dashSplit && inspector.parentElement !== dashSplit) {
      dashSplit.appendChild(inspector);
    }
  }
}

function switchWorkspace(wsName) {
  const valid = ["dashboard", "monitor", "watchlist", "trade", "import", "settings"];
  if (!valid.includes(wsName)) {
    return;
  }
  activeWorkspace = wsName;
  document.querySelectorAll(".workspace").forEach((el) => {
    el.classList.toggle("active", el.id === `ws-${wsName}`);
  });
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.ws === wsName);
  });

  syncWebFullscreen();

  mountInspectorIntoWorkspace(wsName);

  if (wsName === "dashboard" || wsName === "watchlist") {
    setTimeout(() => {
      redrawVisibleSparklines();
      if (inspectorState.data) {
        drawInspectorChart();
      }
    }, 30);
  } else if (wsName === "monitor") {
    syncMonitorToolbar();
    setTimeout(() => renderMonitorWall(true), 30);
  } else if (wsName === "trade") {
    loadActivityLog(activityPage);
    loadLedger();
  } else if (wsName === "import") {
    loadOcrConfig();
    populateOcrGroupSelect();
  } else if (wsName === "settings") {
    loadLedger();
    loadOcrConfig();
    loadMarketCacheStats();
  }
}

function renderTopHud(data) {
  document.getElementById("sessionBadge").textContent =
    `${data.session_label} · ${(data.generated_at || "").slice(11, 19)}`;
  const hb = document.getElementById("healthBadge");
  hb.textContent = data.sync_health + (data.active_source ? ` (${data.active_source})` : "");
  hb.className = "badge" + (data.sync_health === "HEALTHY" ? "" : " warn");

  const dEl = document.getElementById("dailyPnl");
  dEl.textContent = fmtMoney(data.daily_pnl, true);
  dEl.className = "hud-val " + dirClass(data.daily_pnl);
  const dRateEl = document.getElementById("dailyRate");
  dRateEl.textContent = fmtPct(data.daily_pnl_rate, true);
  dRateEl.className = "hud-sub " + dirClass(data.daily_pnl_rate);

  document.getElementById("totalAsset").textContent = fmtMoney(data.total_asset, false);
  document.getElementById("cashInfo").textContent =
    `可用 ${fmtMoney(data.cash_available, false)} · 仓位 ${fmtPct(data.position_ratio, false)}`;
  const posBar = document.getElementById("hudPosBar");
  if (posBar) {
    const pct = Math.max(0, Math.min(100, Number(data.position_ratio || 0) * 100));
    posBar.style.width = `${pct.toFixed(1)}%`;
    if (posBar.parentElement) {
      posBar.parentElement.title = `实时仓位 ${pct.toFixed(2)}%`;
    }
  }

  const hEl = document.getElementById("holdPnl");
  hEl.textContent = fmtMoney(data.total_holding_pnl, true);
  hEl.className = "hud-val " + dirClass(data.total_holding_pnl);
  document.getElementById("holdRate").textContent = fmtPct(data.total_holding_pnl_rate, true);

  const cEl = document.getElementById("cumPnl");
  cEl.textContent = fmtMoney(data.total_cum_pnl, true);
  cEl.className = "hud-val " + dirClass(data.total_cum_pnl);
  const navStr = Number(data.unit_nav || 1).toFixed(4);
  document.getElementById("cumReturnInfo").textContent =
    `${fmtPct(data.total_cum_pnl_rate, true)} · 净值 ${navStr}`;
  document.getElementById("realizedInfo").textContent = `已落袋 ${fmtMoney(data.total_realized_pnl, true)}`;
}

/* ================= 右侧常驻联动走势与估值 Inspector ================= */

function syncInspectorPeriodBtns() {
  document.querySelectorAll("#inspPeriodBtns .period-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.period === inspectorState.period);
  });
}

function setInspectorOverlay(text) {
  const el = document.getElementById("inspCanvasMsg");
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

function selectInspectorSymbol(symbol) {
  const sym = sanitizeSymbolAttr(symbol);
  if (!sym) {
    return;
  }
  if (!inspectorState.hasInit) {
    const rs = (latestLedger && latestLedger.runtime_settings) || {};
    inspectorState.period = CHART_PERIODS.includes(rs.chart_default_period) ? rs.chart_default_period : "intraday";
    inspectorState.showMa = rs.chart_show_ma !== false;
    inspectorState.showCost = rs.chart_show_cost_line !== false;
    inspectorState.hasInit = true;
    document.getElementById("inspToggleMa").checked = inspectorState.showMa;
    document.getElementById("inspToggleCost").checked = inspectorState.showCost;
  }
  inspectorState.symbol = sym;
  inspectorState.hoverIdx = -1;
  inspectorState.hoverPoint = null;
  inspectorState.klinePanOffset = 0;
  syncInspectorPeriodBtns();
  renderPositionsView();
  renderWatchlistView();
  refreshInspectorChart(false);
}

function switchInspectorPeriod(period) {
  if (!CHART_PERIODS.includes(period)) {
    return;
  }
  inspectorState.period = period;
  inspectorState.hoverIdx = -1;
  inspectorState.hoverPoint = null;
  inspectorState.klinePanOffset = 0;
  syncInspectorPeriodBtns();
  if (inspectorState.symbol) {
    refreshInspectorChart(false);
  }
}

function onInspectorOptChanged() {
  inspectorState.showMa = document.getElementById("inspToggleMa").checked;
  inspectorState.showCost = document.getElementById("inspToggleCost").checked;
  if (inspectorState.data) {
    drawInspectorChart();
  }
}

function fillChartHeaderFields(prefix, data) {
  const decimals = resolveChartPriceDecimals(data);
  const val = (data && data.valuation) || {};
  const isEtf = Boolean(data && data.security_type === "ETF");
  document.getElementById(`${prefix}Title`).textContent = (data && data.name) || (data && data.symbol) || "--";
  document.getElementById(`${prefix}Code`).textContent = (data && data.symbol) || "--";
  document.getElementById(`${prefix}Type`).textContent = isEtf ? "ETF" : "A股";

  const cacheBadge = document.getElementById(`${prefix}CacheBadge`);
  if (cacheBadge) {
    if (data.is_stale) {
      cacheBadge.textContent = "离线缓存";
      cacheBadge.className = "badge warn";
    } else if (data.cache_hit) {
      cacheBadge.textContent = "本地缓存";
      cacheBadge.className = "badge accent";
    } else {
      cacheBadge.textContent = "实时入库";
      cacheBadge.className = "badge";
    }
  }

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
  const priceEl = document.getElementById(`${prefix}Price`);
  const chgEl = document.getElementById(`${prefix}Chg`);
  if (Number.isFinite(lastPrice) && lastPrice > 0) {
    priceEl.textContent = lastPrice.toFixed(decimals);
    if (prevClose > 0) {
      const diff = lastPrice - prevClose;
      const pct = (diff / prevClose) * 100;
      const sign = diff > 0 ? "+" : "";
      const cls = diff > 0 ? "up" : diff < 0 ? "down" : "";
      priceEl.className = "inspector-price " + cls;
      chgEl.className = cls;
      chgEl.textContent = `${sign}${diff.toFixed(decimals)} (${sign}${pct.toFixed(2)}%)`;
    } else {
      priceEl.className = "inspector-price";
      chgEl.textContent = "--";
    }
  } else {
    priceEl.textContent = "--";
    chgEl.textContent = "--";
  }

  const avgCost = Number(data.avg_cost_price);
  const hasCost = Number.isFinite(avgCost) && avgCost > 0;
  const costWrap = document.getElementById(`${prefix}CostWrap`);
  const costHint = document.getElementById(`${prefix}CostHint`);
  if (costWrap) {
    costWrap.style.display = hasCost && !privacyMode ? "inline-flex" : "none";
  }
  if (costHint) {
    costHint.textContent =
      hasCost && !privacyMode
        ? `成本 ${avgCost.toFixed(4)}`
        : hasCost && privacyMode
          ? "已持仓(脱敏)"
          : "";
  }

  const gridEl = document.getElementById(`${prefix}ValGrid`);
  if (gridEl) {
    gridEl.innerHTML = buildValuationCardsHtml(data);
  }
  const footEl = document.getElementById(`${prefix}SourceFoot`);
  if (footEl) {
    const srcLabel = data.source || "本地缓存";
    const timeText = data.fetched_at ? data.fetched_at.replace("T", " ").slice(0, 19) : "--";
    const errNote = data.error_message ? ` · ${data.error_message}` : "";
    footEl.textContent = `数据源：${srcLabel} · 更新：${timeText}${errNote}`;
  }
}

function renderInspectorMeta(data) {
  fillChartHeaderFields("insp", data);
}

function drawInspectorChart() {
  const canvas = document.getElementById("inspectorChartCanvas");
  if (!canvas || !inspectorState.data) {
    return;
  }
  const hp = inspectorState.hoverPoint;
  const meta = drawChartCanvas(canvas, inspectorState.data, {
    showMa: inspectorState.showMa,
    showCost: inspectorState.showCost,
    privacyMode,
    hoverIdx: inspectorState.hoverIdx,
    hoverActive: Boolean(hp && hp.active),
    hoverX: hp ? hp.relX : NaN,
    hoverY: hp ? hp.relY : NaN,
    snapCrosshair: chartViewPrefs.snapCrosshair,
    yScale: chartViewPrefs.yScale,
    yZoom: chartViewPrefs.yZoom,
    klineVisibleBars: inspectorState.klineVisibleBars,
    klinePanOffset: inspectorState.klinePanOffset,
    compact: false,
    isPixelTheme: isWebPixelTheme(),
  });
  if (!meta) {
    return;
  }
  inspectorState.renderMeta = meta;
  if (meta.mode === "kline" && !meta.empty) {
    inspectorState.klinePanOffset = meta.panOffset;
  }
  syncKlineRangeControls("inspector");
  setInspectorOverlay(meta.empty ? meta.emptyMessage : "");
  document.getElementById("inspReadout").innerHTML = meta.readoutHtml || "--";
  document.getElementById("inspLegend").innerHTML = meta.legendHtml || "";
}

async function refreshInspectorChart(forceRefresh) {
  if (!inspectorState.symbol) {
    return;
  }
  const seq = ++inspectorState.reqSeq;
  setInspectorOverlay(forceRefresh ? "正在强制刷新走势..." : "加载走势数据中...");
  try {
    const url =
      `/api/chart?symbol=${encodeURIComponent(inspectorState.symbol)}` +
      `&period=${encodeURIComponent(inspectorState.period)}` +
      `&force=${forceRefresh ? "1" : "0"}`;
    const res = await fetch(url);
    const data = await res.json();
    if (seq !== inspectorState.reqSeq) {
      return;
    }
    if (!res.ok || !data.ok) {
      setInspectorOverlay(data.message || "走势数据获取失败");
      return;
    }
    inspectorState.data = data;
    inspectorState.hoverIdx = -1;
    inspectorState.hoverPoint = null;
    renderInspectorMeta(data);
    drawInspectorChart();
  } catch (err) {
    if (seq === inspectorState.reqSeq) {
      setInspectorOverlay("网络异常，未能读取本地行情接口");
    }
  }
}

function addInspectorSymbolToMonitor() {
  if (inspectorState.symbol) {
    addSymbolToCustomMonitorWall(inspectorState.symbol);
  }
}

function expandInspectorToModal() {
  if (inspectorState.symbol) {
    openChartModal(inspectorState.symbol, inspectorState.period);
  }
}

/* ================= 全屏大图弹窗（复用 Canvas 引擎） ================= */

function syncModalPeriodBtns() {
  document.querySelectorAll("#chartPeriodBtns .period-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.period === modalChartState.period);
  });
}

function setModalOverlay(text) {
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

function openChartModal(symbol, periodOverride) {
  const sym = sanitizeSymbolAttr(symbol);
  if (!sym) {
    return;
  }
  const rs = (latestLedger && latestLedger.runtime_settings) || {};
  modalChartState.open = true;
  modalChartState.symbol = sym;
  modalChartState.period =
    periodOverride && CHART_PERIODS.includes(periodOverride)
      ? periodOverride
      : CHART_PERIODS.includes(rs.chart_default_period)
        ? rs.chart_default_period
        : "intraday";
  modalChartState.showMa = rs.chart_show_ma !== false;
  modalChartState.showCost = rs.chart_show_cost_line !== false;
  modalChartState.hoverIdx = -1;
  modalChartState.hoverPoint = null;
  modalChartState.klineVisibleBars = null;
  modalChartState.klinePanOffset = 0;
  modalChartState.data = null;

  document.getElementById("chartToggleMa").checked = modalChartState.showMa;
  document.getElementById("chartToggleCost").checked = modalChartState.showCost;
  syncModalPeriodBtns();
  document.getElementById("chartModalBackdrop").classList.add("open");
  document.body.style.overflow = "hidden";
  setModalOverlay("加载走势数据中...");
  refreshActiveChart(false);
}

function closeChartModal() {
  if (fullscreenElement() === document.getElementById("chartModalBackdrop")) {
    toggleWebFullscreen("chart");
  }
  modalChartState.open = false;
  modalChartState.hoverIdx = -1;
  modalChartState.hoverPoint = null;
  document.getElementById("chartModalBackdrop").classList.remove("open");
  document.body.style.overflow = "";
}

function onChartBackdropClick(ev) {
  if (ev.target && ev.target.id === "chartModalBackdrop") {
    closeChartModal();
  }
}

function switchChartPeriod(period) {
  if (!CHART_PERIODS.includes(period) || !modalChartState.open) {
    return;
  }
  modalChartState.period = period;
  modalChartState.hoverIdx = -1;
  modalChartState.hoverPoint = null;
  modalChartState.klinePanOffset = 0;
  syncModalPeriodBtns();
  refreshActiveChart(false);
}

function onChartOptChanged() {
  modalChartState.showMa = document.getElementById("chartToggleMa").checked;
  modalChartState.showCost = document.getElementById("chartToggleCost").checked;
  if (modalChartState.open && modalChartState.data) {
    drawModalChart();
  }
}

function renderModalMeta(data) {
  fillChartHeaderFields("chartModal", data);
}

function drawModalChart() {
  const canvas = document.getElementById("stockChartCanvas");
  if (!canvas || !modalChartState.data) {
    return;
  }
  const hp = modalChartState.hoverPoint;
  const meta = drawChartCanvas(canvas, modalChartState.data, {
    showMa: modalChartState.showMa,
    showCost: modalChartState.showCost,
    privacyMode,
    hoverIdx: modalChartState.hoverIdx,
    hoverActive: Boolean(hp && hp.active),
    hoverX: hp ? hp.relX : NaN,
    hoverY: hp ? hp.relY : NaN,
    snapCrosshair: chartViewPrefs.snapCrosshair,
    yScale: chartViewPrefs.yScale,
    yZoom: chartViewPrefs.yZoom,
    klineVisibleBars: modalChartState.klineVisibleBars,
    klinePanOffset: modalChartState.klinePanOffset,
    compact: false,
    isPixelTheme: isWebPixelTheme(),
  });
  if (!meta) {
    return;
  }
  modalChartState.renderMeta = meta;
  if (meta.mode === "kline" && !meta.empty) {
    modalChartState.klinePanOffset = meta.panOffset;
  }
  syncKlineRangeControls("modal");
  setModalOverlay(meta.empty ? meta.emptyMessage : "");
  document.getElementById("chartReadout").innerHTML = meta.readoutHtml || "--";
  document.getElementById("chartLegend").innerHTML = meta.legendHtml || "";
}

async function refreshActiveChart(forceRefresh) {
  if (!modalChartState.open || !modalChartState.symbol) {
    return;
  }
  const seq = ++modalChartState.reqSeq;
  setModalOverlay(forceRefresh ? "正在强制刷新最新走势..." : "加载走势数据中...");
  try {
    const url =
      `/api/chart?symbol=${encodeURIComponent(modalChartState.symbol)}` +
      `&period=${encodeURIComponent(modalChartState.period)}` +
      `&force=${forceRefresh ? "1" : "0"}`;
    const res = await fetch(url);
    const data = await res.json();
    if (seq !== modalChartState.reqSeq || !modalChartState.open) {
      return;
    }
    if (!res.ok || !data.ok) {
      setModalOverlay(data.message || "走势数据获取失败");
      return;
    }
    modalChartState.data = data;
    modalChartState.hoverIdx = -1;
    renderModalMeta(data);
    drawModalChart();
  } catch (err) {
    if (seq === modalChartState.reqSeq && modalChartState.open) {
      setModalOverlay("网络异常，未能读取本地行情接口");
    }
  }
}

function addModalSymbolToMonitor() {
  if (modalChartState.symbol) {
    const sym = modalChartState.symbol;
    closeChartModal();
    addSymbolToCustomMonitorWall(sym);
  }
}

/* ================= 服务器通信状态指示灯 ================= */

const linkLedState = {
  lastOkTimeStr: "",
  lastLatencyMs: null,
  consecutiveErrors: 0,
  rxPulseTimer: null,
};

function formatLocalClockNow() {
  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
}

function updateLinkLed(status, detail) {
  const el = document.getElementById("linkLed");
  if (!el) {
    return;
  }
  const info = detail || {};
  el.classList.remove("is-idle", "is-requesting", "is-ok", "is-error", "is-rx");

  if (status === "requesting") {
    el.classList.add("is-requesting");
    el.title = linkLedState.lastOkTimeStr
      ? `正在请求 CardputerZero...（上次回复 ${linkLedState.lastOkTimeStr}）`
      : "正在请求 CardputerZero...";
    return;
  }

  if (status === "ok") {
    linkLedState.consecutiveErrors = 0;
    linkLedState.lastOkTimeStr = formatLocalClockNow();
    linkLedState.lastLatencyMs = typeof info.rtt === "number" ? info.rtt : null;
    el.classList.add("is-ok");
    const rttText = linkLedState.lastLatencyMs !== null ? ` (${linkLedState.lastLatencyMs}ms)` : "";
    const genText = info.generatedAt ? ` · 快照 ${String(info.generatedAt).slice(11, 19)}` : "";
    el.title = `已连接 CardputerZero · 最近回复 ${linkLedState.lastOkTimeStr}${rttText}${genText}`;

    // 触发单次收包闪亮脉冲（仅在真实收到回复时触发，非循环动画）
    void el.offsetWidth;
    el.classList.add("is-rx");
    if (linkLedState.rxPulseTimer) {
      clearTimeout(linkLedState.rxPulseTimer);
    }
    linkLedState.rxPulseTimer = setTimeout(() => {
      el.classList.remove("is-rx");
      linkLedState.rxPulseTimer = null;
    }, 380);
    return;
  }

  if (status === "error") {
    linkLedState.consecutiveErrors += 1;
    el.classList.add("is-error");
    const reason = info.error || "网络不可达";
    const lastText = linkLedState.lastOkTimeStr ? ` · 上次成功 ${linkLedState.lastOkTimeStr}` : "";
    el.title = `CardputerZero 通信异常（${reason}，连续失败 ${linkLedState.consecutiveErrors} 次）${lastText}`;
    return;
  }

  el.classList.add("is-idle");
  el.title = "正在连接 CardputerZero...";
}

/* ================= 数据加载、十字光标绑定与全局快捷键 ================= */

async function loadSnapshot() {
  const startedAt = performance.now();
  updateLinkLed("requesting");
  try {
    const res = await fetch("/api/snapshot");
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    const data = await res.json();
    const rtt = Math.max(0, Math.round(performance.now() - startedAt));
    updateLinkLed("ok", { rtt, generatedAt: data.generated_at });

    latestSnapshot = data;
    renderTopHud(data);
    renderPositionsView();
    renderWatchlistView();
    if (activeWorkspace === "monitor") {
      const preset = getActiveMonitorPreset();
      const specs = resolveMonitorTileSpecs(preset);
      const nextSig = preset
        ? `${preset.preset_id}|${preset.rows}x${preset.cols}|` +
          specs.map((s) => `${s.symbol}:${s.period}:${s.editable ? "1" : "0"}`).join(",")
        : "EMPTY";
      if (nextSig !== monitorState.lastLayoutSignature) {
        renderMonitorWall(true);
      } else {
        updateMonitorTileHeaders();
      }
    }

    // 首次进入总览页时自动选中仓位第一只持仓（或第一只自选股）展示在右侧联动面板
    if (!inspectorState.symbol) {
      const firstPos = (data.positions || [])[0];
      const firstWl = ((data.watchlist_groups || [])[0] && (data.watchlist_groups[0].items || [])[0]) || null;
      const defaultSym = (firstPos && firstPos.symbol) || (firstWl && firstWl.symbol) || "";
      if (defaultSym) {
        selectInspectorSymbol(defaultSym);
      }
    }
  } catch (err) {
    updateLinkLed("error", { error: err && err.message ? err.message : "网络不可达" });
  }
}

async function loadSparklines() {
  try {
    const res = await fetch("/api/sparklines");
    const data = await res.json();
    if (res.ok && data.ok && data.items) {
      latestSparklines = data.items;
      redrawVisibleSparklines();
    }
  } catch (err) {
    // 忽略偶发失败
  }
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

async function triggerRefresh() {
  updateLinkLed("requesting");
  try {
    const res = await fetch("/api/refresh", { method: "POST", headers: authHeaders() });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
  } catch (err) {
    updateLinkLed("error", { error: err && err.message ? err.message : "刷新请求失败" });
    return;
  }
  setTimeout(() => {
    loadSnapshot();
    loadSparklines();
    if (activeWorkspace === "monitor") {
      refreshMonitorWall(false);
    }
  }, 600);
}

function bindCanvasCrosshair(canvasId, targetName, getMeta, setHoverState, redrawFn) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) {
    return;
  }
  let dragging = false;
  let dragStartX = 0;
  let dragStartPan = 0;

  const onPointer = (clientX, clientY) => {
    const hit = hitTestChartPointer(canvas, getMeta(), clientX, clientY);
    if (setHoverState(hit)) {
      redrawFn();
    }
  };
  const onClear = () => {
    if (setHoverState({ active: false, idx: -1, relX: NaN, relY: NaN, inRightAxis: false })) {
      redrawFn();
    }
  };
  canvas.addEventListener("mousedown", (ev) => {
    if (ev.button !== 0) {
      return;
    }
    const meta = getMeta();
    if (!meta || meta.mode !== "kline" || meta.empty) {
      return;
    }
    dragging = true;
    dragStartX = ev.clientX;
    dragStartPan = meta.panOffset || 0;
    canvas.classList.add("kline-dragging");
  });
  window.addEventListener("mousemove", (ev) => {
    if (!dragging) {
      return;
    }
    const meta = getMeta();
    if (!meta || meta.mode !== "kline" || meta.empty) {
      return;
    }
    const stepPx = Math.max(meta.step || 4, 2);
    const deltaBars = Math.round((ev.clientX - dragStartX) / stepPx);
    const maxPan = Math.max(0, meta.maxPan || 0);
    const nextPan = Math.max(0, Math.min(maxPan, dragStartPan + deltaBars));
    const ctx = resolveKlineTarget(targetName);
    if (nextPan !== ctx.state.klinePanOffset) {
      ctx.state.klinePanOffset = nextPan;
      ctx.redraw();
    }
  });
  window.addEventListener("mouseup", () => {
    if (dragging) {
      dragging = false;
      canvas.classList.remove("kline-dragging");
    }
  });

  canvas.addEventListener("mousemove", (ev) => {
    if (!dragging) {
      onPointer(ev.clientX, ev.clientY);
    }
  });
  canvas.addEventListener("mouseleave", () => {
    if (!dragging) {
      onClear();
    }
  });
  bindChartWheel(canvas, getMeta, (visibleBars, panOffset) => {
      const { state } = resolveKlineTarget(targetName);
      state.klineVisibleBars = visibleBars;
      state.klinePanOffset = panOffset;
      redrawFn();
  }, redrawFn);
  canvas.addEventListener(
    "touchstart",
    (ev) => {
      if (ev.touches && ev.touches.length) {
        onPointer(ev.touches[0].clientX, ev.touches[0].clientY);
      }
    },
    { passive: true },
  );
  canvas.addEventListener(
    "touchmove",
    (ev) => {
      if (ev.touches && ev.touches.length) {
        ev.preventDefault();
        onPointer(ev.touches[0].clientX, ev.touches[0].clientY);
      }
    },
    { passive: false },
  );
  canvas.addEventListener("touchend", onClear);
}

function updateHoverTarget(targetState, hit) {
  const nextActive = Boolean(hit && hit.active);
  const nextIdx = nextActive ? hit.idx : -1;
  const prevPt = targetState.hoverPoint;
  const prevActive = Boolean(prevPt && prevPt.active);
  const prevIdx = targetState.hoverIdx;

  targetState.hoverIdx = nextIdx;
  targetState.hoverPoint = nextActive ? { active: true, relX: hit.relX, relY: hit.relY } : null;

  if (chartViewPrefs.snapCrosshair) {
    return nextIdx !== prevIdx || prevActive !== nextActive;
  }
  if (!nextActive && !prevActive) {
    return false;
  }
  if (!nextActive || !prevActive) {
    return true;
  }
  return Math.round(prevPt.relX) !== Math.round(hit.relX) || Math.round(prevPt.relY) !== Math.round(hit.relY);
}

/** 按浏览器实际状态同步控件，覆盖 Esc、浏览器自行退出和工作区切换。 */
function fullscreenElement() {
    return document.fullscreenElement || document.webkitFullscreenElement || null;
}

function nativeFullscreenEnabled() {
    return document.fullscreenEnabled ?? document.webkitFullscreenEnabled ?? false;
}

function syncWebFullscreen() {
    const active = Boolean(fullscreenElement());
    const supported = nativeFullscreenEnabled();
    const monitorFocus = activeWorkspace === "monitor" && (active || monitorState.focusFallback);
    document.documentElement.classList.toggle("web-fullscreen", active);
    document.getElementById("appShell").classList.toggle("monitor-fullscreen", monitorFocus);
    document.querySelectorAll("[data-native-fullscreen]").forEach((button) => {
        button.hidden = !supported;
        button.textContent = active ? "退出全屏" : "全屏";
    });
    const monitorButton = document.getElementById("monFullscreenBtn");
    if (active) {
        monitorButton.textContent = "退出全屏";
    } else if (monitorState.focusFallback) {
        monitorButton.textContent = "退出专注模式";
    } else {
        monitorButton.textContent = supported ? "全屏盯盘" : "专注盯盘";
    }
}

async function toggleWebFullscreen(view = "page") {
    const wall = view === "monitor";
    const active = fullscreenElement();
    try {
        if (active) {
            const exit = document.exitFullscreen || document.webkitExitFullscreen;
            await exit.call(document);
        } else if (wall && (monitorState.focusFallback || !nativeFullscreenEnabled())) {
            monitorState.focusFallback = !monitorState.focusFallback;
        } else {
            const target = view === "chart" ? document.getElementById("chartModalBackdrop") : document.documentElement;
            const enter = target.requestFullscreen || target.webkitRequestFullscreen;
            await enter.call(target);
            monitorState.focusFallback = false;
        }
    } catch {
        if (wall && !active) {
            monitorState.focusFallback = true;
            setMonitorStatusMsg("浏览器未允许全屏，已切换为专注模式。", false);
        } else {
            window.alert("浏览器未能切换全屏，可从浏览器菜单切换。");
        }
    }
    syncWebFullscreen();
    requestAnimationFrame(redrawActiveCharts);
}

function initGlobalInteractions() {
  document.addEventListener("fullscreenchange", syncWebFullscreen);
  document.addEventListener("webkitfullscreenchange", syncWebFullscreen);
  syncWebFullscreen();
  bindCanvasCrosshair(
    "inspectorChartCanvas",
    "inspector",
    () => inspectorState.renderMeta,
    (hit) => updateHoverTarget(inspectorState, hit),
    drawInspectorChart,
  );

  bindCanvasCrosshair(
    "stockChartCanvas",
    "modal",
    () => modalChartState.renderMeta,
    (hit) => updateHoverTarget(modalChartState, hit),
    drawModalChart,
  );

  window.addEventListener("resize", () => {
    if (inspectorState.data) {
      drawInspectorChart();
    }
    if (modalChartState.open && modalChartState.data) {
      drawModalChart();
    }
    if (activeWorkspace === "monitor") {
      redrawAllMonitorTiles();
    }
  });

  document.addEventListener("keydown", (ev) => {
    const tag = ev.target && ev.target.tagName ? ev.target.tagName.toUpperCase() : "";
    const isTyping = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
    const keyLower = String(ev.key || "").toLowerCase();

    if (ev.key === "Escape" && fullscreenElement()) {
      return;
    }
    if (modalChartState.open) {
      if (ev.key === "Escape") {
        closeChartModal();
        return;
      }
      if (ev.shiftKey) {
        if (ev.key === "ArrowLeft" || keyLower === "a") {
          ev.preventDefault();
          panKlineViewport("modal", 1);
          return;
        }
        if (ev.key === "ArrowRight" || keyLower === "d") {
          ev.preventDefault();
          panKlineViewport("modal", -1);
          return;
        }
        if (ev.key === "ArrowUp" || keyLower === "w") {
          ev.preventDefault();
          zoomKlineViewport("modal", 1);
          return;
        }
        if (ev.key === "ArrowDown" || keyLower === "s") {
          ev.preventDefault();
          zoomKlineViewport("modal", -1);
          return;
        }
      }
      if (ev.key === "+" || ev.key === "=") {
        zoomKlineViewport("modal", 1);
      } else if (ev.key === "-" || ev.key === "_") {
        zoomKlineViewport("modal", -1);
      } else if (ev.key === "0") {
        resetChartView("modal");
      } else if (ev.key === "ArrowLeft" || ev.key === "ArrowRight") {
        const curIdx = CHART_PERIODS.indexOf(modalChartState.period);
        if (curIdx >= 0) {
          const delta = ev.key === "ArrowRight" ? 1 : -1;
          const nextIdx = (curIdx + delta + CHART_PERIODS.length) % CHART_PERIODS.length;
          switchChartPeriod(CHART_PERIODS[nextIdx]);
        }
      }
      return;
    }

    if (ev.key === "Escape" && activeWorkspace === "monitor" && monitorState.focusFallback) {
      toggleWebFullscreen("monitor");
      return;
    }

    if (isTyping || ev.metaKey || ev.ctrlKey || ev.altKey) {
      return;
    }

    // 统一 K 线组合键（与 CardputerZero 一致：Shift+←/→/A/D 平移，Shift+↑/↓/W/S 缩放，0 复位）
    if (ev.shiftKey && (activeWorkspace === "dashboard" || activeWorkspace === "watchlist" || activeWorkspace === "monitor")) {
      const isMonitor = activeWorkspace === "monitor";
      if (ev.key === "ArrowLeft" || keyLower === "a") {
        ev.preventDefault();
        if (isMonitor) { panMonitorKlineWall(1); } else { panKlineViewport("inspector", 1); }
        return;
      }
      if (ev.key === "ArrowRight" || keyLower === "d") {
        ev.preventDefault();
        if (isMonitor) { panMonitorKlineWall(-1); } else { panKlineViewport("inspector", -1); }
        return;
      }
      if (ev.key === "ArrowUp" || keyLower === "w") {
        ev.preventDefault();
        if (isMonitor) { zoomMonitorKlineWall(1); } else { zoomKlineViewport("inspector", 1); }
        return;
      }
      if (ev.key === "ArrowDown" || keyLower === "s") {
        ev.preventDefault();
        if (isMonitor) { zoomMonitorKlineWall(-1); } else { zoomKlineViewport("inspector", -1); }
        return;
      }
    }

    if (ev.key === "0") {
      if (activeWorkspace === "monitor") {
        resetMonitorKlineWall();
      } else {
        resetChartView("inspector");
      }
      return;
    }

    const wsShortcuts = {
      1: "dashboard",
      2: "monitor",
      3: "watchlist",
      4: "trade",
      5: "import",
      6: "settings",
    };
    if (wsShortcuts[ev.key]) {
      switchWorkspace(wsShortcuts[ev.key]);
    } else if ((ev.key === "f" || ev.key === "F") && !ev.repeat && activeWorkspace === "monitor") {
      toggleWebFullscreen("monitor");
    }
  });
}

// 启动初始化
syncChartViewControls();
initOcrPasteAndDrop();
initGlobalInteractions();
loadHealth();
loadLedger();
loadMonitorConfig();
loadSnapshot();
loadSparklines();
loadOcrConfig();
loadClearedPositions();
loadMarketCacheStats();

setInterval(loadSnapshot, 4000);
setInterval(loadSparklines, 20000);
setInterval(() => {
  if (activeWorkspace === "monitor") {
    refreshMonitorWall(false);
  } else if ((activeWorkspace === "dashboard" || activeWorkspace === "watchlist") && inspectorState.symbol) {
    refreshInspectorChart(false);
  }
}, 25000);
