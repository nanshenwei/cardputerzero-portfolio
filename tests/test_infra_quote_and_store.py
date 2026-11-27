"""基础设施层单元测试：行情报文防御解析、原子写盘与备份回滚、券商表导入与 OCR Diff。

职责：验证 quote_provider.py、ledger_store.py、broker_import.py 与 ocr_provider.py。
"""

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from carputer_stock.domain.models import AccountState, PortfolioLedger, PositionRecord
from carputer_stock.domain.symbol import SecurityType
from carputer_stock.infra.broker_import import parse_broker_holdings_table
from carputer_stock.infra.ledger_store import LedgerStore
from carputer_stock.infra.observability import MetricsRegistry
from carputer_stock.infra.ocr_provider import build_calibration_diff, parse_ocr_json_payload
from carputer_stock.infra.quote_provider import SinaQuoteProvider, TencentQuoteProvider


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


if __name__ == "__main__":
    unittest.main()
