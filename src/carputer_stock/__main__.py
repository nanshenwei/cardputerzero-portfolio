"""carputerStock 命令行入口与运行时装配。

职责：解析启动参数、装配配置/日志/存储/行情同步/Web 后台与显示主循环，并处理优雅退出信号。
边界：仅负责依赖注入与主循环生命周期编排，不包含财务或协议实现细节。
"""

from pathlib import Path
import argparse
import signal
import sys
import time

from carputer_stock.config import AppConfig, load_app_config
from carputer_stock.infra.ledger_store import LedgerStore
from carputer_stock.infra.observability import MetricsRegistry, configure_logging, get_logger
from carputer_stock.infra.ocr_provider import OpenAICompatibleVisionOcrProvider
from carputer_stock.infra.quote_provider import SinaQuoteProvider, TencentQuoteProvider
from carputer_stock.platform.hardware import PlatformBackend
from carputer_stock.platform.linux_zero import LinuxZeroPlatformBackend
from carputer_stock.platform.simulator import TerminalPlatformBackend
from carputer_stock.service.market_sync_service import MarketSyncService
from carputer_stock.service.portfolio_service import PortfolioService
from carputer_stock.ui.controller import UiController
from carputer_stock.ui.renderer import render_rgb_frame, render_tui_frame
from carputer_stock.web.server import StockWebServer


_LOGGER = get_logger("app.main")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(description="CardputerZero A 股实时持仓监控应用")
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
        help="运行模式：auto(Linux优先fb否则tui) / tui / fb / headless(仅Web+行情)",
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
    return parser.parse_args(argv)


def _create_platform_backend(mode: str, config: AppConfig, evdev_path: str) -> PlatformBackend | None:
    """按运行模式创建平台显示/输入后端。"""
    if mode == "headless":
        return None

    if mode == "fb":
        return LinuxZeroPlatformBackend(
            framebuffer_path=config.framebuffer_path,
            evdev_path=evdev_path,
        )

    if mode == "auto" and sys.platform.startswith("linux") and Path(config.framebuffer_path).exists():
        return LinuxZeroPlatformBackend(
            framebuffer_path=config.framebuffer_path,
            evdev_path=evdev_path,
        )

    return TerminalPlatformBackend()


def main(argv: list[str] | None = None) -> int:
    """应用主入口。"""
    args = _parse_args(argv)
    config = load_app_config(Path(args.config))
    web_port = args.port if args.port > 0 else config.web_port

    enable_console_log = args.mode == "headless"
    configure_logging(
        log_file=config.log_file_path,
        level_name=config.log_level,
        max_bytes=config.log_max_bytes,
        backup_count=config.log_backup_count,
        enable_console=enable_console_log,
    )

    metrics = MetricsRegistry()
    store = LedgerStore(
        ledger_path=config.ledger_path,
        backup_dir=config.backup_dir,
        max_backups=config.max_backups,
        metrics=metrics,
    )
    ocr_provider = OpenAICompatibleVisionOcrProvider(config.ocr) if config.ocr.is_configured else None
    portfolio_service = PortfolioService(
        store=store,
        metrics=metrics,
        ocr_provider=ocr_provider,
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
    web_server = StockWebServer(
        host=config.web_host,
        port=web_port,
        portfolio_service=portfolio_service,
        metrics=metrics,
        write_pin=config.write_pin,
        refresh_trigger=market_sync.trigger_refresh_now,
    )

    stop_requested = False

    def _handle_signal(signum: int, _frame: object) -> None:
        nonlocal stop_requested
        _LOGGER.info("收到退出信号(%d)，准备优雅关闭", signum)
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    backend = _create_platform_backend(args.mode, config, args.evdev)
    controller = UiController(visible_rows=4)
    frame_interval = 1.0 / max(1.0, config.ui_fps)

    try:
        market_sync.start()
        web_server.start()

        while not stop_requested and not controller.state.should_quit:
            if backend is None:
                time.sleep(0.25)
                continue

            snapshot = portfolio_service.get_snapshot()
            now_mono = time.monotonic()
            key_action = backend.read_key_nonblocking(timeout_seconds=frame_interval)
            if key_action is not None:
                effect = controller.handle_key(key_action, snapshot, now_monotonic=now_mono)
                if effect.request_refresh:
                    market_sync.trigger_refresh_now()
                if effect.new_backlight_percent is not None:
                    backend.set_backlight_percent(effect.new_backlight_percent)
            else:
                auto_dim_level = controller.evaluate_power_saving(snapshot.session_state, now_mono)
                if auto_dim_level is not None:
                    backend.set_backlight_percent(auto_dim_level)

            telemetry = backend.read_telemetry(web_port=web_server.bound_port)
            metric_snapshot = portfolio_service.get_metrics()

            if backend.supports_rgb_framebuffer:
                rgb_frame = render_rgb_frame(
                    snapshot=snapshot,
                    ui_state=controller.state,
                    telemetry=telemetry,
                    metrics=metric_snapshot,
                    width=config.display_width,
                    height=config.display_height,
                    color_scheme=config.color_scheme,
                    stale_warn_seconds=config.stale_warn_seconds,
                    font_path=config.font_path,
                    visible_rows=controller.visible_rows,
                )
                if rgb_frame is not None:
                    backend.present_rgb_frame(rgb_frame, config.display_width, config.display_height)
                    continue

            tui_frame = render_tui_frame(
                snapshot=snapshot,
                ui_state=controller.state,
                telemetry=telemetry,
                metrics=metric_snapshot,
                color_scheme=config.color_scheme,
                stale_warn_seconds=config.stale_warn_seconds,
                visible_rows=controller.visible_rows,
            )
            backend.present_tui_frame(tui_frame)
    finally:
        if backend is not None:
            backend.close()
        web_server.stop()
        market_sync.stop()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
