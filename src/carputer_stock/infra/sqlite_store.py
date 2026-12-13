"""基于 Python 内置 SQLite 的单文件账本持久化存储（冷热分离 + 原子事务 + 滚动备份）。

职责：
1. 将账本热状态（资金、当前持仓、自选股、费率、运行设置）存放在 meta 表，将买卖成交与
   银证转账历史存放在带索引的 trades / cash_transfers 表中，内存仅常驻热状态与当日流水；
2. 采用 SQLite WAL 模式与显式事务（BEGIN IMMEDIATE），保证热状态与流水追加严格原子一致；
3. 首次启动若存在旧版 data/ledger.json 而尚无 ledger.db，自动执行一次性无感迁移（保留原 JSON）；
4. 提供单文件 .db 热备份下载/校验恢复、完整 JSON 兼容导入导出、分页流水查询与查重签名统计。
边界：只负责持久化读写、迁移、备份恢复与索引查询，不执行财务计算。
"""

from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from pathlib import Path
import json
import os
import sqlite3
import tempfile

from carputer_stock.domain.calculator import TradeUndoBaselineMismatch, TradeUndoEntry
from carputer_stock.domain.models import (
    ActivityLogItem,
    ActivityLogPage,
    CashTransferRecord,
    DailyPnlRecord,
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
_UNDO_ANCHOR_KEY = "trade_undo_anchor"
_UNDO_BARRIER_KEY = "trade_undo_barrier"
MAX_SQLITE_RECORD_ID = 2**63 - 1


@dataclass(frozen=True)
class _TradeUndoAnchor:
    """热状态财务基线与其已包含的最后一条成交、转账 SQLite 行号。"""

    trade_floor: int
    transfer_floor: int
    ledger: PortfolioLedger
    from_backup: bool = False


@dataclass(frozen=True)
class TradeUndoReview:
    """用于用户确认的候选结果，确认指纹绑定当前账本和拟写入的财务状态。"""

    target: TradeRecord
    updated: PortfolioLedger
    from_backup: bool
    confirmation_token: str


def _trade_undo_token(record_id: int, trade: TradeRecord, generation: str) -> str:
    """绑定本次账本代次和流水原始内容，避免旧页面撤销还原后复用行号的新成交。"""
    payload = json.dumps([generation, record_id, trade.to_dict()], ensure_ascii=False, sort_keys=True)
    return sha256(payload.encode("utf-8")).hexdigest()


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

    def save(
        self,
        ledger: PortfolioLedger,
        *,
        rollover_from: PortfolioLedger | None = None,
        close_undo_range: bool = False,
    ) -> None:
        """保存热状态，并在同一事务内归档 rollover_from 或关闭旧撤销范围。

        close_undo_range 用于校准等重设财务起点的操作，同时使先前流水失去撤销凭据。
        """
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
                if close_undo_range:
                    self._close_trade_undo_range(conn)
                conn.commit()
        except (OSError, sqlite3.Error) as exc:
            self._record_write_error("SQLite 热状态写入失败", exc)
            raise OSError(f"SQLite 热状态写入失败: {exc}") from exc

        self._record_write_ok()

    def commit_trade(
        self,
        ledger: PortfolioLedger,
        trade: TradeRecord,
        *,
        baseline: PortfolioLedger | None = None,
        security_type_input: SecurityType | None = None,
    ) -> None:
        """原子更新热状态并追加成交。若传入 baseline，则在同一事务内留存当日重放起点。

        baseline 是入账前的内存账本，旧调用可省略。security_type_input 保留原始显式品种参数。
        """
        self._maybe_create_daily_backup()
        self._ensure_schema()
        hot_payload = self._serialize_hot_state(ledger)

        try:
            with self._connect(self._db_path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                if baseline is not None:
                    self._ensure_trade_undo_anchor(conn, baseline)
                self._upsert_hot_state(conn, hot_payload)
                record_id = self._insert_trade_row(conn, trade)
                if baseline is not None:
                    conn.execute(
                        "INSERT INTO trade_undo_inputs(trade_id, security_type) VALUES(?, ?)",
                        (record_id, security_type_input.value if security_type_input is not None else ""),
                    )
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
                self._close_trade_undo_range(conn)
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
                    conn.execute("DELETE FROM daily_pnl_records")

                for trade in new_trades:
                    self._insert_trade_row(conn, trade)

                for transfer in new_transfers:
                    self._insert_transfer_row(conn, transfer)

                self._close_trade_undo_range(conn)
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
        all_daily_pnl = list(ledger.daily_pnl_records)
        self._write_full_ledger(ledger, all_trades, all_transfers, all_daily_pnl)

        hot_ledger = self._strip_to_hot_ledger(ledger, all_trades)
        return hot_ledger

    def undo_trade(
        self,
        ledger: PortfolioLedger,
        record_id: int,
        undo_token: str,
        undo_generation: str,
        confirmation_token: str,
        replay: Callable[[PortfolioLedger, Sequence[TradeUndoEntry], int], PortfolioLedger],
    ) -> PortfolioLedger:
        """持写锁核对流水、寻找重放起点并提交单笔撤销。

        replay 是纯计算回调，消费候选基线、后缀和被选序号，返回通过核对的新账本。
        ValueError 表示冲突或无法核对。OSError 表示 SQLite 写入失败。两者均回滚事务。
        """
        try:
            self._ensure_schema()
            with self._connect(self._db_path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                anchor, review = self._review_trade_undo(conn, ledger, record_id, undo_token, undo_generation, replay)
                if confirmation_token != review.confirmation_token:
                    raise ValueError("撤销预览已变化，请重新核对后确认")
                conn.execute("DELETE FROM trades WHERE id = ?", (record_id,))
                conn.execute("DELETE FROM trade_undo_inputs WHERE trade_id = ?", (record_id,))
                self._write_trade_undo_anchor(conn, anchor)
                self._upsert_hot_state(conn, self._serialize_hot_state(review.updated))
                conn.commit()
        except (OSError, sqlite3.Error) as exc:
            self._record_write_error("SQLite 单笔撤销提交失败", exc)
            raise OSError("未能保存撤销，账本未修改") from exc

        self._record_write_ok()
        return review.updated

    def preview_trade_undo(
        self,
        ledger: PortfolioLedger,
        record_id: int,
        undo_token: str,
        undo_generation: str,
        replay: Callable[[PortfolioLedger, Sequence[TradeUndoEntry], int], PortfolioLedger],
    ) -> TradeUndoReview:
        """在一致的 SQLite 只读快照上计算拟撤销结果，既不迁移也不修改账本。"""
        database_uri = self._db_path.resolve().as_uri() + "?mode=ro"
        try:
            with closing(sqlite3.connect(database_uri, uri=True, timeout=5.0)) as conn:
                conn.execute("BEGIN")
                _, review = self._review_trade_undo(conn, ledger, record_id, undo_token, undo_generation, replay)
                return review
        except sqlite3.Error as exc:
            _LOGGER.warning("SQLite 撤销预览读取失败: %s", type(exc).__name__)
            raise OSError("未能读取撤销预览") from exc

    def _review_trade_undo(
        self,
        conn: sqlite3.Connection,
        ledger: PortfolioLedger,
        record_id: int,
        undo_token: str,
        undo_generation: str,
        replay: Callable[[PortfolioLedger, Sequence[TradeUndoEntry], int], PortfolioLedger],
    ) -> tuple[_TradeUndoAnchor, TradeUndoReview]:
        anchor, target, updated = self._resolve_trade_undo(conn, ledger, record_id, undo_token, undo_generation, replay)
        proposed_state = updated.to_dict()
        proposed_state.pop("updated_at")
        proof = json.dumps([undo_token, ledger.to_dict(), proposed_state, anchor.from_backup], sort_keys=True)
        confirmation_token = sha256(proof.encode("utf-8")).hexdigest()
        return anchor, TradeUndoReview(target, updated, anchor.from_backup, confirmation_token)

    def _resolve_trade_undo(
        self,
        conn: sqlite3.Connection,
        ledger: PortfolioLedger,
        record_id: int,
        undo_token: str,
        undo_generation: str,
        replay: Callable[[PortfolioLedger, Sequence[TradeUndoEntry], int], PortfolioLedger],
    ) -> tuple[_TradeUndoAnchor, TradeRecord, PortfolioLedger]:
        """核对数据库身份和基线，每个候选交给纯计算重放确认。"""
        persisted = self._read_hot_state(conn)
        if persisted.to_hot_state_dict() != ledger.to_hot_state_dict():
            raise ValueError("账本已变化，请刷新后重试")
        row = conn.execute(
            f"SELECT {self._trade_columns(conn)} FROM trades WHERE id = ?",
            (record_id,),
        ).fetchone()
        if row is None:
            raise ValueError("这笔成交已不存在，请刷新流水")
        target = self._row_to_trade(row)
        if undo_token != _trade_undo_token(record_id, target, undo_generation):
            raise ValueError("这笔成交已变化，请刷新流水并重新确认")
        barrier = self._trade_undo_barrier(conn)
        if target.trade_date != ledger.trading_date or record_id <= barrier:
            raise ValueError("这笔成交已跨日或早于最近的转账、校准或批量入账，无法安全撤销")

        transfer_floor = self._activity_watermark(conn)[1]
        for anchor in self._trade_undo_anchors(conn, record_id, target):
            if not barrier <= anchor.trade_floor < record_id or anchor.transfer_floor != transfer_floor:
                continue
            if anchor.ledger.trading_date != ledger.trading_date:
                continue
            entries, target_index = self._undo_trade_suffix(conn, anchor.trade_floor, record_id)
            try:
                return anchor, target, replay(anchor.ledger, entries, target_index)
            except TradeUndoBaselineMismatch:
                continue
        raise ValueError("没有能核对当前账本的事前状态，这笔成交未撤销")

    def _undo_trade_suffix(
        self, conn: sqlite3.Connection, trade_floor: int, record_id: int,
    ) -> tuple[list[TradeUndoEntry], int]:
        """读取基线之后的成交，按主键定位选中的一笔。"""
        rows = conn.execute(
            f"SELECT id,{self._trade_columns(conn)} FROM trades WHERE id > ? ORDER BY id",
            (trade_floor,),
        ).fetchall()
        target_index = next(index for index, row in enumerate(rows) if row[0] == record_id)
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'trade_undo_inputs'"
        ).fetchone()
        type_inputs = {}
        if table is not None:
            type_inputs = dict(conn.execute(
                "SELECT trade_id,security_type FROM trade_undo_inputs WHERE trade_id > ?", (trade_floor,),
            ))
        entries = [TradeUndoEntry(self._row_to_trade(row[1:]), type_inputs.get(row[0])) for row in rows]
        return entries, target_index

    def query_activity_log(
        self,
        ledger: PortfolioLedger,
        page: int = 1,
        page_size: int = 25,
        action_filter: str = "",
        symbol_filter: str = "",
        date_from: str = "",
        date_to: str = "",
        undo_generation: str = "",
    ) -> ActivityLogPage:
        """按条件过滤并以时间倒序分页查询 trades 与 cash_transfers 联合操作流水。"""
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
            "fee_total, fee_is_estimated, '' AS note, execution_time FROM trades "
            "UNION ALL "
            "SELECT id AS record_id, 'TRANSFER' AS record_type, transfer_date AS trade_date, timestamp, "
            "direction AS action, '' AS symbol, note AS name, 0 AS quantity, '0' AS price, "
            "amount, '0' AS fee_total, 0 AS fee_is_estimated, note, '' AS execution_time FROM cash_transfers"
        )

        self._ensure_schema()
        with self._connect(self._db_path) as conn:
            undo_barrier = self._trade_undo_barrier(conn)
            total_row = conn.execute(
                f"SELECT COUNT(*) FROM ({base_union}) AS combined {where_clause}",
                params,
            ).fetchone()
            total_count = int(total_row[0]) if total_row is not None else 0

            offset = (clean_page - 1) * clean_size
            rows = conn.execute(
                f"SELECT record_id, record_type, trade_date, timestamp, action, symbol, name, "
                f"quantity, price, amount, fee_total, fee_is_estimated, note, execution_time "
                f"FROM ({base_union}) AS combined {where_clause} "
                f"ORDER BY trade_date DESC, timestamp DESC, record_id DESC LIMIT ? OFFSET ?",
                [*params, clean_size, offset],
            ).fetchall()

        items: list[ActivityLogItem] = []
        for row in rows:
            record_id = int(row[0])
            record_type = str(row[1])
            trade_date = str(row[2])
            timestamp = str(row[3])
            action = str(row[4])
            symbol = str(row[5])
            raw_name = str(row[6])
            quantity = int(row[7])
            price = Decimal(str(row[8]))
            fee_total = Decimal(str(row[10]))
            fee_is_estimated = bool(row[11])
            note = str(row[12])
            execution_time = normalize_execution_time(row[13])
            undo_token = ""

            if record_type == "TRADE":
                amount = (price * Decimal(quantity)).quantize(_MONEY_PREC, rounding=ROUND_HALF_UP)
                display_name = raw_name or symbol
                if undo_generation and trade_date == ledger.trading_date and record_id > undo_barrier:
                    token_row = (
                        trade_date, symbol, raw_name, action, quantity, price,
                        fee_total, fee_is_estimated, timestamp, execution_time,
                    )
                    undo_token = _trade_undo_token(record_id, self._row_to_trade(token_row), undo_generation)
            else:
                amount = Decimal(str(row[9]))
                display_name = raw_name or ("银证转入" if action == "CASH_IN" else "银证转出")

            items.append(
                ActivityLogItem(
                    record_id=record_id,
                    record_type=record_type,
                    trade_date=trade_date,
                    timestamp=timestamp,
                    action=action,
                    symbol=symbol,
                    name=display_name,
                    quantity=quantity,
                    price=price,
                    amount=amount,
                    fee_total=fee_total,
                    fee_is_estimated=fee_is_estimated,
                    note=note,
                    execution_time=execution_time,
                    undo_token=undo_token,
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

    def load_all_trades_and_transfers(
        self,
        ledger: PortfolioLedger,
    ) -> tuple[list[TradeRecord], list[CashTransferRecord]]:
        """读取 SQLite 全部买卖流水与银证转账流水，供历史每日盈亏回溯计算。"""
        _ = ledger
        self._ensure_schema()
        with self._connect(self._db_path) as conn:
            return self._fetch_all_trades(conn), self._fetch_all_transfers(conn)

    def upsert_daily_pnl_record(self, ledger: PortfolioLedger, record: DailyPnlRecord) -> None:
        """原子写入或更新单个交易日的盈亏记录。"""
        self.upsert_daily_pnl_records(ledger, [record])

    def upsert_daily_pnl_records(
        self,
        ledger: PortfolioLedger,
        records: Sequence[DailyPnlRecord],
    ) -> None:
        """在单个 SQLite 事务内批量写入或更新多个交易日的盈亏记录。"""
        _ = ledger
        if not records:
            return

        self._maybe_create_daily_backup()
        self._ensure_schema()
        try:
            with self._connect(self._db_path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                for record in records:
                    self._upsert_daily_pnl_row(conn, record)
                conn.commit()
        except (OSError, sqlite3.Error) as exc:
            self._record_write_error("SQLite 每日盈亏写入失败", exc)
            raise OSError(f"SQLite 每日盈亏写入失败: {exc}") from exc

        self._record_write_ok()

    def delete_daily_pnl_record(self, ledger: PortfolioLedger, trading_date: str) -> bool:
        """删除指定交易日的每日盈亏记录；存在并删除返回 True。"""
        _ = ledger
        self._maybe_create_daily_backup()
        self._ensure_schema()
        try:
            with self._connect(self._db_path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                cursor = conn.execute(
                    "DELETE FROM daily_pnl_records WHERE trading_date = ?",
                    (trading_date,),
                )
                deleted = cursor.rowcount > 0
                conn.commit()
        except (OSError, sqlite3.Error) as exc:
            self._record_write_error("SQLite 每日盈亏删除失败", exc)
            raise OSError(f"SQLite 每日盈亏删除失败: {exc}") from exc

        self._record_write_ok()
        return deleted

    def query_daily_pnl_records(
        self,
        ledger: PortfolioLedger,
        date_from: str = "",
        date_to: str = "",
    ) -> list[DailyPnlRecord]:
        """按日期范围升序查询已落盘的交易日盈亏记录。"""
        _ = ledger
        self._ensure_schema()
        conditions: list[str] = []
        params: list[object] = []
        if date_from.strip():
            conditions.append("trading_date >= ?")
            params.append(date_from.strip())
        if date_to.strip():
            conditions.append("trading_date <= ?")
            params.append(date_to.strip())

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        with self._connect(self._db_path) as conn:
            rows = conn.execute(
                "SELECT trading_date, daily_pnl, daily_pnl_rate, total_asset, "
                "prev_close_total_asset, net_cash_transfer, source, note, updated_at "
                f"FROM daily_pnl_records {where_clause} ORDER BY trading_date ASC",
                params,
            ).fetchall()

        return [self._row_to_daily_pnl(row) for row in rows]

    def get_daily_pnl_years(self, ledger: PortfolioLedger) -> list[int]:
        """返回已有每日盈亏记录涵盖的年份列表（升序）。"""
        _ = ledger
        self._ensure_schema()
        with self._connect(self._db_path) as conn:
            rows = conn.execute(
                "SELECT DISTINCT substr(trading_date, 1, 4) AS y FROM daily_pnl_records ORDER BY y ASC"
            ).fetchall()

        years: list[int] = []
        for row in rows:
            raw_year = str(row[0] or "")
            if len(raw_year) == 4 and raw_year.isdigit():
                years.append(int(raw_year))
        return years

    def export_json_text(self, ledger: PortfolioLedger) -> str:
        """汇总热状态与 SQLite 全部买卖/转账/每日盈亏历史，导出完整的 UTF-8 JSON 兼容备份。"""
        self._ensure_schema()
        with self._connect(self._db_path) as conn:
            all_trades = self._fetch_all_trades(conn)
            all_transfers = self._fetch_all_transfers(conn)
            all_daily_pnl = self._fetch_all_daily_pnl(conn)

        full_ledger = deepcopy(ledger)
        today_str = full_ledger.trading_date
        full_ledger.intraday_trades = [t for t in all_trades if today_str and t.trade_date == today_str]
        full_ledger.trade_history = [t for t in all_trades if not (today_str and t.trade_date == today_str)]
        full_ledger.cash_transfers = all_transfers
        full_ledger.daily_pnl_records = all_daily_pnl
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
            "CREATE TABLE IF NOT EXISTS trade_undo_inputs ("
            "trade_id INTEGER PRIMARY KEY, security_type TEXT NOT NULL)"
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
            "CREATE TABLE IF NOT EXISTS daily_pnl_records ("
            "trading_date TEXT PRIMARY KEY, "
            "daily_pnl TEXT NOT NULL, "
            "daily_pnl_rate TEXT NOT NULL, "
            "total_asset TEXT NOT NULL DEFAULT '0', "
            "prev_close_total_asset TEXT NOT NULL DEFAULT '0', "
            "net_cash_transfer TEXT NOT NULL DEFAULT '0', "
            "source TEXT NOT NULL DEFAULT 'auto', "
            "note TEXT NOT NULL DEFAULT '', "
            "updated_at TEXT NOT NULL DEFAULT '')"
        )
        conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES('db_schema_version', ?)",
            (_DB_SCHEMA_VERSION,),
        )

    def _initialize_empty_db(self, ledger: PortfolioLedger) -> None:
        """初始化全新的空 SQLite 账本文件。"""
        self._write_full_ledger(ledger, [], [], [])

    def _write_full_ledger(
        self,
        ledger: PortfolioLedger,
        trades: Sequence[TradeRecord],
        transfers: Sequence[CashTransferRecord],
        daily_pnl_records: Sequence[DailyPnlRecord] = (),
    ) -> None:
        """在单事务中完整写入热状态与全部买卖/转账/每日盈亏历史。"""
        self._ensure_schema()
        hot_payload = self._serialize_hot_state(ledger)
        with self._connect(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._upsert_hot_state(conn, hot_payload)
            conn.execute("DELETE FROM trades")
            conn.execute("DELETE FROM cash_transfers")
            conn.execute("DELETE FROM archived_positions")
            conn.execute("DELETE FROM daily_pnl_records")
            for trade in trades:
                self._insert_trade_row(conn, trade)
            for transfer in transfers:
                self._insert_transfer_row(conn, transfer)
            for record in daily_pnl_records:
                self._upsert_daily_pnl_row(conn, record)
            self._close_trade_undo_range(conn)
            conn.commit()
        self._record_write_ok()

    @staticmethod
    def _activity_watermark(conn: sqlite3.Connection) -> tuple[int, int]:
        row = conn.execute(
            "SELECT COALESCE((SELECT MAX(id) FROM trades), 0), "
            "COALESCE((SELECT MAX(id) FROM cash_transfers), 0)"
        ).fetchone()
        return int(row[0]), int(row[1])

    @staticmethod
    def _trade_undo_barrier(conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (_UNDO_BARRIER_KEY,)).fetchone()
        if row is None:
            return 0
        value = str(row[0])
        if len(value) > len(str(MAX_SQLITE_RECORD_ID)) or not value.isascii() or not value.isdigit():
            _LOGGER.warning("账本撤销边界无效，已隐藏撤销凭据")
            return MAX_SQLITE_RECORD_ID
        barrier = int(value)
        if barrier > MAX_SQLITE_RECORD_ID:
            _LOGGER.warning("账本撤销边界超过 SQLite 行号范围，已隐藏撤销凭据")
            return MAX_SQLITE_RECORD_ID
        return barrier

    def _close_trade_undo_range(self, conn: sqlite3.Connection) -> None:
        """转账、校准或批量改写后，之前的成交已无法用连续单笔重放校验。"""
        trade_floor, _ = self._activity_watermark(conn)
        conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (_UNDO_BARRIER_KEY, str(trade_floor)),
        )
        conn.execute("DELETE FROM meta WHERE key = ?", (_UNDO_ANCHOR_KEY,))
        conn.execute("DELETE FROM trade_undo_inputs")

    def _ensure_trade_undo_anchor(self, conn: sqlite3.Connection, ledger: PortfolioLedger) -> None:
        trade_floor, transfer_floor = self._activity_watermark(conn)
        if self._trade_undo_barrier(conn) > trade_floor:
            self._close_trade_undo_range(conn)
        try:
            anchor = self._read_trade_undo_anchor(conn)
        except ValueError:
            # 新成交仍可正常入账，但损坏的基线之前的流水不再参与撤销。
            self._close_trade_undo_range(conn)
            anchor = None
        if anchor is None or anchor.ledger.trading_date != ledger.trading_date:
            conn.execute("DELETE FROM trade_undo_inputs")
            self._write_trade_undo_anchor(conn, _TradeUndoAnchor(trade_floor, transfer_floor, ledger))

    @staticmethod
    def _read_trade_undo_anchor(conn: sqlite3.Connection) -> _TradeUndoAnchor | None:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (_UNDO_ANCHOR_KEY,)).fetchone()
        if row is None:
            return None
        try:
            raw = json.loads(str(row[0]))
        except json.JSONDecodeError as exc:
            raise ValueError("账本撤销基线无效") from exc
        if not isinstance(raw, dict):
            raise ValueError("账本撤销基线无效")
        trade_floor = raw.get("trade_floor")
        transfer_floor = raw.get("transfer_floor")
        if type(trade_floor) is not int or type(transfer_floor) is not int or trade_floor < 0 or transfer_floor < 0:
            raise ValueError("账本撤销基线的流水边界无效")
        from_backup = raw.get("from_backup", False)
        if not isinstance(from_backup, bool):
            raise ValueError("账本撤销基线的来源无效")
        return _TradeUndoAnchor(trade_floor, transfer_floor, PortfolioLedger.from_dict(raw.get("ledger")), from_backup)

    @staticmethod
    def _write_trade_undo_anchor(conn: sqlite3.Connection, anchor: _TradeUndoAnchor) -> None:
        """仅保存重放所需的交易日、账户和持仓，沿用热状态字段的序列化契约。"""
        data = {
            "trade_floor": anchor.trade_floor,
            "transfer_floor": anchor.transfer_floor,
            "from_backup": anchor.from_backup,
            "ledger": {
                "trading_date": anchor.ledger.trading_date,
                "account": anchor.ledger.account.to_dict(),
                "positions": [position.to_dict() for position in anchor.ledger.positions],
            },
        }
        conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (_UNDO_ANCHOR_KEY, json.dumps(data, ensure_ascii=False, separators=(",", ":"))),
        )

    @staticmethod
    def _read_hot_state(conn: sqlite3.Connection) -> PortfolioLedger:
        row = conn.execute("SELECT value FROM meta WHERE key = 'ledger_state_json'").fetchone()
        if row is None:
            raise ValueError("SQLite 账本缺少 ledger_state_json 状态记录")
        return PortfolioLedger.from_dict(json.loads(str(row[0])))

    def _trade_undo_anchors(
        self, conn: sqlite3.Connection, record_id: int, target: TradeRecord,
    ) -> Iterator[_TradeUndoAnchor]:
        """先尝试已落盘基线，再只读查找录入前的同日备份候选。"""
        try:
            anchor = self._read_trade_undo_anchor(conn)
        except ValueError:
            _LOGGER.warning("无法读取账本撤销基线，将核对可用备份")
            anchor = None
        if anchor is not None:
            yield anchor

        submitted_at = datetime.fromisoformat(target.timestamp)
        if submitted_at.tzinfo is None:
            return
        for path in sorted(self._backup_dir.glob("ledger_*.db"), reverse=True):
            try:
                created_at = datetime.strptime(path.stem[7:], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
                # 成交只记录到秒，具体先后再以备份缺少该主键与流水前缀来核实。
                if created_at >= submitted_at + timedelta(seconds=1):
                    continue
                with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as backup:
                    trade_floor, transfer_floor = self._activity_watermark(backup)
                    if trade_floor >= record_id:
                        continue
                    state = self._read_hot_state(backup)
                    if state.trading_date != target.trade_date:
                        continue
                    if not self._matches_trade_undo_prefix(conn, backup, trade_floor, transfer_floor, target):
                        continue
                yield _TradeUndoAnchor(trade_floor, transfer_floor, state, from_backup=True)
            except (OSError, ValueError, sqlite3.Error, TypeError):
                # 滚动备份缺失、异构或损坏时继续尝试更早的副本。
                continue

    def _matches_trade_undo_prefix(
        self,
        conn: sqlite3.Connection,
        backup: sqlite3.Connection,
        trade_floor: int,
        transfer_floor: int,
        target: TradeRecord,
    ) -> bool:
        """比对当日成交前缀及两表边界，排除还原后不同分支上的备份。"""
        def trade_prefix(source: sqlite3.Connection) -> list[tuple[object, ...]]:
            return source.execute(
                f"SELECT id,{self._trade_columns(source)} FROM trades "
                "WHERE (trade_date = ? AND id <= ?) OR id = ? ORDER BY id",
                (target.trade_date, trade_floor, trade_floor),
            ).fetchall()

        transfer_sql = "SELECT id,transfer_date,direction,amount,timestamp,note FROM cash_transfers WHERE id = ?"
        return (
            trade_prefix(conn) == trade_prefix(backup)
            and conn.execute(transfer_sql, (transfer_floor,)).fetchone()
            == backup.execute(transfer_sql, (transfer_floor,)).fetchone()
        )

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

    def _insert_trade_row(self, conn: sqlite3.Connection, trade: TradeRecord) -> int:
        """向 trades 表插入单条成交记录并返回 SQLite 行号。"""
        cursor = conn.execute(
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
        return int(cursor.lastrowid)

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

    def _upsert_daily_pnl_row(self, conn: sqlite3.Connection, record: DailyPnlRecord) -> None:
        """向 daily_pnl_records 表写入或覆盖单个交易日记录。"""
        serialized = record.to_dict()
        conn.execute(
            "INSERT INTO daily_pnl_records("
            "trading_date, daily_pnl, daily_pnl_rate, total_asset, "
            "prev_close_total_asset, net_cash_transfer, source, note, updated_at"
            ") VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(trading_date) DO UPDATE SET "
            "daily_pnl=excluded.daily_pnl, "
            "daily_pnl_rate=excluded.daily_pnl_rate, "
            "total_asset=excluded.total_asset, "
            "prev_close_total_asset=excluded.prev_close_total_asset, "
            "net_cash_transfer=excluded.net_cash_transfer, "
            "source=excluded.source, "
            "note=excluded.note, "
            "updated_at=excluded.updated_at",
            (
                str(serialized["trading_date"]),
                str(serialized["daily_pnl"]),
                str(serialized["daily_pnl_rate"]),
                str(serialized["total_asset"]),
                str(serialized["prev_close_total_asset"]),
                str(serialized["net_cash_transfer"]),
                str(serialized["source"]),
                str(serialized["note"]),
                str(serialized["updated_at"]),
            ),
        )

    def _read_hot_ledger(self, path: Path) -> PortfolioLedger:
        """校验 SQLite 文件并加载热状态及当日 intraday_trades。"""
        self._validate_db_file(path)
        with self._connect(path) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            self._upgrade_trade_time(conn)
            ledger = self._read_hot_state(conn)
            ledger.trade_history = []
            ledger.cash_transfers = []
            ledger.daily_pnl_records = []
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
            if "daily_pnl_records" in tables:
                self._fetch_all_daily_pnl(conn)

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

    def _fetch_all_daily_pnl(self, conn: sqlite3.Connection) -> list[DailyPnlRecord]:
        """按日期升序读取全部每日盈亏记录。"""
        rows = conn.execute(
            "SELECT trading_date, daily_pnl, daily_pnl_rate, total_asset, "
            "prev_close_total_asset, net_cash_transfer, source, note, updated_at "
            "FROM daily_pnl_records ORDER BY trading_date ASC"
        ).fetchall()
        return [self._row_to_daily_pnl(row) for row in rows]

    def _row_to_daily_pnl(self, row: tuple[object, ...]) -> DailyPnlRecord:
        """将 daily_pnl_records 表行数据校验转换为 DailyPnlRecord。"""
        return DailyPnlRecord.from_dict(
            {
                "trading_date": row[0],
                "daily_pnl": row[1],
                "daily_pnl_rate": row[2],
                "total_asset": row[3],
                "prev_close_total_asset": row[4],
                "net_cash_transfer": row[5],
                "source": row[6],
                "note": row[7],
                "updated_at": row[8],
            }
        )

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
        hot_ledger.daily_pnl_records = []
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
        all_daily_pnl = list(legacy_ledger.daily_pnl_records)
        self._write_full_ledger(legacy_ledger, all_trades, all_transfers, all_daily_pnl)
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
