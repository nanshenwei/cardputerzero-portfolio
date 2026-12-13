/* carputerStock 持仓/自选/交易流水/AI识图/系统设置工作区面板逻辑 */

const MAX_OCR_IMAGE_BYTES = 10 * 1024 * 1024;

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
let latestClearedData = null;
let clearedCollapsed = true;
let activityPage = 1;
let activityTotalPages = 1;
let calibrationNeedsUndoReview = false;

function sortItems(list, state) {
  const copied = (list || []).slice();
  if (!state || !state.key) {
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
    return (Number(a[state.key] || 0) - Number(b[state.key] || 0)) * state.dir;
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

function redrawVisibleSparklines() {
  const isPixel = isWebPixelTheme();
  document.querySelectorAll("canvas.spark-canvas").forEach((canvas) => {
    const sym = canvas.dataset.symbol;
    const chg = canvas.dataset.chg;
    if (sym) {
        drawSparklineCanvas(canvas, latestSparklines[sym], chg, isPixel, privacyMode);
    }
  });
}

function renderPositionsView() {
  const positions = (latestSnapshot && latestSnapshot.positions) || [];
  const badge = document.getElementById("posCountBadge");
  if (badge) {
    badge.textContent = `${positions.length} 只`;
  }
  const sortedPositions = sortItems(positions, posSort);
  updateSortHeaderIcons("posHead", posSort);
  const tbody = document.getElementById("posBody");
  if (!tbody) {
    return;
  }
  tbody.innerHTML = "";
  if (!sortedPositions.length) {
    tbody.innerHTML = `<tr><td colspan="10" style="text-align:center;color:var(--muted);padding:22px;">暂无持仓，请前往「交易与流水」或「AI 识图导表」录入</td></tr>`;
    return;
  }

  sortedPositions.forEach((p) => {
    const decimals = p.security_type === "ETF" ? 3 : 2;
    const safeSym = sanitizeSymbolAttr(p.symbol);
    const valCellHtml = formatCompactValuationCell(p);
    const chgNum = Number(p.change_percent || 0);
    const chgChipCls = chgNum > 0 ? "up" : chgNum < 0 ? "down" : "flat";
    const tr = document.createElement("tr");
    if (inspectorState.symbol === p.symbol) {
      tr.className = "row-selected";
    }
    tr.onclick = (ev) => {
      if (ev.target && ev.target.closest("button.modal-trigger")) {
        return;
      }
      selectInspectorSymbol(p.symbol);
    };
    tr.ondblclick = () => openChartModal(p.symbol);
    tr.innerHTML =
      `<td><button class="sym-btn" type="button" onclick="selectInspectorSymbol('${safeSym}')">` +
      `<strong>${escapeHtml(p.name)}</strong>` +
      `<div class="sub">${escapeHtml(p.symbol)} · ${escapeHtml(p.security_type)}</div></button></td>` +
        `<td><canvas class="spark-canvas" data-symbol="${safeSym}"` +
        ` data-chg="${escapeHtml(p.change_percent)}"` +
        ` onclick="onSparkClick(event,this)"></canvas></td>` +
      `<td style="font-weight:700;">${Number(p.last_price).toFixed(decimals)}</td>` +
      `<td><span class="chg-chip ${chgChipCls}">${fmtPct(p.change_percent, true)}</span></td>` +
      `<td>${valCellHtml}</td>` +
      `<td class="${dirClass(p.daily_pnl)}"><strong>${fmtMoney(p.daily_pnl, true)}</strong><div class="sub">${fmtPct(p.daily_pnl_rate, true)}</div></td>` +
      `<td>${Number(p.avg_cost_price).toFixed(4)}<div class="sub">保 ${Number(p.diluted_cost_price).toFixed(4)}</div></td>` +
      `<td class="${dirClass(p.holding_pnl)}"><strong>${fmtMoney(p.holding_pnl, true)}</strong><div class="sub">${fmtPct(p.holding_pnl_rate, true)}</div></td>` +
      `<td class="${dirClass(p.realized_pnl_cum)}">${fmtMoney(p.realized_pnl_cum, true)}</td>` +
      `<td>${fmtQty(p.quantity)}<div class="sub">${fmtPct(p.weight_ratio, false)}</div></td>`;
    tbody.appendChild(tr);
  });
  redrawVisibleSparklines();
}

function buildSymbolGroupsMap(groups) {
  const map = new Map();
  (groups || []).forEach((g) => {
    (g.items || []).forEach((item) => {
      if (!map.has(item.symbol)) {
        map.set(item.symbol, []);
      }
      map.get(item.symbol).push({ group_id: g.group_id, name: g.name });
    });
  });
  return map;
}

function syncAddGroupCheckboxes(groups, forceResetToActive) {
  const sig = (groups || []).map((g) => `${g.group_id}:${g.name}`).join("|");
  const wrap = document.getElementById("wlAddGroupChecks");
  if (!wrap) {
    return;
  }
  if (!forceResetToActive && sig === wlGroupSignature && wrap.children.length === groups.length) {
    return;
  }
  wlGroupSignature = sig;
  const validIds = new Set(groups.map((g) => g.group_id));
  selectedAddGroupIds = new Set([...selectedAddGroupIds].filter((id) => validIds.has(id)));
  if (forceResetToActive && activeWatchlistGroupId !== "__ALL__" && validIds.has(activeWatchlistGroupId)) {
    selectedAddGroupIds = new Set([activeWatchlistGroupId]);
  } else if (selectedAddGroupIds.size === 0 && groups.length > 0) {
    const fallback =
      activeWatchlistGroupId !== "__ALL__" && validIds.has(activeWatchlistGroupId)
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

function openItemGroupEditor(symbol, name) {
  const groups = (latestSnapshot && latestSnapshot.watchlist_groups) || [];
  const symMap = buildSymbolGroupsMap(groups);
  const owned = new Set((symMap.get(symbol) || []).map((g) => g.group_id));
  editingWlSymbol = { symbol, name };
  document.getElementById("wlEditorTitle").textContent = `编辑「${name} (${symbol})」的多分组归属：`;
  const wrap = document.getElementById("wlEditorChecks");
  wrap.innerHTML = "";
  groups.forEach((g) => {
    const label = document.createElement("label");
    label.className = "chk-pill";
    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.className = "wl-edit-grp-chk";
    chk.value = g.group_id;
    chk.checked = owned.has(g.group_id);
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
  if (pills) {
    pills.innerHTML = "";
    const allBtn = document.createElement("button");
    allBtn.className = "ghost" + (activeWatchlistGroupId === "__ALL__" ? " active" : "");
    allBtn.type = "button";
    allBtn.textContent = `全部自选 (${uniqueAllItems.length})`;
    allBtn.onclick = () => {
      activeWatchlistGroupId = "__ALL__";
      renderWatchlistView();
    };
    pills.appendChild(allBtn);

    groups.forEach((g) => {
      const btn = document.createElement("button");
      btn.className = "ghost" + (g.group_id === activeWatchlistGroupId ? " active" : "");
      btn.type = "button";
      btn.textContent = `${g.name} (${g.items.length})`;
      btn.onclick = () => {
        activeWatchlistGroupId = g.group_id;
        syncAddGroupCheckboxes(groups, true);
        renderWatchlistView();
      };
      pills.appendChild(btn);
    });
  }

  syncAddGroupCheckboxes(groups, false);

  let displayItems = uniqueAllItems;
  if (activeWatchlistGroupId !== "__ALL__") {
    const activeGroup = groups.find((g) => g.group_id === activeWatchlistGroupId) || { items: [] };
    displayItems = activeGroup.items || [];
  }
  const sortedItems = sortItems(displayItems, wlSort);
  updateSortHeaderIcons("wlHead", wlSort);
  const tbody = document.getElementById("wlBody");
  if (!tbody) {
    return;
  }
  tbody.innerHTML = "";
  sortedItems.forEach((item) => {
    const decimals = item.security_type === "ETF" ? 3 : 2;
    const itemGroups = symGroupsMap.get(item.symbol) || [];
    const tagsHtml = itemGroups.map((g) => `<span class="grp-tag">${escapeHtml(g.name)}</span>`).join("");
    const safeSym = sanitizeSymbolAttr(item.symbol);
    const safeName = String(item.name || "").replace(/['\\]/g, "");
    const removeBtn =
      activeWatchlistGroupId !== "__ALL__"
        ? ` <button class="danger-ghost xs" type="button" onclick="event.stopPropagation();removeWatchlistItem('${safeSym}')">移出</button>`
        : "";
    const valCellHtml = formatCompactValuationCell(item);
    const chgNum = Number(item.change_percent || 0);
    const chgChipCls = chgNum > 0 ? "up" : chgNum < 0 ? "down" : "flat";
    const tr = document.createElement("tr");
    if (inspectorState.symbol === item.symbol) {
      tr.className = "row-selected";
    }
    tr.onclick = () => selectInspectorSymbol(item.symbol);
    tr.ondblclick = () => openChartModal(item.symbol);
    tr.innerHTML =
      `<td><button class="sym-btn" type="button" onclick="selectInspectorSymbol('${safeSym}')">` +
      `<strong>${escapeHtml(item.name)}</strong>` +
      `<div class="sub">${escapeHtml(item.symbol)} · ${escapeHtml(item.security_type)}</div></button></td>` +
        `<td><canvas class="spark-canvas" data-symbol="${safeSym}"` +
        ` data-chg="${escapeHtml(item.change_percent)}"` +
        ` onclick="onSparkClick(event,this)"></canvas></td>` +
      `<td style="text-align:left;"><div class="grp-tags">${tagsHtml}</div></td>` +
      `<td>${item.is_held ? '<span class="badge accent">已持仓</span>' : '<span class="badge">自选</span>'}</td>` +
      `<td style="font-weight:700;">${Number(item.last_price).toFixed(decimals)}</td>` +
      `<td><span class="chg-chip ${chgChipCls}">${fmtPct(item.change_percent, true)}</span></td>` +
      `<td>${valCellHtml}</td>` +
      `<td>${escapeHtml(item.note || "-")}</td>` +
      `<td>` +
      `<button class="ghost xs" type="button" onclick="event.stopPropagation();addSymbolToCustomMonitorWall('${safeSym}')">+墙</button> ` +
      `<button class="ghost xs" type="button" onclick="event.stopPropagation();openItemGroupEditor('${safeSym}','${escapeHtml(safeName)}')">编组</button>${removeBtn}` +
      `</td>`;
    tbody.appendChild(tr);
  });
  populateOcrGroupSelect();
  populateMonitorGroupSelects();
  redrawVisibleSparklines();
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
  const groupCount = ((data.snapshot && data.snapshot.watchlist_groups) || []).length;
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
    `<input class="cal-sym" placeholder="代码如 600519" value="${escapeHtml(pos ? pos.symbol : "")}" />` +
    `<input class="cal-name" placeholder="名称" value="${escapeHtml(pos ? pos.name : "")}" />` +
    `<input class="cal-qty" type="number" placeholder="股数" value="${escapeHtml(pos ? pos.quantity : "")}" />` +
    `<input class="cal-cost" type="number" step="0.0001" placeholder="移动加权均价" value="${escapeHtml(pos ? pos.avg_cost_price : "")}" />` +
    `<button class="danger-ghost xs" type="button" onclick="this.parentElement.remove()">删除</button>`;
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
    execution_time: document.getElementById("tExecutionTime").value,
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
    document.getElementById("tExecutionTime").value = "";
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

/** 用流水身份和服务预览生成确认文本，沿用页面脱敏设置。 */
function describeTradeUndo(item, preview) {
    const side = item.action === "BUY" ? "买入" : "卖出";
    const recordedAt = (item.timestamp || "").slice(11, 19);
    const clock = item.execution_time ? `成交 ${item.execution_time}` : `记账 ${recordedAt}`;
    const name = item.name || item.symbol;
    const { before, after } = preview;
    const price = value => {
        if (privacyMode) {
            return "****";
        }
        return value === null ? "—" : `¥${Number(value).toFixed(4)}`;
    };
    return [
        `撤销流水 #${item.record_id}？`,
        `${item.trade_date} ${clock} ${name}（${item.symbol}）`,
        `${side} ${fmtQty(item.quantity)} 股，成交价 ¥${item.price}`,
        "",
        preview.basis === "backup" ? "这笔旧成交按事前备份推算，请核对结果。" : "请核对撤销后的结果。",
        `持仓 ${fmtQty(before.quantity)} → ${fmtQty(after.quantity)} 股`,
        `持仓均价 ${price(before.avg_cost_price)} → ${price(after.avg_cost_price)}`,
        `可用现金 ${fmtMoney(before.cash_available, false)} → ${fmtMoney(after.cash_available, false)}`,
        `累计已实现盈亏 ${fmtMoney(before.realized_pnl_cum, true)} → ${fmtMoney(after.realized_pnl_cum, true)}`,
    ].join("\n");
}

/** 先取得只读结果，再用确认指纹提交。用户取消时不发写入请求。 */
async function undoActivityTrade(item, button) {
    const status = document.getElementById("logUndoMsg");
    status.hidden = true;
    button.disabled = true;
    const identity = { record_id: item.record_id, undo_token: item.undo_token };
    let submitting = false;
    let succeeded = false;
    let message = "";
    try {
        const previewResponse = await fetch("/api/trades/undo/preview", {
            method: "POST",
            headers: authHeaders(),
            body: JSON.stringify(identity),
        });
        const preview = await previewResponse.json();
        if (!previewResponse.ok || preview.ok !== true) {
            message = preview.message || "未能读取撤销预览";
            return;
        }
        if (privacyMode && preview.basis === "backup") {
            message = "这笔旧成交需要核对备份推算结果，请关闭脱敏后再撤销";
            return;
        }
        if (!window.confirm(describeTradeUndo(item, preview))) {
            return;
        }

        submitting = true;
        const response = await fetch("/api/trades/undo", {
            method: "POST",
            headers: authHeaders(),
            body: JSON.stringify({ ...identity, confirmation_token: preview.confirmation_token }),
        });
        const payload = await response.json();
        succeeded = response.ok && payload.ok === true;
        const side = item.action === "BUY" ? "买入" : "卖出";
        message = succeeded ? `已撤销 ${item.name || item.symbol} 的这笔${side}` : payload.message || "撤销失败";
    } catch {
        message = submitting ? "网络异常，未能确认撤销结果，请刷新流水" : "网络异常，未能读取撤销预览";
    } finally {
        button.disabled = false;
        if (message) {
            setMsg(status.id, message, !succeeded);
            status.hidden = false;
        }
    }

    if (succeeded) {
        calibrationNeedsUndoReview = true;
        setMsg("calMsg", "成交已撤销，保存校准前请核对现有表单", false);
        loadSnapshot();
        loadActivityLog(1);
        loadClearedPositions();
        loadSparklines();
        if (inspectorState.symbol) {
            refreshInspectorChart(false);
        }
        if (modalChartState.open) {
            refreshActiveChart(false);
        }
    }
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
    document.getElementById("logSummary").textContent = `共 ${data.total} 条 · ${activityPage}/${activityTotalPages}页`;
    document.getElementById("logPageInfo").textContent = `${activityPage} / ${activityTotalPages}`;
    document.getElementById("logPrevBtn").disabled = activityPage <= 1;
    document.getElementById("logNextBtn").disabled = activityPage >= activityTotalPages;

    const tbody = document.getElementById("activityLogBody");
    tbody.innerHTML = "";
    const items = data.items || [];
    if (!items.length) {
        tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:var(--muted);padding:18px;">' +
            '暂无匹配的成交或银证转账记录</td></tr>';
        return;
    }

    for (const item of items) {
        const tr = document.createElement("tr");
        const isTrade = item.record_type === "TRADE";
        const recordedAt = (item.timestamp || "").slice(11, 19);
        const timePart = item.execution_time ? `成交 ${item.execution_time}` : recordedAt;
        const dateHtml =
            `<strong>${escapeHtml(item.trade_date || "-")}</strong>` +
            (timePart ? `<div class="sub">${escapeHtml(timePart)}</div>` : "");
        const label = item.name || item.symbol || "-";
        const description = isTrade ? item.symbol : "资金流水";
        const targetHtml = `<strong>${escapeHtml(label)}</strong><div class="sub">${escapeHtml(description)}</div>`;
        const qtyStr = isTrade ? fmtQty(item.quantity) : "-";
        const priceStr = isTrade ? Number(item.price || 0).toFixed(3) : "-";
        const amountStr = fmtMoney(item.amount, false);
        const feeLabel = `¥${Number(item.fee_total || 0).toFixed(2)}`;
        const estimated = item.fee_is_estimated ? '<div class="sub">估算</div>' : "";
        const visibleFee = privacyMode ? "****" : feeLabel + estimated;
        const feeStr = isTrade ? visibleFee : "-";

        tr.innerHTML =
            `<td>${dateHtml}</td>` +
            `<td style="text-align:left;">${actionBadgeHtml(item.action)}</td>` +
            `<td style="text-align:left;">${targetHtml}</td>` +
            `<td>${qtyStr}</td><td>${priceStr}</td><td>${amountStr}</td><td>${feeStr}</td>`;
        const actions = tr.insertCell();
        if (item.undo_token) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "danger-ghost xs";
            button.textContent = "撤销";
            button.addEventListener("click", () => {
                undoActivityTrade(item, button);
            });
            actions.appendChild(button);
        } else {
            actions.textContent = "—";
        }
        tbody.appendChild(tr);
    }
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
    if (calibrationNeedsUndoReview &&
        !window.confirm("校准表单可能是在撤销成交之前载入的。已按实际持仓和现金更新表单？")) {
        return;
    }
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
    calibrationNeedsUndoReview = false;
    loadSnapshot();
    loadClearedPositions();
}

function toggleOcrTargetGroup() {
  const mode = document.getElementById("ocrMode").value;
  document.getElementById("ocrGroupWrap").style.display = mode === "watchlist" ? "flex" : "none";
  populateOcrGroupSelect();
}

function populateOcrGroupSelect() {
  const sel = document.getElementById("ocrTargetGroup");
  if (!sel || !latestSnapshot) {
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

function hideAllDraftAreas() {
  document.getElementById("tradesDraftArea").style.display = "none";
  document.getElementById("holdingsDraftArea").style.display = "none";
  document.getElementById("wlDraftArea").style.display = "none";
  const emptyHint = document.getElementById("draftEmptyHint");
  if (emptyHint) {
    emptyHint.style.display = "block";
  }
}

function renderHoldingsDraft(draft) {
  hideAllDraftAreas();
  pendingHoldingsDraft = draft;
  document.getElementById("draftEmptyHint").style.display = "none";
  document.getElementById("holdingsDraftArea").style.display = "block";
  document.getElementById("draftWarnings").textContent = (draft.warnings || []).join("；");
  const tbody = document.getElementById("draftBody");
  tbody.innerHTML = "";
  (draft.diff || []).forEach((item) => {
    const tr = document.createElement("tr");
    tr.innerHTML =
      `<td class="diff-${escapeHtml(item.action)}">${escapeHtml(item.action)}</td>` +
      `<td>${escapeHtml(item.symbol)}</td><td>${escapeHtml(item.name)}</td>` +
      `<td>${escapeHtml(item.old_quantity ?? "-")}</td><td>${escapeHtml(item.new_quantity ?? "-")}</td>` +
      `<td>${escapeHtml(item.old_cost ?? "-")}</td><td>${escapeHtml(item.new_cost ?? "-")}</td>`;
    tbody.appendChild(tr);
  });
}

function renderTradesDraft(draft) {
  hideAllDraftAreas();
  pendingTradesDraft = draft;
  document.getElementById("draftEmptyHint").style.display = "none";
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
    const detailVal =
      e.action === "CASH_IN" || e.action === "CASH_OUT"
        ? `¥${escapeHtml(e.amount)}`
        : `费 ¥${escapeHtml(e.fee_total || "估算")}`;
    let statusHtml = '<span class="badge">新记录</span>';
    if (e.action === "IGNORE") {
      statusHtml = '<span class="badge">已忽略</span>';
    } else if (e.is_duplicate) {
      statusHtml = `<span class="badge warn" title="${escapeHtml(e.duplicate_reason || "账本已有相同记录")}">疑似已记</span>`;
    }
    tr.innerHTML =
      `<td><input type="checkbox" class="trade-chk" data-idx="${idx}" ${e.selected ? "checked" : ""} /></td>` +
      `<td>${escapeHtml(e.trade_date || "-")}</td><td>${escapeHtml(e.action)}</td><td>${statusHtml}</td>` +
      `<td>${escapeHtml(e.symbol || "-")}</td><td>${escapeHtml(e.name || "-")}</td>` +
      `<td>${escapeHtml(e.quantity || "-")}</td><td>${escapeHtml(e.price || "-")}</td><td>${detailVal}</td>`;
    if (e.action === "BUY" || e.action === "SELL") {
        const clock = document.createElement("input");
        clock.type = "time";
        clock.step = "1";
        clock.value = e.execution_time || "";
        clock.title = "实际成交时间（未知请留空）";
        clock.setAttribute("aria-label", clock.title);
        clock.addEventListener("input", () => {
            e.execution_time = clock.value;
        });
        tr.cells[1].append(document.createElement("br"), clock);
    }
    tbody.appendChild(tr);
  });
}

function renderWatchlistDraft(draft) {
  hideAllDraftAreas();
  pendingWatchlistDraft = draft;
  document.getElementById("draftEmptyHint").style.display = "none";
  document.getElementById("wlDraftArea").style.display = "block";
  document.getElementById("wlDraftWarnings").textContent = (draft.warnings || []).join("；");
  const tbody = document.getElementById("wlDraftBody");
  tbody.innerHTML = "";
  (draft.items || []).forEach((item, idx) => {
    const tr = document.createElement("tr");
    tr.innerHTML =
      `<td><input type="checkbox" class="wl-chk" data-idx="${idx}" checked /></td>` +
      `<td>${escapeHtml(item.symbol)}</td><td>${escapeHtml(item.name)}</td><td>${escapeHtml(item.security_type)}</td>`;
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
  setMsg("importMsg", `已解析（编码 ${data.draft.detected_encoding}），请核对右侧差异后确认`, false);
}

function formatByteSize(byteCount) {
  const size = Number(byteCount || 0);
  if (size < 1024 * 1024) {
    return `${(size / 1024).toFixed(1)} KB`;
  }
  return `${(size / (1024 * 1024)).toFixed(2)} MB`;
}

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
    infoEl.textContent = `来源：${sourceLabel} · ${mimeType || "image/png"} · ${formatByteSize(file.size)}`;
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

function handleOcrPaste(event) {
  const importPanel = document.getElementById("ws-import");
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
    setMsg("importMsg", "读取剪贴板失败，可直接按 Cmd+V / Ctrl+V 粘贴", true);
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
    window.isSecureContext && navigator.clipboard && typeof navigator.clipboard.read === "function",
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
      setMsg("importMsg", "AI 持仓识别完成，请核对右侧差异后确认覆盖", false);
    }
  } catch (err) {
    setMsg("importMsg", `图片上传或解析失败：${err && err.message ? err.message : "网络异常"}`, true);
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
      `该操作会清除当前全部持仓、历史买卖流水与已清仓记录，仅保留本次勾选的 ${selectedEntries.length} 条流水。\n` +
      "如果只是补记今日或近期成交，请取消并改选「追加记入当前账本」。\n\n确定仍要清空重建吗？";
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

async function loadOcrConfig() {
  const res = await fetch("/api/ocr-config");
  const data = await res.json();
  const ocr = data.ocr || {};
    const endpointInput = document.getElementById("oEndpoint");
    endpointInput.value = ocr.endpoint_url || "";
    endpointInput.dataset.localPreset = ocr.local_preset_endpoint || "";
  document.getElementById("oModel").value = ocr.model || "google/gemini-2.5-flash";
  document.getElementById("oTimeout").value = ocr.timeout_seconds || 30;
  document.getElementById("oApiKey").value = "";
  document.getElementById("oApiKey").placeholder = ocr.has_api_key
    ? "已保存，同一服务可留空"
    : "填写 API Key";
  const hint = document.getElementById("ocrStatusHint");
  if (hint) {
    hint.textContent = ocr.is_configured ? `当前已配置：${ocr.model}` : "尚未配置 AI 视觉接口（请前往「系统与设置」配置）";
  }
}

function applyOcrPreset(kind) {
  if (kind === "openrouter") {
    document.getElementById("oEndpoint").value = "https://openrouter.ai/api/v1/chat/completions";
    document.getElementById("oModel").value = "google/gemini-2.5-flash";
  } else if (kind === "deepseek") {
    document.getElementById("oEndpoint").value = "https://api.deepseek.com/v1/chat/completions";
    document.getElementById("oModel").value = "deepseek-chat";
  } else {
    const endpointInput = document.getElementById("oEndpoint");
    endpointInput.value = endpointInput.dataset.localPreset || "";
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
    screen_schedule_keep_on: document.getElementById("sScreenScheduleKeepOn").value === "true",
    backlight_takeover: document.getElementById("sBacklightTakeover").value === "true",
    backlight_active_percent: document.getElementById("sBacklightActive").value.trim(),
    backlight_dim_percent: document.getElementById("sBacklightDim").value.trim(),
    backlight_idle_timeout_seconds: document.getElementById("sBacklightTimeout").value.trim(),
    zeropower_takeover: document.getElementById("sZeropowerTakeover").value === "true",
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
    if (typeof rescheduleAutoRefresh === "function") {
      rescheduleAutoRefresh();
    }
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
  loadMonitorConfig();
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
  loadMonitorConfig();
  loadActivityLog(1);
  loadClearedPositions();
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
  if (!window.confirm("确认清空独立历史行情缓存库（data/market_cache.db）？\n不会影响您的持仓账本、流水与资金记录。")) {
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
  monitorState.tileCache.clear();
  setMsg("settingsMsg", "独立历史行情缓存库已清空重建（个人账本未受任何影响）", false);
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
    clearedSort = { key: primaryKey, type, dir: -1 };
  }
  renderClearedPositionsView();
}

function inspectSymbolActivity(symbol) {
  switchWorkspace("trade");
  document.getElementById("logActionFilter").value = "TRADE";
  document.getElementById("logSymbolFilter").value = symbol;
  document.getElementById("logDateFrom").value = "";
  document.getElementById("logDateTo").value = "";
  loadActivityLog(1);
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
  summaryEl.textContent = `共 ${data.count} 只 · 落袋 ${pnlText} · 胜率 ${winPct} (${data.win_count}/${data.count})`;
  summaryEl.className = "badge " + dirClass(data.total_realized_pnl);

  const sorted = sortItems(items, clearedSort);
  updateSortHeaderIcons("clearedHead", clearedSort);
  tbody.innerHTML = "";
  sorted.forEach((item) => {
    const decimals = item.security_type === "ETF" ? 3 : 2;
    const tr = document.createElement("tr");
    const dateSub =
      item.trade_count > 0
        ? `共 ${item.trade_count} 笔 · 始于 ${escapeHtml(item.first_trade_date || "-")}`
        : "快照归档";
    const buyPriceStr = Number(item.avg_buy_price || 0) > 0 ? Number(item.avg_buy_price).toFixed(decimals) : "-";
    const sellPriceStr = Number(item.avg_sell_price || 0) > 0 ? Number(item.avg_sell_price).toFixed(decimals) : "-";
    const feeStr = privacyMode ? "****" : `¥${Number(item.total_fees || 0).toFixed(2)}`;
    const safeSym = sanitizeSymbolAttr(item.symbol);
    tr.innerHTML =
      `<td><button class="sym-btn" type="button" onclick="openChartModal('${safeSym}')">` +
      `<strong>${escapeHtml(item.name || item.symbol)}</strong>` +
      `<div class="sub">${escapeHtml(item.symbol)} · ${escapeHtml(item.security_type)}</div></button></td>` +
      `<td><strong>${escapeHtml(item.last_sell_date || "-")}</strong><div class="sub">${dateSub}</div></td>` +
      `<td>${buyPriceStr}<div class="sub">${fmtQty(item.total_buy_qty, " 股")}</div></td>` +
      `<td>${sellPriceStr}<div class="sub">${fmtQty(item.total_sell_qty, " 股")}</div></td>` +
      `<td class="${dirClass(item.realized_pnl)}">${fmtMoney(item.realized_pnl, true)}<div class="sub">${fmtPct(item.realized_pnl_rate, true)}</div></td>` +
      `<td>${feeStr}</td>` +
      `<td><button class="ghost xs" type="button" onclick="inspectSymbolActivity('${safeSym}')">查流水</button></td>`;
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
