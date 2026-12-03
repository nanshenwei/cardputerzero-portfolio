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
  return 240;
}

function slotToMinute(slot) {
  const s = Math.max(0, Math.min(240, Math.round(Number(slot) || 0)));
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

/** B/S 表示成交方向；日期摘要放在独立栏，不占用虚构的分钟坐标。 */
function drawTradeMarkers(ctx, data, layout, options, locate, visibleDays) {
    const hits = [];
    if (options.privacyMode || !data.trade_markers?.length) {
        return hits;
    }
    ctx.save();
    const palette = tradePalette();
    ctx.font = "bold 11px " + palette["font-mono"];
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const summaries = new Map();
    for (const group of data.trade_markers || []) {
        if (!group.fills?.length) {
            continue;
        }
        const buy = group.side === "BUY";
        const color = buy ? palette.up : palette.down;
        if (!group.anchor) {
            const day = group.fills[0].day;
            if (visibleDays.has(day)) {
                if (!summaries.has(day)) {
                    summaries.set(day, []);
                }
                summaries.get(day).push(group);
            }
            continue;
        }
        const point = locate(group);
        if (!point) {
            continue;
        }
        const glyph = (buy ? "B" : "S") + (point.edge || "");
        const width = Math.min(point.edge ? 24 : 14, Math.max(3, point.spacing));
        const x = Math.min(layout.padLeft + layout.plotW - width / 2, Math.max(layout.padLeft + width / 2, point.x));
        const labelY = point.y + (buy ? 9 : -9);
        const y = Math.max(layout.mainTop + 6, Math.min(layout.mainBottom - 6, labelY));
        ctx.fillStyle = color;
        ctx.fillRect(x - width / 2, y - 6, width, 12);
        if (width >= 8) {
            ctx.fillStyle = palette.bg;
            ctx.fillText(glyph, x, y);
        }
        hits.push({ x, y, width, height: 12, groups: [group] });
    }
    if (summaries.size) {
        const groups = Array.from(summaries.values()).flat();
        const directions = [...new Set(groups.map(group => group.side === "BUY" ? "买" : "卖"))].join("/");
        const dates = [...summaries.keys()];
        const dateLabel = dates.length === 1 ? dates[0].slice(5) : `${dates.length}日`;
        const label = `${dateLabel} ${directions}·按日汇总`;
        const width = ctx.measureText(label).width + 8;
        const x = layout.padLeft + layout.plotW / 2;
        const y = layout.mainTop - 10;
        ctx.fillStyle = palette.card;
        ctx.fillRect(x - width / 2, y - 7, width, 14);
        ctx.fillStyle = palette.text;
        ctx.fillText(label, x, y);
        hits.push({ x, y, width, height: 14, groups });
    }
    ctx.restore();
    return hits;
}

function tradeHitAt(hits, point) {
    if (!point || !hits) {
        return null;
    }
    const groups = new Set();
    let closest = null;
    let best = Infinity;
    for (const hit of hits) {
        const dx = Math.abs(point.relX - hit.x);
        const dy = Math.abs(point.relY - hit.y);
        const distance = dx * dx + dy * dy;
        if (dx <= hit.width / 2 + 1 && dy <= hit.height / 2 + 1) {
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
    constructor(canvas, redraw) {
        this.canvas = canvas;
        this.redraw = redraw;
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
        const meta = drawChartCanvas(this.canvas, data, {
            ...options,
            hoverIdx: this.hover?.idx ?? -1,
            hoverActive: Boolean(this.hover),
            hoverX: this.hover?.relX,
            hoverY: this.hover?.relY,
            klineVisibleBars: this.visibleBars,
            klinePanOffset: this.panOffset,
        });
        this.meta = meta;
        this.showTradeDetail(tradeHitAt(meta?.tradeHits, this.hover));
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
        }
    }

    setKlineWindow(count, pan) {
        this.visibleBars = count;
        this.panOffset = pan;
        this.redraw();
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
        this.showTradeDetail(tradeHitAt(this.meta?.tradeHits, next));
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
                const hit = tradeHitAt(this.meta?.tradeHits, point);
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
const WHEEL_ZOOM_RATIO = 1.02;

function getIntradayView(canvas, data) {
    const key = `${data.symbol}|${data.trading_date}`;
    let view = intradayViews.get(canvas);
    if (!view || view.key !== key) {
        view = { key, start: 0, span: 240 };
        intradayViews.set(canvas, view);
    }
    return view;
}

function resetIntradayView(canvas) {
    const view = intradayViews.get(canvas);
    if (view) {
        Object.assign(view, { start: 0, span: 240, yZoom: 1, yScale: "auto", priceOffset: 0 });
    }
}

// 允许左右留出少量空白，全天视图也能跟手移动，同时至少保留一个交易点。
function clampIntradayStart(start, span, meta) {
    const earliest = Math.max(-span / 4, meta.firstSlot - span);
    const latest = Math.min(240 - span + span / 4, meta.lastSlot);
    return Math.max(earliest, Math.min(latest, start));
}

/** 左右鼠标键共享拖动原点；指针离开画布后继续接收移动，触屏仍使用十字光标。 */
function bindChartDrag(canvas, getMeta, setKlineWindow, redraw) {
    let drag = null;
    let rightDragged = false;
    canvas.addEventListener("pointerdown", event => {
        const meta = getMeta();
        if (event.pointerType !== "mouse" || ![0, 2].includes(event.button) || !meta?.layout) {
            return;
        }
        rightDragged = false;
        if (event.button === 2 && event.shiftKey) {
            return;
        }
        const view = intradayViews.get(canvas);
        drag = {
            id: event.pointerId, right: event.button === 2, x: event.clientX, y: event.clientY,
            meta, view, start: view?.start, offset: view?.priceOffset || 0,
        };
        canvas.setPointerCapture(event.pointerId);
    });
    canvas.addEventListener("pointermove", event => {
        if (!drag || drag.id !== event.pointerId) {
            return;
        }
        const dx = event.clientX - drag.x;
        const dy = event.clientY - drag.y;
        if (!canvas.classList.contains("chart-dragging") && Math.hypot(dx, dy) < 3) {
            return;
        }
        const meta = drag.meta;
        if (getMeta()?.mode !== meta.mode) {
            return;
        }
        canvas.classList.add("chart-dragging");
        rightDragged = drag.right;
        if (meta.mode === "kline") {
            const pan = Math.round(meta.panOffset + dx / meta.step);
            const next = Math.max(0, Math.min(meta.maxPan, pan));
            if (next !== getMeta().panOffset) {
                setKlineWindow(meta.visibleCount, next);
            }
            return;
        }

        const view = drag.view;
        if (!view || view !== intradayViews.get(canvas)) {
            return;
        }
        view.start = clampIntradayStart(drag.start - dx * view.span / meta.layout.plotW, view.span, meta);
        const shift = dy * (meta.yMax - meta.yMin) / meta.layout.mainH;
        const minMove = Math.max(0.0001 - meta.yMin, meta.minPrice - meta.yMax);
        const maxMove = meta.maxPrice - meta.yMin;
        view.priceOffset = drag.offset + Math.max(minMove, Math.min(maxMove, shift));
        redraw();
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
}

/** 时间轴只调横轴，分时主区联动两轴，K 线纵轴始终由可见蜡烛和均线决定。 */
function bindChartNavigation(chart) {
    const { canvas, redraw } = chart;
    const getMeta = () => chart.meta;
    const setKlineWindow = (count, pan) => chart.setKlineWindow(count, pan);
    bindChartDrag(canvas, getMeta, setKlineWindow, redraw);
    let barRemainder = 0;
    canvas.addEventListener("wheel", (event) => {
        const meta = getMeta();
        if (!meta || meta.empty || !meta.layout) {
            return;
        }
        const hit = hitTestChartPointer(canvas, meta, event.clientX, event.clientY);
        const layout = meta.layout;
        const bottom = hit.relY >= layout.mainBottom && !hit.inRightAxis;
        const leftAxis = hit.relX <= layout.padLeft + (meta.mode === "intraday" ? 34 : 0);
        const priceAxis = !bottom && (hit.inRightAxis || leftAxis);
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
        const anchor = Math.max(0, Math.min(1, (hit.relX - layout.padLeft) / layout.plotW));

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
            const pan = Math.round(meta.panOffset + (meta.visibleCount - count) * (1 - anchor));
            setKlineWindow(count, Math.max(0, Math.min(meta.totalBars - count, pan)));
            return;
        }

        const view = intradayViews.get(canvas);
        if (!view) {
            return;
        }
        if (!priceAxis) {
            const span = Math.min(240, Math.max(10, view.span * factor));
            const cursorSlot = view.start + anchor * view.span;
            const start = cursorSlot - span * anchor;
            // 指针落在尚未开市的空白区时，窗口内至少保留距离指针最近的成交点。
            const nearest = meta.slots[hit.idx];
            const startWithTrade = Math.min(nearest, Math.max(nearest - span, start));
            view.start = clampIntradayStart(startWithTrade, span, meta);
            view.span = span;
        }
        if (!bottom) {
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
  const h = 15;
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

function drawLeftPctPill(ctx, x, y, maxH, text, bgColor, textColor, isPixel) {
  const h = 15;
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

    const groups = privacy ? [] : (sparkData?.trade_markers || []);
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
        const summaries = new Set();
        ctx.save();
        ctx.font = "bold 10px " + palette["font-mono"];
        ctx.textBaseline = "top";
        for (const group of groups) {
            const buy = group.side === "BUY";
            if (!group.anchor) {
                summaries.add(buy ? "B" : "S");
                continue;
            }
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
        if (summaries.size) {
            const label = "日" + [...summaries].join("/");
            ctx.fillStyle = palette.card;
            const width = ctx.measureText(label).width + 2;
            canvas.tradeHits.push({ x: width / 2, y: 5, width, height: 11, groups: groups.filter(g => !g.anchor) });
            ctx.fillRect(0, 0, width, 11);
            ctx.fillStyle = palette.text;
            ctx.fillText(label, 1, 0);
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
  let minPrice = Infinity;
  let maxPrice = -Infinity;
  let maxVol = 1;
  const allPoints = points.map((pt) => {
    const price = Number(pt.price);
    const avg = Number(pt.avg_price || pt.price);
    const vol = Math.max(0, Number(pt.volume || 0));
    const slot = minuteToSlot(pt.minute);
    maxDiff = Math.max(maxDiff, Math.abs(price - prevClose), Math.abs(avg - prevClose));
    minPrice = Math.min(minPrice, price, avg);
    maxPrice = Math.max(maxPrice, price, avg);
    maxVol = Math.max(maxVol, vol);
    return { minute: pt.minute, price, avg, vol, slot };
  });

  const view = opts.intradayView;
  let parsed = allPoints.filter(pt => pt.slot >= view.start - 1e-7 && pt.slot <= view.start + view.span + 1e-7);
  if (!parsed.length) {
      view.start = 0;
      view.span = 240;
      parsed = allPoints;
  }
  const { start, span } = view;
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
  const center = prevClose + (view.priceOffset || 0);
  const yMax = center + halfSpan;
  const yMin = Math.max(0.0001, center - halfSpan);
  const yRange = Math.max(yMax - yMin, 0.0001);
  const priceToY = (p) => layout.mainTop + ((yMax - p) / yRange) * layout.mainH;
  const slotToX = (s) => layout.padLeft + ((s - start) / span) * layout.plotW;

  const isPixel = Boolean(opts && opts.isPixelTheme);
  const compact = Boolean(opts && opts.compact);
  const showFiveLevels = !compact && (yScale === "10" || yScale === "20" || halfSpan / Math.max(prevClose, 0.0001) >= 0.075);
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
  if (view.priceOffset && yMin < prevClose && prevClose < yMax) {
      drawDashedLine(ctx, layout.padLeft, priceToY(prevClose), layout.padLeft + layout.plotW,
          priceToY(prevClose), "#475569", [2, 3], isPixel);
  }

  ctx.font = isPixel
    ? '10px "FusionPixel10", ui-monospace, monospace'
    : compact
      ? "10px ui-monospace, SFMono-Regular, Menlo, monospace"
      : "11px ui-monospace, SFMono-Regular, Menlo, monospace";
  gridLevels.forEach((lv) => {
    const gy = priceToY(lv.p);
    drawDashedLine(ctx, layout.padLeft, gy, layout.padLeft + layout.plotW, gy, lv.color, [2, 3], isPixel);
    ctx.fillStyle = lv.pctColor;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillText(lv.p.toFixed(decimals), layout.w - 3, gy);
    if (!compact || lv.edge !== "zero") {
      const pct = prevClose > 0 ? ((lv.p - prevClose) / prevClose) * 100 : 0;
      const offsetY = lv.edge === "top" ? 7 : lv.edge === "bottom" ? -7 : 0;
      ctx.textAlign = "left";
      ctx.fillText(
        (pct > 0 ? "+" : "") + pct.toFixed(2) + "%",
        layout.padLeft + 3,
        gy + offsetY,
      );
    }
  });

  const intervals = compact ? 2 : 4;
  const timeMarks = Array.from({ length: intervals + 1 }, (_, i) => {
      const slot = start + span * i / intervals;
      const label = Math.round(slot) === 120 && !compact ? "11:30/13:00" : slotToMinute(slot);
      return { slot, label };
  }).filter(mark => mark.slot >= 0 && mark.slot <= 240);
  timeMarks.forEach((tm, i) => {
    const gx = slotToX(tm.slot);
    if (i > 0 && i < timeMarks.length - 1) {
      drawDashedLine(ctx, gx, layout.mainTop, gx, layout.volBottom, tm.slot === 120 ? "#334155" : "#1c283d", [2, 3], isPixel);
    }
    ctx.fillStyle = "#7c8fa8";
    ctx.textAlign = i === 0 ? "left" : i === timeMarks.length - 1 ? "right" : "center";
    ctx.textBaseline = "top";
    ctx.fillText(tm.label, gx, layout.volBottom + 4);
  });

  drawDashedLine(ctx, layout.padLeft, layout.volTop - 3, layout.padLeft + layout.plotW, layout.volTop - 3, "#1c283d", [2, 2], isPixel);
  const barW = isPixel ? Math.max(1, Math.floor(layout.plotW / span)) : Math.max(1.2, layout.plotW / span * 0.92);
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
  ctx.save();
  ctx.beginPath();
  ctx.rect(layout.padLeft, layout.mainTop, layout.plotW, layout.mainH);
  ctx.clip();
  if (isPixel) {
    // 真·零抗锯齿 Bresenham 像素折线（现价 2px 硬块 + 均价 1px 黄色硬块）
    const avgCoords = parsed.map((pt) => [slotToX(pt.slot), priceToY(pt.avg)]);
    const priceCoords = parsed.map((pt) => [slotToX(pt.slot), priceToY(pt.price)]);
    drawPixelPolyline(ctx, avgCoords, "#ffe135", 1);
    drawPixelPolyline(ctx, priceCoords, lineColor, compact ? 1 : 2);
  } else {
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

  const costLabel = drawChartCost(ctx, data, opts, layout, yMin, yMax, priceToY, decimals);
  ctx.restore();

  const lastY = priceToY(lastPt.price);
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
    lastPt.price.toFixed(decimals),
    isUp ? "#dc2626" : "#16a34a",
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
  const activeIdx = hoverIdx >= 0 && hoverIdx < parsed.length ? hoverIdx : parsed.length - 1;
  const activePt = parsed[activeIdx];
  let readoutHtml;

  if (hasFreeHover) {
    const hx = Math.max(layout.padLeft, Math.min(layout.padLeft + layout.plotW, opts.hoverX));
    const hy = Math.max(layout.mainTop, Math.min(layout.mainBottom, opts.hoverY));
    const cursorPrice = yMax - ((hy - layout.mainTop) / Math.max(layout.mainH, 1)) * yRange;
    const cursorPct = prevClose > 0 ? ((cursorPrice - prevClose) / prevClose) * 100 : 0;
    const cursorSlot = start + ((hx - layout.padLeft) / Math.max(layout.plotW, 1)) * span;
    const cursorTime = cursorSlot < 0 || cursorSlot > 240 ? "交易时段外" : slotToMinute(cursorSlot);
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
    drawLeftPctPill(ctx, layout.padLeft + 2, hy, layout.h, pctText, "#facc15", "#161100", isPixel);

    const nearCurve =
      hoverIdx >= 0 &&
      hoverIdx < parsed.length &&
      Math.abs(slotToX(activePt.slot) - hx) <= Math.max(10, layout.plotW / 24);
    const curveHint = nearCurve ? ` · 线 ${activePt.price.toFixed(decimals)}` : "";
    readoutHtml =
      `自由 ${escapeHtml(cursorTime)} · ` +
      `<strong class="${curCls}">${cursorPrice.toFixed(decimals)} (${pctText})</strong>${curveHint}`;
  } else {
    if (hoverIdx >= 0 && hoverIdx < parsed.length) {
      const hx = slotToX(activePt.slot);
      const rawHy = priceToY(activePt.price);
      const hy = Math.max(layout.mainTop, Math.min(layout.mainBottom, rawHy));
      drawDashedLine(ctx, hx, layout.mainTop, hx, layout.volBottom, "#94a3b8", [3, 3], isPixel);
      if (rawHy >= layout.mainTop && rawHy <= layout.mainBottom) {
        drawDashedLine(ctx, layout.padLeft, hy, layout.padLeft + layout.plotW, hy, "#94a3b8", [3, 3], isPixel);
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
    readoutHtml =
      `${escapeHtml(activePt.minute)} · ` +
      `<strong class="${pctCls}">${activePt.price.toFixed(decimals)} (${pctSign}${pctVal.toFixed(2)}%)</strong> · ` +
      `均 <span class="leg-ma5">${activePt.avg.toFixed(decimals)}</span> · ` +
      `量 ${fmtChartVol(activePt.vol)}`;
  }
  const legendHtml =
    `<span style="color:${lineColor}">—现价</span>` +
    `<span class="leg-ma5">—均价</span>` +
    (costLabel ? `<span class="leg-cost">${costLabel}</span>` : "");

    const visibleDays = new Set([data.trading_date]);
    const tradeHits = drawTradeMarkers(ctx, data, layout, opts, group => {
        const slot = minuteToSlot(group.anchor);
        if (slot < start || slot > start + span) {
            return null;
        }
        const price = Number(group.average_price);
        const y = Math.max(layout.mainTop + 6, Math.min(layout.mainBottom - 6, priceToY(price)));
        return { x: slotToX(slot), y, spacing: 24, edge: price > yMax ? "↑" : price < yMin ? "↓" : "" };
    }, visibleDays);

  return {
    empty: false,
    mode: "intraday",
    tradeHits,
    layout,
    yZoom, yScale, yMin, yMax, minPrice, maxPrice,
    firstSlot: allPoints[0].slot,
    lastSlot: allPoints[allPoints.length - 1].slot,
    slots: parsed.map(pt => pt.slot),
    xs: parsed.map((pt) => slotToX(pt.slot)),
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
  const rawRange = Math.max(yMax - yMin, yMax * 0.01, 0.01);
  const mid = (yMax + yMin) / 2;
  const half = Math.max((yMax - yMin) / 2 + rawRange * 0.06, mid * 0.005, 0.005);
  yMax = mid + half;
  yMin = Math.max(0.0001, mid - half);
  const yRange = Math.max(yMax - yMin, 0.0001);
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
      ctx.fillStyle = "#8ea0b8";
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      ctx.fillText(price.toFixed(decimals), layout.w - 3, y);
  }

  drawDashedLine(ctx, layout.padLeft, layout.volTop - 3, layout.padLeft + layout.plotW, layout.volTop - 3, "#1c283d", [2, 2], isPixel);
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
  tickIndices.forEach((ti) => {
    const tx = barCenterX(ti);
    const rawTime = String(bars[ti].time || "");
    const shortLabel = rawTime.length > 10 ? rawTime.slice(5, 16) : rawTime.slice(2);
    ctx.fillStyle = "#7c8fa8";
    ctx.textAlign = ti === 0 ? "left" : ti === count - 1 ? "right" : "center";
    ctx.textBaseline = "top";
    ctx.fillText(shortLabel, tx, layout.volBottom + 4);
  });

  const upCol = isPixel ? "#ff2e4c" : "#ef4444";
  const dnCol = isPixel ? "#00e676" : "#22c55e";

  // 成交量柱绘制在独立副图区
  bars.forEach((b, idx) => {
    const cx = barCenterX(idx);
    const isUp = b.close >= b.open;
    const vh = Math.max(1, Math.round((b.vol / maxVol) * layout.volH));
    ctx.fillStyle = isUp ? "rgba(239, 68, 68, 0.52)" : "rgba(34, 197, 94, 0.52)";
    ctx.fillRect(Math.round(cx - candleW / 2), Math.round(layout.volBottom - vh), candleW, vh);
  });

  // 裁剪主图区域，防止纵轴放大/固定比例时蜡烛与均线越界遮挡副图
  ctx.save();
  ctx.beginPath();
  ctx.rect(layout.padLeft, layout.mainTop, layout.plotW, layout.mainH);
  ctx.clip();

  bars.forEach((b, idx) => {
    const cx = barCenterX(idx);
    const isUp = b.close >= b.open;
    const color = isUp ? upCol : dnCol;
    const yHigh = priceToY(b.high);
    const yLow = priceToY(b.low);
    const yOpen = priceToY(b.open);
    const yClose = priceToY(b.close);

    if (isPixel) {
      ctx.fillStyle = color;
      ctx.fillRect(Math.round(cx), Math.round(yHigh), 1, Math.max(1, Math.round(yLow - yHigh)));
    } else {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(Math.round(cx) + 0.5, yHigh);
      ctx.lineTo(Math.round(cx) + 0.5, yLow);
      ctx.stroke();
    }

    const bodyTop = Math.min(yOpen, yClose);
    const bodyH = Math.max(1, Math.abs(yClose - yOpen));
    ctx.fillStyle = color;
    ctx.fillRect(Math.round(cx - candleW / 2), Math.round(bodyTop), candleW, Math.round(bodyH));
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
  const shortTime = compact && String(activeBar.time).length > 10 ? String(activeBar.time).slice(5, 16) : activeBar.time;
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
    drawLeftPctPill(ctx, layout.padLeft + 2, hy, layout.h, pctText, "#facc15", "#161100", isPixel);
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

    const prevRef = activeIdx > 0 ? bars[activeIdx - 1].close : activeBar.open;
    const chgPct = prevRef > 0 ? ((activeBar.close - prevRef) / prevRef) * 100 : 0;
    const chgSign = chgPct > 0 ? "+" : "";
    const chgCls = chgPct > 0 ? "up" : chgPct < 0 ? "down" : "";
    readoutHtml =
      `<strong>${escapeHtml(shortTime)}</strong> ` +
      `开${activeBar.open.toFixed(decimals)} ` +
      `高<span class="up">${activeBar.high.toFixed(decimals)}</span> ` +
      `低<span class="down">${activeBar.low.toFixed(decimals)}</span> ` +
      `收<strong class="${chgCls}">${activeBar.close.toFixed(decimals)}(${chgSign}${chgPct.toFixed(2)}%)</strong> ` +
      `量${fmtChartVol(activeBar.vol)}`;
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
    const tradeHits = drawTradeMarkers(ctx, data, layout, opts, group => {
        const idx = indexByTime.get(group.anchor);
        if (idx === undefined) {
            return null;
        }
        const price = group.side === "BUY" ? bars[idx].low : bars[idx].high;
        return { x: barCenterX(idx), y: priceToY(price), spacing: 14 };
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
  const rect = canvas.getBoundingClientRect();
  if (rect.width < 40 || rect.height < 40) {
    return null;
  }
  const isPixel = Boolean(opts && opts.isPixelTheme);
  const dpr = isPixel ? 1 : Math.max(1, Math.min(window.devicePixelRatio || 1, 3));
  const cssW = Math.floor(rect.width);
  const cssH = Math.floor(rect.height);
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

  const compact = Boolean(opts && opts.compact);
  const layout = {
    w: cssW,
    h: cssH,
    padLeft: compact ? 6 : 10,
    padRight: compact ? 52 : 62,
    padTop: compact ? 8 : 12,
    padBottom: compact ? 18 : 22,
  };
  layout.plotW = Math.max(36, cssW - layout.padLeft - layout.padRight);
    if (!opts?.privacyMode && data.trade_markers?.some(group => !group.anchor)) {
        layout.padTop += 18;
    }
  const totalPlotH = Math.max(50, cssH - layout.padTop - layout.padBottom);
  layout.mainTop = layout.padTop;
  layout.mainH = Math.floor(totalPlotH * 0.73);
  layout.mainBottom = layout.mainTop + layout.mainH;
  layout.volTop = layout.mainBottom + (compact ? 7 : 10);
  layout.volBottom = layout.padTop + totalPlotH;
  layout.volH = Math.max(14, layout.volBottom - layout.volTop);

  if (data.period === "intraday") {
    return drawIntradayCanvas(ctx, data, layout, { ...opts, intradayView: getIntradayView(canvas, data) });
  }
  return drawKlineCanvas(ctx, data, layout, opts);
}

/** 将鼠标/触屏客户端 X 坐标映射为最近的分时点或 K 线柱索引。 */
function hitTestChartX(canvas, renderMeta, clientX) {
  if (!canvas || !renderMeta || renderMeta.empty) {
    return -1;
  }
  const rect = canvas.getBoundingClientRect();
  const relX = clientX - rect.left;
  if (renderMeta.mode === "intraday" && Array.isArray(renderMeta.xs) && renderMeta.xs.length) {
    let bestIdx = 0;
    let bestDist = Infinity;
    renderMeta.xs.forEach((px, idx) => {
      const dist = Math.abs(px - relX);
      if (dist < bestDist) {
        bestDist = dist;
        bestIdx = idx;
      }
    });
    return bestIdx;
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
