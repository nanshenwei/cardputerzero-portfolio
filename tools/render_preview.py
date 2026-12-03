"""离线 UI 视觉预览生成器（输出 terminal / pixel 双风格 320×170 原图与 2x 放大六宫格对比图）。

职责：使用逼真的样例持仓、估值（PE动/静/TTM、PB）、分时走势与日 K 线数据渲染
      HOME / POSITIONS / WATCHLIST(Sparkline) / CHART(分时) / CHART(日K) / DETAIL(估值) 六视图，
      一键导出两套风格（像素终端风与 Fusion Pixel 1-bit 纯正点阵像素风）PNG 供逐像素目视审阅。
边界：仅用于开发与 UI 视觉调试，不读写用户真实账本。
"""

from datetime import datetime, timedelta
from decimal import Decimal
import argparse
import math
from pathlib import Path
import sys

from carputer_stock.domain.calculator import compute_portfolio_snapshot
from carputer_stock.domain.indicators import compute_kline_moving_averages, compute_price_moving_averages
from carputer_stock.domain.market_hours import CHINA_TZ
from carputer_stock.domain.models import (
    AccountState,
    ChartPeriod,
    ChartSnapshot,
    IntradayPoint,
    KlineBar,
    MarketCacheStats,
    PortfolioLedger,
    PositionRecord,
    Quote,
    SparklineSnapshot,
    SyncHealthState,
    UiStyle,
    WatchlistGroup,
    WatchlistItem,
)
from carputer_stock.domain.symbol import SecurityType
from carputer_stock.infra.observability import MetricsRegistry
from carputer_stock.platform.hardware import DeviceTelemetry
from carputer_stock.ui.controller import UiState, UiView
from carputer_stock.ui.renderer import render_rgb_frame


def _build_sample_intraday(prev_close: Decimal, trend: float) -> tuple[IntradayPoint, ...]:
    """构造逼真的 09:30–14:35 A 股分时走势（含午休衔接与均价黄线）。"""
    points: list[IntradayPoint] = []
    cum_vol = Decimal("0")
    cum_amt = Decimal("0")
    base = float(prev_close)
    minutes: list[str] = []
    for m in range(9 * 60 + 30, 11 * 60 + 31):
        minutes.append(f"{m // 60:02d}:{m % 60:02d}")
    for m in range(13 * 60, 14 * 60 + 36):
        minutes.append(f"{m // 60:02d}:{m % 60:02d}")

    for idx, hhmm in enumerate(minutes):
        wave = math.sin(idx / 16.0) * 0.008 + math.cos(idx / 35.0) * 0.005 + trend * (idx / max(1, len(minutes)))
        price = Decimal(f"{base * (1.0 + wave):.2f}")
        vol = Decimal(str(120 + int(abs(math.sin(idx * 0.7)) * 260)))
        cum_vol += vol
        cum_amt += price * vol * Decimal("100")
        avg_p = (cum_amt / (cum_vol * Decimal("100"))).quantize(Decimal("0.01"))
        points.append(IntradayPoint(hhmm, price, avg_p, vol, cum_vol))
    return tuple(points)


def _build_sample_daily_bars(base_price: float, count: int = 70) -> tuple[KlineBar, ...]:
    """构造 70 根逼真的日 K 线样本（便于绘制 52 根蜡烛 + MA5/10/20）。"""
    bars: list[KlineBar] = []
    start_date = datetime(2026, 8, 25, tzinfo=CHINA_TZ)
    prev = base_price
    day_cursor = start_date
    for idx in range(count):
        while day_cursor.weekday() >= 5:
            day_cursor += timedelta(days=1)
        drift = math.sin(idx / 7.5) * 0.015 + math.cos(idx / 13.0) * 0.012 + 0.0008
        open_p = prev * (1.0 + math.sin(idx * 1.9) * 0.004)
        close_p = open_p * (1.0 + drift)
        high_p = max(open_p, close_p) * (1.0 + 0.006 + abs(math.sin(idx)) * 0.008)
        low_p = min(open_p, close_p) * (1.0 - 0.006 - abs(math.cos(idx)) * 0.007)
        vol = Decimal(str(int(24000 + abs(math.sin(idx * 0.9)) * 32000)))
        bars.append(
            KlineBar(
                bar_time=day_cursor.strftime("%Y-%m-%d"),
                open_price=Decimal(f"{open_p:.2f}"),
                high_price=Decimal(f"{high_p:.2f}"),
                low_price=Decimal(f"{low_p:.2f}"),
                close_price=Decimal(f"{close_p:.2f}"),
                volume=vol,
            )
        )
        prev = close_p
        day_cursor += timedelta(days=1)
    return tuple(bars)


def _build_sample_data() -> tuple[
    PortfolioLedger,
    dict[str, Quote],
    MetricsRegistry,
    dict[str, SparklineSnapshot],
    ChartSnapshot,
    ChartSnapshot,
    MarketCacheStats,
]:
    """构造覆盖估值指标、红涨绿跌、股票/ETF、分时、日K 与 Sparkline 的完整样例数据。"""
    ledger = PortfolioLedger(
        trading_date="2026-12-02",
        account=AccountState(
            cash_available=Decimal("34020.50"),
            cash_frozen=Decimal("0.00"),
            prev_close_total_asset=Decimal("162450.00"),
        ),
        positions=[
            PositionRecord(
                "sh600519", "贵州茅台", SecurityType.STOCK, 50,
                Decimal("1420.0000"), Decimal("1850.00"), Decimal("69150.00"), 50,
            ),
            PositionRecord(
                "sz300750", "宁德时代", SecurityType.STOCK, 100,
                Decimal("248.5000"), Decimal("620.00"), Decimal("24230.00"), 100,
            ),
            PositionRecord(
                "sh510300", "沪深300ETF", SecurityType.ETF, 6000,
                Decimal("3.9800"), Decimal("0.00"), Decimal("23880.00"), 6000,
            ),
            PositionRecord(
                "sh603296", "华勤技术", SecurityType.STOCK, 200,
                Decimal("61.2000"), Decimal("310.00"), Decimal("11930.00"), 200,
            ),
        ],
        watchlist_groups=[
            WatchlistGroup(
                group_id="ai",
                name="AI算力",
                items=[
                    WatchlistItem("sh600519", "贵州茅台", SecurityType.STOCK, "核心"),
                    WatchlistItem("sz300750", "宁德时代", SecurityType.STOCK, "电池"),
                    WatchlistItem("sh603296", "华勤技术", SecurityType.STOCK, "观察"),
                    WatchlistItem("sz000977", "浪潮信息", SecurityType.STOCK, "算力"),
                    WatchlistItem("sh589560", "科创AIETF", SecurityType.ETF, "定投"),
                ],
            ),
        ],
    )
    quotes = {
        "sh600519": Quote(
            "sh600519", "贵州茅台", Decimal("1481.78"), Decimal("1458.00"), Decimal("1464.50"),
            Decimal("1494.74"), Decimal("1462.00"), source="tencent",
            pe_dynamic=Decimal("21.55"), pe_static=Decimal("22.50"), pe_ttm=Decimal("22.55"),
            pb=Decimal("6.83"), total_market_cap=Decimal("18523.46"), float_market_cap=Decimal("18523.46"),
            turnover_rate=Decimal("0.32"), amplitude=Decimal("2.21"),
            volume_lots=39828, amount_wan=Decimal("589755.64"),
        ),
        "sz300750": Quote(
            "sz300750", "宁德时代", Decimal("258.80"), Decimal("252.10"), Decimal("253.00"),
            Decimal("261.50"), Decimal("251.20"), source="tencent",
            pe_dynamic=Decimal("14.20"), pe_static=Decimal("16.10"), pe_ttm=Decimal("13.85"),
            pb=Decimal("3.12"), total_market_cap=Decimal("11420.50"), float_market_cap=Decimal("9850.20"),
            turnover_rate=Decimal("1.74"), amplitude=Decimal("4.08"),
            volume_lots=740387, amount_wan=Decimal("1569404.97"),
        ),
        "sh510300": Quote(
            "sh510300", "沪深300ETF", Decimal("4.151"), Decimal("4.179"), Decimal("4.165"),
            Decimal("4.182"), Decimal("4.128"), source="tencent",
            turnover_rate=Decimal("1.86"), amplitude=Decimal("1.29"),
            volume_lots=10362572, amount_wan=Decimal("430200.00"),
        ),
        "sh603296": Quote(
            "sh603296", "华勤技术", Decimal("64.46"), Decimal("62.10"), Decimal("62.40"),
            Decimal("65.20"), Decimal("61.80"), source="tencent",
            pe_dynamic=Decimal("18.40"), pe_static=Decimal("21.05"), pe_ttm=Decimal("19.12"),
            pb=Decimal("2.95"), total_market_cap=Decimal("654.80"), float_market_cap=Decimal("420.10"),
            turnover_rate=Decimal("2.45"), amplitude=Decimal("5.48"),
            volume_lots=125400, amount_wan=Decimal("79840.00"),
        ),
        "sz000977": Quote(
            "sz000977", "浪潮信息", Decimal("43.80"), Decimal("44.95"), Decimal("44.60"),
            Decimal("45.10"), Decimal("43.40"), source="tencent",
            pe_dynamic=Decimal("26.80"), pe_static=Decimal("30.10"), pe_ttm=Decimal("28.40"),
            pb=Decimal("3.45"), total_market_cap=Decimal("644.10"), float_market_cap=Decimal("640.00"),
            turnover_rate=Decimal("3.12"), amplitude=Decimal("3.78"),
            volume_lots=320100, amount_wan=Decimal("141200.00"),
        ),
        "sh589560": Quote(
            "sh589560", "科创AIETF", Decimal("0.798"), Decimal("0.773"), Decimal("0.778"),
            Decimal("0.805"), Decimal("0.771"), source="tencent",
            turnover_rate=Decimal("4.20"), amplitude=Decimal("4.40"),
            volume_lots=885000, amount_wan=Decimal("69800.00"),
        ),
    }

    intraday_pts = _build_sample_intraday(Decimal("1458.00"), trend=0.016)
    minute_ma5, minute_ma10, minute_ma20 = compute_price_moving_averages([point.price for point in intraday_pts])
    intraday_chart = ChartSnapshot(
        symbol="sh600519",
        name="贵州茅台",
        period=ChartPeriod.INTRADAY,
        trading_date="2026-12-02",
        prev_close=Decimal("1458.00"),
        intraday_points=intraday_pts,
        ma5=minute_ma5,
        ma10=minute_ma10,
        ma20=minute_ma20,
        source="tencent",
        cache_hit=True,
        fetched_at="14:35:00",
    )
    daily_bars = _build_sample_daily_bars(1380.0, count=70)
    ma5, ma10, ma20 = compute_kline_moving_averages(daily_bars)
    daily_chart = ChartSnapshot(
        symbol="sh600519",
        name="贵州茅台",
        period=ChartPeriod.D1,
        trading_date="2026-12-02",
        prev_close=Decimal("1458.00"),
        bars=daily_bars,
        ma5=ma5,
        ma10=ma10,
        ma20=ma20,
        source="tencent",
        cache_hit=True,
        fetched_at="14:35:00",
    )

    sparklines = {
        sym: SparklineSnapshot(
            symbol=sym,
            trading_date="2026-12-02",
            prev_close=q.prev_close,
            points=tuple(
                (pt.minute_hhmm, pt.price)
                for pt in _build_sample_intraday(
                    q.prev_close,
                    trend=0.018 if q.last_price >= q.prev_close else -0.015,
                )[::5]
            ),
        )
        for sym, q in quotes.items()
    }

    metrics = MetricsRegistry()
    metrics.increment("quote_fetch_ok", 18)
    metrics.increment("chart_cache_hit", 24)
    metrics.increment("chart_cache_miss", 4)
    metrics.record_quote_latency_ms(128.0)
    metrics.record_quote_latency_ms(142.0)
    cache_stats = MarketCacheStats(
        db_path="data/market_cache.db",
        db_size_bytes=2_457_600,
        symbol_count=12,
        kline_bar_count=4820,
        intraday_point_count=3120,
        cache_hit_count=24,
        cache_miss_count=4,
    )
    return ledger, quotes, metrics, sparklines, intraday_chart, daily_chart, cache_stats


def generate_previews(output_dir: Path, font_path: str = "", pixel_font_dir: str = "") -> list[Path]:
    """导出 terminal 与 pixel 两套风格的 6 视图 2x 放大总览对比图。"""
    from PIL import Image

    output_dir.mkdir(parents=True, exist_ok=True)
    ledger, quotes, metrics, sparklines, intraday_chart, daily_chart, cache_stats = _build_sample_data()
    sample_time = datetime(2026, 12, 2, 14, 35, tzinfo=CHINA_TZ)
    snapshot = compute_portfolio_snapshot(
        ledger=ledger,
        quotes=quotes,
        current_time=sample_time,
        sync_health=SyncHealthState.HEALTHY,
        active_source="tencent",
        stale_seconds=2.0,
    )
    telemetry = DeviceTelemetry(
        lan_ip="192.0.2.10",
        web_port=8080,
        battery_percent=94,
        memory_rss_mb=36.2,
        backlight_percent=80,
        cpu_percent=12.0,
        mem_used_percent=42.0,
        cpu_temp_c=45.0,
        battery_voltage_v=4.12,
    )

    view_specs = (
        ("home", UiState(active_view=UiView.HOME), None),
        ("positions", UiState(active_view=UiView.POSITIONS, selected_index=0), None),
        ("watchlist", UiState(active_view=UiView.WATCHLIST, watchlist_group_index=0, watchlist_selected_index=0), None),
        (
            "chart_intraday",
            UiState(
                active_view=UiView.CHART,
                chart_source_view=UiView.POSITIONS,
                chart_period=ChartPeriod.INTRADAY,
            ),
            intraday_chart,
        ),
        (
            "chart_daily",
            UiState(
                active_view=UiView.CHART,
                chart_source_view=UiView.POSITIONS,
                chart_period=ChartPeriod.D1,
            ),
            daily_chart,
        ),
        ("detail_valuation", UiState(active_view=UiView.DETAIL, selected_index=0, detail_page=1), None),
    )

    grid_paths: list[Path] = []
    for style in (UiStyle.TERMINAL.value, UiStyle.PIXEL.value):
        rendered_images: list[Image.Image] = []
        for name, state, chart_snap in view_specs:
            rgb_bytes = render_rgb_frame(
                snapshot=snapshot,
                ui_state=state,
                telemetry=telemetry,
                metrics=metrics.snapshot(),
                width=320,
                height=170,
                font_path=font_path,
                visible_rows=4,
                ui_style=style,
                pixel_font_dir=pixel_font_dir,
                chart_snapshot=chart_snap,
                sparklines=sparklines,
                cache_stats=cache_stats,
            )
            if rgb_bytes is None:
                raise RuntimeError("当前 Python 环境未安装 Pillow，无法导出 PNG 预览")

            img = Image.frombytes("RGB", (320, 170), rgb_bytes)
            img.save(output_dir / f"preview_{style}_{name}.png")
            rendered_images.append(img)

        gap = 8
        cols, rows = 2, 3
        grid = Image.new("RGB", (320 * cols + gap * (cols + 1), 170 * rows + gap * (rows + 1)), (4, 6, 10))
        for idx, img in enumerate(rendered_images):
            col = idx % cols
            row = idx // cols
            grid.paste(img, (gap + col * (320 + gap), gap + row * (170 + gap)))

        scaled = grid.resize((grid.width * 2, grid.height * 2), resample=Image.NEAREST)
        grid_path = output_dir / f"preview_{style}_grid_2x.png"
        scaled.save(grid_path)
        grid_paths.append(grid_path)

    return grid_paths


def main(argv: list[str] | None = None) -> int:
    """命令行入口。"""
    parser = argparse.ArgumentParser(description="生成 CardputerZero 320x170 双风格 UI 预览图")
    parser.add_argument("--out", type=str, default="/tmp/carputer_stock_preview", help="预览 PNG 输出目录")
    parser.add_argument("--font", type=str, default="", help="可选中文字体文件路径")
    parser.add_argument("--pixel-font-dir", type=str, default="", help="可选点阵像素字体目录")
    args = parser.parse_args(argv)

    paths = generate_previews(Path(args.out), font_path=args.font, pixel_font_dir=args.pixel_font_dir)
    for path in paths:
        print(str(path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
