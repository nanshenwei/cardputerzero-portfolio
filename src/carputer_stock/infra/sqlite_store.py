"""基于 Python 内置 SQLite 的单文件账本持久化存储（冷热分离 + 原子事务 + 滚动备份）。

职责：
1. 将账本热状态（资金、当前持仓、自选股、费率、运行设置）存放在 meta 表，将买卖成交与
   银证转账历史存放在带索引的 trades / cash_transfers 表中，内存仅常驻热状态与当日流水；
2. 采用 SQLite WAL 模式与显式事务（BEGIN IMMEDIATE），保证热状态与流水追加严格原子一致；
3. 首次启动若存在旧版 data/ledger.json 而尚无 ledger.db，自动执行一次性无感迁移（保留原 JSON）；
4. 提供单文件 .db 热备份下载/校验恢复、完整 JSON 兼容导入导出、分页流水查询与查重签名统计。
边界：只负责持久化读写、迁移、备份恢复与索引查询，不执行财务计算。
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import json
import os
import sqlite3
import tempfile

from carputer_stock.domain.models import (
    ActivityLogItem,
    ActivityLogPage,
    CashTransferRecord,
    PortfolioLedger,
    PositionRecord,
    TradeRecord,
    TradeSide,
    ZERO,
    normalize_execution_time,
    to_decimal,
)
from carputer_stock.domain.symbol import SecurityType
from carputer_stock.infra.ledger_store import (
    LedgerStore,
    make_trade_signature,
    make_transfer_signature,
)
from carputer_stock.infra.observability import MetricsRegistry, get_logger


_LOGGER = get_logger("infra.sqlite_store")
_DB_SCHEMA_VERSION = "1"
_SQLITE_MAGIC_HEADER = b"SQLite format 3\x00"
_MONEY_PREC = Decimal("0.01")
_REQUIRED_TABLES = frozenset({"meta", "trades", "cash_transfers"})
_REQUIRED_TRADE_COLS = frozenset(
    {"id", "trade_date", "symbol", "name", "side", "quantity", "price", "fee_total", "fee_is_estimated", "timestamp"}
)
_REQUIRED_TRANSFER_COLS = frozenset({"id", "transfer_date", "direction", "amount", "timestamp", "note"})


class SqliteLedgerStore:
    """本地持仓账本的单文件 SQLite 持久化适配器。

    线程安全：调用方（PortfolioService）须持锁串行化读写操作；每次操作通过短生命周期连接
    配合 WAL 模式执行，确保无悬空句柄且支持在线原子替换恢复。
    """

    def __init__(
        self,
        db_path: Path,
        backup_dir: Path,
        legacy_json_path: Path | None = None,
        max_backups: int = 5,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self._db_path = db_path
        self._backup_dir = backup_dir
        self._legacy_json_path = legacy_json_path
        self._max_backups = max(1, max_backups)
        self._metrics = metrics
        self._last_backup_day = ""

    @property
    def db_path(self) -> Path:
        """SQLite 单文件数据库路径。"""
        return self._db_path

    @property
    def ledger_path(self) -> Path:
        """与旧接口保持一致的主存储路径属性。"""
        return self._db_path

    @property
    def keeps_history_external(self) -> bool:
        """SQLite 存储将历史买卖与银证转账留存在索引表中，内存仅常驻热状态与当日流水。"""
        return True

    def load(self) -> PortfolioLedger:
        """加载热状态与当日流水；必要时自动从旧 ledger.json 迁移或从有效 .db 备份恢复。

        Returns:
            仅包含当前热状态与当日 intraday_trades 的 PortfolioLedger 实例。
        """
        if not self._db_path.exists():
            recovered = self._try_recover_from_backups()
            if recovered is not None:
                return recovered

            migrated = self._try_migrate_from_legacy_json()
            if migrated is not None:
                return migrated

            empty_ledger = PortfolioLedger()
            self._initialize_empty_db(empty_ledger)
            _LOGGER.info("SQLite 账本不存在，已初始化空数据库: %s", str(self._db_path))
            return empty_ledger

        try:
            return self._read_hot_ledger(self._db_path)
        except (OSError, ValueError, sqlite3.DatabaseError, json.JSONDecodeError) as exc:
            _LOGGER.error("主 SQLite 账本读取失败(%s)，尝试从备份恢复: %s", str(self._db_path), str(exc))
            recovered = self._try_recover_from_backups()
            if recovered is not None:
                return recovered

            _LOGGER.warning("无可用 SQLite 备份，回退为空账本")
            return PortfolioLedger()

    def save(self, ledger: PortfolioLedger, *, rollover_from: PortfolioLedger | None = None) -> None:
        """保存热状态；若本次提交同时切日，旧日清仓明细与新状态在同一事务内落盘。"""
        self._maybe_create_daily_backup()
        self._ensure_schema()
        hot_payload = self._serialize_hot_state(ledger)

        try:
            with self._connect(self._db_path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                if rollover_from is not None:
                    closed = [position for position in rollover_from.positions if position.quantity == 0]
                    self._insert_cleared_positions(conn, closed, rollover_from.trading_date)
                self._upsert_hot_state(conn, hot_payload)
                conn.commit()
        except (OSError, sqlite3.Error) as exc:
            self._record_write_error("SQLite 热状态写入失败", exc)
            raise OSError(f"SQLite 热状态写入失败: {exc}") from exc

        self._record_write_ok()

    def commit_trade(self, ledger: PortfolioLedger, trade: TradeRecord) -> None:
        """在单个 SQLite 事务内原子更新热状态并追加一笔买卖成交记录。"""
        self._maybe_create_daily_backup()
        self._ensure_schema()
        hot_payload = self._serialize_hot_state(ledger)

        try:
            with self._connect(self._db_path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                self._upsert_hot_state(conn, hot_payload)
                self._insert_trade_row(conn, trade)
                conn.commit()
        except (OSError, sqlite3.Error) as exc:
            self._record_write_error("SQLite 成交流水提交失败", exc)
            raise OSError(f"SQLite 成交流水提交失败: {exc}") from exc

        self._record_write_ok()

    def commit_cash_transfer(self, ledger: PortfolioLedger, transfer: CashTransferRecord) -> None:
        """在单个 SQLite 事务内原子更新热状态并追加一笔银证转账记录。"""
        self._maybe_create_daily_backup()
        self._ensure_schema()
        hot_payload = self._serialize_hot_state(ledger)

        try:
            with self._connect(self._db_path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                self._upsert_hot_state(conn, hot_payload)
                self._insert_transfer_row(conn, transfer)
                conn.commit()
        except (OSError, sqlite3.Error) as exc:
            self._record_write_error("SQLite 银证转账提交失败", exc)
            raise OSError(f"SQLite 银证转账提交失败: {exc}") from exc

        self._record_write_ok()

    def commit_batch(
        self,
        ledger: PortfolioLedger,
        new_trades: Sequence[TradeRecord],
        new_transfers: Sequence[CashTransferRecord],
        replace_all_history: bool = False,
    ) -> None:
        """在单个 SQLite 事务内原子应用批量买卖/转账流水（可选清空历史后重建）。"""
        if replace_all_history:
            self._create_backup_snapshot()
        else:
            self._maybe_create_daily_backup()

        self._ensure_schema()
        hot_payload = self._serialize_hot_state(ledger)

        try:
            with self._connect(self._db_path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                self._upsert_hot_state(conn, hot_payload)
                if replace_all_history:
                    conn.execute("DELETE FROM trades")
                    conn.execute("DELETE FROM cash_transfers")
                    conn.execute("DELETE FROM archived_positions")

                for trade in new_trades:
                    self._insert_trade_row(conn, trade)

                for transfer in new_transfers:
                    self._insert_transfer_row(conn, transfer)

                conn.commit()
        except (OSError, sqlite3.Error) as exc:
            self._record_write_error("SQLite 批量流水提交失败", exc)
            raise OSError(f"SQLite 批量流水提交失败: {exc}") from exc

        self._record_write_ok()

    def replace_from_ledger(self, ledger: PortfolioLedger) -> PortfolioLedger:
        """用完整 PortfolioLedger 覆盖 SQLite 数据库，并返回仅含热状态与当日流水的内存账本。"""
        self._create_backup_snapshot()
        all_trades = [*ledger.trade_history, *ledger.intraday_trades]
        all_transfers = list(ledger.cash_transfers)
        self._write_full_ledger(ledger, all_trades, all_transfers)

        hot_ledger = self._strip_to_hot_ledger(ledger, all_trades)
        return hot_ledger

    def query_activity_log(
        self,
        ledger: PortfolioLedger,
        page: int = 1,
        page_size: int = 25,
        action_filter: str = "",
        symbol_filter: str = "",
        date_from: str = "",
        date_to: str = "",
    ) -> ActivityLogPage:
        """按条件过滤并以时间倒序分页查询 trades 与 cash_transfers 联合操作流水。"""
        _ = ledger
        clean_page = max(1, page)
        clean_size = max(1, min(200, page_size))
        clean_action = action_filter.strip().upper()
        clean_symbol = symbol_filter.strip().lower()
        clean_from = date_from.strip()
        clean_to = date_to.strip()

        conditions: list[str] = []
        params: list[object] = []

        if clean_action == "TRADE":
            conditions.append("record_type = 'TRADE'")
        elif clean_action == "TRANSFER":
            conditions.append("record_type = 'TRANSFER'")
        elif clean_action in ("BUY", "SELL", "CASH_IN", "CASH_OUT"):
            conditions.append("action = ?")
            params.append(clean_action)

        if clean_symbol:
            pattern = f"%{clean_symbol}%"
            conditions.append("(LOWER(symbol) LIKE ? OR LOWER(name) LIKE ?)")
            params.extend((pattern, pattern))

        if clean_from:
            conditions.append("trade_date >= ?")
            params.append(clean_from)

        if clean_to:
            conditions.append("trade_date <= ?")
            params.append(clean_to)

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        base_union = (
            "SELECT id AS record_id, 'TRADE' AS record_type, trade_date, timestamp, "
            "side AS action, symbol, name, quantity, price, '' AS amount, "
            "fee_total, fee_is_estimated, '' AS note FROM trades "
            "UNION ALL "
            "SELECT id AS record_id, 'TRANSFER' AS record_type, transfer_date AS trade_date, timestamp, "
            "direction AS action, '' AS symbol, note AS name, 0 AS quantity, '0' AS price, "
            "amount, '0' AS fee_total, 0 AS fee_is_estimated, note FROM cash_transfers"
        )

        self._ensure_schema()
        with self._connect(self._db_path) as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) FROM ({base_union}) AS combined {where_clause}",
                params,
            ).fetchone()
            total_count = int(total_row[0]) if total_row is not None else 0

            offset = (clean_page - 1) * clean_size
            rows = conn.execute(
                f"SELECT record_id, record_type, trade_date, timestamp, action, symbol, name, "
                f"quantity, price, amount, fee_total, fee_is_estimated, note "
                f"FROM ({base_union}) AS combined {where_clause} "
                f"ORDER BY trade_date DESC, timestamp DESC, record_id DESC LIMIT ? OFFSET ?",
                [*params, clean_size, offset],
            ).fetchall()

        items: list[ActivityLogItem] = []
        for row in rows:
            record_type = str(row[1])
            action = str(row[4])
            symbol = str(row[5])
            raw_name = str(row[6])
            quantity = int(row[7])
            price = Decimal(str(row[8]))
            fee_total = Decimal(str(row[10]))
            fee_is_estimated = bool(row[11])
            note = str(row[12])

            if record_type == "TRADE":
                amount = (price * Decimal(quantity)).quantize(_MONEY_PREC, rounding=ROUND_HALF_UP)
                display_name = raw_name or symbol
            else:
                amount = Decimal(str(row[9]))
                display_name = raw_name or ("银证转入" if action == "CASH_IN" else "银证转出")

            items.append(
                ActivityLogItem(
                    record_id=int(row[0]),
                    record_type=record_type,
                    trade_date=str(row[2]),
                    timestamp=str(row[3]),
                    action=action,
                    symbol=symbol,
                    name=display_name,
                    quantity=quantity,
                    price=price,
                    amount=amount,
                    fee_total=fee_total,
                    fee_is_estimated=fee_is_estimated,
                    note=note,
                )
            )

        return ActivityLogPage(
            items=tuple(items),
            total=total_count,
            page=clean_page,
            page_size=clean_size,
        )

    def get_existing_signatures(
        self,
        ledger: PortfolioLedger,
        dates: set[str],
    ) -> tuple[dict[tuple[str, str, str, int, str], list[str]], dict[tuple[str, str, str], int]]:
        """返回指定日期内各成交签名的逐笔时刻列表，以及各银证转账签名的出现次数。"""
        _ = ledger
        trade_times: dict[tuple[str, str, str, int, str], list[str]] = {}
        transfer_counts: dict[tuple[str, str, str], int] = {}

        self._ensure_schema()
        sorted_dates = sorted(date_str for date_str in dates if date_str.strip())

        with self._connect(self._db_path) as conn:
            if sorted_dates:
                placeholders = ",".join("?" for _ in sorted_dates)
                trade_rows = conn.execute(
                    f"SELECT trade_date, symbol, side, quantity, price, execution_time FROM trades "
                    f"WHERE trade_date IN ({placeholders})",
                    sorted_dates,
                ).fetchall()
                transfer_rows = conn.execute(
                    f"SELECT transfer_date, direction, amount FROM cash_transfers "
                    f"WHERE transfer_date IN ({placeholders})",
                    sorted_dates,
                ).fetchall()
            else:
                trade_rows = conn.execute(
                    "SELECT trade_date, symbol, side, quantity, price, execution_time FROM trades"
                ).fetchall()
                transfer_rows = conn.execute(
                    "SELECT transfer_date, direction, amount FROM cash_transfers"
                ).fetchall()

        for row in trade_rows:
            sig = make_trade_signature(
                str(row[0]),
                str(row[1]),
                str(row[2]),
                int(row[3]),
                Decimal(str(row[4])),
            )
            trade_times.setdefault(sig, []).append(str(row[5]))

        for row in transfer_rows:
            sig = make_transfer_signature(
                str(row[0]),
                str(row[1]),
                Decimal(str(row[2])),
            )
            transfer_counts[sig] = transfer_counts.get(sig, 0) + 1

        return trade_times, transfer_counts

    def archive_cleared_positions(self, positions: Sequence[PositionRecord], cleared_date: str) -> None:
        """在跨日清理零股持仓时，将其成本价与累计已实现盈亏留档至 archived_positions 表。"""
        if not positions:
            return

        self._ensure_schema()
        with self._connect(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._insert_cleared_positions(conn, positions, cleared_date)
            conn.commit()

    def _insert_cleared_positions(
        self,
        conn: sqlite3.Connection,
        positions: Sequence[PositionRecord],
        cleared_date: str,
    ) -> None:
        """使用调用方事务保存清仓明细。"""
        for pos in positions:
            conn.execute(
                "INSERT INTO archived_positions(cleared_date, symbol, name, security_type, "
                "avg_cost_price, realized_pnl_cum) VALUES(?, ?, ?, ?, ?, ?)",
                (
                    cleared_date,
                    pos.symbol,
                    pos.name,
                    pos.security_type.value,
                    str(pos.avg_cost_price),
                    str(pos.realized_pnl_cum),
                ),
            )

    def load_all_trades_and_archived(
        self,
        ledger: PortfolioLedger,
    ) -> tuple[list[TradeRecord], list[tuple[str, PositionRecord]]]:
        """读取 SQLite 全部买卖流水与跨日归档清仓记录，供计算历史已清仓汇总。"""
        _ = ledger
        self._ensure_schema()
        with self._connect(self._db_path) as conn:
            all_trades = self._fetch_all_trades(conn)
            archived_rows = conn.execute(
                "SELECT cleared_date, symbol, name, security_type, avg_cost_price, realized_pnl_cum "
                "FROM archived_positions ORDER BY id ASC"
            ).fetchall()

        archived: list[tuple[str, PositionRecord]] = []
        for row in archived_rows:
            raw_type = str(row[3]).strip().upper()
            sec_type = SecurityType(raw_type) if raw_type in ("STOCK", "ETF") else SecurityType.STOCK
            archived.append(
                (
                    str(row[0]),
                    PositionRecord(
                        symbol=str(row[1]),
                        name=str(row[2]) or str(row[1]),
                        security_type=sec_type,
                        quantity=0,
                        avg_cost_price=to_decimal(row[4], "avg_cost_price"),
                        realized_pnl_cum=to_decimal(row[5], "realized_pnl_cum"),
                    ),
                )
            )
        return all_trades, archived

    def export_json_text(self, ledger: PortfolioLedger) -> str:
        """汇总热状态与 SQLite 全部买卖/转账历史，导出完整的 UTF-8 JSON 兼容备份。"""
        self._ensure_schema()
        with self._connect(self._db_path) as conn:
            all_trades = self._fetch_all_trades(conn)
            all_transfers = self._fetch_all_transfers(conn)

        full_ledger = deepcopy(ledger)
        today_str = full_ledger.trading_date
        full_ledger.intraday_trades = [t for t in all_trades if today_str and t.trade_date == today_str]
        full_ledger.trade_history = [t for t in all_trades if not (today_str and t.trade_date == today_str)]
        full_ledger.cash_transfers = all_transfers
        return json.dumps(full_ledger.to_dict(), ensure_ascii=False, indent=2) + "\n"

    def parse_json_text(self, json_text: str) -> PortfolioLedger:
        """校验并解析用户上传的 JSON 备份文本。"""
        raw_data = json.loads(json_text)
        return PortfolioLedger.from_dict(raw_data)

    def export_db_bytes(self) -> bytes | None:
        """使用 SQLite 在线备份 API 生成独立自包含的完整 .db 字节流（无 WAL 依赖）。"""
        self._ensure_schema()
        tmp_fd, tmp_name = tempfile.mkstemp(prefix="carputer_export_", suffix=".db")
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)
        try:
            with self._connect(self._db_path) as src_conn:
                dst_conn = sqlite3.connect(str(tmp_path))
                try:
                    src_conn.backup(dst_conn)
                finally:
                    dst_conn.close()
            return tmp_path.read_bytes()
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def restore_db_bytes(self, raw_bytes: bytes) -> PortfolioLedger:
        """严格校验上传的 SQLite .db 字节流，备份现有数据库后原子替换并重新加载热账本。

        Raises:
            ValueError: 文件头非法、完整性校验失败或表结构/账本内容不合法。
        """
        if len(raw_bytes) < len(_SQLITE_MAGIC_HEADER) or raw_bytes[:16] != _SQLITE_MAGIC_HEADER:
            raise ValueError("上传文件不是有效的 SQLite 3 数据库文件")

        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_fd, tmp_name = tempfile.mkstemp(prefix="carputer_restore_", suffix=".db", dir=str(self._db_path.parent))
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)

        try:
            with open(tmp_path, "wb") as handle:
                handle.write(raw_bytes)
                handle.flush()
                os.fsync(handle.fileno())

            # 完整校验候选数据库，失败时绝不触碰线上文件
            self._validate_db_file(tmp_path)
            with self._connect(tmp_path) as candidate:
                self._upgrade_trade_time(candidate)
            self._create_backup_snapshot()

            os.replace(tmp_path, self._db_path)
            self._cleanup_wal_sidecars(self._db_path)
            hot_ledger = self._read_hot_ledger(self._db_path)
            self._record_write_ok()
            _LOGGER.info("已从上传的 SQLite 单文件备份完成账本恢复")
            return hot_ledger
        except (ValueError, sqlite3.DatabaseError, json.JSONDecodeError) as exc:
            raise ValueError(f"SQLite 备份校验失败: {exc}") from exc
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    @contextmanager
    def _connect(self, path: Path) -> Iterator[sqlite3.Connection]:
        """打开短生命周期 SQLite 连接并在退出时确保关闭。"""
        conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None)
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA synchronous=NORMAL")
            yield conn
        finally:
            conn.close()

    def _ensure_schema(self) -> None:
        """确保目录与表结构就绪并启用 WAL 事务模式。"""
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect(self._db_path) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            self._create_tables(conn)

    def _create_tables(self, conn: sqlite3.Connection) -> None:
        """创建 meta、trades 与 cash_transfers 表及查询索引。"""
        conn.execute(
            "CREATE TABLE IF NOT EXISTS meta ("
            "key TEXT PRIMARY KEY, "
            "value TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS trades ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "trade_date TEXT NOT NULL, "
            "symbol TEXT NOT NULL, "
            "name TEXT NOT NULL DEFAULT '', "
            "side TEXT NOT NULL, "
            "quantity INTEGER NOT NULL, "
            "price TEXT NOT NULL, "
            "fee_total TEXT NOT NULL, "
            "fee_is_estimated INTEGER NOT NULL DEFAULT 1, "
            "timestamp TEXT NOT NULL, execution_time TEXT NOT NULL DEFAULT '')"
        )
        self._upgrade_trade_time(conn)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_trades_date_id ON trades(trade_date DESC, id DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_trades_symbol ON trades(symbol)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS cash_transfers ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "transfer_date TEXT NOT NULL, "
            "direction TEXT NOT NULL, "
            "amount TEXT NOT NULL, "
            "timestamp TEXT NOT NULL, "
            "note TEXT NOT NULL DEFAULT '')"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_transfers_date_id ON cash_transfers(transfer_date DESC, id DESC)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS archived_positions ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "cleared_date TEXT NOT NULL, "
            "symbol TEXT NOT NULL, "
            "name TEXT NOT NULL DEFAULT '', "
            "security_type TEXT NOT NULL DEFAULT 'STOCK', "
            "avg_cost_price TEXT NOT NULL, "
            "realized_pnl_cum TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_archived_pos_symbol ON archived_positions(symbol)"
        )
        conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES('db_schema_version', ?)",
            (_DB_SCHEMA_VERSION,),
        )

    def _initialize_empty_db(self, ledger: PortfolioLedger) -> None:
        """初始化全新的空 SQLite 账本文件。"""
        self._write_full_ledger(ledger, [], [])

    def _write_full_ledger(
        self,
        ledger: PortfolioLedger,
        trades: Sequence[TradeRecord],
        transfers: Sequence[CashTransferRecord],
    ) -> None:
        """在单事务中完整写入热状态与全部买卖/转账流水。"""
        self._ensure_schema()
        hot_payload = self._serialize_hot_state(ledger)
        with self._connect(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._upsert_hot_state(conn, hot_payload)
            conn.execute("DELETE FROM trades")
            conn.execute("DELETE FROM cash_transfers")
            conn.execute("DELETE FROM archived_positions")
            for trade in trades:
                self._insert_trade_row(conn, trade)
            for transfer in transfers:
                self._insert_transfer_row(conn, transfer)
            conn.commit()
        self._record_write_ok()

    def _serialize_hot_state(self, ledger: PortfolioLedger) -> str:
        """将热状态序列化为紧凑 UTF-8 JSON 字符串。"""
        return json.dumps(ledger.to_hot_state_dict(), ensure_ascii=False, separators=(",", ":"))

    def _upsert_hot_state(self, conn: sqlite3.Connection, hot_payload: str) -> None:
        """写入或覆盖 meta 表中的热状态快照。"""
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('ledger_state_json', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (hot_payload,),
        )

    def _insert_trade_row(self, conn: sqlite3.Connection, trade: TradeRecord) -> None:
        """向 trades 表插入单条成交记录。"""
        conn.execute(
            "INSERT INTO trades(trade_date, symbol, name, side, quantity, price, fee_total, "
            "fee_is_estimated, timestamp, execution_time) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                trade.trade_date,
                trade.symbol,
                trade.name,
                trade.side.value,
                trade.quantity,
                str(trade.price),
                str(trade.fee_total),
                1 if trade.fee_is_estimated else 0,
                trade.timestamp,
                trade.execution_time,
            ),
        )

    def _insert_transfer_row(self, conn: sqlite3.Connection, transfer: CashTransferRecord) -> None:
        """向 cash_transfers 表插入单条银证转账记录。"""
        conn.execute(
            "INSERT INTO cash_transfers(transfer_date, direction, amount, timestamp, note) "
            "VALUES(?, ?, ?, ?, ?)",
            (
                transfer.transfer_date,
                transfer.direction,
                str(transfer.amount),
                transfer.timestamp,
                transfer.note,
            ),
        )

    def _read_hot_ledger(self, path: Path) -> PortfolioLedger:
        """校验 SQLite 文件并加载热状态及当日 intraday_trades。"""
        self._validate_db_file(path)
        with self._connect(path) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            self._upgrade_trade_time(conn)
            row = conn.execute("SELECT value FROM meta WHERE key = 'ledger_state_json'").fetchone()
            if row is None:
                raise ValueError("SQLite 账本缺少 ledger_state_json 状态记录")

            raw_state = json.loads(str(row[0]))
            ledger = PortfolioLedger.from_dict(raw_state)
            ledger.trade_history = []
            ledger.cash_transfers = []
            if ledger.trading_date:
                ledger.intraday_trades = self._fetch_trades_for_date(conn, ledger.trading_date)
            else:
                ledger.intraday_trades = []
            return ledger

    def _validate_db_file(self, path: Path) -> None:
        """执行完整性校验、表结构校验与状态 JSON 合法性检查。"""
        with self._connect(path) as conn:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            if integrity is None or str(integrity[0]).lower() != "ok":
                raise ValueError(f"数据库完整性校验未通过: {integrity!r}")

            tables = {
                str(row[0])
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
            }
            missing_tables = _REQUIRED_TABLES - tables
            if missing_tables:
                raise ValueError(f"数据库缺少必要数据表: {sorted(missing_tables)}")

            trade_cols = {str(row[1]) for row in conn.execute("PRAGMA table_info(trades)").fetchall()}
            if not _REQUIRED_TRADE_COLS.issubset(trade_cols):
                raise ValueError("trades 表字段结构不完整")

            transfer_cols = {str(row[1]) for row in conn.execute("PRAGMA table_info(cash_transfers)").fetchall()}
            if not _REQUIRED_TRANSFER_COLS.issubset(transfer_cols):
                raise ValueError("cash_transfers 表字段结构不完整")

            state_row = conn.execute("SELECT value FROM meta WHERE key = 'ledger_state_json'").fetchone()
            if state_row is None:
                raise ValueError("meta 表缺少 ledger_state_json")

            PortfolioLedger.from_dict(json.loads(str(state_row[0])))

            # 校验流水表数据可正常反序列化，避免损坏数值进入线上库
            self._fetch_all_trades(conn)
            self._fetch_all_transfers(conn)

    @staticmethod
    def _trade_columns(conn: sqlite3.Connection) -> str:
        """验证旧备份时以空时刻投影读取，不改动待验证的数据库。"""
        has_time = any(row[1] == "execution_time" for row in conn.execute("PRAGMA table_info(trades)"))
        time_column = "execution_time" if has_time else "''"
        return "trade_date,symbol,name,side,quantity,price,fee_total,fee_is_estimated,timestamp," + time_column

    @staticmethod
    def _upgrade_trade_time(conn: sqlite3.Connection) -> None:
        """原子追加可选时刻；旧流水留空，同时打开旧账本时在写锁内再次确认。"""
        if any(row[1] == "execution_time" for row in conn.execute("PRAGMA table_info(trades)")):
            return
        try:
            conn.execute("BEGIN IMMEDIATE")
            if not any(row[1] == "execution_time" for row in conn.execute("PRAGMA table_info(trades)")):
                conn.execute("ALTER TABLE trades ADD COLUMN execution_time TEXT NOT NULL DEFAULT ''")
            conn.commit()
        except sqlite3.OperationalError as exc:
            conn.rollback()
            raise RuntimeError("账本成交时间字段升级失败，保留原账本") from exc

    def get_chart_trades(
        self, ledger: PortfolioLedger, symbol: str, first_day: str, last_day: str,
    ) -> list[TradeRecord]:
        """按证券索引和图表日期查询，只读取本次图表需要的成交流水。"""
        with self._connect(self._db_path) as conn:
            rows = conn.execute(
                f"SELECT {self._trade_columns(conn)} FROM trades "
                "WHERE symbol=? AND trade_date BETWEEN ? AND ? ORDER BY trade_date,id",
                (symbol, first_day, last_day),
            )
            return [self._row_to_trade(row) for row in rows]

    def _fetch_trades_for_date(self, conn: sqlite3.Connection, trading_date: str) -> list[TradeRecord]:
        """读取指定交易日的当日买卖成交记录。"""
        rows = conn.execute(
            f"SELECT {self._trade_columns(conn)} FROM trades WHERE trade_date = ? ORDER BY id ASC",
            (trading_date,),
        ).fetchall()
        return [self._row_to_trade(row) for row in rows]

    def _fetch_all_trades(self, conn: sqlite3.Connection) -> list[TradeRecord]:
        """按插入顺序读取全部买卖成交记录。"""
        rows = conn.execute(
            f"SELECT {self._trade_columns(conn)} FROM trades ORDER BY id ASC"
        ).fetchall()
        return [self._row_to_trade(row) for row in rows]

    def _fetch_all_transfers(self, conn: sqlite3.Connection) -> list[CashTransferRecord]:
        """按插入顺序读取全部银证转账记录。"""
        rows = conn.execute(
            "SELECT transfer_date, direction, amount, timestamp, note "
            "FROM cash_transfers ORDER BY id ASC"
        ).fetchall()
        return [self._row_to_transfer(row) for row in rows]

    def _row_to_trade(self, row: tuple[object, ...]) -> TradeRecord:
        """将 trades 表行数据校验转换为 TradeRecord。"""
        price = to_decimal(row[5], "price")
        fee_total = to_decimal(row[6], "fee_total")
        quantity = int(row[4])
        if quantity <= 0 or price <= ZERO or fee_total < ZERO:
            raise ValueError(f"trades 表包含非法数值行: {row!r}")

        return TradeRecord(
            trade_date=str(row[0]),
            symbol=str(row[1]),
            side=TradeSide(str(row[3]).upper()),
            quantity=quantity,
            price=price,
            fee_total=fee_total,
            fee_is_estimated=bool(row[7]),
            timestamp=str(row[8]),
            name=str(row[2]),
            execution_time=normalize_execution_time(row[9]),
        )

    def _row_to_transfer(self, row: tuple[object, ...]) -> CashTransferRecord:
        """将 cash_transfers 表行数据校验转换为 CashTransferRecord。"""
        direction = str(row[1]).upper()
        if direction not in ("CASH_IN", "CASH_OUT"):
            raise ValueError(f"cash_transfers 表包含非法方向: {direction!r}")

        amount = abs(to_decimal(row[2], "amount"))
        if amount <= ZERO:
            raise ValueError(f"cash_transfers 表包含非法金额: {row!r}")

        return CashTransferRecord(
            transfer_date=str(row[0]),
            direction=direction,
            amount=amount,
            timestamp=str(row[3]),
            note=str(row[4]),
        )

    def _strip_to_hot_ledger(self, ledger: PortfolioLedger, all_trades: Sequence[TradeRecord]) -> PortfolioLedger:
        """剥离历史数组，仅保留热状态与当日 intraday_trades 供常驻内存使用。"""
        hot_ledger = deepcopy(ledger)
        today_str = hot_ledger.trading_date
        hot_ledger.intraday_trades = [t for t in all_trades if today_str and t.trade_date == today_str]
        hot_ledger.trade_history = []
        hot_ledger.cash_transfers = []
        return hot_ledger

    def _try_migrate_from_legacy_json(self) -> PortfolioLedger | None:
        """首次启动检测旧 ledger.json 时自动迁移至 SQLite（保留原 JSON 作为安全留档）。"""
        if self._legacy_json_path is None or not self._legacy_json_path.exists():
            return None

        legacy_store = LedgerStore(
            ledger_path=self._legacy_json_path,
            backup_dir=self._backup_dir,
            max_backups=self._max_backups,
        )
        legacy_ledger = legacy_store.load()
        all_trades = [*legacy_ledger.trade_history, *legacy_ledger.intraday_trades]
        all_transfers = list(legacy_ledger.cash_transfers)
        self._write_full_ledger(legacy_ledger, all_trades, all_transfers)
        self._create_backup_snapshot()
        _LOGGER.info(
            "已自动将旧版 JSON 账本迁移至 SQLite: %s -> %s（买卖 %d 笔，转账 %d 笔）",
            str(self._legacy_json_path),
            str(self._db_path),
            len(all_trades),
            len(all_transfers),
        )
        return self._strip_to_hot_ledger(legacy_ledger, all_trades)

    def _maybe_create_daily_backup(self) -> None:
        """每个 UTC 自然日首次写入前自动留存一份滚动 .db 备份，避免盘中每次写入产生写放大。"""
        if not self._db_path.exists():
            return

        today_stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d")
        if self._last_backup_day == today_stamp:
            return

        self._create_backup_snapshot()
        self._last_backup_day = today_stamp

    def _create_backup_snapshot(self) -> None:
        """使用 SQLite backup API 在备份目录生成带时间戳的独立 .db 副本并裁剪旧备份。"""
        if not self._db_path.exists():
            return

        try:
            self._backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            backup_path = self._backup_dir / f"ledger_{stamp}.db"
            with self._connect(self._db_path) as src_conn:
                dst_conn = sqlite3.connect(str(backup_path))
                try:
                    src_conn.backup(dst_conn)
                finally:
                    dst_conn.close()
            self._prune_old_backups()
        except (OSError, sqlite3.Error) as exc:
            _LOGGER.warning("创建 SQLite 账本备份失败（不阻塞主写入）: %s", str(exc))

    def _prune_old_backups(self) -> None:
        """仅保留最近 max_backups 份滚动 .db 备份。"""
        backups = sorted(self._backup_dir.glob("ledger_*.db"), reverse=True)
        for stale_file in backups[self._max_backups :]:
            try:
                stale_file.unlink()
            except OSError:
                pass

    def _try_recover_from_backups(self) -> PortfolioLedger | None:
        """按时间倒序尝试从有效 .db 备份恢复主数据库。"""
        if not self._backup_dir.exists():
            return None

        backups = sorted(self._backup_dir.glob("ledger_*.db"), reverse=True)
        for backup_file in backups:
            try:
                self._validate_db_file(backup_file)
                self._db_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_path = self._db_path.with_suffix(".db.recover")
                tmp_path.write_bytes(backup_file.read_bytes())
                os.replace(tmp_path, self._db_path)
                self._cleanup_wal_sidecars(self._db_path)
                recovered = self._read_hot_ledger(self._db_path)
            except (OSError, ValueError, sqlite3.DatabaseError, json.JSONDecodeError) as exc:
                _LOGGER.warning("跳过损坏 SQLite 备份 %s: %s", str(backup_file.name), str(exc))
                continue

            if self._metrics is not None:
                self._metrics.increment("ledger_backup_recovery")
            _LOGGER.warning("已从 SQLite 备份恢复账本: %s", str(backup_file.name))
            return recovered

        return None

    def _cleanup_wal_sidecars(self, db_path: Path) -> None:
        """替换主数据库文件后清理残留的 -wal / -shm 辅助文件。"""
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{db_path}{suffix}")
            if sidecar.exists():
                try:
                    sidecar.unlink()
                except OSError:
                    pass

    def _record_write_ok(self) -> None:
        """递增账本写入成功指标计数。"""
        if self._metrics is not None:
            self._metrics.increment("ledger_write_ok")

    def _record_write_error(self, context_msg: str, exc: Exception) -> None:
        """递增账本写入失败计数并输出错误日志。"""
        if self._metrics is not None:
            self._metrics.increment("ledger_write_error")
        _LOGGER.error("%s: %s", context_msg, str(exc))
