"""版本化 JSON 账本原子持久化存储。

职责：
1. 采用临时文件 + fsync + os.replace 实现防断电截断的原子写盘；
2. 每次写入前保留滚动备份（最多 max_backups 份）；
3. 启动加载主文件损坏时，自动按时间倒序回滚至最近一份校验通过的备份。
边界：只负责账本序列化读写与备份轮转，不执行持仓财务计算。
"""

from collections.abc import Sequence
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import json
import os

from carputer_stock.domain.models import (
    ActivityLogItem,
    ActivityLogPage,
    CashTransferRecord,
    DailyPnlRecord,
    PortfolioLedger,
    PositionRecord,
    TradeRecord,
    ZERO,
)
from carputer_stock.infra.observability import MetricsRegistry, get_logger


_LOGGER = get_logger("infra.ledger_store")
_MONEY_PREC = Decimal("0.01")


def make_trade_signature(
    trade_date: str,
    symbol: str,
    side: str,
    quantity: int,
    price: Decimal,
) -> tuple[str, str, str, int, str]:
    """构造用于交易流水查重的规范化签名元组（日期、代码、方向、股数、4位小数成交价）。"""
    return (
        trade_date.strip(),
        symbol.strip().lower(),
        side.strip().upper(),
        int(quantity),
        f"{price:.4f}",
    )


def make_transfer_signature(
    transfer_date: str,
    direction: str,
    amount: Decimal,
) -> tuple[str, str, str]:
    """构造用于银证转账查重的规范化签名元组（日期、方向、2位小数绝对金额）。"""
    return (
        transfer_date.strip(),
        direction.strip().upper(),
        f"{abs(amount):.2f}",
    )


class LedgerStore:
    """本地持仓账本的原子文件存储适配器。

    线程安全：调用方（PortfolioService）须持锁串行化读写操作。
    """

    def __init__(
        self,
        ledger_path: Path,
        backup_dir: Path,
        max_backups: int = 5,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self._ledger_path = ledger_path
        self._backup_dir = backup_dir
        self._max_backups = max(1, max_backups)
        self._metrics = metrics

    @property
    def ledger_path(self) -> Path:
        """主账本文件路径。"""
        return self._ledger_path

    @property
    def keeps_history_external(self) -> bool:
        """JSON 存储将历史流水随主账本保存在内存中。"""
        return False

    def commit_trade(self, ledger: PortfolioLedger, trade: TradeRecord) -> None:
        """保存包含新成交记录的完整 JSON 账本。"""
        _ = trade
        self.save(ledger)

    def commit_cash_transfer(self, ledger: PortfolioLedger, transfer: CashTransferRecord) -> None:
        """保存包含新银证转账记录的完整 JSON 账本。"""
        _ = transfer
        self.save(ledger)

    def commit_batch(
        self,
        ledger: PortfolioLedger,
        new_trades: Sequence[TradeRecord],
        new_transfers: Sequence[CashTransferRecord],
        replace_all_history: bool = False,
    ) -> None:
        """保存批量流水后的完整 JSON 账本。"""
        _ = (new_trades, new_transfers, replace_all_history)
        self.save(ledger)

    def replace_from_ledger(self, ledger: PortfolioLedger) -> PortfolioLedger:
        """用导入账本覆盖保存并返回可直接驻留内存的账本对象。"""
        self.save(ledger)
        return ledger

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
        """基于内存账本过滤、倒序排序并分页返回买卖与银证转账流水。"""
        # 兼容 SQLite 查询接口。JSON 后端的流水行号按次重建，不能充当撤销标识。
        _ = undo_generation
        clean_page = max(1, page)
        clean_size = max(1, min(200, page_size))
        clean_action = action_filter.strip().upper()
        clean_symbol = symbol_filter.strip().lower()
        clean_from = date_from.strip()
        clean_to = date_to.strip()

        combined: list[ActivityLogItem] = []
        seq = 1
        for trade in (*ledger.trade_history, *ledger.intraday_trades):
            gross = (trade.price * Decimal(trade.quantity)).quantize(_MONEY_PREC, rounding=ROUND_HALF_UP)
            combined.append(
                ActivityLogItem(
                    record_id=seq,
                    record_type="TRADE",
                    trade_date=trade.trade_date,
                    timestamp=trade.timestamp,
                    action=trade.side.value,
                    symbol=trade.symbol,
                    name=trade.name or trade.symbol,
                    quantity=trade.quantity,
                    price=trade.price,
                    amount=gross,
                    fee_total=trade.fee_total,
                    fee_is_estimated=trade.fee_is_estimated,
                    note="",
                    execution_time=trade.execution_time,
                )
            )
            seq += 1

        for transfer in ledger.cash_transfers:
            combined.append(
                ActivityLogItem(
                    record_id=seq,
                    record_type="TRANSFER",
                    trade_date=transfer.transfer_date,
                    timestamp=transfer.timestamp,
                    action=transfer.direction,
                    symbol="",
                    name=transfer.note or ("银证转入" if transfer.direction == "CASH_IN" else "银证转出"),
                    quantity=0,
                    price=ZERO,
                    amount=transfer.amount,
                    fee_total=ZERO,
                    fee_is_estimated=False,
                    note=transfer.note,
                )
            )
            seq += 1

        filtered: list[ActivityLogItem] = []
        for item in combined:
            if clean_action == "TRADE" and item.record_type != "TRADE":
                continue
            if clean_action == "TRANSFER" and item.record_type != "TRANSFER":
                continue
            if clean_action in ("BUY", "SELL", "CASH_IN", "CASH_OUT") and item.action != clean_action:
                continue
            if clean_symbol and clean_symbol not in item.symbol.lower() and clean_symbol not in item.name.lower():
                continue
            if clean_from and item.trade_date < clean_from:
                continue
            if clean_to and item.trade_date > clean_to:
                continue
            filtered.append(item)

        filtered.sort(key=lambda row: (row.trade_date, row.timestamp, row.record_id), reverse=True)
        total = len(filtered)
        start = (clean_page - 1) * clean_size
        page_items = tuple(filtered[start : start + clean_size])
        return ActivityLogPage(items=page_items, total=total, page=clean_page, page_size=clean_size)

    def get_chart_trades(
        self, ledger: PortfolioLedger, symbol: str, first_day: str, last_day: str,
    ) -> list[TradeRecord]:
        """从 JSON 账本的历史和当日流水中筛选图表范围。"""
        return [
            trade for trade in (*ledger.trade_history, *ledger.intraday_trades)
            if trade.symbol == symbol and first_day <= trade.trade_date <= last_day
        ]

    def get_existing_signatures(
        self,
        ledger: PortfolioLedger,
        dates: set[str],
    ) -> tuple[dict[tuple[str, str, str, int, str], list[str]], dict[tuple[str, str, str], int]]:
        """返回指定日期内各成交签名的逐笔时刻列表，以及各银证转账签名的出现次数。"""
        trade_times: dict[tuple[str, str, str, int, str], list[str]] = {}
        transfer_counts: dict[tuple[str, str, str], int] = {}

        for trade in (*ledger.trade_history, *ledger.intraday_trades):
            if dates and trade.trade_date not in dates:
                continue
            sig = make_trade_signature(trade.trade_date, trade.symbol, trade.side.value, trade.quantity, trade.price)
            trade_times.setdefault(sig, []).append(trade.execution_time)

        for transfer in ledger.cash_transfers:
            if dates and transfer.transfer_date not in dates:
                continue
            sig = make_transfer_signature(transfer.transfer_date, transfer.direction, transfer.amount)
            transfer_counts[sig] = transfer_counts.get(sig, 0) + 1

        return trade_times, transfer_counts

    def archive_cleared_positions(self, positions: Sequence[PositionRecord], cleared_date: str) -> None:
        """JSON 存储暂不单独落盘归档清仓明细，依赖 trade_history 回放计算。"""
        _ = (positions, cleared_date)

    def load_all_trades_and_archived(
        self,
        ledger: PortfolioLedger,
    ) -> tuple[list[TradeRecord], list[tuple[str, PositionRecord]]]:
        """返回全部内存买卖流水与空的归档清仓列表。"""
        return [*ledger.trade_history, *ledger.intraday_trades], []

    def load_all_trades_and_transfers(
        self,
        ledger: PortfolioLedger,
    ) -> tuple[list[TradeRecord], list[CashTransferRecord]]:
        """返回全部内存买卖流水与银证转账流水。"""
        return [*ledger.trade_history, *ledger.intraday_trades], list(ledger.cash_transfers)

    def upsert_daily_pnl_record(self, ledger: PortfolioLedger, record: DailyPnlRecord) -> None:
        """写入或更新单个交易日的盈亏记录并落盘。"""
        self.upsert_daily_pnl_records(ledger, [record])

    def upsert_daily_pnl_records(
        self,
        ledger: PortfolioLedger,
        records: Sequence[DailyPnlRecord],
    ) -> None:
        """批量写入或更新多个交易日的盈亏记录并原子保存 JSON 账本。"""
        if not records:
            return
        by_date = {item.trading_date: item for item in ledger.daily_pnl_records}
        for record in records:
            by_date[record.trading_date] = record
        ledger.daily_pnl_records = [by_date[key] for key in sorted(by_date)]
        self.save(ledger)

    def delete_daily_pnl_record(self, ledger: PortfolioLedger, trading_date: str) -> bool:
        """删除指定交易日的每日盈亏记录并落盘。"""
        before = len(ledger.daily_pnl_records)
        ledger.daily_pnl_records = [
            item for item in ledger.daily_pnl_records if item.trading_date != trading_date
        ]
        if len(ledger.daily_pnl_records) == before:
            return False
        self.save(ledger)
        return True

    def query_daily_pnl_records(
        self,
        ledger: PortfolioLedger,
        date_from: str = "",
        date_to: str = "",
    ) -> list[DailyPnlRecord]:
        """按日期范围升序查询内存账本中的每日盈亏记录。"""
        clean_from = date_from.strip()
        clean_to = date_to.strip()
        matched = [
            item
            for item in ledger.daily_pnl_records
            if (not clean_from or item.trading_date >= clean_from)
            and (not clean_to or item.trading_date <= clean_to)
        ]
        matched.sort(key=lambda item: item.trading_date)
        return matched

    def get_daily_pnl_years(self, ledger: PortfolioLedger) -> list[int]:
        """返回内存账本中每日盈亏记录涵盖的年份列表（升序）。"""
        years: set[int] = set()
        for item in ledger.daily_pnl_records:
            prefix = item.trading_date[:4]
            if len(prefix) == 4 and prefix.isdigit():
                years.add(int(prefix))
        return sorted(years)

    def export_db_bytes(self) -> bytes | None:
        """JSON 存储不支持导出 SQLite 数据库文件。"""
        return None

    def restore_db_bytes(self, raw_bytes: bytes) -> PortfolioLedger:
        """JSON 存储不支持恢复 SQLite 数据库文件。"""
        _ = raw_bytes
        raise ValueError("当前实例使用 JSON 存储，不支持恢复 SQLite .db 备份")

    def load(self) -> PortfolioLedger:
        """加载本地账本；若不存在返回空账本，若主文件损坏则自动从最新有效备份恢复。

        Returns:
            校验通过的 PortfolioLedger 实例。
        """
        if not self._ledger_path.exists():
            recovered = self._try_recover_from_backups()
            if recovered is not None:
                return recovered

            _LOGGER.info("账本文件不存在，初始化新账本: %s", str(self._ledger_path))
            return PortfolioLedger()

        try:
            return self._read_and_validate(self._ledger_path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            _LOGGER.error("主账本读取失败(%s)，尝试从备份恢复: %s", str(self._ledger_path), str(exc))
            recovered = self._try_recover_from_backups()
            if recovered is not None:
                return recovered

            _LOGGER.warning("无可用备份，回退为空账本")
            return PortfolioLedger()

    def save(self, ledger: PortfolioLedger) -> None:
        """将账本原子写入磁盘并轮转历史备份。

        Args:
            ledger: 待保存的账本对象。

        Raises:
            OSError: 磁盘空间不足或权限错误导致写入失败。
        """
        self._ledger_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(ledger.to_dict(), ensure_ascii=False, indent=2) + "\n"

        if self._ledger_path.exists():
            self._create_backup_copy()

        tmp_path = self._ledger_path.with_suffix(".json.tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())

            os.replace(tmp_path, self._ledger_path)
        except OSError as exc:
            if self._metrics is not None:
                self._metrics.increment("ledger_write_error")
            _LOGGER.error("账本原子写入失败: %s", str(exc))
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise

        if self._metrics is not None:
            self._metrics.increment("ledger_write_ok")

    def export_json_text(self, ledger: PortfolioLedger) -> str:
        """导出带缩进的 UTF-8 JSON 文本，供 Web 下载备份。"""
        return json.dumps(ledger.to_dict(), ensure_ascii=False, indent=2) + "\n"

    def parse_json_text(self, json_text: str) -> PortfolioLedger:
        """校验并解析用户上传的 JSON 备份文本。"""
        raw_data = json.loads(json_text)
        return PortfolioLedger.from_dict(raw_data)

    def _read_and_validate(self, path: Path) -> PortfolioLedger:
        """读取单个账本文件并执行 schema 与字段校验。"""
        raw_text = path.read_text(encoding="utf-8")
        raw_data = json.loads(raw_text)
        return PortfolioLedger.from_dict(raw_data)

    def _create_backup_copy(self) -> None:
        """在覆盖主文件前复制一份时间戳备份，并清理超出上限的旧备份。"""
        try:
            self._backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            backup_path = self._backup_dir / f"ledger_{stamp}.json"
            backup_path.write_bytes(self._ledger_path.read_bytes())
            self._prune_old_backups()
        except OSError as exc:
            _LOGGER.warning("创建账本备份失败（不阻塞主写入）: %s", str(exc))

    def _prune_old_backups(self) -> None:
        """仅保留最近 max_backups 份滚动备份。"""
        backups = sorted(self._backup_dir.glob("ledger_*.json"), reverse=True)
        for stale_file in backups[self._max_backups :]:
            try:
                stale_file.unlink()
            except OSError:
                pass

    def _try_recover_from_backups(self) -> PortfolioLedger | None:
        """按时间倒序尝试从有效备份恢复账本。"""
        if not self._backup_dir.exists():
            return None

        backups = sorted(self._backup_dir.glob("ledger_*.json"), reverse=True)
        for backup_file in backups:
            try:
                recovered = self._read_and_validate(backup_file)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                _LOGGER.warning("跳过损坏备份 %s: %s", str(backup_file.name), str(exc))
                continue

            if self._metrics is not None:
                self._metrics.increment("ledger_backup_recovery")
            _LOGGER.warning("已从备份恢复账本: %s", str(backup_file.name))
            return recovered

        return None
