"""协调层、行情主备切换与 UI 表现层单元测试。

职责：验证 PortfolioService、MarketSyncService 主备源容错降级、
      UiController 视图与按键交互、renderer 脱敏展示及 RGB565/旋转转换。
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Sequence
import tempfile
import unittest

from carputer_stock.domain.market_hours import CHINA_TZ, MarketSessionState
from carputer_stock.domain.models import Quote, SyncHealthState
from carputer_stock.infra.ledger_store import LedgerStore
from carputer_stock.infra.observability import MetricsRegistry
from carputer_stock.infra.quote_provider import QuoteProvider
from carputer_stock.platform.hardware import DeviceTelemetry, KeyAction
from carputer_stock.platform.linux_zero import (
    EscHoldTracker,
    convert_rgb888_to_bgra32,
    convert_rgb888_to_rgb565,
    rotate_rgb888_90_cw,
)
from carputer_stock.service.market_sync_service import MarketSyncService
from carputer_stock.service.portfolio_service import PortfolioService
from carputer_stock.ui.controller import SortMode, UiController, UiView
from carputer_stock.ui.renderer import render_tui_frame


class _FakeProvider(QuoteProvider):
    """测试用可控行情源。"""

    def __init__(self, name: str, quotes: dict[str, Quote] | None = None, should_fail: bool = False) -> None:
        self._name = name
        self._quotes = quotes or {}
        self.should_fail = should_fail

    @property
    def provider_name(self) -> str:
        return self._name

    def fetch_quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        if self.should_fail:
            raise RuntimeError("模拟上游超时")

        return {sym: self._quotes[sym] for sym in symbols if sym in self._quotes}


class TestMarketSyncFailoverAndUi(unittest.TestCase):
    """测试主备行情自动切换、断连保帧与 UI 状态机渲染。"""

    def test_failover_and_offline_preserves_last_valid_prices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            metrics = MetricsRegistry()
            store = LedgerStore(root / "ledger.json", root / "backups", metrics=metrics)
            fixed_now = datetime(2026, 11, 27, 10, 30, tzinfo=CHINA_TZ)
            service = PortfolioService(store=store, metrics=metrics, clock=lambda: fixed_now)

            res = service.calibrate_snapshot(
                cash_available_raw="5000",
                cash_frozen_raw="0",
                positions_input=[
                    {"symbol": "600519", "name": "贵州茅台", "quantity": 100, "avg_cost_price": "1500"},
                ],
            )
            self.assertTrue(res.ok)

            primary = _FakeProvider("tencent", should_fail=True)
            backup = _FakeProvider(
                "sina",
                quotes={
                    "sh600519": Quote(
                        symbol="sh600519",
                        name="贵州茅台",
                        last_price=Decimal("1600.00"),
                        prev_close=Decimal("1550.00"),
                        source="sina",
                    )
                },
            )
            sync = MarketSyncService(
                portfolio_service=service,
                providers=[primary, backup],
                metrics=metrics,
                clock=lambda: fixed_now,
            )

            # 主源失败后自动切到备源 sina
            self.assertTrue(sync.poll_once())
            snap = service.get_snapshot()
            self.assertEqual(snap.active_source, "sina")
            self.assertEqual(snap.sync_health, SyncHealthState.HEALTHY)
            self.assertEqual(snap.total_asset, Decimal("165000.00"))
            self.assertEqual(metrics.snapshot().counters["quote_source_switch"], 1)

            # 全部断网连续 3 次后进入 OFFLINE，但总资产绝不归零
            backup.should_fail = True
            sync.poll_once()
            sync.poll_once()
            sync.poll_once()
            offline_snap = service.get_snapshot()
            self.assertEqual(offline_snap.sync_health, SyncHealthState.OFFLINE)
            self.assertEqual(offline_snap.total_asset, Decimal("165000.00"))

    def test_ui_controller_navigation_privacy_and_tui_render(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            metrics = MetricsRegistry()
            store = LedgerStore(root / "ledger.json", root / "backups", metrics=metrics)
            fixed_now = datetime(2026, 11, 27, 14, 0, tzinfo=CHINA_TZ)
            service = PortfolioService(store=store, metrics=metrics, clock=lambda: fixed_now)
            service.calibrate_snapshot(
                cash_available_raw="10000",
                cash_frozen_raw="0",
                positions_input=[
                    {"symbol": "600519", "name": "贵州茅台", "quantity": 100, "avg_cost_price": "1500"},
                    {"symbol": "510300", "name": "沪深300ETF", "quantity": 1000, "avg_cost_price": "3.8"},
                ],
            )
            snap = service.get_snapshot()

            controller = UiController(visible_rows=4)
            self.assertEqual(controller.state.active_view, UiView.HOME)

            controller.handle_key(KeyAction.RIGHT, snap)
            self.assertEqual(controller.state.active_view, UiView.POSITIONS)

            controller.handle_key(KeyAction.CYCLE_SORT, snap)
            self.assertEqual(controller.state.sort_mode, SortMode.CHANGE_PCT)

            controller.handle_key(KeyAction.ENTER, snap)
            self.assertEqual(controller.state.active_view, UiView.DETAIL)

            controller.handle_key(KeyAction.TOGGLE_PRIVACY, snap)
            self.assertTrue(controller.state.privacy_mode)

            telemetry = DeviceTelemetry(
                lan_ip="192.0.2.10",
                web_port=8080,
                battery_percent=85,
                memory_rss_mb=24.5,
                backlight_percent=80,
            )
            frame = render_tui_frame(snap, controller.state, telemetry, service.get_metrics())
            self.assertIn("****", frame)
            self.assertIn("摊薄保本价", frame)

            # 盘后超过无操作阈值自动调暗，按键立即唤醒恢复
            dim_level = controller.evaluate_power_saving(MarketSessionState.POST_CLOSE, now_monotonic=400.0)
            self.assertEqual(dim_level, 15)
            self.assertTrue(controller.state.is_auto_dimmed)
            wake_effect = controller.handle_key(KeyAction.RIGHT, snap, now_monotonic=405.0)
            self.assertEqual(wake_effect.new_backlight_percent, 100)
            self.assertFalse(controller.state.is_auto_dimmed)

    def test_framebuffer_pixel_converters(self) -> None:
        # 2x1 像素：纯红 + 纯蓝
        rgb = bytes([255, 0, 0, 0, 0, 255])
        rgb565 = convert_rgb888_to_rgb565(rgb)
        self.assertEqual(len(rgb565), 4)
        self.assertEqual(rgb565[:2], bytes([0x00, 0xF8]))
        self.assertEqual(rgb565[2:], bytes([0x1F, 0x00]))

        bgra = convert_rgb888_to_bgra32(rgb)
        self.assertEqual(bgra[:4], bytes([0, 0, 255, 255]))

        rotated = rotate_rgb888_90_cw(rgb, width=2, height=1)
        self.assertEqual(len(rotated), 6)
        self.assertEqual(rotated[:3], bytes([255, 0, 0]))

    def test_esc_hold_tracker_short_back_and_long_quit(self) -> None:
        tracker = EscHoldTracker(hold_seconds=1.5)
        # 短按松开 -> 返回上一页
        self.assertIsNone(tracker.on_esc_event(1, 10.0))
        self.assertEqual(tracker.on_esc_event(0, 10.3), KeyAction.BACK)

        # 长按满 1.5s -> 退出回 APPLaunch，松开不再误发返回
        self.assertIsNone(tracker.on_esc_event(1, 20.0))
        self.assertIsNone(tracker.poll_timeout(21.0))
        self.assertEqual(tracker.poll_timeout(21.6), KeyAction.QUIT)
        self.assertIsNone(tracker.on_esc_event(0, 21.8))


if __name__ == "__main__":
    unittest.main()
