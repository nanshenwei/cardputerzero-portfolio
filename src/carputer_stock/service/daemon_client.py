"""前台薄显示客户端（连接常驻后台守护进程的只读快照拉取器）。

职责：
1. 探测本机后台守护进程（127.0.0.1:<port>/api/ui-state）是否在线；
2. 在后台守护线程中高频拉取最新只读快照、运行策略与可观测指标，并缓存在内存中供 LCD 零阻塞渲染；
3. 提供非阻塞的异步刷新唤醒（POST /api/refresh），避免 UI 渲染帧执行网络 IO（遵循附录 B.1）。
边界：仅作为只读展示数据源与刷新触发器；不直接读写账本文件，不拉取外部公网行情。
"""

from collections import OrderedDict
from decimal import Decimal
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from carputer_stock.domain.market_hours import MarketSessionState
from carputer_stock.domain.models import (
    ChartPeriod,
    ChartSnapshot,
    ChartTradeMarker,
    IntradayPoint,
    KlineBar,
    MarketCacheStats,
    PortfolioSnapshot,
    PositionSnapshot,
    RuntimeSettings,
    SparklineSnapshot,
    SyncHealthState,
    WatchlistGroupSnapshot,
    WatchlistItemSnapshot,
    ZERO,
    normalize_chart_period,
)
from carputer_stock.domain.symbol import SecurityType
from carputer_stock.infra.observability import MetricsSnapshot, get_logger


_LOGGER = get_logger("service.daemon_client")
_MAX_CLIENT_CHART_CACHE = 24
_SPARKLINE_POLL_SECONDS = 15.0
_CACHE_STATS_POLL_SECONDS = 30.0


def _dec(raw_value: object) -> Decimal:
    """安全将 JSON 字段解析为 Decimal，异常时回退 0。"""
    try:
        return Decimal(str(raw_value))
    except Exception:
        return ZERO


def _opt_dec(raw_value: object) -> Decimal | None:
    """安全将可选 JSON 数值字段解析为 Decimal，None 或非法值返回 None。"""
    if raw_value is None or str(raw_value).strip() == "":
        return None
    try:
        parsed = Decimal(str(raw_value))
        return parsed if parsed.is_finite() else None
    except Exception:
        return None


def _opt_int(raw_value: object) -> int | None:
    """安全将可选 JSON 整数字段解析为 int。"""
    if raw_value is None or isinstance(raw_value, bool):
        return None
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return None


def deserialize_chart_snapshot(raw: dict[str, object]) -> ChartSnapshot:
    """将 /api/chart 响应 JSON 字典还原为不可变 ChartSnapshot。"""
    period = normalize_chart_period(raw.get("period"), default=ChartPeriod.INTRADAY)
    raw_bars = raw.get("bars", [])
    bars: list[KlineBar] = []
    if isinstance(raw_bars, list):
        for entry in raw_bars:
            if not isinstance(entry, dict):
                continue
            bars.append(
                KlineBar(
                    bar_time=str(entry.get("bar_time", "")),
                    open_price=_dec(entry.get("open", "0")),
                    high_price=_dec(entry.get("high", "0")),
                    low_price=_dec(entry.get("low", "0")),
                    close_price=_dec(entry.get("close", "0")),
                    volume=_dec(entry.get("volume", "0")),
                    amount=_dec(entry.get("amount", "0")),
                )
            )

    raw_pts = raw.get("intraday_points", [])
    points: list[IntradayPoint] = []
    if isinstance(raw_pts, list):
        for entry in raw_pts:
            if not isinstance(entry, dict):
                continue
            points.append(
                IntradayPoint(
                    minute_hhmm=str(entry.get("minute", "")),
                    price=_dec(entry.get("price", "0")),
                    avg_price=_dec(entry.get("avg_price", "0")),
                    volume=_dec(entry.get("volume", "0")),
                    cum_volume=_dec(entry.get("cum_volume", "0")),
                )
            )

    ma_node = raw.get("ma")
    ma5: list[Decimal | None] = []
    ma10: list[Decimal | None] = []
    ma20: list[Decimal | None] = []
    if isinstance(ma_node, dict):
        for key, target in (("ma5", ma5), ("ma10", ma10), ("ma20", ma20)):
            arr = ma_node.get(key)
            if isinstance(arr, list):
                target.extend(_opt_dec(val) for val in arr)

    return ChartSnapshot(
        symbol=str(raw.get("symbol", "")),
        name=str(raw.get("name", "")),
        period=period,
        trading_date=str(raw.get("trading_date", "")),
        prev_close=_dec(raw.get("prev_close", "0")),
        bars=tuple(bars),
        intraday_points=tuple(points),
        trade_markers=ChartTradeMarker.decode_list(raw.get("trade_markers", [])),
        ma5=tuple(ma5),
        ma10=tuple(ma10),
        ma20=tuple(ma20),
        source=str(raw.get("source", "")),
        cache_hit=bool(raw.get("cache_hit", False)),
        fetched_at=str(raw.get("fetched_at", "")),
        is_stale=bool(raw.get("is_stale", False)),
        error_message=str(raw.get("error_message", "")),
    )


def deserialize_sparklines(raw: dict[str, object]) -> dict[str, SparklineSnapshot]:
    """将 /api/sparklines 响应字典还原为 {symbol: SparklineSnapshot}。"""
    items_node = raw.get("items")
    if not isinstance(items_node, dict):
        return {}

    result: dict[str, SparklineSnapshot] = {}
    for sym, entry in items_node.items():
        if not isinstance(entry, dict):
            continue
        raw_pts = entry.get("points", [])
        parsed_pts: list[tuple[str, Decimal]] = []
        if isinstance(raw_pts, list):
            for pair in raw_pts:
                if isinstance(pair, list) and len(pair) >= 2:
                    parsed_pts.append((str(pair[0]), _dec(pair[1])))
        result[str(sym)] = SparklineSnapshot(
            symbol=str(entry.get("symbol", sym)),
            trading_date=str(entry.get("trading_date", "")),
            prev_close=_dec(entry.get("prev_close", "0")),
            points=tuple(parsed_pts),
            trade_markers=ChartTradeMarker.decode_list(entry.get("trade_markers", [])),
        )
    return result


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
                    pe_dynamic=_opt_dec(item.get("pe_dynamic")),
                    pe_static=_opt_dec(item.get("pe_static")),
                    pe_ttm=_opt_dec(item.get("pe_ttm")),
                    pb=_opt_dec(item.get("pb")),
                    total_market_cap=_opt_dec(item.get("total_market_cap")),
                    float_market_cap=_opt_dec(item.get("float_market_cap")),
                    turnover_rate=_opt_dec(item.get("turnover_rate")),
                    amplitude=_opt_dec(item.get("amplitude")),
                    volume_lots=_opt_int(item.get("volume_lots")),
                    amount_wan=_opt_dec(item.get("amount_wan")),
                    limit_up_price=_opt_dec(item.get("limit_up_price")),
                    limit_down_price=_opt_dec(item.get("limit_down_price")),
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
                            pe_dynamic=_opt_dec(entry.get("pe_dynamic")),
                            pe_static=_opt_dec(entry.get("pe_static")),
                            pe_ttm=_opt_dec(entry.get("pe_ttm")),
                            pb=_opt_dec(entry.get("pb")),
                            total_market_cap=_opt_dec(entry.get("total_market_cap")),
                            float_market_cap=_opt_dec(entry.get("float_market_cap")),
                            turnover_rate=_opt_dec(entry.get("turnover_rate")),
                            amplitude=_opt_dec(entry.get("amplitude")),
                            volume_lots=_opt_int(entry.get("volume_lots")),
                            amount_wan=_opt_dec(entry.get("amount_wan")),
                            limit_up_price=_opt_dec(entry.get("limit_up_price")),
                            limit_down_price=_opt_dec(entry.get("limit_down_price")),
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
        write_pin: str = "",
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._poll_interval = max(0.2, poll_interval_seconds)
        self._timeout = max(0.3, timeout_seconds)
        self._write_pin = write_pin.strip()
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
        self._charts: OrderedDict[tuple[str, ChartPeriod], ChartSnapshot] = OrderedDict()
        self._chart_inflight: set[tuple[str, ChartPeriod]] = set()
        self._sparklines: dict[str, SparklineSnapshot] = {}
        self._cache_stats: MarketCacheStats | None = None
        self._last_sparkline_poll: float = 0.0
        self._last_cache_stats_poll: float = 0.0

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

    def get_sparklines(self, symbols: tuple[str, ...] | None = None) -> dict[str, SparklineSnapshot]:
        """返回最新缓存的列表迷你分时快照字典（零网络、零阻塞）。"""
        with self._lock:
            if symbols is None:
                return dict(self._sparklines)
            return {sym: self._sparklines[sym] for sym in symbols if sym in self._sparklines}

    def get_cache_stats(self) -> MarketCacheStats | None:
        """返回最新缓存的独立行情库统计快照。"""
        with self._lock:
            return self._cache_stats

    def get_cached_chart_nonblocking(self, symbol: str, period: ChartPeriod) -> ChartSnapshot | None:
        """从本地内存缓存零阻塞读取指定标的走势快照。"""
        key = (symbol.strip().lower(), period)
        with self._lock:
            snap = self._charts.get(key)
            if snap is not None:
                self._charts.move_to_end(key)
            return snap

    def request_chart_async(
        self,
        symbol: str,
        period: ChartPeriod,
        force_refresh: bool = False,
    ) -> None:
        """异步从后台守护进程拉取 /api/chart 写入内存缓存，不阻塞 UI 渲染循环。"""
        norm_sym = symbol.strip().lower()
        key = (norm_sym, period)
        with self._lock:
            if key in self._chart_inflight and not force_refresh:
                return
            self._chart_inflight.add(key)

        threading.Thread(
            target=self._fetch_chart_worker,
            args=(norm_sym, period, force_refresh),
            name=f"daemon-chart-{norm_sym}-{period.value}",
            daemon=True,
        ).start()

    def update_runtime_settings_async(self, patch: dict[str, object]) -> None:
        """异步向后台守护进程提交局部运行设置更新（如按键切像素风格）。"""
        threading.Thread(
            target=self._post_settings_async,
            args=(dict(patch),),
            name="daemon-settings-patch",
            daemon=True,
        ).start()

    def _fetch_chart_worker(self, symbol: str, period: ChartPeriod, force_refresh: bool) -> None:
        """拉取守护进程 /api/chart 并更新有界内存缓存。"""
        key = (symbol, period)
        query = urllib.parse.urlencode(
            {
                "symbol": symbol,
                "period": period.value,
                "force": "1" if force_refresh else "0",
            }
        )
        url = f"{self._base_url}/api/chart?{query}"
        request = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=max(4.0, self._timeout * 3.0)) as response:
                if int(response.status) == 200:
                    payload = json.loads(response.read().decode("utf-8"))
                    if isinstance(payload, dict) and payload.get("ok"):
                        chart_snap = deserialize_chart_snapshot(payload)
                        with self._lock:
                            self._charts[key] = chart_snap
                            self._charts.move_to_end(key)
                            while len(self._charts) > _MAX_CLIENT_CHART_CACHE:
                                self._charts.popitem(last=False)
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError) as exc:
            _LOGGER.warning("向守护进程拉取走势图失败(%s %s): %s", symbol, period.value, str(exc))
        finally:
            with self._lock:
                self._chart_inflight.discard(key)

    def _post_settings_async(self, patch: dict[str, object]) -> None:
        """向守护进程发送 POST /api/settings 更新设置。"""
        url = f"{self._base_url}/api/settings"
        raw_body = json.dumps(patch, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=raw_body, method="POST")
        request.add_header("Content-Type", "application/json")
        if self._write_pin:
            request.add_header("X-Write-Pin", self._write_pin)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                if int(response.status) == 200:
                    payload = json.loads(response.read().decode("utf-8"))
                    raw_settings = payload.get("runtime_settings") if isinstance(payload, dict) else None
                    if isinstance(raw_settings, dict):
                        with self._lock:
                            self._settings = RuntimeSettings.from_dict(raw_settings)
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError) as exc:
            _LOGGER.warning("同步运行设置至守护进程失败: %s", str(exc))
        finally:
            self._wake_event.set()

    def _poll_sparklines_and_stats_if_due(self) -> None:
        """低频拉取列表迷你分时与缓存统计，避免加重本机轮询负担。"""
        now_mono = time.monotonic()
        if (now_mono - self._last_sparkline_poll) >= _SPARKLINE_POLL_SECONDS:
            self._last_sparkline_poll = now_mono
            url = f"{self._base_url}/api/sparklines"
            try:
                with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=self._timeout) as resp:
                    if int(resp.status) == 200:
                        payload = json.loads(resp.read().decode("utf-8"))
                        if isinstance(payload, dict) and payload.get("ok"):
                            parsed = deserialize_sparklines(payload)
                            with self._lock:
                                self._sparklines = parsed
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
                pass

        if (now_mono - self._last_cache_stats_poll) >= _CACHE_STATS_POLL_SECONDS:
            self._last_cache_stats_poll = now_mono
            url = f"{self._base_url}/api/market-cache/stats"
            try:
                with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=self._timeout) as resp:
                    if int(resp.status) == 200:
                        payload = json.loads(resp.read().decode("utf-8"))
                        stats_node = payload.get("stats") if isinstance(payload, dict) else None
                        if isinstance(stats_node, dict):
                            stats = MarketCacheStats(
                                db_path=str(stats_node.get("db_path", "")),
                                db_size_bytes=int(stats_node.get("db_size_bytes", 0)),
                                symbol_count=int(stats_node.get("symbol_count", 0)),
                                kline_bar_count=int(stats_node.get("kline_bar_count", 0)),
                                intraday_point_count=int(stats_node.get("intraday_point_count", 0)),
                                cache_hit_count=int(stats_node.get("cache_hit_count", 0)),
                                cache_miss_count=int(stats_node.get("cache_miss_count", 0)),
                            )
                            with self._lock:
                                self._cache_stats = stats
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
                pass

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
                self._poll_sparklines_and_stats_if_due()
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
