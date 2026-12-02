"""前台薄显示客户端（连接常驻后台守护进程的只读快照拉取器）。

职责：
1. 探测本机后台守护进程（127.0.0.1:<port>/api/ui-state）是否在线；
2. 在后台守护线程中高频拉取最新只读快照、运行策略与可观测指标，并缓存在内存中供 LCD 零阻塞渲染；
3. 提供非阻塞的异步刷新唤醒（POST /api/refresh），避免 UI 渲染帧执行网络 IO（遵循附录 B.1）。
边界：仅作为只读展示数据源与刷新触发器；不直接读写账本文件，不拉取外部公网行情。
"""

from decimal import Decimal
import json
import threading
import urllib.error
import urllib.request

from carputer_stock.domain.market_hours import MarketSessionState
from carputer_stock.domain.models import (
    PortfolioSnapshot,
    PositionSnapshot,
    RuntimeSettings,
    SyncHealthState,
    WatchlistGroupSnapshot,
    WatchlistItemSnapshot,
    ZERO,
)
from carputer_stock.domain.symbol import SecurityType
from carputer_stock.infra.observability import MetricsSnapshot, get_logger


_LOGGER = get_logger("service.daemon_client")


def _dec(raw_value: object) -> Decimal:
    """安全将 JSON 字段解析为 Decimal，异常时回退 0。"""
    try:
        return Decimal(str(raw_value))
    except Exception:
        return ZERO


def deserialize_snapshot(raw: dict[str, object]) -> PortfolioSnapshot:
    """将 /api/snapshot 或 /api/ui-state 的 JSON 字典还原为不可变 PortfolioSnapshot。"""
    raw_positions = raw.get("positions", [])
    positions: list[PositionSnapshot] = []
    if isinstance(raw_positions, list):
        for item in raw_positions:
            if not isinstance(item, dict):
                continue
            raw_type = str(item.get("security_type", SecurityType.STOCK.value)).upper()
            sec_type = SecurityType(raw_type) if raw_type in ("STOCK", "ETF") else SecurityType.STOCK
            positions.append(
                PositionSnapshot(
                    symbol=str(item.get("symbol", "")),
                    name=str(item.get("name", "")),
                    security_type=sec_type,
                    quantity=int(item.get("quantity", 0)),
                    prev_close_quantity=int(item.get("prev_close_quantity", 0)),
                    avg_cost_price=_dec(item.get("avg_cost_price", "0")),
                    diluted_cost_price=_dec(item.get("diluted_cost_price", "0")),
                    last_price=_dec(item.get("last_price", "0")),
                    prev_close_price=_dec(item.get("prev_close_price", "0")),
                    open_price=_dec(item.get("open_price", "0")),
                    high_price=_dec(item.get("high_price", "0")),
                    low_price=_dec(item.get("low_price", "0")),
                    change_percent=_dec(item.get("change_percent", "0")),
                    market_value=_dec(item.get("market_value", "0")),
                    holding_cost=_dec(item.get("holding_cost", "0")),
                    holding_pnl=_dec(item.get("holding_pnl", "0")),
                    holding_pnl_rate=_dec(item.get("holding_pnl_rate", "0")),
                    realized_pnl_cum=_dec(item.get("realized_pnl_cum", "0")),
                    cum_pnl=_dec(item.get("cum_pnl", "0")),
                    daily_pnl=_dec(item.get("daily_pnl", "0")),
                    daily_pnl_rate=_dec(item.get("daily_pnl_rate", "0")),
                    weight_ratio=_dec(item.get("weight_ratio", "0")),
                    has_live_quote=bool(item.get("has_live_quote", False)),
                    is_suspended=bool(item.get("is_suspended", False)),
                )
            )

    raw_groups = raw.get("watchlist_groups", [])
    groups: list[WatchlistGroupSnapshot] = []
    if isinstance(raw_groups, list):
        for group_entry in raw_groups:
            if not isinstance(group_entry, dict):
                continue
            raw_items = group_entry.get("items", [])
            items: list[WatchlistItemSnapshot] = []
            if isinstance(raw_items, list):
                for entry in raw_items:
                    if not isinstance(entry, dict):
                        continue
                    raw_type = str(entry.get("security_type", SecurityType.STOCK.value)).upper()
                    sec_type = SecurityType(raw_type) if raw_type in ("STOCK", "ETF") else SecurityType.STOCK
                    items.append(
                        WatchlistItemSnapshot(
                            symbol=str(entry.get("symbol", "")),
                            name=str(entry.get("name", "")),
                            security_type=sec_type,
                            note=str(entry.get("note", "")),
                            last_price=_dec(entry.get("last_price", "0")),
                            prev_close_price=_dec(entry.get("prev_close_price", "0")),
                            open_price=_dec(entry.get("open_price", "0")),
                            high_price=_dec(entry.get("high_price", "0")),
                            low_price=_dec(entry.get("low_price", "0")),
                            change_percent=_dec(entry.get("change_percent", "0")),
                            is_held=bool(entry.get("is_held", False)),
                            has_live_quote=bool(entry.get("has_live_quote", False)),
                            is_suspended=bool(entry.get("is_suspended", False)),
                        )
                    )
            groups.append(
                WatchlistGroupSnapshot(
                    group_id=str(group_entry.get("group_id", "")),
                    name=str(group_entry.get("name", "")),
                    items=tuple(items),
                )
            )

    raw_session = str(raw.get("session_state", MarketSessionState.POST_CLOSE.value))
    try:
        session_state = MarketSessionState(raw_session)
    except ValueError:
        session_state = MarketSessionState.POST_CLOSE

    raw_health = str(raw.get("sync_health", SyncHealthState.INIT.value))
    try:
        sync_health = SyncHealthState(raw_health)
    except ValueError:
        sync_health = SyncHealthState.INIT

    return PortfolioSnapshot(
        generated_at=str(raw.get("generated_at", "")),
        trading_date=str(raw.get("trading_date", "")),
        session_state=session_state,
        sync_health=sync_health,
        active_source=str(raw.get("active_source", "")),
        stale_seconds=float(raw.get("stale_seconds", 0.0) or 0.0),
        total_asset=_dec(raw.get("total_asset", "0")),
        total_market_value=_dec(raw.get("total_market_value", "0")),
        cash_available=_dec(raw.get("cash_available", "0")),
        cash_frozen=_dec(raw.get("cash_frozen", "0")),
        position_ratio=_dec(raw.get("position_ratio", "0")),
        daily_pnl=_dec(raw.get("daily_pnl", "0")),
        daily_pnl_rate=_dec(raw.get("daily_pnl_rate", "0")),
        total_holding_pnl=_dec(raw.get("total_holding_pnl", "0")),
        total_holding_pnl_rate=_dec(raw.get("total_holding_pnl_rate", "0")),
        total_realized_pnl=_dec(raw.get("total_realized_pnl", "0")),
        total_cum_pnl=_dec(raw.get("total_cum_pnl", "0")),
        positions=tuple(positions),
        watchlist_groups=tuple(groups),
        last_error=str(raw.get("last_error", "")),
        unit_nav=_dec(raw.get("unit_nav", "1.0000")),
        total_cum_pnl_rate=_dec(raw.get("total_cum_pnl_rate", "0")),
    )


def deserialize_ui_state_payload(
    payload: dict[str, object],
) -> tuple[PortfolioSnapshot, RuntimeSettings, MetricsSnapshot]:
    """将 /api/ui-state 响应 JSON 还原为三元组 (PortfolioSnapshot, RuntimeSettings, MetricsSnapshot)。"""
    raw_snap = payload.get("snapshot")
    if not isinstance(raw_snap, dict):
        raise ValueError("ui-state 响应缺少 snapshot 字段")
    snapshot = deserialize_snapshot(raw_snap)

    raw_settings = payload.get("runtime_settings")
    if isinstance(raw_settings, dict):
        try:
            settings = RuntimeSettings.from_dict(raw_settings)
        except ValueError:
            settings = RuntimeSettings()
    else:
        settings = RuntimeSettings()

    raw_metrics = payload.get("metrics")
    counters: dict[str, int] = {}
    last_latency: float | None = None
    avg_latency: float | None = None
    if isinstance(raw_metrics, dict):
        raw_counters = raw_metrics.get("counters")
        if isinstance(raw_counters, dict):
            counters = {str(k): int(v) for k, v in raw_counters.items() if isinstance(v, (int, float))}
        raw_last = raw_metrics.get("last_quote_latency_ms")
        raw_avg = raw_metrics.get("avg_quote_latency_ms")
        last_latency = float(raw_last) if isinstance(raw_last, (int, float)) else None
        avg_latency = float(raw_avg) if isinstance(raw_avg, (int, float)) else None

    metrics = MetricsSnapshot(
        counters=counters,
        last_quote_latency_ms=last_latency,
        avg_quote_latency_ms=avg_latency,
    )
    return snapshot, settings, metrics


class DaemonSnapshotClient:
    """面向常驻后台守护进程的轻量本地 HTTP 快照同步客户端。

    线程安全：后台守护线程定时拉取本机 loopback /api/ui-state，UI 主线程通过只读方法零阻塞读取。
    """

    def __init__(
        self,
        base_url: str,
        poll_interval_seconds: float = 0.5,
        timeout_seconds: float = 1.5,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._poll_interval = max(0.2, poll_interval_seconds)
        self._timeout = max(0.3, timeout_seconds)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._snapshot: PortfolioSnapshot = self._empty_snapshot("正在连接后台服务...")
        self._settings: RuntimeSettings = RuntimeSettings()
        self._metrics: MetricsSnapshot = MetricsSnapshot(
            counters={},
            last_quote_latency_ms=None,
            avg_quote_latency_ms=None,
        )

    def probe_and_fetch_once(self) -> bool:
        """同步尝试拉取一次 /api/ui-state，成功则更新缓存并返回 True。"""
        url = f"{self._base_url}/api/ui-state"
        request = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                if int(response.status) != 200:
                    return False
                body = response.read().decode("utf-8")
                payload = json.loads(body)
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
            return False

        if not isinstance(payload, dict) or not payload.get("ok"):
            return False

        try:
            snapshot, settings, metrics = deserialize_ui_state_payload(payload)
        except ValueError:
            return False

        with self._lock:
            self._snapshot = snapshot
            self._settings = settings
            self._metrics = metrics

        return True

    def start(self) -> None:
        """启动后台本地快照同步线程。"""
        if self._thread is not None and self._thread.is_alive():
            return

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="daemon-ui-client",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """停止后台同步线程。"""
        self._stop_event.set()
        self._wake_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def get_snapshot(self) -> PortfolioSnapshot:
        """返回最新缓存的只读快照（零网络、零 IO）。"""
        with self._lock:
            return self._snapshot

    def get_runtime_settings(self) -> RuntimeSettings:
        """返回最新缓存的运行策略设置。"""
        with self._lock:
            return self._settings

    def get_metrics(self) -> MetricsSnapshot:
        """返回最新缓存的指标快照。"""
        with self._lock:
            return self._metrics

    def trigger_refresh_now(self) -> None:
        """异步通知后台守护进程立即拉取最新公网行情，不阻塞 UI 渲染循环。"""
        threading.Thread(
            target=self._post_refresh_async,
            name="daemon-refresh-kick",
            daemon=True,
        ).start()

    def _post_refresh_async(self) -> None:
        """向守护进程发送 POST /api/refresh 并唤醒本地拉取线程。"""
        url = f"{self._base_url}/api/refresh"
        request = urllib.request.Request(url, data=b"{}", method="POST")
        request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout):
                pass
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            _LOGGER.warning("通知后台守护进程刷新失败: %s", str(exc))
        finally:
            self._wake_event.set()

    def _run_loop(self) -> None:
        """定时轮询本机后台守护进程；若守护进程重启或暂不可达则保留末帧并标记降级。"""
        consecutive_errors = 0
        while not self._stop_event.is_set():
            if self.probe_and_fetch_once():
                consecutive_errors = 0
            else:
                consecutive_errors += 1
                if consecutive_errors >= 3:
                    with self._lock:
                        prev = self._snapshot
                        self._snapshot = PortfolioSnapshot(
                            generated_at=prev.generated_at,
                            trading_date=prev.trading_date,
                            session_state=prev.session_state,
                            sync_health=SyncHealthState.OFFLINE,
                            active_source=prev.active_source,
                            stale_seconds=prev.stale_seconds,
                            total_asset=prev.total_asset,
                            total_market_value=prev.total_market_value,
                            cash_available=prev.cash_available,
                            cash_frozen=prev.cash_frozen,
                            position_ratio=prev.position_ratio,
                            daily_pnl=prev.daily_pnl,
                            daily_pnl_rate=prev.daily_pnl_rate,
                            total_holding_pnl=prev.total_holding_pnl,
                            total_holding_pnl_rate=prev.total_holding_pnl_rate,
                            total_realized_pnl=prev.total_realized_pnl,
                            total_cum_pnl=prev.total_cum_pnl,
                            positions=prev.positions,
                            watchlist_groups=prev.watchlist_groups,
                            last_error="后台守护服务连接中断，等待重连",
                        )

            self._wake_event.wait(timeout=self._poll_interval)
            self._wake_event.clear()

    @staticmethod
    def _empty_snapshot(message: str) -> PortfolioSnapshot:
        """构造连接建立前的占位空快照。"""
        return PortfolioSnapshot(
            generated_at="",
            trading_date="",
            session_state=MarketSessionState.POST_CLOSE,
            sync_health=SyncHealthState.INIT,
            active_source="",
            stale_seconds=0.0,
            total_asset=ZERO,
            total_market_value=ZERO,
            cash_available=ZERO,
            cash_frozen=ZERO,
            position_ratio=ZERO,
            daily_pnl=ZERO,
            daily_pnl_rate=ZERO,
            total_holding_pnl=ZERO,
            total_holding_pnl_rate=ZERO,
            total_realized_pnl=ZERO,
            total_cum_pnl=ZERO,
            positions=(),
            watchlist_groups=(),
            last_error=message,
        )
