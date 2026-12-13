"""协调层、行情主备切换与 UI 表现层单元测试。

职责：验证 PortfolioService、MarketSyncService 主备源容错降级、
      UiController 视图与按键交互、renderer 脱敏展示及 RGB565/旋转转换。
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Sequence
import tempfile
import sys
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
    resolve_evdev_keycode,
    rotate_rgb888_90_cw,
)
from carputer_stock.service.market_sync_service import MarketSyncService
from carputer_stock.service.portfolio_service import PortfolioService
from carputer_stock.ui.controller import (
    STATUS_HELP_ITEMS,
    STATUS_HELP_VISIBLE_ROWS,
    SortColumn,
    SortMode,
    UiController,
    UiView,
    sort_positions,
)
from carputer_stock.ui.renderer import render_rgb_frame, render_tui_frame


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

            # O 进入表头选择框 -> D 移到持仓列 -> Enter 切换持仓盈亏排序 -> S 回到列表 -> Enter 进入详情
            controller.handle_key(KeyAction.CYCLE_SORT, snap)
            self.assertTrue(controller.state.sort_header_focused)
            self.assertEqual(controller.state.sort_header_column, SortColumn.DAILY)

            controller.handle_key(KeyAction.RIGHT, snap)
            self.assertEqual(controller.state.active_view, UiView.POSITIONS)
            self.assertEqual(controller.state.sort_header_column, SortColumn.HOLDING)

            controller.handle_key(KeyAction.ENTER, snap)
            self.assertEqual(controller.state.sort_mode, SortMode.HOLDING_PNL)
            self.assertTrue(controller.state.sort_descending)
            self.assertTrue(controller.state.sort_header_focused)

            controller.handle_key(KeyAction.DOWN, snap)
            self.assertFalse(controller.state.sort_header_focused)

            # 列表按 Enter 默认直达走势图表页，再按 Enter 切到持仓详情卡
            chart_effect = controller.handle_key(KeyAction.ENTER, snap)
            self.assertEqual(controller.state.active_view, UiView.CHART)
            self.assertTrue(bool(chart_effect.request_chart_symbol))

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
            self.assertIn("股数:****", frame)
            self.assertIn("摊薄保本价", frame)

            # 无网络采样时延迟显示 '--' 而非 '0ms'，并支持 W/S 上下滚动查看完整快捷键教程
            controller.handle_key(KeyAction.JUMP_STATUS, snap)
            status_frame = render_tui_frame(snap, controller.state, telemetry, service.get_metrics())
            self.assertIn("延迟: --", status_frame)
            self.assertNotIn("0.0ms", status_frame)
            self.assertIn(f"1-4/{len(STATUS_HELP_ITEMS)}", status_frame)
            self.assertIn("M / V / T", status_frame)

            # 向下滚动到底并验证越界钳制与 5-9 排序教程可见
            max_offset = len(STATUS_HELP_ITEMS) - STATUS_HELP_VISIBLE_ROWS
            for _ in range(max_offset + 3):
                controller.handle_key(KeyAction.DOWN, snap)
            self.assertEqual(controller.state.status_scroll_offset, max_offset)
            scrolled_frame = render_tui_frame(snap, controller.state, telemetry, service.get_metrics())
            self.assertIn("8 / 9", scrolled_frame)
            self.assertIn("ESC 键", scrolled_frame)

            controller.handle_key(KeyAction.UP, snap)
            self.assertEqual(controller.state.status_scroll_offset, max_offset - 1)

    def test_direct_arrow_keys_without_fn_and_input_mode_restore(self) -> None:
        # CardputerZero 实机 46 键：免 Fn、免符号直按 WASD / FZXC / 1-9 / G / O / I
        self.assertEqual(resolve_evdev_keycode(17, text_input_mode=False), KeyAction.UP)
        self.assertEqual(resolve_evdev_keycode(31, text_input_mode=False), KeyAction.DOWN)
        self.assertEqual(resolve_evdev_keycode(30, text_input_mode=False), KeyAction.LEFT)
        self.assertEqual(resolve_evdev_keycode(32, text_input_mode=False), KeyAction.RIGHT)
        self.assertEqual(resolve_evdev_keycode(4, text_input_mode=False), KeyAction.JUMP_WATCHLIST)
        self.assertEqual(resolve_evdev_keycode(6, text_input_mode=False), KeyAction.SORT_MARKET_VALUE)
        self.assertEqual(resolve_evdev_keycode(7, text_input_mode=False), KeyAction.SORT_DAILY_PNL)
        self.assertEqual(resolve_evdev_keycode(8, text_input_mode=False), KeyAction.SORT_CHANGE_PCT)
        self.assertEqual(resolve_evdev_keycode(9, text_input_mode=False), KeyAction.SORT_HOLDING_PNL)
        self.assertEqual(resolve_evdev_keycode(10, text_input_mode=False), KeyAction.SORT_HOLDING_PNL_RATE)
        self.assertEqual(resolve_evdev_keycode(34, text_input_mode=False), KeyAction.CYCLE_GROUP)
        self.assertEqual(resolve_evdev_keycode(24, text_input_mode=False), KeyAction.CYCLE_SORT)
        self.assertEqual(resolve_evdev_keycode(23, text_input_mode=False), KeyAction.INVERT_SORT)
        # 文字输入态恢复全部字母与数字为普通输入，仅标准方向键生效
        self.assertIsNone(resolve_evdev_keycode(17, text_input_mode=True))
        self.assertIsNone(resolve_evdev_keycode(30, text_input_mode=True))
        self.assertIsNone(resolve_evdev_keycode(10, text_input_mode=True))
        self.assertIsNone(resolve_evdev_keycode(23, text_input_mode=True))
        self.assertEqual(resolve_evdev_keycode(103, text_input_mode=True), KeyAction.UP)

    def test_positions_header_focus_direct_sort_and_invert(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            metrics = MetricsRegistry()
            store = LedgerStore(root / "ledger.json", root / "backups", metrics=metrics)
            fixed_now = datetime(2026, 11, 27, 14, 0, tzinfo=CHINA_TZ)
            service = PortfolioService(store=store, metrics=metrics, clock=lambda: fixed_now)
            service.calibrate_snapshot(
                cash_available_raw="20000",
                cash_frozen_raw="0",
                positions_input=[
                    {"symbol": "600519", "name": "贵州茅台", "quantity": 100, "avg_cost_price": "1500"},
                    {"symbol": "000001", "name": "平安银行", "quantity": 2000, "avg_cost_price": "10"},
                    {"symbol": "510300", "name": "沪深300ETF", "quantity": 5000, "avg_cost_price": "4.0"},
                ],
            )
            service.update_quotes(
                new_quotes={
                    # 茅台：市值最大(153000)，日盈亏+3000(+2%)，浮盈+3000(+2%)
                    "sh600519": Quote(
                        symbol="sh600519",
                        name="贵州茅台",
                        last_price=Decimal("1530.00"),
                        prev_close=Decimal("1500.00"),
                        source="tencent",
                    ),
                    # 平安：市值24000，日盈亏+2000(+9.09%)，浮盈+4000(+20%)
                    "sz000001": Quote(
                        symbol="sz000001",
                        name="平安银行",
                        last_price=Decimal("12.00"),
                        prev_close=Decimal("11.00"),
                        source="tencent",
                    ),
                    # ETF：市值19000，日盈亏-1000(-5%)，浮盈-1000(-5%)
                    "sh510300": Quote(
                        symbol="sh510300",
                        name="沪深300ETF",
                        last_price=Decimal("3.800"),
                        prev_close=Decimal("4.000"),
                        source="tencent",
                    ),
                },
                source_name="tencent",
                health_state=SyncHealthState.HEALTHY,
            )
            snap = service.get_snapshot()

            # 验证 5 个排序维度在降序与升序下的精确结果
            self.assertEqual(
                [p.symbol for p in sort_positions(snap.positions, SortMode.MARKET_VALUE, True)],
                ["sh600519", "sz000001", "sh510300"],
            )
            self.assertEqual(
                [p.symbol for p in sort_positions(snap.positions, SortMode.DAILY_PNL, True)],
                ["sh600519", "sz000001", "sh510300"],
            )
            self.assertEqual(
                [p.symbol for p in sort_positions(snap.positions, SortMode.CHANGE_PCT, True)],
                ["sz000001", "sh600519", "sh510300"],
            )
            self.assertEqual(
                [p.symbol for p in sort_positions(snap.positions, SortMode.HOLDING_PNL, True)],
                ["sz000001", "sh600519", "sh510300"],
            )
            self.assertEqual(
                [p.symbol for p in sort_positions(snap.positions, SortMode.HOLDING_PNL_RATE, True)],
                ["sz000001", "sh600519", "sh510300"],
            )
            self.assertEqual(
                [p.symbol for p in sort_positions(snap.positions, SortMode.HOLDING_PNL_RATE, False)],
                ["sh510300", "sh600519", "sz000001"],
            )

            controller = UiController(visible_rows=3)
            controller.handle_key(KeyAction.JUMP_POSITIONS, snap)

            # 在第 0 行按 W(UP) 进入表头选择框
            controller.handle_key(KeyAction.UP, snap)
            self.assertTrue(controller.state.sort_header_focused)
            self.assertEqual(controller.state.sort_header_column, SortColumn.DAILY)

            # 中列(今日)按 Enter 执行 4 态循环：额▼ -> 额▲ -> %▼ -> %▲ -> 额▼
            controller.handle_key(KeyAction.ENTER, snap)
            self.assertEqual(
                (controller.state.sort_mode, controller.state.sort_descending),
                (SortMode.DAILY_PNL, False),
            )
            controller.handle_key(KeyAction.ENTER, snap)
            self.assertEqual(
                (controller.state.sort_mode, controller.state.sort_descending),
                (SortMode.CHANGE_PCT, True),
            )
            controller.handle_key(KeyAction.ENTER, snap)
            self.assertEqual(
                (controller.state.sort_mode, controller.state.sort_descending),
                (SortMode.CHANGE_PCT, False),
            )
            controller.handle_key(KeyAction.ENTER, snap)
            self.assertEqual(
                (controller.state.sort_mode, controller.state.sort_descending),
                (SortMode.DAILY_PNL, True),
            )

            # 右移到持仓列，按 3 次 Enter 切到持仓浮盈%降序，再按 I 键秒反转成升序
            controller.handle_key(KeyAction.RIGHT, snap)
            self.assertEqual(controller.state.sort_header_column, SortColumn.HOLDING)
            controller.handle_key(KeyAction.ENTER, snap)
            self.assertEqual(
                (controller.state.sort_mode, controller.state.sort_descending),
                (SortMode.HOLDING_PNL, True),
            )
            controller.handle_key(KeyAction.ENTER, snap)
            self.assertEqual(
                (controller.state.sort_mode, controller.state.sort_descending),
                (SortMode.HOLDING_PNL, False),
            )
            controller.handle_key(KeyAction.ENTER, snap)
            self.assertEqual(
                (controller.state.sort_mode, controller.state.sort_descending),
                (SortMode.HOLDING_PNL_RATE, True),
            )

            controller.handle_key(KeyAction.INVERT_SORT, snap)
            self.assertEqual(
                (controller.state.sort_mode, controller.state.sort_descending),
                (SortMode.HOLDING_PNL_RATE, False),
            )

            # 短按 BACK 退出表头聚焦并留在持仓页
            controller.handle_key(KeyAction.BACK, snap)
            self.assertFalse(controller.state.sort_header_focused)
            self.assertEqual(controller.state.active_view, UiView.POSITIONS)

            # 在列表态直按数字 9 切持仓%（已为升序 -> 切回降序），再按 5 切市值降序，再按 5 切市值升序
            controller.handle_key(KeyAction.DOWN, snap)
            self.assertEqual(controller.state.selected_index, 1)
            controller.handle_key(KeyAction.SORT_HOLDING_PNL_RATE, snap)
            self.assertEqual(
                (controller.state.sort_mode, controller.state.sort_descending),
                (SortMode.HOLDING_PNL_RATE, True),
            )
            self.assertEqual(controller.state.selected_index, 0)

            controller.handle_key(KeyAction.SORT_MARKET_VALUE, snap)
            self.assertEqual(
                (controller.state.sort_mode, controller.state.sort_descending),
                (SortMode.MARKET_VALUE, True),
            )
            controller.handle_key(KeyAction.SORT_MARKET_VALUE, snap)
            self.assertEqual(
                (controller.state.sort_mode, controller.state.sort_descending),
                (SortMode.MARKET_VALUE, False),
            )

            # 在列表深处按 O 一键进入表头且自动框选当前排序列(市值)，再按 O 退出保留原行，按 S 则回第 0 行
            controller.handle_key(KeyAction.DOWN, snap)
            controller.handle_key(KeyAction.CYCLE_SORT, snap)
            self.assertTrue(controller.state.sort_header_focused)
            self.assertEqual(controller.state.sort_header_column, SortColumn.MARKET_VALUE)

            telemetry = DeviceTelemetry(
                lan_ip="192.0.2.10",
                web_port=8080,
                battery_percent=92,
                memory_rss_mb=22.0,
                backlight_percent=80,
            )
            tui_focused = render_tui_frame(snap, controller.state, telemetry, service.get_metrics())
            self.assertIn("[市值▲]", tui_focused)
            rgb_focused = render_rgb_frame(snap, controller.state, telemetry, service.get_metrics())
            if rgb_focused is not None:
                self.assertEqual(len(rgb_focused), 320 * 170 * 3)

            controller.handle_key(KeyAction.DOWN, snap)
            self.assertFalse(controller.state.sort_header_focused)
            self.assertEqual(controller.state.selected_index, 0)

            # 升序状态下按 Enter 先进入 CHART，再按 Enter 进入 DETAIL 应精确打开排名第 0 的标（市值最小的 510300）
            controller.handle_key(KeyAction.ENTER, snap)
            self.assertEqual(controller.state.active_view, UiView.CHART)
            self.assertEqual(controller.active_chart_symbol(snap), "sh510300")
            controller.handle_key(KeyAction.ENTER, snap)
            self.assertEqual(controller.state.active_view, UiView.DETAIL)
            detail_tui = render_tui_frame(snap, controller.state, telemetry, service.get_metrics())
            self.assertIn("沪深300ETF", detail_tui)

            # 验证 CHART 周期优先级顺序(分时->日K->周K->月K->5m...)、上下切股(W/S)、均线(M)、列表分时(V)与风格(T)
            controller.handle_key(KeyAction.ENTER, snap)
            self.assertEqual(controller.state.active_view, UiView.CHART)
            p_eff = controller.handle_key(KeyAction.RIGHT, snap)
            self.assertEqual(controller.state.chart_period.value, "1D")
            self.assertEqual(p_eff.settings_patch, {"chart_default_period": "1D"})
            controller.handle_key(KeyAction.RIGHT, snap)
            self.assertEqual(controller.state.chart_period.value, "1W")
            controller.handle_key(KeyAction.RIGHT, snap)
            self.assertEqual(controller.state.chart_period.value, "1M")
            controller.handle_key(KeyAction.RIGHT, snap)
            self.assertEqual(controller.state.chart_period.value, "5m")

            controller.handle_key(KeyAction.DOWN, snap)
            self.assertEqual(controller.active_chart_symbol(snap), "sz000001")

            ma_eff = controller.handle_key(KeyAction.TOGGLE_MA, snap)
            self.assertFalse(controller.state.chart_show_ma)
            self.assertTrue(controller.state.chart_show_cost_line)
            self.assertEqual(ma_eff.settings_patch, {"chart_show_ma": False})

            style_eff = controller.handle_key(KeyAction.TOGGLE_UI_STYLE, snap)
            self.assertEqual(controller.resolve_ui_style(None), "pixel")
            self.assertEqual(style_eff.settings_patch, {"ui_style": "pixel"})

            controller.handle_key(KeyAction.BACK, snap)
            self.assertEqual(controller.state.active_view, UiView.POSITIONS)
            controller.handle_key(KeyAction.TOGGLE_LIST_STYLE, snap)
            self.assertTrue(controller.state.positions_sparkline_mode)

    def test_post_close_stale_badge_not_false_alarm(self) -> None:
        from carputer_stock.ui.renderer import _sync_badge
        from carputer_stock.domain.models import PortfolioSnapshot

        closed_snap = PortfolioSnapshot(
            generated_at="2026-11-27T18:00:00+08:00",
            trading_date="2026-11-27",
            session_state=MarketSessionState.POST_CLOSE,
            sync_health=SyncHealthState.HEALTHY,
            active_source="tencent",
            stale_seconds=50.0,
            total_asset=Decimal("10000"),
            total_market_value=Decimal("0"),
            cash_available=Decimal("10000"),
            cash_frozen=Decimal("0"),
            position_ratio=Decimal("0"),
            daily_pnl=Decimal("0"),
            daily_pnl_rate=Decimal("0"),
            total_holding_pnl=Decimal("0"),
            total_holding_pnl_rate=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            total_cum_pnl=Decimal("0"),
            positions=(),
        )
        label, is_warn = _sync_badge(closed_snap, stale_warn_seconds=20.0, idle_poll_seconds=60.0)
        self.assertFalse(is_warn)
        self.assertNotIn("陈旧", label)

    def test_backlight_takeover_off_by_default_and_configurable(self) -> None:
        from carputer_stock.domain.models import PortfolioSnapshot, RuntimeSettings

        snap = PortfolioSnapshot(
            generated_at="2026-11-27T18:00:00+08:00",
            trading_date="2026-11-27",
            session_state=MarketSessionState.POST_CLOSE,
            sync_health=SyncHealthState.HEALTHY,
            active_source="tencent",
            stale_seconds=0.0,
            total_asset=Decimal("0"),
            total_market_value=Decimal("0"),
            cash_available=Decimal("0"),
            cash_frozen=Decimal("0"),
            position_ratio=Decimal("0"),
            daily_pnl=Decimal("0"),
            daily_pnl_rate=Decimal("0"),
            total_holding_pnl=Decimal("0"),
            total_holding_pnl_rate=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            total_cum_pnl=Decimal("0"),
            positions=(),
        )
        # 默认不接管系统背光（即便系统运行时间很大也不改动）
        controller = UiController(visible_rows=3, initial_monotonic=10000.0)
        default_settings = RuntimeSettings()
        self.assertFalse(default_settings.backlight_takeover)
        self.assertIsNone(controller.evaluate_power_saving(MarketSessionState.POST_CLOSE, 10500.0, default_settings))

        # 用户显式开启接管后：首次应用正常亮度，达到超时后才调暗，按键立即唤醒
        enabled = RuntimeSettings(
            backlight_takeover=True,
            backlight_active_percent=85,
            backlight_dim_percent=10,
            backlight_idle_timeout_seconds=120,
        )
        self.assertEqual(controller.evaluate_power_saving(MarketSessionState.POST_CLOSE, 10500.0, enabled), 85)
        self.assertIsNone(controller.evaluate_power_saving(MarketSessionState.POST_CLOSE, 10560.0, enabled))
        self.assertEqual(controller.evaluate_power_saving(MarketSessionState.POST_CLOSE, 10630.0, enabled), 10)
        wake = controller.handle_key(KeyAction.RIGHT, snap, now_monotonic=10635.0, settings=enabled)
        self.assertEqual(wake.new_backlight_percent, 85)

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

        # 长按满 1.5s -> 退出回 APPLaunch，松开不再误发返回；验证中途进度条比例
        self.assertIsNone(tracker.on_esc_event(1, 20.0))
        self.assertIsNone(tracker.hold_progress(20.1))
        progress_mid = tracker.hold_progress(20.75)
        self.assertIsNotNone(progress_mid)
        assert progress_mid is not None
        self.assertAlmostEqual(progress_mid, 0.5, places=2)
        self.assertIsNone(tracker.poll_timeout(21.0))
        self.assertEqual(tracker.poll_timeout(21.6), KeyAction.QUIT)
        self.assertIsNone(tracker.on_esc_event(0, 21.8))

    def test_intraday_cleared_position_still_fetches_prev_close_for_daily_pnl(self) -> None:
        """当日清仓的昨仓标的必须继续拉取行情以获取昨收价，避免当日盈亏回退均价。"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            metrics = MetricsRegistry()
            store = LedgerStore(root / "ledger.json", root / "backups", metrics=metrics)
            fixed_now = datetime(2026, 11, 27, 14, 30, tzinfo=CHINA_TZ)
            service = PortfolioService(store=store, metrics=metrics, clock=lambda: fixed_now)

            service.calibrate_snapshot(
                cash_available_raw="10000",
                cash_frozen_raw="0",
                positions_input=[
                    {
                        "symbol": "002261",
                        "name": "拓维信息",
                        "quantity": 1900,
                        "avg_cost_price": "20.4976",
                        "prev_close_quantity": 1900,
                    }
                ],
            )
            # 当日全部清仓
            sell_res = service.record_trade(
                raw_symbol="002261",
                side_str="SELL",
                quantity=1900,
                price_raw="21.880",
                fee_override_raw="30.16",
            )
            self.assertTrue(sell_res.ok)

            # 即便 quantity == 0，因为 prev_close_quantity == 1900，仍须在行情追踪列表中
            self.assertIn("sz002261", service.get_tracked_symbols())

            provider = _FakeProvider(
                "tencent",
                quotes={
                    "sz002261": Quote(
                        symbol="sz002261",
                        name="拓维信息",
                        last_price=Decimal("23.06"),
                        prev_close=Decimal("20.96"),
                        source="tencent",
                    )
                },
            )
            sync = MarketSyncService(
                portfolio_service=service,
                providers=[provider],
                metrics=metrics,
                clock=lambda: fixed_now,
            )
            self.assertTrue(sync.poll_once())
            snap = service.get_snapshot()
            # (21.880 - 20.96) * 1900 - 30.16 = 1748.00 - 30.16 = 1717.84
            self.assertEqual(snap.daily_pnl, Decimal("1717.84"))

    def test_calibration_keeps_day_close_until_atomic_rollover(self) -> None:
        """清仓后反复校准/重启不丢昨仓与已实现；次日首个请求若是校准，只归档一次。"""
        from carputer_stock.infra.sqlite_store import SqliteLedgerStore

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            store = SqliteLedgerStore(root / "ledger.db", root / "backups")
            now = datetime(2026, 11, 26, 13, 0, tzinfo=CHINA_TZ)
            service = PortfolioService(store, MetricsRegistry(), clock=lambda: now)
            position = {"symbol": "600000", "quantity": 100, "avg_cost_price": "8"}
            self.assertTrue(service.calibrate_snapshot("1000", "0", [position]).ok)
            quotes = {"sh600000": Quote("sh600000", "测试股", Decimal("9"), Decimal("10"))}
            service.update_quotes(quotes, "test")
            self.assertTrue(service.record_trade("600000", "SELL", 100, "9", fee_override_raw="2").ok)
            for rows in ([], [{"symbol": "600000", "quantity": 0}], []):
                self.assertTrue(service.calibrate_snapshot("1898", "0", rows).ok)
                service = PortfolioService(store, MetricsRegistry(), clock=lambda: now)
                snap = service.update_quotes(quotes, "test")
                self.assertEqual(snap.daily_pnl, Decimal("-102"))
                self.assertEqual(snap.total_realized_pnl, Decimal("98"))
                self.assertFalse(snap.positions)
                self.assertIn("sh600000", service.get_tracked_symbols())
                self.assertEqual(len(store.load().intraday_trades), 1)

            now = datetime(2026, 11, 27, 9, 0, tzinfo=CHINA_TZ)
            for _ in range(2):
                self.assertTrue(service.calibrate_snapshot("1898", "0", []).ok)
                service = PortfolioService(store, MetricsRegistry(), clock=lambda: now)
                self.assertEqual(service.get_snapshot().daily_pnl, Decimal("0"))
                self.assertEqual(service.get_snapshot().total_realized_pnl, Decimal("98"))
            ledger = store.load()
            trades, archived = store.load_all_trades_and_archived(ledger)
            self.assertFalse(ledger.positions)
            self.assertEqual(len(trades), 1)
            self.assertEqual([(day, pos.symbol) for day, pos in archived], [("2026-11-26", "sh600000")])

    def test_calibrate_intraday_round_trip_and_rebuy(self) -> None:
        """日内买入又卖清时昨仓为零；校准后重新买入同标的不重复持仓或累计落袋。"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            store = LedgerStore(root / "ledger.json", root / "backups")
            now = datetime(2026, 11, 26, 13, 0, tzinfo=CHINA_TZ)
            service = PortfolioService(store, MetricsRegistry(), clock=lambda: now)
            self.assertTrue(service.calibrate_snapshot("2000", "0", []).ok)
            self.assertTrue(service.record_trade("600000", "BUY", 100, "8", fee_override_raw="1").ok)
            self.assertTrue(service.record_trade("600000", "SELL", 100, "9", fee_override_raw="1").ok)
            self.assertTrue(service.calibrate_snapshot("2098", "0", []).ok)
            self.assertEqual(service.get_snapshot().daily_pnl, Decimal("98"))
            self.assertTrue(service.record_trade("600000", "BUY", 100, "9", fee_override_raw="0").ok)
            rows = [{"symbol": "600000", "quantity": 100, "avg_cost_price": "9"}]
            self.assertTrue(service.calibrate_snapshot("1198", "0", rows).ok)
            ledger = store.load()
            self.assertEqual([(pos.quantity, pos.prev_close_quantity) for pos in ledger.positions], [(100, 0)])
            self.assertEqual(service.get_snapshot().total_realized_pnl, Decimal("98"))
            self.assertEqual(service.get_snapshot().daily_pnl, Decimal("98"))

    @unittest.skipIf(sys.platform == "win32", "evdev 的文件描述符语义仅适用于 POSIX")
    def test_evdev_read_skips_syn_msc_and_keyup_without_spurious_none(self) -> None:
        """验证单次按键伴随的 EV_MSC/EV_SYN/松键事件会在内部跳过，不阻塞连按响应。"""
        import os
        from carputer_stock.platform.linux_zero import (
            LinuxZeroPlatformBackend,
            _EVDEV_EVENT_STRUCT,
        )

        read_fd, write_fd = os.pipe()
        os.set_blocking(read_fd, False)
        backend = LinuxZeroPlatformBackend.__new__(LinuxZeroPlatformBackend)
        backend._evdev_fd = read_fd
        backend._terminal_fallback = None
        backend._esc_tracker = EscHoldTracker()
        backend._text_input_mode = False
        try:
            # 模拟快速连按 S 两次：每次包含 EV_MSC(4) + EV_KEY down(1) + EV_SYN(0) + EV_KEY up(0) + EV_SYN(0)
            events = b"".join(
                [
                    _EVDEV_EVENT_STRUCT.pack(0, 0, 4, 4, 31),
                    _EVDEV_EVENT_STRUCT.pack(0, 0, 1, 31, 1),
                    _EVDEV_EVENT_STRUCT.pack(0, 0, 0, 0, 0),
                    _EVDEV_EVENT_STRUCT.pack(0, 0, 1, 31, 0),
                    _EVDEV_EVENT_STRUCT.pack(0, 0, 0, 0, 0),
                    _EVDEV_EVENT_STRUCT.pack(0, 0, 4, 4, 31),
                    _EVDEV_EVENT_STRUCT.pack(0, 0, 1, 31, 1),
                    _EVDEV_EVENT_STRUCT.pack(0, 0, 0, 0, 0),
                ]
            )
            os.write(write_fd, events)
            self.assertEqual(backend.read_key_nonblocking(timeout_seconds=0.05), KeyAction.DOWN)
            self.assertEqual(backend.read_key_nonblocking(timeout_seconds=0.0), KeyAction.DOWN)
            self.assertIsNone(backend.read_key_nonblocking(timeout_seconds=0.0))
        finally:
            os.close(read_fd)
            os.close(write_fd)

    def test_screen_idle_auto_off_and_schedule_wake_sleep(self) -> None:
        """验证无操作自动关屏、开盘前定时亮屏、盘后定时息屏、周末不误亮及按键唤醒。"""
        from carputer_stock.domain.models import PortfolioSnapshot, RuntimeSettings

        snap = PortfolioSnapshot(
            generated_at="2026-11-30T15:30:00+08:00",
            trading_date="2026-11-30",
            session_state=MarketSessionState.POST_CLOSE,
            sync_health=SyncHealthState.HEALTHY,
            active_source="tencent",
            stale_seconds=0.0,
            total_asset=Decimal("0"),
            total_market_value=Decimal("0"),
            cash_available=Decimal("0"),
            cash_frozen=Decimal("0"),
            position_ratio=Decimal("0"),
            daily_pnl=Decimal("0"),
            daily_pnl_rate=Decimal("0"),
            total_holding_pnl=Decimal("0"),
            total_holding_pnl_rate=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            total_cum_pnl=Decimal("0"),
            positions=(),
        )

        # 配置解析校验：规范化 HH:MM 并拒绝非法/相同时间
        parsed = RuntimeSettings.from_dict(
            {
                "screen_off_idle_seconds": 300,
                "screen_schedule_enabled": True,
                "screen_wake_time": "9:10",
                "screen_sleep_time": "15:30",
                "screen_schedule_trading_days_only": True,
                "backlight_active_percent": 75,
            }
        )
        self.assertEqual(parsed.screen_wake_time, "09:10")
        self.assertEqual(parsed.screen_sleep_time, "15:30")
        with self.assertRaises(ValueError):
            RuntimeSettings.from_dict({"screen_wake_time": "09:10", "screen_sleep_time": "09:10"})
        with self.assertRaises(ValueError):
            RuntimeSettings.from_dict({"screen_off_idle_seconds": 10})

        controller = UiController(visible_rows=3, initial_monotonic=1000.0)
        mon_0915 = datetime(2026, 11, 30, 9, 15, tzinfo=CHINA_TZ)
        mon_1520 = datetime(2026, 11, 30, 15, 20, tzinfo=CHINA_TZ)
        mon_1530 = datetime(2026, 11, 30, 15, 30, tzinfo=CHINA_TZ)
        mon_2005 = datetime(2026, 11, 30, 20, 5, tzinfo=CHINA_TZ)
        sat_0915 = datetime(2026, 12, 5, 9, 15, tzinfo=CHINA_TZ)
        tue_0910 = datetime(2026, 12, 1, 9, 10, tzinfo=CHINA_TZ)

        # 交易日定时窗内(09:10~15:30)即使超过 300s 无操作也保持常亮
        self.assertIsNone(
            controller.evaluate_power_saving(MarketSessionState.TRADING, 1000.0, parsed, now_dt=mon_0915)
        )
        self.assertIsNone(
            controller.evaluate_power_saving(MarketSessionState.POST_CLOSE, 1500.0, parsed, now_dt=mon_1520)
        )
        self.assertFalse(controller.state.is_screen_off)

        # 15:30 离开定时亮屏窗口 -> 自动关屏 (0%)
        self.assertEqual(
            controller.evaluate_power_saving(MarketSessionState.POST_CLOSE, 1600.0, parsed, now_dt=mon_1530),
            0,
        )
        self.assertTrue(controller.state.is_screen_off)

        # 盘后手动按任意键 -> 立即唤醒回 75%，5 分钟无操作后再次自动息屏
        wake_effect = controller.handle_key(KeyAction.RIGHT, snap, now_monotonic=2000.0, settings=parsed)
        self.assertEqual(wake_effect.new_backlight_percent, 75)
        self.assertFalse(controller.state.is_screen_off)
        self.assertIsNone(
            controller.evaluate_power_saving(MarketSessionState.POST_CLOSE, 2100.0, parsed, now_dt=mon_2005)
        )
        self.assertEqual(
            controller.evaluate_power_saving(MarketSessionState.POST_CLOSE, 2305.0, parsed, now_dt=mon_2005),
            0,
        )
        self.assertTrue(controller.state.is_screen_off)

        # 周六 09:15（非交易日）不自动亮屏
        self.assertIsNone(
            controller.evaluate_power_saving(MarketSessionState.CLOSED_WEEKEND, 3000.0, parsed, now_dt=sat_0915)
        )
        self.assertTrue(controller.state.is_screen_off)

        # 次交易日周二 09:10 -> 开盘前自动亮屏回 75%
        self.assertEqual(
            controller.evaluate_power_saving(MarketSessionState.PRE_OPEN, 4000.0, parsed, now_dt=tue_0910),
            75,
        )
        self.assertFalse(controller.state.is_screen_off)

    def test_backlight_takeover_does_not_wake_at_midnight_or_outside_schedule(self) -> None:
        """回归测试：盘前零点不解除调暗，定时开关屏窗口外也不因盘后调暗误亮屏。"""
        from carputer_stock.domain.models import RuntimeSettings

        # 场景 1：仅开启盘后调暗，零点 PRE_OPEN 保持调暗，直到 09:15 集合竞价才恢复亮度
        takeover_only = RuntimeSettings(
            backlight_takeover=True,
            backlight_active_percent=80,
            backlight_dim_percent=15,
            backlight_idle_timeout_seconds=300,
            screen_schedule_enabled=False,
        )
        ctrl = UiController(visible_rows=3, initial_monotonic=1000.0)
        self.assertEqual(ctrl.evaluate_power_saving(MarketSessionState.CLOSED_WEEKEND, 1000.0, takeover_only), 80)
        self.assertEqual(ctrl.evaluate_power_saving(MarketSessionState.CLOSED_WEEKEND, 1305.0, takeover_only), 15)
        self.assertTrue(ctrl.state.is_auto_dimmed)
        self.assertIsNone(ctrl.evaluate_power_saving(MarketSessionState.PRE_OPEN, 1400.0, takeover_only))
        self.assertTrue(ctrl.state.is_auto_dimmed)
        self.assertEqual(ctrl.evaluate_power_saving(MarketSessionState.CALL_AUCTION, 1500.0, takeover_only), 80)
        self.assertFalse(ctrl.state.is_auto_dimmed)

        # 场景 2：同时开启定时开关屏（09:30~15:30）与盘后调暗，窗口外不主动亮屏，进窗才亮
        combined = RuntimeSettings(
            backlight_takeover=True,
            backlight_active_percent=80,
            backlight_dim_percent=15,
            backlight_idle_timeout_seconds=300,
            screen_off_idle_seconds=0,
            screen_schedule_enabled=True,
            screen_wake_time="09:30",
            screen_sleep_time="15:30",
            screen_schedule_trading_days_only=True,
        )
        ctrl2 = UiController(visible_rows=3, initial_monotonic=1000.0)
        sun_2350 = datetime(2026, 12, 6, 23, 50, tzinfo=CHINA_TZ)
        sun_2356 = datetime(2026, 12, 6, 23, 56, tzinfo=CHINA_TZ)
        mon_0000 = datetime(2026, 12, 7, 0, 0, tzinfo=CHINA_TZ)
        mon_0915 = datetime(2026, 12, 7, 9, 15, tzinfo=CHINA_TZ)
        mon_0930 = datetime(2026, 12, 7, 9, 30, tzinfo=CHINA_TZ)

        # 窗口外首次接管不拉亮
        self.assertIsNone(
            ctrl2.evaluate_power_saving(MarketSessionState.CLOSED_WEEKEND, 1000.0, combined, now_dt=sun_2350)
        )
        # 超时后调暗
        self.assertEqual(
            ctrl2.evaluate_power_saving(MarketSessionState.CLOSED_WEEKEND, 1360.0, combined, now_dt=sun_2356),
            15,
        )
        self.assertTrue(ctrl2.state.is_auto_dimmed)
        # 周一 00:00 PRE_OPEN 保持调暗，不误亮
        self.assertIsNone(
            ctrl2.evaluate_power_saving(MarketSessionState.PRE_OPEN, 1600.0, combined, now_dt=mon_0000)
        )
        self.assertTrue(ctrl2.state.is_auto_dimmed)
        # 周一 09:15 集合竞价但仍在 09:30 定时窗外，仍不提前亮屏
        self.assertIsNone(
            ctrl2.evaluate_power_saving(MarketSessionState.CALL_AUCTION, 2000.0, combined, now_dt=mon_0915)
        )
        self.assertTrue(ctrl2.state.is_auto_dimmed)
        # 周一 09:30 进入定时窗口，准时亮屏至 80%
        self.assertEqual(
            ctrl2.evaluate_power_saving(MarketSessionState.TRADING, 2900.0, combined, now_dt=mon_0930),
            80,
        )
        self.assertFalse(ctrl2.state.is_auto_dimmed)
        self.assertFalse(ctrl2.state.is_screen_off)

    def test_midday_break_dims_without_screen_off_and_post_close_auto_off(self) -> None:
        """验证午间休盘仅变暗不关屏、下午复亮、收盘后打开前台按无操作时间自动关屏及可关保护。"""
        from carputer_stock.domain.models import RuntimeSettings

        settings = RuntimeSettings(
            screen_schedule_enabled=True,
            screen_wake_time="09:10",
            screen_sleep_time="15:30",
            screen_schedule_trading_days_only=True,
            screen_schedule_keep_on=True,
            screen_off_idle_seconds=180,
            backlight_takeover=True,
            backlight_active_percent=80,
            backlight_dim_percent=15,
            backlight_idle_timeout_seconds=60,
        )
        ctrl = UiController(visible_rows=3, initial_monotonic=1000.0)
        mon_1000 = datetime(2026, 12, 7, 10, 0, tzinfo=CHINA_TZ)
        mon_1140 = datetime(2026, 12, 7, 11, 40, tzinfo=CHINA_TZ)
        mon_1301 = datetime(2026, 12, 7, 13, 1, tzinfo=CHINA_TZ)
        mon_2200 = datetime(2026, 12, 7, 22, 0, tzinfo=CHINA_TZ)

        # 上午盘中：应用正常亮度，超 180s 也不关屏、不变暗
        self.assertEqual(
            ctrl.evaluate_power_saving(MarketSessionState.TRADING, 1000.0, settings, now_dt=mon_1000),
            80,
        )
        self.assertIsNone(
            ctrl.evaluate_power_saving(MarketSessionState.TRADING, 1300.0, settings, now_dt=mon_1000)
        )
        self.assertFalse(ctrl.state.is_auto_dimmed)
        self.assertFalse(ctrl.state.is_screen_off)

        # 午间休盘：达到调暗超时自动变暗到 15%，即便超过无操作关屏时长也不关屏
        self.assertEqual(
            ctrl.evaluate_power_saving(MarketSessionState.MIDDAY_BREAK, 1360.0, settings, now_dt=mon_1140),
            15,
        )
        self.assertTrue(ctrl.state.is_auto_dimmed)
        self.assertFalse(ctrl.state.is_screen_off)
        self.assertIsNone(
            ctrl.evaluate_power_saving(MarketSessionState.MIDDAY_BREAK, 2000.0, settings, now_dt=mon_1140)
        )
        self.assertFalse(ctrl.state.is_screen_off)

        # 下午开盘：自动从午休调暗恢复到正常亮度 80%
        self.assertEqual(
            ctrl.evaluate_power_saving(MarketSessionState.TRADING, 2100.0, settings, now_dt=mon_1301),
            80,
        )
        self.assertFalse(ctrl.state.is_auto_dimmed)
        self.assertFalse(ctrl.state.is_screen_off)

        # 午休保护兜底：即便 dim_percent 误设为 0，在开屏不关屏保护窗内也保底不写 0
        dim_zero_settings = RuntimeSettings.from_dict({**settings.to_dict(), "backlight_dim_percent": 0})
        ctrl_dim_guard = UiController(visible_rows=3, initial_monotonic=3000.0)
        self.assertEqual(
            ctrl_dim_guard.evaluate_power_saving(
                MarketSessionState.MIDDAY_BREAK, 3000.0, dim_zero_settings, now_dt=mon_1140
            ),
            80,
        )
        dim_level = ctrl_dim_guard.evaluate_power_saving(
            MarketSessionState.MIDDAY_BREAK, 3070.0, dim_zero_settings, now_dt=mon_1140
        )
        self.assertIsNotNone(dim_level)
        self.assertGreaterEqual(dim_level, 5)
        self.assertFalse(ctrl_dim_guard.state.is_screen_off)

        # 收盘后新开前台应用（22:00）：先按 60s 调暗，满 180s 自动关屏 (0%)
        ctrl_after_close = UiController(visible_rows=3, initial_monotonic=5000.0)
        self.assertIsNone(
            ctrl_after_close.evaluate_power_saving(
                MarketSessionState.POST_CLOSE, 5000.0, settings, now_dt=mon_2200
            )
        )
        self.assertEqual(
            ctrl_after_close.evaluate_power_saving(
                MarketSessionState.POST_CLOSE, 5065.0, settings, now_dt=mon_2200
            ),
            15,
        )
        self.assertFalse(ctrl_after_close.state.is_screen_off)
        self.assertEqual(
            ctrl_after_close.evaluate_power_saving(
                MarketSessionState.POST_CLOSE, 5185.0, settings, now_dt=mon_2200
            ),
            0,
        )
        self.assertTrue(ctrl_after_close.state.is_screen_off)
        self.assertFalse(ctrl_after_close.state.is_auto_dimmed)

        # 关闭“开屏时段不关屏”后，即便在 09:10~15:30 窗口内无操作满 180s 也正常自动关屏
        allow_off_in_window = RuntimeSettings.from_dict({**settings.to_dict(), "screen_schedule_keep_on": False})
        ctrl_no_keep = UiController(visible_rows=3, initial_monotonic=7000.0)
        self.assertEqual(
            ctrl_no_keep.evaluate_power_saving(
                MarketSessionState.TRADING, 7000.0, allow_off_in_window, now_dt=mon_1000
            ),
            80,
        )
        self.assertEqual(
            ctrl_no_keep.evaluate_power_saving(
                MarketSessionState.TRADING, 7185.0, allow_off_in_window, now_dt=mon_1000
            ),
            0,
        )
        self.assertTrue(ctrl_no_keep.state.is_screen_off)

    def test_zeropower_screen_guard_lifecycle_and_crash_recovery(self) -> None:
        """验证 ZeroPower screen_timeout 的原子接管、退出恢复、崩溃/重启兜底及用户改值保护。"""
        from carputer_stock.platform.zeropower import (
            ZeroPowerScreenGuard,
            read_screen_timeout,
            resolve_zeropower_config_path,
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            conf_path = root / "zeropower" / "power.conf"
            lease_path = root / "data" / "zeropower_takeover.json"

            # 1. XDG_CONFIG_HOME 路径解析与缺失配置安全无操作
            resolved = resolve_zeropower_config_path(env={"XDG_CONFIG_HOME": str(root)})
            self.assertEqual(resolved, conf_path)
            guard_missing = ZeroPowerScreenGuard(
                lease_path=lease_path,
                power_conf_path=conf_path,
                owner_pid=4001,
                boot_id_provider=lambda: "boot-1",
                pid_alive_checker=lambda _pid: True,
            )
            self.assertFalse(guard_missing.sync_takeover(True))
            self.assertFalse(lease_path.exists())

            # 2. screen_timeout=0 时不改文件、不写租约
            conf_path.parent.mkdir(parents=True, exist_ok=True)
            base_conf = (
                "# ZeroPower: options for zeropowerd (changed from the app)\n"
                "idle_audio=on\n"
                "screen_timeout=0\n"
                "desktop_unplug=0\n"
            )
            conf_path.write_text(base_conf, encoding="utf-8")
            guard_zero = ZeroPowerScreenGuard(
                lease_path=lease_path,
                power_conf_path=conf_path,
                owner_pid=4001,
                boot_id_provider=lambda: "boot-1",
                pid_alive_checker=lambda _pid: True,
            )
            self.assertFalse(guard_zero.sync_takeover(True))
            self.assertFalse(lease_path.exists())

            # 3. 正常接管 300s -> 0s，保留其他配置，释放时恢复 300s
            conf_with_timeout = base_conf.replace("screen_timeout=0", "screen_timeout=300")
            conf_path.write_text(conf_with_timeout, encoding="utf-8")
            guard = ZeroPowerScreenGuard(
                lease_path=lease_path,
                power_conf_path=conf_path,
                owner_pid=4001,
                boot_id_provider=lambda: "boot-1",
                pid_alive_checker=lambda pid: pid == 4001,
            )
            self.assertTrue(guard.sync_takeover(True))
            self.assertTrue(guard.is_holding)
            self.assertEqual(read_screen_timeout(conf_path.read_text(encoding="utf-8")), 0)
            self.assertIn("idle_audio=on", conf_path.read_text(encoding="utf-8"))
            self.assertTrue(lease_path.exists())

            # 关闭接管开关立即恢复原值
            self.assertFalse(guard.sync_takeover(False))
            self.assertFalse(guard.is_holding)
            self.assertEqual(read_screen_timeout(conf_path.read_text(encoding="utf-8")), 300)
            self.assertFalse(lease_path.exists())

            # 4. 模拟前台崩溃：后台守护巡检在进程存活时不动，进程死亡后自动恢复 300s
            self.assertTrue(guard.acquire())
            self.assertEqual(read_screen_timeout(conf_path.read_text(encoding="utf-8")), 0)
            daemon_guard_alive = ZeroPowerScreenGuard(
                lease_path=lease_path,
                power_conf_path=conf_path,
                owner_pid=9000,
                boot_id_provider=lambda: "boot-1",
                pid_alive_checker=lambda pid: pid == 4001,
            )
            self.assertFalse(daemon_guard_alive.recover_stale_lease())
            self.assertEqual(read_screen_timeout(conf_path.read_text(encoding="utf-8")), 0)

            daemon_guard_dead = ZeroPowerScreenGuard(
                lease_path=lease_path,
                power_conf_path=conf_path,
                owner_pid=9000,
                boot_id_provider=lambda: "boot-1",
                pid_alive_checker=lambda _pid: False,
            )
            self.assertTrue(daemon_guard_dead.recover_stale_lease())
            self.assertEqual(read_screen_timeout(conf_path.read_text(encoding="utf-8")), 300)
            self.assertFalse(lease_path.exists())

            # 5. 模拟断电重启（boot_id 变化，即使 PID 被复用）与新前台继承原值 300s
            self.assertTrue(guard.acquire())
            daemon_after_reboot = ZeroPowerScreenGuard(
                lease_path=lease_path,
                power_conf_path=conf_path,
                owner_pid=9000,
                boot_id_provider=lambda: "boot-2",
                pid_alive_checker=lambda _pid: True,
            )
            self.assertTrue(daemon_after_reboot.recover_stale_lease())
            self.assertEqual(read_screen_timeout(conf_path.read_text(encoding="utf-8")), 300)

            # 6. 前台崩溃后尚未被后台恢复，新前台再次接管应继承原值 300s 而非 0s
            self.assertTrue(guard.acquire())
            next_fg = ZeroPowerScreenGuard(
                lease_path=lease_path,
                power_conf_path=conf_path,
                owner_pid=4002,
                boot_id_provider=lambda: "boot-1",
                pid_alive_checker=lambda pid: pid == 4002,
            )
            self.assertTrue(next_fg.acquire())
            self.assertTrue(next_fg.release())
            self.assertEqual(read_screen_timeout(conf_path.read_text(encoding="utf-8")), 300)

            # 7. 若用户在运行期间手动把 power.conf 改为 120s，释放时不覆盖用户新值
            self.assertTrue(next_fg.acquire())
            conf_path.write_text(
                base_conf.replace("screen_timeout=0", "screen_timeout=120"),
                encoding="utf-8",
            )
            self.assertFalse(next_fg.release())
            self.assertEqual(read_screen_timeout(conf_path.read_text(encoding="utf-8")), 120)
            self.assertFalse(lease_path.exists())

    def test_dual_style_rgb_and_chart_rendering(self) -> None:
        """验证 terminal 与 pixel 双风格对走势图、估值详情、Sparkline 与长按退出条均可正常渲染。"""
        from carputer_stock.domain.models import (
            ChartPeriod,
            ChartSnapshot,
            IntradayPoint,
            KlineBar,
            MarketCacheStats,
            SparklineSnapshot,
            UiStyle,
        )
        from carputer_stock.ui.controller import UiState

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            metrics = MetricsRegistry()
            store = LedgerStore(root / "ledger.json", root / "backups", metrics=metrics)
            fixed_now = datetime(2026, 12, 2, 14, 30, tzinfo=CHINA_TZ)
            service = PortfolioService(store=store, metrics=metrics, clock=lambda: fixed_now)
            service.calibrate_snapshot(
                cash_available_raw="20000",
                cash_frozen_raw="0",
                positions_input=[
                    {"symbol": "600519", "name": "贵州茅台", "quantity": 50, "avg_cost_price": "1420"},
                ],
            )
            service.add_watchlist_items("default", [{"symbol": "510300", "name": "沪深300ETF"}])
            service.update_quotes(
                {
                    "sh600519": Quote(
                        "sh600519",
                        "贵州茅台",
                        Decimal("1481.78"),
                        Decimal("1458.00"),
                        Decimal("1464.50"),
                        Decimal("1494.74"),
                        Decimal("1462.00"),
                        source="tencent",
                        pe_dynamic=Decimal("21.55"),
                        pe_static=Decimal("22.50"),
                        pe_ttm=Decimal("22.55"),
                        pb=Decimal("6.83"),
                        total_market_cap=Decimal("18523.46"),
                        turnover_rate=Decimal("0.32"),
                    ),
                    "sh510300": Quote(
                        "sh510300",
                        "沪深300ETF",
                        Decimal("4.151"),
                        Decimal("4.179"),
                        source="tencent",
                        turnover_rate=Decimal("1.86"),
                    ),
                },
                source_name="tencent",
                health_state=SyncHealthState.HEALTHY,
            )
            snap = service.get_snapshot()
            telemetry = DeviceTelemetry("192.0.2.10", 8080, 90, 32.0, 80)
            intraday_chart = ChartSnapshot(
                symbol="sh600519",
                name="贵州茅台",
                period=ChartPeriod.INTRADAY,
                trading_date="2026-12-02",
                prev_close=Decimal("1458.00"),
                intraday_points=(
                    IntradayPoint("09:30", Decimal("1464.50"), Decimal("1464.50"), Decimal("100")),
                    IntradayPoint("14:30", Decimal("1481.78"), Decimal("1475.10"), Decimal("200")),
                ),
                cache_hit=True,
                fetched_at="14:30:00",
            )
            kline_chart = ChartSnapshot(
                symbol="sh600519",
                name="贵州茅台",
                period=ChartPeriod.D1,
                trading_date="2026-12-02",
                prev_close=Decimal("1458.00"),
                bars=(
                    KlineBar(
                        "2026-12-01",
                        Decimal("1450"),
                        Decimal("1465"),
                        Decimal("1442"),
                        Decimal("1458"),
                        Decimal("30000"),
                    ),
                    KlineBar(
                        "2026-12-02",
                        Decimal("1464"),
                        Decimal("1494"),
                        Decimal("1462"),
                        Decimal("1481.78"),
                        Decimal("39828"),
                    ),
                ),
                ma5=(None, None),
                ma10=(None, None),
                ma20=(None, None),
                cache_hit=True,
                fetched_at="14:30:00",
            )
            sparks = {
                "sh600519": SparklineSnapshot(
                    "sh600519",
                    "2026-12-02",
                    Decimal("1458.00"),
                    (("09:30", Decimal("1464.50")), ("14:30", Decimal("1481.78"))),
                ),
            }
            stats = MarketCacheStats("data/market_cache.db", 102400, 2, 120, 480, 10, 2)

            frames_by_style: dict[str, bytes] = {}
            for style in (UiStyle.TERMINAL.value, UiStyle.PIXEL.value):
                for state, c_snap, esc_p in (
                    (UiState(active_view=UiView.HOME), None, 0.5),
                    (UiState(active_view=UiView.POSITIONS, positions_sparkline_mode=True), None, None),
                    (UiState(active_view=UiView.WATCHLIST), None, None),
                    (UiState(active_view=UiView.CHART, chart_period=ChartPeriod.INTRADAY), intraday_chart, None),
                    (UiState(active_view=UiView.CHART, chart_period=ChartPeriod.D1), kline_chart, None),
                    (UiState(active_view=UiView.DETAIL, detail_page=1), None, None),
                    (UiState(active_view=UiView.WATCHLIST_DETAIL), None, None),
                    (UiState(active_view=UiView.STATUS), None, None),
                ):
                    rgb = render_rgb_frame(
                        snapshot=snap,
                        ui_state=state,
                        telemetry=telemetry,
                        metrics=service.get_metrics(),
                        ui_style=style,
                        chart_snapshot=c_snap,
                        sparklines=sparks,
                        cache_stats=stats,
                        esc_hold_progress=esc_p,
                    )
                    if rgb is not None:
                        self.assertEqual(len(rgb), 320 * 170 * 3)
                        if state.active_view == UiView.HOME:
                            frames_by_style[style] = rgb

            if len(frames_by_style) == 2:
                self.assertNotEqual(frames_by_style["terminal"], frames_by_style["pixel"])

    def test_intraday_zoom_tracks_live_and_pins_history(self) -> None:
        """午休不占横轴；新分钟跟随到右端，历史窗口固定，开盘及全天边界可复位。"""
        from carputer_stock.ui.controller import IntradayViewport

        viewport = IntradayViewport()
        for _ in range(3):
            viewport = viewport.after_key(KeyAction.CHART_ZOOM_IN, 139)
        self.assertEqual(viewport.bounds(139), (109, 139))
        self.assertEqual(viewport.bounds(140), (110, 140))
        historical = viewport.after_key(KeyAction.CHART_PAN_LEFT, 140)
        self.assertEqual(historical.bounds(145), (103, 133))
        live = historical.after_key(KeyAction.CHART_PAN_RIGHT, 140)
        self.assertEqual(live.bounds(145), (115, 145))
        self.assertEqual(live.bounds(2), (0, 30))
        self.assertEqual(live.after_key(KeyAction.CHART_VIEW_RESET, 145).bounds(145), (0, 240))

    def test_intraday_zoom_axis_uses_only_visible_lines(self) -> None:
        """旧高价与昨日收盘均在窗外；M 切换后只有可见均线能扩展纵轴。"""
        from unittest.mock import Mock, patch

        from carputer_stock.domain.models import ChartPeriod, ChartSnapshot, IntradayPoint
        from carputer_stock.ui.chart_renderer import _draw_intraday_plot
        from carputer_stock.ui.controller import IntradayViewport
        from carputer_stock.ui.theme import CN_THEME

        points = tuple(
            IntradayPoint(minute, Decimal(price), Decimal(price), Decimal(10))
            for minute, price in (("09:30", "30"), ("13:00", "10"), ("13:15", "11"))
        )
        chart = ChartSnapshot(
            "sh600000", "示例", ChartPeriod.INTRADAY, "2026-12-03", Decimal(20),
            intraday_points=points, ma20=(None, Decimal(14), Decimal(13)),
        )
        font = Mock()
        font.getbbox.return_value = (0, 0, 35, 10)
        with (
            patch("carputer_stock.ui.chart_renderer._draw_right_price_axis") as axis,
            patch("carputer_stock.ui.chart_renderer.draw_centered_text") as percent_marker,
            patch("carputer_stock.ui.chart_renderer.draw_right_aligned") as tick_labels,
        ):
            for show_ma, expected_high in ((True, Decimal("14.2")), (False, Decimal("11.05"))):
                tick_labels.reset_mock()
                label = _draw_intraday_plot(
                    Mock(), 320, chart, False, show_ma, None, CN_THEME, {"num_tiny": font}, True, IntradayViewport(4),
                )
                self.assertEqual(label, "13:00-13:15")
                _, top, _, bottom = percent_marker.call_args.args[1]
                self.assertEqual((top + bottom) / 2, axis.call_args.kwargs["last_y"])
                self.assertEqual(percent_marker.call_args.args[2], "-45.00%")
                self.assertEqual(axis.call_args.kwargs["hi_val"], expected_high)
                expected_percent = (expected_high / chart.prev_close - 1) * 100
                labels = [call.args[3] for call in tick_labels.call_args_list]
                if show_ma:
                    self.assertIn(f"{expected_percent:+.2f}%", labels)
                else:
                    # 关闭均线后当前价贴近纵轴上限，色块覆盖相撞的百分比刻度。
                    self.assertNotIn(f"{expected_percent:+.2f}%", labels)
                self.assertNotIn("0%", labels)

    def test_intraday_percent_axis_prioritizes_zero_and_requires_prev_close(self) -> None:
        """跨昨收时画出正负刻度及唯一零线；扩大查看缺少昨收的数据时不伪造涨跌幅。"""
        from unittest.mock import Mock, patch

        from carputer_stock.ui.chart_renderer import _draw_intraday_grid
        from carputer_stock.ui.theme import CN_THEME

        font = Mock()
        font.getbbox.return_value = (0, 0, 30, 10)

        def price_y(price: Decimal) -> int:
            return 49 + int((102 - price) * 18)

        with patch("carputer_stock.ui.chart_renderer.draw_right_aligned") as labels:
            values = (Decimal(98), Decimal(102))
            _, prices = _draw_intraday_grid(Mock(), *values, Decimal(100), price_y, CN_THEME, font, True)
            ticks = {call.args[3]: call.args[2] + 5 for call in labels.call_args_list}
            self.assertEqual(ticks, {"+2.00%": 49, "+1.00%": 67, "0%": 85, "-1.00%": 103, "-2.00%": 121})
            self.assertEqual({y for _, y in prices}, set(ticks.values()))
            labels.reset_mock()
            _, prices_without_close = _draw_intraday_grid(Mock(), *values, Decimal(0), price_y, CN_THEME, font, True)
            self.assertEqual(sorted(prices_without_close), sorted(prices))
            labels.assert_not_called()

    def test_intraday_price_marker_aligns_with_line_and_covers_overlapping_tick(self) -> None:
        """现价靠近底线时色块仍居中，避让相撞的价格刻度，ETF 保留三位小数。"""
        from unittest.mock import Mock, patch

        from carputer_stock.ui import chart_renderer
        from carputer_stock.ui.theme import CN_THEME

        ticks = [(Decimal("14.460") - Decimal("0.035") * step, 49 + step * 18) for step in range(5)]
        font = Mock()
        font.getbbox.return_value = (0, 1, 30, 10)
        with (
            patch.object(chart_renderer, "draw_text") as price_labels,
            patch.object(chart_renderer, "draw_centered_text") as marker,
        ):
            chart_renderer._draw_right_price_axis(
                Mock(), 320, 38, 266, 49, 123, ticks[0][0], ticks[-1][0], Decimal("14.321"),
                120, CN_THEME.up_rgb, True, CN_THEME, {"num_tiny": font}, True, grid_ticks=ticks,
            )
        drawn = [(call.args[2], call.args[1][1] + 5) for call in price_labels.call_args_list]
        self.assertEqual(drawn, [(f"{price:.3f}", y) for price, y in ticks[:-1]])
        _, top, _, bottom = marker.call_args.args[1]
        self.assertEqual((top + bottom) / 2, 120)
        self.assertEqual(marker.call_args.args[2], "14.321")

    def test_kline_period_priority_and_zero_zoom_pan_rendering(self) -> None:
        """验证周期优先级顺序、Zero 组合键/单键映射、K 线缩放平移边界及双风格渲染。"""
        from carputer_stock.domain.models import CHART_PERIOD_ORDER, ChartPeriod, ChartSnapshot, KlineBar, UiStyle
        from carputer_stock.platform.linux_zero import resolve_evdev_keycode
        from carputer_stock.ui.controller import (
            KLINE_DEFAULT_ZOOM_LEVEL,
            KLINE_ZOOM_SLOT_WIDTHS,
            UiController,
            UiState,
        )

        self.assertEqual(
            [p.value for p in CHART_PERIOD_ORDER],
            ["intraday", "1D", "1W", "1M", "5m", "15m", "30m", "60m"],
        )

        # 实机用 Shift+A/D 平移，Q/E 缩放；Sym 标点不绑定图表动作。
        self.assertEqual(resolve_evdev_keycode(30, modifier_held=True), KeyAction.CHART_PAN_LEFT)
        self.assertEqual(resolve_evdev_keycode(32, modifier_held=True), KeyAction.CHART_PAN_RIGHT)
        self.assertEqual(resolve_evdev_keycode(17, modifier_held=True), KeyAction.CHART_ZOOM_IN)
        self.assertEqual(resolve_evdev_keycode(31, modifier_held=True), KeyAction.CHART_ZOOM_OUT)
        self.assertEqual(resolve_evdev_keycode(105, modifier_held=True), KeyAction.CHART_PAN_LEFT)
        self.assertEqual(resolve_evdev_keycode(106, modifier_held=True), KeyAction.CHART_PAN_RIGHT)
        self.assertEqual(resolve_evdev_keycode(16), KeyAction.CHART_ZOOM_OUT)
        self.assertEqual(resolve_evdev_keycode(18), KeyAction.CHART_ZOOM_IN)
        self.assertIsNone(resolve_evdev_keycode(51))
        self.assertIsNone(resolve_evdev_keycode(52))
        self.assertEqual(resolve_evdev_keycode(11), KeyAction.CHART_VIEW_RESET)

        with tempfile.TemporaryDirectory() as tmp_dir:
            store = LedgerStore(Path(tmp_dir) / "ledger.json", Path(tmp_dir) / "backups")
            service = PortfolioService(
                store,
                MetricsRegistry(),
                clock=lambda: datetime(2026, 12, 2, 14, 30, tzinfo=CHINA_TZ),
            )
            service.calibrate_snapshot(
                cash_available_raw="20000",
                cash_frozen_raw="0",
                positions_input=[
                    {"symbol": "600519", "name": "贵州茅台", "quantity": 100, "avg_cost_price": "1400"},
                ],
            )
            service.update_quotes(
                {"sh600519": Quote("sh600519", "贵州茅台", Decimal("1480"), Decimal("1460"), source="tencent")},
                source_name="tencent",
                health_state=SyncHealthState.HEALTHY,
            )
            snap = service.get_snapshot()

            controller = UiController()
            controller.handle_key(KeyAction.JUMP_POSITIONS, snap)
            controller.handle_key(KeyAction.ENTER, snap)
            controller.handle_key(KeyAction.RIGHT, snap)
            self.assertEqual(controller.state.chart_period, ChartPeriod.D1)

            # 放大细节 + 向左平移 + 边界夹紧 + 复位
            controller.handle_key(KeyAction.CHART_ZOOM_IN, snap, chart_bar_count=160)
            self.assertEqual(controller.state.chart_kline_zoom_level, KLINE_DEFAULT_ZOOM_LEVEL + 1)
            controller.handle_key(KeyAction.CHART_PAN_LEFT, snap, chart_bar_count=160)
            self.assertGreater(controller.state.chart_kline_pan_offset, 0)

            for _ in range(30):
                controller.handle_key(KeyAction.CHART_PAN_LEFT, snap, chart_bar_count=160)
            self.assertLessEqual(controller.state.chart_kline_pan_offset, 160)

            controller.handle_key(KeyAction.CHART_PAN_RIGHT, snap, chart_bar_count=160)
            panned_after_right = controller.state.chart_kline_pan_offset
            controller.handle_key(KeyAction.CHART_VIEW_RESET, snap, chart_bar_count=160)
            self.assertEqual(controller.state.chart_kline_zoom_level, KLINE_DEFAULT_ZOOM_LEVEL)
            self.assertEqual(controller.state.chart_kline_pan_offset, 0)
            self.assertGreater(panned_after_right, 0)

            # 渲染最宽全览(0档)与特写(顶档)+历史平移帧，确认无越界崩溃
            bars = tuple(
                KlineBar(
                    f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
                    Decimal("1400") + Decimal(i % 20),
                    Decimal("1415") + Decimal(i % 20),
                    Decimal("1390") + Decimal(i % 20),
                    Decimal("1408") + Decimal(i % 20),
                    Decimal("25000"),
                )
                for i in range(160)
            )
            kline_chart = ChartSnapshot(
                symbol="sh600519",
                name="贵州茅台",
                period=ChartPeriod.D1,
                trading_date="2026-12-02",
                prev_close=Decimal("1460"),
                bars=bars,
                ma5=(None,) * len(bars),
                ma10=(None,) * len(bars),
                ma20=(None,) * len(bars),
                cache_hit=True,
                fetched_at="14:30:00",
            )
            telemetry = DeviceTelemetry("127.0.0.1", 8080, 90, 20.0, 80)
            for zoom_idx, pan_off in ((0, 0), (len(KLINE_ZOOM_SLOT_WIDTHS) - 1, 40)):
                st = UiState(
                    active_view=UiView.CHART,
                    chart_period=ChartPeriod.D1,
                    chart_kline_zoom_level=zoom_idx,
                    chart_kline_pan_offset=pan_off,
                )
                for style in (UiStyle.TERMINAL.value, UiStyle.PIXEL.value):
                    rgb = render_rgb_frame(
                        snapshot=snap,
                        ui_state=st,
                        telemetry=telemetry,
                        metrics=service.get_metrics(),
                        ui_style=style,
                        chart_snapshot=kline_chart,
                    )
                    if rgb is not None:
                        self.assertEqual(len(rgb), 320 * 170 * 3)

    def test_chart_refresh_due_covers_intraday_and_kline_periods(self) -> None:
        """验证 CardputerZero 走势图在盘中对分时与各 K 线周期均按节拍触发自动刷新。"""
        from carputer_stock.domain.models import ChartPeriod

        ctrl = UiController(visible_rows=4)
        # 非盘中时段不自动刷新
        self.assertFalse(ctrl.chart_refresh_due(100.0, MarketSessionState.POST_CLOSE, ChartPeriod.INTRADAY))
        self.assertFalse(ctrl.chart_refresh_due(100.0, MarketSessionState.CLOSED_WEEKEND, ChartPeriod.D1))

        # 盘中分时按 5 秒节拍触发
        self.assertTrue(ctrl.chart_refresh_due(100.0, MarketSessionState.TRADING, ChartPeriod.INTRADAY))
        self.assertFalse(ctrl.chart_refresh_due(104.0, MarketSessionState.TRADING, ChartPeriod.INTRADAY))
        self.assertTrue(ctrl.chart_refresh_due(105.0, MarketSessionState.TRADING, ChartPeriod.INTRADAY))

        # 盘中/集合竞价 K 线按 15 秒节拍触发（不再永久停住）
        self.assertFalse(ctrl.chart_refresh_due(115.0, MarketSessionState.TRADING, ChartPeriod.M5))
        self.assertTrue(ctrl.chart_refresh_due(120.0, MarketSessionState.TRADING, ChartPeriod.M5))
        self.assertFalse(ctrl.chart_refresh_due(130.0, MarketSessionState.CALL_AUCTION, ChartPeriod.D1))
        self.assertTrue(ctrl.chart_refresh_due(135.0, MarketSessionState.CALL_AUCTION, ChartPeriod.D1))


if __name__ == "__main__":
    unittest.main()
