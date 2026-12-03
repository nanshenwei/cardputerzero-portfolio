/* carputerStock 原生高 DPI Canvas 图表引擎（列表行内迷你分时 + 监控墙走势格 + 详情大图） */

const CHART_PERIODS = ["intraday", "5m", "15m", "30m", "60m", "1D", "1W", "1M"];
const PERIOD_LABELS = {
  intraday: "分时",
  "5m": "5m",
  "15m": "15m",
  "30m": "30m",
  "60m": "60m",
  "1D": "日K",
  "1W": "周K",
  "1M": "月K",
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

function drawRightPricePill(ctx, x, y, width, maxH, text, bgColor, textColor) {
  const h = 15;
  const top = Math.max(2, Math.min(maxH - h - 2, Math.round(y - h / 2)));
  ctx.save();
  ctx.fillStyle = bgColor;
  ctx.fillRect(x, top, width, h);
  ctx.fillStyle = textColor || "#ffffff";
  ctx.font = "bold 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  ctx.fillText(text, x + width - 3, top + h / 2 + 0.5);
  ctx.restore();
}

/** 绘制表格行内嵌 96x26 迷你当日分时曲线（Sparkline）。 */
function drawSparklineCanvas(canvas, sparkData, changePercent, isPixelTheme) {
  if (!canvas) {
    return;
  }
  const cssW = 96;
  const cssH = 26;
  const dpr = Math.max(1, Math.min(window.devicePixelRatio || 1, 2));
  if (canvas.width !== Math.floor(cssW * dpr) || canvas.height !== Math.floor(cssH * dpr)) {
    canvas.width = Math.floor(cssW * dpr);
    canvas.height = Math.floor(cssH * dpr);
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);

  const rawPoints = (sparkData && sparkData.points) || [];
  if (!rawPoints.length) {
    drawDashedLine(ctx, 2, cssH / 2, cssW - 2, cssH / 2, "#243249", [2, 3]);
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

  const midY = toY(prevClose);
  drawDashedLine(ctx, padX, midY, cssW - padX, midY, "#334155", [2, 2]);

  const lastPt = parsed[parsed.length - 1];
  const chgNum = Number(changePercent);
  const isUp = Number.isFinite(chgNum) ? chgNum >= 0 : lastPt.price >= prevClose;
  const strokeCol = isUp ? (isPixelTheme ? "#ff3b3b" : "#f87171") : (isPixelTheme ? "#00d964" : "#4ade80");

  if (!isPixelTheme && parsed.length >= 2) {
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
  ctx.lineWidth = isPixelTheme ? 1.25 : 1.4;
  ctx.stroke();

  ctx.fillStyle = strokeCol;
  ctx.beginPath();
  ctx.arc(toX(lastPt.slot), toY(lastPt.price), 1.8, 0, Math.PI * 2);
  ctx.fill();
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

  const isPixel = Boolean(opts && opts.isPixelTheme);
  const compact = Boolean(opts && opts.compact);
  const gridLevels = [
    { p: yMax, color: "#1c283d", pctColor: "#ef4444" },
    { p: prevClose, color: "#475569", pctColor: "#8ea0b8" },
    { p: yMin, color: "#1c283d", pctColor: "#22c55e" },
  ];

  ctx.font = compact
    ? "10px ui-monospace, SFMono-Regular, Menlo, monospace"
    : "11px ui-monospace, SFMono-Regular, Menlo, monospace";
  gridLevels.forEach((lv) => {
    const gy = priceToY(lv.p);
    drawDashedLine(ctx, layout.padLeft, gy, layout.padLeft + layout.plotW, gy, lv.color, [2, 3]);
    ctx.fillStyle = lv.pctColor;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillText(lv.p.toFixed(decimals), layout.w - 3, gy);
    if (!compact || lv.p !== prevClose) {
      const pct = prevClose > 0 ? ((lv.p - prevClose) / prevClose) * 100 : 0;
      ctx.textAlign = "left";
      ctx.fillText(
        (pct > 0 ? "+" : "") + pct.toFixed(2) + "%",
        layout.padLeft + 3,
        gy - (lv.p === yMin ? 7 : -7),
      );
    }
  });

  const timeMarks = compact
    ? [
        { slot: 0, label: "09:30" },
        { slot: 120, label: "11:30" },
        { slot: 240, label: "15:00" },
      ]
    : [
        { slot: 0, label: "09:30" },
        { slot: 60, label: "10:30" },
        { slot: 120, label: "11:30/13:00" },
        { slot: 180, label: "14:00" },
        { slot: 240, label: "15:00" },
      ];
  timeMarks.forEach((tm, i) => {
    const gx = slotToX(tm.slot);
    if (i > 0 && i < timeMarks.length - 1) {
      drawDashedLine(ctx, gx, layout.mainTop, gx, layout.volBottom, tm.slot === 120 ? "#334155" : "#1c283d", [2, 3]);
    }
    ctx.fillStyle = "#7c8fa8";
    ctx.textAlign = i === 0 ? "left" : i === timeMarks.length - 1 ? "right" : "center";
    ctx.textBaseline = "top";
    ctx.fillText(tm.label, gx, layout.volBottom + 4);
  });

  drawDashedLine(ctx, layout.padLeft, layout.volTop - 3, layout.padLeft + layout.plotW, layout.volTop - 3, "#1c283d", [2, 2]);
  const barW = Math.max(1.2, layout.plotW / 260);
  parsed.forEach((pt, idx) => {
    const vx = slotToX(pt.slot);
    const vh = Math.max(1, (pt.vol / maxVol) * layout.volH);
    const prevPrice = idx > 0 ? parsed[idx - 1].price : prevClose;
    ctx.fillStyle = pt.price >= prevPrice ? "rgba(239, 68, 68, 0.55)" : "rgba(34, 197, 94, 0.55)";
    ctx.fillRect(vx - barW / 2, layout.volBottom - vh, barW, vh);
  });

  const lastPt = parsed[parsed.length - 1];
  const isUp = lastPt.price >= prevClose;
  const lineColor = isUp ? (isPixel ? "#ff3b3b" : "#f87171") : (isPixel ? "#00d964" : "#4ade80");
  if (!isPixel) {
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
  }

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
  ctx.lineWidth = isPixel ? 1.4 : 1.7;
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

  const avgCost = Number(data.avg_cost_price);
  const showCostLine =
    Boolean(opts && opts.showCost) &&
    !Boolean(opts && opts.privacyMode) &&
    Number.isFinite(avgCost) &&
    avgCost > 0;
  if (showCostLine && avgCost >= yMin && avgCost <= yMax) {
    const cy = priceToY(avgCost);
    drawDashedLine(ctx, layout.padLeft, cy, layout.padLeft + layout.plotW, cy, "#22d3ee", [4, 3]);
    ctx.fillStyle = "#22d3ee";
    ctx.textAlign = "left";
    ctx.textBaseline = "bottom";
    ctx.fillText(`本 ${avgCost.toFixed(decimals)}`, layout.padLeft + 4, cy - 2);
  }

  const lastY = priceToY(lastPt.price);
  drawRightPricePill(
    ctx,
    layout.padLeft + layout.plotW + 2,
    lastY,
    layout.padRight - 3,
    layout.h,
    lastPt.price.toFixed(decimals),
    isUp ? "#dc2626" : "#16a34a",
    "#ffffff",
  );

  const hoverIdx = opts && typeof opts.hoverIdx === "number" ? opts.hoverIdx : -1;
  const activeIdx = hoverIdx >= 0 && hoverIdx < parsed.length ? hoverIdx : parsed.length - 1;
  const activePt = parsed[activeIdx];
  if (hoverIdx >= 0 && hoverIdx < parsed.length) {
    const hx = slotToX(activePt.slot);
    const hy = priceToY(activePt.price);
    drawDashedLine(ctx, hx, layout.mainTop, hx, layout.volBottom, "#94a3b8", [3, 3]);
    drawDashedLine(ctx, layout.padLeft, hy, layout.padLeft + layout.plotW, hy, "#94a3b8", [3, 3]);
    ctx.fillStyle = "#ffffff";
    ctx.beginPath();
    ctx.arc(hx, hy, 2.8, 0, Math.PI * 2);
    ctx.fill();
    drawRightPricePill(
      ctx,
      layout.padLeft + layout.plotW + 2,
      hy,
      layout.padRight - 3,
      layout.h,
      activePt.price.toFixed(decimals),
      "#38bdf8",
      "#062236",
    );
  }

  const pctVal = prevClose > 0 ? ((activePt.price - prevClose) / prevClose) * 100 : 0;
  const pctSign = pctVal > 0 ? "+" : "";
  const pctCls = pctVal > 0 ? "up" : pctVal < 0 ? "down" : "";
  const readoutHtml =
    `${escapeHtml(activePt.minute)} · ` +
    `<strong class="${pctCls}">${activePt.price.toFixed(decimals)} (${pctSign}${pctVal.toFixed(2)}%)</strong> · ` +
    `均 <span class="leg-ma5">${activePt.avg.toFixed(decimals)}</span> · ` +
    `量 ${fmtChartVol(activePt.vol)}`;
  const legendHtml =
    `<span style="color:${lineColor}">—现价</span>` +
    `<span class="leg-ma5">—均价</span>` +
    (showCostLine ? `<span class="leg-cost">--本 ${avgCost.toFixed(decimals)}</span>` : "");

  return {
    empty: false,
    mode: "intraday",
    layout,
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
  const maxVisible = compact ? (layout.plotW < 260 ? 36 : 52) : (layout.plotW < 420 ? 55 : 92);
  const startIdx = Math.max(0, rawBars.length - maxVisible);
  const bars = rawBars.slice(startIdx).map((b) => ({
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

  const rawRange = Math.max(yMax - yMin, yMax * 0.01, 0.01);
  yMax += rawRange * 0.06;
  yMin = Math.max(0, yMin - rawRange * 0.06);
  const yRange = Math.max(yMax - yMin, 0.0001);
  const priceToY = (p) => layout.mainTop + ((yMax - p) / yRange) * layout.mainH;

  const count = bars.length;
  const step = layout.plotW / Math.max(count, 1);
  const candleW = Math.max(2, Math.min(11, Math.floor(step * 0.66)));
  const barCenterX = (i) => layout.padLeft + (i + 0.5) * step;

  ctx.font = compact
    ? "10px ui-monospace, SFMono-Regular, Menlo, monospace"
    : "11px ui-monospace, SFMono-Regular, Menlo, monospace";
  const midPrice = (yMax + yMin) / 2;
  [yMax, midPrice, yMin].forEach((lv) => {
    const gy = priceToY(lv);
    drawDashedLine(ctx, layout.padLeft, gy, layout.padLeft + layout.plotW, gy, "#1c283d", [2, 3]);
    ctx.fillStyle = "#8ea0b8";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillText(lv.toFixed(decimals), layout.w - 3, gy);
  });

  drawDashedLine(ctx, layout.padLeft, layout.volTop - 3, layout.padLeft + layout.plotW, layout.volTop - 3, "#1c283d", [2, 2]);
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

  const isPixel = Boolean(opts && opts.isPixelTheme);
  const upCol = isPixel ? "#ff3b3b" : "#ef4444";
  const dnCol = isPixel ? "#00d964" : "#22c55e";

  bars.forEach((b, idx) => {
    const cx = barCenterX(idx);
    const isUp = b.close >= b.open;
    const color = isUp ? upCol : dnCol;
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

  if (showMa) {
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
      ctx.lineWidth = 1.2;
      ctx.stroke();
    };
    drawMaSeries(ma5, "#facc15");
    drawMaSeries(ma10, "#d87cff");
    drawMaSeries(ma20, "#38bdf8");
  }

  const avgCost = Number(data.avg_cost_price);
  const showCostLine =
    Boolean(opts && opts.showCost) &&
    !Boolean(opts && opts.privacyMode) &&
    Number.isFinite(avgCost) &&
    avgCost > 0;
  if (showCostLine && avgCost >= yMin && avgCost <= yMax) {
    const cy = priceToY(avgCost);
    drawDashedLine(ctx, layout.padLeft, cy, layout.padLeft + layout.plotW, cy, "#22d3ee", [4, 3]);
    ctx.fillStyle = "#22d3ee";
    ctx.textAlign = "left";
    ctx.textBaseline = "bottom";
    ctx.fillText(`本 ${avgCost.toFixed(decimals)}`, layout.padLeft + 4, cy - 2);
  }

  const lastBar = bars[bars.length - 1];
  const lastY = priceToY(lastBar.close);
  drawDashedLine(ctx, layout.padLeft, lastY, layout.padLeft + layout.plotW, lastY, "#475569", [2, 4]);
  drawRightPricePill(
    ctx,
    layout.padLeft + layout.plotW + 2,
    lastY,
    layout.padRight - 3,
    layout.h,
    lastBar.close.toFixed(decimals),
    lastBar.close >= lastBar.open ? "#dc2626" : "#16a34a",
    "#ffffff",
  );

  const hoverIdx = opts && typeof opts.hoverIdx === "number" ? opts.hoverIdx : -1;
  const activeIdx = hoverIdx >= 0 && hoverIdx < bars.length ? hoverIdx : bars.length - 1;
  const activeBar = bars[activeIdx];
  if (hoverIdx >= 0 && hoverIdx < bars.length) {
    const hx = barCenterX(activeIdx);
    const hy = priceToY(activeBar.close);
    drawDashedLine(ctx, hx, layout.mainTop, hx, layout.volBottom, "#94a3b8", [3, 3]);
    drawDashedLine(ctx, layout.padLeft, hy, layout.padLeft + layout.plotW, hy, "#94a3b8", [3, 3]);
    drawRightPricePill(
      ctx,
      layout.padLeft + layout.plotW + 2,
      hy,
      layout.padRight - 3,
      layout.h,
      activeBar.close.toFixed(decimals),
      "#38bdf8",
      "#062236",
    );
  }

  const prevRef = activeIdx > 0 ? bars[activeIdx - 1].close : activeBar.open;
  const chgPct = prevRef > 0 ? ((activeBar.close - prevRef) / prevRef) * 100 : 0;
  const chgSign = chgPct > 0 ? "+" : "";
  const chgCls = chgPct > 0 ? "up" : chgPct < 0 ? "down" : "";
  const shortTime = compact && String(activeBar.time).length > 10 ? String(activeBar.time).slice(5, 16) : activeBar.time;
  const readoutHtml =
    `<strong>${escapeHtml(shortTime)}</strong> ` +
    `开${activeBar.open.toFixed(decimals)} ` +
    `高<span class="up">${activeBar.high.toFixed(decimals)}</span> ` +
    `低<span class="down">${activeBar.low.toFixed(decimals)}</span> ` +
    `收<strong class="${chgCls}">${activeBar.close.toFixed(decimals)}(${chgSign}${chgPct.toFixed(2)}%)</strong> ` +
    `量${fmtChartVol(activeBar.vol)}`;

  const legParts = [];
  if (showMa) {
    legParts.push(`<span class="leg-ma5">M5 ${fmtOptNum(ma5[activeIdx], decimals)}</span>`);
    legParts.push(`<span class="leg-ma10">M10 ${fmtOptNum(ma10[activeIdx], decimals)}</span>`);
    legParts.push(`<span class="leg-ma20">M20 ${fmtOptNum(ma20[activeIdx], decimals)}</span>`);
  }
  if (showCostLine) {
    legParts.push(`<span class="leg-cost">本 ${avgCost.toFixed(decimals)}</span>`);
  }

  return {
    empty: false,
    mode: "kline",
    layout,
    count,
    step,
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
  ctx.fillStyle = "#060910";
  ctx.fillRect(0, 0, cssW, cssH);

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
  const totalPlotH = Math.max(50, cssH - layout.padTop - layout.padBottom);
  layout.mainTop = layout.padTop;
  layout.mainH = Math.floor(totalPlotH * 0.73);
  layout.mainBottom = layout.mainTop + layout.mainH;
  layout.volTop = layout.mainBottom + (compact ? 7 : 10);
  layout.volBottom = layout.padTop + totalPlotH;
  layout.volH = Math.max(14, layout.volBottom - layout.volTop);

  if (data.period === "intraday") {
    return drawIntradayCanvas(ctx, data, layout, opts);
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
