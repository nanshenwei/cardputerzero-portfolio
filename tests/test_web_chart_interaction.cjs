// Web 图表和监控墙交互回归；使用 Node 内置测试器，无浏览器或网络依赖。
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = readFileSync(path.join(__dirname, "../src/carputer_stock/web/assets/charts.js"), "utf8");
const monitorSource = readFileSync(path.join(__dirname, "../src/carputer_stock/web/assets/monitor.js"), "utf8");
const { ChartView, chartTradeHit, drawTradeMarkers, hitTestChartX } = vm.runInNewContext(
    source + "\n({ ChartView, chartTradeHit, drawTradeMarkers, hitTestChartX });",
    {
        document: { documentElement: { dataset: { webTheme: "terminal" } } },
        getComputedStyle: () => ({ getPropertyValue: () => "#ffffff" }),
    },
);

function makeKline() {
    const canvas = new EventTarget();
    canvas.classList = { contains: () => false };
    canvas.getBoundingClientRect = () => ({ left: 0, top: 0 });
    const view = new ChartView(canvas, () => {
        const count = view.visibleBars ?? 52;
        view.meta = {
            mode: "kline", count, visibleCount: count, totalBars: 160, panOffset: view.panOffset,
            maxPan: 160 - count, step: 4, layout: { w: 320, h: 170, padLeft: 0, plotW: 280 },
        };
    });
    view.redraw();
    return view;
}

test("K 线按钮只改变目标视图，按可见根数平移，复位后重新采用默认窗口", () => {
    const first = makeKline();
    const second = makeKline();
    first.apply("zoomIn");
    first.apply("earlier");
    assert.equal(first.visibleBars, 39);
    assert.equal(first.panOffset, 10);
    assert.equal(second.visibleBars, null);
    assert.equal(second.panOffset, 0);
    first.apply("later");
    assert.equal(first.panOffset, 0);
    first.apply("zoomOut");
    assert.equal(first.visibleBars, 53);
    first.apply("reset");
    assert.equal(first.visibleBars, null);
});

test("每个画布独立跟踪本画布的触点，抬起或取消后清除十字光标", () => {
    const first = makeKline();
    const second = makeKline();
    const point = { clientX: 40, clientY: 20 };
    const other = { clientX: 100, clientY: 50 };
    function touch(view, type, own, all) {
        const event = new Event(type, { cancelable: true });
        Object.assign(event, { targetTouches: own, touches: all });
        view.canvas.dispatchEvent(event);
        return event;
    }
    touch(first, "touchstart", [point], [point]);
    touch(second, "touchstart", [other], [point, other]);
    assert.equal(first.hover.idx, 10);
    assert.equal(second.hover.idx, 25);
    assert.ok(touch(first, "touchmove", [other], [other, point]).defaultPrevented);
    touch(first, "touchend", [], [other]);
    assert.equal(first.hover, null);
    assert.equal(second.hover.idx, 25);
    touch(second, "touchcancel", [], []);
    assert.equal(second.hover, null);
});

test("重合的买卖点能看到各组明细，重复的命中框只列一次", () => {
    const hitAt = vm.runInNewContext(source + "\ntradeHitAt;");
    const buy = { side: "BUY" };
    const sell = { side: "SELL" };
    const hit = { x: 40, y: 22, width: 12, height: 10, groups: [buy] };
    const second = { ...hit, groups: [sell, buy] };
    const found = hitAt([hit, second], { relX: 40, relY: 22 });
    assert.deepEqual(Array.from(found.groups), [buy, sell]);
    assert.equal(hitAt([hit], { relX: 20, relY: 22 }), null);
});

function makeIntraday(loadDailyChart, options = {}, canvasWidth = 640) {
    const canvas = new EventTarget();
    canvas.isConnected = true;
    const classes = new Set();
    canvas.classList = {
        contains: name => classes.has(name),
        toggle: (name, active) => active ? classes.add(name) : classes.delete(name),
        add: name => classes.add(name),
        remove: name => classes.delete(name),
    };
    canvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: canvasWidth, height: 260 });
    canvas.setPointerCapture = () => {};
    const noOp = () => {};
    const context = {
        setTransform: noOp, clearRect: noOp, fillRect: noOp, beginPath: noOp, closePath: noOp,
        rect: noOp, clip: noOp, save: noOp, restore: noOp, arc: noOp, fillText: noOp,
        setLineDash: noOp, moveTo: noOp, lineTo: noOp, stroke: noOp, fill: noOp,
        createLinearGradient: () => ({ addColorStop: noOp }),
        measureText: text => ({ width: text.length * 6 }),
    };
    canvas.getContext = () => context;

    const data = {
        symbol: "sh600000",
        period: "intraday",
        trading_date: "2026-12-04",
        prev_close: "10.00",
        intraday_points: ["09:30", "10:30", "11:30", "14:00", "15:00"].map((minute, index) => ({
            minute,
            price: 10 + index / 10,
            volume: 100,
        })),
    };
    const view = new ChartView(canvas, () => {
        view.draw(data, { privacyMode: true, isPixelTheme: true, ...options });
    }, loadDailyChart);
    view.redraw();
    return { view, data, context };
}

function sendChartEvent(view, type, fields) {
    const event = new Event(type, { cancelable: true });
    Object.assign(event, fields);
    view.canvas.dispatchEvent(event);
}

function dragChart(view, dx = 140, dy = 0, startX = 100) {
    const pointer = { pointerType: "mouse", button: 0, pointerId: 1, clientY: 100 };
    sendChartEvent(view, "pointerdown", { ...pointer, clientX: startX });
    sendChartEvent(view, "pointermove", { ...pointer, clientX: startX + dx, clientY: 100 + dy });
    sendChartEvent(view, "pointerup", { ...pointer, clientX: startX + dx, clientY: 100 + dy });
}

function sampledDailyBars() {
    const historyLength = 100;
    const dates = Array.from({ length: historyLength }, (_, index) => {
        return new Date(Date.UTC(2026, 11, 4 - historyLength + index));
    });
    dates.push(new Date("2026-12-04"), new Date("2026-12-07"));
    return dates.map(date => ({
        bar_time: date.toISOString().slice(0, 10), open: 10, high: 10.1, low: 9.7, close: 9.8, volume: 10000,
    }));
}

test("买卖标签用细虚线连接锚点，边缘处让开锚点并限制在价格区", () => {
    const segments = [];
    const clips = [];
    const fillRects = [];
    const dashes = [];
    let startPoint;
    const context = {
        save() {},
        restore() {},
        beginPath() {},
        setLineDash(dash) {
            dashes.push(Array.from(dash));
        },
        clip() {},
        fillText() {},
        measureText: text => ({ width: text.length * 6 }),
        rect: (...rect) => {
            clips.push(rect);
        },
        moveTo: (...point) => {
            startPoint = point;
        },
        lineTo: (...point) => {
            segments.push([startPoint, point]);
        },
        stroke() {},
        fillRect: (...rect) => {
            fillRects.push(rect);
        },
    };
    const layout = { padLeft: 8, plotW: 120, mainTop: 20, mainH: 100, mainBottom: 120 };
    const day = "2026-12-04";
    const buy = { side: "BUY", anchor: "09:30", fills: [{ day }] };
    const sell = { side: "SELL", anchor: "10:30", fills: [{ day }] };
    const sameTimeBuy = { ...sell, side: "BUY" };
    const closeBuy = { ...buy, anchor: "15:00" };
    const abovePlot = { ...buy, anchor: "10:00" };
    const belowPlot = { ...sell, anchor: "11:00" };
    const summary = { side: "BUY", anchor: "", fills: [{ day }] };
    const coordinates = new Map([
        [buy, { x: 8, labelBaseY: 117, anchorY: 117, spacing: 24 }],
        [sell, { x: 65, labelBaseY: 42, anchorY: 22, spacing: 24 }],
        [sameTimeBuy, { x: 65, labelBaseY: 22, anchorY: 22, spacing: 24 }],
        [closeBuy, { x: 128, labelBaseY: 120, anchorY: 120, spacing: 24 }],
        [abovePlot, { x: 45, labelBaseY: 95, anchorY: 15, spacing: 24 }],
        [belowPlot, { x: 85, labelBaseY: 95, anchorY: 125, spacing: 24 }],
    ]);
    const meta = {
        mode: "intraday",
        hasIntradayRegion: true,
        hasHistoryRegion: true,
        junctionX: layout.padLeft,
        layout,
        tradeHits: drawTradeMarkers(
            context, { trade_markers: [buy, sell, sameTimeBuy, closeBuy, abovePlot, belowPlot, summary] },
            layout, {}, group => coordinates.get(group), new Set([day]),
        ),
    };
    const [buyHit, sellHit, sameTimeBuyHit, closeHit, aboveHit, belowHit, summaryHit] = meta.tradeHits;
    assert.deepEqual(segments, [
        [[8.5, 117.5], [15.5, 105.5]],
        [[65.5, 22.5], [65.5, 34.5]],
        [[65.5, 22.5], [81.5, 34.5]],
        [[128.5, 120.5], [121.5, 108.5]],
    ]);
    assert.deepEqual(dashes, [[3, 3], [3, 3], [3, 3], [3, 3]]);
    assert.equal(context.lineWidth, 1);
    assert.deepEqual(clips, [[8, 20, 120, 100]]);
    assert.ok(fillRects.some(rect => rect.join() === "7,116,2,2"));
    assert.equal(chartTradeHit(meta, { relX: 8, relY: 117 }).groups[0], buy);
    assert.equal(chartTradeHit(meta, { relX: buyHit.x, relY: buyHit.y }).groups[0], buy);
    assert.equal(chartTradeHit(meta, { relX: 65, relY: 22 }).groups[0], sell);
    assert.equal(chartTradeHit(meta, { relX: sellHit.x, relY: sellHit.y }).groups[0], sell);
    assert.equal(chartTradeHit(meta, { relX: sameTimeBuyHit.x, relY: sameTimeBuyHit.y }).groups[0], sameTimeBuy);
    assert.equal(
        chartTradeHit(meta, { relX: closeHit.anchorPoint.x, relY: closeHit.anchorPoint.y }).groups[0],
        closeBuy,
    );
    assert.equal(chartTradeHit(meta, { relX: 7.5, relY: 117 }), null);
    assert.equal(chartTradeHit(meta, { relX: 130, relY: 120 }), null);
    assert.equal(chartTradeHit(meta, { relX: 128, relY: 122 }), null);
    assert.equal(aboveHit.anchorPoint, undefined);
    assert.equal(belowHit.anchorPoint, undefined);
    assert.equal(chartTradeHit(meta, { relX: belowHit.x, relY: belowHit.y }).groups[0], belowPlot);
    assert.equal(summaryHit.anchorPoint, undefined);
    assert.equal(chartTradeHit(meta, { relX: summaryHit.x, relY: summaryHit.y }).groups[0], summary);
});

test("分时引线连到报价曲线，日 K 引线连到对应蜡烛", () => {
    const { view, data } = makeIntraday(undefined, { privacyMode: false });
    data.intraday_points.pop();
    data.intraday_points.splice(3, 0, { minute: "13:00", price: 10.25 });
    const group = { side: "SELL", anchor: "10:00", average_price: 10.2, fills: [{ day: data.trading_date }] };
    const withoutQuote = { ...group, anchor: "14:30" };
    data.trade_markers = [group, { ...group, anchor: "10:30" }, { ...group, anchor: "13:00" }, withoutQuote];
    view.redraw();
    const intraday = view.meta;
    const priceY = price => intraday.layout.mainTop +
        (intraday.yMax - price) / (intraday.yMax - intraday.yMin) * intraday.layout.mainH;
    const [interpolatedHit, exactHit, afternoonHit, withoutQuoteHit] = intraday.tradeHits;
    assert.ok(Math.abs(interpolatedHit.anchorPoint.y - priceY(10.05)) < 1e-8);
    assert.ok(Math.abs(exactHit.anchorPoint.y - priceY(10.1)) < 1e-8);
    assert.ok(Math.abs(afternoonHit.anchorPoint.y - priceY(10.25)) < 1e-8);
    assert.ok(interpolatedHit.y + interpolatedHit.height / 2 < priceY(group.average_price));
    assert.equal(withoutQuoteHit.anchorPoint, undefined);

    const daily = {
        ...data, period: "1D", bars: sampledDailyBars(),
        trade_markers: [{ ...group, side: "BUY", anchor: data.trading_date }, { ...group, anchor: data.trading_date }],
    };
    const meta = view.draw(daily, { isPixelTheme: true });
    const [buy, sell] = meta.tradeHits;
    assert.equal(buy.anchorPoint.x, sell.anchorPoint.x);
    const expectedLow = meta.layout.mainTop + (meta.yMax - 9.7) / (meta.yMax - meta.yMin) * meta.layout.mainH;
    const expectedHigh = meta.layout.mainTop + (meta.yMax - 10.1) / (meta.yMax - meta.yMin) * meta.layout.mainH;
    assert.ok(Math.abs(buy.anchorPoint.y - expectedLow) < 1e-8);
    assert.ok(Math.abs(sell.anchorPoint.y - expectedHigh) < 1e-8);
});

test("买卖标签随大图、分时横纵缩放和日 K 缩放适度放大", () => {
    const { view, data } = makeIntraday(undefined, { privacyMode: false });
    const group = { side: "BUY", anchor: "09:30", average_price: 10, fills: [{ day: data.trading_date }] };
    data.trade_markers = [group];
    const options = { isPixelTheme: true };
    const [normal] = view.draw(data, options).tradeHits;
    view.canvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: 950, height: 620 });
    const [large] = view.draw(data, options).tradeHits;
    assert.ok(large.width > normal.width && large.height > normal.height);

    view.selectSeries(true);
    const [verticalZoom] = view.draw(data, { ...options, yZoom: 4 }).tradeHits;
    assert.ok(verticalZoom.width > large.width && verticalZoom.height > large.height);
    assert.ok(verticalZoom.height < normal.height * 2);

    view.selectSeries(true);
    view.draw(data, options);
    zoomChart(view, -100, 15, view.meta.layout.padLeft);
    const [horizontalZoom] = view.meta.tradeHits;
    assert.ok(horizontalZoom.width > large.width && horizontalZoom.height > large.height);

    const daily = {
        ...data, period: "1D", bars: sampledDailyBars(),
        trade_markers: [{ ...group, anchor: data.trading_date }],
    };
    const [defaultDaily] = view.draw(daily, options).tradeHits;
    view.visibleBars = 22;
    const [zoomedDaily] = view.draw(daily, options).tradeHits;
    assert.ok(zoomedDaily.width > defaultDaily.width && zoomedDaily.height > defaultDaily.height);
    assert.ok(zoomedDaily.height < normal.height * 2);
});

test("紧凑监控图缩短时始终为主图和成交量留空间，极矮时让出时间标签", () => {
    const { view, data } = makeIntraday(undefined, { compact: true });
    const fills = [{ day: data.trading_date, price: 10, quantity: 100 }];
    const dailySummary = { side: "BUY", fills };
    const intraday = {
        ...data,
        trade_markers: [{ side: "SELL", anchor: "10:30", average_price: 10, fills }, dailySummary],
    };
    const daily = {
        ...data,
        period: "day",
        bars: sampledDailyBars(),
        trade_markers: [{ side: "SELL", anchor: data.trading_date, fills }, dailySummary],
    };
    const options = { isPixelTheme: true, compact: true };

    for (const height of [16, 24, 38, 55, 76, 128]) {
        view.canvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: 320, height });
        for (const [payload, mode] of [[intraday, "intraday"], [daily, "kline"]]) {
            const result = view.draw(payload, options);
            assert.equal(result.mode, mode);
            assert.equal(result.layout.h, height);
            assert.ok(result.layout.mainH > 0);
            assert.ok(result.layout.mainBottom <= result.layout.volTop);
            assert.ok(result.layout.volH > 0);
            const showTimeScale = height >= 40;
            assert.equal(result.layout.showTimeScale, showTimeScale);
            const timePadding = showTimeScale ? 14 : 3;
            assert.ok(result.layout.volBottom + timePadding <= height);

            const anchoredMarker = result.tradeHits.find(hit => hit.groups[0].anchor);
            assert.ok(anchoredMarker.y - anchoredMarker.height / 2 >= result.layout.mainTop);
            assert.ok(anchoredMarker.y + anchoredMarker.height / 2 <= result.layout.mainBottom);
            assert.equal(result.tradeHits.some(hit => hit.groups.includes(dailySummary)), height >= 56);
        }
    }
});

test("拖入分时左侧才加载日 K，压缩间距并跳过分时所属日", async () => {
    let requestCount = 0;
    let completeRequest;
    const { view } = makeIntraday(symbol => {
        assert.equal(symbol, "sh600000");
        requestCount += 1;
        return new Promise(resolve => {
            completeRequest = resolve;
        });
    });
    assert.equal(view.meta.start, 0);
    assert.equal(view.meta.historyCount, 0);
    sendChartEvent(view, "wheel", { clientX: 280, clientY: 237, deltaY: 100, deltaX: 0, deltaMode: 0 });
    assert.ok(view.meta.span > 240);
    assert.equal(view.meta.start, 0);
    assert.equal(requestCount, 0);
    const zoomedSpan = view.meta.span;

    dragChart(view);
    dragChart(view, 0, 20, view.meta.junctionX - 12);
    assert.equal(requestCount, 1);
    assert.equal(view.meta.hasHistoryRegion, true);
    const openedRightSpan = view.meta.span;
    assert.ok(openedRightSpan < zoomedSpan);
    assert.equal(view.meta.minuteScaleSpan, zoomedSpan);
    assert.equal(view.meta.historyScaleSpan, 240);
    completeRequest({ period: "1D", symbol: "sh600000", bars: sampledDailyBars() });
    await new Promise(setImmediate);
    assert.ok(view.meta.historyCount > 1);
    assert.equal(view.meta.slots[1] - view.meta.slots[0], 3);
    assert.equal(view.meta.span, openedRightSpan);
    assert.ok(view.meta.yMin < 9.7);

    view.updateHover({ clientX: view.meta.junctionX - 1, clientY: 100 });
    assert.match(view.meta.readoutHtml, /日 K .*2026-12-03.*开10\.00/);
    view.updateHover({ clientX: view.meta.junctionX + 1, clientY: 100 });
    assert.match(view.meta.readoutHtml, /^09:30 /);

    const priorHistoryStart = view.meta.historyStart;
    dragChart(view, 1800, 0, view.meta.junctionX + 20);
    assert.ok(view.meta.historyStart < priorHistoryStart);
    assert.equal(view.meta.hasIntradayRegion, false);
    assert.equal(view.meta.minuteScaleSpan, zoomedSpan);
    assert.equal(requestCount, 1);
    view.apply("reset");
    assert.equal(view.meta.historyCount, 0);
    assert.equal(view.meta.hasHistoryRegion, false);
    assert.equal(view.meta.start, 0);
    assert.equal(view.meta.span, 240);
});

test("切换交易日后，迟到的历史数据不会进入新分时视野", async () => {
    let completeRequest;
    const { view, data } = makeIntraday(() => new Promise(resolve => {
        completeRequest = resolve;
    }));
    dragChart(view);
    data.trading_date = "2026-12-07";
    view.redraw();
    completeRequest({ period: "1D", symbol: "sh600000", bars: sampledDailyBars() });
    await new Promise(setImmediate);
    assert.equal(view.meta.historyCount, 0);
    assert.equal(view.meta.start, 0);
});

function zoomChart(view, deltaY, repeat, clientX = 280) {
    for (let index = 0; index < repeat; index += 1) {
        sendChartEvent(view, "wheel", { clientX, clientY: 237, deltaY, deltaX: 0, deltaMode: 0 });
    }
}

test("缩到窄窗仍能跨过分时空档，第一次拖动就显示历史日 K", async () => {
    let requestCount = 0;
    const { view, data } = makeIntraday(async () => {
        requestCount += 1;
        return { period: "1D", symbol: data.symbol, bars: sampledDailyBars() };
    });
    data.intraday_points.shift();
    view.redraw();
    zoomChart(view, -100, 180, 10);
    assert.equal(view.meta.minuteScaleSpan, 10);

    dragChart(view, 1100);
    assert.equal(view.meta.minuteScaleSpan, 10);
    dragChart(view, 4000);
    await new Promise(setImmediate);
    assert.equal(requestCount, 1);
    assert.ok(view.meta.historyCount > 0);
    assert.equal(view.meta.minuteScaleSpan, 10);
});

test("历史日 K 与分时各自使用价格轴，历史区的滚轮和纵向拖动不改变分时轴", async () => {
    const bars = sampledDailyBars().map(bar => ({ ...bar, open: 34, high: 42, low: 29, close: 38 }));
    for (const yScale of ["auto", "10"]) {
        const { view, data } = makeIntraday(async () => ({ period: "1D", symbol: data.symbol, bars }), { yScale });
        const initialRange = [view.meta.yMin, view.meta.yMax];
        dragChart(view);
        await new Promise(setImmediate);
        assert.ok(view.meta.historyCount > 0 && view.meta.historyCount < view.meta.slots.length);
        assert.deepEqual([view.meta.yMin, view.meta.yMax], initialRange);
        assert.ok(view.meta.historyYMin < 29 && view.meta.historyYMax > 42);

        const historyX = (view.meta.layout.padLeft + view.meta.junctionX) / 2;
        const daySpan = view.meta.minuteScaleSpan;
        const historySpan = view.meta.historySpan;
        dragChart(view, 0, 1500, historyX);
        assert.deepEqual([view.meta.yMin, view.meta.yMax], initialRange);
        sendChartEvent(view, "wheel", { clientX: historyX, clientY: 100, deltaY: -100, deltaX: 0, deltaMode: 0 });
        assert.ok(view.meta.historySpan < historySpan);
        assert.equal(view.meta.minuteScaleSpan, daySpan);
        assert.deepEqual([view.meta.yMin, view.meta.yMax], initialRange);

        sendChartEvent(view, "wheel", { clientX: 620, clientY: 100, deltaY: -100, deltaX: 0, deltaMode: 0 });
        assert.ok(view.meta.yMin > initialRange[0] && view.meta.yMax < initialRange[1]);
        assert.ok(view.meta.historyYMin < 29 && view.meta.historyYMax > 42);
        const zoomedRange = [view.meta.yMin, view.meta.yMax];

        dragChart(view, 1800, 0, historyX);
        assert.equal(view.meta.hasIntradayRegion, false);
        dragChart(view, -1800, 0, historyX);
        assert.equal(view.meta.hasIntradayRegion, true);
        assert.equal(view.meta.minuteScaleSpan, daySpan);
        assert.deepEqual([view.meta.yMin, view.meta.yMax], zoomedRange);
    }
});

test("日 K 接口返回仅含当天的陈旧结果时，提示读取失败并限制重复请求", async () => {
    let requestCount = 0;
    const { view, data } = makeIntraday(async () => {
        requestCount += 1;
        const bars = sampledDailyBars().filter(bar => bar.bar_time === data.trading_date);
        return { period: "1D", symbol: data.symbol, bars, error_message: "数据源超时" };
    });
    dragChart(view, 20);
    await new Promise(setImmediate);
    assert.match(view.meta.readoutHtml, /^历史日 K 加载失败/);
    assert.doesNotMatch(view.meta.readoutHtml, /暂无历史日 K/);
    assert.equal(view.meta.historyCount, 0);
    dragChart(view, 400);
    assert.equal(requestCount, 1);
});

test("重新打开同一分时图时，默认视野沿用已保存的纵轴偏好", () => {
    const { view } = makeIntraday(null, { yScale: "10", yZoom: 1.4 });
    dragChart(view);
    assert.equal(view.meta.hasHistoryRegion, true);
    view.selectSeries(true);
    view.redraw();
    assert.equal(view.meta.start, 0);
    assert.equal(view.meta.hasHistoryRegion, false);
    assert.equal(view.meta.yScale, "10");
    assert.equal(view.meta.yZoom, 1.4);
});

test("窄窗移向尾盘时，依据可见成交价对纵向偏移限位", () => {
    const { view, data } = makeIntraday(null);
    data.intraday_points = [{ minute: "09:30", price: 9 }, { minute: "15:00", price: 11 }];
    view.redraw();
    zoomChart(view, -100, 180, 10);
    dragChart(view, 0, -90);
    assert.ok(view.meta.priceOffset < -1.1);

    dragChart(view, -18000);
    assert.deepEqual(Array.from(view.meta.slots), [240]);
    assert.ok(view.meta.yMax > 11);
});

test("分时图纵向拖到上下两端时停在边界，继续拖动也不会回到中间", () => {
    const { view } = makeIntraday(null);
    const defaultTop = view.meta.yMax;
    const defaultBottom = view.meta.yMin;

    dragChart(view, 0, -1500);
    const upperOffset = view.meta.priceOffset;
    assert.ok(upperOffset < 0);
    assert.ok(view.meta.yMax > 10 && view.meta.yMax < defaultTop);
    dragChart(view, 0, -3000);
    assert.equal(view.meta.priceOffset, upperOffset);

    dragChart(view, 0, 1500);
    const lowerOffset = view.meta.priceOffset;
    assert.ok(lowerOffset > 0);
    assert.ok(view.meta.yMin > defaultBottom && view.meta.yMin < 10.4);
    dragChart(view, 0, 3000);
    assert.equal(view.meta.priceOffset, lowerOffset);
});

test("历史侧纯横向往返只临时限位分时价格轴，回程恢复原来的纵向位置", async () => {
    const { view, data } = makeIntraday(async () => ({
        period: "1D", symbol: data.symbol, bars: sampledDailyBars(),
    }));
    data.intraday_points = [
        { minute: "09:30", price: 10 },
        { minute: "10:00", price: 10 },
        { minute: "11:30", price: 20 },
        { minute: "15:00", price: 20 },
    ];
    view.redraw();
    dragChart(view, 55);
    await new Promise(setImmediate);
    const junction = view.meta.junctionX;
    dragChart(view, 0, 1500, junction + 80);
    const preferredOffset = view.meta.priceOffset;
    assert.ok(preferredOffset > 10);

    const startX = junction - 15;
    const endX = startX + view.meta.layout.plotW * 0.5;
    const pointer = { pointerType: "mouse", button: 0, pointerId: 1, clientY: 100 };
    sendChartEvent(view, "pointerdown", { ...pointer, clientX: startX });
    sendChartEvent(view, "pointermove", { ...pointer, clientX: endX });
    assert.ok(view.meta.priceOffset < preferredOffset);
    sendChartEvent(view, "pointermove", { ...pointer, clientX: startX });
    sendChartEvent(view, "pointerup", { ...pointer, clientX: startX });
    assert.ok(Math.abs(view.meta.junctionX - junction) < 1e-8);
    assert.equal(view.meta.priceOffset, preferredOffset);
});

test("拼接区的命中按分界归属，窄分时区的成交标记不能跨入历史区", async () => {
    const { view, data, context } = makeIntraday(async () => ({
        period: "1D", symbol: data.symbol, bars: sampledDailyBars(),
    }), { privacyMode: false }, 100);
    const fill = { day: data.trading_date, time: "09:30:00", quantity: 100, price: "10.00" };
    const buy = { anchor: "09:30", side: "BUY", quantity: 100, average_price: "10.00", fills: [fill] };
    data.trade_markers = [buy, { ...buy, anchor: "" }];
    view.redraw();
    const plotWidth = view.meta.layout.plotW;

    const mouseX = view.meta.layout.padLeft + 7;
    dragChart(view, plotWidth - 2, 0, mouseX);
    assert.equal(view.meta.historyCount, 0);
    assert.equal(hitTestChartX(view.canvas, view.meta, view.meta.junctionX - 1), -1);
    await new Promise(setImmediate);
    assert.ok(view.meta.historyCount > 0);
    assert.ok(view.meta.tradeHits.every(hit => hit.width <= view.meta.liveWidth));

    view.apply("reset");
    dragChart(view, plotWidth - 18, 0, mouseX);
    assert.equal(view.meta.tradeHits.length, 1);
    const [hit] = view.meta.tradeHits;
    assert.equal(hit.groups[0].anchor, "09:30");
    assert.ok(chartTradeHit(view.meta, { relX: hit.x, relY: hit.y }));
    assert.equal(chartTradeHit(view.meta, { relX: view.meta.junctionX - 0.5, relY: hit.y }), null);

    buy.average_price = "30.00";
    view.apply("reset");
    const labels = [];
    context.fillText = text => labels.push(text);
    dragChart(view, plotWidth - 6, 0, mouseX);
    assert.equal(view.meta.tradeHits.length, 1);
    assert.ok(view.meta.tradeHits[0].width < context.measureText("B↑").width);
    assert.ok(!labels.includes("B↑"));
});

test("拼接后各自缩放，任意一侧拖动时两侧数据与开盘分界平移相同距离", async () => {
    const { view, data } = makeIntraday(async () => ({
        period: "1D", symbol: data.symbol, bars: sampledDailyBars(),
    }));
    dragChart(view, 220);
    await new Promise(setImmediate);
    const junction = view.meta.junctionX;
    const historyX = junction - 12;
    const intradayX = junction + 12;
    const minuteScale = view.meta.minuteScaleSpan;
    const historyScale = view.meta.historyScaleSpan;
    const minutePositions = Array.from(view.meta.xs.slice(view.meta.historyCount));

    zoomChart(view, -100, 6, historyX);
    assert.ok(view.meta.historyScaleSpan < historyScale);
    assert.equal(view.meta.minuteScaleSpan, minuteScale);
    assert.deepEqual(Array.from(view.meta.xs.slice(view.meta.historyCount)), minutePositions);
    const zoomedHistoryScale = view.meta.historyScaleSpan;
    const historyPositions = Array.from(view.meta.xs.slice(0, view.meta.historyCount));

    zoomChart(view, 100, 4, intradayX);
    assert.ok(view.meta.minuteScaleSpan > minuteScale);
    assert.equal(view.meta.historyScaleSpan, zoomedHistoryScale);
    assert.deepEqual(Array.from(view.meta.xs.slice(0, view.meta.historyCount)), historyPositions);
    assert.equal(view.meta.junctionX, junction);

    const zoomedMinuteScale = view.meta.minuteScaleSpan;
    const anchorSlots = [-1.5, 0];
    const getAnchorPositions = () => anchorSlots.map(slot => view.meta.xs[view.meta.slots.indexOf(slot)]);
    const initialPositions = getAnchorPositions();
    dragChart(view, 64, 0, intradayX);
    assert.ok(Math.abs(view.meta.junctionX - junction - 64) < 1e-8);
    for (const [index, anchorX] of getAnchorPositions().entries()) {
        assert.ok(Math.abs(anchorX - initialPositions[index] - 64) < 1e-8);
    }
    dragChart(view, -64, 0, view.meta.junctionX - 12);
    assert.ok(Math.abs(view.meta.junctionX - junction) < 1e-8);
    for (const [index, anchorX] of getAnchorPositions().entries()) {
        assert.ok(Math.abs(anchorX - initialPositions[index]) < 1e-8);
    }
    assert.equal(view.meta.minuteScaleSpan, zoomedMinuteScale);
    assert.equal(view.meta.historyScaleSpan, zoomedHistoryScale);
});

test("从分时侧一次拖到纯历史再原路拖回，保留两侧的缩放比例", async () => {
    const { view, data } = makeIntraday(async () => ({
        period: "1D", symbol: data.symbol, bars: sampledDailyBars(),
    }));
    dragChart(view, 220);
    await new Promise(setImmediate);
    const startX = view.meta.junctionX + 20;
    zoomChart(view, -100, 30, startX - 40);
    const minuteScale = view.meta.minuteScaleSpan;
    const historyScale = view.meta.historyScaleSpan;
    const junction = view.meta.junctionX;
    const pointer = { pointerType: "mouse", button: 0, pointerId: 1, clientY: 100 };
    const movePointer = clientX => {
        sendChartEvent(view, "pointermove", { ...pointer, clientX });
    };

    sendChartEvent(view, "pointerdown", { ...pointer, clientX: startX });
    movePointer(startX + 200);
    assert.ok(view.meta.junctionX > junction);
    movePointer(startX + 700);
    assert.equal(view.meta.hasIntradayRegion, false);
    const firstOnlyHistory = view.meta.historyStart;
    movePointer(startX + 950);
    assert.ok(view.meta.historyStart < firstOnlyHistory);
    movePointer(startX);
    sendChartEvent(view, "pointerup", { ...pointer, clientX: startX });
    assert.equal(view.meta.hasIntradayRegion, true);
    assert.ok(Math.abs(view.meta.junctionX - junction) < 1e-8);
    assert.equal(view.meta.minuteScaleSpan, minuteScale);
    assert.equal(view.meta.historyScaleSpan, historyScale);

    sendChartEvent(view, "pointerdown", { ...pointer, clientX: startX });
    movePointer(startX - (junction - view.meta.layout.padLeft) - 45);
    assert.equal(view.meta.hasHistoryRegion, false);
    assert.ok(view.meta.start > 0);
    movePointer(startX);
    sendChartEvent(view, "pointerup", { ...pointer, clientX: startX });
    assert.ok(Math.abs(view.meta.junctionX - junction) < 1e-8);
});

test("拖出历史后在同一次拖动中退回，迟到的日 K 不会重新打开左区", async () => {
    let completeRequest;
    const { view, data } = makeIntraday(() => new Promise(resolve => {
        completeRequest = resolve;
    }));
    const pointer = { pointerType: "mouse", button: 0, pointerId: 1, clientY: 100 };
    sendChartEvent(view, "pointerdown", { ...pointer, clientX: 100 });
    sendChartEvent(view, "pointermove", { ...pointer, clientX: 240 });
    assert.equal(view.meta.hasHistoryRegion, true);
    sendChartEvent(view, "pointermove", { ...pointer, clientX: 100 });
    sendChartEvent(view, "pointerup", { ...pointer, clientX: 100 });
    assert.equal(view.meta.hasHistoryRegion, false);
    completeRequest({ period: "1D", symbol: data.symbol, bars: sampledDailyBars() });
    await new Promise(setImmediate);
    assert.equal(view.meta.hasHistoryRegion, false);
    assert.equal(view.meta.span, 240);
});

test("历史加载期间可继续平移整条时间轴，返回后保留当前位置及缩放", async () => {
    let completeRequest;
    const { view, data } = makeIntraday(() => new Promise(resolve => {
        completeRequest = resolve;
    }));
    dragChart(view, 180);
    const junction = view.meta.junctionX;
    const initialHistoryStart = view.meta.historyStart;
    dragChart(view, 75, 0, junction - 12);
    assert.ok(view.meta.historyStart < initialHistoryStart);
    zoomChart(view, -100, 5, junction + 30);
    dragChart(view, -65, 0, junction + 30);
    const targetHistoryStart = view.meta.historyStart;
    const minuteWindow = [view.meta.start, view.meta.span];

    completeRequest({ period: "1D", symbol: data.symbol, bars: sampledDailyBars() });
    await new Promise(setImmediate);
    assert.ok(view.meta.historyCount > 0);
    assert.equal(view.meta.historyStart, targetHistoryStart);
    assert.deepEqual([view.meta.start, view.meta.span], minuteWindow);
});

test("历史返回后限位，同一手势反向时不会积累超出边界的位移", async () => {
    let completeRequest;
    const { view, data } = makeIntraday(() => new Promise(resolve => {
        completeRequest = resolve;
    }));
    const plotWidth = view.meta.layout.plotW;
    const startX = 100;
    const pastLimit = startX + plotWidth * 3;
    const pointer = { pointerType: "mouse", button: 0, pointerId: 1, clientY: 100 };
    sendChartEvent(view, "pointerdown", { ...pointer, clientX: startX });
    sendChartEvent(view, "pointermove", { ...pointer, clientX: pastLimit });
    assert.equal(view.meta.hasIntradayRegion, false);

    const bars = sampledDailyBars().filter(bar => bar.bar_time < data.trading_date).slice(-4);
    completeRequest({ period: "1D", symbol: data.symbol, bars });
    await new Promise(setImmediate);
    assert.equal(view.meta.historyStart, -12);
    assert.equal(view.meta.historyCount, 4);
    assert.equal(view.meta.hasIntradayRegion, true);

    const farther = pastLimit + 100;
    sendChartEvent(view, "pointermove", { ...pointer, clientX: farther });
    assert.equal(view.meta.historyStart, -12);
    sendChartEvent(view, "pointermove", { ...pointer, clientX: farther - 10 });
    assert.ok(view.meta.historyStart > -12);
    sendChartEvent(view, "pointerup", { ...pointer, clientX: farther - 10 });

    dragChart(view, 200, 0, view.meta.junctionX + 100);
    assert.equal(view.meta.historyStart, -12);
    const minutePositions = Array.from(view.meta.xs.slice(view.meta.historyCount));
    const junction = view.meta.junctionX;
    const historyScale = view.meta.historyScaleSpan;
    zoomChart(view, 100, 5, junction - 8);
    assert.equal(view.meta.historyScaleSpan, historyScale);
    assert.equal(view.meta.junctionX, junction);
    assert.deepEqual(Array.from(view.meta.xs.slice(view.meta.historyCount)), minutePositions);
    dragChart(view, -75, 0, view.meta.junctionX - 8);
    assert.equal(view.meta.hasHistoryRegion, false);
    assert.ok(view.meta.start > 0);
});

test("纵向拖动的小幅横向抖动不会开窗，按住拖动时滚轮不会改动拖动基准", async () => {
    const { view, data } = makeIntraday(async () => ({
        period: "1D", symbol: data.symbol, bars: sampledDailyBars(),
    }));
    dragChart(view, 2, 100);
    assert.equal(view.meta.hasHistoryRegion, false);
    assert.ok(view.meta.priceOffset > 0);
    const pointer = { pointerType: "mouse", button: 0, pointerId: 1, clientY: 100 };
    sendChartEvent(view, "pointerdown", { ...pointer, clientX: 100 });
    for (const clientX of [104, 108, 111]) {
        sendChartEvent(view, "pointermove", { ...pointer, clientX });
        assert.equal(view.meta.hasHistoryRegion, false);
    }
    sendChartEvent(view, "pointermove", { ...pointer, clientX: 113 });
    assert.ok(Math.abs(view.meta.historyWidth - 1) < 1e-8);
    sendChartEvent(view, "pointermove", { ...pointer, clientX: 100 });
    sendChartEvent(view, "pointerup", { ...pointer, clientX: 100 });
    assert.equal(view.meta.hasHistoryRegion, false);
    assert.equal(view.meta.start, 0);

    dragChart(view, 150);
    await new Promise(setImmediate);
    const historyScale = view.meta.historyScaleSpan;
    const mouseX = view.meta.junctionX - 20;
    sendChartEvent(view, "pointerdown", { ...pointer, clientX: mouseX });
    zoomChart(view, 100, 8, mouseX);
    assert.equal(view.meta.historyScaleSpan, historyScale);
    sendChartEvent(view, "pointermove", { ...pointer, clientX: mouseX - 80 });
    sendChartEvent(view, "pointerup", { ...pointer, clientX: mouseX - 80 });
    assert.ok(view.meta.historyStart + view.meta.historySpan <= 0);
    zoomChart(view, 100, 8, view.meta.junctionX - 8);
    assert.ok(view.meta.historyScaleSpan > historyScale);
});

test("窄分时窗的时间标签留在分界右侧并且互不重叠", () => {
    const { view, context } = makeIntraday(null, {}, 320);
    dragChart(view, view.meta.layout.plotW - 45);
    zoomChart(view, 100, 35, view.meta.junctionX + 12);
    const labels = [];
    context.fillText = (text, x) => {
        if (/^\d{2}:\d{2}/.test(text)) {
            labels.push({ x, width: context.measureText(text).width });
        }
    };
    view.redraw();
    const plotRight = view.meta.junctionX + view.meta.liveWidth;
    assert.ok(labels.length > 0);
    let previousRight = view.meta.junctionX;
    for (const label of labels) {
        assert.ok(label.x >= previousRight);
        assert.ok(label.x + label.width <= plotRight);
        previousRight = label.x + label.width;
    }
});

test("行情轮询不重建未改变的分组下拉选项，分组更新时保留有效选择", () => {
    const createSelect = () => ({
        options: [],
        selectedValue: "",
        valueWrites: 0,
        get value() {
            return this.selectedValue;
        },
        set value(value) {
            this.selectedValue = value;
            this.valueWrites += 1;
        },
        replaceChildren(...options) {
            this.options = options;
            this.selectedValue = options[0]?.value ?? "";
        },
    });
    const groupSelect = createSelect();
    const importSelect = createSelect();
    const selects = { monWatchlistGroup: groupSelect, monImportGroupSelect: importSelect };
    const groups = [
        { group_id: "first", name: "自选一", items: ["sh600000"] },
        { group_id: "second", name: "自选二", items: [] },
    ];
    const context = {
        document: { getElementById: id => selects[id] },
        Option: class {
            constructor(label, value) {
                this.textContent = label;
                this.value = value;
            }
        },
        latestSnapshot: { watchlist_groups: groups },
    };
    const { populateMonitorGroupSelects, monitorState } = vm.runInNewContext(
        monitorSource + "\n({ populateMonitorGroupSelects, monitorState });", context,
    );
    monitorState.config.presets = [{ watchlist_group_id: "second" }];
    populateMonitorGroupSelects();
    assert.equal(groupSelect.value, "second");
    importSelect.value = "second";
    const previousGroupOptions = groupSelect.options;
    const previousImportOptions = importSelect.options;
    const previousValueWrites = [groupSelect.valueWrites, importSelect.valueWrites];

    context.latestSnapshot = { watchlist_groups: groups.map(group => ({ ...group })) };
    populateMonitorGroupSelects();
    assert.equal(groupSelect.options, previousGroupOptions);
    assert.equal(importSelect.options, previousImportOptions);
    assert.equal(importSelect.value, "second");
    assert.deepEqual([groupSelect.valueWrites, importSelect.valueWrites], previousValueWrites);

    context.latestSnapshot.watchlist_groups[1].items = ["sh600519"];
    populateMonitorGroupSelects();
    assert.equal(groupSelect.options[1].textContent, "自选二 (1)");
    assert.equal(groupSelect.value, "second");
    assert.equal(importSelect.value, "second");

    context.latestSnapshot.watchlist_groups.pop();
    populateMonitorGroupSelects();
    assert.equal(groupSelect.value, "first");
    assert.equal(importSelect.value, "first");
});

test("监控墙排序保留来源变化和单格配置，自动来源的排序先于布局裁剪", () => {
    const symbols = ["sh600000", "sh600001", "sh600002", "sh600003"];
    const tiles = symbols.map((symbol, index) => ({ symbol, period: "1D", note: String(index) }));
    const context = {
        latestSnapshot: { positions: tiles, watchlist_groups: [{ group_id: "watch", items: tiles }] },
        posSort: {},
        sortItems: items => items.slice(),
    };
    const { resolveMonitorTileSpecs, movedMonitorTiles, monitorState } = vm.runInNewContext(
        monitorSource + "\n({ resolveMonitorTileSpecs, movedMonitorTiles, monitorState });", context,
    );
    const preset = { preset_id: "test", rows: 1, cols: 2, tile_order: ["sh600003", "sh600004", "sh600001"] };
    monitorState.tileLocalPeriods.set("test:sh600003", "1D");
    for (const sourceMode of ["positions", "watchlist_group"]) {
        const config = { ...preset, source_mode: sourceMode, watchlist_group_id: "watch" };
        const specs = resolveMonitorTileSpecs(config);
        assert.deepEqual(Array.from(specs, tile => tile.symbol), ["sh600003", "sh600001"]);
        assert.equal(specs[0].period, "1D");
    }

    const moved = movedMonitorTiles(tiles, "sh600000", "sh600002");
    assert.deepEqual(Array.from(moved, tile => tile.symbol), ["sh600001", "sh600002", "sh600000", "sh600003"]);
    assert.equal(moved[2], tiles[0]);
    assert.equal(movedMonitorTiles(tiles, "sh600010", "sh600001"), null);
});

test("连续排序按操作顺序提交，最新排序失败时回到已确认状态", async () => {
    const requests = [];
    const context = {
        latestSnapshot: null,
        activeWorkspace: "dashboard",
        document: { getElementById: () => null, querySelectorAll: () => [] },
        authHeaders: () => ({}),
        applyWebThemeDom: () => {},
        fetch: (url, request) => new Promise(resolve => {
            requests.push({ body: JSON.parse(request.body), resolve });
        }),
    };
    const { monitorState, persistMonitorConfig } = vm.runInNewContext(
        monitorSource + "\n({ monitorState, persistMonitorConfig });", context,
    );
    const config = { active_preset_id: "test", web_theme: "terminal" };
    const first = [{ preset_id: "test", tile_order: ["sh600000", "sh600001"] }];
    const later = [{ preset_id: "test", tile_order: ["sh600001", "sh600000"] }];
    monitorState.config = { ...config, presets: later };
    const firstPatch = { preset_reorder: first[0] };
    const laterPatch = { preset_reorder: later[0] };
    const firstSave = persistMonitorConfig(firstPatch, "");
    const laterSave = persistMonitorConfig(laterPatch, "");
    await new Promise(setImmediate);
    assert.equal(requests.length, 1);
    assert.deepEqual(requests[0].body, firstPatch);

    requests[0].resolve({ ok: true, json: async () => ({ ok: true, monitor_config: { ...config, presets: first } }) });
    assert.equal(await firstSave, true);
    assert.equal(monitorState.config.presets, later);
    await new Promise(setImmediate);
    assert.deepEqual(requests[1].body, laterPatch);
    requests[1].resolve({ ok: false, json: async () => ({ ok: false, message: "PIN 无效" }) });
    assert.equal(await laterSave, false);
    assert.equal(monitorState.config.presets, first);
});

test("紧接着保存主题也会回退并提示失败的排序，启动读配置不会被写入吞掉", async () => {
    const requests = [];
    const statusClasses = new Set();
    const status = {
        textContent: "",
        classList: {
            toggle: (name, enabled) => {
                if (enabled) {
                    statusClasses.add(name);
                } else {
                    statusClasses.delete(name);
                }
            },
        },
    };
    const statusTimers = new Map();
    let nextTimerId = 0;
    const context = {
        latestSnapshot: null,
        activeWorkspace: "dashboard",
        document: {
            getElementById: id => id === "monStatusMsg" ? status : null,
            querySelectorAll: () => [],
        },
        authHeaders: () => ({}),
        applyWebThemeDom: () => {},
        setTimeout: (callback, duration) => {
            const timerId = ++nextTimerId;
            statusTimers.set(timerId, { callback, duration });
            return timerId;
        },
        clearTimeout: timerId => {
            statusTimers.delete(timerId);
        },
        fetch: (url, request) => new Promise(resolve => {
            requests.push({ request, resolve });
        }),
    };
    const { monitorState, persistMonitorConfig, loadMonitorConfig, reorderMonitorTiles } = vm.runInNewContext(
        monitorSource + "\n({ monitorState, persistMonitorConfig, loadMonitorConfig, reorderMonitorTiles });", context,
    );
    const presets = [{ preset_id: "test", tile_order: ["sh600000", "sh600001"] }];
    const initial = { active_preset_id: "test", web_theme: "terminal", presets };
    const read = loadMonitorConfig();
    const firstTheme = persistMonitorConfig({ web_theme: "pixel" }, "主题保存成功");
    await new Promise(setImmediate);
    assert.equal(requests.length, 1);
    assert.equal(requests[0].request, undefined);
    requests[0].resolve({ ok: true, json: async () => ({ ok: true, monitor_config: initial }) });
    assert.equal(await read, true);
    await new Promise(setImmediate);
    requests[1].resolve({ ok: false, json: async () => ({ ok: false, message: "PIN 无效" }) });
    assert.equal(await firstTheme, false);
    assert.equal(monitorState.config.presets, presets);
    assert.equal(status.textContent, "PIN 无效");
    assert.equal(statusClasses.has("is-error"), true);
    const [firstErrorTimer] = statusTimers.keys();

    const tentative = [{ preset_id: "test", tile_order: ["sh600001", "sh600000"] }];
    monitorState.config.presets = tentative;
    const reorder = persistMonitorConfig({ preset_reorder: tentative[0] }, "排序保存成功");
    const theme = persistMonitorConfig({ web_theme: "pixel" }, "主题保存成功");
    await new Promise(setImmediate);
    requests[2].resolve({ ok: false, json: async () => ({ ok: false, message: "PIN 无效" }) });
    assert.equal(await reorder, false);
    await new Promise(setImmediate);
    requests[3].resolve({ ok: true, json: async () => ({
        ok: true, monitor_config: { ...initial, web_theme: "pixel" },
    }) });
    assert.equal(await theme, true);
    assert.equal(monitorState.config.presets, presets);
    assert.equal(monitorState.config.web_theme, "pixel");
    assert.match(status.textContent, /卡片排序未保存/);
    assert.equal(statusTimers.size, 1);
    assert.equal(statusTimers.has(firstErrorTimer), false);
    const [errorTimerId] = statusTimers.keys();
    const errorDuration = statusTimers.get(errorTimerId).duration;

    const manySymbols = Array.from({ length: 31 }, (_, index) => `sh${600000 + index}`);
    const settings = [{ preset_id: "test", cols: 3, tile_order: manySymbols }];
    const settingsSave = persistMonitorConfig({ presets: settings }, "已保存布局");
    await new Promise(setImmediate);
    assert.deepEqual(JSON.parse(requests[4].request.body), {
        presets: [{ preset_id: "test", cols: 3 }], preserve_tile_order: true,
    });
    assert.equal(settings[0].tile_order, manySymbols);
    requests[4].resolve({ ok: true, json: async () => ({ ok: true, monitor_config: initial }) });
    assert.equal(await settingsSave, true);
    assert.equal(status.textContent, "已保存布局");
    assert.equal(statusClasses.has("is-error"), false);
    assert.equal(statusTimers.size, 1);
    assert.equal(statusTimers.has(errorTimerId), false);
    const [successTimerId] = statusTimers.keys();
    const successTimer = statusTimers.get(successTimerId);
    assert.ok(successTimer.duration < errorDuration);
    statusTimers.delete(successTimerId);
    successTimer.callback();
    assert.equal(status.textContent, "");

    const provisional = {
        preset_id: "test", source_mode: "custom", rows: 5, cols: 6,
        tiles: manySymbols.map(symbol => ({ symbol })),
    };
    monitorState.config.presets = [provisional];
    const customReorder = reorderMonitorTiles(manySymbols[0], manySymbols[1]);
    await new Promise(setImmediate);
    const { tile_order: order } = JSON.parse(requests[5].request.body).preset_reorder;
    assert.equal(order.length, 30);
    assert.deepEqual(order.slice(0, 2), [manySymbols[1], manySymbols[0]]);
    requests[5].resolve({ ok: true, json: async () => ({ ok: true, monitor_config: initial }) });
    assert.equal(await customReorder, true);
});

test("放大弹窗接入自适应静默刷新、正确填充估值与更新脚注，并在关闭时刷新底层视图", async () => {
    const appSource = readFileSync(path.join(__dirname, "../src/carputer_stock/web/assets/app.js"), "utf8");
    const elements = new Map();
    const getEl = (id) => {
        if (!elements.has(id)) {
            const classes = new Set();
            elements.set(id, {
                id,
                textContent: "",
                innerHTML: "",
                value: "",
                checked: true,
                style: {},
                className: "",
                classList: {
                    add: name => classes.add(name),
                    remove: name => classes.delete(name),
                    toggle: (name, flag) => (flag === undefined
                        ? (classes.has(name) ? (classes.delete(name), false) : (classes.add(name), true))
                        : (flag ? (classes.add(name), true) : (classes.delete(name), false))),
                    contains: name => classes.has(name),
                },
                setAttribute: () => {},
                querySelector: () => ({ textContent: "" }),
            });
        }
        return elements.get(id);
    };

    const docListeners = new Map();
    const scheduled = [];
    let nextTimerId = 1;
    const chartRequests = [];
    let chartResponses = [];
    let monitorRefreshCalls = 0;

    const documentStub = {
        hidden: false,
        body: { style: {} },
        documentElement: {
            dataset: { webTheme: "terminal" },
            classList: { toggle: () => {} },
            getAttribute: () => "terminal",
            setAttribute: () => {},
        },
        getElementById: getEl,
        querySelector: (selector) => {
            if (selector === '[data-y-controls="modal"]' || selector === '[data-y-controls="inspector"]') {
                const target = selector.includes("modal") ? "modal" : "inspector";
                return {
                    dataset: { yControls: target },
                    style: {},
                    querySelectorAll: () => [],
                    querySelector: () => ({ textContent: "", style: {} }),
                };
            }
            return null;
        },
        querySelectorAll: () => [],
        addEventListener: (type, handler) => {
            docListeners.set(type, handler);
        },
    };

    class StubChartView {
        constructor(canvas, redraw) {
            this.canvas = canvas;
            this.redraw = redraw;
            this.meta = null;
            this.hover = null;
        }

        selectSeries() {
            this.meta = null;
            this.hover = null;
        }

        draw(data) {
            this.meta = {
                mode: data.period === "intraday" ? "intraday" : "kline",
                empty: false,
                readoutHtml: `价格 ${data.valuation.last_price}`,
                legendHtml: "",
            };
            return this.meta;
        }
    }

    const context = {
        URLSearchParams,
        console,
        performance: { now: () => 0 },
        window: {
            location: { hash: "" },
            history: { state: null, replaceState: () => {} },
            localStorage: { getItem: () => null, setItem: () => {} },
            addEventListener: () => {},
        },
        document: documentStub,
        requestAnimationFrame: cb => cb(),
        setTimeout: (cb, ms) => {
            const id = nextTimerId++;
            scheduled.push({ id, cb, ms, cleared: false });
            return id;
        },
        clearTimeout: (id) => {
            const entry = scheduled.find(item => item.id === id);
            if (entry) {
                entry.cleared = true;
            }
        },
        CHART_PERIODS: ["intraday", "1D", "1W", "1M", "5m", "15m", "30m", "60m"],
        ChartView: StubChartView,
        normalizeYScaleOption: value => value || "auto",
        normalizeYZoomOption: value => Number(value) || 1,
        sanitizeSymbolAttr: raw => String(raw || "").replace(/[^a-zA-Z0-9]/g, ""),
        resolveChartPriceDecimals: data => (data && data.security_type === "ETF" ? 3 : 2),
        buildValuationCardsHtml: data => `<div class="val">现价 ${data.valuation.last_price}</div>`,
        syncKlineToolbar: () => {},
        mountKlineToolbar: () => {},
        redrawVisibleSparklines: () => {},
        redrawAllMonitorTiles: () => {},
        renderPositionsView: () => {},
        renderWatchlistView: () => {},
        renderClearedPositionsView: () => {},
        syncMonitorToolbar: () => {},
        renderMonitorWall: () => {},
        updateMonitorTileHeaders: () => {},
        refreshMonitorWall: () => {
            monitorRefreshCalls += 1;
            return Promise.resolve();
        },
        loadMonitorConfig: () => Promise.resolve(),
        loadOcrConfig: () => Promise.resolve(),
        loadClearedPositions: () => Promise.resolve(),
        loadMarketCacheStats: () => Promise.resolve(),
        initOcrPasteAndDrop: () => {},
        monitorState: { config: { presets: [] }, tileViews: new Map(), focusFallback: false },
        lookupLiveItemBySymbol: () => null,
        fetch: async (url) => {
            if (String(url).startsWith("/api/chart?")) {
                chartRequests.push(String(url));
                const next = chartResponses.shift();
                if (next instanceof Error) {
                    throw next;
                }
                return { ok: true, json: async () => next };
            }
            if (url === "/api/ledger") {
                return {
                    ok: true,
                    json: async () => ({
                        account: { cash_available: "0", cash_frozen: "0" },
                        positions: [],
                        fee_profile: {},
                        runtime_settings: { trading_poll_seconds: 2.0 },
                    }),
                };
            }
            if (url === "/api/snapshot") {
                return {
                    ok: true,
                    json: async () => ({
                        session_state: "TRADING",
                        session_label: "交易中",
                        sync_health: "HEALTHY",
                        positions: [],
                        watchlist_groups: [],
                    }),
                };
            }
            return { ok: true, json: async () => ({ ok: true, items: {} }) };
        },
    };

    const app = vm.runInNewContext(
        appSource + "\n({ openChartModal, closeChartModal, refreshVisibleChart, resolveRefreshIntervals, " +
        "switchWorkspace, triggerRefresh, modalChartState, setLedger: v => { latestLedger = v; }, " +
        "setSnapshot: v => { latestSnapshot = v; } });",
        context,
    );
    await new Promise(setImmediate);

    // 1. 自适应频率随配置、时段和页面可见性变化
    app.setLedger({ runtime_settings: { trading_poll_seconds: 2.0 } });
    const tradingIntervals = app.resolveRefreshIntervals({ session_state: "TRADING" }, false);
    assert.equal(tradingIntervals.snapshotMs, 2000);
    assert.equal(tradingIntervals.singleChartMs, 2000);
    assert.equal(tradingIntervals.monitorWallMs, 2000);
    assert.equal(tradingIntervals.sparklineMs, 10000);

    const closedIntervals = app.resolveRefreshIntervals({ session_state: "POST_CLOSE" }, false);
    assert.equal(closedIntervals.snapshotMs, 15000);
    assert.equal(closedIntervals.singleChartMs, 30000);
    assert.equal(closedIntervals.monitorWallMs, 30000);

    const hiddenIntervals = app.resolveRefreshIntervals({ session_state: "TRADING" }, true);
    assert.equal(hiddenIntervals.snapshotMs, 15000);
    assert.equal(hiddenIntervals.singleChartMs, 30000);

    // 2. 切到监控墙后打开放大弹窗：估值区、成本勾选框与底部来源时间均应正确填充
    app.switchWorkspace("monitor");
    const firstPayload = {
        ok: true,
        symbol: "sh588710",
        name: "科创半导体设备ETF",
        period: "intraday",
        security_type: "ETF",
        avg_cost_price: "0.8230",
        source: "tencent",
        fetched_at: "10:01:05",
        cache_hit: true,
        valuation: { last_price: "0.831", prev_close: "0.820" },
        intraday_points: [{ minute: "10:01", price: "0.831" }],
    };
    const secondPayload = {
        ...firstPayload,
        fetched_at: "10:01:08",
        valuation: { last_price: "0.845", prev_close: "0.820" },
        intraday_points: [{ minute: "10:01", price: "0.845" }],
    };
    chartResponses = [firstPayload, secondPayload, new Error("transient offline")];

    app.openChartModal("sh588710", "intraday");
    await new Promise(setImmediate);
    assert.equal(getEl("chartModalPrice").textContent, "0.831");
    assert.match(getEl("chartValGrid").innerHTML, /0\.831/);
    assert.equal(getEl("chartCostWrap").style.display, "inline-flex");
    assert.match(getEl("chartSourceFoot").textContent, /10:01:05/);
    assert.equal(getEl("chartCanvasMsg").style.display, "none");

    // 3. 自动刷新命中打开的大弹窗，静默更新现价与更新时间且不弹加载遮罩
    const beforeRefreshMonitorCalls = monitorRefreshCalls;
    await app.refreshVisibleChart(false);
    assert.equal(monitorRefreshCalls, beforeRefreshMonitorCalls);
    assert.equal(chartRequests.length, 2);
    assert.equal(getEl("chartModalPrice").textContent, "0.845");
    assert.match(getEl("chartValGrid").innerHTML, /0\.845/);
    assert.match(getEl("chartSourceFoot").textContent, /10:01:08/);
    assert.equal(getEl("chartCanvasMsg").style.display, "none");

    // 4. 静默刷新偶发网络失败时，不应用错误遮罩覆盖已绘制的大图
    await app.refreshVisibleChart(false);
    assert.equal(getEl("chartCanvasMsg").style.display, "none");

    // 5. 关闭大弹窗后立刻刷新底层的监控墙
    app.closeChartModal();
    assert.equal(app.modalChartState.open, false);
    assert.equal(monitorRefreshCalls, beforeRefreshMonitorCalls + 1);
});
