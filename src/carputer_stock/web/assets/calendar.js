/* carputerStock 交易日收益日历工作区（月度日历格 + 年度 12 月总览与迷你热力日历 + 单日详情与补录） */

const CALENDAR_WEEKDAY_LABELS = ["一", "二", "三", "四", "五", "六", "日"];
const CALENDAR_SOURCE_LABELS = {
    live: { label: "实时快照", shortTag: "实时", badgeClass: "badge accent" },
    auto: { label: "收盘自动记录", shortTag: "", badgeClass: "badge" },
    backfill: { label: "历史日K回填", shortTag: "回", badgeClass: "badge" },
    manual: { label: "手动补录/校准", shortTag: "手", badgeClass: "badge warn" },
};

const calendarState = {
    view: "month",
    year: null,
    month: null,
    selectedDate: "",
    data: null,
    reqSeq: 0,
    isBackfilling: false,
};

function padTwoDigits(num) {
    return String(num).padStart(2, "0");
}

function formatIsoDateParts(year, month, day) {
    return `${String(year).padStart(4, "0")}-${padTwoDigits(month)}-${padTwoDigits(day)}`;
}

/** 返回公历指定日期对应的周一=0 .. 周日=6 索引（纯 UTC 计算，避免本地夏令时漂移）。 */
function mondayBasedWeekday(year, month, day) {
    const utcDay = new Date(Date.UTC(year, month - 1, day)).getUTCDay();
    return (utcDay + 6) % 7;
}

function daysInCalendarMonth(year, month) {
    return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

function resolveCalendarHeatClass(pnlNum, rateNum) {
    if (!Number.isFinite(pnlNum) || pnlNum === 0) {
        return "is-flat";
    }
    const absRatePct = Math.abs(Number(rateNum || 0)) * 100;
    const level = absRatePct >= 3 ? 3 : absRatePct >= 1 ? 2 : 1;
    return pnlNum > 0 ? `is-up heat-up-${level}` : `is-down heat-down-${level}`;
}

function formatCalendarCompactMoney(value) {
    if (privacyMode) {
        return "****";
    }
    const num = Number(value || 0);
    const absVal = Math.abs(num);
    const sign = num > 0 ? "+" : num < 0 ? "-" : "";
    if (absVal >= 1000000) {
        return `${sign}${(absVal / 10000).toFixed(1)}万`;
    }
    return `${sign}${absVal.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function buildMonthGridCells(year, month) {
    const firstWeekday = mondayBasedWeekday(year, month, 1);
    const totalDays = daysInCalendarMonth(year, month);
    const prevYear = month === 1 ? year - 1 : year;
    const prevMonth = month === 1 ? 12 : month - 1;
    const prevMonthDays = daysInCalendarMonth(prevYear, prevMonth);
    const nextYear = month === 12 ? year + 1 : year;
    const nextMonth = month === 12 ? 1 : month + 1;

    const cells = [];
    for (let offset = firstWeekday - 1; offset >= 0; offset -= 1) {
        const day = prevMonthDays - offset;
        const weekday = mondayBasedWeekday(prevYear, prevMonth, day);
        cells.push({
            dateStr: formatIsoDateParts(prevYear, prevMonth, day),
            day,
            inMonth: false,
            isWeekend: weekday >= 5,
        });
    }

    for (let day = 1; day <= totalDays; day += 1) {
        const weekday = mondayBasedWeekday(year, month, day);
        cells.push({
            dateStr: formatIsoDateParts(year, month, day),
            day,
            inMonth: true,
            isWeekend: weekday >= 5,
        });
    }

    let trailingDay = 1;
    while (cells.length % 7 !== 0) {
        const weekday = mondayBasedWeekday(nextYear, nextMonth, trailingDay);
        cells.push({
            dateStr: formatIsoDateParts(nextYear, nextMonth, trailingDay),
            day: trailingDay,
            inMonth: false,
            isWeekend: weekday >= 5,
        });
        trailingDay += 1;
    }

    return cells;
}

function setCalendarMsg(text, isErr) {
    const el = document.getElementById("calStatusMsg");
    if (!el) {
        return;
    }
    el.textContent = text || "";
    el.className = text ? `msg ${isErr ? "err" : "ok"}` : "msg";
}

function syncCalendarToolbarControls() {
    const viewBtns = document.querySelectorAll("#calViewToggle .period-btn");
    viewBtns.forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.calView === calendarState.view);
    });

    const yearSelect = document.getElementById("calYearSelect");
    const monthSelect = document.getElementById("calMonthSelect");
    const todayBtn = document.getElementById("calTodayBtn");
    const data = calendarState.data;

    if (yearSelect && data) {
        const currentYear = Number(data.year || calendarState.year || new Date().getFullYear());
        const available = new Set(data.available_years || []);
        available.add(currentYear);
        available.add(currentYear - 1);
        available.add(currentYear + 1);
        const sortedYears = [...available].filter((y) => y >= 2000 && y <= 2100).sort((a, b) => b - a);
        yearSelect.innerHTML = sortedYears
            .map((y) => `<option value="${y}">${y}年</option>`)
            .join("");
        yearSelect.value = String(currentYear);
    }

    if (monthSelect) {
        monthSelect.style.display = calendarState.view === "month" ? "inline-block" : "none";
        if (calendarState.month) {
            monthSelect.value = String(calendarState.month);
        }
    }

    if (todayBtn) {
        todayBtn.textContent = calendarState.view === "month" ? "回到本月" : "回到今年";
    }
}

function switchCalendarView(nextView) {
    if (nextView !== "month" && nextView !== "year") {
        return;
    }
    if (calendarState.view === nextView && calendarState.data) {
        return;
    }
    calendarState.view = nextView;
    loadPnlCalendar();
}

function stepCalendarPeriod(delta) {
    if (!calendarState.year) {
        loadPnlCalendar();
        return;
    }
    if (calendarState.view === "year") {
        calendarState.year = Math.max(2000, Math.min(2100, calendarState.year + delta));
    } else {
        let nextMonth = (calendarState.month || 1) + delta;
        let nextYear = calendarState.year;
        if (nextMonth < 1) {
            nextMonth = 12;
            nextYear -= 1;
        } else if (nextMonth > 12) {
            nextMonth = 1;
            nextYear += 1;
        }
        calendarState.year = Math.max(2000, Math.min(2100, nextYear));
        calendarState.month = nextMonth;
    }
    calendarState.selectedDate = "";
    loadPnlCalendar();
}

function onCalendarPeriodSelectChange() {
    const yearEl = document.getElementById("calYearSelect");
    const monthEl = document.getElementById("calMonthSelect");
    if (yearEl && yearEl.value) {
        calendarState.year = Number(yearEl.value);
    }
    if (monthEl && monthEl.value) {
        calendarState.month = Number(monthEl.value);
    }
    calendarState.selectedDate = "";
    loadPnlCalendar();
}

function jumpCalendarToday() {
    const refToday =
        (calendarState.data && calendarState.data.today) ||
        (latestSnapshot && latestSnapshot.trading_date) ||
        "";
    if (refToday && refToday.length >= 10) {
        calendarState.year = Number(refToday.slice(0, 4));
        calendarState.month = Number(refToday.slice(5, 7));
        calendarState.selectedDate = refToday;
    } else {
        const now = new Date();
        calendarState.year = now.getFullYear();
        calendarState.month = now.getMonth() + 1;
        calendarState.selectedDate = "";
    }
    loadPnlCalendar();
}

function openCalendarMonthFromYear(year, month, focusDate) {
    calendarState.view = "month";
    calendarState.year = year;
    calendarState.month = month;
    calendarState.selectedDate = focusDate || "";
    loadPnlCalendar();
}

async function loadPnlCalendar() {
    const seq = ++calendarState.reqSeq;
    const params = new URLSearchParams();
    params.set("view", calendarState.view);
    if (calendarState.year) {
        params.set("year", String(calendarState.year));
    }
    if (calendarState.view === "month" && calendarState.month) {
        params.set("month", String(calendarState.month));
    }

    try {
        const res = await fetch("/api/pnl-calendar?" + params.toString());
        const data = await res.json();
        if (seq !== calendarState.reqSeq) {
            return;
        }
        if (!res.ok || !data.ok) {
            setCalendarMsg(data.message || "收益日历加载失败", true);
            return;
        }
        calendarState.data = data;
        calendarState.year = Number(data.year);
        if (data.view === "month" && data.month) {
            calendarState.month = Number(data.month);
        }
        renderPnlCalendar();
    } catch (err) {
        if (seq === calendarState.reqSeq) {
            setCalendarMsg("网络异常，未能读取收益日历接口", true);
        }
    }
}

function renderCalendarSummaryStrip(data) {
    const strip = document.getElementById("calSummaryStrip");
    if (!strip || !data) {
        return;
    }
    const summary = data.summary || {};
    const totalPnl = Number(summary.total_pnl || 0);
    const returnRate = Number(summary.return_rate || 0);
    const tradingDays = Number(summary.trading_days || 0);
    const profitDays = Number(summary.profit_days || 0);
    const lossDays = Number(summary.loss_days || 0);
    const flatDays = Number(summary.flat_days || 0);
    const winRate = Number(summary.win_rate || 0);
    const avgDaily = Number(summary.avg_daily_pnl || 0);
    const maxProfit = summary.max_profit_day || null;
    const maxLoss = summary.max_loss_day || null;
    const periodLabel = data.view === "year" ? `${data.year}年累计盈亏` : `${data.year}年${data.month}月盈亏`;

    const maxProfitVal = maxProfit ? fmtMoney(maxProfit.daily_pnl, true) : "--";
    const maxProfitSub = maxProfit
        ? `${maxProfit.trading_date.slice(5)} · ${fmtPct(maxProfit.daily_pnl_rate, true)}`
        : "暂无盈利日";
    const maxLossVal = maxLoss ? fmtMoney(maxLoss.daily_pnl, true) : "--";
    const maxLossSub = maxLoss
        ? `${maxLoss.trading_date.slice(5)} · ${fmtPct(maxLoss.daily_pnl_rate, true)}`
        : "暂无亏损日";
    const flatPart = flatDays > 0 ? ` / ${flatDays}平` : "";

    strip.innerHTML =
        `<div class="val-cell cal-kpi">` +
        `<div class="val-k">${escapeHtml(periodLabel)}</div>` +
        `<div class="val-v cal-kpi-val ${dirClass(totalPnl)}">${fmtMoney(totalPnl, true)}</div>` +
        `<div class="val-s ${dirClass(returnRate)}">区间收益 ${fmtPct(returnRate, true)}</div>` +
        `</div>` +
        `<div class="val-cell cal-kpi">` +
        `<div class="val-k">盈利 / 亏损交易日</div>` +
        `<div class="val-v cal-kpi-val">` +
        `<span class="up">${profitDays}盈</span> / <span class="down">${lossDays}亏</span>${flatPart}` +
        `</div>` +
        `<div class="val-s">胜率 ${tradingDays > 0 ? fmtPct(winRate, false) : "--"} · 共 ${tradingDays} 日</div>` +
        `</div>` +
        `<div class="val-cell cal-kpi">` +
        `<div class="val-k">日均盈亏</div>` +
        `<div class="val-v cal-kpi-val ${dirClass(avgDaily)}">` +
        `${tradingDays > 0 ? fmtMoney(avgDaily, true) : "--"}</div>` +
        `<div class="val-s">按已记录交易日均值</div>` +
        `</div>` +
        `<div class="val-cell cal-kpi">` +
        `<div class="val-k">最大单日盈利</div>` +
        `<div class="val-v cal-kpi-val ${maxProfit ? "up" : ""}">${maxProfitVal}</div>` +
        `<div class="val-s">${escapeHtml(maxProfitSub)}</div>` +
        `</div>` +
        `<div class="val-cell cal-kpi">` +
        `<div class="val-k">最大单日亏损</div>` +
        `<div class="val-v cal-kpi-val ${maxLoss ? "down" : ""}">${maxLossVal}</div>` +
        `<div class="val-s">${escapeHtml(maxLossSub)}</div>` +
        `</div>`;
}

function findCalendarRecordByDate(dateStr) {
    const data = calendarState.data;
    if (!data || !dateStr) {
        return null;
    }
    if (data.view === "month") {
        return (data.days || []).find((item) => item.trading_date === dateStr) || null;
    }
    for (const monthObj of data.months || []) {
        const hit = (monthObj.days || []).find((item) => item.trading_date === dateStr);
        if (hit) {
            return hit;
        }
    }
    return null;
}

function resolveDefaultSelectedDate(data) {
    if (!data || data.view !== "month") {
        return "";
    }
    const prefix = `${String(data.year).padStart(4, "0")}-${padTwoDigits(data.month)}-`;
    if (calendarState.selectedDate && calendarState.selectedDate.startsWith(prefix)) {
        return calendarState.selectedDate;
    }
    if (data.today && data.today.startsWith(prefix)) {
        return data.today;
    }
    const days = data.days || [];
    if (days.length > 0) {
        return days[days.length - 1].trading_date;
    }
    return `${prefix}01`;
}

function selectCalendarDay(dateStr) {
    if (!dateStr) {
        return;
    }
    calendarState.selectedDate = dateStr;
    const grid = document.getElementById("calMonthGrid");
    if (grid) {
        grid.querySelectorAll(".cal-cell[data-date]").forEach((cell) => {
            cell.classList.toggle("is-selected", cell.dataset.date === dateStr);
        });
    }
    renderCalendarDayDetail(dateStr);
}

function renderCalendarDayDetail(dateStr) {
    const dateTitle = document.getElementById("calDetailDate");
    const sourceBadge = document.getElementById("calDetailSource");
    const metricsWrap = document.getElementById("calDetailMetrics");
    const deleteBtn = document.getElementById("calDeleteRecordBtn");
    const dateInput = document.getElementById("calEditDate");
    const pnlInput = document.getElementById("calEditPnl");
    const rateInput = document.getElementById("calEditRatePct");
    const assetInput = document.getElementById("calEditTotalAsset");
    const prevAssetInput = document.getElementById("calEditPrevAsset");
    const noteInput = document.getElementById("calEditNote");

    if (!dateTitle || !metricsWrap) {
        return;
    }

    const record = findCalendarRecordByDate(dateStr);
    const parts = dateStr ? dateStr.split("-").map(Number) : [];
    const weekdayName =
        parts.length === 3 ? `周${CALENDAR_WEEKDAY_LABELS[mondayBasedWeekday(parts[0], parts[1], parts[2])]}` : "";
    dateTitle.textContent = dateStr ? `${dateStr} · ${weekdayName}` : "选择日期查看详情";

    if (sourceBadge) {
        if (record) {
            const meta = CALENDAR_SOURCE_LABELS[record.source] || CALENDAR_SOURCE_LABELS.auto;
            sourceBadge.textContent = meta.label;
            sourceBadge.className = meta.badgeClass;
        } else {
            sourceBadge.textContent = "暂无记录";
            sourceBadge.className = "badge";
        }
    }

    if (record) {
        const pnlNum = Number(record.daily_pnl || 0);
        const rateNum = Number(record.daily_pnl_rate || 0);
        const totalAsset = Number(record.total_asset || 0);
        const prevAsset = Number(record.prev_close_total_asset || 0);
        const transferNum = Number(record.net_cash_transfer || 0);
        const noteHtml = record.note
            ? `<div class="sub" style="margin-top:6px;">备注：${escapeHtml(record.note)}</div>`
            : "";

        const totalAssetStr = totalAsset > 0 ? fmtMoney(totalAsset, false) : "--";
        const prevAssetStr = prevAsset > 0 ? fmtMoney(prevAsset, false) : "--";
        const transferStr = transferNum !== 0 ? fmtMoney(transferNum, true) : "0.00";
        const updatedTimeStr = escapeHtml((record.updated_at || "--").slice(11, 19) || "--");

        metricsWrap.innerHTML =
            `<div class="cal-detail-hero ${dirClass(pnlNum)}">` +
            `<div class="cal-detail-pnl">${fmtMoney(pnlNum, true)}</div>` +
            `<div class="cal-detail-rate">${fmtPct(rateNum, true)}</div>` +
            `</div>` +
            `<div class="cal-detail-grid">` +
            `<div class="val-cell"><div class="val-k">收盘总资产</div><div class="val-v">${totalAssetStr}</div></div>` +
            `<div class="val-cell"><div class="val-k">昨收基准资产</div><div class="val-v">${prevAssetStr}</div></div>` +
            `<div class="val-cell"><div class="val-k">当日银证净转账</div><div class="val-v">${transferStr}</div></div>` +
            `<div class="val-cell"><div class="val-k">更新时间</div><div class="val-v">${updatedTimeStr}</div></div>` +
            `</div>${noteHtml}`;
    } else {
        metricsWrap.innerHTML =
            `<div class="cal-detail-empty">该日暂无已记录盈亏，可在下方手动补录，或点击顶部「从历史日K回填」自动推算历史交易日。</div>`;
    }

    if (dateInput) {
        dateInput.value = dateStr || "";
    }
    if (pnlInput) {
        pnlInput.value = record ? String(record.daily_pnl) : "";
    }
    if (rateInput) {
        rateInput.value = record ? (Number(record.daily_pnl_rate || 0) * 100).toFixed(2) : "";
    }
    if (assetInput) {
        assetInput.value = record && Number(record.total_asset || 0) > 0 ? String(record.total_asset) : "";
    }
    if (prevAssetInput) {
        prevAssetInput.value =
            record && Number(record.prev_close_total_asset || 0) > 0 ? String(record.prev_close_total_asset) : "";
    }
    if (noteInput) {
        noteInput.value = record ? record.note || "" : "";
    }
    if (deleteBtn) {
        const canDelete = Boolean(record && record.source !== "live");
        deleteBtn.style.display = canDelete ? "inline-block" : "none";
    }
}

function renderMonthCalendarGrid(data) {
    const grid = document.getElementById("calMonthGrid");
    const titleEl = document.getElementById("calMonthTitle");
    if (!grid || !data) {
        return;
    }

    if (titleEl) {
        titleEl.textContent = `${data.year}年 ${data.month}月 交易日收益日历`;
    }

    const recordMap = new Map();
    (data.days || []).forEach((item) => {
        recordMap.set(item.trading_date, item);
    });

    const selectedDate = resolveDefaultSelectedDate(data);
    calendarState.selectedDate = selectedDate;
    const cells = buildMonthGridCells(Number(data.year), Number(data.month));
    const todayStr = data.today || "";

    grid.innerHTML = "";
    for (const cell of cells) {
        const record = cell.inMonth ? recordMap.get(cell.dateStr) || null : null;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.dataset.date = cell.dateStr;

        const classes = ["cal-cell"];
        if (!cell.inMonth) {
            classes.push("is-outside");
        }
        if (cell.isWeekend) {
            classes.push("is-weekend");
        }
        if (cell.dateStr === todayStr) {
            classes.push("is-today");
        }
        if (cell.inMonth && cell.dateStr === selectedDate) {
            classes.push("is-selected");
        }

        if (record) {
            const pnlNum = Number(record.daily_pnl || 0);
            const rateNum = Number(record.daily_pnl_rate || 0);
            classes.push("has-record", resolveCalendarHeatClass(pnlNum, rateNum));
            const srcMeta = CALENDAR_SOURCE_LABELS[record.source] || CALENDAR_SOURCE_LABELS.auto;
            const todayTag = cell.dateStr === todayStr ? '<span class="cal-tag is-today-tag">今</span>' : "";
            const srcTag = srcMeta.shortTag
                ? `<span class="cal-tag">${escapeHtml(srcMeta.shortTag)}</span>`
                : "";
            const pnlText = formatCalendarCompactMoney(pnlNum);
            const rateText = fmtPct(rateNum, true);
            btn.innerHTML =
                `<div class="cal-cell-top">` +
                `<span class="cal-day-num">${cell.day}</span>` +
                `<span class="cal-tags">${todayTag}${srcTag}</span>` +
                `</div>` +
                `<div class="cal-cell-pnl ${dirClass(pnlNum)}">${escapeHtml(pnlText)}</div>` +
                `<div class="cal-cell-rate ${dirClass(rateNum)}">${escapeHtml(rateText)}</div>`;
            btn.title = `${cell.dateStr} · 盈亏 ${fmtMoney(pnlNum, true)} (${rateText}) · ${srcMeta.label}`;
        } else {
            const todayTag = cell.dateStr === todayStr ? '<span class="cal-tag is-today-tag">今</span>' : "";
            btn.innerHTML =
                `<div class="cal-cell-top">` +
                `<span class="cal-day-num">${cell.day}</span>` +
                `<span class="cal-tags">${todayTag}</span>` +
                `</div>` +
                `<div class="cal-cell-empty">${cell.inMonth ? (cell.isWeekend ? "休" : "—") : ""}</div>`;
            btn.title = cell.dateStr;
        }

        btn.className = classes.join(" ");
        if (cell.inMonth) {
            btn.onclick = () => selectCalendarDay(cell.dateStr);
        } else {
            btn.onclick = () => {
                const targetYear = Number(cell.dateStr.slice(0, 4));
                const targetMonth = Number(cell.dateStr.slice(5, 7));
                openCalendarMonthFromYear(targetYear, targetMonth, cell.dateStr);
            };
        }
        grid.appendChild(btn);
    }

    renderCalendarDayDetail(selectedDate);
}

function renderYearCalendarGrid(data) {
    const grid = document.getElementById("calYearGrid");
    const titleEl = document.getElementById("calYearTitle");
    if (!grid || !data) {
        return;
    }

    if (titleEl) {
        titleEl.textContent = `${data.year}年 年度收益日历（点击月份卡片进入月度明细）`;
    }

    grid.innerHTML = "";
    const todayStr = data.today || "";

    for (const monthObj of data.months || []) {
        const yearNum = Number(monthObj.year || data.year);
        const monthNum = Number(monthObj.month);
        const summary = monthObj.summary || {};
        const totalPnl = Number(summary.total_pnl || 0);
        const returnRate = Number(summary.return_rate || 0);
        const tradingDays = Number(summary.trading_days || 0);
        const profitDays = Number(summary.profit_days || 0);
        const lossDays = Number(summary.loss_days || 0);
        const recordMap = new Map();
        (monthObj.days || []).forEach((item) => {
            recordMap.set(item.trading_date, item);
        });

        const card = document.createElement("div");
        const cardClasses = ["cal-year-card"];
        if (tradingDays > 0) {
            cardClasses.push("has-record", resolveCalendarHeatClass(totalPnl, returnRate));
        }
        card.className = cardClasses.join(" ");
        card.onclick = () => openCalendarMonthFromYear(yearNum, monthNum, "");

        const statsBadge =
            tradingDays > 0
                ? `<span class="badge"><span class="up">${profitDays}盈</span>` +
                  ` / <span class="down">${lossDays}亏</span></span>`
                : `<span class="badge">无记录</span>`;
        const pnlText = tradingDays > 0 ? fmtMoney(totalPnl, true) : "--";
        const rateText = tradingDays > 0 ? fmtPct(returnRate, true) : "--";
        const monthPnlCls = tradingDays > 0 ? dirClass(totalPnl) : "muted";
        const monthRateCls = tradingDays > 0 ? dirClass(returnRate) : "muted";

        const miniCells = buildMonthGridCells(yearNum, monthNum);
        const miniHtmlParts = [];
        for (const cell of miniCells) {
            if (!cell.inMonth) {
                miniHtmlParts.push('<span class="cal-mini-day is-outside"></span>');
                continue;
            }
            const rec = recordMap.get(cell.dateStr);
            if (rec) {
                const dPnl = Number(rec.daily_pnl || 0);
                const dRate = Number(rec.daily_pnl_rate || 0);
                const heatCls = resolveCalendarHeatClass(dPnl, dRate);
                const todayCls = cell.dateStr === todayStr ? " is-today" : "";
                const tip = `${cell.dateStr}: ${fmtMoney(dPnl, true)} (${fmtPct(dRate, true)})`;
                miniHtmlParts.push(
                    `<span class="cal-mini-day has-record ${heatCls}${todayCls}" ` +
                    `data-year="${yearNum}" data-month="${monthNum}" data-date="${cell.dateStr}" ` +
                    `title="${escapeHtml(tip)}">${cell.day}</span>`
                );
            } else {
                const wkCls = cell.isWeekend ? " is-weekend" : "";
                const todayCls = cell.dateStr === todayStr ? " is-today" : "";
                miniHtmlParts.push(
                    `<span class="cal-mini-day${wkCls}${todayCls}" ` +
                    `data-year="${yearNum}" data-month="${monthNum}" data-date="${cell.dateStr}" ` +
                    `title="${cell.dateStr}">${cell.day}</span>`
                );
            }
        }

        card.innerHTML =
            `<div class="cal-year-card-head">` +
            `<span class="cal-year-month-name">${monthNum}月</span>` +
            `${statsBadge}` +
            `</div>` +
            `<div class="cal-year-metrics">` +
            `<span class="cal-year-pnl ${monthPnlCls}">${escapeHtml(pnlText)}</span>` +
            `<span class="cal-year-rate ${monthRateCls}">${escapeHtml(rateText)}</span>` +
            `</div>` +
            `<div class="cal-mini-weekdays">${CALENDAR_WEEKDAY_LABELS.map((w) => `<span>${w}</span>`).join("")}</div>` +
            `<div class="cal-mini-grid">${miniHtmlParts.join("")}</div>`;

        card.querySelectorAll(".cal-mini-day[data-date]").forEach((miniEl) => {
            miniEl.addEventListener("click", (ev) => {
                ev.stopPropagation();
                openCalendarMonthFromYear(
                    Number(miniEl.dataset.year),
                    Number(miniEl.dataset.month),
                    miniEl.dataset.date
                );
            });
        });

        grid.appendChild(card);
    }
}

function renderPnlCalendar() {
    const data = calendarState.data;
    syncCalendarToolbarControls();
    if (!data) {
        return;
    }

    const monthSec = document.getElementById("calMonthSection");
    const yearSec = document.getElementById("calYearSection");
    if (monthSec) {
        monthSec.style.display = data.view === "month" ? "block" : "none";
    }
    if (yearSec) {
        yearSec.style.display = data.view === "year" ? "block" : "none";
    }

    renderCalendarSummaryStrip(data);
    if (data.view === "month") {
        renderMonthCalendarGrid(data);
    } else {
        renderYearCalendarGrid(data);
    }
}

/** 行情快照刷新后若当前正停留在包含今日的收益日历，平滑同步今日实时盈亏。 */
function syncCalendarWithLiveSnapshot(snapshot) {
    if (!snapshot || !calendarState.data || activeWorkspace !== "calendar") {
        return;
    }
    const todayStr = snapshot.trading_date || "";
    if (!todayStr || todayStr.length < 10) {
        return;
    }
    const snapYear = Number(todayStr.slice(0, 4));
    const snapMonth = Number(todayStr.slice(5, 7));
    const inActiveRange =
        calendarState.data.view === "year"
            ? Number(calendarState.data.year) === snapYear
            : Number(calendarState.data.year) === snapYear && Number(calendarState.data.month) === snapMonth;

    if (!inActiveRange) {
        return;
    }

    const existingToday = findCalendarRecordByDate(todayStr);
    if (existingToday && existingToday.source === "manual") {
        return;
    }
    if (
        existingToday &&
        existingToday.daily_pnl === snapshot.daily_pnl &&
        existingToday.daily_pnl_rate === snapshot.daily_pnl_rate &&
        existingToday.total_asset === snapshot.total_asset
    ) {
        return;
    }
    loadPnlCalendar();
}

async function saveCalendarDayRecord() {
    const dateVal = (document.getElementById("calEditDate")?.value || "").trim();
    const pnlVal = (document.getElementById("calEditPnl")?.value || "").trim();
    const ratePctVal = (document.getElementById("calEditRatePct")?.value || "").trim();
    const assetVal = (document.getElementById("calEditTotalAsset")?.value || "").trim();
    const prevAssetVal = (document.getElementById("calEditPrevAsset")?.value || "").trim();
    const noteVal = (document.getElementById("calEditNote")?.value || "").trim();

    if (!dateVal) {
        setCalendarMsg("请选择交易日期", true);
        return;
    }
    if (!pnlVal) {
        setCalendarMsg("请输入当日盈亏金额", true);
        return;
    }

    let rateRatio = "";
    if (ratePctVal !== "") {
        const pctNum = Number(ratePctVal);
        if (!Number.isFinite(pctNum)) {
            setCalendarMsg("当日盈亏比例须为合法数字", true);
            return;
        }
        rateRatio = (pctNum / 100).toFixed(6);
    }

    const payload = {
        trading_date: dateVal,
        daily_pnl: pnlVal,
        daily_pnl_rate: rateRatio,
        total_asset: assetVal,
        prev_close_total_asset: prevAssetVal,
        note: noteVal,
    };

    try {
        const res = await fetch("/api/pnl-calendar/record", {
            method: "POST",
            headers: authHeaders(),
            body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
            setCalendarMsg(data.message || "保存单日盈亏失败", true);
            return;
        }
        calendarState.selectedDate = dateVal;
        calendarState.year = Number(dateVal.slice(0, 4));
        calendarState.month = Number(dateVal.slice(5, 7));
        setCalendarMsg(`已保存 ${dateVal} 的每日盈亏记录`, false);
        loadPnlCalendar();
    } catch (err) {
        setCalendarMsg("网络异常，保存单日盈亏失败", true);
    }
}

async function deleteCalendarDayRecord() {
    const dateVal = (document.getElementById("calEditDate")?.value || calendarState.selectedDate || "").trim();
    if (!dateVal) {
        return;
    }
    if (!window.confirm(`确认删除 ${dateVal} 的每日盈亏记录？`)) {
        return;
    }
    try {
        const res = await fetch("/api/pnl-calendar/delete", {
            method: "POST",
            headers: authHeaders(),
            body: JSON.stringify({ trading_date: dateVal }),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
            setCalendarMsg(data.message || "删除记录失败", true);
            return;
        }
        setCalendarMsg(`已删除 ${dateVal} 的每日盈亏记录`, false);
        loadPnlCalendar();
    } catch (err) {
        setCalendarMsg("网络异常，删除记录失败", true);
    }
}

async function backfillPnlCalendar() {
    if (calendarState.isBackfilling) {
        return;
    }
    const btn = document.getElementById("calBackfillBtn");
    calendarState.isBackfilling = true;
    if (btn) {
        btn.disabled = true;
        btn.textContent = "回填推算中...";
    }
    setCalendarMsg("正在结合历史成交流水与日 K 线收盘价推算历史交易日收益...", false);

    try {
        const res = await fetch("/api/pnl-calendar/backfill", {
            method: "POST",
            headers: authHeaders(),
            body: JSON.stringify({ overwrite_existing: false }),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
            setCalendarMsg(data.message || "历史收益回填失败", true);
            return;
        }
        const warnText =
            Array.isArray(data.warnings) && data.warnings.length > 0
                ? `（提示：${data.warnings.join("；")}）`
                : "";
        setCalendarMsg(
            `历史回填完成：新增/更新 ${data.filled_count} 个交易日，保留已有 ${data.skipped_count} 日${warnText}`,
            false
        );
        loadPnlCalendar();
    } catch (err) {
        setCalendarMsg("网络异常，未能完成历史收益回填", true);
    } finally {
        calendarState.isBackfilling = false;
        if (btn) {
            btn.disabled = false;
            btn.textContent = "从历史日K回填";
        }
    }
}

function jumpToActivityForCalendarDay() {
    const targetDate = (document.getElementById("calEditDate")?.value || calendarState.selectedDate || "").trim();
    if (!targetDate) {
        return;
    }
    const fromEl = document.getElementById("logDateFrom");
    const toEl = document.getElementById("logDateTo");
    const actionEl = document.getElementById("logActionFilter");
    const symEl = document.getElementById("logSymbolFilter");
    if (fromEl) {
        fromEl.value = targetDate;
    }
    if (toEl) {
        toEl.value = targetDate;
    }
    if (actionEl) {
        actionEl.value = "";
    }
    if (symEl) {
        symEl.value = "";
    }
    switchWorkspace("trade");
}

function focusCalendarManualEntry() {
    if (calendarState.view !== "month") {
        calendarState.view = "month";
        loadPnlCalendar();
    }
    const pnlInput = document.getElementById("calEditPnl");
    if (pnlInput) {
        pnlInput.focus();
    }
}
