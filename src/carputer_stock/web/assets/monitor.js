/* carputerStock 宽屏多图实时监控墙引擎（多方案服务端同步 + 自由行列 + 独立单格周期 + 十字光标） */

const monitorState = {
    config: {
        active_preset_id: "preset_positions",
        web_theme: "terminal",
        presets: [],
    },
    tileCache: new Map(), // key: "symbol:period" -> chart payload
    tileViews: new Map(), // 当前方案中各画布自己的 ChartView
    tileLocalPeriods: new Map(), // 自动来源的临时单格周期设置
    focusFallback: false,
    reqSeq: 0,
    lastLayoutSignature: "",
    saveQueue: Promise.resolve(),
    saveSeq: 0,
    confirmedConfig: null,
    orderFailures: new Map(),
};

const MONITOR_DRAG_THRESHOLD_PX = 5;
const MONITOR_DRAG_EDGE_PX = 48;
const MONITOR_DRAG_PREVIEW_SCALE = 0.72;
const MONITOR_DRAG_PREVIEW_MAX_WIDTH_PX = 320;
const MONITOR_DRAG_PREVIEW_MAX_HEIGHT_PX = 192;
const monitorDragCancels = new WeakMap();
const MONITOR_STATUS_DURATION_MS = 2500;
const MONITOR_ERROR_DURATION_MS = 5500;
let monitorStatusTimer;

function getActiveMonitorPreset() {
  const presets = (monitorState.config && monitorState.config.presets) || [];
  if (!presets.length) {
    return null;
  }
  return (
    presets.find((p) => p.preset_id === monitorState.config.active_preset_id) || presets[0]
  );
}

/** 最新的消息拥有自己的显示时间。传空字符串立即清除提示。 */
function setMonitorStatusMsg(text, isError) {
    const message = document.getElementById("monStatusMsg");
    if (!message) {
        return;
    }

    clearTimeout(monitorStatusTimer);
    monitorStatusTimer = undefined;
    message.classList.toggle("is-error", isError);
    message.textContent = text;
    if (!text) {
        return;
    }

    const duration = isError ? MONITOR_ERROR_DURATION_MS : MONITOR_STATUS_DURATION_MS;
    monitorStatusTimer = setTimeout(() => {
        message.textContent = "";
        monitorStatusTimer = undefined;
    }, duration);
}

function renderConfirmedMonitorConfig(config, fetchCharts) {
    monitorState.config = { ...config };
    applyWebThemeDom(config.web_theme || "terminal");
    syncMonitorToolbar();
    if (activeWorkspace === "monitor") {
        const specs = resolveMonitorTileSpecs(getActiveMonitorPreset());
        const needsCharts = specs.some(spec => !monitorState.tileCache.has(`${spec.symbol}:${spec.period}`));
        renderMonitorWall(fetchCharts || needsCharts);
    }
}

function loadMonitorConfig() {
    const seq = monitorState.saveSeq;
    const operation = monitorState.saveQueue.then(async () => {
        try {
            const response = await fetch("/api/monitor-config");
            const data = await response.json();
            if (response.ok && data.ok && data.monitor_config) {
                monitorState.confirmedConfig = data.monitor_config;
                if (seq === monitorState.saveSeq || !monitorState.config.presets.length) {
                    renderConfirmedMonitorConfig(data.monitor_config, true);
                }
                return true;
            }
        } catch {
            // 读配置失败时保留最后一次可用的方案。
        }
        if (seq === monitorState.saveSeq) {
            setMonitorStatusMsg("读取监控墙配置失败", true);
        }
        return false;
    });
    monitorState.saveQueue = operation.catch(() => false);
    return monitorState.saveQueue;
}

/** 依次提交配置补丁并返回成功与否。空字符串在成功后清空提示，未保存的排序优先反馈。 */
function persistMonitorConfig(patchObj, statusText) {
    const seq = ++monitorState.saveSeq;
    const payload = { ...patchObj };
    if (patchObj.presets) {
        payload.presets = patchObj.presets.map(preset => {
            const settings = { ...preset };
            delete settings.tile_order;
            return settings;
        });
        payload.preserve_tile_order = true;
    }
    const body = JSON.stringify(payload);
    const headers = authHeaders();
    const reorderedPreset = patchObj.preset_reorder?.preset_id;
    const operation = monitorState.saveQueue.then(async () => {
        let failureMessage = "网络异常，未能保存至服务端";
        try {
            const response = await fetch("/api/monitor-config", { method: "POST", headers, body });
            const data = await response.json();
            if (response.ok && data.ok && data.monitor_config) {
                monitorState.confirmedConfig = data.monitor_config;
                if (reorderedPreset) {
                    monitorState.orderFailures.delete(reorderedPreset);
                }
                if (seq === monitorState.saveSeq) {
                    renderConfirmedMonitorConfig(data.monitor_config, false);
                    reportMonitorSaveStatus(statusText, false);
                }
                return true;
            }
            failureMessage = data.message || "保存监控墙配置失败（请检查 PIN）";
        } catch {
            // 网络错误沿用统一的保存失败提示。
        }

        if (reorderedPreset) {
            monitorState.orderFailures.set(reorderedPreset, failureMessage);
        }
        if (seq === monitorState.saveSeq) {
            if (monitorState.orderFailures.size && monitorState.confirmedConfig) {
                monitorState.config.presets = monitorState.confirmedConfig.presets;
                syncMonitorToolbar();
                if (activeWorkspace === "monitor") {
                    renderMonitorWall(true);
                }
            }
            reportMonitorSaveStatus(failureMessage, true);
        }
        return false;
    });
    monitorState.saveQueue = operation.catch(() => false);
    return monitorState.saveQueue;
}

function reportMonitorSaveStatus(statusText, failed) {
    const orderFailure = monitorState.orderFailures.values().next().value;
    monitorState.orderFailures.clear();
    if (orderFailure) {
        setMonitorStatusMsg(`卡片排序未保存。${orderFailure}`, true);
    } else if (statusText !== undefined) {
        setMonitorStatusMsg(statusText, failed);
    }
}

/** 行情轮询中复用未变化的原生 option，避免关闭用户正在展开的下拉框。 */
function populateMonitorGroupSelects() {
    const groups = latestSnapshot?.watchlist_groups || [];
    const choices = groups.map(group => ({
        value: group.group_id,
        label: `${group.name} (${(group.items || []).length})`,
    }));
    const preset = getActiveMonitorPreset();

    for (const id of ["monWatchlistGroup", "monImportGroupSelect"]) {
        const select = document.getElementById(id);
        if (!select) {
            continue;
        }
        const requestedValue = id === "monWatchlistGroup" && preset ? preset.watchlist_group_id : select.value;
        const selectedValue = choices.some(choice => choice.value === requestedValue)
            ? requestedValue
            : choices[0]?.value ?? "";
        const optionsMatch = select.options.length === choices.length && choices.every((choice, index) => (
            select.options[index].value === choice.value && select.options[index].textContent === choice.label
        ));

        if (!optionsMatch) {
            const options = choices.map(choice => new Option(choice.label, choice.value));
            select.replaceChildren(...options);
        }
        if (select.value !== selectedValue) {
            select.value = selectedValue;
        }
    }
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
    if (preset.source_mode === "custom") {
        return (preset.tiles || []).slice(0, maxTiles).map(tile => ({
            symbol: tile.symbol,
            period: tile.period || defaultPeriod,
            note: tile.note || "",
            editable: true,
        }));
    }

    let items;
    if (preset.source_mode === "positions") {
        items = sortItems(latestSnapshot?.positions || [], posSort);
    } else {
        items = getMonitorWatchlistGroup(preset)?.items || [];
    }
    const specs = items.map(item => {
        const localKey = `${preset.preset_id}:${item.symbol}`;
        return {
            symbol: item.symbol,
            period: monitorState.tileLocalPeriods.get(localKey) || defaultPeriod,
            editable: false,
        };
    });
    return applyMonitorTileOrder(specs, preset.tile_order).slice(0, maxTiles);
}

/** 当前来源仍决定成员，手动顺序只优先显示当前来源内已排过的标的。 */
function applyMonitorTileOrder(specs, order = []) {
    const remaining = new Map(specs.map(spec => [spec.symbol, spec]));
    const preferred = [];
    for (const symbol of order) {
        const spec = remaining.get(symbol);
        if (spec) {
            preferred.push(spec);
            remaining.delete(symbol);
        }
    }
    return [...preferred, ...remaining.values()];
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

function monitorSourceKey(preset) {
    const group = preset.source_mode === "watchlist_group" ? preset.watchlist_group_id : null;
    return JSON.stringify([preset.preset_id, preset.source_mode, group]);
}

function getMonitorWatchlistGroup(preset) {
    const groups = latestSnapshot?.watchlist_groups || [];
    return groups.find(group => group.group_id === preset.watchlist_group_id) || groups[0];
}

function monitorDragScope(preset) {
    const group = preset.source_mode === "watchlist_group" ? getMonitorWatchlistGroup(preset)?.group_id : null;
    return JSON.stringify([monitorSourceKey(preset), group]);
}

/** 缩放源卡片快照并锚定按下点。画布像素只在拖动开始时复制一次。 */
function createMonitorDragGhost(source, bounds, pressX, pressY) {
    const scale = Math.min(
        MONITOR_DRAG_PREVIEW_SCALE,
        MONITOR_DRAG_PREVIEW_MAX_WIDTH_PX / bounds.width,
        MONITOR_DRAG_PREVIEW_MAX_HEIGHT_PX / bounds.height,
    );
    const ghost = source.cloneNode(true);
    ghost.classList.add("monitor-drag-preview");
    ghost.inert = true;
    ghost.setAttribute("aria-hidden", "true");
    for (const element of ghost.querySelectorAll("[id]")) {
        element.removeAttribute("id");
    }
    ghost.style.width = `${bounds.width}px`;
    ghost.style.height = `${bounds.height}px`;

    const canvas = source.querySelector("canvas");
    const previewCanvas = ghost.querySelector("canvas");
    if (canvas?.width && canvas.height && previewCanvas) {
        previewCanvas.width = Math.max(1, Math.round(canvas.width * scale));
        previewCanvas.height = Math.max(1, Math.round(canvas.height * scale));
        previewCanvas.getContext("2d")?.drawImage(canvas, 0, 0, previewCanvas.width, previewCanvas.height);
    }

    return {
        ghost,
        scale,
        offsetX: (pressX - bounds.left) * scale,
        offsetY: (pressY - bounds.top) * scale,
    };
}

/** 缓存变换前的槽位。后续用网格当前位置做命中检测，滚动和卡片动画都不会改变槽位编号。 */
function startMonitorDragPreview(grid, drag) {
    const gridBounds = grid.getBoundingClientRect();
    const sourceBounds = drag.source.getBoundingClientRect();
    const gridStyle = getComputedStyle(grid);
    const halfColumnGap = parseFloat(gridStyle.columnGap) / 2;
    const halfRowGap = parseFloat(gridStyle.rowGap) / 2;
    const slots = [];
    for (const tile of grid.children) {
        const bounds = tile.getBoundingClientRect();
        const left = bounds.left - gridBounds.left;
        const top = bounds.top - gridBounds.top;
        slots.push({
            tile,
            symbol: tile.dataset.symbol,
            left,
            top,
            hitLeft: left - halfColumnGap,
            hitRight: left + bounds.width + halfColumnGap,
            hitTop: top - halfRowGap,
            hitBottom: top + bounds.height + halfRowGap,
        });
    }

    const ghostPreview = createMonitorDragGhost(drag.source, sourceBounds, drag.pressX, drag.pressY);
    grid.after(ghostPreview.ghost);
    grid.classList.add("monitor-reordering");
    drag.source.classList.add("tile-drag-placeholder");
    return { ...ghostPreview, slots, target: null };
}

function monitorDragSlotAt(grid, slots, point) {
    if (!grid.contains(document.elementFromPoint(point.clientX, point.clientY))) {
        return null;
    }

    const bounds = grid.getBoundingClientRect();
    const x = point.clientX - bounds.left;
    const y = point.clientY - bounds.top;
    return slots.find(slot => (
        x >= slot.hitLeft && x < slot.hitRight && y >= slot.hitTop && y < slot.hitBottom
    )) ?? null;
}

/** 使用确认排序的同一位置规则。CSS 位移只用于预览，画布和 DOM 顺序在松手前保持原位。 */
function previewMonitorTileOrder(preview, sourceSymbol, target) {
    if (preview.target === target) {
        return;
    }
    preview.target = target;

    const { slots } = preview;
    const proposedOrder = target ? movedMonitorTiles(slots, sourceSymbol, target.symbol) : null;
    (proposedOrder ?? slots).forEach((slot, index) => {
        const destination = slots[index];
        const x = destination.left - slot.left;
        const y = destination.top - slot.top;
        if (x || y) {
            slot.tile.style.setProperty("--monitor-preview-translate", `translate3d(${x}px, ${y}px, 0)`);
        } else {
            slot.tile.style.removeProperty("--monitor-preview-translate");
        }
    });
}

function monitorDragScrollStep(pointerY) {
    const height = window.innerHeight;
    const edge = Math.min(MONITOR_DRAG_EDGE_PX, height / 4);
    if (pointerY < edge) {
        return -Math.ceil(Math.min(edge, edge - pointerY) / 3);
    }
    if (pointerY > height - edge) {
        return Math.ceil(Math.min(edge, pointerY - height + edge) / 3);
    }
    return 0;
}

/** 同一时刻只追踪一个指针，松手时才提交排序。取消或重建网格时统一清除预览和捕获。 */
function bindMonitorTileDrag(grid) {
    if (monitorDragCancels.has(grid)) {
        return;
    }
    let drag = null;
    let scrollFrame = 0;

    const cancel = () => {
        if (!drag) {
            return;
        }
        const { id, source, preview } = drag;
        drag = null;
        if (scrollFrame) {
            cancelAnimationFrame(scrollFrame);
            scrollFrame = 0;
        }
        if (preview) {
            preview.ghost.remove();
            grid.classList.remove("monitor-reordering");
            source.classList.remove("tile-drag-placeholder");
            for (const slot of preview.slots) {
                slot.tile.style.removeProperty("--monitor-preview-translate");
            }
        }
        if (grid.hasPointerCapture(id)) {
            grid.releasePointerCapture(id);
        }
    };
    monitorDragCancels.set(grid, cancel);

    const updatePreview = (point) => {
        const { preview, source } = drag;
        const target = monitorDragSlotAt(grid, preview.slots, point);
        const x = point.clientX - preview.offsetX;
        const y = point.clientY - preview.offsetY;
        preview.ghost.style.transform = `translate3d(${x}px, ${y}px, 0) scale(${preview.scale})`;
        previewMonitorTileOrder(preview, source.dataset.symbol, target);
    };

    const scrollAtEdge = () => {
        scrollFrame = 0;
        if (!drag?.point) {
            return;
        }
        const step = monitorDragScrollStep(drag.point.clientY);
        const before = window.scrollY;
        if (step) {
            window.scrollBy(0, step);
        }
        if (window.scrollY !== before) {
            updatePreview(drag.point);
            scrollFrame = requestAnimationFrame(scrollAtEdge);
        }
    };

    grid.addEventListener("pointerdown", event => {
        const tile = event.target.closest(".tile-head")?.closest(".monitor-tile");
        const preset = getActiveMonitorPreset();
        const canReorder = preset && tile?.parentElement === grid && grid.childElementCount > 1;
        if (drag || !event.isPrimary || event.button !== 0 || !canReorder) {
            return;
        }
        drag = {
            id: event.pointerId,
            source: tile,
            scope: monitorDragScope(preset),
            pressX: event.clientX,
            pressY: event.clientY,
            preview: null,
        };
        grid.setPointerCapture(event.pointerId);
    });

    grid.addEventListener("pointermove", event => {
        if (drag?.id !== event.pointerId) {
            return;
        }
        if (!drag.preview) {
            const distance = Math.hypot(event.clientX - drag.pressX, event.clientY - drag.pressY);
            if (distance < MONITOR_DRAG_THRESHOLD_PX) {
                return;
            }
            drag.preview = startMonitorDragPreview(grid, drag);
        }

        drag.point = { clientX: event.clientX, clientY: event.clientY };
        updatePreview(drag.point);
        if (!scrollFrame && monitorDragScrollStep(event.clientY)) {
            scrollFrame = requestAnimationFrame(scrollAtEdge);
        }
    });

    window.addEventListener("pointerup", event => {
        if (drag?.id !== event.pointerId) {
            return;
        }

        const { source, preview, scope } = drag;
        const target = preview ? monitorDragSlotAt(grid, preview.slots, event) : null;
        cancel();
        if (!target || target.tile === source || activeWorkspace !== "monitor") {
            return;
        }

        const preset = getActiveMonitorPreset();
        if (preset && monitorDragScope(preset) === scope && source.parentElement === grid) {
            reorderMonitorTiles(source.dataset.symbol, target.symbol);
        }
    }, { capture: true });

    const cancelPointer = (event) => {
        if (drag?.id === event.pointerId) {
            cancel();
        }
    };
    grid.addEventListener("pointercancel", cancelPointer);
    grid.addEventListener("lostpointercapture", cancelPointer);
    window.addEventListener("resize", cancel);
    window.addEventListener("blur", cancel);
    const observeGridSize = new ResizeObserver(() => {
        cancel();
        if (activeWorkspace === "monitor") {
            redrawAllMonitorTiles();
        }
    });
    observeGridSize.observe(grid);
    const workspace = grid.closest(".workspace");
    if (workspace) {
        const workspaceObserver = new MutationObserver(() => {
            if (activeWorkspace !== "monitor") {
                cancel();
            }
        });
        workspaceObserver.observe(workspace, { attributes: true, attributeFilter: ["class"] });
    }
    window.addEventListener("keydown", event => {
        if (event.key === "Escape" && drag) {
            event.preventDefault();
            event.stopPropagation();
            cancel();
        }
    }, { capture: true });
    window.addEventListener("scroll", () => {
        if (drag?.point) {
            updatePreview(drag.point);
        }
    }, { passive: true });
}

function renderMonitorWall(fetchCharts) {
    const preset = getActiveMonitorPreset();
    const grid = document.getElementById("monGrid");
    if (!grid || !preset) {
        return;
    }
    bindMonitorTileDrag(grid);
    grid.style.setProperty("--wall-cols", String(preset.cols || 3));
    grid.style.setProperty("--wall-rows", String(preset.rows || 2));

    const specs = resolveMonitorTileSpecs(preset);
    if (!specs.length) {
        monitorDragCancels.get(grid)();
        monitorState.lastLayoutSignature = "EMPTY";
        monitorState.tileViews.clear();
        const hint =
            preset.source_mode === "custom"
                ? "当前自定义监控墙尚无股票，可在上方输入代码或一键导入持仓 / 自选分组。"
                : preset.source_mode === "watchlist_group"
                    ? "所选自选分组暂无股票，请切换分组或在「自选股分组」中添加。"
                    : "当前暂无持仓股票，可切换数据来源为「自选分组」或「自定义股票列表」。";
        grid.innerHTML = `<div class="monitor-empty">` +
            `<div style="font-size:14px;font-weight:700;margin-bottom:6px;">监控墙为空</div>` +
            `<div>${escapeHtml(hint)}</div></div>`;
        return;
    }

    const sig =
        `${preset.preset_id}|${preset.rows}x${preset.cols}|` +
        specs.map((s) => `${s.symbol}:${s.period}:${s.editable ? "1" : "0"}`).join(",");

    if (sig !== monitorState.lastLayoutSignature) {
        monitorDragCancels.get(grid)();
        monitorState.lastLayoutSignature = sig;
        const previous = monitorState.tileViews;
        monitorState.tileViews = new Map();
        const reuse = grid.dataset.preset === preset.preset_id;
        grid.dataset.preset = preset.preset_id;
        grid.replaceChildren();

        specs.forEach((spec) => {
            // 卡片移位后仍按标的复用图表视野。
            const safeSym = sanitizeSymbolAttr(spec.symbol);
            const tileId = `monTile_${safeSym}`;
            const existing = reuse ? previous.get(tileId) : null;
            const previousTile = existing?.canvas.closest(".monitor-tile");
            const samePeriod = previousTile?.dataset.period === spec.period;
            const sameEditMode = previousTile?.dataset.editable === String(spec.editable);
            if (samePeriod && sameEditMode) {
                grid.appendChild(previousTile);
                monitorState.tileViews.set(tileId, existing);
                return;
            }
            const tileEl = document.createElement("div");
            tileEl.dataset.editable = String(spec.editable);
            tileEl.className = "monitor-tile";
            tileEl.dataset.tileId = tileId;
            tileEl.dataset.symbol = spec.symbol;
            tileEl.dataset.period = spec.period;

            const periodOpts = CHART_PERIODS.map(
                (p) =>
                    `<option value="${p}" ${p === spec.period ? "selected" : ""}>${PERIOD_LABELS[p] || p}</option>`,
            ).join("");

            const tileSymbol = "this.closest('.monitor-tile').dataset.symbol";
            const editBtns = spec.editable
                ? `<button class="ghost xs" type="button" title="前移" ` +
                    `onclick="moveCustomMonitorTile(${tileSymbol}, -1)">←</button>` +
                    `<button class="ghost xs" type="button" title="后移" ` +
                    `onclick="moveCustomMonitorTile(${tileSymbol}, 1)">→</button>` +
                    `<button class="danger-ghost xs" type="button" title="移除" ` +
                    `onclick="removeCustomMonitorTile(${tileSymbol})">×</button>`
                : "";

            tileEl.innerHTML =
                `<div class="tile-head" title="拖动标题调整卡片顺序">` +
                `  <div class="tile-title-box">` +
                `    <span id="${tileId}_name" class="tile-name">--</span>` +
                `    <span class="tile-code tile-symbol">${escapeHtml(spec.symbol)}</span>` +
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
                `    <select class="tile-period-sel" ` +
                `onchange="onTilePeriodChange(${tileSymbol}, this.value)">` +
                `${periodOpts}</select>` +
                `    <button class="ghost xs" type="button" title="放大全屏查看估值" ` +
                `onclick="openChartModal('${safeSym}', '${spec.period}')">⛶</button>` +
                `    ${editBtns}` +
                `  </div>` +
                `</div>` +
                `<div class="tile-canvas-wrap">` +
                `  <canvas id="${tileId}_canvas" class="chart-canvas"></canvas>` +
                `  <div id="${tileId}_msg" class="chart-overlay-msg">加载中...</div>` +
                `</div>`;

            grid.appendChild(tileEl);
            const view = new ChartView(tileEl.querySelector("canvas"), () => {
                drawSingleMonitorTile(tileId, spec.symbol, spec.period);
            }, loadDailyChart);
            monitorState.tileViews.set(tileId, view);
        });
    }

    updateMonitorTileHeaders();
    redrawAllMonitorTiles();

    if (fetchCharts) {
        fetchMonitorWallCharts(specs, false);
    }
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
  const view = monitorState.tileViews.get(tileId);
  const meta = view.draw(data, {
    ...chartViewPrefs.monitor,
    showMa: preset ? preset.show_ma !== false : true,
    showCost: preset ? preset.show_cost_line !== false : true,
    privacyMode,
    compact: true,
    isPixelTheme: isWebPixelTheme(),
  });
  if (!meta) {
    return;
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
        return Promise.resolve();
    }
    const specs = resolveMonitorTileSpecs(preset);
    renderMonitorWall(false);
    return fetchMonitorWallCharts(specs, Boolean(forceRefresh));
}

function updateActivePresetAndSave(mutator, statusText, refetch) {
    const presets = (monitorState.config.presets || []).map(preset => ({
        ...preset, tiles: (preset.tiles || []).slice(),
    }));
    const activeIndex = presets.findIndex(preset => preset.preset_id === monitorState.config.active_preset_id);
    const preset = presets[Math.max(0, activeIndex)];
    if (!preset) {
        return;
    }

    const beforeSource = monitorSourceKey(preset);
    mutator(preset);
    if (beforeSource !== monitorSourceKey(preset)) {
        preset.tile_order = [];
    }
    monitorState.config.presets = presets;
    syncMonitorToolbar();
    renderMonitorWall(Boolean(refetch));
    return persistMonitorConfig({ presets }, statusText);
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

function onTilePeriodChange(symbol, period) {
    const preset = getActiveMonitorPreset();
    if (!preset) {
        return;
    }
    if (preset.source_mode === "custom") {
        updateActivePresetAndSave(presetToSave => {
            const index = presetToSave.tiles.findIndex(tile => tile.symbol === symbol);
            if (index >= 0) {
                presetToSave.tiles[index] = { ...presetToSave.tiles[index], period };
            }
        }, `已独立设置 ${symbol} 为 ${PERIOD_LABELS[period] || period}`, true);
    } else {
        monitorState.tileLocalPeriods.set(`${preset.preset_id}:${symbol}`, period);
        renderMonitorWall(true);
    }
}

function addCustomMonitorCodes() {
    const input = document.getElementById("monAddCodesInput");
    const raw = (input?.value || "").trim();
    const codes = raw.split(/[\s,，;；]+/).filter(Boolean);
    if (!codes.length) {
        return;
    }

    const current = getActiveMonitorPreset();
    const existing = new Set((current?.tiles || []).map(tile => tile.symbol));
    const additions = codes.map(symbol => ({ symbol, period: "", note: "" }));
    updateActivePresetAndSave(preset => {
        preset.source_mode = "custom";
        const merged = preset.tiles.slice();
        for (const tile of additions) {
            if (!existing.has(tile.symbol)) {
                merged.push(tile);
                existing.add(tile.symbol);
            }
        }
        preset.tiles = merged;
    }, `已向监控墙追加 ${additions.length} 只标的并同步服务端`, true);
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

function movedMonitorTiles(tiles, source, destination) {
    const from = tiles.findIndex(tile => tile.symbol === source);
    const to = tiles.findIndex(tile => tile.symbol === destination);
    if (from < 0 || to < 0 || from === to) {
        return null;
    }

    const moved = tiles.slice();
    const [tile] = moved.splice(from, 1);
    moved.splice(to, 0, tile);
    return moved;
}

function reorderMonitorTiles(source, destination) {
    const preset = getActiveMonitorPreset();
    if (!preset) {
        return;
    }
    const custom = preset.source_mode === "custom";
    const tiles = custom ? preset.tiles || [] : resolveMonitorTileSpecs(preset);
    const moved = movedMonitorTiles(tiles, source, destination);
    if (!moved) {
        return;
    }

    const visibleTiles = custom ? moved.slice(0, resolveMonitorTileSpecs(preset).length) : moved;
    const visibleOrder = new Set(visibleTiles.map(tile => tile.symbol));
    const hiddenOrder = custom ? [] : (preset.tile_order || []).filter(symbol => !visibleOrder.has(symbol));
    const order = [...visibleOrder, ...hiddenOrder];
    const updated = custom ? { ...preset, tiles: moved } : { ...preset, tile_order: order };
    monitorState.config.presets = monitorState.config.presets.map(entry => entry === preset ? updated : entry);
    renderMonitorWall(false);
    return persistMonitorConfig({
        preset_reorder: {
            preset_id: preset.preset_id,
            source_mode: preset.source_mode,
            watchlist_group_id: preset.watchlist_group_id,
            tile_order: [...visibleOrder],
        },
    }, "已调整监控格顺序");
}

function moveCustomMonitorTile(symbol, delta) {
    const tiles = getActiveMonitorPreset()?.tiles || [];
    const index = tiles.findIndex(tile => tile.symbol === symbol);
    const destination = index >= 0 ? tiles[index + delta] : null;
    if (destination) {
        reorderMonitorTiles(symbol, destination.symbol);
    }
}

function removeCustomMonitorTile(symbol) {
    updateActivePresetAndSave(preset => {
        preset.tiles = preset.tiles.filter(tile => tile.symbol !== symbol);
    }, "已移除该监控格", false);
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
