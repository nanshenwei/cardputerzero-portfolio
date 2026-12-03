"""离线验证成交时间来源、图表归并以及旧 SQLite/JSON 账本的兼容性。"""

from contextlib import closing
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
from threading import Event, Thread
from unittest.mock import Mock
import unittest

from carputer_stock.domain.market_hours import CHINA_TZ
from carputer_stock.domain.models import ChartPeriod, ChartSnapshot, KlineBar, SparklineSnapshot, TradeRecord, TradeSide
from carputer_stock.domain.trade_markers import chart_trade_dates, group_chart_trades
from carputer_stock.infra.ledger_store import LedgerStore
from carputer_stock.infra.observability import MetricsRegistry
from carputer_stock.infra.sqlite_store import SqliteLedgerStore
from carputer_stock.service.daemon_client import deserialize_chart_snapshot
from carputer_stock.service.market_chart_service import MarketChartService
from carputer_stock.service.portfolio_service import PortfolioService


def trade(day, side, qty, price, clock=""):
    return TradeRecord(day, "sh600000", side, qty, Decimal(price), Decimal(0), False,
                       day + "T14:30:00+08:00", execution_time=clock)


def chart(period, times=()):
    bars = tuple(KlineBar(t, *(Decimal("10") for _ in range(5))) for t in times)
    return ChartSnapshot("sh600000", "示例", period, "2026-12-03", Decimal("10"), bars=bars)


class TestTradeMarkers(unittest.TestCase):
    def test_group_calendar_periods_and_preserve_fills(self):
        fills = [trade("2026-12-03", TradeSide.BUY, 100, "10"),
                 trade("2026-12-03", TradeSide.BUY, 300, "12", "10:26:15"),
                 trade("2026-12-03", TradeSide.SELL, 200, "11")]
        for period in (ChartPeriod.D1, ChartPeriod.W1, ChartPeriod.MN1):
            snapshot = chart(period, ["2026-12-03"])
            groups = group_chart_trades(snapshot, fills)
            self.assertEqual(len(groups), 2)
            self.assertEqual((groups[0].anchor, groups[0].quantity, groups[0].average_price),
                             ("2026-12-03", 400, Decimal("11.5")))
            self.assertEqual(len(groups[0].fills), 2)
            self.assertEqual(groups[1].side, TradeSide.SELL)
            payload = replace(snapshot, trade_markers=groups).to_dict()
            self.assertEqual(deserialize_chart_snapshot(payload).trade_markers, groups)
        self.assertEqual(chart_trade_dates(chart(ChartPeriod.W1, ["2026-12-04"])), ("2026-11-30", "2026-12-06"))
        self.assertEqual(chart_trade_dates(chart(ChartPeriod.MN1, ["2026-12-03"])), ("2026-12-01", "2026-12-31"))

    def test_unknown_time_is_summary_and_minute_bars_respect_sessions(self):
        clocks = ("", "09:25", "09:30:00", "09:35:00", "09:35:01", "12:00", "13:00", "14:32:03")
        fills = [trade("2026-12-03", TradeSide.BUY, 100, "10", clock) for clock in clocks]
        snapshot = chart(ChartPeriod.M5, ["2026-12-03 " + t for t in ("09:35", "09:40", "13:05")])
        groups = {group.anchor: group for group in group_chart_trades(snapshot, fills)}
        self.assertEqual(groups[""].quantity, 400)
        self.assertEqual(groups["2026-12-03 09:35"].quantity, 200)
        self.assertEqual(groups["2026-12-03 09:40"].quantity, 100)
        self.assertEqual(groups["2026-12-03 13:05"].quantity, 100)
        minutes = {group.anchor: group for group in group_chart_trades(chart(ChartPeriod.INTRADAY), fills)}
        self.assertEqual(minutes[""].quantity, 300)
        self.assertNotIn("14:30", minutes)
        self.assertEqual(minutes["09:35"].quantity, 200)

    def test_old_database_time_stays_unknown_new_timestamp_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.db"
            store = SqliteLedgerStore(path, Path(tmp) / "backup")
            def clock():
                return datetime(2026, 12, 3, 14, 30, tzinfo=CHINA_TZ)

            service = PortfolioService(store, MetricsRegistry(), clock=clock)
            self.assertTrue(service.record_trade("600000", "BUY", 100, "10").ok)
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("ALTER TABLE trades DROP COLUMN execution_time")
                conn.commit()
            backup_path = Path(tmp) / "old.db"
            with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(backup_path)) as backup:
                source.backup(backup)
            old_backup = backup_path.read_bytes()
            service = PortfolioService(store, MetricsRegistry(), clock=clock)
            self.assertTrue(service.record_trade("600000", "BUY", 50, "11", execution_time="10:26:15").ok)
            self.assertFalse(service.record_trade("600000", "BUY", 50, "11", execution_time="24:00").ok)
            persisted = store.get_chart_trades(store.load(), "sh600000", "2026-12-03", "2026-12-03")
            self.assertEqual([t.execution_time for t in persisted], ["", "10:26:15"])
            self.assertEqual(persisted[0].timestamp, persisted[1].timestamp)
            old_json = persisted[1].to_dict()
            del old_json["execution_time"]
            self.assertEqual(TradeRecord.from_dict(old_json).execution_time, "")
            restored = store.restore_db_bytes(old_backup)
            self.assertEqual([t.execution_time for t in restored.intraday_trades], [""])

    def test_invalid_dates_and_ambiguous_minute_are_isolated(self):
        snapshot = chart(ChartPeriod.M5, ["invalid", "2026-12-03 09:35"])
        fills = [trade("unknown", TradeSide.BUY, 100, "9"),
                 trade("2026-12-03", TradeSide.BUY, 50, "10", "09:35")]
        self.assertEqual(chart_trade_dates(snapshot), ("2026-12-03", "2026-12-03"))
        self.assertEqual([(m.anchor, m.quantity) for m in group_chart_trades(snapshot, fills)], [("", 50)])
        payload = snapshot.to_dict()
        for malformed in (None, [{}], [{"anchor": "09:30", "side": "BUY", "fills": [None]}]):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                deserialize_chart_snapshot(dict(payload, trade_markers=malformed))

    def test_duplicate_matching_uses_execution_times_in_both_stores(self):
        def clock():
            return datetime(2026, 12, 3, 14, 30, tzinfo=CHINA_TZ)

        with tempfile.TemporaryDirectory() as tmp:
            for store in (LedgerStore(Path(tmp) / "account.json", Path(tmp) / "json-backup"),
                          SqliteLedgerStore(Path(tmp) / "account.db", Path(tmp) / "sql-backup")):
                with self.subTest(store=type(store).__name__):
                    service = PortfolioService(store, MetricsRegistry(), clock=clock)
                    for execution_time in ("10:15:07", "10:16", ""):
                        result = service.record_trade("600000", "BUY", 100, "10", execution_time=execution_time)
                        self.assertTrue(result.ok)
                    times = ("", "10:15:07", "10:16:09", "10:18:20", "10:18:21")
                    entries = [dict(action="BUY", symbol="600000", quantity=100, price="10", execution_time=t)
                               for t in times]
                    items, count = service._annotate_duplicate_trade_entries_locked(entries)
                    self.assertEqual(count, 3)
                    self.assertEqual([item["is_duplicate"] for item in items], [False, True, True, True, False])


    def test_late_query_cannot_overwrite_new_revision(self):
        symbol = "sh600000"
        day = "2026-12-03"
        spark = SparklineSnapshot(symbol, day, Decimal("10"), (("09:30", Decimal("10")),))
        store, portfolio = Mock(), Mock()
        portfolio.get_trade_revision.return_value = 0
        store.load_latest_sparklines.return_value = {symbol: spark}
        first_read, release = Event(), Event()

        def read_trades(*args):
            if not first_read.is_set():
                first_read.set()
                if not release.wait(3):
                    raise AssertionError("旧读取未获释放")
                return []
            return [trade(day, TradeSide.BUY, 200, "10")]

        portfolio.get_chart_trades.side_effect = read_trades
        service = MarketChartService(store, [Mock()], portfolio, MetricsRegistry())
        old = Thread(target=service.get_sparklines, args=([symbol],))
        old.start()
        try:
            self.assertTrue(first_read.wait(3))
            portfolio.get_trade_revision.return_value = 1
            latest = service.get_sparklines([symbol])[symbol]
            self.assertEqual(latest.trade_markers[0].quantity, 200)
        finally:
            release.set()
            old.join(3)
        self.assertIs(service.get_cached_sparklines_nonblocking((symbol,))[symbol], latest)

    def test_bulk_read_preserves_visible_lcd_rows_under_cache_limit(self):
        symbols = tuple(f"sh{600000 + index}" for index in range(65))
        visible = symbols[:6]
        store, portfolio = Mock(), Mock()
        portfolio.get_trade_revision.return_value = 0
        portfolio.get_chart_trades.return_value = []
        store.load_latest_sparklines.side_effect = lambda requested, max_points: {
            sym: SparklineSnapshot(sym, "2026-12-03", Decimal("10"), ()) for sym in requested
        }
        service = MarketChartService(store, [Mock()], portfolio, MetricsRegistry())
        service.get_cached_sparklines_nonblocking(visible)
        service.get_sparklines(visible)
        self.assertEqual(len(service.get_sparklines(symbols)), 65)
        self.assertEqual(set(service.get_cached_sparklines_nonblocking(visible)), set(visible))
        self.assertEqual(len(service.get_cached_sparklines_nonblocking()), 60)
