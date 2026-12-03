// Web 图表引擎的状态与输入回归；使用 Node 内置测试器，无浏览器或网络依赖。
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = readFileSync(path.join(__dirname, "../src/carputer_stock/web/assets/charts.js"), "utf8");
const ChartView = vm.runInNewContext(source + "\nChartView;");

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
