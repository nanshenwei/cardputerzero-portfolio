"""行情后台同步服务（主备源切换 + 指数退避 + 交易时段自适应轮询）。

职责：
1. 在独立守护线程中按交易时段动态频率拉取持仓实时行情；
2. 主源连续失败时自动切换备源，全部失败时进入 DEGRADED/OFFLINE 状态并按指数退避重试；
3. 支持通过事件信号（trigger_refresh_now）立即唤醒刷新，避免忙等。
边界：只负责行情调度与链路状态收敛，不修改账本持仓，不操作 UI。
"""

from datetime import datetime
from typing import Callable, Sequence
import threading
import time

from carputer_stock.domain.market_hours import now_china, recommended_poll_interval
from carputer_stock.domain.models import SyncHealthState
from carputer_stock.infra.observability import MetricsRegistry, get_logger
from carputer_stock.infra.quote_provider import QuoteProvider
from carputer_stock.service.portfolio_service import PortfolioService


_LOGGER = get_logger("service.market_sync")


class MarketSyncService:
    """后台行情同步守护服务。

    线程安全：start/stop/trigger_refresh_now/poll_once 可由任意线程安全调用。
    """

    def __init__(
        self,
        portfolio_service: PortfolioService,
        providers: Sequence[QuoteProvider],
        metrics: MetricsRegistry,
        trading_poll_seconds: float = 4.0,
        idle_poll_seconds: float = 60.0,
        max_backoff_seconds: float = 60.0,
        clock: Callable[[], datetime] = now_china,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not providers:
            raise ValueError("至少需要配置一个行情数据源")

        self._portfolio_service = portfolio_service
        self._providers = list(providers)
        self._metrics = metrics
        self._trading_poll_seconds = trading_poll_seconds
        self._idle_poll_seconds = idle_poll_seconds
        self._max_backoff_seconds = max_backoff_seconds
        self._clock = clock
        self._monotonic = monotonic_clock

        self._active_index = 0
        self._consecutive_failures = 0
        self._stop_event = threading.Event()
        self._wakeup_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """启动后台行情拉取线程（幂等）。"""
        if self._thread is not None and self._thread.is_alive():
            return

        self._stop_event.clear()
        self._wakeup_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="market-sync-worker",
            daemon=True,
        )
        self._thread.start()
        _LOGGER.info("行情同步服务已启动，主源=%s", self._providers[self._active_index].provider_name)

    def stop(self, timeout_seconds: float = 3.0) -> None:
        """优雅停止后台行情同步线程。"""
        self._stop_event.set()
        self._wakeup_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout_seconds)

        _LOGGER.info("行情同步服务已停止")

    def trigger_refresh_now(self) -> None:
        """立即唤醒后台线程执行一次行情拉取（例如用户按 R 键或修改持仓后）。"""
        self._wakeup_event.set()

    def poll_once(self) -> bool:
        """执行单次行情拉取（支持主备源依次回退），返回本次是否成功。"""
        symbols = self._portfolio_service.get_tracked_symbols()
        if not symbols:
            self._portfolio_service.update_quotes(
                new_quotes={},
                source_name=self._providers[self._active_index].provider_name,
                health_state=SyncHealthState.HEALTHY,
            )
            self._consecutive_failures = 0
            return True

        provider_count = len(self._providers)
        last_error = ""

        for offset in range(provider_count):
            candidate_index = (self._active_index + offset) % provider_count
            provider = self._providers[candidate_index]
            start_monotonic = self._monotonic()
            try:
                quotes = provider.fetch_quotes(symbols)
                latency_ms = (self._monotonic() - start_monotonic) * 1000.0
            except Exception as exc:
                self._metrics.increment("quote_fetch_error")
                last_error = f"{provider.provider_name}: {exc}"
                _LOGGER.warning("行情源拉取失败: %s", last_error)
                continue

            if not quotes:
                self._metrics.increment("quote_fetch_error")
                last_error = f"{provider.provider_name}: 返回空行情集合"
                _LOGGER.warning("行情源返回空结果: %s", last_error)
                continue

            if candidate_index != self._active_index:
                self._metrics.increment("quote_source_switch")
                _LOGGER.warning(
                    "行情源切换: %s -> %s",
                    self._providers[self._active_index].provider_name,
                    provider.provider_name,
                )
                self._active_index = candidate_index

            self._metrics.increment("quote_fetch_ok")
            self._metrics.record_quote_latency_ms(latency_ms)
            self._consecutive_failures = 0

            health = SyncHealthState.HEALTHY if len(quotes) == len(symbols) else SyncHealthState.DEGRADED
            self._portfolio_service.update_quotes(
                new_quotes=quotes,
                source_name=provider.provider_name,
                health_state=health,
            )
            return True

        self._consecutive_failures += 1
        health_state = SyncHealthState.OFFLINE if self._consecutive_failures >= 3 else SyncHealthState.DEGRADED
        self._portfolio_service.report_sync_failure(health_state, last_error or "所有行情源均不可用")
        return False

    def compute_next_sleep_seconds(self) -> float:
        """结合当前交易时段、最新运行设置与连续失败次数计算下一次等待秒数（指数退避）。"""
        settings = self._portfolio_service.get_runtime_settings()
        trading_poll = settings.trading_poll_seconds if settings is not None else self._trading_poll_seconds
        idle_poll = settings.idle_poll_seconds if settings is not None else self._idle_poll_seconds

        base_interval = recommended_poll_interval(
            current_time=self._clock(),
            trading_poll_seconds=trading_poll,
            idle_poll_seconds=idle_poll,
        )
        if self._consecutive_failures <= 0:
            return base_interval

        backoff_factor = 2 ** min(self._consecutive_failures, 5)
        backoff_interval = min(self._max_backoff_seconds, base_interval * backoff_factor)
        return max(base_interval, backoff_interval)

    def _run_loop(self) -> None:
        """后台调度循环：拉取一次后基于事件超时休眠。"""
        while not self._stop_event.is_set():
            self._wakeup_event.clear()
            self.poll_once()
            wait_seconds = self.compute_next_sleep_seconds()
            self._wakeup_event.wait(timeout=wait_seconds)
