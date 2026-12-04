/* carputerStock 原生高 DPI Canvas 图表引擎（列表行内迷你分时 + 监控墙走势格 + 详情大图） */

const CHART_PERIODS = ["intraday", "1D", "1W", "1M", "5m", "15m", "30m", "60m"];
const PERIOD_LABELS = {
  intraday: "分时",
  "1D": "日K",
  "1W": "周K",
  "1M": "月K",
  "5m": "5m",
  "15m": "15m",
  "30m": "30m",
  "60m": "60m",
};

function escapeHtml(raw) {
  return String(raw ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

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
    return `<span class="muted">--</span><div class="sub">额 ${amt}</div>`;
  }
  const pe = fmtOptNum(item.pe_dynamic, 1);
  const pb = fmtOptNum(item.pb, 2);
  const peHtml = pe === "--" ? '<span class="muted">--</span>' : pe;
  return `${peHtml}<div class="sub">PB ${pb}</div>`;
}

function resolveChartPriceDecimals(data) {
  return data && data.security_type === "ETF" ? 3 : 2;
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
    return INTRADAY_SESSION_SLOTS;
}

function slotToMinute(slot) {
    const s = Math.max(0, Math.min(INTRADAY_SESSION_SLOTS, Math.round(Number(slot) || 0)));
    const totalMins = s <= 120 ? 9 * 60 + 30 + s : 13 * 60 + (s - 120);
    const hh = String(Math.floor(totalMins / 60)).padStart(2, "0");
    const mm = String(totalMins % 60).padStart(2, "0");
    return `${hh}:${mm}`;
}

function normalizeYScaleOption(raw) {
  const clean = String(raw || "auto").trim();
  return ["auto", "5", "10", "20"].includes(clean) ? clean : "auto";
}

function normalizeYZoomOption(raw) {
  const num = Number(raw);
  if (!Number.isFinite(num) || num <= 0) {
    return 1;
  }
  return Math.max(0.25, Math.min(4.0, num));
}

const tradePalettes = new Map();

function tradePalette() {
    const root = document.documentElement;
    const theme = root.dataset.webTheme;
    if (!tradePalettes.has(theme)) {
        const style = getComputedStyle(root);
        const palette = {};
        for (const key of ["up", "down", "bg", "text", "card", "font-mono"]) {
            palette[key] = style.getPropertyValue("--" + key).trim();
        }
        tradePalettes.set(theme, palette);
    }
    return tradePalettes.get(theme);
}

/** 细虚线画到标签中心，标签盖住落在自身内部的线段。 */
function drawTradeMarkerLeader(ctx, anchor, labelX, labelY, color) {
    // 买卖标签横移避让时引线可能倾斜，两个主题都使用支持斜线的 Canvas 虚线。
    drawDashedLine(ctx, anchor.x, anchor.y, labelX, labelY, color, [3, 3], false);
    ctx.fillStyle = color;
    ctx.fillRect(Math.round(anchor.x) - 1, Math.round(anchor.y) - 1, 2, 2);
}

/** 标签优先落在参考位置下方（买入）或上方（卖出），空间不足时换边。 */
function tradeMarkerLabelY(layout, referenceY, height, gap, buy) {
    const preferredSpace = buy ? layout.mainBottom - referenceY : referenceY - layout.mainTop;
    const oppositeSpace = layout.mainH - preferredSpace;
    const usePreferredSide = preferredSpace >= height + gap || preferredSpace >= oppositeSpace;
    const preferredDirection = buy ? 1 : -1;
    const direction = usePreferredSide ? preferredDirection : -preferredDirection;
    const halfHeight = height / 2;
    const labelY = referenceY + direction * (halfHeight + gap);
    return Math.max(layout.mainTop + halfHeight, Math.min(layout.mainBottom - halfHeight, labelY));
}

/** 定位结果中的 labelBaseY 对应成交位置，anchorY 对应可连接的行情曲线或 K 线。 */
function drawTradeMarkers(ctx, data, layout, options, locate, visibleDays) {
    const hits = [];
    const minMarkerWidth = 3;
    const markerWidthLimit = options.tradeMarkerWidthLimit ?? Infinity;
    if (options.privacyMode || !data.trade_markers?.length || markerWidthLimit < minMarkerWidth) {
        return hits;
    }
    ctx.save();
    const palette = tradePalette();
    ctx.font = "bold 11px " + palette["font-mono"];
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const summaries = new Map();
    const markersByTimeX = new Map();
    const sizeScale = Math.max(1, Math.min(1.35, layout.mainH / 280));
    const zoomBoost = 0.24 * Math.log2(Math.max(1, options.tradeMarkerZoom ?? 1));
    const markerScale = Math.min(1.8, sizeScale + zoomBoost);
    const markerHeight = Math.min(Math.round(12 * markerScale), layout.mainH);
    const halfMarkerHeight = markerHeight / 2;
    const leaderGap = Math.round(6 * markerScale);
    const labelGap = 2;
    const right = layout.padLeft + layout.plotW;

    // 拼接视图中的引线和锚点也不能画到另一侧。独立的日期摘要在裁剪之外。
    ctx.save();
    ctx.font = `bold ${Math.round(11 * markerScale)}px ${palette["font-mono"]}`;
    ctx.beginPath();
    ctx.rect(layout.padLeft, layout.mainTop, layout.plotW, layout.mainH);
    ctx.clip();
    for (const group of data.trade_markers || []) {
        if (!group.fills?.length) {
            continue;
        }
        const buy = group.side === "BUY";
        const color = buy ? palette.up : palette.down;
        if (!group.anchor) {
            const day = group.fills[0].day;
            if (layout.showTradeSummary !== false && visibleDays.has(day)) {
                if (!summaries.has(day)) {
                    summaries.set(day, []);
                }
                summaries.get(day).push(group);
            }
            continue;
        }
        const point = locate(group);
        if (!point || !Number.isFinite(point.x) || !Number.isFinite(point.labelBaseY)) {
            continue;
        }

        const timeX = Math.max(layout.padLeft, Math.min(right, point.x));
        const baseY = Math.max(layout.mainTop, Math.min(layout.mainBottom, point.labelBaseY));
        const glyph = (buy ? "B" : "S") + (point.edge || "");
        const baseWidth = Math.min(point.edge ? 24 : 14, point.spacing);
        const scaledWidth = Math.max(minMarkerWidth, Math.round(baseWidth * markerScale));
        const width = Math.min(markerWidthLimit, layout.plotW, scaledWidth);
        const minLabelX = layout.padLeft + width / 2;
        const maxLabelX = right - width / 2;
        let x = Math.min(maxLabelX, Math.max(minLabelX, timeX));
        let y = tradeMarkerLabelY(layout, baseY, markerHeight, leaderGap, buy);
        const anchorVisible = Number.isFinite(point.anchorY) &&
            point.anchorY >= layout.mainTop && point.anchorY <= layout.mainBottom;
        const anchor = anchorVisible ? { x: timeX, y: point.anchorY } : null;
        if (anchor && Math.abs(anchor.y - y) < halfMarkerHeight + leaderGap) {
            // 成交价附近的标签可能盖住曲线端点，贴近时按曲线位置重新让开一个间距。
            y = tradeMarkerLabelY(layout, anchor.y, markerHeight, leaderGap, buy);
        }

        // 同一时刻的买卖标签可能都避到同一边，横移第二个以露出两种方向。
        const previous = markersByTimeX.get(timeX);
        if (previous && Math.abs(previous.y - y) < markerHeight) {
            const separation = (previous.width + width) / 2 + labelGap;
            if (previous.x + separation <= maxLabelX) {
                x = previous.x + separation;
            } else if (previous.x - separation >= minLabelX) {
                x = previous.x - separation;
            }
        }

        if (anchor) {
            drawTradeMarkerLeader(ctx, anchor, x, y, color);
        }
        ctx.fillStyle = color;
        ctx.fillRect(x - width / 2, y - halfMarkerHeight, width, markerHeight);
        if (width >= 8 && markerHeight >= 10 && ctx.measureText(glyph).width <= width) {
            ctx.fillStyle = palette.bg;
            ctx.fillText(glyph, x, y);
        }
        const hit = { x, y, width, height: markerHeight, groups: [group] };
        if (anchor) {
            hit.anchorPoint = anchor;
        }
        hits.push(hit);
        markersByTimeX.set(timeX, hit);
    }
    ctx.restore();

    if (summaries.size) {
        const groups = Array.from(summaries.values()).flat();
        const directions = [...new Set(groups.map(group => group.side === "BUY" ? "买" : "卖"))].join("/");
        const dates = [...summaries.keys()];
        const dateLabel = dates.length === 1 ? dates[0].slice(5) : `${dates.length}日`;
        const label = `${dateLabel} ${directions}·按日汇总`;
        const width = ctx.measureText(label).width + 8;
        if (width <= markerWidthLimit) {
            const x = layout.padLeft + layout.plotW / 2;
            const y = layout.mainTop - 10;
            ctx.fillStyle = palette.card;
            ctx.fillRect(x - width / 2, y - 7, width, 14);
            ctx.fillStyle = palette.text;
            ctx.fillText(label, x, y);
            hits.push({ x, y, width, height: 14, groups });
        }
    }
    ctx.restore();
    return hits;
}

function tradeHitAt(hits, point, allowAnchor = true) {
    if (!point || !hits) {
        return null;
    }
    const groups = new Set();
    const anchorHitRadius = 3;
    let closest = null;
    let best = Infinity;
    for (const hit of hits) {
        const dx = Math.abs(point.relX - hit.x);
        const dy = Math.abs(point.relY - hit.y);
        const insideLabel = dx <= hit.width / 2 + 1 && dy <= hit.height / 2 + 1;
        const labelDistance = insideLabel ? dx * dx + dy * dy : Infinity;
        const anchor = allowAnchor ? hit.anchorPoint : null;
        const anchorDistance = anchor ? (point.relX - anchor.x) ** 2 + (point.relY - anchor.y) ** 2 : Infinity;
        const hitAnchor = anchorDistance <= anchorHitRadius ** 2;
        const distance = Math.min(labelDistance, hitAnchor ? anchorDistance : Infinity);
        if (Number.isFinite(distance)) {
            for (const group of hit.groups) {
                groups.add(group);
            }
            if (distance < best) {
                closest = hit;
                best = distance;
            }
        }
    }
    return closest && { ...closest, groups: [...groups] };
}

function chartTradeHit(meta, point) {
    if (meta?.mode === "intraday" && point && !isIntradayRegion(meta, point.relX)) {
        return null;
    }
    const layout = meta?.layout;
    const insidePlot = Boolean(point && layout &&
        point.relX >= layout.padLeft && point.relX <= layout.padLeft + layout.plotW &&
        point.relY >= layout.mainTop && point.relY <= layout.mainBottom);
    return tradeHitAt(meta?.tradeHits, point, insidePlot);
}

function tradeDetailText(groups) {
    return groups.map(group => {
        const side = group.side === "BUY" ? "买入" : "卖出";
        const head = `${side} ${group.quantity} 股 · ${group.fills.length} 笔 · 加权均价 ${group.average_price} 元`;
        const lines = group.fills.map(fill =>
            `${fill.day} ${fill.time || "时间未记录"}　${fill.quantity} 股 × ${fill.price} 元`);
        return [head, ...lines].join("\n");
    }).join("\n");
}

function openTradeDetail(groups) {
    const dialog = document.createElement("dialog");
    dialog.className = "chart-trade-dialog";
    dialog.setAttribute("aria-label", "逐笔成交明细");
    const close = document.createElement("button");
    close.textContent = "关闭成交明细";
    close.addEventListener("click", () => {
        dialog.close();
    });
    dialog.addEventListener("keydown", event => {
        event.stopPropagation();
    });
    dialog.addEventListener("close", () => {
        dialog.remove();
    }, { once: true });
    const body = document.createElement("pre");
    body.textContent = tradeDetailText(groups);
    dialog.append(close, body);
    (document.fullscreenElement || document.body).appendChild(dialog);
    dialog.showModal();
    return dialog;
}

function sparkTradeHit(event, canvas) {
    const rect = canvas.getBoundingClientRect();
    return tradeHitAt(canvas.tradeHits, {
        relX: (event.clientX - rect.left) * 96 / rect.width,
        relY: (event.clientY - rect.top) * 26 / rect.height,
    });
}

function onSparkClick(event, canvas) {
    event.stopPropagation();
    const hit = sparkTradeHit(event, canvas);
    if (hit) {
        openTradeDetail(hit.groups);
    } else {
        openChartModal(canvas.dataset.symbol, "intraday");
    }
}

/** 一个交互画布一个实例；宿主提供重绘回调并持有实例，行情刷新不重建视图。 */
class ChartView {
    /** 可选 loadDailyChart 接收规范证券代码，返回同标的含 bars 的日 K 快照，失败时拒绝 Promise。 */
    constructor(canvas, redraw, loadDailyChart) {
        this.canvas = canvas;
        this.redraw = redraw;
        this.loadDailyChart = loadDailyChart;
        this.meta = null;
        this.hover = null;
        this.visibleBars = null;
        this.panOffset = 0;
        this.snapCrosshair = true;
        bindChartNavigation(this);
        this.bindCrosshair();
    }

    draw(data, options) {
        if (options.privacyMode && this.tradeDialog?.open) {
            this.tradeDialog.close();
        }
        this.snapCrosshair = options.snapCrosshair !== false;
        const intradayView = data?.period === "intraday" ? getIntradayView(this.canvas, data) : null;
        const meta = drawChartCanvas(this.canvas, data, {
            ...options,
            intradayView,
            hoverIdx: this.hover?.idx ?? -1,
            hoverActive: Boolean(this.hover),
            hoverX: this.hover?.relX,
            hoverY: this.hover?.relY,
            klineVisibleBars: this.visibleBars,
            klinePanOffset: this.panOffset,
        });
        this.meta = meta;
        this.showTradeDetail(chartTradeHit(meta, this.hover));
        this.canvas.classList.toggle("chart-pannable", Boolean(meta?.layout));
        if (meta?.mode === "kline") {
            this.panOffset = meta.panOffset;
        }
        return meta;
    }

    showTradeDetail(hit) {
        if (!hit) {
            if (this.tradeTip) {
                this.tradeTip.hidden = true;
            }
            return;
        }
        if (!this.tradeTip) {
            this.tradeTip = document.createElement("div");
            this.tradeTip.className = "chart-trade-tip";
            this.tradeTip.setAttribute("role", "tooltip");
            this.canvas.parentElement.appendChild(this.tradeTip);
        }
        const { w, h } = this.meta.layout;
        const groupsChanged = this.tipGroups?.length !== hit.groups.length
            || hit.groups.some((group, index) => group !== this.tipGroups[index]);
        const position = [w, h, hit.x, hit.y].join(",");
        if (!groupsChanged && this.tipPosition === position && !this.tradeTip.hidden) {
            return;
        }
        if (groupsChanged) {
            this.tradeTip.textContent = tradeDetailText(hit.groups) + "\n点击查看完整明细";
            this.tipGroups = hit.groups;
        }
        this.tradeTip.hidden = false;
        this.tipPosition = position;
        const tipHeight = this.tradeTip.offsetHeight;
        const left = Math.max(2, Math.min(w - this.tradeTip.offsetWidth - 2, hit.x + 10));
        const top = hit.y + 12 + tipHeight <= h ? hit.y + 12 : hit.y - tipHeight - 8;
        this.tradeTip.style.left = left + "px";
        this.tradeTip.style.top = Math.max(2, top) + "px";
    }

    selectSeries(resetZoom = false) {
        if (this.tradeDialog?.open) {
            this.tradeDialog.close();
        }
        this.showTradeDetail(null);
        this.hover = null;
        this.meta = null;
        this.panOffset = 0;
        if (resetZoom) {
            this.visibleBars = null;
            intradayViews.delete(this.canvas);
        }
    }

    setKlineWindow(count, pan) {
        this.visibleBars = count;
        this.panOffset = pan;
        this.redraw();
    }

    /** 拖入历史区时按需加载。请求结果只更新发起请求的标的和交易日视野。 */
    async loadIntradayHistory(view) {
        if (!this.loadDailyChart || view.history || view.historyLoading || Date.now() < (view.historyRetryAt ?? 0)) {
            return;
        }

        view.historyLoading = true;
        try {
            const daily = await this.loadDailyChart(view.symbol);
            view.history = historicalDailyBars(daily, view);
        } catch {
            view.historyRetryAt = Date.now() + HISTORY_RETRY_MS;
        } finally {
            view.historyLoading = false;
        }

        const wasViewingHistory = view.position < 0;
        if (wasViewingHistory) {
            view.position = Math.max(earliestTimelinePosition(view), view.position);
        }
        const isCurrentView = this.meta?.mode === "intraday" && intradayViews.get(this.canvas) === view;
        if (this.canvas.isConnected && isCurrentView && wasViewingHistory) {
            this.redraw();
        }
    }

    apply(action) {
        const meta = this.meta;
        if (action === "reset") {
            if (meta?.mode === "intraday") {
                resetIntradayView(this.canvas);
                this.redraw();
            } else {
                this.setKlineWindow(null, 0);
            }
            return;
        }
        if (meta?.mode !== "kline" || meta.empty) {
            return;
        }
        const count = meta.visibleCount;
        if (action === "earlier" || action === "later") {
            const step = Math.max(2, Math.round(count / 4));
            const next = meta.panOffset + (action === "earlier" ? step : -step);
            const pan = Math.max(0, Math.min(meta.maxPan, next));
            if (pan !== meta.panOffset) {
                this.setKlineWindow(this.visibleBars, pan);
            }
        } else if (action === "zoomIn" || action === "zoomOut") {
            const zoomIn = action === "zoomIn";
            let next = Math.round(count * (zoomIn ? 0.75 : 1.35));
            if (next === count) {
                next += zoomIn ? -2 : 2;
            }
            next = Math.max(Math.min(12, meta.totalBars), Math.min(meta.totalBars, next));
            this.setKlineWindow(next, Math.min(meta.panOffset, meta.totalBars - next));
        }
    }

    updateHover(point) {
        const hit = point && hitTestChartPointer(this.canvas, this.meta, point.clientX, point.clientY);
        const next = hit?.active ? hit : null;
        const previous = this.hover;
        this.hover = next;
        this.showTradeDetail(chartTradeHit(this.meta, next));
        // 吸附模式按数据点重绘，自由模式按画布像素重绘。
        const indexChanged = previous?.idx !== next?.idx;
        const moved = previous && next && (Math.round(previous.relX) !== Math.round(next.relX)
            || Math.round(previous.relY) !== Math.round(next.relY));
        if (indexChanged || (!this.snapCrosshair && moved)) {
            this.redraw();
        }
    }

    bindCrosshair() {
        const canvas = this.canvas;
        let press = null;
        canvas.addEventListener("pointerdown", event => {
            press = event.isPrimary && event.button === 0 ? [event.clientX, event.clientY] : null;
        });
        canvas.addEventListener("pointercancel", () => {
            press = null;
        });
        canvas.addEventListener("click", event => {
            if (press && Math.hypot(press[0] - event.clientX, press[1] - event.clientY) <= 4) {
                const point = hitTestChartPointer(canvas, this.meta, event.clientX, event.clientY);
                const hit = chartTradeHit(this.meta, point);
                if (hit) {
                    this.tradeDialog = openTradeDetail(hit.groups);
                }
            }
            press = null;
        });
        canvas.addEventListener("mousemove", event => {
            if (!canvas.classList.contains("chart-dragging")) {
                this.updateHover(event);
            }
        });
        canvas.addEventListener("mouseleave", () => {
            if (!canvas.classList.contains("chart-dragging")) {
                this.updateHover(null);
            }
        });
        // targetTouches 排除其他画布上的手指，抬起后仍跟踪本画布剩下的触点。
        const trackTouch = event => this.updateHover(event.targetTouches[0]);
        canvas.addEventListener("touchstart", trackTouch, { passive: true });
        canvas.addEventListener("touchmove", event => {
            if (event.targetTouches.length) {
                event.preventDefault();
                trackTouch(event);
            }
        }, { passive: false });
        canvas.addEventListener("touchend", trackTouch);
        canvas.addEventListener("touchcancel", () => this.updateHover(null));
    }
}

/** 工具栏和快捷键共用动作；页面只决定作用于一个画布还是整面监控墙。 */
function chartShortcut(event, modal) {
    const key = event.key.toLowerCase();
    if (event.shiftKey) {
        const arrows = { arrowleft: "earlier", a: "earlier", arrowright: "later", d: "later",
            arrowup: "zoomIn", w: "zoomIn", arrowdown: "zoomOut", s: "zoomOut" };
        if (arrows[key]) {
            return arrows[key];
        }
    }
    if (key === "0") {
        return "reset";
    }
    if (modal && ["+", "=", "-", "_"].includes(key)) {
        return key === "+" || key === "=" ? "zoomIn" : "zoomOut";
    }
    return null;
}

function mountKlineToolbar(group, dispatch) {
    const template = document.getElementById("klineToolbarTemplate");
    group.replaceChildren(template.content.cloneNode(true));
    group.addEventListener("click", event => {
        const button = event.target.closest("[data-chart-action]");
        if (button) {
            dispatch(button.dataset.chartAction);
        }
    });
}

function syncKlineToolbar(group, view) {
    const meta = view.meta;
    const show = meta?.mode === "kline" && !meta.empty;
    group.style.display = show ? "inline-flex" : "none";
    if (!show) {
        return;
    }
    const reset = group.querySelector('[data-chart-action="reset"]');
    const panned = meta.panOffset > 0;
    const custom = view.visibleBars !== null && meta.visibleCount !== meta.defaultVisible;
    reset.style.display = panned || custom ? "" : "none";
    reset.classList.toggle("active", panned);
    reset.textContent = panned ? `${meta.visibleCount}根 -${meta.panOffset} 复位` : `${meta.visibleCount}根 复位`;
}

// 每个画布独立保留分时视野，服务端轮询重绘时继续使用当前视野。
const intradayViews = new WeakMap();
const INTRADAY_SESSION_SLOTS = 240;
const INTRADAY_MIN_SPAN = 10;
const INTRADAY_MAX_SPAN = INTRADAY_SESSION_SLOTS * 2;
// 历史日 K 使用负槽位，每根占 3 槽，默认一整屏可显示 80 根。
const HISTORY_BAR_SLOTS = 3;
const HISTORY_MIN_SPAN = HISTORY_BAR_SLOTS * 3;
const HISTORY_DEFAULT_SPAN = INTRADAY_SESSION_SLOTS;
const MISSING_HISTORY_FRACTION = 0.25;
const CHART_DRAG_THRESHOLD_PX = 3;
const HISTORY_REVEAL_DRAG_PX = 12;
const TIME_TICK_SPACING_PX = 72;
const TIME_LABEL_GAP_PX = 4;
const HISTORY_RETRY_MS = 5000;
const WHEEL_ZOOM_RATIO = 1.02;
const CHART_MIN_PRICE = 0.0001;

/**
 * position 是视窗左缘相对开盘的位置，以一整屏绘图区宽为单位。
 * position >= 0 时仅分时可见，position <= -1 时仅历史可见，中间是拼接区。
 * minuteScaleSpan 与 historyScaleSpan 分别表示各侧铺满一整屏时的槽数。
 */
function getIntradayView(canvas, data) {
    let view = intradayViews.get(canvas);
    if (!view || view.symbol !== data.symbol || view.tradingDate !== data.trading_date) {
        view = {
            symbol: data.symbol, tradingDate: data.trading_date,
            position: 0, minuteScaleSpan: INTRADAY_SESSION_SLOTS, historyScaleSpan: HISTORY_DEFAULT_SPAN,
        };
        intradayViews.set(canvas, view);
    }
    return view;
}

function resetIntradayView(canvas) {
    const view = intradayViews.get(canvas);
    if (view) {
        Object.assign(view, {
            position: 0, minuteScaleSpan: INTRADAY_SESSION_SLOTS, historyScaleSpan: HISTORY_DEFAULT_SPAN,
            yZoom: 1, yScale: "auto", priceOffset: 0,
        });
    }
}

/** 以当天开盘为零点，历史蜡烛占负槽位。排除分时所属日，盘中与节假日都不会重复当天。 */
function historicalDailyBars(daily, view) {
    if (daily?.symbol !== view.symbol || daily.period !== "1D" || !Array.isArray(daily.bars)) {
        throw new Error("日 K 数据与当前标的或周期不一致");
    }
    const barsByDay = new Map();
    for (const rawBar of daily.bars) {
        const time = rawBar?.bar_time;
        if (typeof time !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(time) || time >= view.tradingDate) {
            continue;
        }
        const open = Number(rawBar.open);
        const high = Number(rawBar.high);
        const low = Number(rawBar.low);
        const close = Number(rawBar.close);
        const volume = Number(rawBar.volume);
        const validPrices = [open, high, low, close].every(price => Number.isFinite(price) && price > 0);
        if (!validPrices || low > Math.min(open, close) || high < Math.max(open, close)) {
            continue;
        }
        const vol = Number.isFinite(volume) ? Math.max(0, volume) : 0;
        barsByDay.set(time, { time, open, high, low, close, vol });
    }

    const bars = [...barsByDay.values()].sort((left, right) => left.time.localeCompare(right.time));
    if (!bars.length && daily.error_message) {
        throw new Error(daily.error_message);
    }
    return bars.map((bar, index) => ({
        ...bar,
        slot: (index + 0.5 - bars.length) * HISTORY_BAR_SLOTS,
        prevClose: bars[index - 1]?.close ?? bar.open,
    }));
}

/** 位置以一整屏宽为单位，零点是开盘。未返回的历史保留拖动目标，缺失时留出提示区。 */
function earliestTimelinePosition(view) {
    if (view.history?.length) {
        return -view.history.length * HISTORY_BAR_SLOTS / view.historyScaleSpan;
    }
    return view.history || view.historyRetryAt ? -MISSING_HISTORY_FRACTION : -Infinity;
}

function clampTimelinePosition(view, position, lastSlot) {
    const span = view.minuteScaleSpan;
    const latestSlot = Math.min(Math.max(0, INTRADAY_SESSION_SLOTS - span * 0.75), lastSlot);
    return Math.max(earliestTimelinePosition(view), Math.min(latestSlot / span, position));
}

/** 单侧铺满时以指针附近的数据为锚；拼接时固定分界，历史缩放遇最早数据则限制比例。 */
function zoomIntradayTimeline(view, meta, hit, factor, inIntraday) {
    const scaleKey = inIntraday ? "minuteScaleSpan" : "historyScaleSpan";
    const oldSpan = view[scaleKey];
    const minSpan = inIntraday ? INTRADAY_MIN_SPAN : HISTORY_MIN_SPAN;
    const historySize = (view.history?.length ?? 0) * HISTORY_BAR_SLOTS;
    const showsBothSides = meta.hasHistoryRegion && meta.hasIntradayRegion;
    let maxSpan = inIntraday ? INTRADAY_MAX_SPAN : Math.max(HISTORY_DEFAULT_SPAN, historySize);
    if (!inIntraday && historySize > 0) {
        const historyFraction = showsBothSides ? -view.position : 1;
        const availableSpan = historySize / historyFraction;
        maxSpan = Math.min(maxSpan, Math.max(oldSpan, availableSpan));
    }
    const span = Math.min(maxSpan, Math.max(minSpan, oldSpan * factor));
    if (span === oldSpan) {
        return;
    }

    view[scaleKey] = span;
    if (showsBothSides) {
        return;
    }

    const { padLeft, plotW } = meta.layout;
    const anchor = Math.max(0, Math.min(1, (hit.relX - padLeft) / plotW));
    let start = view.position * oldSpan + (oldSpan - span) * anchor;
    const nearest = meta.slots[hit.idx];
    if (Number.isFinite(nearest)) {
        start = Math.min(nearest, Math.max(nearest - span, start));
    }
    const position = inIntraday ? Math.max(0, start / span) : Math.min(-1, start / span);
    view.position = clampTimelinePosition(view, position, meta.lastSlot);
}

function isIntradayRegion(meta, relX) {
    return Boolean(meta.hasIntradayRegion) && (!meta.hasHistoryRegion || relX >= meta.junctionX);
}

/** 以当前限位后的位置为拖动基准，向回拖时不必先抵消被限位的鼠标距离。 */
function panIntradayTimeline(drag, clientX) {
    const { view, meta } = drag;
    const { plotW } = meta.layout;
    const movement = (clientX - drag.lastX) / plotW;
    drag.lastX = clientX;

    const requestedPosition = view.position - drag.revealSlack - movement;
    const enteringHistory = view.position >= 0 || drag.revealSlack > 0;
    // 进入历史时消化门槛，分界从边缘连续移入。反向经过开盘时返还这段距离。
    drag.revealSlack = 0;
    if (enteringHistory && requestedPosition < 0) {
        drag.revealSlack = Math.min(drag.revealThreshold, -requestedPosition);
    }
    view.position = clampTimelinePosition(view, requestedPosition + drag.revealSlack, meta.lastSlot);
}

/** 横向拖动平移整条时间轴。纵向拖动只在按下分时区时改变分时价格视野。 */
function bindChartDrag(chart) {
    const { canvas, redraw } = chart;
    let drag = null;
    let rightDragged = false;
    canvas.addEventListener("pointerdown", event => {
        const meta = chart.meta;
        if (event.pointerType !== "mouse" || ![0, 2].includes(event.button) || !meta?.layout) {
            return;
        }
        rightDragged = false;
        if (event.button === 2 && event.shiftKey) {
            return;
        }
        const view = intradayViews.get(canvas);
        const relX = event.clientX - canvas.getBoundingClientRect().left;
        const inIntradayRegion = isIntradayRegion(meta, relX);
        // 按下时已经能看到历史的手势，来回跨过开盘都连续移动。
        const revealThreshold = meta.hasHistoryRegion ? 0 : Math.min(HISTORY_REVEAL_DRAG_PX / meta.layout.plotW, 0.1);
        drag = {
            id: event.pointerId, right: event.button === 2, x: event.clientX, y: event.clientY,
            meta, view, lastX: event.clientX, revealThreshold, revealSlack: 0,
            priceDy: 0, previousPriceOffset: view?.priceOffset || 0,
            displayedPriceOffset: meta.priceOffset || 0, inIntradayRegion,
        };
        canvas.setPointerCapture(event.pointerId);
    });
    canvas.addEventListener("pointermove", event => {
        if (!drag || drag.id !== event.pointerId) {
            return;
        }
        const dx = event.clientX - drag.x;
        const dy = event.clientY - drag.y;
        if (!canvas.classList.contains("chart-dragging") && Math.hypot(dx, dy) < CHART_DRAG_THRESHOLD_PX) {
            return;
        }
        const meta = drag.meta;
        if (chart.meta?.mode !== meta.mode) {
            return;
        }
        canvas.classList.add("chart-dragging");
        rightDragged = drag.right;
        if (meta.mode === "kline") {
            const pan = Math.round(meta.panOffset + dx / meta.step);
            const next = Math.max(0, Math.min(meta.maxPan, pan));
            if (next !== chart.meta.panOffset) {
                chart.setKlineWindow(meta.visibleCount, next);
            }
            return;
        }

        const view = drag.view;
        if (!view || view !== intradayViews.get(canvas)) {
            return;
        }

        panIntradayTimeline(drag, event.clientX);
        if (view.position < 0) {
            chart.loadIntradayHistory(view);
        }

        const priceDy = Math.abs(dy) < CHART_DRAG_THRESHOLD_PX ? 0 : dy;
        const changedPrice = drag.inIntradayRegion && drag.priceDy !== priceDy;
        if (changedPrice) {
            drag.priceDy = priceDy;
            const shift = priceDy * (meta.yMax - meta.yMin) / meta.layout.mainH;
            view.priceOffset = priceDy ? drag.displayedPriceOffset + shift : drag.previousPriceOffset;
        }
        redraw();
        if (changedPrice && priceDy && chart.meta?.mode === "intraday") {
            // 只有纵向操作才保存价格限位，纯横向浏览不会覆盖用户的价格视野。
            view.priceOffset = chart.meta.priceOffset;
        }
    });
    const finish = event => {
        if (!drag || drag.id !== event.pointerId) {
            return;
        }
        drag = null;
        canvas.classList.remove("chart-dragging");
    };
    canvas.addEventListener("pointerup", finish);
    canvas.addEventListener("pointercancel", finish);
    canvas.addEventListener("lostpointercapture", finish);
    canvas.addEventListener("contextmenu", event => {
        // 部分平台在按下时就弹菜单；Shift+右键显式保留原生菜单。
        if (!event.shiftKey && (rightDragged || (drag?.right && event.buttons === 2))) {
            event.preventDefault();
        }
    });
    return () => drag !== null;
}

/** 拼接后各区域只缩放自己的时间轴；分时主区也可调整分时纵轴。 */
function bindChartNavigation(chart) {
    const { canvas, redraw } = chart;
    const getMeta = () => chart.meta;
    const setKlineWindow = (count, pan) => chart.setKlineWindow(count, pan);
    const isDragActive = bindChartDrag(chart);
    let barRemainder = 0;
    canvas.addEventListener("wheel", (event) => {
        if (isDragActive()) {
            event.preventDefault();
            return;
        }
        const meta = getMeta();
        if (!meta || meta.empty || !meta.layout) {
            return;
        }
        const hit = hitTestChartPointer(canvas, meta, event.clientX, event.clientY);
        const layout = meta.layout;
        const bottom = hit.relY >= layout.mainBottom && !hit.inRightAxis;
        const leftAxisWidth = meta.mode === "intraday" ? 34 : 0;
        const leftAxis = !meta.hasHistoryRegion && hit.relX <= layout.padLeft + leftAxisWidth;
        const rightPriceAxis = hit.inRightAxis && (meta.mode === "kline" || meta.hasIntradayRegion);
        const priceAxis = !bottom && (rightPriceAxis || leftAxis);
        if (meta.mode === "kline" && !priceAxis && Math.abs(event.deltaX) > Math.abs(event.deltaY)) {
            event.preventDefault();
            const move = Math.round(event.deltaX / Math.max(meta.step, 4));
            if (move) {
                setKlineWindow(meta.visibleCount, Math.max(0, Math.min(meta.maxPan, meta.panOffset - move)));
            }
            return;
        }
        if (!event.deltaY) {
            return;
        }
        event.preventDefault();
        const unit = event.deltaMode === 1 ? 3 : event.deltaMode === 2 ? 1 : 100;
        const steps = Math.sign(event.deltaY) * Math.min(1, Math.abs(event.deltaY) / unit);
        const factor = WHEEL_ZOOM_RATIO ** steps;
        if (meta.mode === "kline") {
            if (priceAxis) {
                return;
            }
            barRemainder += steps;
            const bars = Math.trunc(barRemainder);
            if (!bars) {
                return;
            }
            barRemainder -= bars;
            const count = Math.max(Math.min(12, meta.totalBars), Math.min(meta.totalBars, meta.visibleCount + bars));
            const anchor = Math.max(0, Math.min(1, (hit.relX - layout.padLeft) / layout.plotW));
            const pan = Math.round(meta.panOffset + (meta.visibleCount - count) * (1 - anchor));
            setKlineWindow(count, Math.max(0, Math.min(meta.totalBars - count, pan)));
            return;
        }

        const view = intradayViews.get(canvas);
        if (!view) {
            return;
        }
        const inIntraday = isIntradayRegion(meta, hit.relX);
        if (!priceAxis) {
            zoomIntradayTimeline(view, meta, hit, factor, inIntraday);
            if (view.position < 0) {
                chart.loadIntradayHistory(view);
            }
        }
        if (!bottom && inIntraday) {
            view.yZoom = normalizeYZoomOption(meta.yZoom / factor);
        }
        redraw();
    }, { passive: false });
    canvas.addEventListener("dblclick", () => {
        const meta = getMeta();
        if (!meta || meta.empty) {
            return;
        }
        barRemainder = 0;
        chart.apply("reset");
    });
}

function buildValuationCardsHtml(data) {
  const decimals = resolveChartPriceDecimals(data);
  const val = (data && data.valuation) || {};
  const isEtf = Boolean(data && data.security_type === "ETF");

  const peDyn = isEtf ? "--" : fmtOptNum(val.pe_dynamic, 2);
  const peStatic = isEtf ? "--" : fmtOptNum(val.pe_static, 2);
  const peTtm = isEtf ? "--" : fmtOptNum(val.pe_ttm, 2);
  const pbStr = isEtf ? "--" : fmtOptNum(val.pb, 2);
  const turnoverStr =
    val.turnover_rate !== null && val.turnover_rate !== undefined && val.turnover_rate !== ""
      ? fmtOptNum(val.turnover_rate, 2) + "%"
      : "--";
  const ampStr =
    val.amplitude !== null && val.amplitude !== undefined && val.amplitude !== ""
      ? fmtOptNum(val.amplitude, 2) + "%"
      : "--";
  const limUp = fmtOptNum(val.limit_up_price, decimals);
  const limDn = fmtOptNum(val.limit_down_price, decimals);

  const cells = [
    { k: "PE (动态)", v: peDyn, s: isEtf ? "ETF 不适用市盈率" : `静 ${peStatic} · TTM ${peTtm}` },
    { k: "市净率 PB", v: pbStr, s: isEtf ? "ETF 不适用市净率" : `总市值 ${fmtMarketCapYi(val.total_market_cap)}` },
    { k: "总市值 / 流通", v: fmtMarketCapYi(val.total_market_cap), s: `流通 ${fmtMarketCapYi(val.float_market_cap)}` },
    { k: "换手率 / 振幅", v: turnoverStr, s: `振幅 ${ampStr}` },
    { k: "今开 / 昨收", v: fmtOptNum(val.open_price, decimals), s: `昨收 ${fmtOptNum(val.prev_close || (data && data.prev_close), decimals)}` },
    { k: "最高 / 最低", v: fmtOptNum(val.high_price, decimals), s: `最低 ${fmtOptNum(val.low_price, decimals)}` },
    { k: "成交额 / 量", v: fmtAmountWan(val.amount_wan), s: fmtVolumeLots(val.volume_lots) },
    { k: "涨停 / 跌停", v: `<span class="up">${limUp}</span>`, s: `跌停 <span class="down">${limDn}</span>`, rawHtml: true },
  ];

  return cells
    .map((c) => {
      const valHtml = c.rawHtml ? c.v : escapeHtml(c.v);
      const subHtml = c.rawHtml ? c.s : escapeHtml(c.s);
      return `<div class="val-cell"><div class="val-k">${escapeHtml(c.k)}</div><div class="val-v">${valHtml}</div><div class="val-s">${subHtml}</div></div>`;
    })
    .join("");
}

function drawDashedLine(ctx, x1, y1, x2, y2, color, dash, isPixel) {
  if (isPixel) {
    drawPixelDottedLine(ctx, x1, y1, x2, y2, color, 4);
    return;
  }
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

/** 零抗锯齿整数像素点阵虚线（横向/纵向严格对齐像素格）。 */
function drawPixelDottedLine(ctx, x1, y1, x2, y2, color, step) {
  const s = Math.max(2, step || 4);
  const rx1 = Math.round(x1);
  const ry1 = Math.round(y1);
  const rx2 = Math.round(x2);
  const ry2 = Math.round(y2);
  ctx.fillStyle = color;
  if (Math.abs(ry2 - ry1) <= 1) {
    const startX = Math.min(rx1, rx2);
    const endX = Math.max(rx1, rx2);
    for (let x = startX; x <= endX; x += s) {
      ctx.fillRect(x, ry1, Math.min(2, endX - x + 1), 1);
    }
    return;
  }
  const startY = Math.min(ry1, ry2);
  const endY = Math.max(ry1, ry2);
  for (let y = startY; y <= endY; y += s) {
    ctx.fillRect(rx1, y, 1, Math.min(2, endY - y + 1));
  }
}

/** Bresenham 整数像素线段绘制（无抗锯齿硬像素块）。 */
function drawPixelLine(ctx, x0, y0, x1, y1, color, pxSize) {
  const size = Math.max(1, pxSize || 1);
  let ix0 = Math.round(x0);
  let iy0 = Math.round(y0);
  const ix1 = Math.round(x1);
  const iy1 = Math.round(y1);
  const dx = Math.abs(ix1 - ix0);
  const dy = Math.abs(iy1 - iy0);
  const sx = ix0 < ix1 ? 1 : -1;
  const sy = iy0 < iy1 ? 1 : -1;
  let err = dx - dy;
  ctx.fillStyle = color;
  while (true) {
    ctx.fillRect(ix0, iy0, size, size);
    if (ix0 === ix1 && iy0 === iy1) {
      break;
    }
    const e2 = err * 2;
    if (e2 > -dy) {
      err -= dy;
      ix0 += sx;
    }
    if (e2 < dx) {
      err += dx;
      iy0 += sy;
    }
  }
}

function drawPixelPolyline(ctx, coords, color, pxSize) {
  if (!coords || !coords.length) {
    return;
  }
  if (coords.length === 1) {
    const s = Math.max(1, pxSize || 1);
    ctx.fillStyle = color;
    ctx.fillRect(Math.round(coords[0][0]), Math.round(coords[0][1]), s + 1, s + 1);
    return;
  }
  for (let i = 1; i < coords.length; i += 1) {
    drawPixelLine(ctx, coords[i - 1][0], coords[i - 1][1], coords[i][0], coords[i][1], color, pxSize);
  }
}

function drawRightPricePill(ctx, x, y, width, maxH, text, bgColor, textColor, isPixel) {
    const h = Math.min(15, maxH - 4);
    const top = Math.max(2, Math.min(maxH - h - 2, Math.round(y - h / 2)));
    const rx = Math.round(x);
    ctx.save();
    if (isPixel) {
        ctx.fillStyle = "#000000";
        ctx.fillRect(rx + 2, top + 2, width, h);
    }
    ctx.fillStyle = bgColor;
    ctx.fillRect(rx, top, width, h);
    ctx.fillStyle = textColor || "#ffffff";
    ctx.font = isPixel
        ? '10px "FusionPixel10", ui-monospace, monospace'
        : "bold 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillText(text, rx + width - 3, top + h / 2 + 0.5);
    ctx.restore();
}

function drawLeftAxisPill(ctx, x, y, maxH, text, bgColor, textColor, isPixel) {
    const h = Math.min(15, maxH - 4);
    const top = Math.max(2, Math.min(maxH - h - 2, Math.round(y - h / 2)));
    const rx = Math.round(x);
    ctx.save();
    ctx.font = isPixel
        ? '10px "FusionPixel10", ui-monospace, monospace'
        : "bold 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
    const measured = ctx.measureText(text).width || text.length * 6.5;
    const width = Math.max(46, Math.ceil(measured) + 8);
    if (isPixel) {
        ctx.fillStyle = "#000000";
        ctx.fillRect(rx + 2, top + 2, width, h);
    }
    ctx.fillStyle = bgColor;
    ctx.fillRect(rx, top, width, h);
    ctx.fillStyle = textColor || "#062236";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(text, rx + 4, top + h / 2 + 0.5);
    ctx.restore();
}

/** 绘制表格行内嵌 96x26 迷你当日分时曲线（Sparkline）。 */
function drawSparklineCanvas(canvas, sparkData, changePercent, isPixelTheme, privacy) {
  if (!canvas) {
    return;
  }
  const cssW = 96;
  const cssH = 26;
  const dpr = isPixelTheme ? 1 : Math.max(1, Math.min(window.devicePixelRatio || 1, 2));
  if (canvas.width !== Math.floor(cssW * dpr) || canvas.height !== Math.floor(cssH * dpr)) {
    canvas.width = Math.floor(cssW * dpr);
    canvas.height = Math.floor(cssH * dpr);
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  if (isPixelTheme) {
    ctx.imageSmoothingEnabled = false;
  }
  ctx.clearRect(0, 0, cssW, cssH);

    const groups = privacy ? [] : (sparkData?.trade_markers || []).filter(group => group.anchor);
    canvas.tradeHits = [];
    canvas.title = "点击放大查看分时走势";
    canvas.onmousemove = event => {
        const hit = sparkTradeHit(event, canvas);
        canvas.title = hit ? hit.groups.map(group => {
            const side = group.side === "BUY" ? "买入" : "卖出";
            return side + " " + group.quantity + " 股 · 均价 " + group.average_price + " 元 · 点击查看明细";
        }).join("\n") : "点击放大查看分时走势";
    };
  const rawPoints = (sparkData && sparkData.points) || [];
  if (!rawPoints.length) {
    drawDashedLine(ctx, 2, cssH / 2, cssW - 2, cssH / 2, "#243249", [2, 3], isPixelTheme);
    return;
  }

  let prevClose = Number(sparkData.prev_close || 0);
  if (!Number.isFinite(prevClose) || prevClose <= 0) {
    prevClose = Number(rawPoints[0][1] || 1);
  }
  let maxDiff = 0;
  const parsed = rawPoints.map((pair, idx) => {
    const price = Number(pair[1]);
    const slot = minuteToSlot(pair[0]);
    maxDiff = Math.max(maxDiff, Math.abs(price - prevClose));
    return { price, slot, idx };
  });
  const halfSpan = Math.max(maxDiff * 1.12, prevClose * 0.005, 0.005);
  const yMax = prevClose + halfSpan;
  const yMin = prevClose - halfSpan;
  const padX = 2;
  const padY = 2;
  const plotW = cssW - padX * 2;
  const plotH = cssH - padY * 2;
  const toY = (p) => padY + ((yMax - p) / Math.max(yMax - yMin, 0.0001)) * plotH;
  const toX = (slot) => padX + (slot / 240) * plotW;

    function drawSparkTrades() {
        if (!groups.length) {
            return;
        }
        const palette = tradePalette();
        ctx.save();
        for (const group of groups) {
            const buy = group.side === "BUY";
            const x = toX(minuteToSlot(group.anchor));
            const y = Math.max(3, Math.min(cssH - 3, toY(Number(group.average_price))));
            const base = buy ? y + 3 : y - 3;
            canvas.tradeHits.push({ x, y, width: 8, height: 8, groups: [group] });
            ctx.fillStyle = buy ? palette.up : palette.down;
            ctx.beginPath();
            ctx.moveTo(x, y);
            ctx.lineTo(x - 3, base);
            ctx.lineTo(x + 3, base);
            ctx.closePath();
            ctx.fill();
        }
        ctx.restore();
    }

  const midY = toY(prevClose);
  drawDashedLine(ctx, padX, midY, cssW - padX, midY, "#334155", [2, 2], isPixelTheme);

  const lastPt = parsed[parsed.length - 1];
  const chgNum = Number(changePercent);
  const isUp = Number.isFinite(chgNum) ? chgNum >= 0 : lastPt.price >= prevClose;
  const strokeCol = isUp ? (isPixelTheme ? "#ff2e4c" : "#f87171") : (isPixelTheme ? "#00e676" : "#4ade80");

  if (isPixelTheme) {
    const coords = parsed.map((pt) => [toX(pt.slot), toY(pt.price)]);
    drawPixelPolyline(ctx, coords, strokeCol, 1);
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(Math.round(toX(lastPt.slot)) - 1, Math.round(toY(lastPt.price)) - 1, 3, 3);
    drawSparkTrades();
    return;
  }

  if (parsed.length >= 2) {
    const grad = ctx.createLinearGradient(0, padY, 0, cssH - padY);
    grad.addColorStop(0, isUp ? "rgba(239, 68, 68, 0.24)" : "rgba(34, 197, 94, 0.24)");
    grad.addColorStop(1, "rgba(7, 11, 18, 0)");
    ctx.beginPath();
    parsed.forEach((pt, i) => {
      const x = toX(pt.slot);
      const y = toY(pt.price);
      if (i === 0) {
        ctx.moveTo(x, y);
      } else {
        ctx.lineTo(x, y);
      }
    });
    ctx.lineTo(toX(lastPt.slot), cssH - padY);
    ctx.lineTo(toX(parsed[0].slot), cssH - padY);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();
  }

  ctx.beginPath();
  parsed.forEach((pt, i) => {
    const x = toX(pt.slot);
    const y = toY(pt.price);
    if (i === 0) {
      ctx.moveTo(x, y);
    } else {
      ctx.lineTo(x, y);
    }
  });
  ctx.strokeStyle = strokeCol;
  ctx.lineWidth = 1.4;
  ctx.stroke();

  ctx.fillStyle = strokeCol;
  ctx.beginPath();
  ctx.arc(toX(lastPt.slot), toY(lastPt.price), 1.8, 0, Math.PI * 2);
  ctx.fill();
    drawSparkTrades();
}

/** 在价格区内标线；越界时标方向，固定百分比和手动缩放仍保持原有范围。 */
function drawChartCost(ctx, data, opts, layout, yMin, yMax, priceToY, decimals) {
    const cost = Number(data.avg_cost_price);
    if (!opts.showCost || opts.privacyMode || !Number.isFinite(cost) || cost <= 0) {
        return "";
    }
    const color = "#22d3ee";
    const above = cost > yMax;
    const below = cost < yMin;
    const direction = above ? "↑" : below ? "↓" : "";
    const label = `成本${direction} ${cost.toFixed(decimals)}`;
    const lineY = priceToY(cost);
    if (!above && !below) {
        const right = layout.padLeft + layout.plotW;
        drawDashedLine(ctx, layout.padLeft, lineY, right, lineY, color, [5, 3], opts.isPixelTheme);
    }
    if (layout.mainH < 15) {
        return label;
    }
    const left = layout.padLeft + 4;
    const top = Math.max(layout.mainTop + 1, Math.min(layout.mainBottom - 15, lineY - 15));
    ctx.fillStyle = "#060910";
    ctx.fillRect(left, top, ctx.measureText(label).width + 6, 14);
    ctx.fillStyle = color;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(label, left + 3, top + 7);
    return label;
}

function drawCandle(ctx, bar, x, width, priceToY, isPixel) {
    const color = bar.close >= bar.open ? (isPixel ? "#ff2e4c" : "#ef4444") : (isPixel ? "#00e676" : "#22c55e");
    const highY = priceToY(bar.high);
    const lowY = priceToY(bar.low);
    const openY = priceToY(bar.open);
    const closeY = priceToY(bar.close);
    ctx.fillStyle = color;
    if (isPixel) {
        ctx.fillRect(Math.round(x), Math.round(highY), 1, Math.max(1, Math.round(lowY - highY)));
    } else {
        ctx.strokeStyle = color;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(Math.round(x) + 0.5, highY);
        ctx.lineTo(Math.round(x) + 0.5, lowY);
        ctx.stroke();
    }
    const bodyHeight = Math.max(1, Math.round(Math.abs(closeY - openY)));
    ctx.fillRect(Math.round(x - width / 2), Math.round(Math.min(openY, closeY)), width, bodyHeight);
}

function drawKlineVolume(ctx, bar, x, width, layout, maxVolume) {
    const height = Math.max(1, Math.round(bar.vol * layout.volH / maxVolume));
    ctx.fillStyle = bar.close >= bar.open ? "rgba(239, 68, 68, 0.52)" : "rgba(34, 197, 94, 0.52)";
    ctx.fillRect(Math.round(x - width / 2), layout.volBottom - height, width, height);
}

/** 使用可见蜡烛的价格极值，和独立 K 线共用纵轴留白。 */
function paddedKlinePriceRange(low, high) {
    const range = high - low;
    const rawRange = Math.max(range, high * 0.01, 0.01);
    const center = (high + low) / 2;
    const half = Math.max(range / 2 + rawRange * 0.06, center * 0.005, 0.005);
    return { yMin: Math.max(CHART_MIN_PRICE, center - half), yMax: center + half };
}

function historicalPriceAxis(history, layout) {
    if (!history.length) {
        return null;
    }
    const low = Math.min(...history.map(bar => bar.low));
    const high = Math.max(...history.map(bar => bar.high));
    const { yMin, yMax } = paddedKlinePriceRange(low, high);
    const range = Math.max(yMax - yMin, CHART_MIN_PRICE);
    const priceToY = price => layout.mainTop + (yMax - price) / range * layout.mainH;
    return { yMin, yMax, priceToY };
}

function intradayHistoryStatus(view) {
    if (view.historyLoading) {
        return "历史日 K 加载中";
    }
    if (!view.history && view.historyRetryAt) {
        return "历史日 K 加载失败";
    }
    return view.history?.length === 0 ? "暂无历史日 K" : "";
}

/** 左侧历史蜡烛、价格刻度和日成交量均只使用历史区的取值。 */
function drawIntradayHistory(ctx, history, layout, opts, junctionX, slotToX, axis, decimals) {
    const { intradayView: { historyScaleSpan }, isPixelTheme: isPixel } = opts;
    const right = Math.min(layout.padLeft + layout.plotW, junctionX);
    const width = right - layout.padLeft;
    if (width <= 0) {
        return;
    }

    ctx.save();
    ctx.beginPath();
    ctx.rect(layout.padLeft, layout.mainTop, width, layout.volBottom - layout.mainTop);
    ctx.clip();
    ctx.fillStyle = "rgba(85, 102, 126, 0.14)";
    ctx.fillRect(layout.padLeft, layout.mainTop, width, layout.volBottom - layout.mainTop);

    if (axis) {
        const step = HISTORY_BAR_SLOTS * layout.plotW / historyScaleSpan;
        const candleWidth = Math.max(1, Math.min(18, Math.floor(step * 0.68)));
        const maxVolume = Math.max(1, ...history.map(bar => bar.vol));
        for (const bar of history) {
            drawKlineVolume(ctx, bar, slotToX(bar.slot), candleWidth, layout, maxVolume);
        }

        ctx.beginPath();
        ctx.rect(layout.padLeft, layout.mainTop, width, layout.mainH);
        ctx.clip();
        const levels = [axis.yMax, (axis.yMax + axis.yMin) / 2, axis.yMin];
        for (const price of levels) {
            const y = axis.priceToY(price);
            drawDashedLine(ctx, layout.padLeft, y, right, y, "#35465f", [2, 3], isPixel);
        }
        for (const bar of history) {
            drawCandle(ctx, bar, slotToX(bar.slot), candleWidth, axis.priceToY, isPixel);
        }
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        const labelPrices = layout.showPriceScale === false ? [] : levels;
        for (const price of labelPrices) {
            const label = price.toFixed(decimals);
            const labelWidth = ctx.measureText(label).width + 6;
            if (width >= labelWidth + 8) {
                const y = Math.max(layout.mainTop + 7, Math.min(layout.mainBottom - 7, axis.priceToY(price)));
                ctx.fillStyle = "#101827";
                ctx.fillRect(layout.padLeft + 2, y - 6, labelWidth, 12);
                ctx.fillStyle = "#aebed4";
                ctx.fillText(label, layout.padLeft + 5, y);
            }
        }
    }
    ctx.restore();

    if (junctionX < layout.padLeft + layout.plotW) {
        drawDashedLine(ctx, junctionX, layout.mainTop, junctionX, layout.volBottom, "#64748b", [3, 3], isPixel);
    }
    if (layout.showTimeScale === false) {
        return;
    }
    ctx.fillStyle = "#7c8fa8";
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    let previousLabelX = layout.padLeft - 16;
    for (const bar of history) {
        const x = slotToX(bar.slot);
        if (x - previousLabelX >= 36 && x <= right - 20) {
            ctx.fillText(bar.time.slice(5), x, layout.volBottom + 4);
            previousLabelX = x;
        }
    }
}

function formatKlineReadout(bar, prevClose, decimals) {
    const change = prevClose > 0 ? (bar.close - prevClose) / prevClose * 100 : 0;
    const sign = change > 0 ? "+" : "";
    const direction = change > 0 ? "up" : change < 0 ? "down" : "";
    return `<strong>${escapeHtml(bar.time)}</strong> ` +
        `开${bar.open.toFixed(decimals)} 高<span class="up">${bar.high.toFixed(decimals)}</span> ` +
        `低<span class="down">${bar.low.toFixed(decimals)}</span> ` +
        `收<strong class="${direction}">${bar.close.toFixed(decimals)}(${sign}${change.toFixed(2)}%)</strong> ` +
        `量${fmtChartVol(bar.vol)}`;
}

function drawHistoricalHover(ctx, bar, layout, opts, x, axis, right, decimals) {
    if (!opts.hoverActive) {
        return;
    }
    const snap = opts.snapCrosshair !== false;
    const crossX = snap ? x : Math.max(layout.padLeft, Math.min(right, opts.hoverX));
    const targetY = snap ? axis.priceToY(bar.close) : opts.hoverY;
    const crossY = Math.max(layout.mainTop, Math.min(layout.mainBottom, targetY));
    const color = snap ? "#38bdf8" : "#facc15";
    const price = snap ? bar.close : axis.yMax - (crossY - layout.mainTop) / layout.mainH * (axis.yMax - axis.yMin);
    const isPixel = opts.isPixelTheme;
    drawDashedLine(ctx, crossX, layout.mainTop, crossX, layout.volBottom, color, [3, 3], isPixel);
    drawDashedLine(ctx, layout.padLeft, crossY, right, crossY, color, [3, 3], isPixel);
    if (right - layout.padLeft >= 52) {
        ctx.save();
        ctx.beginPath();
        ctx.rect(layout.padLeft, 0, right - layout.padLeft, layout.volBottom);
        ctx.clip();
        drawLeftAxisPill(ctx, layout.padLeft + 2, crossY, layout.h, price.toFixed(decimals), color, "#062236", isPixel);
        ctx.restore();
    }
}

/** 分时刻度限定在右窗内，空间不足时保留能完整显示且不重叠的标签。 */
function drawIntradayTimeAxis(ctx, layout, timeWindow, slotToX, { compact, isPixelTheme: isPixel }) {
    const { start, span, hasHistoryRegion } = timeWindow;
    const end = Math.min(INTRADAY_SESSION_SLOTS, start + span);
    const preferredIntervals = compact ? 2 : 4;
    const fittedIntervals = Math.max(1, Math.floor(layout.plotW / TIME_TICK_SPACING_PX));
    const intervals = hasHistoryRegion ? Math.min(preferredIntervals, fittedIntervals) : preferredIntervals;
    const timeMarks = Array.from({ length: intervals + 1 }, (_, index) => {
        const slot = start + span * index / intervals;
        const label = Math.round(slot) === 120 && !compact ? "11:30/13:00" : slotToMinute(slot);
        return { slot, label };
    }).filter(mark => mark.slot <= end);

    const right = layout.padLeft + layout.plotW;
    let nextLabelX = layout.padLeft;
    for (const [index, mark] of timeMarks.entries()) {
        const x = slotToX(mark.slot);
        if (index > 0 && index < timeMarks.length - 1) {
            const lineColor = mark.slot === 120 ? "#334155" : "#1c283d";
            drawDashedLine(ctx, x, layout.mainTop, x, layout.volBottom, lineColor, [2, 3], isPixel);
        }
        if (layout.showTimeScale === false) {
            continue;
        }
        const alignment = index === 0 ? "left" : index === timeMarks.length - 1 ? "right" : "center";
        ctx.fillStyle = "#7c8fa8";
        ctx.textBaseline = "top";
        if (hasHistoryRegion) {
            const width = ctx.measureText(mark.label).width;
            const offset = alignment === "right" ? width : alignment === "center" ? width / 2 : 0;
            const left = Math.max(layout.padLeft, Math.min(right - width, x - offset));
            if (width > layout.plotW || left < nextLabelX) {
                continue;
            }
            ctx.textAlign = "left";
            ctx.fillText(mark.label, left, layout.volBottom + 4);
            nextLabelX = left + width + TIME_LABEL_GAP_PX;
        } else {
            ctx.textAlign = alignment;
            ctx.fillText(mark.label, x, layout.volBottom + 4);
        }
    }
}

/** 取已绘制的现价折线在成交槽位上的价格，样本之外没有可连接的线段。 */
function intradayTradeCurvePrice(points, minute, slot) {
    const exact = points.find(point => point.minute === minute);
    if (exact) {
        // 午休前后的两个分钟可以共用一个槽位，优先匹配成交分钟。
        return exact.price;
    }

    const nextIndex = points.findIndex(point => point.slot >= slot);
    if (nextIndex < 0) {
        return null;
    }
    const next = points[nextIndex];
    if (next.slot === slot) {
        return next.price;
    }
    if (nextIndex === 0) {
        return null;
    }

    const previous = points[nextIndex - 1];
    const fraction = (slot - previous.slot) / (next.slot - previous.slot);
    return previous.price + fraction * (next.price - previous.price);
}

/** 在任意尺寸 Canvas 上渲染分时图（返回 renderMeta 与当前读数摘要）。 */
function drawIntradayCanvas(ctx, data, layout, opts) {
    const points = (data && data.intraday_points) || [];
    const decimals = resolveChartPriceDecimals(data);
    if (!points.length) {
        return {
            empty: true,
            emptyMessage: (data && data.error_message) || "暂无当日分时走势数据",
            readoutHtml: "暂无分时数据",
            legendHtml: "",
        };
    }

    let prevClose = Number((data && data.prev_close) || 0);
    if (!Number.isFinite(prevClose) || prevClose <= 0) {
        prevClose = Number(points[0].price || 1);
    }
    let maxDiff = 0;
    let maxVol = 1;
    const allPoints = points.map((pt) => {
        const price = Number(pt.price);
        const avg = Number(pt.avg_price || pt.price);
        const vol = Math.max(0, Number(pt.volume || 0));
        const slot = minuteToSlot(pt.minute);
        maxDiff = Math.max(maxDiff, Math.abs(price - prevClose), Math.abs(avg - prevClose));
        maxVol = Math.max(maxVol, vol);
        return { minute: pt.minute, price, avg, vol, slot };
    });

    const view = opts.intradayView;
    const { position, minuteScaleSpan, historyScaleSpan } = view;
    // 可见起止槽位裁剪到各自片段，比例仍以完整绘图区宽为基准。
    const historyFraction = Math.min(1, Math.max(0, -position));
    const start = Math.max(0, position) * minuteScaleSpan;
    const span = (1 - historyFraction) * minuteScaleSpan;
    const end = start + span;
    const parsed = span > 0
        ? allPoints.filter(point => point.slot >= start - 1e-7 && point.slot <= end + 1e-7)
        : [];

    const historyStart = position * historyScaleSpan;
    const historyEnd = Math.min(0, position + 1) * historyScaleSpan;
    const history = historyFraction > 0 ? (view.history ?? []).filter(bar => (
        bar.slot >= historyStart && bar.slot <= historyEnd
    )) : [];

    const pricesForPan = parsed.length ? parsed : allPoints;
    let minPrice = Infinity;
    let maxPrice = -Infinity;
    for (const { price } of pricesForPan) {
        minPrice = Math.min(minPrice, price);
        maxPrice = Math.max(maxPrice, price);
    }
    const yScale = normalizeYScaleOption(opts.intradayView.yScale ?? opts.yScale);
    const yZoom = normalizeYZoomOption(opts.intradayView.yZoom ?? opts.yZoom);
    let baseHalf;
    if (yScale === "5") {
        baseHalf = prevClose * 0.05;
    } else if (yScale === "10") {
        baseHalf = prevClose * 0.1;
    } else if (yScale === "20") {
        baseHalf = prevClose * 0.2;
    } else {
        baseHalf = Math.max(maxDiff * 1.08, prevClose * 0.005, 0.01);
    }
    const halfSpan = Math.max(baseHalf / yZoom, prevClose * 0.002, 0.005);
    const baseTop = prevClose + halfSpan;
    const baseBottom = prevClose - halfSpan;
    // 到边界时停在最近的有效位置，保留一小段边距让可见分时价格不会完全贴边。
    const edgeMargin = halfSpan * 0.1;
    const minOffset = Math.min(0, Math.max(CHART_MIN_PRICE - baseBottom, minPrice + edgeMargin - baseTop));
    const maxOffset = Math.max(0, maxPrice - edgeMargin - baseBottom);
    const priceOffset = Math.max(minOffset, Math.min(maxOffset, view.priceOffset || 0));
    const yMax = baseTop + priceOffset;
    const yMin = Math.max(CHART_MIN_PRICE, baseBottom + priceOffset);
    const yRange = Math.max(yMax - yMin, CHART_MIN_PRICE);
    const priceToY = (p) => layout.mainTop + ((yMax - p) / yRange) * layout.mainH;

    // 两侧共用一个屏幕原点，分界和数据跟随同一次拖动，各自保持槽位密度。
    const historyWidth = historyFraction * layout.plotW;
    const junctionX = layout.padLeft + historyWidth;
    const plotRight = layout.padLeft + layout.plotW;
    const liveLeft = junctionX;
    const liveWidth = layout.plotW - historyWidth;
    const slotToX = slot => {
        return layout.padLeft + (slot / minuteScaleSpan - position) * layout.plotW;
    };
    const historySlotToX = slot => {
        return layout.padLeft + (slot / historyScaleSpan - position) * layout.plotW;
    };
    const liveLayout = { ...layout, padLeft: junctionX, plotW: liveWidth };
    const hasIntradayRegion = liveWidth > 0;
    const hasHistoryRegion = historyWidth > 0;
    const intradayRegion = { hasIntradayRegion, hasHistoryRegion, junctionX, historyWidth, liveWidth };
    const historyAxis = historicalPriceAxis(history, layout);

    const isPixel = Boolean(opts && opts.isPixelTheme);
    const compact = Boolean(opts && opts.compact);
    const showWideScale = yScale === "10" || yScale === "20" || halfSpan / Math.max(prevClose, 0.0001) >= 0.075;
    const showFiveLevels = !compact && showWideScale;
    const levels = showFiveLevels ? 4 : 2;
    const gridLevels = Array.from({ length: levels + 1 }, (_, i) => {
        const price = yMax - (i / levels) * yRange;
        const zero = Math.abs(price - prevClose) < yRange * 1e-8;
        return {
            p: price, color: zero ? "#475569" : "#1c283d",
            pctColor: zero ? "#8ea0b8" : price > prevClose ? "#ef4444" : "#22c55e",
            edge: i === 0 ? "top" : i === levels ? "bottom" : zero ? "zero" : "mid",
        };
    });
    ctx.font = isPixel
        ? '10px "FusionPixel10", ui-monospace, monospace'
        : compact
        ? "10px ui-monospace, SFMono-Regular, Menlo, monospace"
        : "11px ui-monospace, SFMono-Regular, Menlo, monospace";
    if (hasIntradayRegion) {
        if (priceOffset && yMin < prevClose && prevClose < yMax) {
            const prevCloseY = priceToY(prevClose);
            drawDashedLine(ctx, liveLeft, prevCloseY, plotRight, prevCloseY, "#475569", [2, 3], isPixel);
        }
        for (const level of gridLevels) {
            const y = priceToY(level.p);
            drawDashedLine(ctx, liveLeft, y, plotRight, y, level.color, [2, 3], isPixel);
            if (layout.showPriceScale === false) {
                continue;
            }
            ctx.fillStyle = level.pctColor;
            ctx.textAlign = "right";
            ctx.textBaseline = "middle";
            ctx.fillText(level.p.toFixed(decimals), layout.w - 3, y);
            if (!hasHistoryRegion && (!compact || level.edge !== "zero")) {
                const pct = prevClose > 0 ? (level.p - prevClose) / prevClose * 100 : 0;
                const offsetY = level.edge === "top" ? 7 : level.edge === "bottom" ? -7 : 0;
                ctx.textAlign = "left";
                ctx.fillText((pct > 0 ? "+" : "") + pct.toFixed(2) + "%", liveLeft + 3, y + offsetY);
            }
        }
    }

    if (hasIntradayRegion) {
        drawIntradayTimeAxis(ctx, liveLayout, { start, span, hasHistoryRegion }, slotToX, opts);
    }

    const volumeDivider = layout.volTop - 3;
    drawDashedLine(ctx, layout.padLeft, volumeDivider, layout.padLeft + layout.plotW, volumeDivider,
        "#1c283d", [2, 2], isPixel);
    if (hasHistoryRegion) {
        drawIntradayHistory(ctx, history, layout, opts, junctionX, historySlotToX, historyAxis, decimals);
    }

    ctx.save();
    ctx.beginPath();
    ctx.rect(liveLeft, layout.mainTop, liveWidth, layout.volBottom - layout.mainTop);
    ctx.clip();
    const minuteSlotWidth = layout.plotW / minuteScaleSpan;
    const barW = isPixel ? Math.max(1, Math.floor(minuteSlotWidth)) : Math.max(1.2, minuteSlotWidth * 0.92);
    parsed.forEach((pt, idx) => {
        const vx = slotToX(pt.slot);
        const vh = Math.max(1, Math.round((pt.vol / maxVol) * layout.volH));
        const prevPrice = idx > 0 ? parsed[idx - 1].price : prevClose;
        ctx.fillStyle = pt.price >= prevPrice ? "rgba(239, 68, 68, 0.55)" : "rgba(34, 197, 94, 0.55)";
        ctx.fillRect(Math.round(vx - barW / 2), Math.round(layout.volBottom - vh), barW, vh);
    });

    const lastPt = parsed[parsed.length - 1];
    const isUp = allPoints[allPoints.length - 1].price >= prevClose;
    const lineColor = isUp ? (isPixel ? "#ff2e4c" : "#f87171") : (isPixel ? "#00e676" : "#4ade80");
    ctx.beginPath();
    ctx.rect(liveLeft, layout.mainTop, liveWidth, layout.mainH);
    ctx.clip();
    if (isPixel) {
        // 真·零抗锯齿 Bresenham 像素折线（现价 2px 硬块 + 均价 1px 黄色硬块）
        const avgCoords = parsed.map((pt) => [slotToX(pt.slot), priceToY(pt.avg)]);
        const priceCoords = parsed.map((pt) => [slotToX(pt.slot), priceToY(pt.price)]);
        drawPixelPolyline(ctx, avgCoords, "#ffe135", 1);
        drawPixelPolyline(ctx, priceCoords, lineColor, compact ? 1 : 2);
    } else if (lastPt) {
        const grad = ctx.createLinearGradient(0, layout.mainTop, 0, layout.mainBottom);
        grad.addColorStop(0, isUp ? "rgba(239, 68, 68, 0.22)" : "rgba(34, 197, 94, 0.22)");
        grad.addColorStop(1, "rgba(6, 9, 16, 0.0)");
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
        ctx.lineWidth = 1.7;
        ctx.stroke();

        if (parsed.length === 1) {
            ctx.fillStyle = lineColor;
            ctx.beginPath();
            ctx.arc(slotToX(parsed[0].slot), priceToY(parsed[0].price), 2.5, 0, Math.PI * 2);
            ctx.fill();
        }

        // 黄色均价线 (VWAP)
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
        ctx.lineWidth = 1.2;
        ctx.stroke();
    }

    const costLabel = hasIntradayRegion
        ? drawChartCost(ctx, data, opts, liveLayout, yMin, yMax, priceToY, decimals)
        : "";
    ctx.restore();

    if (hasIntradayRegion && lastPt) {
        const lastY = priceToY(lastPt.price);
        const clampedLastY = Math.max(layout.mainTop, Math.min(layout.mainBottom, lastY));
        if (lastY >= layout.mainTop && lastY <= layout.mainBottom) {
            drawDashedLine(ctx, liveLeft, lastY, plotRight, lastY, "#475569", [2, 4], isPixel);
        }
        drawRightPricePill(ctx, layout.padLeft + layout.plotW + 2, clampedLastY, layout.padRight - 3,
            layout.h, lastPt.price.toFixed(decimals), isUp ? "#dc2626" : "#16a34a", "#ffffff", isPixel);
    }

    const snap = opts ? opts.snapCrosshair !== false : true;
    const historyXs = history.map(bar => historySlotToX(bar.slot));
    const minuteXs = parsed.map(point => slotToX(point.slot));
    const hoverX = opts.hoverX;
    const hoversIntraday = opts.hoverActive && isIntradayRegion(intradayRegion, hoverX);
    const readHistory = opts.hoverActive ? !hoversIntraday : !lastPt || !hasIntradayRegion;
    const hoverIdx = hoversIntraday ? nearestChartIndex(minuteXs, hoverX) : -1;
    const hasFreeHover =
        !snap &&
        hoversIntraday &&
        Number.isFinite(opts && opts.hoverX) &&
        Number.isFinite(opts && opts.hoverY);
    const activeIdx = hoverIdx >= 0 && hoverIdx < parsed.length ? hoverIdx : parsed.length - 1;
    const activePt = parsed[activeIdx];
    let readoutHtml;

    if (historyAxis && readHistory) {
        const historyIndex = opts.hoverActive ? nearestChartIndex(historyXs, hoverX) : history.length - 1;
        const bar = history[historyIndex];
        drawHistoricalHover(ctx, bar, layout, opts, historyXs[historyIndex], historyAxis, liveLeft, decimals);
        readoutHtml = `日 K ${formatKlineReadout(bar, bar.prevClose, decimals)}`;
    } else if (hasFreeHover) {
        const hx = Math.max(liveLeft, Math.min(plotRight, opts.hoverX));
        const hy = Math.max(layout.mainTop, Math.min(layout.mainBottom, opts.hoverY));
        const cursorPrice = yMax - ((hy - layout.mainTop) / Math.max(layout.mainH, 1)) * yRange;
        const cursorPct = prevClose > 0 ? ((cursorPrice - prevClose) / prevClose) * 100 : 0;
        const cursorSlot = start + (hx - liveLeft) / liveWidth * span;
        const cursorTime = cursorSlot < 0 || cursorSlot > INTRADAY_SESSION_SLOTS ? "交易时段外" : slotToMinute(cursorSlot);
        const curSign = cursorPct > 0 ? "+" : "";
        const curCls = cursorPct > 0 ? "up" : cursorPct < 0 ? "down" : "";
        const pctText = `${curSign}${cursorPct.toFixed(2)}%`;

        drawDashedLine(ctx, hx, layout.mainTop, hx, layout.volBottom, "#facc15", [3, 3], isPixel);
        drawDashedLine(ctx, liveLeft, hy, plotRight, hy, "#facc15", [3, 3], isPixel);
        drawRightPricePill(
            ctx,
            layout.padLeft + layout.plotW + 2,
            hy,
            layout.padRight - 3,
            layout.h,
            cursorPrice.toFixed(decimals),
            "#facc15",
            "#161100",
            isPixel,
        );
        if (liveWidth >= 52) {
            drawLeftAxisPill(ctx, liveLeft + 2, hy, layout.h, pctText, "#facc15", "#161100", isPixel);
        }

        const nearCurve =
            hoverIdx >= 0 &&
            hoverIdx < parsed.length &&
            Math.abs(slotToX(activePt.slot) - hx) <= Math.max(10, liveWidth / 24);
        const curveHint = nearCurve ? ` · 线 ${activePt.price.toFixed(decimals)}` : "";
        readoutHtml =
            `自由 ${escapeHtml(cursorTime)} · ` +
            `<strong class="${curCls}">${cursorPrice.toFixed(decimals)} (${pctText})</strong>${curveHint}`;
    } else if (lastPt) {
        if (hoverIdx >= 0 && hoverIdx < parsed.length) {
            const hx = slotToX(activePt.slot);
            const rawHy = priceToY(activePt.price);
            const hy = Math.max(layout.mainTop, Math.min(layout.mainBottom, rawHy));
            drawDashedLine(ctx, hx, layout.mainTop, hx, layout.volBottom, "#94a3b8", [3, 3], isPixel);
            if (rawHy >= layout.mainTop && rawHy <= layout.mainBottom) {
                drawDashedLine(ctx, liveLeft, hy, plotRight, hy, "#94a3b8", [3, 3], isPixel);
                ctx.save();
                ctx.beginPath();
                ctx.rect(liveLeft, layout.mainTop, liveWidth, layout.mainH);
                ctx.clip();
                if (isPixel) {
                    ctx.fillStyle = "#000000";
                    ctx.fillRect(Math.round(hx) - 3, Math.round(hy) - 3, 7, 7);
                    ctx.fillStyle = "#ffffff";
                    ctx.fillRect(Math.round(hx) - 2, Math.round(hy) - 2, 5, 5);
                } else {
                    ctx.fillStyle = "#ffffff";
                    ctx.beginPath();
                    ctx.arc(hx, hy, 2.8, 0, Math.PI * 2);
                    ctx.fill();
                }
                ctx.restore();
            }
            drawRightPricePill(
                ctx,
                layout.padLeft + layout.plotW + 2,
                hy,
                layout.padRight - 3,
                layout.h,
                activePt.price.toFixed(decimals),
                "#38bdf8",
                "#062236",
                isPixel,
            );
        }

        const pctVal = prevClose > 0 ? ((activePt.price - prevClose) / prevClose) * 100 : 0;
        const pctSign = pctVal > 0 ? "+" : "";
        const pctCls = pctVal > 0 ? "up" : pctVal < 0 ? "down" : "";
        const livePrice = activePt.price.toFixed(decimals);
        const change = `${pctSign}${pctVal.toFixed(2)}%`;
        readoutHtml =
            `${escapeHtml(activePt.minute)} · ` +
            `<strong class="${pctCls}">${livePrice} (${change})</strong> · ` +
            `均 <span class="leg-ma5">${activePt.avg.toFixed(decimals)}</span> · ` +
            `量 ${fmtChartVol(activePt.vol)}`;
    } else {
        readoutHtml = "当前视野暂无成交数据";
    }
    const historyStatus = hasHistoryRegion ? intradayHistoryStatus(view) : "";
    if (historyStatus) {
        readoutHtml = `${historyStatus} · ${readoutHtml}`;
    }
    const legendHtml =
        `<span style="color:${lineColor}">—现价</span>` +
        `<span class="leg-ma5">—均价</span>` +
        (costLabel ? `<span class="leg-cost">${costLabel}</span>` : "") +
        (history.length ? "<span>历史日 K</span>" : "");

    const visibleDays = new Set(lastPt ? [data.trading_date] : []);
    const markerOptions = {
        ...opts,
        tradeMarkerWidthLimit: hasHistoryRegion ? liveWidth : Infinity,
        tradeMarkerZoom: Math.max(yZoom, INTRADAY_SESSION_SLOTS / minuteScaleSpan),
    };
    const tradeHits = hasIntradayRegion ? drawTradeMarkers(ctx, data, liveLayout, markerOptions, group => {
        const slot = minuteToSlot(group.anchor);
        if (slot < start || slot > end) {
            return null;
        }
        const price = Number(group.average_price);
        const curvePrice = intradayTradeCurvePrice(parsed, group.anchor, slot);
        return {
            x: slotToX(slot),
            labelBaseY: priceToY(price),
            anchorY: curvePrice === null ? null : priceToY(curvePrice),
            spacing: 24,
            edge: price > yMax ? "↑" : price < yMin ? "↓" : "",
        };
    }, visibleDays) : [];

    return {
        empty: false,
        mode: "intraday",
        tradeHits,
        layout,
        ...intradayRegion,
        historyCount: history.length,
        historyStart: hasHistoryRegion ? historyStart : undefined,
        historySpan: hasHistoryRegion ? historyEnd - historyStart : undefined,
        minuteScaleSpan,
        historyScaleSpan,
        start,
        span,
        priceOffset,
        yZoom, yScale, yMin, yMax,
        historyYMin: historyAxis?.yMin,
        historyYMax: historyAxis?.yMax,
        lastSlot: allPoints[allPoints.length - 1].slot,
        slots: [...history.map(bar => bar.slot), ...parsed.map(pt => pt.slot)],
        xs: [...historyXs, ...minuteXs],
        readoutHtml,
        legendHtml,
    };
}

/** 在任意尺寸 Canvas 上渲染多周期 K 线图（返回 renderMeta 与当前读数摘要）。 */
function drawKlineCanvas(ctx, data, layout, opts) {
    const rawBars = (data && data.bars) || [];
    const decimals = resolveChartPriceDecimals(data);
    if (!rawBars.length) {
        return {
            empty: true,
            emptyMessage: (data && data.error_message) || "暂无该周期 K 线数据",
            readoutHtml: "暂无 K 线数据",
            legendHtml: "",
        };
    }

    const compact = Boolean(opts && opts.compact);
    const showMa = opts ? opts.showMa !== false : true;
    const totalBars = rawBars.length;
    const defaultVisible = compact ? (layout.plotW < 260 ? 36 : 52) : (layout.plotW < 420 ? 55 : 92);
    const reqVisible = opts && Number.isFinite(opts.klineVisibleBars) && opts.klineVisibleBars > 0
        ? Math.round(opts.klineVisibleBars)
        : defaultVisible;
    const minVisible = Math.min(totalBars, 12);
    const maxVisible = Math.max(minVisible, Math.min(totalBars, reqVisible));
    const maxPan = Math.max(0, totalBars - maxVisible);
    const rawPan = opts && Number.isFinite(opts.klinePanOffset) ? Math.round(opts.klinePanOffset) : 0;
    const panOffset = Math.max(0, Math.min(maxPan, rawPan));
    const endIdx = Math.max(0, totalBars - panOffset);
    const startIdx = Math.max(0, endIdx - maxVisible);
    const bars = rawBars.slice(startIdx, endIdx).map((b) => ({
        time: b.bar_time,
        open: Number(b.open),
        high: Number(b.high),
        low: Number(b.low),
        close: Number(b.close),
        vol: Math.max(0, Number(b.volume || 0)),
    }));
    const maObj = (data && data.ma) || {};
    const sliceMa = (arr) =>
        Array.isArray(arr)
            ? arr.slice(startIdx, endIdx).map((v) => (v === null || v === undefined ? null : Number(v)))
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
        if (showMa) {
            [ma5[idx], ma10[idx], ma20[idx]].forEach((mv) => {
                if (mv !== null && Number.isFinite(mv)) {
                    yMax = Math.max(yMax, mv);
                    yMin = Math.min(yMin, mv);
                }
            });
        }
    });
    if (!Number.isFinite(yMax) || !Number.isFinite(yMin)) {
        return { empty: true, emptyMessage: "K 线价格数据异常", readoutHtml: "--", legendHtml: "" };
    }

    const lastBar = bars[bars.length - 1];
    const refClose = lastBar.close;
    // 只根据当前可见 K 线及已开启的均线留白，忽略分时图的纵轴偏好。
    ({ yMin, yMax } = paddedKlinePriceRange(yMin, yMax));
    const yRange = Math.max(yMax - yMin, CHART_MIN_PRICE);
    const priceToY = (p) => layout.mainTop + ((yMax - p) / yRange) * layout.mainH;

    const count = bars.length;
    const step = layout.plotW / Math.max(count, 1);
    const candleW = Math.max(1, Math.min(18, Math.floor(step * 0.68)));
    const barCenterX = (i) => layout.padLeft + (i + 0.5) * step;

    const isPixel = Boolean(opts && opts.isPixelTheme);
    ctx.font = isPixel
        ? '10px "FusionPixel10", ui-monospace, monospace'
        : compact
        ? "10px ui-monospace, SFMono-Regular, Menlo, monospace"
        : "11px ui-monospace, SFMono-Regular, Menlo, monospace";
    const midPrice = (yMax + yMin) / 2;
    for (const price of [yMax, midPrice, yMin]) {
        const y = priceToY(price);
        drawDashedLine(ctx, layout.padLeft, y, layout.padLeft + layout.plotW, y, "#1c283d", [2, 3], isPixel);
        if (layout.showPriceScale === false) {
            continue;
        }
        ctx.fillStyle = "#8ea0b8";
        ctx.textAlign = "right";
        ctx.textBaseline = "middle";
        ctx.fillText(price.toFixed(decimals), layout.w - 3, y);
    }

    const volumeDivider = layout.volTop - 3;
    drawDashedLine(ctx, layout.padLeft, volumeDivider, layout.padLeft + layout.plotW, volumeDivider,
        "#1c283d", [2, 2], isPixel);
    if (totalBars > count) {
        const trackY = Math.round(layout.volTop - 5);
        const thumbX = Math.round(layout.padLeft + (layout.plotW * startIdx) / totalBars);
        const thumbW = Math.max(10, Math.round((layout.plotW * count) / totalBars));
        ctx.fillStyle = "rgba(30, 41, 59, 0.9)";
        ctx.fillRect(layout.padLeft, trackY, layout.plotW, 2);
        ctx.fillStyle = panOffset > 0 ? "#facc15" : "#38bdf8";
        ctx.fillRect(thumbX, trackY, Math.min(layout.padLeft + layout.plotW - thumbX, thumbW), 2);
    }
    const tickIndices = compact
        ? [...new Set([0, count - 1])]
        : [...new Set([0, Math.floor(count / 3), Math.floor((count * 2) / 3), count - 1])];
    const visibleTicks = layout.showTimeScale === false ? [] : tickIndices;
    visibleTicks.forEach((ti) => {
        const tx = barCenterX(ti);
        const rawTime = String(bars[ti].time || "");
        const shortLabel = rawTime.length > 10 ? rawTime.slice(5, 16) : rawTime.slice(2);
        ctx.fillStyle = "#7c8fa8";
        ctx.textAlign = ti === 0 ? "left" : ti === count - 1 ? "right" : "center";
        ctx.textBaseline = "top";
        ctx.fillText(shortLabel, tx, layout.volBottom + 4);
    });

    // 成交量柱绘制在独立副图区
    bars.forEach((bar, index) => {
        drawKlineVolume(ctx, bar, barCenterX(index), candleW, layout, maxVol);
    });

    // 裁剪主图区域，防止纵轴放大/固定比例时蜡烛与均线越界遮挡副图
    ctx.save();
    ctx.beginPath();
    ctx.rect(layout.padLeft, layout.mainTop, layout.plotW, layout.mainH);
    ctx.clip();

    bars.forEach((bar, index) => {
        drawCandle(ctx, bar, barCenterX(index), candleW, priceToY, isPixel);
    });

    if (showMa) {
        const drawMaSeries = (series, color) => {
            if (isPixel) {
                let seg = [];
                series.forEach((mv, idx) => {
                    if (mv === null || !Number.isFinite(mv)) {
                        if (seg.length) {
                            drawPixelPolyline(ctx, seg, color, 1);
                            seg = [];
                        }
                        return;
                    }
                    seg.push([barCenterX(idx), priceToY(mv)]);
                });
                if (seg.length) {
                    drawPixelPolyline(ctx, seg, color, 1);
                }
                return;
            }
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
            ctx.lineWidth = 1.2;
            ctx.stroke();
        };
        drawMaSeries(ma5, "#facc15");
        drawMaSeries(ma10, "#d87cff");
        drawMaSeries(ma20, "#38bdf8");
    }

    const costLabel = drawChartCost(ctx, data, opts, layout, yMin, yMax, priceToY, decimals);
    ctx.restore();

    const lastY = priceToY(lastBar.close);
    const clampedLastY = Math.max(layout.mainTop, Math.min(layout.mainBottom, lastY));
    if (lastY >= layout.mainTop && lastY <= layout.mainBottom) {
        drawDashedLine(ctx, layout.padLeft, lastY, layout.padLeft + layout.plotW, lastY, "#475569", [2, 4], isPixel);
    }
    drawRightPricePill(
        ctx,
        layout.padLeft + layout.plotW + 2,
        clampedLastY,
        layout.padRight - 3,
        layout.h,
        lastBar.close.toFixed(decimals),
        lastBar.close >= lastBar.open ? "#dc2626" : "#16a34a",
        "#ffffff",
        isPixel,
    );

    const snap = opts ? opts.snapCrosshair !== false : true;
    const hoverIdx = opts && typeof opts.hoverIdx === "number" ? opts.hoverIdx : -1;
    const hasFreeHover =
        !snap &&
        Boolean(opts && opts.hoverActive) &&
        Number.isFinite(opts && opts.hoverX) &&
        Number.isFinite(opts && opts.hoverY);
    const activeIdx = hoverIdx >= 0 && hoverIdx < bars.length ? hoverIdx : bars.length - 1;
    const activeBar = bars[activeIdx];
    const hasTime = String(activeBar.time).length > 10;
    const shortTime = compact && hasTime ? String(activeBar.time).slice(5, 16) : activeBar.time;
    let readoutHtml;

    if (hasFreeHover) {
        const hx = Math.max(layout.padLeft, Math.min(layout.padLeft + layout.plotW, opts.hoverX));
        const hy = Math.max(layout.mainTop, Math.min(layout.mainBottom, opts.hoverY));
        const cursorPrice = yMax - ((hy - layout.mainTop) / Math.max(layout.mainH, 1)) * yRange;
        const cursorPct = refClose > 0 ? ((cursorPrice - refClose) / refClose) * 100 : 0;
        const curSign = cursorPct > 0 ? "+" : "";
        const curCls = cursorPct > 0 ? "up" : cursorPct < 0 ? "down" : "";
        const pctText = `${curSign}${cursorPct.toFixed(2)}%`;

        drawDashedLine(ctx, hx, layout.mainTop, hx, layout.volBottom, "#facc15", [3, 3], isPixel);
        drawDashedLine(ctx, layout.padLeft, hy, layout.padLeft + layout.plotW, hy, "#facc15", [3, 3], isPixel);
        drawRightPricePill(
            ctx,
            layout.padLeft + layout.plotW + 2,
            hy,
            layout.padRight - 3,
            layout.h,
            cursorPrice.toFixed(decimals),
            "#facc15",
            "#161100",
            isPixel,
        );
        drawLeftAxisPill(ctx, layout.padLeft + 2, hy, layout.h, pctText, "#facc15", "#161100", isPixel);
        readoutHtml =
            `自由 <strong class="${curCls}">${cursorPrice.toFixed(decimals)} (${pctText} 较现价)</strong>` +
            ` · ${escapeHtml(shortTime)} 收${activeBar.close.toFixed(decimals)}`;
    } else {
        if (hoverIdx >= 0 && hoverIdx < bars.length) {
            const hx = barCenterX(activeIdx);
            const rawHy = priceToY(activeBar.close);
            const hy = Math.max(layout.mainTop, Math.min(layout.mainBottom, rawHy));
            drawDashedLine(ctx, hx, layout.mainTop, hx, layout.volBottom, "#94a3b8", [3, 3], isPixel);
            if (rawHy >= layout.mainTop && rawHy <= layout.mainBottom) {
                drawDashedLine(ctx, layout.padLeft, hy, layout.padLeft + layout.plotW, hy, "#94a3b8", [3, 3], isPixel);
            }
            drawRightPricePill(
                ctx,
                layout.padLeft + layout.plotW + 2,
                hy,
                layout.padRight - 3,
                layout.h,
                activeBar.close.toFixed(decimals),
                "#38bdf8",
                "#062236",
                isPixel,
            );
        }

        const prevRef = bars[activeIdx - 1]?.close ?? activeBar.open;
        readoutHtml = formatKlineReadout({ ...activeBar, time: shortTime }, prevRef, decimals);
    }

    const legParts = [];
    if (showMa) {
        legParts.push(`<span class="leg-ma5">M5 ${fmtOptNum(ma5[activeIdx], decimals)}</span>`);
        legParts.push(`<span class="leg-ma10">M10 ${fmtOptNum(ma10[activeIdx], decimals)}</span>`);
        legParts.push(`<span class="leg-ma20">M20 ${fmtOptNum(ma20[activeIdx], decimals)}</span>`);
    }
    if (costLabel) {
        legParts.push(`<span class="leg-cost">${costLabel}</span>`);
    }

    const indexByTime = new Map(bars.map((bar, idx) => [bar.time, idx]));
    const visibleDays = new Set(bars.map(bar => bar.time.slice(0, 10)));
    const markerOptions = { ...opts, tradeMarkerZoom: Math.min(totalBars, defaultVisible) / count };
    const tradeHits = drawTradeMarkers(ctx, data, layout, markerOptions, group => {
        const idx = indexByTime.get(group.anchor);
        if (idx === undefined) {
            return null;
        }
        const price = group.side === "BUY" ? bars[idx].low : bars[idx].high;
        const priceY = priceToY(price);
        return { x: barCenterX(idx), labelBaseY: priceY, anchorY: priceY, spacing: 14 };
    }, visibleDays);

    return {
        empty: false,
        mode: "kline",
        tradeHits,
        layout,
        count,
        step,
        totalBars,
        defaultVisible,
        visibleCount: count,
        yMin, yMax,
        startIdx,
        endIdx,
        panOffset,
        maxPan,
        readoutHtml,
        legendHtml: legParts.join(""),
    };
}

/** 高 DPI 通用图表绘制入口（自动适配容器尺寸与分时/K 线模式）。 */
function drawChartCanvas(canvas, data, opts) {
    if (!canvas || !data) {
        return null;
    }

    const compact = Boolean(opts?.compact);
    const minHeight = compact ? 16 : 40;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 40 || rect.height < minHeight) {
        return null;
    }
    const isPixel = Boolean(opts && opts.isPixelTheme);
    const dpr = isPixel ? 1 : Math.max(1, Math.min(window.devicePixelRatio || 1, 3));
    const cssW = Math.floor(rect.width);
    const cssH = Math.floor(rect.height);
    const showTimeScale = !compact || cssH >= 40;
    if (canvas.width !== Math.floor(cssW * dpr) || canvas.height !== Math.floor(cssH * dpr)) {
        canvas.width = Math.floor(cssW * dpr);
        canvas.height = Math.floor(cssH * dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (isPixel) {
        ctx.imageSmoothingEnabled = false;
    }
    ctx.clearRect(0, 0, cssW, cssH);
    ctx.fillStyle = isPixel ? "#04070d" : "#060910";
    ctx.fillRect(0, 0, cssW, cssH);

    // 像素模式下叠加克制的 16px 点阵锚点底纹
    if (isPixel) {
        ctx.fillStyle = "rgba(56, 217, 255, 0.08)";
        for (let gy = 8; gy < cssH; gy += 16) {
            for (let gx = 8; gx < cssW; gx += 16) {
                ctx.fillRect(gx, gy, 1, 1);
            }
        }
    }

    const layout = {
        w: cssW,
        h: cssH,
        padLeft: compact ? 6 : 10,
        padRight: compact ? 52 : 62,
        padTop: compact ? 8 : 12,
        padBottom: compact ? 18 : 22,
        showTimeScale,
    };
    // 极矮的卡片让时间标签腾出空间，给主图和成交量区保留绘制高度。
    if (!showTimeScale) {
        layout.padTop = 3;
        layout.padBottom = 3;
    } else if (compact && cssH < 76) {
        layout.padTop = 5;
        layout.padBottom = 14;
    }
    layout.plotW = Math.max(36, cssW - layout.padLeft - layout.padRight);
    layout.showTradeSummary = !compact || cssH >= 56;
    const hasTradeSummary = !opts?.privacyMode && data.trade_markers?.some(group => !group.anchor);
    if (layout.showTradeSummary && hasTradeSummary) {
        layout.padTop += 18;
    }

    const availablePlotH = cssH - layout.padTop - layout.padBottom;
    const totalPlotH = compact ? availablePlotH : Math.max(50, availablePlotH);
    const volumeGap = compact ? Math.min(7, Math.floor(totalPlotH / 12)) : 10;
    layout.mainTop = layout.padTop;
    layout.mainH = Math.floor(totalPlotH * 0.73);
    layout.mainBottom = layout.mainTop + layout.mainH;
    layout.volTop = layout.mainBottom + volumeGap;
    layout.volBottom = layout.padTop + totalPlotH;
    const availableVolumeH = layout.volBottom - layout.volTop;
    layout.volH = compact ? availableVolumeH : Math.max(14, availableVolumeH);
    layout.showPriceScale = !compact || layout.mainH >= 26;

    if (data.period === "intraday") {
        return drawIntradayCanvas(ctx, data, layout, opts);
    }
    return drawKlineCanvas(ctx, data, layout, opts);
}

function nearestChartIndex(positions, x, start = 0, end = positions.length) {
    let nearest = -1;
    let minDistance = Infinity;
    for (let index = start; index < end; index += 1) {
        const distance = Math.abs(positions[index] - x);
        if (distance < minDistance) {
            nearest = index;
            minDistance = distance;
        }
    }
    return nearest;
}

/** 将鼠标/触屏客户端 X 坐标映射到鼠标所在区域的最近数据点。 */
function hitTestChartX(canvas, renderMeta, clientX) {
    if (!canvas || !renderMeta || renderMeta.empty) {
        return -1;
    }
    const rect = canvas.getBoundingClientRect();
    const relX = clientX - rect.left;
    if (renderMeta.mode === "intraday" && renderMeta.xs?.length) {
        const { xs, historyCount } = renderMeta;
        return isIntradayRegion(renderMeta, relX)
            ? nearestChartIndex(xs, relX, historyCount)
            : nearestChartIndex(xs, relX, 0, historyCount);
    }
    if (renderMeta.mode === "kline" && renderMeta.count > 0) {
        const rawIdx = Math.floor((relX - renderMeta.layout.padLeft) / renderMeta.step);
        return Math.max(0, Math.min(renderMeta.count - 1, rawIdx));
    }
    return -1;
}

/** 计算指针在图表 Canvas 内的完整命中信息（支持吸附点与自由坐标双模式）。 */
function hitTestChartPointer(canvas, renderMeta, clientX, clientY) {
  if (!canvas || !renderMeta || renderMeta.empty || !renderMeta.layout) {
    return { active: false, idx: -1, relX: NaN, relY: NaN, inRightAxis: false };
  }
  const rect = canvas.getBoundingClientRect();
  const relX = clientX - rect.left;
  const relY = clientY - rect.top;
  const layout = renderMeta.layout;
  const idx = hitTestChartX(canvas, renderMeta, clientX);
  const inRightAxis = relX >= layout.padLeft + layout.plotW;
  const active = relX >= 0 && relX <= layout.w && relY >= 0 && relY <= layout.h;
  return { active, idx, relX, relY, inRightAxis };
}
