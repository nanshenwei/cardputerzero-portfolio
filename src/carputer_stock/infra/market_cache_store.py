"""独立股票历史行情缓存库（data/market_cache.db，与个人账本 ledger.db 物理隔离）。

职责：
1. 在独立 SQLite WAL 数据库中缓存多周期前复权 K 线（kline_bars）与分时走势点（intraday_points）；
2. 维护缓存元数据（kline_meta / intraday_meta）用于增量更新、盘后零请求命中与除权跳变检测；
3. 自动按单票上限裁剪过期历史分钟与超期分时记录，控制磁盘体积适配嵌入式设备；
4. 损坏时支持自动重建空缓存库，绝不影响主账本 ledger.db 的安全性与可用性。
边界：只负责历史行情缓存的持久化读写、裁剪与统计，不发起网络请求、不执行技术指标计算。
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
import sqlite3
import threading

from carputer_stock.domain.models import (
    ChartPeriod,
    IntradayPoint,
    KlineBar,
    MarketCacheStats,
    SparklineSnapshot,
    ZERO,
)
from carputer_stock.infra.observability import get_logger


_LOGGER = get_logger("infra.market_cache_store")
_CACHE_SCHEMA_VERSION = "1"
_EX_RIGHTS_DIFF_THRESHOLD = Decimal("0.01")


@dataclass(frozen=True)
class KlineCacheMeta:
    """单标的某周期 K 线缓存元数据。"""

    symbol: str
    period: ChartPeriod
    adjust_type: str
    last_bar_time: str
    last_fetched_epoch: float
    last_full_sync_date: str
    source: str


@dataclass(frozen=True)
class IntradayCacheMeta:
    """单标的某交易日分时缓存元数据。"""

    symbol: str
    trading_date: str
    prev_close: Decimal
    last_fetched_epoch: float
    source: str
    is_final: bool


def _safe_decimal(raw_value: object, fallback: Decimal = ZERO) -> Decimal:
    """将数据库字段安全转换为 Decimal。"""
    try:
        parsed = Decimal(str(raw_value))
        return parsed if parsed.is_finite() else fallback
    except (InvalidOperation, ValueError):
        return fallback


class SqliteMarketCacheStore:
    """独立股票历史行情 SQLite 缓存适配器。

    线程安全：内部通过可重入锁串行化写操作与自动重建流程；所有公共方法均可跨线程安全调用。
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._lock = threading.RLock()
        self._write_revision = 0

    @property
    def db_path(self) -> Path:
        """独立行情缓存 SQLite 文件路径。"""
        return self._db_path

    @property
    def write_revision(self) -> int:
        """单调递增的缓存写入版本号，供上层内存镜像零 IO 检测落盘变更。"""
        with self._lock:
            return self._write_revision

    def save_kline_bars(
        self,
        symbol: str,
        period: ChartPeriod,
        bars: Sequence[KlineBar],
        source: str,
        fetched_epoch: float,
        is_full_sync: bool = False,
        sync_date: str = "",
        max_keep: int = 260,
    ) -> None:
        """原子写入或增量合并 K 线数据，并裁剪超出保留上限的旧历史行。

        Args:
            symbol: 标准证券代码。
            period: K 线周期（不支持 INTRADAY）。
            bars: 按时间升序排列的 K 线序列。
            source: 上游数据源名称。
            fetched_epoch: 本次拉取 Unix 时间戳（秒）。
            is_full_sync: True 时先清空该标的该周期旧记录再重写（用于除权全量校准）。
            sync_date: 全量校准日期（YYYY-MM-DD）。
            max_keep: 单票单周期最大保留根数。
        """
        if period == ChartPeriod.INTRADAY:
            raise ValueError("分时数据请使用 save_intraday_series 写入")

        keep_limit = max(20, int(max_keep))
        with self._lock:
            self._ensure_schema_safe()
            try:
                with self._connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if is_full_sync:
                        conn.execute(
                            "DELETE FROM kline_bars WHERE symbol = ? AND period = ?",
                            (symbol, period.value),
                        )

                    for bar in bars:
                        conn.execute(
                            "INSERT INTO kline_bars("
                            "symbol, period, bar_time, open_price, high_price, low_price, "
                            "close_price, volume, amount) "
                            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?) "
                            "ON CONFLICT(symbol, period, bar_time) DO UPDATE SET "
                            "open_price=excluded.open_price, high_price=excluded.high_price, "
                            "low_price=excluded.low_price, close_price=excluded.close_price, "
                            "volume=excluded.volume, amount=excluded.amount",
                            (
                                symbol,
                                period.value,
                                bar.bar_time,
                                str(bar.open_price),
                                str(bar.high_price),
                                str(bar.low_price),
                                str(bar.close_price),
                                str(bar.volume),
                                str(bar.amount),
                            ),
                        )

                    conn.execute(
                        "DELETE FROM kline_bars WHERE symbol = ? AND period = ? AND bar_time NOT IN ("
                        "SELECT bar_time FROM kline_bars WHERE symbol = ? AND period = ? "
                        "ORDER BY bar_time DESC LIMIT ?)",
                        (symbol, period.value, symbol, period.value, keep_limit),
                    )

                    latest_row = conn.execute(
                        "SELECT bar_time FROM kline_bars WHERE symbol = ? AND period = ? "
                        "ORDER BY bar_time DESC LIMIT 1",
                        (symbol, period.value),
                    ).fetchone()
                    last_bar_time = str(latest_row[0]) if latest_row is not None else ""

                    prev_sync_row = conn.execute(
                        "SELECT last_full_sync_date FROM kline_meta WHERE symbol = ? AND period = ?",
                        (symbol, period.value),
                    ).fetchone()
                    effective_sync_date = (
                        sync_date
                        if is_full_sync and sync_date
                        else (str(prev_sync_row[0]) if prev_sync_row is not None else sync_date)
                    )

                    conn.execute(
                        "INSERT INTO kline_meta("
                        "symbol, period, adjust_type, last_bar_time, last_fetched_epoch, "
                        "last_full_sync_date, source) "
                        "VALUES(?, ?, 'qfq', ?, ?, ?, ?) "
                        "ON CONFLICT(symbol, period) DO UPDATE SET "
                        "last_bar_time=excluded.last_bar_time, "
                        "last_fetched_epoch=excluded.last_fetched_epoch, "
                        "last_full_sync_date=excluded.last_full_sync_date, "
                        "source=excluded.source",
                        (
                            symbol,
                            period.value,
                            last_bar_time,
                            float(fetched_epoch),
                            effective_sync_date,
                            source,
                        ),
                    )
                    conn.commit()
                    self._write_revision += 1
            except sqlite3.DatabaseError as exc:
                _LOGGER.warning("行情缓存库写入 K 线异常，将自动重建缓存库: %s", str(exc))
                self._rebuild_empty_db_locked()

    def load_kline_bars(
        self,
        symbol: str,
        period: ChartPeriod,
        limit: int = 200,
    ) -> tuple[tuple[KlineBar, ...], KlineCacheMeta | None]:
        """按时间升序读取指定标的与周期的缓存 K 线及元数据。"""
        safe_limit = max(1, int(limit))
        with self._lock:
            if not self._db_path.exists():
                return (), None

            try:
                self._ensure_schema_safe()
                with self._connect() as conn:
                    meta_row = conn.execute(
                        "SELECT adjust_type, last_bar_time, last_fetched_epoch, "
                        "last_full_sync_date, source "
                        "FROM kline_meta WHERE symbol = ? AND period = ?",
                        (symbol, period.value),
                    ).fetchone()
                    rows = conn.execute(
                        "SELECT bar_time, open_price, high_price, low_price, close_price, "
                        "volume, amount "
                        "FROM kline_bars WHERE symbol = ? AND period = ? "
                        "ORDER BY bar_time DESC LIMIT ?",
                        (symbol, period.value, safe_limit),
                    ).fetchall()
            except sqlite3.DatabaseError as exc:
                _LOGGER.warning("行情缓存库读取 K 线异常，将自动重建缓存库: %s", str(exc))
                self._rebuild_empty_db_locked()
                return (), None

        meta: KlineCacheMeta | None = None
        if meta_row is not None:
            meta = KlineCacheMeta(
                symbol=symbol,
                period=period,
                adjust_type=str(meta_row[0]),
                last_bar_time=str(meta_row[1]),
                last_fetched_epoch=float(meta_row[2]),
                last_full_sync_date=str(meta_row[3]),
                source=str(meta_row[4]),
            )

        bars: list[KlineBar] = []
        for row in reversed(rows):
            bars.append(
                KlineBar(
                    bar_time=str(row[0]),
                    open_price=_safe_decimal(row[1]),
                    high_price=_safe_decimal(row[2]),
                    low_price=_safe_decimal(row[3]),
                    close_price=_safe_decimal(row[4]),
                    volume=_safe_decimal(row[5]),
                    amount=_safe_decimal(row[6]),
                )
            )
        return tuple(bars), meta

    def has_ex_rights_price_jump(
        self,
        symbol: str,
        period: ChartPeriod,
        incoming_bars: Sequence[KlineBar],
    ) -> bool:
        """检测增量拉取的叠加历史 K 线与本地缓存收盘价偏差是否超过 1%（判定分红除权）。"""
        if not incoming_bars or period not in (ChartPeriod.D1, ChartPeriod.W1, ChartPeriod.MN1):
            return False

        cached_bars, _ = self.load_kline_bars(symbol, period, limit=15)
        if len(cached_bars) < 2:
            return False

        cached_map = {bar.bar_time: bar.close_price for bar in cached_bars[:-1]}
        for bar in incoming_bars:
            old_close = cached_map.get(bar.bar_time)
            if old_close is None or old_close <= ZERO:
                continue

            diff_ratio = abs(bar.close_price - old_close) / old_close
            if diff_ratio > _EX_RIGHTS_DIFF_THRESHOLD:
                return True

        return False

    def save_intraday_series(
        self,
        symbol: str,
        trading_date: str,
        prev_close: Decimal,
        points: Sequence[IntradayPoint],
        source: str,
        fetched_epoch: float,
        is_final: bool = False,
        max_days: int = 5,
    ) -> None:
        """原子保存指定交易日的分时走势点，并自动清理超出保留天数的历史分时。"""
        clean_date = trading_date.strip()
        if not clean_date:
            return

        keep_days = max(1, int(max_days))
        with self._lock:
            self._ensure_schema_safe()
            try:
                with self._connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    for point in points:
                        conn.execute(
                            "INSERT INTO intraday_points("
                            "symbol, trading_date, minute_hhmm, price, avg_price, volume, cum_volume) "
                            "VALUES(?, ?, ?, ?, ?, ?, ?) "
                            "ON CONFLICT(symbol, trading_date, minute_hhmm) DO UPDATE SET "
                            "price=excluded.price, avg_price=excluded.avg_price, "
                            "volume=excluded.volume, cum_volume=excluded.cum_volume",
                            (
                                symbol,
                                clean_date,
                                point.minute_hhmm,
                                str(point.price),
                                str(point.avg_price),
                                str(point.volume),
                                str(point.cum_volume),
                            ),
                        )

                    conn.execute(
                        "INSERT INTO intraday_meta("
                        "symbol, trading_date, prev_close, last_fetched_epoch, source, is_final) "
                        "VALUES(?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(symbol, trading_date) DO UPDATE SET "
                        "prev_close=excluded.prev_close, "
                        "last_fetched_epoch=excluded.last_fetched_epoch, "
                        "source=excluded.source, "
                        "is_final=excluded.is_final",
                        (
                            symbol,
                            clean_date,
                            str(prev_close),
                            float(fetched_epoch),
                            source,
                            1 if is_final else 0,
                        ),
                    )

                    conn.execute(
                        "DELETE FROM intraday_meta WHERE symbol = ? AND trading_date NOT IN ("
                        "SELECT trading_date FROM intraday_meta WHERE symbol = ? "
                        "ORDER BY trading_date DESC LIMIT ?)",
                        (symbol, symbol, keep_days),
                    )
                    conn.execute(
                        "DELETE FROM intraday_points WHERE symbol = ? AND trading_date NOT IN ("
                        "SELECT trading_date FROM intraday_meta WHERE symbol = ?)",
                        (symbol, symbol),
                    )
                    conn.commit()
                    self._write_revision += 1
            except sqlite3.DatabaseError as exc:
                _LOGGER.warning("行情缓存库写入分时异常，将自动重建缓存库: %s", str(exc))
                self._rebuild_empty_db_locked()

    def load_intraday_series(
        self,
        symbol: str,
        trading_date: str = "",
    ) -> tuple[tuple[IntradayPoint, ...], IntradayCacheMeta | None]:
        """读取指定标的与交易日的分时走势；trading_date 为空时自动加载最近一个缓存交易日。"""
        with self._lock:
            if not self._db_path.exists():
                return (), None

            try:
                self._ensure_schema_safe()
                with self._connect() as conn:
                    clean_date = trading_date.strip()
                    if clean_date:
                        meta_row = conn.execute(
                            "SELECT trading_date, prev_close, last_fetched_epoch, source, is_final "
                            "FROM intraday_meta WHERE symbol = ? AND trading_date = ?",
                            (symbol, clean_date),
                        ).fetchone()
                    else:
                        meta_row = conn.execute(
                            "SELECT trading_date, prev_close, last_fetched_epoch, source, is_final "
                            "FROM intraday_meta WHERE symbol = ? ORDER BY trading_date DESC LIMIT 1",
                            (symbol,),
                        ).fetchone()

                    if meta_row is None:
                        return (), None

                    resolved_date = str(meta_row[0])
                    rows = conn.execute(
                        "SELECT minute_hhmm, price, avg_price, volume, cum_volume "
                        "FROM intraday_points WHERE symbol = ? AND trading_date = ? "
                        "ORDER BY minute_hhmm ASC",
                        (symbol, resolved_date),
                    ).fetchall()
            except sqlite3.DatabaseError as exc:
                _LOGGER.warning("行情缓存库读取分时异常，将自动重建缓存库: %s", str(exc))
                self._rebuild_empty_db_locked()
                return (), None

        meta = IntradayCacheMeta(
            symbol=symbol,
            trading_date=str(meta_row[0]),
            prev_close=_safe_decimal(meta_row[1]),
            last_fetched_epoch=float(meta_row[2]),
            source=str(meta_row[3]),
            is_final=bool(meta_row[4]),
        )
        points = tuple(
            IntradayPoint(
                minute_hhmm=str(row[0]),
                price=_safe_decimal(row[1]),
                avg_price=_safe_decimal(row[2]),
                volume=_safe_decimal(row[3]),
                cum_volume=_safe_decimal(row[4]),
            )
            for row in rows
        )
        return points, meta

    def load_latest_sparklines(
        self,
        symbols: Sequence[str],
        max_points: int = 48,
    ) -> dict[str, SparklineSnapshot]:
        """批量读取多只标的最近一个交易日的迷你分时抽样点（供列表启动秒显）。"""
        result: dict[str, SparklineSnapshot] = {}
        sample_cap = max(8, int(max_points))
        for symbol in symbols:
            points, meta = self.load_intraday_series(symbol)
            if meta is None or not points:
                continue

            sampled = _downsample_intraday_points(points, sample_cap)
            result[symbol] = SparklineSnapshot(
                symbol=symbol,
                trading_date=meta.trading_date,
                prev_close=meta.prev_close,
                points=sampled,
            )

        return result

    def get_stats(self, cache_hit_count: int = 0, cache_miss_count: int = 0) -> MarketCacheStats:
        """查询独立行情缓存库的体积与记录条数统计。"""
        with self._lock:
            if not self._db_path.exists():
                return MarketCacheStats(
                    db_path=str(self._db_path),
                    db_size_bytes=0,
                    symbol_count=0,
                    kline_bar_count=0,
                    intraday_point_count=0,
                    cache_hit_count=cache_hit_count,
                    cache_miss_count=cache_miss_count,
                )

            try:
                self._ensure_schema_safe()
                with self._connect() as conn:
                    kline_count = int(conn.execute("SELECT COUNT(*) FROM kline_bars").fetchone()[0])
                    intraday_count = int(conn.execute("SELECT COUNT(*) FROM intraday_points").fetchone()[0])
                    sym_count = int(
                        conn.execute(
                            "SELECT COUNT(*) FROM ("
                            "SELECT DISTINCT symbol FROM kline_meta "
                            "UNION SELECT DISTINCT symbol FROM intraday_meta)"
                        ).fetchone()[0]
                    )
                size_bytes = self._db_path.stat().st_size
            except (OSError, sqlite3.DatabaseError):
                size_bytes = 0
                kline_count = 0
                intraday_count = 0
                sym_count = 0

        return MarketCacheStats(
            db_path=str(self._db_path),
            db_size_bytes=size_bytes,
            symbol_count=sym_count,
            kline_bar_count=kline_count,
            intraday_point_count=intraday_count,
            cache_hit_count=cache_hit_count,
            cache_miss_count=cache_miss_count,
        )

    def clear_all(self) -> None:
        """清空独立行情缓存库并重建空表结构（不影响 ledger.db）。"""
        with self._lock:
            self._rebuild_empty_db_locked()
            _LOGGER.info("已清空独立行情缓存库: %s", str(self._db_path))

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """打开短生命周期 SQLite 连接并在退出时可靠关闭。"""
        conn = sqlite3.connect(str(self._db_path), timeout=5.0, isolation_level=None)
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA synchronous=NORMAL")
            yield conn
        finally:
            conn.close()

    def _ensure_schema_safe(self) -> None:
        """确保表结构与索引就绪，遇文件损坏时自动重建。"""
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._connect() as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                self._create_tables(conn)
        except sqlite3.DatabaseError as exc:
            _LOGGER.warning("检测到行情缓存库异常，正在自动重建: %s", str(exc))
            self._rebuild_empty_db_locked()

    def _rebuild_empty_db_locked(self) -> None:
        """删除旧行情缓存文件及 WAL 伴生文件后重建空库（须持锁调用）。"""
        for suffix in ("", "-wal", "-shm"):
            target = Path(f"{self._db_path}{suffix}")
            if target.exists():
                try:
                    target.unlink()
                except OSError:
                    pass

        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            self._create_tables(conn)
        self._write_revision += 1

    def _create_tables(self, conn: sqlite3.Connection) -> None:
        """创建行情缓存表与索引。"""
        conn.execute(
            "CREATE TABLE IF NOT EXISTS cache_schema ("
            "key TEXT PRIMARY KEY, "
            "value TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS kline_bars ("
            "symbol TEXT NOT NULL, "
            "period TEXT NOT NULL, "
            "bar_time TEXT NOT NULL, "
            "open_price TEXT NOT NULL, "
            "high_price TEXT NOT NULL, "
            "low_price TEXT NOT NULL, "
            "close_price TEXT NOT NULL, "
            "volume TEXT NOT NULL, "
            "amount TEXT NOT NULL DEFAULT '0', "
            "PRIMARY KEY (symbol, period, bar_time))"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_kline_lookup "
            "ON kline_bars(symbol, period, bar_time DESC)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS intraday_points ("
            "symbol TEXT NOT NULL, "
            "trading_date TEXT NOT NULL, "
            "minute_hhmm TEXT NOT NULL, "
            "price TEXT NOT NULL, "
            "avg_price TEXT NOT NULL, "
            "volume TEXT NOT NULL, "
            "cum_volume TEXT NOT NULL DEFAULT '0', "
            "PRIMARY KEY (symbol, trading_date, minute_hhmm))"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_intraday_lookup "
            "ON intraday_points(symbol, trading_date, minute_hhmm ASC)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS intraday_meta ("
            "symbol TEXT NOT NULL, "
            "trading_date TEXT NOT NULL, "
            "prev_close TEXT NOT NULL, "
            "last_fetched_epoch REAL NOT NULL, "
            "source TEXT NOT NULL DEFAULT '', "
            "is_final INTEGER NOT NULL DEFAULT 0, "
            "PRIMARY KEY (symbol, trading_date))"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS kline_meta ("
            "symbol TEXT NOT NULL, "
            "period TEXT NOT NULL, "
            "adjust_type TEXT NOT NULL DEFAULT 'qfq', "
            "last_bar_time TEXT NOT NULL DEFAULT '', "
            "last_fetched_epoch REAL NOT NULL, "
            "last_full_sync_date TEXT NOT NULL DEFAULT '', "
            "source TEXT NOT NULL DEFAULT '', "
            "PRIMARY KEY (symbol, period))"
        )
        conn.execute(
            "INSERT OR IGNORE INTO cache_schema(key, value) VALUES('schema_version', ?)",
            (_CACHE_SCHEMA_VERSION,),
        )


def _downsample_intraday_points(
    points: Sequence[IntradayPoint],
    max_points: int,
) -> tuple[tuple[str, Decimal], ...]:
    """将 241 分钟分时序列等步长抽样为适合列表 56px 宽度展示的紧凑点集，保留首尾点。"""
    total = len(points)
    if total <= max_points:
        return tuple((pt.minute_hhmm, pt.price) for pt in points)

    step = (total - 1) / float(max_points - 1)
    sampled: list[tuple[str, Decimal]] = []
    seen_indices: set[int] = set()
    for slot in range(max_points):
        idx = min(total - 1, int(round(slot * step)))
        if idx in seen_indices:
            continue
        seen_indices.add(idx)
        sampled.append((points[idx].minute_hhmm, points[idx].price))

    return tuple(sampled)
