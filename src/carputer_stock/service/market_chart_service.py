"""个股走势图表与迷你分时协调服务（二级缓存 + 交易时段 TTL + 主备源降级 + 实时融合）。

职责：
1. 协调独立行情缓存库 SqliteMarketCacheStore 与主备 ChartProvider（腾讯/东财）；
2. 对外提供线程安全、只读的 ChartSnapshot（分时/多周期前复权 K 线/MA5-10-20）与 SparklineSnapshot；
3. 交易时段按周期 TTL 增量刷新并融合实时 Quote 跳动，休市/盘后 100% 命中本地缓存零网络请求；
4. 后台温和节流预热追踪标的的当日分时 Sparkline，维护有界内存 LRU 保护 512MB RAM。
5. 对分时快照兼容缓存中旧版写入的均价单位偏差。
边界：不修改个人持仓账本，不直接渲染 UI，所有持久化仅读写独立 market_cache.db。
"""

from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal, DecimalException
import threading
import time
from typing import Callable

from carputer_stock.domain.indicators import (
    compute_kline_moving_averages,
    compute_price_moving_averages,
    merge_live_quote_into_intraday,
    merge_live_quote_into_kline_bars,
)
from carputer_stock.domain.market_hours import (
    CHINA_TZ,
    MarketSessionState,
    classify_market_session,
    now_china,
    resolve_effective_trading_date,
)
from carputer_stock.domain.models import (
    ChartPeriod,
    ChartSnapshot,
    IntradayPoint,
    KlineBar,
    MarketCacheStats,
    Quote,
    SparklineSnapshot,
    ZERO,
)
from carputer_stock.domain.symbol import normalize_symbol
from carputer_stock.domain.trade_markers import chart_trade_dates, group_chart_trades
from carputer_stock.infra.chart_provider import ChartProvider, IntradaySeriesResult, KlineSeriesResult
from carputer_stock.infra.market_cache_store import (
    IntradayCacheMeta,
    KlineCacheMeta,
    SqliteMarketCacheStore,
)
from carputer_stock.infra.observability import MetricsRegistry, get_logger
from carputer_stock.service.portfolio_service import PortfolioService


_LOGGER = get_logger("service.market_chart")

_MAX_CHART_LRU_ENTRIES = 32
_MAX_SPARKLINE_ENTRIES = 60
_FULL_SYNC_MAX_AGE_DAYS = 7
_SPARKLINE_WARM_INTERVAL_TRADING = 90.0
_SPARKLINE_WARM_INTERVAL_IDLE = 300.0
_SPARKLINE_THROTTLE_SECONDS = 0.8
_SPARKLINE_MAX_CONSECUTIVE_ERRORS = 2
_SPARKLINE_WARM_BATCH_SIZE = 30
_SPARKLINE_MAX_POINTS = 48
_LEGACY_AVERAGE_MULTIPLIER = Decimal("100")
_LEGACY_AVERAGE_PRICE_MARGIN = Decimal("5")

_ACTIVE_SESSIONS = frozenset({MarketSessionState.CALL_AUCTION, MarketSessionState.TRADING})

_INITIAL_FETCH_COUNTS: dict[ChartPeriod, int] = {
    ChartPeriod.M5: 120,
    ChartPeriod.M15: 120,
    ChartPeriod.M30: 120,
    ChartPeriod.M60: 120,
    ChartPeriod.D1: 160,
    ChartPeriod.W1: 120,
    ChartPeriod.MN1: 80,
}

_DELTA_FETCH_COUNTS: dict[ChartPeriod, int] = {
    ChartPeriod.M5: 24,
    ChartPeriod.M15: 20,
    ChartPeriod.M30: 16,
    ChartPeriod.M60: 16,
    ChartPeriod.D1: 10,
    ChartPeriod.W1: 6,
    ChartPeriod.MN1: 4,
}

_MAX_KEEP_BARS: dict[ChartPeriod, int] = {
    ChartPeriod.M5: 240,
    ChartPeriod.M15: 240,
    ChartPeriod.M30: 240,
    ChartPeriod.M60: 240,
    ChartPeriod.D1: 260,
    ChartPeriod.W1: 180,
    ChartPeriod.MN1: 120,
}

_TRADING_TTL_SECONDS: dict[ChartPeriod, float] = {
    ChartPeriod.INTRADAY: 30.0,
    ChartPeriod.M5: 60.0,
    ChartPeriod.M15: 120.0,
    ChartPeriod.M30: 180.0,
    ChartPeriod.M60: 180.0,
    ChartPeriod.D1: 120.0,
    ChartPeriod.W1: 180.0,
    ChartPeriod.MN1: 300.0,
}


def _to_china_dt(current_time: datetime) -> datetime:
    """将 datetime 规范为中国标准时间（UTC+8）。"""
    if current_time.tzinfo is None:
        return current_time.replace(tzinfo=CHINA_TZ)
    return current_time.astimezone(CHINA_TZ)


def _downsample_for_sparkline(
    points: Sequence[IntradayPoint],
    max_points: int = _SPARKLINE_MAX_POINTS,
) -> tuple[tuple[str, Decimal], ...]:
    """将分时序列等步长抽样为紧凑列表缩略线点集。"""
    total = len(points)
    if total <= max_points:
        return tuple((pt.minute_hhmm, pt.price) for pt in points)

    step = (total - 1) / float(max_points - 1)
    sampled: list[tuple[str, Decimal]] = []
    seen: set[int] = set()
    for slot in range(max_points):
        idx = min(total - 1, int(round(slot * step)))
        if idx in seen:
            continue
        seen.add(idx)
        sampled.append((points[idx].minute_hhmm, points[idx].price))

    return tuple(sampled)


def _days_between_iso(older_iso: str, newer_iso: str) -> int:
    """计算两个 'YYYY-MM-DD' 字符串相差天数，解析失败返回较大值触发校准。"""
    try:
        older = date.fromisoformat(older_iso.strip()[:10])
        newer = date.fromisoformat(newer_iso.strip()[:10])
        return abs((newer - older).days)
    except ValueError:
        return 9999


def _normalize_cached_intraday_averages(points: tuple[IntradayPoint, ...]) -> tuple[IntradayPoint, ...]:
    """只读校正旧分时均价，同一天的缓存可能混有不同供应商的分钟点。

    用当日最低成交价除以五和最高成交价乘以五划定范围。只修复低于下界且乘 100 后
    回到范围内的正均价。分钟量和落盘记录由调用方继续保留，无需迁移标记。
    """
    prices = [point.price for point in points if point.price > ZERO]
    if not prices:
        return points

    try:
        low = min(prices) / _LEGACY_AVERAGE_PRICE_MARGIN
        high = max(prices) * _LEGACY_AVERAGE_PRICE_MARGIN
    except DecimalException as exc:
        _LOGGER.debug("旧分时均价校正无法计算价格范围（%s）", type(exc).__name__)
        return points

    normalized = list(points)
    for index, point in enumerate(points):
        if point.cum_volume <= ZERO or not ZERO < point.avg_price < low:
            continue

        try:
            scaled = point.avg_price * _LEGACY_AVERAGE_MULTIPLIER
        except DecimalException as exc:
            _LOGGER.debug("旧分时均价校正无法还原候选均价（%s）", type(exc).__name__)
            continue

        if low <= scaled <= high:
            normalized[index] = replace(point, avg_price=scaled)
    return tuple(normalized)


class MarketChartService:
    """线程安全的个股分时/K 线走势协调与缓存服务。

    线程安全：所有公共方法均可从 Web 工作线程、UI 主循环与后台预热线程并发调用；
    网络请求在锁外执行，避免慢接口阻塞其他标的的缓存命中查询。
    """

    def __init__(
        self,
        cache_store: SqliteMarketCacheStore,
        providers: Sequence[ChartProvider],
        portfolio_service: PortfolioService,
        metrics: MetricsRegistry,
        clock: Callable[[], datetime] = now_china,
        epoch_clock: Callable[[], float] = time.time,
    ) -> None:
        if not providers:
            raise ValueError("至少需要配置一个图表数据源")

        self._store = cache_store
        self._providers = list(providers)
        self._portfolio_service = portfolio_service
        self._metrics = metrics
        self._clock = clock
        self._epoch_clock = epoch_clock

        self._lock = threading.RLock()
        self._active_provider_index = 0
        self._chart_lru: OrderedDict[tuple[str, ChartPeriod], ChartSnapshot] = OrderedDict()
        self._sparkline_lru: OrderedDict[str, SparklineSnapshot] = OrderedDict()
        self._spark_trade_revision = portfolio_service.get_trade_revision()
        self._visible_spark_symbols: tuple[str, ...] = ()
        self._sparkline_warm_cursor = 0
        self._inflight_keys: set[tuple[str, ChartPeriod]] = set()

        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._warmer_thread: threading.Thread | None = None

    def start(self) -> None:
        """启动后台温和 Sparkline 预热线程（幂等）。"""
        if self._warmer_thread is not None and self._warmer_thread.is_alive():
            return

        self._stop_event.clear()
        self._wake_event.clear()
        self._warmer_thread = threading.Thread(
            target=self._sparkline_warm_loop,
            name="sparkline-warmer",
            daemon=True,
        )
        self._warmer_thread.start()
        _LOGGER.info("图表缓存与 Sparkline 预热服务已启动")

    def stop(self, timeout_seconds: float = 3.0) -> None:
        """优雅停止后台预热线程。"""
        self._stop_event.set()
        self._wake_event.set()
        if self._warmer_thread is not None and self._warmer_thread.is_alive():
            self._warmer_thread.join(timeout=timeout_seconds)
        _LOGGER.info("图表缓存服务已停止")

    def wake_sparkline_warmer(self) -> None:
        """唤醒后台预热线程补充新追踪标的的分时缩略图。"""
        self._wake_event.set()

    def get_chart(
        self,
        raw_symbol: str,
        period: ChartPeriod,
        force_refresh: bool = False,
    ) -> ChartSnapshot:
        """获取指定标的与周期的走势快照（优先命中本地独立缓存库，必要时增量拉取并融合实时价）。"""
        symbol = normalize_symbol(raw_symbol)
        now_dt = _to_china_dt(self._clock())
        now_epoch = self._epoch_clock()
        session_state = classify_market_session(now_dt)
        effective_date = resolve_effective_trading_date(now_dt).isoformat()
        quote = self._portfolio_service.get_quote(symbol)
        stock_name = self._portfolio_service.get_symbol_display_name(symbol)

        if period == ChartPeriod.INTRADAY:
            snapshot = self._resolve_intraday_chart(
                symbol=symbol,
                stock_name=stock_name,
                quote=quote,
                now_dt=now_dt,
                now_epoch=now_epoch,
                session_state=session_state,
                effective_date=effective_date,
                force_refresh=force_refresh,
            )
            prices = [point.price for point in snapshot.intraday_points]
            ma5, ma10, ma20 = compute_price_moving_averages(prices)
            snapshot = replace(snapshot, ma5=ma5, ma10=ma10, ma20=ma20)
        else:
            snapshot = self._resolve_kline_chart(
                symbol=symbol,
                stock_name=stock_name,
                period=period,
                quote=quote,
                now_dt=now_dt,
                now_epoch=now_epoch,
                session_state=session_state,
                effective_date=effective_date,
                force_refresh=force_refresh,
            )

        revision = self._portfolio_service.get_trade_revision()
        date_range = chart_trade_dates(snapshot)
        if date_range:
            trades = self._portfolio_service.get_chart_trades(symbol, *date_range)
            snapshot = replace(snapshot, trade_markers=group_chart_trades(snapshot, trades))
        with self._lock:
            if revision == self._spark_revision_locked():
                if period == ChartPeriod.INTRADAY:
                    self._update_sparkline_from_chart(snapshot)
                self._put_chart_lru(symbol, period, snapshot)
        return snapshot

    def get_cached_chart_nonblocking(
        self,
        raw_symbol: str,
        period: ChartPeriod,
    ) -> ChartSnapshot | None:
        """零网络阻塞获取内存 LRU 中的走势快照（供直连模式 LCD 渲染帧调用）。"""
        try:
            symbol = normalize_symbol(raw_symbol)
        except ValueError:
            return None

        with self._lock:
            cached = self._chart_lru.get((symbol, period))
            if cached is not None:
                self._chart_lru.move_to_end((symbol, period))
                return cached

        return None

    def request_chart_async(
        self,
        raw_symbol: str,
        period: ChartPeriod,
        force_refresh: bool = False,
    ) -> None:
        """异步触发单只标的图表加载/刷新，绝不阻塞 UI 主线程。"""
        try:
            symbol = normalize_symbol(raw_symbol)
        except ValueError:
            return

        cache_key = (symbol, period)
        with self._lock:
            if cache_key in self._inflight_keys and not force_refresh:
                return
            self._inflight_keys.add(cache_key)

        def _worker() -> None:
            try:
                self.get_chart(symbol, period, force_refresh=force_refresh)
            except Exception as exc:
                _LOGGER.warning("异步加载图表失败(%s %s): %s", symbol, period.value, str(exc))
            finally:
                with self._lock:
                    self._inflight_keys.discard(cache_key)

        threading.Thread(
            target=_worker,
            name=f"chart-load-{symbol}-{period.value}",
            daemon=True,
        ).start()

    def _spark_revision_locked(self) -> int:
        """按最新已落盘的流水修订失效成交缓存，旧查询不能覆盖新修订。"""
        revision = self._portfolio_service.get_trade_revision()
        if revision != self._spark_trade_revision:
            self._sparkline_lru.clear()
            self._chart_lru.clear()
            self._spark_trade_revision = revision
        return revision

    def get_cached_sparklines_nonblocking(
        self, symbols: tuple[str, ...] | None = None,
    ) -> dict[str, SparklineSnapshot]:
        """直连屏幕逐帧只读内存，切页时唤醒后台补齐该页。"""
        with self._lock:
            if symbols is None:
                return dict(self._sparkline_lru)
            if symbols != self._visible_spark_symbols:
                self._visible_spark_symbols = symbols
                if symbols:
                    self._wake_event.set()
            return {sym: self._sparkline_lru[sym] for sym in symbols if sym in self._sparkline_lru}

    def get_sparklines(
        self,
        symbols: Sequence[str] | None = None,
    ) -> dict[str, SparklineSnapshot]:
        """返回指定（或全部已追踪）标的的迷你分时快照（纯内存/本地 SQLite，绝不阻塞公网请求）。"""
        raw_list = list(symbols) if symbols is not None else self._portfolio_service.get_tracked_symbols()
        normalized_list: list[str] = []
        for code in raw_list:
            try:
                normalized_list.append(normalize_symbol(code))
            except ValueError:
                continue

        result: dict[str, SparklineSnapshot] = {}
        missing_in_mem: list[str] = []

        with self._lock:
            revision = self._spark_revision_locked()
            for sym in normalized_list:
                cached = self._sparkline_lru.get(sym)
                if cached is not None:
                    result[sym] = cached
                else:
                    missing_in_mem.append(sym)

        if missing_in_mem:
            from_db = self._store.load_latest_sparklines(missing_in_mem, max_points=_SPARKLINE_MAX_POINTS)
            for sym, spark in from_db.items():
                chart = ChartSnapshot(sym, "", ChartPeriod.INTRADAY, spark.trading_date, spark.prev_close)
                trades = self._portfolio_service.get_chart_trades(sym, spark.trading_date, spark.trading_date)
                from_db[sym] = replace(spark, trade_markers=group_chart_trades(chart, trades))
            with self._lock:
                if revision == self._spark_revision_locked():
                    for sym, spark in from_db.items():
                        self._put_sparkline_lru_locked(sym, spark)
            result.update(from_db)

            if len(from_db) < len(missing_in_mem) and threading.current_thread() is not self._warmer_thread:
                self._wake_event.set()

        return result

    def get_cache_stats(self) -> MarketCacheStats:
        """返回独立行情缓存库体积、条数与内存累计命中率统计。"""
        counters = self._metrics.snapshot().counters
        return self._store.get_stats(
            cache_hit_count=counters.get("chart_cache_hit", 0),
            cache_miss_count=counters.get("chart_cache_miss", 0),
        )

    def clear_cache(self) -> MarketCacheStats:
        """清空独立行情缓存库与内存图表缓存（绝不影响个人账本）。"""
        with self._lock:
            self._chart_lru.clear()
            self._sparkline_lru.clear()
        self._store.clear_all()
        return self.get_cache_stats()

    def _resolve_intraday_chart(
        self,
        symbol: str,
        stock_name: str,
        quote: Quote | None,
        now_dt: datetime,
        now_epoch: float,
        session_state: MarketSessionState,
        effective_date: str,
        force_refresh: bool,
    ) -> ChartSnapshot:
        """按交易时段策略解析单只标的的当日分时走势快照。"""
        cached_points, meta = self._store.load_intraday_series(symbol)
        cached_points = _normalize_cached_intraday_averages(cached_points)

        is_hit = (not force_refresh) and self._is_intraday_cache_fresh(
            points=cached_points,
            meta=meta,
            now_epoch=now_epoch,
            session_state=session_state,
            effective_date=effective_date,
        )

        if is_hit and meta is not None:
            self._metrics.increment("chart_cache_hit")
            merged_points = merge_live_quote_into_intraday(cached_points, quote, now_dt, meta.trading_date)
            prev_close = self._resolve_prev_close(meta.prev_close, quote, merged_points)
            fetched_str = datetime.fromtimestamp(meta.last_fetched_epoch, tz=CHINA_TZ).strftime("%H:%M:%S")
            return ChartSnapshot(
                symbol=symbol,
                name=stock_name,
                period=ChartPeriod.INTRADAY,
                trading_date=meta.trading_date,
                prev_close=prev_close,
                intraday_points=merged_points,
                source=meta.source,
                cache_hit=True,
                fetched_at=fetched_str,
            )

        self._metrics.increment("chart_cache_miss")
        try:
            remote = self._fetch_intraday_with_failover(symbol)
            resolved_date = remote.trading_date or effective_date
            prev_close = self._resolve_prev_close(remote.prev_close, quote, remote.points)
            is_final = self._should_mark_intraday_final(
                session_state=session_state,
                trading_date=resolved_date,
                effective_date=effective_date,
                points=remote.points,
            )
            if remote.points:
                self._store.save_intraday_series(
                    symbol=symbol,
                    trading_date=resolved_date,
                    prev_close=prev_close,
                    points=remote.points,
                    source=remote.source,
                    fetched_epoch=now_epoch,
                    is_final=is_final,
                )
            merged_points = merge_live_quote_into_intraday(remote.points, quote, now_dt, resolved_date)
            return ChartSnapshot(
                symbol=symbol,
                name=stock_name,
                period=ChartPeriod.INTRADAY,
                trading_date=resolved_date,
                prev_close=prev_close,
                intraday_points=merged_points,
                source=remote.source,
                cache_hit=False,
                fetched_at=now_dt.strftime("%H:%M:%S"),
            )
        except Exception as exc:
            error_text = str(exc)
            _LOGGER.warning("分时走势拉取失败(%s): %s", symbol, error_text)
            if cached_points and meta is not None:
                prev_close = self._resolve_prev_close(meta.prev_close, quote, cached_points)
                fetched_str = datetime.fromtimestamp(meta.last_fetched_epoch, tz=CHINA_TZ).strftime("%H:%M:%S")
                return ChartSnapshot(
                    symbol=symbol,
                    name=stock_name,
                    period=ChartPeriod.INTRADAY,
                    trading_date=meta.trading_date,
                    prev_close=prev_close,
                    intraday_points=cached_points,
                    source=meta.source,
                    cache_hit=True,
                    fetched_at=fetched_str,
                    is_stale=True,
                    error_message=error_text,
                )

            return ChartSnapshot(
                symbol=symbol,
                name=stock_name,
                period=ChartPeriod.INTRADAY,
                trading_date=effective_date,
                prev_close=quote.prev_close if quote is not None else ZERO,
                error_message=error_text,
            )

    def _resolve_kline_chart(
        self,
        symbol: str,
        stock_name: str,
        period: ChartPeriod,
        quote: Quote | None,
        now_dt: datetime,
        now_epoch: float,
        session_state: MarketSessionState,
        effective_date: str,
        force_refresh: bool,
    ) -> ChartSnapshot:
        """按分级缓存策略解析多周期前复权 K 线，并计算 MA5/MA10/MA20。"""
        cached_bars, meta = self._store.load_kline_bars(symbol, period, limit=_INITIAL_FETCH_COUNTS[period])
        is_hit = (not force_refresh) and self._is_kline_cache_fresh(
            period=period,
            bars=cached_bars,
            meta=meta,
            now_epoch=now_epoch,
            session_state=session_state,
            effective_date=effective_date,
        )

        if is_hit and meta is not None:
            self._metrics.increment("chart_cache_hit")
            merged_bars = merge_live_quote_into_kline_bars(cached_bars, period, quote, effective_date)
            ma5, ma10, ma20 = compute_kline_moving_averages(merged_bars)
            prev_close = self._resolve_kline_prev_close(merged_bars, quote)
            fetched_str = datetime.fromtimestamp(meta.last_fetched_epoch, tz=CHINA_TZ).strftime("%H:%M:%S")
            return ChartSnapshot(
                symbol=symbol,
                name=stock_name,
                period=period,
                trading_date=effective_date,
                prev_close=prev_close,
                bars=merged_bars,
                ma5=ma5,
                ma10=ma10,
                ma20=ma20,
                source=meta.source,
                cache_hit=True,
                fetched_at=fetched_str,
            )

        self._metrics.increment("chart_cache_miss")
        need_full_sync = (
            force_refresh
            or meta is None
            or not cached_bars
            or (
                period in (ChartPeriod.D1, ChartPeriod.W1, ChartPeriod.MN1)
                and _days_between_iso(meta.last_full_sync_date, effective_date) >= _FULL_SYNC_MAX_AGE_DAYS
            )
        )
        fetch_count = _INITIAL_FETCH_COUNTS[period] if need_full_sync else _DELTA_FETCH_COUNTS[period]

        try:
            remote = self._fetch_kline_with_failover(symbol, period, fetch_count)
            is_full_write = need_full_sync

            if not is_full_write and self._store.has_ex_rights_price_jump(symbol, period, remote.bars):
                _LOGGER.info("检测到 %s (%s) 前复权价格跳变，自动触发全量校准", symbol, period.value)
                remote = self._fetch_kline_with_failover(symbol, period, _INITIAL_FETCH_COUNTS[period])
                is_full_write = True

            if remote.bars:
                self._store.save_kline_bars(
                    symbol=symbol,
                    period=period,
                    bars=remote.bars,
                    source=remote.source,
                    fetched_epoch=now_epoch,
                    is_full_sync=is_full_write,
                    sync_date=effective_date if is_full_write else "",
                    max_keep=_MAX_KEEP_BARS[period],
                )
            reloaded_bars, _ = self._store.load_kline_bars(symbol, period, limit=_INITIAL_FETCH_COUNTS[period])
            final_bars = reloaded_bars if reloaded_bars else remote.bars
            merged_bars = merge_live_quote_into_kline_bars(final_bars, period, quote, effective_date)
            ma5, ma10, ma20 = compute_kline_moving_averages(merged_bars)
            prev_close = self._resolve_kline_prev_close(merged_bars, quote)
            return ChartSnapshot(
                symbol=symbol,
                name=stock_name,
                period=period,
                trading_date=effective_date,
                prev_close=prev_close,
                bars=merged_bars,
                ma5=ma5,
                ma10=ma10,
                ma20=ma20,
                source=remote.source,
                cache_hit=False,
                fetched_at=now_dt.strftime("%H:%M:%S"),
            )
        except Exception as exc:
            error_text = str(exc)
            _LOGGER.warning("K 线拉取失败(%s %s): %s", symbol, period.value, error_text)
            if cached_bars and meta is not None:
                merged_bars = merge_live_quote_into_kline_bars(cached_bars, period, quote, effective_date)
                ma5, ma10, ma20 = compute_kline_moving_averages(merged_bars)
                prev_close = self._resolve_kline_prev_close(merged_bars, quote)
                fetched_str = datetime.fromtimestamp(meta.last_fetched_epoch, tz=CHINA_TZ).strftime("%H:%M:%S")
                return ChartSnapshot(
                    symbol=symbol,
                    name=stock_name,
                    period=period,
                    trading_date=effective_date,
                    prev_close=prev_close,
                    bars=merged_bars,
                    ma5=ma5,
                    ma10=ma10,
                    ma20=ma20,
                    source=meta.source,
                    cache_hit=True,
                    fetched_at=fetched_str,
                    is_stale=True,
                    error_message=error_text,
                )

            return ChartSnapshot(
                symbol=symbol,
                name=stock_name,
                period=period,
                trading_date=effective_date,
                prev_close=quote.prev_close if quote is not None else ZERO,
                error_message=error_text,
            )

    def _is_intraday_cache_fresh(
        self,
        points: Sequence[IntradayPoint],
        meta: IntradayCacheMeta | None,
        now_epoch: float,
        session_state: MarketSessionState,
        effective_date: str,
    ) -> bool:
        """判定分时缓存是否可直接命中（盘后/周末覆盖收盘后 100% 命中，零请求）。"""
        if meta is None or not points:
            return False

        age_seconds = max(0.0, now_epoch - meta.last_fetched_epoch)
        if session_state in _ACTIVE_SESSIONS:
            return meta.trading_date == effective_date and age_seconds < _TRADING_TTL_SECONDS[ChartPeriod.INTRADAY]

        if session_state == MarketSessionState.MIDDAY_BREAK:
            return meta.trading_date == effective_date and points[-1].minute_hhmm >= "11:30"

        if session_state == MarketSessionState.PRE_OPEN:
            return meta.is_final or age_seconds < 120.0

        # POST_CLOSE / CLOSED_WEEKEND：已落库该交易日收盘终态则永久命中，零网络请求
        if meta.is_final and meta.trading_date >= effective_date:
            return True

        return meta.trading_date == effective_date and points[-1].minute_hhmm >= "15:00"

    def _is_kline_cache_fresh(
        self,
        period: ChartPeriod,
        bars: Sequence[KlineBar],
        meta: KlineCacheMeta | None,
        now_epoch: float,
        session_state: MarketSessionState,
        effective_date: str,
    ) -> bool:
        """判定多周期 K 线缓存是否可直接命中。"""
        if meta is None or not bars:
            return False

        if (
            period in (ChartPeriod.D1, ChartPeriod.W1, ChartPeriod.MN1)
            and _days_between_iso(meta.last_full_sync_date, effective_date) >= _FULL_SYNC_MAX_AGE_DAYS
        ):
            return False

        age_seconds = max(0.0, now_epoch - meta.last_fetched_epoch)
        if session_state in _ACTIVE_SESSIONS:
            return age_seconds < _TRADING_TTL_SECONDS[period]

        if session_state == MarketSessionState.PRE_OPEN:
            return age_seconds < 300.0 or bool(meta.last_bar_time)

        if period in (ChartPeriod.D1, ChartPeriod.W1, ChartPeriod.MN1):
            if session_state == MarketSessionState.MIDDAY_BREAK:
                return meta.last_bar_time[:10] >= effective_date and age_seconds < 600.0
            # 收盘/休市态：缓存末根已达最近交易日且拉取于收盘后（或已存在对应日期），直接命中
            return meta.last_bar_time[:10] >= effective_date

        # 分钟级 K 线：盘后已涵盖 15:00 末根即永久命中
        if session_state == MarketSessionState.MIDDAY_BREAK:
            return meta.last_bar_time >= f"{effective_date} 11:30"

        return meta.last_bar_time >= f"{effective_date} 15:00"

    def _should_mark_intraday_final(
        self,
        session_state: MarketSessionState,
        trading_date: str,
        effective_date: str,
        points: Sequence[IntradayPoint],
    ) -> bool:
        """判定拉取到的分时数据是否已达该交易日终态（收盘后不再变动）。"""
        if not points:
            return False

        if trading_date < effective_date:
            return True

        if session_state in (MarketSessionState.POST_CLOSE, MarketSessionState.CLOSED_WEEKEND):
            return points[-1].minute_hhmm >= "14:55"

        return False

    def _fetch_intraday_with_failover(self, symbol: str) -> IntradaySeriesResult:
        """按主备顺序拉取分时数据，主源异常时自动切备源并记录指标。"""
        provider_count = len(self._providers)
        last_error = ""
        with self._lock:
            start_idx = self._active_provider_index

        for offset in range(provider_count):
            idx = (start_idx + offset) % provider_count
            provider = self._providers[idx]
            try:
                result = provider.fetch_intraday(symbol)
            except Exception as exc:
                self._metrics.increment("chart_fetch_error")
                last_error = f"{provider.provider_name}: {exc}"
                _LOGGER.warning("分时源拉取失败: %s", last_error)
                continue

            if not result.points:
                self._metrics.increment("chart_fetch_error")
                last_error = f"{provider.provider_name}: 分时序列为空"
                continue

            self._record_provider_success(idx, start_idx)
            return result

        raise RuntimeError(last_error or "所有分时数据源均不可用")

    def _fetch_kline_with_failover(
        self,
        symbol: str,
        period: ChartPeriod,
        count: int,
    ) -> KlineSeriesResult:
        """按主备顺序拉取前复权 K 线，主源异常时自动切备源并记录指标。"""
        provider_count = len(self._providers)
        last_error = ""
        with self._lock:
            start_idx = self._active_provider_index

        for offset in range(provider_count):
            idx = (start_idx + offset) % provider_count
            provider = self._providers[idx]
            try:
                result = provider.fetch_kline(symbol, period, count=count)
            except Exception as exc:
                self._metrics.increment("chart_fetch_error")
                last_error = f"{provider.provider_name}: {exc}"
                _LOGGER.warning("K 线源拉取失败: %s", last_error)
                continue

            if not result.bars:
                self._metrics.increment("chart_fetch_error")
                last_error = f"{provider.provider_name}: K 线序列为空"
                continue

            self._record_provider_success(idx, start_idx)
            return result

        raise RuntimeError(last_error or "所有 K 线数据源均不可用")

    def _record_provider_success(self, active_idx: int, prev_idx: int) -> None:
        """记录图表拉取成功并在发生源切换时递增切换计数器。"""
        with self._lock:
            if active_idx != self._active_provider_index:
                self._metrics.increment("chart_source_switch")
                _LOGGER.warning(
                    "图表数据源切换: %s -> %s",
                    self._providers[prev_idx].provider_name,
                    self._providers[active_idx].provider_name,
                )
                self._active_provider_index = active_idx

        self._metrics.increment("chart_fetch_ok")

    def _sparkline_warm_loop(self) -> None:
        """温和节流后台预热追踪标的的当日分时缩略图，避免并发洪泛触发限流。"""
        while not self._stop_event.is_set():
            self._wake_event.clear()
            try:
                with self._lock:
                    visible = self._visible_spark_symbols
                if visible:
                    self.get_sparklines(visible)
                self.warm_sparklines_once()
            except Exception as exc:
                _LOGGER.warning("后台 Sparkline 预热轮次异常: %s", str(exc))

            session = classify_market_session(_to_china_dt(self._clock()))
            sleep_sec = (
                _SPARKLINE_WARM_INTERVAL_TRADING
                if session in _ACTIVE_SESSIONS
                else _SPARKLINE_WARM_INTERVAL_IDLE
            )
            self._wake_event.wait(timeout=sleep_sec)

    def warm_sparklines_once(self) -> int:
        """每轮按序预热一批，下一轮从上次尝试的位置继续；连续失败时提前退避。"""
        symbols = self._portfolio_service.get_tracked_symbols()
        if not symbols:
            return 0
        warmed = 0
        consecutive_errors = 0
        for _ in range(min(len(symbols), _SPARKLINE_WARM_BATCH_SIZE)):
            if self._stop_event.is_set():
                break
            with self._lock:
                index = self._sparkline_warm_cursor % len(symbols)
                sym = symbols[index]
                self._sparkline_warm_cursor = (index + 1) % len(symbols)
            snap = self.get_chart(sym, ChartPeriod.INTRADAY, force_refresh=False)
            if snap.intraday_points and not snap.error_message:
                warmed += 1
                consecutive_errors = 0
            elif snap.error_message:
                consecutive_errors += 1
                if consecutive_errors >= _SPARKLINE_MAX_CONSECUTIVE_ERRORS:
                    _LOGGER.warning("后台 Sparkline 预热连续失败 %d 次，本轮提前退避", consecutive_errors)
                    break

            if not snap.cache_hit:
                self._stop_event.wait(timeout=_SPARKLINE_THROTTLE_SECONDS)

        return warmed

    def _put_chart_lru(self, symbol: str, period: ChartPeriod, snapshot: ChartSnapshot) -> None:
        """写入有界内存 LRU 图表缓存。"""
        key = (symbol, period)
        with self._lock:
            self._chart_lru[key] = snapshot
            self._chart_lru.move_to_end(key)
            while len(self._chart_lru) > _MAX_CHART_LRU_ENTRIES:
                self._chart_lru.popitem(last=False)

    def _update_sparkline_from_chart(self, snapshot: ChartSnapshot) -> None:
        """在行情加载线程内将分时曲线与成交标记一起发布给列表。"""
        if not snapshot.intraday_points:
            return
        spark = SparklineSnapshot(
            symbol=snapshot.symbol,
            trading_date=snapshot.trading_date,
            prev_close=snapshot.prev_close,
            points=_downsample_for_sparkline(snapshot.intraday_points),
            trade_markers=snapshot.trade_markers,
        )
        with self._lock:
            self._put_sparkline_lru_locked(snapshot.symbol, spark)

    def _put_sparkline_lru_locked(self, symbol: str, spark: SparklineSnapshot) -> None:
        """在持锁状态下写入有界内存 Sparkline LRU。"""
        self._sparkline_lru[symbol] = spark
        self._sparkline_lru.move_to_end(symbol)
        while len(self._sparkline_lru) > _MAX_SPARKLINE_ENTRIES:
            # Web 批量读取也使用此缓存，先逐出当前 LCD 可见行以外的证券。
            oldest = next(iter(self._sparkline_lru))
            victim = next((sym for sym in self._sparkline_lru if sym not in self._visible_spark_symbols), oldest)
            del self._sparkline_lru[victim]

    @staticmethod
    def _resolve_prev_close(
        meta_prev: Decimal,
        quote: Quote | None,
        points: Sequence[IntradayPoint],
    ) -> Decimal:
        """优先取实时 Quote 昨收，其次取分时元数据昨收，最后回退首点价格。"""
        if quote is not None and quote.prev_close > ZERO:
            return quote.prev_close
        if meta_prev > ZERO:
            return meta_prev
        if points:
            return points[0].price
        return ZERO

    @staticmethod
    def _resolve_kline_prev_close(bars: Sequence[KlineBar], quote: Quote | None) -> Decimal:
        """解析 K 线视图参考基准价。"""
        if quote is not None and quote.prev_close > ZERO:
            return quote.prev_close
        if len(bars) >= 2:
            return bars[-2].close_price
        if bars:
            return bars[0].open_price
        return ZERO
