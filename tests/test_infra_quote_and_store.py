"""基础设施层单元测试：行情报文防御解析、原子写盘与备份回滚、券商表导入与 OCR Diff。

职责：验证 quote_provider.py、ledger_store.py、broker_import.py 与 ocr_provider.py。
"""

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from carputer_stock.domain.models import (
    AccountState,
    CashTransferRecord,
    PortfolioLedger,
    PositionRecord,
    TradeRecord,
    TradeSide,
)
from carputer_stock.domain.symbol import SecurityType
from carputer_stock.infra.broker_import import parse_broker_holdings_table
from carputer_stock.infra.ledger_store import LedgerStore
from carputer_stock.infra.observability import MetricsRegistry
from carputer_stock.infra.ocr_provider import (
    build_calibration_diff,
    parse_ocr_json_payload,
    parse_trades_ocr_json_payload,
    parse_watchlist_ocr_json_payload,
)
from carputer_stock.infra.quote_provider import SinaQuoteProvider, TencentQuoteProvider
from carputer_stock.infra.sqlite_store import SqliteLedgerStore


class TestQuoteParsers(unittest.TestCase):
    """测试腾讯与新浪行情报文的正常解析与异常防御过滤。"""

    def test_tencent_parse_valid_and_malformed_lines(self) -> None:
        metrics = MetricsRegistry()
        provider = TencentQuoteProvider(metrics=metrics)

        fields = ["0"] * 40
        fields[1] = "贵州茅台"
        fields[3] = "1520.50"
        fields[4] = "1500.00"
        fields[5] = "1505.00"
        fields[30] = "20261127143000"
        fields[33] = "1530.00"
        fields[34] = "1498.00"
        valid_line = f'v_sh600519="{"~".join(fields)}";'
        bad_line = 'v_sz000001="truncated~only~three";'
        neg_fields = list(fields)
        neg_fields[3] = "-5.00"
        neg_line = f'v_sz000002="{"~".join(neg_fields)}";'

        payload = "\n".join((valid_line, bad_line, neg_line)).encode("gbk")
        quotes = provider.parse_response_bytes(payload)

        self.assertIn("sh600519", quotes)
        self.assertNotIn("sz000001", quotes)
        self.assertNotIn("sz000002", quotes)
        self.assertEqual(quotes["sh600519"].name, "贵州茅台")
        self.assertEqual(quotes["sh600519"].last_price, Decimal("1520.50"))
        self.assertEqual(quotes["sh600519"].prev_close, Decimal("1500.00"))
        self.assertEqual(metrics.snapshot().counters["quote_parse_error"], 2)

    def test_sina_parse_valid_and_suspended(self) -> None:
        provider = SinaQuoteProvider()
        parts = ["0"] * 33
        parts[0] = "平安银行"
        parts[1] = "11.10"
        parts[2] = "11.00"
        parts[3] = "11.35"
        parts[4] = "11.40"
        parts[5] = "11.05"
        parts[30] = "2026-11-27"
        parts[31] = "14:25:00"
        line_normal = f'var hq_str_sz000001="{",".join(parts)}";'

        susp_parts = list(parts)
        susp_parts[0] = "停牌股"
        susp_parts[3] = "0.000"
        line_suspended = f'var hq_str_sh600000="{",".join(susp_parts)}";'

        quotes = provider.parse_response_bytes(f"{line_normal}\n{line_suspended}".encode("gbk"))
        self.assertEqual(quotes["sz000001"].last_price, Decimal("11.35"))
        self.assertFalse(quotes["sz000001"].is_suspended)
        self.assertTrue(quotes["sh600000"].is_suspended)


class TestLedgerStore(unittest.TestCase):
    """测试原子持久化、滚动备份上限与损坏自动回滚恢复。"""

    def test_atomic_save_backup_prune_and_corruption_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            metrics = MetricsRegistry()
            store = LedgerStore(
                ledger_path=root / "ledger.json",
                backup_dir=root / "backups",
                max_backups=2,
                metrics=metrics,
            )

            for step in range(1, 5):
                ledger = PortfolioLedger(
                    trading_date="2026-11-27",
                    account=AccountState(cash_available=Decimal(str(step * 1000))),
                )
                store.save(ledger)

            backups = list((root / "backups").glob("ledger_*.json"))
            self.assertEqual(len(backups), 2)

            # 模拟断电导致主文件截断损坏
            (root / "ledger.json").write_text("{corrupted_json", encoding="utf-8")
            recovered = store.load()
            self.assertEqual(recovered.account.cash_available, Decimal("3000"))
            self.assertEqual(metrics.snapshot().counters["ledger_backup_recovery"], 1)


class TestSqliteLedgerStore(unittest.TestCase):
    """测试 SQLite 单文件存储：自动迁移、冷热分离、分页查询、.db 备份恢复与损坏回滚。"""

    def test_auto_migration_from_legacy_json_and_hot_memory_separation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            json_path = root / "ledger.json"
            db_path = root / "ledger.db"
            backup_dir = root / "backups"

            legacy_store = LedgerStore(json_path, backup_dir)
            legacy_ledger = PortfolioLedger(
                trading_date="2026-11-30",
                account=AccountState(cash_available=Decimal("25000.00")),
                positions=[
                    PositionRecord(
                        symbol="sh600519",
                        name="贵州茅台",
                        security_type=SecurityType.STOCK,
                        quantity=100,
                        avg_cost_price=Decimal("1500.0000"),
                    )
                ],
                intraday_trades=[
                    TradeRecord(
                        trade_date="2026-11-30",
                        symbol="sh600519",
                        side=TradeSide.BUY,
                        quantity=100,
                        price=Decimal("1500.00"),
                        fee_total=Decimal("5.00"),
                        fee_is_estimated=False,
                        timestamp="2026-11-30T10:15:00+08:00",
                        name="贵州茅台",
                    )
                ],
                trade_history=[
                    TradeRecord(
                        trade_date="2026-11-20",
                        symbol="sz000001",
                        side=TradeSide.BUY,
                        quantity=500,
                        price=Decimal("10.50"),
                        fee_total=Decimal("5.00"),
                        fee_is_estimated=True,
                        timestamp="2026-11-20T09:40:00+08:00",
                        name="平安银行",
                    )
                ],
                cash_transfers=[
                    CashTransferRecord(
                        transfer_date="2026-11-19",
                        direction="CASH_IN",
                        amount=Decimal("50000.00"),
                        timestamp="2026-11-19T09:05:00+08:00",
                        note="招行转入",
                    )
                ],
            )
            legacy_store.save(legacy_ledger)

            metrics = MetricsRegistry()
            sqlite_store = SqliteLedgerStore(
                db_path=db_path,
                backup_dir=backup_dir,
                legacy_json_path=json_path,
                metrics=metrics,
            )
            hot_ledger = sqlite_store.load()

            # 自动迁移成功且保留原 JSON 文件；内存仅保留当日流水，历史留存在 SQLite 表
            self.assertTrue(db_path.exists())
            self.assertTrue(json_path.exists())
            self.assertEqual(hot_ledger.account.cash_available, Decimal("25000.00"))
            self.assertEqual(len(hot_ledger.intraday_trades), 1)
            self.assertEqual(len(hot_ledger.trade_history), 0)
            self.assertEqual(len(hot_ledger.cash_transfers), 0)

            # 联合流水倒序分页查询与多维筛选
            all_page = sqlite_store.query_activity_log(hot_ledger, page=1, page_size=2)
            self.assertEqual(all_page.total, 3)
            self.assertEqual(all_page.total_pages, 2)
            self.assertEqual([item.trade_date for item in all_page.items], ["2026-11-30", "2026-11-20"])

            transfer_page = sqlite_store.query_activity_log(hot_ledger, action_filter="TRANSFER")
            self.assertEqual(transfer_page.total, 1)
            self.assertEqual(transfer_page.items[0].amount, Decimal("50000.00"))

            sym_page = sqlite_store.query_activity_log(hot_ledger, symbol_filter="平安")
            self.assertEqual(sym_page.total, 1)
            self.assertEqual(sym_page.items[0].symbol, "sz000001")

            # JSON 兼容导出包含全部历史买卖与银证转账
            exported = sqlite_store.parse_json_text(sqlite_store.export_json_text(hot_ledger))
            self.assertEqual(len(exported.intraday_trades), 1)
            self.assertEqual(len(exported.trade_history), 1)
            self.assertEqual(len(exported.cash_transfers), 1)

    def test_sqlite_backup_export_restore_and_corruption_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            db_path = root / "ledger.db"
            backup_dir = root / "backups"
            metrics = MetricsRegistry()
            store = SqliteLedgerStore(db_path=db_path, backup_dir=backup_dir, max_backups=3, metrics=metrics)

            ledger = store.load()
            ledger.trading_date = "2026-11-30"
            ledger.account.cash_available = Decimal("18888.00")
            trade = TradeRecord(
                trade_date="2026-11-30",
                symbol="sh600519",
                side=TradeSide.BUY,
                quantity=100,
                price=Decimal("1520.00"),
                fee_total=Decimal("5.10"),
                fee_is_estimated=True,
                timestamp="2026-11-30T10:00:00+08:00",
                name="贵州茅台",
            )
            ledger.intraday_trades.append(trade)
            store.commit_trade(ledger, trade)

            # 导出独立 .db 字节流并拒绝非法文件恢复
            exported_db = store.export_db_bytes()
            self.assertIsNotNone(exported_db)
            assert exported_db is not None
            self.assertTrue(exported_db.startswith(b"SQLite format 3\x00"))
            with self.assertRaises(ValueError):
                store.restore_db_bytes(b"invalid_not_sqlite_payload")

            # 修改线上数据后从导出 .db 单文件完整恢复
            ledger.account.cash_available = Decimal("1.00")
            store.save(ledger)
            restored = store.restore_db_bytes(exported_db)
            self.assertEqual(restored.account.cash_available, Decimal("18888.00"))
            self.assertEqual(len(restored.intraday_trades), 1)

            # 模拟主数据库文件被断电截断损坏，自动从滚动备份回滚
            db_path.write_bytes(b"corrupted_sqlite_bytes")
            recovered = store.load()
            self.assertEqual(recovered.account.cash_available, Decimal("1.00"))
            self.assertEqual(metrics.snapshot().counters["ledger_backup_recovery"], 1)


class TestBrokerImportAndOcr(unittest.TestCase):
    """测试长江证券汇智版 GBK/TSV 导出解析与 OCR 草稿 Diff 比对。"""

    def test_parse_changjiang_gbk_tsv_export(self) -> None:
        tsv_text = (
            "证券代码\t证券名称\t股票余额\t可用余额\t成本价\t市价\n"
            "600519\t贵州茅台\t100\t100\t1500.50\t1520.00\n"
            "510300\t沪深300ETF\t2000\t2000\t3.850\t4.000\n"
            "合计\t\t\t\t\t\n"
        )
        draft = parse_broker_holdings_table(tsv_text.encode("gbk"))
        self.assertEqual(draft.detected_encoding, "gb18030")
        self.assertEqual(len(draft.positions), 2)
        self.assertEqual(draft.positions[0].symbol, "sh600519")
        self.assertEqual(draft.positions[1].security_type, "ETF")

    def test_ocr_json_parse_and_diff(self) -> None:
        raw_reply = (
            '```json\n'
            '{"cash_available": "8800.50", "positions": ['
            '{"symbol": "600519", "name": "贵州茅台", "quantity": 200, "avg_cost_price": "1510.00"},'
            '{"symbol": "510300", "name": "沪深300ETF", "quantity": 1000, "avg_cost_price": "3.90"}'
            ']}\n```'
        )
        draft = parse_ocr_json_payload(raw_reply)
        self.assertEqual(draft.cash_available, Decimal("8800.50"))
        self.assertEqual(len(draft.positions), 2)

        current_ledger = PortfolioLedger(
            positions=[
                PositionRecord(
                    symbol="sh600519",
                    name="贵州茅台",
                    security_type=SecurityType.STOCK,
                    quantity=100,
                    avg_cost_price=Decimal("1500.00"),
                ),
                PositionRecord(
                    symbol="sz000001",
                    name="平安银行",
                    security_type=SecurityType.STOCK,
                    quantity=500,
                    avg_cost_price=Decimal("11.00"),
                ),
            ]
        )
        diff = build_calibration_diff(current_ledger, list(draft.positions))
        actions = {item.symbol: item.action for item in diff}
        self.assertEqual(actions["sh600519"], "UPDATE")
        self.assertEqual(actions["sh510300"], "ADD")
        self.assertEqual(actions["sz000001"], "REMOVE")

    def test_trades_ocr_parse_infers_exact_fees_and_ignores_repo_and_ipo(self) -> None:
        raw_reply = (
            '{"final_cash_balance": "54448.51", "entries": ['
            '{"trade_date": "20261113", "symbol": "", "name": "银行转存", '
            '"action": "CASH_IN", "net_amount": "50000.000"},'
            '{"trade_date": "20261116", "symbol": "714016", "name": "百龙配号", '
            '"action": "BUY", "quantity": 1000, "price": "0"},'
            '{"trade_date": "20261116", "symbol": "131800", "name": "R-003", '
            '"action": "BUY", "quantity": 520, "price": "1.28"},'
            '{"trade_date": "20261117", "symbol": "589560", "name": "科创AITF", "action": "BUY", '
            '"quantity": 6400, "price": "0.773", "net_amount": "-4952.200"},'
            '{"trade_date": "20261120", "symbol": "603296", "name": "华勤技术", "action": "BUY", '
            '"quantity": 200, "price": "58.490", "net_amount": "-11703.120"},'
            '{"trade_date": "20261127", "symbol": "603296", "name": "华勤技术", "action": "SELL", '
            '"quantity": -100, "price": "64.460", "net_amount": "6437.720"}'
            "]}"
        )
        draft = parse_trades_ocr_json_payload(raw_reply)
        self.assertEqual(draft.final_cash_balance, Decimal("54448.51"))
        self.assertEqual(draft.entries[1]["action"], "IGNORE")
        self.assertEqual(draft.entries[2]["action"], "IGNORE")
        # 6400 * 0.773 = 4947.20 -> 4952.20 - 4947.20 = 5.00
        self.assertEqual(draft.entries[3]["fee_total"], "5.00")
        # 200 * 58.49 = 11698.00 -> 11703.12 - 11698.00 = 5.12
        self.assertEqual(draft.entries[4]["fee_total"], "5.12")
        # 100 * 64.46 = 6446.00 -> 6446.00 - 6437.72 = 8.28
        self.assertEqual(draft.entries[5]["fee_total"], "8.28")

    def test_watchlist_ocr_parse(self) -> None:
        raw_reply = '{"items": [{"symbol": "603296", "name": "华勤技术"}, {"symbol": "589560", "name": "科创AIETF"}]}'
        draft = parse_watchlist_ocr_json_payload(raw_reply)
        self.assertEqual(len(draft.items), 2)
        self.assertEqual(draft.items[1]["security_type"], "ETF")


if __name__ == "__main__":
    unittest.main()
