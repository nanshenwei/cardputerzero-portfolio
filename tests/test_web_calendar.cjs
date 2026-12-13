/* 交易日收益日历前端逻辑与渲染测试（Node VM 零浏览器依赖）。 */

const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const calendarSource = readFileSync(
    path.join(__dirname, "../src/carputer_stock/web/assets/calendar.js"),
    "utf8"
);

function createElementStub(tagName) {
    const classes = new Set();
    const children = [];
    let htmlValue = "";
    return {
        tagName: String(tagName || "div").toUpperCase(),
        dataset: {},
        style: {},
        title: "",
        value: "",
        textContent: "",
        get innerHTML() {
            return htmlValue;
        },
        set innerHTML(val) {
            htmlValue = String(val || "");
            if (htmlValue === "") {
                children.length = 0;
            }
        },
        disabled: false,
        className: "",
        children,
        classList: {
            add: (name) => classes.add(name),
            remove: (name) => classes.delete(name),
            toggle: (name, flag) => {
                if (flag === undefined) {
                    if (classes.has(name)) {
                        classes.delete(name);
                        return false;
                    }
                    classes.add(name);
                    return true;
                }
                if (flag) {
                    classes.add(name);
                    return true;
                }
                classes.delete(name);
                return false;
            },
            contains: (name) => classes.has(name),
        },
        appendChild: (child) => {
            children.push(child);
            return child;
        },
        querySelectorAll: () => [],
        addEventListener: () => {},
    };
}

test("月度日历格按周一首列对齐且正确处理闰年二月", () => {
    const context = {
        privacyMode: false,
        latestSnapshot: null,
        activeWorkspace: "calendar",
        document: { getElementById: () => null, querySelectorAll: () => [] },
    };
    const api = vm.runInNewContext(
        calendarSource +
            "\n({ buildMonthGridCells, mondayBasedWeekday, daysInCalendarMonth, resolveCalendarHeatClass });",
        context
    );

    // 2024 年 2 月为闰年，2024-02-01 是周四（周一=0 -> 索引 3）
    assert.equal(api.daysInCalendarMonth(2024, 2), 29);
    assert.equal(api.mondayBasedWeekday(2024, 2, 1), 3);
    const feb2024 = api.buildMonthGridCells(2024, 2);
    assert.equal(feb2024.length % 7, 0);
    assert.equal(feb2024[0].dateStr, "2024-01-29");
    assert.equal(feb2024[0].inMonth, false);
    assert.equal(feb2024[3].dateStr, "2024-02-01");
    assert.equal(feb2024[3].inMonth, true);
    assert.ok(feb2024.some((cell) => cell.dateStr === "2024-02-29" && cell.inMonth));

    // 2026 年 12 月：2026-12-01 是周二（索引 1）
    assert.equal(api.mondayBasedWeekday(2026, 12, 1), 1);
    const dec2026 = api.buildMonthGridCells(2026, 12);
    assert.equal(dec2026.length, 35);
    assert.equal(dec2026[1].dateStr, "2026-12-01");
    assert.equal(dec2026[5].isWeekend, true);
    assert.equal(dec2026[6].isWeekend, true);

    assert.equal(api.resolveCalendarHeatClass(1200, 0.035), "is-up heat-up-3");
    assert.equal(api.resolveCalendarHeatClass(-500, -0.015), "is-down heat-down-2");
    assert.equal(api.resolveCalendarHeatClass(0, 0), "is-flat");
});

test("收益日历支持月度/年度切换、渲染交易日盈亏与脱敏隐藏", async () => {
    const elements = new Map();
    const getEl = (id) => {
        if (!elements.has(id)) {
            elements.set(id, createElementStub("div"));
        }
        return elements.get(id);
    };

    const requests = [];
    const monthPayload = {
        ok: true,
        view: "month",
        year: 2026,
        month: 12,
        today: "2026-12-14",
        available_years: [2025, 2026],
        summary: {
            total_pnl: "1500.00",
            return_rate: "0.015000",
            trading_days: 2,
            profit_days: 1,
            loss_days: 1,
            flat_days: 0,
            win_rate: "0.500000",
            avg_daily_pnl: "750.00",
            max_profit_day: { trading_date: "2026-12-11", daily_pnl: "2000.00", daily_pnl_rate: "0.020000" },
            max_loss_day: { trading_date: "2026-12-14", daily_pnl: "-500.00", daily_pnl_rate: "-0.004902" },
        },
        days: [
            {
                trading_date: "2026-12-11",
                daily_pnl: "2000.00",
                daily_pnl_rate: "0.020000",
                total_asset: "102000.00",
                prev_close_total_asset: "100000.00",
                net_cash_transfer: "0.00",
                source: "auto",
                note: "",
                updated_at: "2026-12-11T15:05:00+08:00",
            },
            {
                trading_date: "2026-12-14",
                daily_pnl: "-500.00",
                daily_pnl_rate: "-0.004902",
                total_asset: "101500.00",
                prev_close_total_asset: "102000.00",
                net_cash_transfer: "0.00",
                source: "live",
                note: "",
                updated_at: "2026-12-14T14:30:00+08:00",
            },
        ],
    };

    const yearPayload = {
        ok: true,
        view: "year",
        year: 2026,
        today: "2026-12-14",
        available_years: [2025, 2026],
        summary: monthPayload.summary,
        months: Array.from({ length: 12 }, (_, idx) => ({
            year: 2026,
            month: idx + 1,
            summary: idx === 11 ? monthPayload.summary : {
                total_pnl: "0.00",
                return_rate: "0.000000",
                trading_days: 0,
                profit_days: 0,
                loss_days: 0,
                flat_days: 0,
                win_rate: "0.000000",
                avg_daily_pnl: "0.00",
                max_profit_day: null,
                max_loss_day: null,
            },
            days: idx === 11 ? monthPayload.days : [],
        })),
    };

    const context = {
        URLSearchParams,
        privacyMode: false,
        latestSnapshot: { trading_date: "2026-12-14" },
        activeWorkspace: "calendar",
        escapeHtml: (s) => String(s || ""),
        fmtMoney: (v, signed) => {
            if (context.privacyMode) {
                return "****";
            }
            const n = Number(v || 0);
            const abs = Math.abs(n).toFixed(2);
            return signed ? (n > 0 ? `+${abs}` : n < 0 ? `-${abs}` : abs) : (n < 0 ? `-${abs}` : abs);
        },
        fmtPct: (v, signed) => {
            const pct = (Number(v || 0) * 100).toFixed(2);
            return `${signed && Number(v || 0) > 0 ? "+" : ""}${pct}%`;
        },
        dirClass: (v) => (Number(v || 0) > 0 ? "up" : Number(v || 0) < 0 ? "down" : ""),
        document: {
            getElementById: getEl,
            querySelectorAll: () => [],
            createElement: (tag) => createElementStub(tag),
        },
        fetch: async (url) => {
            requests.push(String(url));
            const payload = String(url).includes("view=year") ? yearPayload : monthPayload;
            return { ok: true, json: async () => payload };
        },
    };

    const sandbox = vm.createContext(context);
    const api = vm.runInContext(
        calendarSource + "\n({ loadPnlCalendar, switchCalendarView, renderPnlCalendar, calendarState });",
        sandbox
    );

    // 1. 月度视图渲染
    await api.loadPnlCalendar();
    assert.equal(requests.length, 1);
    assert.match(requests[0], /view=month/);
    assert.equal(getEl("calMonthSection").style.display, "block");
    assert.equal(getEl("calYearSection").style.display, "none");
    assert.equal(getEl("calMonthGrid").children.length, 35);

    const day11 = getEl("calMonthGrid").children.find((node) => node.dataset.date === "2026-12-11");
    assert.ok(day11);
    assert.match(day11.innerHTML, /\+2,000\.00/);
    assert.match(day11.innerHTML, /\+2\.00%/);

    // 2. 脱敏模式下隐藏盈利金额但保留盈亏比例
    context.privacyMode = true;
    api.renderPnlCalendar();
    const day11Masked = getEl("calMonthGrid").children.find((node) => node.dataset.date === "2026-12-11");
    assert.match(day11Masked.innerHTML, /\*\*\*\*/);
    assert.match(day11Masked.innerHTML, /\+2\.00%/);

    // 3. 切换至年度视图并渲染 12 个月份卡片
    context.privacyMode = false;
    api.switchCalendarView("year");
    await new Promise(setImmediate);
    assert.equal(requests.length, 2);
    assert.match(requests[1], /view=year/);
    assert.equal(getEl("calMonthSection").style.display, "none");
    assert.equal(getEl("calYearSection").style.display, "block");
    assert.equal(getEl("calYearGrid").children.length, 12);
    assert.match(getEl("calYearGrid").children[11].innerHTML, /\+1500\.00/);
    assert.match(getEl("calYearGrid").children[11].innerHTML, /\+1\.50%/);
});
