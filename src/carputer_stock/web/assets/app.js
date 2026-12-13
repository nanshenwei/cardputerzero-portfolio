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
const SIDEBAR_COLLAPSED_STORAGE_KEY = "carputerStock.sidebarCollapsed";
// 每个入口独立保存显示偏好，首次升级从原来共用的字段继承初始值。
const chartViewPrefs = (() => {
    let saved;
    try {
        saved = JSON.parse(window.localStorage.getItem(CHART_PREFS_STORAGE_KEY));
    } catch {
        saved = null;
    }
    const entries = {};
    for (const target of ["inspector", "modal", "monitor"]) {
        const prefs = saved?.[target] ?? saved;
        entries[target] = {
            yScale: normalizeYScaleOption(prefs?.yScale),
            yZoom: normalizeYZoomOption(prefs?.yZoom),
            snapCrosshair: prefs?.snapCrosshair !== false,
        };
    }
    return entries;
})();

const inspectorState = {
    symbol: "",
    period: "intraday",
    showMa: true,
    showCost: true,
    data: null,
    view: new ChartView(document.getElementById("inspectorChartCanvas"), drawInspectorChart, loadDailyChart),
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
    view: new ChartView(document.getElementById("stockChartCanvas"), drawModalChart, loadDailyChart),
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
        const view = target === "monitor" ? null : chartViewsFor(target)[0];
        syncYControls(group, view?.meta);
    }
    document.querySelectorAll("[data-snap-btn]").forEach(button => {
        const snap = chartViewPrefs[button.dataset.snapBtn].snapCrosshair;
        button.textContent = snap ? "吸附:开" : "吸附:关(自由)";
        button.classList.toggle("active", snap);
        button.classList.toggle("free-mode", !snap);
    });
}

function chartViewsFor(target) {
    if (target === "monitor") {
        return monitorState.tileViews.values();
    }
    return [target === "modal" ? modalChartState.view : inspectorState.view];
}

function applyChartAction(target, action) {
    for (const view of chartViewsFor(target)) {
        view.apply(action);
    }
}

function syncYControls(group, meta) {
    const prefs = chartViewPrefs[group.dataset.yControls];
    group.style.display = meta?.mode === "kline" ? "none" : "";
    const scale = meta?.yScale ?? prefs.yScale;
    const zoom = meta?.yZoom ?? prefs.yZoom;
    group.querySelectorAll("[data-yscale]").forEach(btn => {
        btn.classList.toggle("active", btn.dataset.yscale === scale);
    });
    const badge = group.querySelector("[data-yzoom-badge]");
    badge.textContent = `${zoom.toFixed(2)}×`;
    badge.style.display = Math.abs(zoom - 1) > 0.001 ? "inline-block" : "none";
}

function applyYPreferences(target, scale, zoom) {
    const prefs = chartViewPrefs[target];
    prefs.yScale = normalizeYScaleOption(scale);
    prefs.yZoom = normalizeYZoomOption(zoom);
    for (const chart of chartViewsFor(target)) {
        const view = intradayViews.get(chart.canvas);
        if (view) {
            delete view.yScale;
            delete view.yZoom;
            delete view.priceOffset;
        }
        chart.redraw();
    }
    saveChartViewPrefs();
    syncChartViewControls();
}

function setChartYScale(scale, button) {
    applyYPreferences(button.closest("[data-y-controls]").dataset.yControls, scale, 1);
}

function stepChartYZoom(dir, button) {
    const target = button.closest("[data-y-controls]").dataset.yControls;
    const meta = target === "monitor" ? null : chartViewsFor(target)[0].meta;
    const prefs = chartViewPrefs[target];
    const zoom = (meta?.yZoom ?? prefs.yZoom) * WHEEL_ZOOM_RATIO ** dir;
    applyYPreferences(target, meta?.yScale ?? prefs.yScale, zoom);
}

function toggleChartSnap(button) {
    const target = button.dataset.snapBtn;
    const prefs = chartViewPrefs[target];
    prefs.snapCrosshair = !prefs.snapCrosshair;
    saveChartViewPrefs();
    syncChartViewControls();
    for (const chart of chartViewsFor(target)) {
        chart.redraw();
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
    const themeLabel = nextTheme === "pixel" ? "像素终端风" : "专业暗色终端风";
    persistMonitorConfig({ web_theme: nextTheme }, `界面风格已切换为${themeLabel}`);
}

function setSidebarCollapsed(isCollapsed) {
    const shell = document.getElementById("appShell");
    const button = document.getElementById("sidebarToggle");
    const actionLabel = isCollapsed ? "展开侧栏" : "收起侧栏";

    shell.classList.toggle("nav-collapsed", isCollapsed);
    button.setAttribute("aria-expanded", String(!isCollapsed));
    button.setAttribute("aria-label", actionLabel);
    button.querySelector(".nav-text").textContent = actionLabel;
    button.title = actionLabel;
}

/** 读取当前浏览器的显示偏好，存储受限时使用页面默认的展开布局。 */
function restoreSidebarCollapse() {
    let isCollapsed;
    try {
        isCollapsed = window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY) === "true";
    } catch {
        return;
    }
    setSidebarCollapsed(isCollapsed);
}

/** 切换侧栏宽度并保存偏好，存储失败时保留当前页面的切换结果。 */
function toggleSidebarCollapse() {
    const shell = document.getElementById("appShell");
    const isCollapsed = !shell.classList.contains("nav-collapsed");
    setSidebarCollapsed(isCollapsed);

    try {
        window.localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE_KEY, String(isCollapsed));
    } catch {
        // 存储权限由浏览器控制，侧栏仍可在当前页面切换。
    }

    requestAnimationFrame(redrawActiveCharts);
}

function togglePrivacy() {
  privacyMode = !privacyMode;
    if (privacyMode) {
        for (const dialog of document.querySelectorAll(".chart-trade-dialog[open]")) {
            dialog.close();
        }
    }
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
  if (typeof renderPnlCalendar === "function" && calendarState.data) {
    renderPnlCalendar();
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
  const valid = ["dashboard", "calendar", "monitor", "watchlist", "trade", "import", "settings"];
  if (!valid.includes(wsName)) {
    return;
  }
  activeWorkspace = wsName;
    if (window.location.hash !== "#" + wsName) {
        window.history.replaceState(window.history.state, "", "#" + wsName);
    }
  document.querySelectorAll(".workspace").forEach((el) => {
    el.classList.toggle("active", el.id === `ws-${wsName}`);
  });
  document.querySelectorAll(".nav-item[data-ws]").forEach((btn) => {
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
            if (inspectorState.symbol) {
                refreshInspectorChart(false);
            }
        }, 30);
    } else if (wsName === "calendar") {
        loadPnlCalendar();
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

    rescheduleChartPoll();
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
  inspectorState.view.selectSeries();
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
  inspectorState.view.selectSeries();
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

const CHART_HEADER_IDS = {
    inspector: {
        title: "inspTitle",
        code: "inspCode",
        type: "inspType",
        cacheBadge: "inspCacheBadge",
        price: "inspPrice",
        chg: "inspChg",
        costWrap: "inspCostWrap",
        costHint: "inspCostHint",
        valGrid: "inspValGrid",
        sourceFoot: "inspSourceFoot",
    },
    modal: {
        title: "chartModalTitle",
        code: "chartModalCode",
        type: "chartModalType",
        cacheBadge: "chartModalCacheBadge",
        price: "chartModalPrice",
        chg: "chartModalChg",
        costWrap: "chartCostWrap",
        costHint: "chartModalCostHint",
        valGrid: "chartValGrid",
        sourceFoot: "chartSourceFoot",
    },
};

function renderChartHeaderPrice(ids, lastPrice, prevClose, decimals) {
    const priceEl = document.getElementById(ids.price);
    const chgEl = document.getElementById(ids.chg);
    if (!priceEl || !chgEl) {
        return;
    }

    if (Number.isFinite(lastPrice) && lastPrice > 0) {
        priceEl.textContent = lastPrice.toFixed(decimals);
        if (Number.isFinite(prevClose) && prevClose > 0) {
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
}

function fillChartHeaderFields(target, data) {
    const ids = CHART_HEADER_IDS[target];
    if (!ids || !data) {
        return;
    }

    const decimals = resolveChartPriceDecimals(data);
    const val = data.valuation || {};
    const isEtf = Boolean(data.security_type === "ETF");
    document.getElementById(ids.title).textContent = data.name || data.symbol || "--";
    document.getElementById(ids.code).textContent = data.symbol || "--";
    document.getElementById(ids.type).textContent = isEtf ? "ETF" : "A股";

    const cacheBadge = document.getElementById(ids.cacheBadge);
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
    renderChartHeaderPrice(ids, lastPrice, prevClose, decimals);

    const avgCost = Number(data.avg_cost_price);
    const hasCost = Number.isFinite(avgCost) && avgCost > 0;
    const costWrap = document.getElementById(ids.costWrap);
    const costHint = document.getElementById(ids.costHint);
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

    const gridEl = document.getElementById(ids.valGrid);
    if (gridEl) {
        gridEl.innerHTML = buildValuationCardsHtml(data);
    }
    const footEl = document.getElementById(ids.sourceFoot);
    if (footEl) {
        const srcLabel = data.source || "本地缓存";
        const timeText = data.fetched_at ? data.fetched_at.replace("T", " ").slice(0, 19) : "--";
        const errNote = data.error_message ? ` · ${data.error_message}` : "";
        footEl.textContent = `数据源：${srcLabel} · 更新：${timeText}${errNote}`;
    }
}

/** 4 秒行情快照返回后立即同步大图顶部现价与涨跌幅，避免落后于持仓/自选表格。 */
function syncChartHeaderFromSnapshot(target, symbol, chartData) {
    const ids = CHART_HEADER_IDS[target];
    if (!ids || !symbol || typeof lookupLiveItemBySymbol !== "function") {
        return;
    }

    const liveItem = lookupLiveItemBySymbol(symbol);
    if (!liveItem) {
        return;
    }

    const lastPrice = Number(liveItem.last_price);
    if (!Number.isFinite(lastPrice) || lastPrice <= 0) {
        return;
    }

    const fallbackPrev = chartData?.valuation?.prev_close ?? chartData?.prev_close ?? 0;
    const prevClose = Number(liveItem.prev_close_price ?? fallbackPrev);
    const isEtf = liveItem.security_type === "ETF" || chartData?.security_type === "ETF";
    renderChartHeaderPrice(ids, lastPrice, prevClose, isEtf ? 3 : 2);
}

function renderInspectorMeta(data) {
    fillChartHeaderFields("inspector", data);
}

function fetchChart(symbol, period, forceRefresh = false) {
    const query = new URLSearchParams({ symbol, period, force: forceRefresh ? "1" : "0" });
    return fetch(`/api/chart?${query}`);
}

function chartMatchesSelection(state) {
    return state.data?.symbol === state.symbol && state.data?.period === state.period;
}

/** 历史区与独立日 K 共用行情接口，由分时视野决定何时读取。 */
async function loadDailyChart(symbol) {
    const response = await fetchChart(symbol, "1D");
    const data = await response.json();
    if (!response.ok || !data.ok) {
        throw new Error(data.message || "日 K 数据读取失败");
    }
    return data;
}

function drawInspectorChart() {
    const canvas = document.getElementById("inspectorChartCanvas");
    if (!canvas || !chartMatchesSelection(inspectorState)) {
        return;
    }
    const view = inspectorState.view;
    const meta = view.draw(inspectorState.data, {
        ...chartViewPrefs.inspector,
        showMa: inspectorState.showMa,
        showCost: inspectorState.showCost,
        privacyMode,
        isPixelTheme: isWebPixelTheme(),
    });
    if (!meta) {
        return;
    }
    syncYControls(document.querySelector('[data-y-controls="inspector"]'), meta);
    syncKlineToolbar(document.getElementById("inspKlineRangeGroup"), view);
    setInspectorOverlay(meta.empty ? meta.emptyMessage : "");
    document.getElementById("inspReadout").innerHTML = meta.readoutHtml || "--";
    document.getElementById("inspLegend").innerHTML = meta.legendHtml || "";
}

async function refreshInspectorChart(forceRefresh) {
    if (!inspectorState.symbol) {
        return;
    }
    const seq = ++inspectorState.reqSeq;
    const sameSeries = chartMatchesSelection(inspectorState);
    const hasVisibleChart = sameSeries && Boolean(inspectorState.view.meta) && !inspectorState.view.meta.empty;
    if (forceRefresh || !hasVisibleChart) {
        setInspectorOverlay(forceRefresh ? "正在强制刷新走势..." : "加载走势数据中...");
    }
    try {
        const res = await fetchChart(inspectorState.symbol, inspectorState.period, forceRefresh);
        const data = await res.json();
        if (seq !== inspectorState.reqSeq) {
            return;
        }
        if (!res.ok || !data.ok) {
            if (forceRefresh || !hasVisibleChart) {
                setInspectorOverlay(data.message || "走势数据获取失败");
            }
            return;
        }
        inspectorState.data = data;
        renderInspectorMeta(data);
        drawInspectorChart();
    } catch (err) {
        if (seq === inspectorState.reqSeq && (forceRefresh || !hasVisibleChart)) {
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
  modalChartState.view.selectSeries(true);
  modalChartState.data = null;

  document.getElementById("chartToggleMa").checked = modalChartState.showMa;
  document.getElementById("chartToggleCost").checked = modalChartState.showCost;
  syncModalPeriodBtns();
  document.getElementById("chartModalBackdrop").classList.add("open");
  document.body.style.overflow = "hidden";
  setModalOverlay("加载走势数据中...");
  refreshActiveChart(false);
  rescheduleChartPoll();
}

function closeChartModal() {
  if (fullscreenElement() === document.getElementById("chartModalBackdrop")) {
    toggleWebFullscreen("chart");
  }
  modalChartState.open = false;
  modalChartState.view.hover = null;
  document.getElementById("chartModalBackdrop").classList.remove("open");
  document.body.style.overflow = "";
  refreshVisibleChart(false);
  rescheduleChartPoll();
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
  modalChartState.view.selectSeries();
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
    fillChartHeaderFields("modal", data);
}

function drawModalChart() {
    const canvas = document.getElementById("stockChartCanvas");
    if (!canvas || !modalChartState.open || !chartMatchesSelection(modalChartState)) {
        return;
    }
    const view = modalChartState.view;
    const meta = view.draw(modalChartState.data, {
        ...chartViewPrefs.modal,
        showMa: modalChartState.showMa,
        showCost: modalChartState.showCost,
        privacyMode,
        isPixelTheme: isWebPixelTheme(),
    });
    if (!meta) {
        return;
    }
    syncYControls(document.querySelector('[data-y-controls="modal"]'), meta);
    syncKlineToolbar(document.getElementById("modalKlineRangeGroup"), view);
    setModalOverlay(meta.empty ? meta.emptyMessage : "");
    document.getElementById("chartReadout").innerHTML = meta.readoutHtml || "--";
    document.getElementById("chartLegend").innerHTML = meta.legendHtml || "";
}

async function refreshActiveChart(forceRefresh) {
    if (!modalChartState.open || !modalChartState.symbol) {
        return;
    }
    const seq = ++modalChartState.reqSeq;
    const sameSeries = chartMatchesSelection(modalChartState);
    const hasVisibleChart = sameSeries && Boolean(modalChartState.view.meta) && !modalChartState.view.meta.empty;
    if (forceRefresh || !hasVisibleChart) {
        setModalOverlay(forceRefresh ? "正在强制刷新最新走势..." : "加载走势数据中...");
    }
    try {
        const res = await fetchChart(modalChartState.symbol, modalChartState.period, forceRefresh);
        const data = await res.json();
        if (seq !== modalChartState.reqSeq || !modalChartState.open) {
            return;
        }
        if (!res.ok || !data.ok) {
            if (forceRefresh || !hasVisibleChart) {
                setModalOverlay(data.message || "走势数据获取失败");
            }
            return;
        }
        modalChartState.data = data;
        renderModalMeta(data);
        drawModalChart();
    } catch (err) {
        if (seq === modalChartState.reqSeq && modalChartState.open && (forceRefresh || !hasVisibleChart)) {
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
      ? `正在请求行情服务...（上次回复 ${linkLedState.lastOkTimeStr}）`
      : "正在请求行情服务...";
    return;
  }

  if (status === "ok") {
    linkLedState.consecutiveErrors = 0;
    linkLedState.lastOkTimeStr = formatLocalClockNow();
    linkLedState.lastLatencyMs = typeof info.rtt === "number" ? info.rtt : null;
    el.classList.add("is-ok");
    const rttText = linkLedState.lastLatencyMs !== null ? ` (${linkLedState.lastLatencyMs}ms)` : "";
    const genText = info.generatedAt ? ` · 快照 ${String(info.generatedAt).slice(11, 19)}` : "";
    el.title = `已连接行情服务 · 最近回复 ${linkLedState.lastOkTimeStr}${rttText}${genText}`;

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
    el.title = `行情服务通信异常（${reason}，连续失败 ${linkLedState.consecutiveErrors} 次）${lastText}`;
    return;
  }

  el.classList.add("is-idle");
  el.title = "正在连接行情服务...";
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

    const wasActiveSession = isActiveTradingSession(latestSnapshot);
    latestSnapshot = data;
    renderTopHud(data);
    renderPositionsView();
    renderWatchlistView();
    if (typeof syncCalendarWithLiveSnapshot === "function") {
        syncCalendarWithLiveSnapshot(data);
    }
    if (modalChartState.open && modalChartState.symbol) {
        syncChartHeaderFromSnapshot("modal", modalChartState.symbol, modalChartState.data);
    }
    if (inspectorState.symbol && (activeWorkspace === "dashboard" || activeWorkspace === "watchlist")) {
        syncChartHeaderFromSnapshot("inspector", inspectorState.symbol, inspectorState.data);
    }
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
    if (isActiveTradingSession(data) !== wasActiveSession) {
        rescheduleAutoRefresh();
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
  document.getElementById("sScreenScheduleKeepOn").value = rs.screen_schedule_keep_on === false ? "false" : "true";
  document.getElementById("sBacklightTakeover").value = rs.backlight_takeover ? "true" : "false";
  document.getElementById("sBacklightActive").value = rs.backlight_active_percent ?? 80;
  document.getElementById("sBacklightDim").value = rs.backlight_dim_percent ?? 15;
  document.getElementById("sBacklightTimeout").value = rs.backlight_idle_timeout_seconds ?? 300;
  document.getElementById("sZeropowerTakeover").value = rs.zeropower_takeover === false ? "false" : "true";
  document.getElementById("sUiStyle").value = rs.ui_style || "terminal";
  document.getElementById("sChartDefaultPeriod").value = rs.chart_default_period || "intraday";
  document.getElementById("sChartShowMa").value = rs.chart_show_ma === false ? "false" : "true";
  document.getElementById("sChartShowCostLine").value = rs.chart_show_cost_line === false ? "false" : "true";
  rescheduleAutoRefresh();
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
    refreshVisibleChart(false);
  }, 600);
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
  document.querySelectorAll("[data-kline-toolbar]").forEach(group => {
      mountKlineToolbar(group, action => applyChartAction(group.dataset.klineToolbar, action));
  });

  window.addEventListener("resize", () => {
    if (inspectorState.data) {
      drawInspectorChart();
    }
    if (modalChartState.open && modalChartState.data) {
      drawModalChart();
    }
  });

  document.addEventListener("keydown", (ev) => {
    const tag = ev.target && ev.target.tagName ? ev.target.tagName.toUpperCase() : "";
    const isTyping = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
    if (ev.key === "Escape") {
        if (fullscreenElement()) {
            return;
        }
        if (modalChartState.open) {
            closeChartModal();
            return;
        }
        if (activeWorkspace === "monitor" && monitorState.focusFallback) {
            toggleWebFullscreen("monitor");
            return;
        }
    }
    if (isTyping || ev.metaKey || ev.ctrlKey || ev.altKey) {
        return;
    }

    const modal = modalChartState.open;
    const chartWorkspace = ["dashboard", "watchlist", "monitor"].includes(activeWorkspace);
    const action = chartShortcut(ev, modal);
    if (action && (modal || chartWorkspace)) {
        ev.preventDefault();
        const target = modal ? "modal" : activeWorkspace === "monitor" ? "monitor" : "inspector";
        applyChartAction(target, action);
        return;
    }
    if (modal) {
        if (ev.key === "ArrowLeft" || ev.key === "ArrowRight") {
            const index = CHART_PERIODS.indexOf(modalChartState.period);
            const delta = ev.key === "ArrowRight" ? 1 : -1;
            switchChartPeriod(CHART_PERIODS[(index + delta + CHART_PERIODS.length) % CHART_PERIODS.length]);
        }
        return;
    }

    const wsShortcuts = {
      1: "dashboard",
      2: "calendar",
      3: "monitor",
      4: "watchlist",
      5: "trade",
      6: "import",
      7: "settings",
    };
    if (wsShortcuts[ev.key]) {
      switchWorkspace(wsShortcuts[ev.key]);
    } else if ((ev.key === "f" || ev.key === "F") && !ev.repeat && activeWorkspace === "monitor") {
      toggleWebFullscreen("monitor");
    }
  });
}

const MIN_TRADING_POLL_MS = 1500;
const MAX_TRADING_POLL_MS = 15000;
const DEFAULT_TRADING_POLL_MS = 3000;
const IDLE_SNAPSHOT_POLL_MS = 15000;
const IDLE_CHART_POLL_MS = 30000;
const HIDDEN_SNAPSHOT_POLL_MS = 15000;
const TRADING_SPARKLINE_POLL_MS = 10000;
const IDLE_SPARKLINE_POLL_MS = 60000;

const autoRefreshTimers = {
    snapshot: null,
    chart: null,
    sparkline: null,
};
const autoRefreshLoopTokens = {
    snapshot: 0,
    chart: 0,
    sparkline: 0,
};

function isActiveTradingSession(snapshot) {
    if (!snapshot || !snapshot.session_state) {
        return true;
    }
    return snapshot.session_state === "TRADING" || snapshot.session_state === "CALL_AUCTION";
}

function resolveTradingPollMs() {
    const rawSeconds = Number(latestLedger?.runtime_settings?.trading_poll_seconds);
    if (!Number.isFinite(rawSeconds) || rawSeconds <= 0) {
        return DEFAULT_TRADING_POLL_MS;
    }
    return Math.max(MIN_TRADING_POLL_MS, Math.min(MAX_TRADING_POLL_MS, Math.round(rawSeconds * 1000)));
}

/** 按交易时段、后台轮询配置与页面可见性计算各通道轮询间隔（毫秒）。 */
function resolveRefreshIntervals(snapshot, isHidden) {
    const tradingMs = resolveTradingPollMs();
    if (isHidden) {
        return {
            snapshotMs: Math.max(HIDDEN_SNAPSHOT_POLL_MS, tradingMs),
            singleChartMs: Math.max(IDLE_CHART_POLL_MS, tradingMs),
            monitorWallMs: Math.max(IDLE_CHART_POLL_MS, tradingMs),
            sparklineMs: IDLE_SPARKLINE_POLL_MS,
        };
    }

    if (isActiveTradingSession(snapshot)) {
        return {
            snapshotMs: tradingMs,
            singleChartMs: tradingMs,
            monitorWallMs: tradingMs,
            sparklineMs: TRADING_SPARKLINE_POLL_MS,
        };
    }

    return {
        snapshotMs: IDLE_SNAPSHOT_POLL_MS,
        singleChartMs: IDLE_CHART_POLL_MS,
        monitorWallMs: IDLE_CHART_POLL_MS,
        sparklineMs: IDLE_SPARKLINE_POLL_MS,
    };
}

/** 仅刷新当前最前排可见的走势视图：放大弹窗优先，其次监控墙或右侧联动大图。 */
function refreshVisibleChart(forceRefresh = false) {
    if (modalChartState.open && modalChartState.symbol) {
        return refreshActiveChart(forceRefresh);
    }
    if (activeWorkspace === "monitor") {
        return refreshMonitorWall(forceRefresh);
    }
    if ((activeWorkspace === "dashboard" || activeWorkspace === "watchlist") && inspectorState.symbol) {
        return refreshInspectorChart(forceRefresh);
    }
    return Promise.resolve();
}

function resolveActiveChartDelayMs() {
    const intervals = resolveRefreshIntervals(latestSnapshot, Boolean(document.hidden));
    const isSingleChart = modalChartState.open || activeWorkspace !== "monitor";
    return isSingleChart ? intervals.singleChartMs : intervals.monitorWallMs;
}

/** 串行调度轮询任务，单次完成后再计时下一次，避免慢网络下请求堆积重叠。 */
function startPollLoop(key, runTask, resolveDelayMs) {
    if (autoRefreshTimers[key]) {
        clearTimeout(autoRefreshTimers[key]);
        autoRefreshTimers[key] = null;
    }
    const token = ++autoRefreshLoopTokens[key];

    const scheduleNext = () => {
        if (token !== autoRefreshLoopTokens[key]) {
            return;
        }
        autoRefreshTimers[key] = setTimeout(async () => {
            autoRefreshTimers[key] = null;
            if (token !== autoRefreshLoopTokens[key]) {
                return;
            }
            try {
                await runTask();
            } finally {
                scheduleNext();
            }
        }, resolveDelayMs());
    };

    scheduleNext();
}

function rescheduleChartPoll() {
    startPollLoop("chart", () => refreshVisibleChart(false), resolveActiveChartDelayMs);
}

function rescheduleAutoRefresh() {
    startPollLoop(
        "snapshot",
        () => loadSnapshot(),
        () => resolveRefreshIntervals(latestSnapshot, Boolean(document.hidden)).snapshotMs,
    );
    rescheduleChartPoll();
    startPollLoop(
        "sparkline",
        () => loadSparklines(),
        () => resolveRefreshIntervals(latestSnapshot, Boolean(document.hidden)).sparklineMs,
    );
}

document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
        loadSnapshot();
        loadSparklines();
        refreshVisibleChart(false);
    }
    rescheduleAutoRefresh();
});

// 启动初始化
restoreSidebarCollapse();
syncChartViewControls();
initOcrPasteAndDrop();
initGlobalInteractions();
if (window.location.hash) {
    switchWorkspace(window.location.hash.slice(1));
}
loadHealth();
loadLedger();
loadMonitorConfig();
loadSnapshot();
loadSparklines();
loadOcrConfig();
loadClearedPositions();
loadMarketCacheStats();
rescheduleAutoRefresh();
