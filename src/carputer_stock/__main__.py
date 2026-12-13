"""carputerStock 命令行入口与运行时装配。

职责：解析启动参数、装配配置/日志/存储/行情同步/Web 后台与显示主循环，并处理优雅退出信号。
边界：仅负责依赖注入与主循环生命周期编排，不包含财务或协议实现细节。
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import argparse
import signal
import sys
import time
from typing import TYPE_CHECKING, Callable

from carputer_stock.config import AppConfig, load_app_config
from carputer_stock.domain.indicators import minute_hhmm_to_slot
from carputer_stock.domain.models import (
    ChartPeriod,
    ChartSnapshot,
    MarketCacheStats,
    PortfolioSnapshot,
    RuntimeSettings,
    SparklineSnapshot,
)
from carputer_stock.infra.chart_provider import EastMoneyChartProvider, TencentChartProvider
from carputer_stock.infra.market_cache_store import SqliteMarketCacheStore
from carputer_stock.infra.observability import MetricsRegistry, MetricsSnapshot, configure_logging, get_logger
from carputer_stock.infra.ocr_provider import OpenAICompatibleVisionOcrProvider
from carputer_stock.infra.quote_provider import SinaQuoteProvider, TencentQuoteProvider
from carputer_stock.infra.sqlite_store import SqliteLedgerStore
from carputer_stock.service.daemon_client import DaemonSnapshotClient
from carputer_stock.service.market_chart_service import MarketChartService
from carputer_stock.service.market_sync_service import MarketSyncService
from carputer_stock.service.portfolio_service import PortfolioService
from carputer_stock.web.server import StockWebServer

if TYPE_CHECKING:
    from carputer_stock.platform.hardware import DeviceTelemetry, PlatformBackend
    from carputer_stock.platform.zeropower import ZeroPowerScreenGuard
    from carputer_stock.ui.controller import UiController

_LOGGER = get_logger("app.main")
_ZEROPOWER_LEASE_FILENAME = "zeropower_takeover.json"
_ZEROPOWER_STALE_CHECK_INTERVAL_SECONDS = 5.0


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(description="自托管 A 股持仓与行情看板，可选 CardputerZero 屏幕")
    parser.add_argument(
        "--config",
        type=str,
        default="config/local.json",
        help="本地配置文件路径（默认 config/local.json）",
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "tui", "fb", "headless"),
        default="auto",
        help="headless 独立 Web 服务；auto 自动选择帧缓冲、交互终端或 Web；tui / fb 显式选择前台",
    )
    parser.add_argument(
        "--evdev",
        type=str,
        default="",
        help="CardputerZero 键盘 /dev/input/eventX 路径（可选）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="覆盖配置中的局域网 Web 监听端口",
    )
    parser.add_argument(
        "--daemon-url",
        type=str,
        default="auto",
        help="前台模式附着的后台守护地址：auto(自动探测本机端口) / none(强制独立启动) / http://127.0.0.1:8080",
    )
    args = parser.parse_args(argv)
    if args.mode == "fb" and not sys.platform.startswith("linux"):
        parser.error("fb 模式需要 Linux 帧缓冲；独立网页请用 --mode headless")
    if args.mode == "tui" and sys.platform == "win32":
        parser.error("tui 模式需要 POSIX 终端；Windows 请用 --mode headless")
    return args


def _resolve_mode(mode: str, config: AppConfig) -> str:
    """显式 Web 模式跳过设备探测；自动模式沿用 Linux 屏显及交互式 POSIX 终端。"""
    if mode != "auto":
        return mode
    if sys.platform.startswith("linux") and Path(config.framebuffer_path).exists():
        return "fb"
    if sys.platform != "win32" and sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty():
        return "tui"
    return "headless"


def _create_platform_backend(mode: str, config: AppConfig, evdev_path: str) -> PlatformBackend | None:
    """按运行模式创建平台显示/输入后端。"""
    if mode == "headless":
        return None

    if mode == "fb":
        from carputer_stock.platform.linux_zero import LinuxZeroPlatformBackend

        return LinuxZeroPlatformBackend(
            framebuffer_path=config.framebuffer_path,
            evdev_path=evdev_path,
        )

    from carputer_stock.platform.simulator import TerminalPlatformBackend

    return TerminalPlatformBackend()


def main(argv: list[str] | None = None) -> int:
    """应用主入口。"""
    args = _parse_args(argv)
    config_path = Path(args.config)
    config = load_app_config(config_path)
    web_port = args.port if args.port > 0 else config.web_port
    mode = _resolve_mode(args.mode, config)

    enable_console_log = mode == "headless"
    configure_logging(
        log_file=config.log_file_path,
        level_name=config.log_level,
        max_bytes=config.log_max_bytes,
        backup_count=config.log_backup_count,
        enable_console=enable_console_log,
    )

    stop_requested = False

    def _handle_signal(signum: int, _frame: object) -> None:
        nonlocal stop_requested
        _LOGGER.info("收到退出信号(%d)，准备优雅关闭", signum)
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    backend = _create_platform_backend(mode, config, args.evdev)
    controller = None
    if backend is not None:
        from carputer_stock.ui.controller import UiController

        controller = UiController(visible_rows=4, watchlist_visible_rows=5, sparkline_visible_rows=6)
    frame_interval = 1.0 / max(1.0, config.ui_fps)

    # 前台开屏模式（fb / tui / auto）优先探测常驻后台守护进程，在线时以薄显示客户端附着
    daemon_client: DaemonSnapshotClient | None = None
    daemon_arg = str(args.daemon_url).strip()
    if backend is not None and daemon_arg.lower() != "none":
        probe_url = f"http://127.0.0.1:{web_port}" if daemon_arg.lower() == "auto" else daemon_arg
        candidate = DaemonSnapshotClient(base_url=probe_url, write_pin=config.write_pin)
        if candidate.probe_and_fetch_once():
            daemon_client = candidate
            _LOGGER.info("已附着常驻后台守护进程(%s)，前台仅负责屏幕显示与按键交互", probe_url)

    zeropower_guard: ZeroPowerScreenGuard | None = None
    if sys.platform.startswith("linux") and mode in ("fb", "headless"):
        from carputer_stock.platform.zeropower import ZeroPowerScreenGuard

        zeropower_guard = ZeroPowerScreenGuard(
            lease_path=config.db_path.parent / _ZEROPOWER_LEASE_FILENAME,
        )

    if daemon_client is not None and backend is not None and controller is not None:
        try:
            daemon_client.start()
            last_render_key: object = None
            while not stop_requested and not controller.state.should_quit:
                current_settings = daemon_client.get_runtime_settings()
                if zeropower_guard is not None and mode == "fb":
                    zeropower_guard.sync_takeover(
                        current_settings.zeropower_takeover and current_settings.has_screen_power_control()
                    )

                last_render_key = _step_ui_loop(
                    backend=backend,
                    controller=controller,
                    snapshot=daemon_client.get_snapshot(),
                    runtime_settings=current_settings,
                    metric_snapshot=daemon_client.get_metrics(),
                    web_port=web_port,
                    frame_interval=frame_interval,
                    config=config,
                    refresh_callback=daemon_client.trigger_refresh_now,
                    last_render_key=last_render_key,
                    chart_reader=daemon_client.get_cached_chart_nonblocking,
                    chart_requester=daemon_client.request_chart_async,
                    sparklines_reader=daemon_client.get_sparklines,
                    cache_stats_reader=daemon_client.get_cache_stats,
                    settings_updater=daemon_client.update_runtime_settings_async,
                )
        finally:
            if zeropower_guard is not None and mode == "fb":
                zeropower_guard.release()
            backend.close()
            daemon_client.stop()

        return 0

    metrics = MetricsRegistry()
    store = SqliteLedgerStore(
        db_path=config.db_path,
        backup_dir=config.backup_dir,
        legacy_json_path=config.ledger_path,
        max_backups=config.max_backups,
        metrics=metrics,
    )
    ocr_provider = OpenAICompatibleVisionOcrProvider(config.ocr) if config.ocr.is_configured else None
    portfolio_service = PortfolioService(
        store=store,
        metrics=metrics,
        ocr_provider=ocr_provider,
        ocr_config=config.ocr,
        config_path=config_path,
    )
    providers = [
        TencentQuoteProvider(timeout_seconds=config.http_timeout_seconds, metrics=metrics),
        SinaQuoteProvider(timeout_seconds=config.http_timeout_seconds, metrics=metrics),
    ]
    market_sync = MarketSyncService(
        portfolio_service=portfolio_service,
        providers=providers,
        metrics=metrics,
        trading_poll_seconds=config.trading_poll_seconds,
        idle_poll_seconds=config.idle_poll_seconds,
        max_backoff_seconds=config.max_backoff_seconds,
    )
    market_cache_store = SqliteMarketCacheStore(db_path=config.market_cache_db_path)
    chart_providers = [
        TencentChartProvider(timeout_seconds=max(5.0, config.http_timeout_seconds), metrics=metrics),
        EastMoneyChartProvider(timeout_seconds=max(5.0, config.http_timeout_seconds), metrics=metrics),
    ]
    market_chart = MarketChartService(
        cache_store=market_cache_store,
        providers=chart_providers,
        portfolio_service=portfolio_service,
        metrics=metrics,
    )
    web_server = StockWebServer(
        host=config.web_host,
        port=web_port,
        portfolio_service=portfolio_service,
        metrics=metrics,
        write_pin=config.write_pin,
        refresh_trigger=market_sync.trigger_refresh_now,
        chart_service=market_chart,
    )

    try:
        market_sync.start()
        market_chart.start()
        web_server.start()
        if backend is None or controller is None:
            if zeropower_guard is not None:
                zeropower_guard.recover_stale_lease()
            last_stale_check = time.monotonic()
            while not stop_requested:
                now_mono = time.monotonic()
                if (
                    zeropower_guard is not None
                    and (now_mono - last_stale_check) >= _ZEROPOWER_STALE_CHECK_INTERVAL_SECONDS
                ):
                    zeropower_guard.recover_stale_lease()
                    last_stale_check = now_mono
                time.sleep(0.25)
            return 0
        last_render_key: object = None

        while not stop_requested and not controller.state.should_quit:
            current_settings = portfolio_service.get_runtime_settings()
            if zeropower_guard is not None and mode == "fb":
                zeropower_guard.sync_takeover(
                    current_settings.zeropower_takeover and current_settings.has_screen_power_control()
                )

            last_render_key = _step_ui_loop(
                backend=backend,
                controller=controller,
                snapshot=portfolio_service.get_snapshot(),
                runtime_settings=current_settings,
                metric_snapshot=portfolio_service.get_metrics(),
                web_port=web_server.bound_port,
                frame_interval=frame_interval,
                config=config,
                refresh_callback=market_sync.trigger_refresh_now,
                last_render_key=last_render_key,
                chart_reader=market_chart.get_cached_chart_nonblocking,
                chart_requester=market_chart.request_chart_async,
                sparklines_reader=market_chart.get_cached_sparklines_nonblocking,
                cache_stats_reader=market_chart.get_cache_stats,
                settings_updater=lambda patch: portfolio_service.update_runtime_settings(patch),
            )
    finally:
        if zeropower_guard is not None and mode == "fb":
            zeropower_guard.release()
        if backend is not None:
            backend.close()
        web_server.stop()
        market_chart.stop()
        market_sync.stop()

    return 0


_MAX_COALESCED_KEYS_PER_FRAME = 8
_SCREEN_OFF_RENDER_KEY = ("__SCREEN_OFF__",)


def _build_render_signature(
    snapshot: PortfolioSnapshot,
    controller: UiController,
    telemetry: DeviceTelemetry,
    metric_snapshot: MetricsSnapshot,
    runtime_settings: RuntimeSettings,
    ui_style: str,
    chart_snapshot: ChartSnapshot | None,
    sparklines: Mapping[str, SparklineSnapshot],
    cache_stats: MarketCacheStats | None,
    esc_hold_progress: float | None,
) -> tuple[object, ...]:
    """构建轻量脏帧签名，画面输入未变化时跳过 Pillow 渲染与帧缓冲写入。"""
    state = controller.state
    ui_sig = (
        state.active_view,
        state.selected_index,
        state.scroll_offset,
        state.watchlist_group_index,
        state.watchlist_selected_index,
        state.watchlist_scroll_offset,
        state.sort_mode,
        state.sort_descending,
        state.sort_header_focused,
        state.sort_header_column,
        state.status_scroll_offset,
        state.chart_source_view,
        state.chart_period,
        state.chart_show_ma,
        state.chart_show_cost_line,
        state.intraday_viewport,
        state.chart_kline_zoom_level,
        state.chart_kline_pan_offset,
        state.detail_page,
        state.positions_sparkline_mode,
        ui_style,
        state.privacy_mode,
        state.backlight_index,
        state.is_auto_dimmed,
        state.is_screen_off,
    )
    metrics_sig = (
        tuple(sorted(metric_snapshot.counters.items())),
        metric_snapshot.last_quote_latency_ms,
        metric_snapshot.avg_quote_latency_ms,
    )
    spark_sig = tuple(
        sorted(
            (sym, len(sp.points), sp.points[-1][1] if sp.points else None, sp.trade_markers)
            for sym, sp in sparklines.items()
        )
    )
    esc_sig = None if esc_hold_progress is None else int(round(esc_hold_progress * 20))
    return (snapshot, ui_sig, telemetry, metrics_sig, runtime_settings, chart_snapshot, spark_sig, cache_stats, esc_sig)


def _step_ui_loop(
    backend: PlatformBackend,
    controller: UiController,
    snapshot: PortfolioSnapshot,
    runtime_settings: RuntimeSettings,
    metric_snapshot: MetricsSnapshot,
    web_port: int,
    frame_interval: float,
    config: AppConfig,
    refresh_callback: Callable[[], None],
    last_render_key: object,
    chart_reader: Callable[[str, ChartPeriod], ChartSnapshot | None] | None = None,
    chart_requester: Callable[[str, ChartPeriod, bool], None] | None = None,
    sparklines_reader: Callable[[tuple[str, ...]], Mapping[str, SparklineSnapshot]] | None = None,
    cache_stats_reader: Callable[[], MarketCacheStats | None] | None = None,
    settings_updater: Callable[[dict[str, object]], object] | None = None,
) -> object:
    """执行单轮 UI 事件排空、节电评估与按需脏帧渲染，返回最新渲染签名。"""
    controller.sync_defaults_from_settings(runtime_settings)
    wait_timeout = 0.0 if last_render_key is None else frame_interval
    now_mono = time.monotonic()
    key_action = backend.read_key_nonblocking(timeout_seconds=wait_timeout)

    if key_action is not None:
        processed = 0
        while key_action is not None and processed < _MAX_COALESCED_KEYS_PER_FRAME:
            bar_count: int | None = None
            latest_slot = None
            if controller.state.active_view.value == "CHART" and chart_reader is not None:
                cur_sym = controller.active_chart_symbol(snapshot)
                if cur_sym:
                    cur_chart = chart_reader(cur_sym, controller.state.chart_period)
                    if cur_chart is not None:
                        bar_count = len(cur_chart.bars)
                        if cur_chart.intraday_points:
                            latest_slot = minute_hhmm_to_slot(cur_chart.intraday_points[-1].minute_hhmm)

            effect = controller.handle_key(
                key_action,
                snapshot,
                now_monotonic=now_mono,
                settings=runtime_settings,
                chart_bar_count=bar_count,
                latest_intraday_slot=latest_slot,
            )
            if effect.request_refresh:
                refresh_callback()
            if effect.new_backlight_percent is not None:
                backend.set_backlight_percent(effect.new_backlight_percent)
            if effect.request_chart_symbol and effect.request_chart_period is not None and chart_requester is not None:
                chart_requester(effect.request_chart_symbol, effect.request_chart_period, effect.request_chart_force)
            if effect.settings_patch and settings_updater is not None:
                settings_updater(effect.settings_patch)
            if controller.state.should_quit:
                return last_render_key

            processed += 1
            key_action = backend.read_key_nonblocking(timeout_seconds=0.0)
            now_mono = time.monotonic()
    else:
        auto_dim_level = controller.evaluate_power_saving(
            snapshot.session_state,
            now_mono,
            runtime_settings,
        )
        if auto_dim_level is not None:
            backend.set_backlight_percent(auto_dim_level)

    if controller.state.is_screen_off:
        return _SCREEN_OFF_RENDER_KEY

    active_chart_snapshot: ChartSnapshot | None = None
    if controller.state.active_view.value == "CHART":
        active_sym = controller.active_chart_symbol(snapshot)
        if active_sym and chart_reader is not None:
            active_chart_snapshot = chart_reader(active_sym, controller.state.chart_period)
            refresh_due = controller.chart_refresh_due(
                now_mono,
                snapshot.session_state,
                controller.state.chart_period,
            )
            if chart_requester is not None and (active_chart_snapshot is None or refresh_due):
                chart_requester(active_sym, controller.state.chart_period, False)

    sparklines = sparklines_reader(controller.visible_sparkline_symbols(snapshot)) if sparklines_reader else {}
    cache_stats = cache_stats_reader() if cache_stats_reader is not None else None
    ui_style = controller.resolve_ui_style(runtime_settings, fallback_style=config.ui_style)
    esc_hold_progress = backend.get_esc_hold_progress()

    telemetry = backend.read_telemetry(web_port=web_port)
    render_key = _build_render_signature(
        snapshot=snapshot,
        controller=controller,
        telemetry=telemetry,
        metric_snapshot=metric_snapshot,
        runtime_settings=runtime_settings,
        ui_style=ui_style,
        chart_snapshot=active_chart_snapshot,
        sparklines=sparklines,
        cache_stats=cache_stats,
        esc_hold_progress=esc_hold_progress,
    )
    if render_key == last_render_key:
        return last_render_key

    _present_frame(
        backend=backend,
        snapshot=snapshot,
        controller=controller,
        telemetry=telemetry,
        metric_snapshot=metric_snapshot,
        config=config,
        runtime_settings=runtime_settings,
        ui_style=ui_style,
        chart_snapshot=active_chart_snapshot,
        sparklines=sparklines,
        cache_stats=cache_stats,
        esc_hold_progress=esc_hold_progress,
    )
    return render_key


def _present_frame(
    backend: PlatformBackend,
    snapshot: PortfolioSnapshot,
    controller: UiController,
    telemetry: DeviceTelemetry,
    metric_snapshot: MetricsSnapshot,
    config: AppConfig,
    runtime_settings: RuntimeSettings,
    ui_style: str = "terminal",
    chart_snapshot: ChartSnapshot | None = None,
    sparklines: Mapping[str, SparklineSnapshot] | None = None,
    cache_stats: MarketCacheStats | None = None,
    esc_hold_progress: float | None = None,
) -> None:
    """将当前快照按平台能力渲染到 RGB 帧缓冲或终端。"""
    from carputer_stock.ui.renderer import render_rgb_frame, render_tui_frame

    stale_warn = max(config.stale_warn_seconds, runtime_settings.trading_poll_seconds * 4.0)
    idle_poll = runtime_settings.idle_poll_seconds
    if backend.supports_rgb_framebuffer:
        rgb_frame = render_rgb_frame(
            snapshot=snapshot,
            ui_state=controller.state,
            telemetry=telemetry,
            metrics=metric_snapshot,
            width=config.display_width,
            height=config.display_height,
            color_scheme=config.color_scheme,
            stale_warn_seconds=stale_warn,
            idle_poll_seconds=idle_poll,
            font_path=config.font_path,
            visible_rows=controller.visible_rows,
            ui_style=ui_style,
            pixel_font_dir=config.pixel_font_dir,
            chart_snapshot=chart_snapshot,
            sparklines=sparklines,
            cache_stats=cache_stats,
            esc_hold_progress=esc_hold_progress,
        )
        if rgb_frame is not None:
            backend.present_rgb_frame(rgb_frame, config.display_width, config.display_height)
            return

    tui_frame = render_tui_frame(
        snapshot=snapshot,
        ui_state=controller.state,
        telemetry=telemetry,
        metrics=metric_snapshot,
        color_scheme=config.color_scheme,
        stale_warn_seconds=stale_warn,
        idle_poll_seconds=idle_poll,
        visible_rows=controller.visible_rows,
        chart_snapshot=chart_snapshot,
        cache_stats=cache_stats,
        ui_style=ui_style,
    )
    backend.present_tui_frame(tui_frame)


if __name__ == "__main__":
    raise SystemExit(main())
