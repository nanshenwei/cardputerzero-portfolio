"""离线 UI 视觉预览生成器（输出 320×170 原图与 2x 放大四宫格对比图）。

职责：使用逼真的样例持仓快照渲染 HOME / POSITIONS / DETAIL / STATUS 四个界面，
      支持在 Mac 本机（安装 Pillow 后）或 CardputerZero 实机一键导出 PNG 供视觉评审。
边界：仅用于开发与 UI 视觉调试，不读写用户真实账本。
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path
import argparse
import sys

from carputer_stock.domain.calculator import compute_portfolio_snapshot
from carputer_stock.domain.market_hours import CHINA_TZ
from carputer_stock.domain.models import (
    AccountState,
    PortfolioLedger,
    PositionRecord,
    Quote,
    SyncHealthState,
    WatchlistGroup,
    WatchlistItem,
)
from carputer_stock.domain.symbol import SecurityType
from carputer_stock.infra.observability import MetricsRegistry
from carputer_stock.platform.hardware import DeviceTelemetry
from carputer_stock.ui.controller import UiState, UiView
from carputer_stock.ui.renderer import render_rgb_frame


def _build_sample_data() -> tuple[PortfolioLedger, dict[str, Quote], MetricsRegistry]:
    """构造覆盖红涨绿跌、股票/ETF、已实现盈亏与摊薄保本价的样例数据。"""
    ledger = PortfolioLedger(
        trading_date="2026-11-27",
        account=AccountState(
            cash_available=Decimal("34020.50"),
            cash_frozen=Decimal("0.00"),
            prev_close_total_asset=Decimal("156235.00"),
        ),
        positions=[
            PositionRecord(
                symbol="sh600519",
                name="贵州茅台",
                security_type=SecurityType.STOCK,
                quantity=50,
                avg_cost_price=Decimal("1420.0000"),
                realized_pnl_cum=Decimal("1850.00"),
                net_invested_amount=Decimal("69150.00"),
                prev_close_quantity=50,
            ),
            PositionRecord(
                symbol="sz300750",
                name="宁德时代",
                security_type=SecurityType.STOCK,
                quantity=100,
                avg_cost_price=Decimal("248.5000"),
                realized_pnl_cum=Decimal("620.00"),
                net_invested_amount=Decimal("24230.00"),
                prev_close_quantity=100,
            ),
            PositionRecord(
                symbol="sh510300",
                name="沪深300ETF",
                security_type=SecurityType.ETF,
                quantity=6000,
                avg_cost_price=Decimal("3.9800"),
                realized_pnl_cum=Decimal("0.00"),
                net_invested_amount=Decimal("23880.00"),
                prev_close_quantity=6000,
            ),
        ],
        watchlist_groups=[
            WatchlistGroup(
                group_id="ai",
                name="AI算力",
                items=[
                    WatchlistItem("sh603296", "华勤技术", SecurityType.STOCK, "观察"),
                    WatchlistItem("sz000977", "浪潮信息", SecurityType.STOCK, "观察"),
                    WatchlistItem("sh589560", "科创AIETF", SecurityType.ETF, "定投"),
                ],
            ),
            WatchlistGroup(
                group_id="core",
                name="核心白马",
                items=[
                    WatchlistItem("sh600519", "贵州茅台", SecurityType.STOCK, ""),
                    WatchlistItem("sz300750", "宁德时代", SecurityType.STOCK, ""),
                ],
            ),
        ],
    )
    quotes = {
        "sh600519": Quote("sh600519", "贵州茅台", Decimal("1472.36"), Decimal("1450.00"), source="tencent"),
        "sz300750": Quote("sz300750", "宁德时代", Decimal("258.80"), Decimal("252.10"), source="tencent"),
        "sh510300": Quote("sh510300", "沪深300ETF", Decimal("4.162"), Decimal("4.190"), source="tencent"),
        "sh603296": Quote("sh603296", "华勤技术", Decimal("64.46"), Decimal("62.10"), source="tencent"),
        "sz000977": Quote("sz000977", "浪潮信息", Decimal("43.80"), Decimal("44.20"), source="tencent"),
        "sh589560": Quote("sh589560", "科创AIETF", Decimal("0.798"), Decimal("0.773"), source="tencent"),
    }
    metrics = MetricsRegistry()
    metrics.increment("quote_fetch_ok", 18)
    metrics.record_quote_latency_ms(128.0)
    metrics.record_quote_latency_ms(142.0)
    return ledger, quotes, metrics


def generate_previews(output_dir: Path, font_path: str = "") -> Path:
    """渲染四视图 PNG 与 2x 放大四宫格总览图，返回总览图路径。"""
    from PIL import Image

    output_dir.mkdir(parents=True, exist_ok=True)
    ledger, quotes, metrics = _build_sample_data()
    sample_time = datetime(2026, 11, 27, 14, 35, tzinfo=CHINA_TZ)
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
        battery_percent=97,
        memory_rss_mb=32.4,
        backlight_percent=80,
    )

    views = (
        ("home", UiState(active_view=UiView.HOME)),
        ("positions", UiState(active_view=UiView.POSITIONS, selected_index=0)),
        ("watchlist", UiState(active_view=UiView.WATCHLIST, watchlist_group_index=0, watchlist_selected_index=0)),
        ("status", UiState(active_view=UiView.STATUS)),
    )
    rendered_images: list[Image.Image] = []
    for name, state in views:
        rgb_bytes = render_rgb_frame(
            snapshot=snapshot,
            ui_state=state,
            telemetry=telemetry,
            metrics=metrics.snapshot(),
            width=320,
            height=170,
            font_path=font_path,
            visible_rows=3,
        )
        if rgb_bytes is None:
            raise RuntimeError("当前 Python 环境未安装 Pillow，无法导出 PNG 预览")

        img = Image.frombytes("RGB", (320, 170), rgb_bytes)
        img.save(output_dir / f"preview_{name}.png")
        rendered_images.append(img)

    # 拼合 2x2 四宫格并 2 倍临近像素放大，方便逐像素检查锯齿与对齐
    gap = 10
    grid = Image.new("RGB", (320 * 2 + gap * 3, 170 * 2 + gap * 3), (4, 6, 10))
    offsets = (
        (gap, gap),
        (320 + gap * 2, gap),
        (gap, 170 + gap * 2),
        (320 + gap * 2, 170 + gap * 2),
    )
    for img, offset in zip(rendered_images, offsets):
        grid.paste(img, offset)

    scaled = grid.resize((grid.width * 2, grid.height * 2), resample=Image.NEAREST)
    grid_path = output_dir / "preview_grid_2x.png"
    scaled.save(grid_path)
    return grid_path


def main(argv: list[str] | None = None) -> int:
    """命令行入口。"""
    parser = argparse.ArgumentParser(description="生成 CardputerZero 320x170 UI 预览图")
    parser.add_argument("--out", type=str, default="/tmp/carputer_stock_preview", help="预览 PNG 输出目录")
    parser.add_argument("--font", type=str, default="", help="可选中文字体文件路径")
    args = parser.parse_args(argv)

    grid_path = generate_previews(Path(args.out), font_path=args.font)
    print(str(grid_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
