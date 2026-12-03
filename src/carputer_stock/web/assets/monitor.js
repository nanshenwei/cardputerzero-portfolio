/* carputerStock 宽屏多图实时监控墙引擎（多方案服务端同步 + 自由行列 + 独立单格周期 + 十字光标） */

const monitorState = {
  config: {
    active_preset_id: "preset_positions",
    web_theme: "terminal",
    presets: [],
  },
  tileCache: new Map(), // key: "symbol:period" -> chart payload
  tileMeta: new Map(), // key: tileId -> renderMeta
  tileHover: new Map(), // key: tileId -> hoverPoint
  tileViewport: new Map(), // key: tileId -> { visibleBars, panOffset }
  tileLocalPeriods: new Map(), // 针对 positions / watchlist_group 模式的临时单格周期覆写
  fullscreen: false,
  reqSeq: 0,
  lastLayoutSignature: "",
};

function getActiveMonitorPreset() {
  const presets = (monitorState.config && monitorState.config.presets) || [];
  if (!presets.length) {
    return null;
  }
  return (
    presets.find((p) => p.preset_id === monitorState.config.active_preset_id) || presets[0]
  );
}

function setMonitorStatusMsg(text, isErr) {
  const el = document.getElementById("monStatusMsg");
  if (!el) {
    return;
  }
  el.textContent = text;
  el.style.color = isErr ? "var(--up)" : "var(--muted)";
}

async function loadMonitorConfig() {
  try {
    const res = await fetch("/api/monitor-config");
    const data = await res.json();
    if (res.ok && data.ok && data.monitor_config) {
      monitorState.config = data.monitor_config;
      applyWebThemeDom(monitorState.config.web_theme || "terminal");
      syncMonitorToolbar();
      if (activeWorkspace === "monitor") {
        renderMonitorWall(true);
      }
    }
  } catch (err) {
    setMonitorStatusMsg("读取监控墙配置失败", true);
  }
}

async function persistMonitorConfig(patchObj, statusText) {
  const payload = Object.assign({}, monitorState.config, patchObj || {});
  try {
    const res = await fetch("/api/monitor-config", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      setMonitorStatusMsg(data.message || "保存监控墙配置失败（请检查 PIN）", true);
      return false;
    }
    monitorState.config = data.monitor_config;
    applyWebThemeDom(monitorState.config.web_theme || "terminal");
    syncMonitorToolbar();
    if (statusText) {
      setMonitorStatusMsg(statusText, false);
    }
    return true;
  } catch (err) {
    setMonitorStatusMsg("网络异常，未能保存至服务端", true);
    return false;
  }
}

function populateMonitorGroupSelects() {
  const groups = (latestSnapshot && latestSnapshot.watchlist_groups) || [];
  const targets = ["monWatchlistGroup", "monImportGroupSelect"];
  const preset = getActiveMonitorPreset();
  targets.forEach((id) => {
    const sel = document.getElementById(id);
    if (!sel) {
      return;
    }
    const prevVal =
      id === "monWatchlistGroup" && preset ? preset.watchlist_group_id : sel.value;
    sel.innerHTML = "";
    groups.forEach((g) => {
      const opt = document.createElement("option");
      opt.value = g.group_id;
      opt.textContent = `${g.name} (${(g.items || []).length})`;
      if (g.group_id === prevVal) {
        opt.selected = true;
      }
      sel.appendChild(opt);
    });
  });
}

function syncMonitorToolbar() {
  const presets = (monitorState.config && monitorState.config.presets) || [];
  const preset = getActiveMonitorPreset();
  const sel = document.getElementById("monPresetSelect");
  if (sel) {
    sel.innerHTML = "";
    presets.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p.preset_id;
      opt.textContent = `方案：${p.name} (${p.cols}×${p.rows})`;
      if (preset && p.preset_id === preset.preset_id) {
        opt.selected = true;
      }
      sel.appendChild(opt);
    });
  }
  populateMonitorGroupSelects();
  if (!preset) {
    return;
  }

  const srcEl = document.getElementById("monSourceMode");
  if (srcEl) {
    srcEl.value = preset.source_mode || "positions";
  }
  const grpEl = document.getElementById("monWatchlistGroup");
  if (grpEl) {
    grpEl.style.display = preset.source_mode === "watchlist_group" ? "inline-block" : "none";
    if (preset.watchlist_group_id) {
      grpEl.value = preset.watchlist_group_id;
    }
  }
  const customBar = document.getElementById("monCustomBar");
  if (customBar) {
    customBar.style.display = preset.source_mode === "custom" ? "flex" : "none";
  }

  const colsSel = document.getElementById("monColsSelect");
  const rowsSel = document.getElementById("monRowsSelect");
  if (colsSel) {
    colsSel.value = String(preset.cols || 3);
  }
  if (rowsSel) {
    rowsSel.value = String(preset.rows || 2);
  }

  const gridKey = `${preset.rows}x${preset.cols}`;
  document.querySelectorAll(".mon-layout-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.grid === gridKey);
  });

  document.querySelectorAll("#monPeriodBtns .period-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.period === (preset.default_period || "intraday"));
  });

  const maChk = document.getElementById("monToggleMa");
  const costChk = document.getElementById("monToggleCost");
  if (maChk) {
    maChk.checked = preset.show_ma !== false;
  }
  if (costChk) {
    costChk.checked = preset.show_cost_line !== false;
  }
}

/** 根据当前方案解析监控墙应展示的标的与周期列表。 */
function resolveMonitorTileSpecs(preset) {
  if (!preset) {
    return [];
  }
  const maxTiles = Math.max(1, (preset.rows || 2) * (preset.cols || 3));
  const defaultPeriod = preset.default_period || "intraday";
  const rawList = [];

  if (preset.source_mode === "positions") {
    const positions = sortItems((latestSnapshot && latestSnapshot.positions) || [], posSort);
    positions.forEach((p) => {
      const localKey = `${preset.preset_id}:${p.symbol}`;
      rawList.push({
        symbol: p.symbol,
        period: monitorState.tileLocalPeriods.get(localKey) || defaultPeriod,
        editable: false,
      });
    });
  } else if (preset.source_mode === "watchlist_group") {
    const groups = (latestSnapshot && latestSnapshot.watchlist_groups) || [];
    const target = groups.find((g) => g.group_id === preset.watchlist_group_id) || groups[0];
    ((target && target.items) || []).forEach((it) => {
      const localKey = `${preset.preset_id}:${it.symbol}`;
      rawList.push({
        symbol: it.symbol,
        period: monitorState.tileLocalPeriods.get(localKey) || defaultPeriod,
        editable: false,
      });
    });
  } else {
    (preset.tiles || []).forEach((t, idx) => {
      rawList.push({
        symbol: t.symbol,
        period: t.period || defaultPeriod,
        note: t.note || "",
        tileIndex: idx,
        editable: true,
      });
    });
  }

  return rawList.slice(0, maxTiles);
}

function lookupLiveItemBySymbol(symbol) {
  if (!latestSnapshot) {
    return null;
  }
  const pos = (latestSnapshot.positions || []).find((p) => p.symbol === symbol);
  if (pos) {
    return Object.assign({ is_held: true }, pos);
  }
  for (const g of latestSnapshot.watchlist_groups || []) {
    const hit = (g.items || []).find((it) => it.symbol === symbol);
    if (hit) {
      return hit;
    }
  }
  return null;
}

function renderMonitorWall(fetchCharts) {
  const preset = getActiveMonitorPreset();
  const grid = document.getElementById("monGrid");
  if (!grid || !preset) {
    return;
  }
  grid.style.setProperty("--wall-cols", String(preset.cols || 3));
  grid.style.setProperty("--wall-rows", String(preset.rows || 2));

  const specs = resolveMonitorTileSpecs(preset);
  if (!specs.length) {
    monitorState.lastLayoutSignature = "EMPTY";
    const hint =
      preset.source_mode === "custom"
        ? "当前自定义监控墙尚无股票，可在上方输入代码或一键导入持仓 / 自选分组。"
        : preset.source_mode === "watchlist_group"
          ? "所选自选分组暂无股票，请切换分组或在「自选股分组」中添加。"
          : "当前暂无持仓股票，可切换数据来源为「自选分组」或「自定义股票列表」。";
    grid.innerHTML = `<div class="monitor-empty"><div style="font-size:14px;font-weight:700;margin-bottom:6px;">监控墙为空</div><div>${escapeHtml(hint)}</div></div>`;
    return;
  }

  const sig =
    `${preset.preset_id}|${preset.rows}x${preset.cols}|` +
    specs.map((s) => `${s.symbol}:${s.period}:${s.editable ? "1" : "0"}`).join(",");

  if (sig !== monitorState.lastLayoutSignature) {
    monitorState.lastLayoutSignature = sig;
    monitorState.tileMeta.clear();
    monitorState.tileHover.clear();
    monitorState.tileViewport.clear();
    grid.innerHTML = "";

    specs.forEach((spec, idx) => {
      const tileId = `monTile_${idx}_${sanitizeSymbolAttr(spec.symbol)}`;
      const tileEl = document.createElement("div");
      tileEl.className = "monitor-tile";
      tileEl.dataset.tileId = tileId;
      tileEl.dataset.symbol = spec.symbol;
      tileEl.dataset.period = spec.period;

      const periodOpts = CHART_PERIODS.map(
        (p) =>
          `<option value="${p}" ${p === spec.period ? "selected" : ""}>${PERIOD_LABELS[p] || p}</option>`,
      ).join("");

      const editBtns = spec.editable
        ? `<button class="ghost xs" type="button" title="前移" onclick="moveCustomMonitorTile(${spec.tileIndex}, -1)">←</button>` +
          `<button class="ghost xs" type="button" title="后移" onclick="moveCustomMonitorTile(${spec.tileIndex}, 1)">→</button>` +
          `<button class="danger-ghost xs" type="button" title="移除" onclick="removeCustomMonitorTile(${spec.tileIndex})">×</button>`
        : "";

      const safeSym = sanitizeSymbolAttr(spec.symbol);
      tileEl.innerHTML =
        `<div class="tile-head">` +
        `  <div class="tile-title-box">` +
        `    <span id="${tileId}_name" class="tile-name">--</span>` +
        `    <span class="tile-code">${escapeHtml(spec.symbol)}</span>` +
        `    <span id="${tileId}_val" class="tile-code"></span>` +
        `  </div>` +
        `  <div class="tile-price-box">` +
        `    <span id="${tileId}_price" class="tile-price">--</span>` +
        `    <span id="${tileId}_chg" class="chg-chip flat">--</span>` +
        `  </div>` +
        `</div>` +
        `<div class="tile-subbar">` +
        `  <div id="${tileId}_readout" class="tile-readout">加载中...</div>` +
        `  <div class="tile-tools">` +
        `    <select class="tile-period-sel" onchange="onTilePeriodChange('${safeSym}', ${spec.editable ? spec.tileIndex : -1}, this.value)">${periodOpts}</select>` +
        `    <button class="ghost xs" type="button" title="放大全屏查看估值" onclick="openChartModal('${safeSym}', '${spec.period}')">⛶</button>` +
        `    ${editBtns}` +
        `  </div>` +
        `</div>` +
        `<div class="tile-canvas-wrap">` +
        `  <canvas id="${tileId}_canvas" class="chart-canvas"></canvas>` +
        `  <div id="${tileId}_msg" class="chart-overlay-msg">加载中...</div>` +
        `</div>`;

      grid.appendChild(tileEl);
      bindMonitorTileCanvasEvents(tileId, spec.symbol, spec.period);
    });
  }

  updateMonitorTileHeaders();
  redrawAllMonitorTiles();

  if (fetchCharts) {
    fetchMonitorWallCharts(specs, false);
  }
}

function adjustSingleMonitorTileZoom(tileId, symbol, period, dir) {
  const meta = monitorState.tileMeta.get(tileId);
  if (!meta || meta.mode !== "kline" || meta.empty) {
    return;
  }
  const total = Math.max(1, meta.totalBars || 1);
  const vp = monitorState.tileViewport.get(tileId) || { visibleBars: null, panOffset: 0 };
  const cur = vp.visibleBars || meta.visibleCount || meta.defaultVisible || 44;
  let next = Math.round(cur * (dir > 0 ? 0.75 : 1.35));
  if (next === cur) {
    next = dir > 0 ? cur - 2 : cur + 2;
  }
  const minBars = Math.min(total, 12);
  next = Math.max(minBars, Math.min(total, next));
  const maxPan = Math.max(0, total - next);
  monitorState.tileViewport.set(tileId, {
    visibleBars: next,
    panOffset: Math.max(0, Math.min(maxPan, vp.panOffset || 0)),
  });
  drawSingleMonitorTile(tileId, symbol, period);
}

function adjustSingleMonitorTilePan(tileId, symbol, period, stepBars) {
  const meta = monitorState.tileMeta.get(tileId);
  if (!meta || meta.mode !== "kline" || meta.empty) {
    return;
  }
  const vp = monitorState.tileViewport.get(tileId) || { visibleBars: null, panOffset: 0 };
  const maxPan = Math.max(0, meta.maxPan || 0);
  const nextPan = Math.max(0, Math.min(maxPan, (meta.panOffset || 0) + stepBars));
  if (nextPan !== vp.panOffset) {
    monitorState.tileViewport.set(tileId, { visibleBars: vp.visibleBars, panOffset: nextPan });
    drawSingleMonitorTile(tileId, symbol, period);
  }
}

function zoomMonitorKlineWall(dir) {
  document.querySelectorAll("#monGrid .monitor-tile").forEach((tileEl) => {
    adjustSingleMonitorTileZoom(tileEl.dataset.tileId, tileEl.dataset.symbol, tileEl.dataset.period, dir);
  });
}

function panMonitorKlineWall(dir) {
  document.querySelectorAll("#monGrid .monitor-tile").forEach((tileEl) => {
    const tileId = tileEl.dataset.tileId;
    const meta = monitorState.tileMeta.get(tileId);
    if (!meta || meta.mode !== "kline" || meta.empty) {
      return;
    }
    const stepBars = Math.max(2, Math.round((meta.visibleCount || 36) * 0.25)) * dir;
    adjustSingleMonitorTilePan(tileId, tileEl.dataset.symbol, tileEl.dataset.period, stepBars);
  });
}

function resetMonitorKlineWall() {
  monitorState.tileViewport.clear();
  redrawAllMonitorTiles();
}

function bindMonitorTileCanvasEvents(tileId, symbol, period) {
  const canvas = document.getElementById(`${tileId}_canvas`);
  if (!canvas) {
    return;
  }
  let dragging = false;
  let dragStartX = 0;
  let dragStartPan = 0;

  const onPointer = (clientX, clientY) => {
    const meta = monitorState.tileMeta.get(tileId);
    const hit = hitTestChartPointer(canvas, meta, clientX, clientY);
    const prev = monitorState.tileHover.get(tileId) || null;
    const snap = typeof chartViewPrefs !== "undefined" ? chartViewPrefs.snapCrosshair : true;
    const nextState = hit.active ? { active: true, idx: hit.idx, relX: hit.relX, relY: hit.relY } : null;
    const changed = snap
      ? (nextState ? nextState.idx : -1) !== (prev ? prev.idx : -1)
      : !prev !== !nextState ||
        (prev &&
          nextState &&
          (Math.round(prev.relX) !== Math.round(nextState.relX) ||
            Math.round(prev.relY) !== Math.round(nextState.relY)));
    if (changed) {
      monitorState.tileHover.set(tileId, nextState);
      drawSingleMonitorTile(tileId, symbol, period);
    }
  };
  const onClear = () => {
    if (monitorState.tileHover.get(tileId)) {
      monitorState.tileHover.set(tileId, null);
      drawSingleMonitorTile(tileId, symbol, period);
    }
  };
  canvas.addEventListener("mousedown", (ev) => {
    if (ev.button !== 0) {
      return;
    }
    const meta = monitorState.tileMeta.get(tileId);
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
    const meta = monitorState.tileMeta.get(tileId);
    if (!meta || meta.mode !== "kline" || meta.empty) {
      return;
    }
    const stepPx = Math.max(meta.step || 4, 2);
    const deltaBars = Math.round((ev.clientX - dragStartX) / stepPx);
    const maxPan = Math.max(0, meta.maxPan || 0);
    const nextPan = Math.max(0, Math.min(maxPan, dragStartPan + deltaBars));
    const vp = monitorState.tileViewport.get(tileId) || { visibleBars: null, panOffset: 0 };
    if (nextPan !== vp.panOffset) {
      monitorState.tileViewport.set(tileId, { visibleBars: vp.visibleBars, panOffset: nextPan });
      drawSingleMonitorTile(tileId, symbol, period);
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
  canvas.addEventListener(
    "wheel",
    (ev) => {
      const meta = monitorState.tileMeta.get(tileId);
      const hit = hitTestChartPointer(canvas, meta, ev.clientX, ev.clientY);
      if ((ev.shiftKey || hit.inRightAxis) && typeof stepChartYZoom === "function") {
        ev.preventDefault();
        stepChartYZoom(ev.deltaY < 0 ? 1 : -1);
        return;
      }
      if (meta && meta.mode === "kline" && !meta.empty) {
        if (Math.abs(ev.deltaX) > Math.abs(ev.deltaY) && Math.abs(ev.deltaX) >= 4) {
          ev.preventDefault();
          const stepBars = Math.max(1, Math.round(Math.abs(ev.deltaX) / Math.max(meta.step || 5, 4)));
          adjustSingleMonitorTilePan(tileId, symbol, period, ev.deltaX < 0 ? stepBars : -stepBars);
          return;
        }
        if (ev.ctrlKey || ev.metaKey) {
          ev.preventDefault();
          adjustSingleMonitorTileZoom(tileId, symbol, period, ev.deltaY < 0 ? 1 : -1);
        }
      }
    },
    { passive: false },
  );
  canvas.addEventListener("dblclick", () => {
    if (typeof resetChartYZoom === "function") {
      resetChartYZoom();
    }
    monitorState.tileViewport.delete(tileId);
    drawSingleMonitorTile(tileId, symbol, period);
  });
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

function updateMonitorTileHeaders() {
  document.querySelectorAll("#monGrid .monitor-tile").forEach((tileEl) => {
    const tileId = tileEl.dataset.tileId;
    const sym = tileEl.dataset.symbol;
    const period = tileEl.dataset.period;
    const liveItem = lookupLiveItemBySymbol(sym);
    const cached = monitorState.tileCache.get(`${sym}:${period}`);
    const val = (cached && cached.valuation) || {};

    const nameEl = document.getElementById(`${tileId}_name`);
    const valEl = document.getElementById(`${tileId}_val`);
    const priceEl = document.getElementById(`${tileId}_price`);
    const chgEl = document.getElementById(`${tileId}_chg`);
    if (!nameEl || !priceEl || !chgEl) {
      return;
    }

    const displayName = (liveItem && liveItem.name) || (cached && cached.name) || sym;
    const isHeld = Boolean((liveItem && liveItem.is_held) || (cached && cached.avg_cost_price));
    nameEl.innerHTML =
      (isHeld ? '<span class="accent" title="已持仓">■ </span>' : "") + escapeHtml(displayName);

    const isEtf =
      (liveItem && liveItem.security_type === "ETF") || (cached && cached.security_type === "ETF");
    const decimals = isEtf ? 3 : 2;

    if (valEl) {
      if (isEtf) {
        valEl.textContent = "ETF";
      } else {
        const pe = fmtOptNum((liveItem && liveItem.pe_dynamic) ?? val.pe_dynamic, 1);
        const pb = fmtOptNum((liveItem && liveItem.pb) ?? val.pb, 2);
        valEl.textContent = pe !== "--" || pb !== "--" ? `PE ${pe} PB ${pb}` : "";
      }
    }

    let lastPrice = Number((liveItem && liveItem.last_price) ?? val.last_price);
    let prevClose = Number((liveItem && liveItem.prev_close_price) ?? val.prev_close ?? (cached && cached.prev_close));
    let chgPct = liveItem && liveItem.change_percent !== undefined ? Number(liveItem.change_percent) * 100 : NaN;

    if ((!Number.isFinite(lastPrice) || lastPrice <= 0) && cached) {
      const pts = cached.intraday_points || [];
      const bars = cached.bars || [];
      if (pts.length) {
        lastPrice = Number(pts[pts.length - 1].price);
      } else if (bars.length) {
        lastPrice = Number(bars[bars.length - 1].close);
      }
    }
    if (!Number.isFinite(chgPct) && Number.isFinite(lastPrice) && lastPrice > 0 && Number.isFinite(prevClose) && prevClose > 0) {
      chgPct = ((lastPrice - prevClose) / prevClose) * 100;
    }

    if (Number.isFinite(lastPrice) && lastPrice > 0) {
      priceEl.textContent = lastPrice.toFixed(decimals);
      const cls = Number.isFinite(chgPct) ? (chgPct > 0 ? "up" : chgPct < 0 ? "down" : "flat") : "flat";
      priceEl.className = "tile-price " + (cls === "flat" ? "" : cls);
      chgEl.className = "chg-chip " + cls;
      chgEl.textContent = Number.isFinite(chgPct)
        ? `${chgPct > 0 ? "+" : ""}${chgPct.toFixed(2)}%`
        : "--";
    } else {
      priceEl.textContent = "--";
      priceEl.className = "tile-price";
      chgEl.className = "chg-chip flat";
      chgEl.textContent = "--";
    }
  });
}

function drawSingleMonitorTile(tileId, symbol, period) {
  const canvas = document.getElementById(`${tileId}_canvas`);
  const msgEl = document.getElementById(`${tileId}_msg`);
  const readoutEl = document.getElementById(`${tileId}_readout`);
  if (!canvas) {
    return;
  }
  const data = monitorState.tileCache.get(`${symbol}:${period}`);
  if (!data) {
    if (msgEl) {
      msgEl.textContent = "加载走势数据中...";
      msgEl.style.display = "flex";
    }
    return;
  }
  const preset = getActiveMonitorPreset();
  const hoverState = monitorState.tileHover.get(tileId) || null;
  const vp = monitorState.tileViewport.get(tileId) || { visibleBars: null, panOffset: 0 };
  const prefs = typeof chartViewPrefs !== "undefined" ? chartViewPrefs : { yScale: "auto", yZoom: 1, snapCrosshair: true };
  const meta = drawChartCanvas(canvas, data, {
    showMa: preset ? preset.show_ma !== false : true,
    showCost: preset ? preset.show_cost_line !== false : true,
    privacyMode,
    hoverIdx: hoverState ? hoverState.idx : -1,
    hoverActive: Boolean(hoverState && hoverState.active),
    hoverX: hoverState ? hoverState.relX : NaN,
    hoverY: hoverState ? hoverState.relY : NaN,
    snapCrosshair: prefs.snapCrosshair,
    yScale: prefs.yScale,
    yZoom: prefs.yZoom,
    klineVisibleBars: vp.visibleBars,
    klinePanOffset: vp.panOffset,
    compact: true,
    isPixelTheme: isWebPixelTheme(),
  });
  if (!meta) {
    return;
  }
  monitorState.tileMeta.set(tileId, meta);
  canvas.classList.toggle("kline-pannable", meta.mode === "kline" && !meta.empty);
  if (meta.mode === "kline" && !meta.empty && vp.panOffset !== meta.panOffset) {
    monitorState.tileViewport.set(tileId, { visibleBars: vp.visibleBars, panOffset: meta.panOffset });
  }
  if (msgEl) {
    if (meta.empty) {
      msgEl.textContent = meta.emptyMessage || "暂无走势数据";
      msgEl.style.display = "flex";
    } else {
      msgEl.style.display = "none";
    }
  }
  if (readoutEl) {
    readoutEl.innerHTML = meta.readoutHtml || "--";
  }
}

function redrawAllMonitorTiles() {
  document.querySelectorAll("#monGrid .monitor-tile").forEach((tileEl) => {
    drawSingleMonitorTile(tileEl.dataset.tileId, tileEl.dataset.symbol, tileEl.dataset.period);
  });
}

async function fetchMonitorWallCharts(specs, forceRefresh) {
  if (!specs.length) {
    return;
  }
  const seq = ++monitorState.reqSeq;
  // 按每批最多 12 只分块调用服务端缓存优先批量接口，兼顾首屏速度与防限流
  const chunkSize = 12;
  for (let offset = 0; offset < specs.length; offset += chunkSize) {
    if (seq !== monitorState.reqSeq) {
      return;
    }
    const chunk = specs.slice(offset, offset + chunkSize);
    const itemsParam = chunk.map((s) => `${s.symbol}:${s.period}`).join(",");
    try {
      const url = `/api/charts/batch?items=${encodeURIComponent(itemsParam)}&force=${forceRefresh ? "1" : "0"}`;
      const res = await fetch(url);
      const data = await res.json();
      if (seq !== monitorState.reqSeq) {
        return;
      }
      if (res.ok && data.ok && data.items) {
        Object.entries(data.items).forEach(([key, payload]) => {
          monitorState.tileCache.set(key, payload);
        });
        updateMonitorTileHeaders();
        redrawAllMonitorTiles();
      }
    } catch (err) {
      setMonitorStatusMsg("部分走势图拉取超时，稍后自动重试", true);
    }
  }
}

function refreshMonitorWall(forceRefresh) {
  const preset = getActiveMonitorPreset();
  if (!preset) {
    return;
  }
  const specs = resolveMonitorTileSpecs(preset);
  renderMonitorWall(false);
  fetchMonitorWallCharts(specs, Boolean(forceRefresh));
}

function updateActivePresetAndSave(mutator, statusText, refetch) {
  const presets = (monitorState.config.presets || []).map((p) => Object.assign({}, p, { tiles: (p.tiles || []).slice() }));
  const activeIdx = presets.findIndex((p) => p.preset_id === monitorState.config.active_preset_id);
  const idx = activeIdx >= 0 ? activeIdx : 0;
  if (!presets[idx]) {
    return;
  }
  mutator(presets[idx]);
  monitorState.config.presets = presets;
  syncMonitorToolbar();
  renderMonitorWall(Boolean(refetch));
  persistMonitorConfig({ presets }, statusText);
}

function onMonitorPresetChange() {
  const sel = document.getElementById("monPresetSelect");
  if (!sel) {
    return;
  }
  monitorState.config.active_preset_id = sel.value;
  syncMonitorToolbar();
  renderMonitorWall(true);
  persistMonitorConfig({ active_preset_id: sel.value }, "已切换监控方案并同步服务端");
}

function createMonitorPreset() {
  const rawName = window.prompt("请输入新监控墙方案名称（如：21:9 半导体盯盘）：", "新建监控方案");
  const name = String(rawName || "").trim();
  if (!name) {
    return;
  }
  const cur = getActiveMonitorPreset();
  const newId = "preset_" + Date.now();
  const nextPreset = {
    preset_id: newId,
    name,
    source_mode: "custom",
    watchlist_group_id: (cur && cur.watchlist_group_id) || "default",
    rows: (cur && cur.rows) || 2,
    cols: (cur && cur.cols) || 4,
    default_period: (cur && cur.default_period) || "intraday",
    show_ma: true,
    show_cost_line: true,
    tiles: [],
  };
  const presets = (monitorState.config.presets || []).concat([nextPreset]);
  monitorState.config.presets = presets;
  monitorState.config.active_preset_id = newId;
  syncMonitorToolbar();
  renderMonitorWall(true);
  persistMonitorConfig({ presets, active_preset_id: newId }, `已创建方案「${name}」并同步服务端`);
}

function renameMonitorPreset() {
  const cur = getActiveMonitorPreset();
  if (!cur) {
    return;
  }
  const rawName = window.prompt("输入新的方案名称：", cur.name);
  const name = String(rawName || "").trim();
  if (!name || name === cur.name) {
    return;
  }
  updateActivePresetAndSave((p) => {
    p.name = name;
  }, `方案已重命名为「${name}」`, false);
}

function deleteMonitorPreset() {
  const presets = monitorState.config.presets || [];
  if (presets.length <= 1) {
    setMonitorStatusMsg("至少保留一个监控墙方案", true);
    return;
  }
  const cur = getActiveMonitorPreset();
  if (!cur || !window.confirm(`确定删除监控方案「${cur.name}」吗？`)) {
    return;
  }
  const remaining = presets.filter((p) => p.preset_id !== cur.preset_id);
  const nextActive = remaining[0].preset_id;
  monitorState.config.presets = remaining;
  monitorState.config.active_preset_id = nextActive;
  syncMonitorToolbar();
  renderMonitorWall(true);
  persistMonitorConfig({ presets: remaining, active_preset_id: nextActive }, "已删除方案");
}

function onMonitorSourceChanged() {
  const mode = document.getElementById("monSourceMode").value;
  updateActivePresetAndSave(
    (p) => {
      p.source_mode = mode;
    },
    "已切换监控标的来源并同步服务端",
    true,
  );
}

function onMonitorGroupChanged() {
  const gid = document.getElementById("monWatchlistGroup").value;
  updateActivePresetAndSave(
    (p) => {
      p.watchlist_group_id = gid;
    },
    "已切换监控自选分组并同步服务端",
    true,
  );
}

function setMonitorGrid(rows, cols) {
  updateActivePresetAndSave(
    (p) => {
      p.rows = rows;
      p.cols = cols;
    },
    `监控布局已更新为 ${cols}列×${rows}行`,
    true,
  );
}

function onCustomGridSelect() {
  const cols = Number(document.getElementById("monColsSelect").value || 3);
  const rows = Number(document.getElementById("monRowsSelect").value || 2);
  setMonitorGrid(rows, cols);
}

function setMonitorGlobalPeriod(period) {
  const preset = getActiveMonitorPreset();
  if (!preset) {
    return;
  }
  // 全局统一切换周期时同步清空单格覆写，保持一键整齐联动
  Array.from(monitorState.tileLocalPeriods.keys()).forEach((k) => {
    if (k.startsWith(`${preset.preset_id}:`)) {
      monitorState.tileLocalPeriods.delete(k);
    }
  });
  updateActivePresetAndSave(
    (p) => {
      p.default_period = period;
      p.tiles = (p.tiles || []).map((t) => Object.assign({}, t, { period: "" }));
    },
    `全墙已切换为 ${PERIOD_LABELS[period] || period}`,
    true,
  );
}

function onMonitorFlagChanged() {
  const showMa = document.getElementById("monToggleMa").checked;
  const showCost = document.getElementById("monToggleCost").checked;
  updateActivePresetAndSave(
    (p) => {
      p.show_ma = showMa;
      p.show_cost_line = showCost;
    },
    "均线/成本线显示偏好已同步",
    false,
  );
}

function onTilePeriodChange(symbol, tileIndex, period) {
  const preset = getActiveMonitorPreset();
  if (!preset) {
    return;
  }
  if (tileIndex >= 0 && preset.source_mode === "custom") {
    updateActivePresetAndSave(
      (p) => {
        if (p.tiles && p.tiles[tileIndex]) {
          p.tiles[tileIndex] = Object.assign({}, p.tiles[tileIndex], { period });
        }
      },
      `已独立设置 ${symbol} 为 ${PERIOD_LABELS[period] || period}`,
      true,
    );
  } else {
    monitorState.tileLocalPeriods.set(`${preset.preset_id}:${symbol}`, period);
    renderMonitorWall(true);
  }
}

function addCustomMonitorCodes() {
  const input = document.getElementById("monAddCodesInput");
  const raw = String((input && input.value) || "").trim();
  if (!raw) {
    return;
  }
  const codes = raw.split(/[\s,，;；]+/).filter(Boolean);
  if (!codes.length) {
    return;
  }
  const cur = getActiveMonitorPreset();
  const existing = new Set(((cur && cur.tiles) || []).map((t) => t.symbol));
  const additions = codes.map((c) => ({ symbol: c, period: "", note: "" }));

  updateActivePresetAndSave(
    (p) => {
      p.source_mode = "custom";
      const merged = (p.tiles || []).slice();
      additions.forEach((item) => {
        if (!existing.has(item.symbol)) {
          merged.push(item);
        }
      });
      p.tiles = merged;
    },
    `已向监控墙追加 ${additions.length} 只标的并同步服务端`,
    true,
  );
  if (input) {
    input.value = "";
  }
}

function importPositionsToCustomWall() {
  const positions = (latestSnapshot && latestSnapshot.positions) || [];
  if (!positions.length) {
    setMonitorStatusMsg("当前暂无持仓可导入", true);
    return;
  }
  updateActivePresetAndSave(
    (p) => {
      p.source_mode = "custom";
      const seen = new Set((p.tiles || []).map((t) => t.symbol));
      const merged = (p.tiles || []).slice();
      positions.forEach((pos) => {
        if (!seen.has(pos.symbol)) {
          seen.add(pos.symbol);
          merged.push({ symbol: pos.symbol, period: "", note: "" });
        }
      });
      p.tiles = merged;
    },
    `已导入 ${positions.length} 只持仓股至自定义监控墙`,
    true,
  );
}

function importWatchlistGroupToCustomWall() {
  const sel = document.getElementById("monImportGroupSelect");
  const gid = sel ? sel.value : "";
  const groups = (latestSnapshot && latestSnapshot.watchlist_groups) || [];
  const target = groups.find((g) => g.group_id === gid);
  if (!target || !(target.items || []).length) {
    setMonitorStatusMsg("所选自选分组为空", true);
    return;
  }
  updateActivePresetAndSave(
    (p) => {
      p.source_mode = "custom";
      const seen = new Set((p.tiles || []).map((t) => t.symbol));
      const merged = (p.tiles || []).slice();
      target.items.forEach((item) => {
        if (!seen.has(item.symbol)) {
          seen.add(item.symbol);
          merged.push({ symbol: item.symbol, period: "", note: "" });
        }
      });
      p.tiles = merged;
    },
    `已从自选分组「${target.name}」导入 ${target.items.length} 只标的`,
    true,
  );
}

function moveCustomMonitorTile(index, delta) {
  updateActivePresetAndSave(
    (p) => {
      const list = (p.tiles || []).slice();
      const target = index + delta;
      if (index < 0 || index >= list.length || target < 0 || target >= list.length) {
        return;
      }
      const temp = list[index];
      list[index] = list[target];
      list[target] = temp;
      p.tiles = list;
    },
    "已调整监控格顺序",
    false,
  );
}

function removeCustomMonitorTile(index) {
  updateActivePresetAndSave(
    (p) => {
      const list = (p.tiles || []).slice();
      if (index >= 0 && index < list.length) {
        list.splice(index, 1);
      }
      p.tiles = list;
    },
    "已移除该监控格",
    false,
  );
}

function clearCustomWallTiles() {
  if (!window.confirm("确认清空当前自定义监控墙中的全部股票格？")) {
    return;
  }
  updateActivePresetAndSave(
    (p) => {
      p.tiles = [];
    },
    "已清空自定义监控格",
    false,
  );
}

function toggleMonitorFullscreen() {
  monitorState.fullscreen = !monitorState.fullscreen;
  const shell = document.getElementById("appShell");
  const btn = document.getElementById("monFullscreenBtn");
  if (shell) {
    shell.classList.toggle("monitor-fullscreen", monitorState.fullscreen && activeWorkspace === "monitor");
  }
  if (btn) {
    btn.textContent = monitorState.fullscreen ? "退出全屏" : "全屏盯盘";
  }
  setTimeout(redrawAllMonitorTiles, 60);
}

/** 从总览或自选一键跳转监控墙并展示对应标的。 */
function openMonitorWithPositions() {
  const presets = (monitorState.config.presets || []).slice();
  const hit = presets.find((p) => p.source_mode === "positions");
  if (hit) {
    monitorState.config.active_preset_id = hit.preset_id;
    persistMonitorConfig({ active_preset_id: hit.preset_id }, "已切至持仓盯盘墙");
  } else if (presets.length) {
    updateActivePresetAndSave((p) => {
      p.source_mode = "positions";
    }, "已切至全部持仓", true);
  }
  switchWorkspace("monitor");
}

function openMonitorWithActiveWatchlistGroup() {
  const groups = (latestSnapshot && latestSnapshot.watchlist_groups) || [];
  const targetId =
    activeWatchlistGroupId !== "__ALL__"
      ? activeWatchlistGroupId
      : (groups[0] && groups[0].group_id) || "default";
  const targetGroup = groups.find((g) => g.group_id === targetId);
  const grpName = (targetGroup && targetGroup.name) || "自选组";
  const presets = (monitorState.config.presets || []).map((p) => Object.assign({}, p));
  let hit = presets.find(
    (p) => p.source_mode === "watchlist_group" && p.watchlist_group_id === targetId,
  );
  if (!hit) {
    hit = {
      preset_id: `preset_wl_${sanitizeSymbolAttr(targetId) || Date.now()}`,
      name: `自选·${grpName}`,
      source_mode: "watchlist_group",
      watchlist_group_id: targetId,
      rows: 2,
      cols: 4,
      default_period: "intraday",
      show_ma: true,
      show_cost_line: true,
      tiles: [],
    };
    if (presets.length >= 10) {
      presets[presets.length - 1] = hit;
    } else {
      presets.push(hit);
    }
  }
  monitorState.config.presets = presets;
  monitorState.config.active_preset_id = hit.preset_id;
  persistMonitorConfig(
    { presets, active_preset_id: hit.preset_id },
    `已将自选分组「${grpName}」载入监控墙`,
  );
  switchWorkspace("monitor");
}

function addSymbolToCustomMonitorWall(symbol) {
  const sym = sanitizeSymbolAttr(symbol);
  if (!sym) {
    return;
  }
  const presets = (monitorState.config.presets || []).map((p) =>
    Object.assign({}, p, { tiles: (p.tiles || []).slice() }),
  );
  let target = presets.find((p) => p.source_mode === "custom");
  if (!target) {
    target = {
      preset_id: "preset_custom",
      name: "自定义观察墙",
      source_mode: "custom",
      watchlist_group_id: "default",
      rows: 2,
      cols: 4,
      default_period: "intraday",
      show_ma: true,
      show_cost_line: true,
      tiles: [],
    };
    presets.push(target);
  }
  if (!target.tiles.some((t) => t.symbol === sym)) {
    target.tiles.push({ symbol: sym, period: "", note: "" });
  }
  monitorState.config.presets = presets;
  monitorState.config.active_preset_id = target.preset_id;
  persistMonitorConfig(
    { presets, active_preset_id: target.preset_id },
    `已将 ${sym} 加入「${target.name}」`,
  );
  switchWorkspace("monitor");
}
