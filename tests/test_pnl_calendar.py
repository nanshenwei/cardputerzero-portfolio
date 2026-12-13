"""交易日收益日历（月度/年度聚合、历史回填、双存储持久化、自动留存与 Web API）测试。

职责：验证 DailyPnlRecord 契约、时间加权复合收益率、历史日 K 倒推回填、SQLite/JSON 持久化、
      收盘与跨日自动留存，以及 /api/pnl-calendar* 读写与鉴权链路。
"""

from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import json
import sqlite3
import tempfile
import unittest

from carputer_stock.domain.market_hours import CHINA_TZ
from carputer_stock.domain.models import (
    AccountState,
    CashTransferRecord,
    ChartPeriod,
    DailyPnlRecord,
    KlineBar,
    PortfolioLedger,
    PositionRecord,
    Quote,
    TradeRecord,
    TradeSide,
)
from carputer_stock.domain.pnl_calendar import (
    build_month_calendar_report,
    build_year_calendar_report,
    compute_period_summary,
    reconstruct_daily_pnl_records,
)
from carputer_stock.domain.symbol import SecurityType
from carputer_stock.infra.chart_provider import ChartProvider, IntradaySeriesResult, KlineSeriesResult
from carputer_stock.infra.ledger_store import LedgerStore
from carputer_stock.infra.market_cache_store import SqliteMarketCacheStore
from carputer_stock.infra.observability import MetricsRegistry
from carputer_stock.infra.sqlite_store import SqliteLedgerStore
from carputer_stock.service.market_chart_service import MarketChartService
from carputer_stock.service.portfolio_service import PortfolioService
from carputer_stock.web.server import WebApiRouter


class _FakeDailyKlineProvider(ChartProvider):
    """仅提供固定日 K 线序列的轻量测试图表适配器。"""

    def __init__(self, bars_by_symbol: dict[str, tuple[KlineBar, ...]]) -> None:
        self._bars = bars_by_symbol

    @property
    def provider_name(self) -> str:
        return "fake-kline"

    def fetch_intraday(self, symbol: str) -> IntradaySeriesResult:
        return IntradaySeriesResult(
            symbol=symbol,
            trading_date="2026-03-04",
            prev_close=Decimal("50.00"),
            points=(),
            source=self.provider_name,
        )

    def fetch_kline(self, symbol: str, period: ChartPeriod, count: int) -> KlineSeriesResult:
        _ = (period, count)
        return KlineSeriesResult(
            symbol=symbol,
            period=ChartPeriod.D1,
            bars=self._bars.get(symbol, ()),
            source=self.provider_name,
        )


class TestPnlCalendarDomain(unittest.TestCase):
    """验证每日盈亏聚合、复合收益率与历史倒推回填纯领域逻辑。"""

    def test_period_summary_compounded_return_and_extremes(self) -> None:
        records = [
            DailyPnlRecord(
                trading_date="2026-03-02",
                daily_pnl=Decimal("1000.00"),
                daily_pnl_rate=Decimal("0.010000"),
            ),
            DailyPnlRecord(
                trading_date="2026-03-03",
                daily_pnl=Decimal("-505.00"),
                daily_pnl_rate=Decimal("-0.005000"),
            ),
            DailyPnlRecord(
                trading_date="2026-03-04",
                daily_pnl=Decimal("0.00"),
                daily_pnl_rate=Decimal("0.000000"),
            ),
        ]
        summary = compute_period_summary(records)
        self.assertEqual(summary.total_pnl, Decimal("495.00"))
        # (1 + 0.01) * (1 - 0.005) - 1 = 0.004950
        self.assertEqual(summary.return_rate, Decimal("0.004950"))
        self.assertEqual(summary.trading_days, 3)
        self.assertEqual(summary.profit_days, 1)
        self.assertEqual(summary.loss_days, 1)
        self.assertEqual(summary.flat_days, 1)
        self.assertEqual(summary.win_rate, Decimal("0.333333"))
        self.assertEqual(summary.avg_daily_pnl, Decimal("165.00"))
        self.assertIsNotNone(summary.max_profit_day)
        self.assertEqual(summary.max_profit_day.trading_date, "2026-03-02")
        self.assertIsNotNone(summary.max_loss_day)
        self.assertEqual(summary.max_loss_day.trading_date, "2026-03-03")

    def test_month_and_year_reports_structure(self) -> None:
        records = [
            DailyPnlRecord("2026-01-05", Decimal("300.00"), Decimal("0.003000")),
            DailyPnlRecord("2026-03-02", Decimal("-120.00"), Decimal("-0.001200")),
            DailyPnlRecord("2026-03-03", Decimal("420.00"), Decimal("0.004200")),
        ]
        month_report = build_month_calendar_report(
            year=2026,
            month=3,
            records=records,
            today_date="2026-03-04",
            available_years=[2026],
        )
        self.assertEqual(month_report["view"], "month")
        self.assertEqual(len(month_report["days"]), 2)
        self.assertEqual(month_report["summary"]["total_pnl"], "300.00")

        year_report = build_year_calendar_report(
            year=2026,
            records=records,
            today_date="2026-03-04",
            available_years=[2026],
        )
        self.assertEqual(year_report["view"], "year")
        self.assertEqual(len(year_report["months"]), 12)
        self.assertEqual(year_report["summary"]["total_pnl"], "600.00")
        self.assertEqual(year_report["months"][0]["summary"]["total_pnl"], "300.00")
        self.assertEqual(year_report["months"][2]["summary"]["total_pnl"], "300.00")
        self.assertEqual(year_report["months"][1]["summary"]["trading_days"], 0)

    def test_backward_reconstruction_matches_exact_daily_pnl(self) -> None:
        # 2026-03-02: 转入 100000，买入 1000 股 @ 50，费 10，收盘 52 -> 盈 +1990 (+1.99%)
        # 2026-03-03: 持有 1000 股，收盘 51 -> 盈 -1000 (-0.980488%)
        # 2026-03-04(当日): 卖出 500 股 @ 54，费 20 -> 当前剩余 500 股，现金 76970
        ledger = PortfolioLedger(
            trading_date="2026-03-04",
            account=AccountState(cash_available=Decimal("76970.00")),
            positions=[
                PositionRecord(
                    symbol="sh600519",
                    name="贵州茅台",
                    security_type=SecurityType.STOCK,
                    quantity=500,
                    avg_cost_price=Decimal("50.0100"),
                )
            ],
        )
        trades = [
            TradeRecord(
                trade_date="2026-03-02",
                symbol="sh600519",
                side=TradeSide.BUY,
                quantity=1000,
                price=Decimal("50.00"),
                fee_total=Decimal("10.00"),
                fee_is_estimated=False,
                timestamp="2026-03-02T10:00:00+08:00",
            ),
            TradeRecord(
                trade_date="2026-03-04",
                symbol="sh600519",
                side=TradeSide.SELL,
                quantity=500,
                price=Decimal("54.00"),
                fee_total=Decimal("20.00"),
                fee_is_estimated=False,
                timestamp="2026-03-04T10:30:00+08:00",
            ),
        ]
        transfers = [
            CashTransferRecord(
                transfer_date="2026-03-02",
                direction="CASH_IN",
                amount=Decimal("100000.00"),
                timestamp="2026-03-02T09:20:00+08:00",
            )
        ]
        bars = {
            "sh600519": (
                KlineBar("2026-03-02", Decimal("50"), Decimal("53"), Decimal("49"), Decimal("52"), Decimal("1000")),
                KlineBar("2026-03-03", Decimal("52"), Decimal("52"), Decimal("50"), Decimal("51"), Decimal("1000")),
                KlineBar("2026-03-04", Decimal("51"), Decimal("55"), Decimal("51"), Decimal("55"), Decimal("1000")),
            )
        }

        records, skipped, warnings = reconstruct_daily_pnl_records(
            current_ledger=ledger,
            all_trades=trades,
            all_transfers=transfers,
            kline_bars_by_symbol=bars,
            exclude_date="2026-03-04",
            updated_at="2026-03-04T15:05:00+08:00",
        )
        self.assertEqual(skipped, 0)
        self.assertEqual(warnings, [])
        self.assertEqual(len(records), 2)

        day1, day2 = records
        self.assertEqual(day1.trading_date, "2026-03-02")
        self.assertEqual(day1.daily_pnl, Decimal("1990.00"))
        self.assertEqual(day1.daily_pnl_rate, Decimal("0.019900"))
        self.assertEqual(day1.total_asset, Decimal("101990.00"))
        self.assertEqual(day1.source, "backfill")

        self.assertEqual(day2.trading_date, "2026-03-03")
        self.assertEqual(day2.daily_pnl, Decimal("-1000.00"))
        self.assertEqual(day2.daily_pnl_rate, Decimal("-0.009805"))
        self.assertEqual(day2.prev_close_total_asset, Decimal("101990.00"))
        self.assertEqual(day2.total_asset, Decimal("100990.00"))

        # 手动记录不被回填覆盖
        manual_existing = {
            "2026-03-03": DailyPnlRecord(
                trading_date="2026-03-03",
                daily_pnl=Decimal("-999.00"),
                daily_pnl_rate=Decimal("-0.009800"),
                source="manual",
            )
        }
        records2, skipped2, _ = reconstruct_daily_pnl_records(
            current_ledger=ledger,
            all_trades=trades,
            all_transfers=transfers,
            kline_bars_by_symbol=bars,
            exclude_date="2026-03-04",
            updated_at="2026-03-04T15:05:00+08:00",
            existing_records=manual_existing,
            overwrite_existing=True,
        )
        self.assertEqual(skipped2, 1)
        self.assertEqual([r.trading_date for r in records2], ["2026-03-02"])


class TestPnlCalendarStoreAndWebApi(unittest.TestCase):
    """验证 SQLite/JSON 双存储、自动留存与 Web API 端到端链路。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._metrics = MetricsRegistry()
        self._now = datetime(2026, 3, 2, 14, 0, tzinfo=CHINA_TZ)
        self._store = SqliteLedgerStore(
            db_path=self._root / "ledger.db",
            backup_dir=self._root / "backups",
            metrics=self._metrics,
        )
        self._service = PortfolioService(
            store=self._store,
            metrics=self._metrics,
            clock=lambda: self._now,
        )
        cache_store = SqliteMarketCacheStore(self._root / "market_cache.db")
        provider = _FakeDailyKlineProvider(
            {
                "sh600519": (
                    KlineBar("2026-03-02", Decimal("50"), Decimal("53"), Decimal("49"), Decimal("52"), Decimal("100")),
                    KlineBar("2026-03-03", Decimal("52"), Decimal("52"), Decimal("50"), Decimal("51"), Decimal("100")),
                    KlineBar("2026-03-04", Decimal("51"), Decimal("55"), Decimal("51"), Decimal("55"), Decimal("100")),
                )
            }
        )
        self._chart_service = MarketChartService(
            cache_store=cache_store,
            providers=[provider],
            portfolio_service=self._service,
            metrics=self._metrics,
            clock=lambda: self._now,
        )
        self._router = WebApiRouter(
            portfolio_service=self._service,
            metrics=self._metrics,
            write_pin="1357",
            chart_service=self._chart_service,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _call_json(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
        pin: str | None = None,
    ) -> tuple[int, dict[str, object]]:
        headers: dict[str, str] = {}
        body = b""
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if pin is not None:
            headers["X-Write-Pin"] = pin
        resp = self._router.dispatch(method, path, headers, body)
        return int(resp.status), json.loads(resp.body.decode("utf-8"))

    def test_auto_record_rollover_live_overlay_manual_edit_and_backup(self) -> None:
        # 1. 静态资源与页面入口
        home_resp = self._router.dispatch("GET", "/", {})
        self.assertEqual(int(home_resp.status), 200)
        self.assertIn('id="ws-calendar"', home_resp.body.decode("utf-8"))
        js_resp = self._router.dispatch("GET", "/assets/calendar.js", {})
        self.assertEqual(int(js_resp.status), 200)

        # 2. 2026-03-02 盘中转入 + 买入，收到实时行情后月度日历叠层展示今日实时盈亏
        self.assertEqual(
            self._call_json("POST", "/api/cash-transfer", {"amount": "100000"}, pin="1357")[0],
            200,
        )
        self.assertEqual(
            self._call_json(
                "POST",
                "/api/trades",
                {"symbol": "600519", "side": "BUY", "price": "50", "quantity": 1000, "fee_override": "10"},
                pin="1357",
            )[0],
            200,
        )
        self._service.update_quotes(
            {
                "sh600519": Quote(
                    symbol="sh600519",
                    name="贵州茅台",
                    last_price=Decimal("52.00"),
                    prev_close=Decimal("50.00"),
                )
            },
            source_name="tencent",
        )
        status, month_live = self._call_json("GET", "/api/pnl-calendar?view=month&year=2026&month=3")
        self.assertEqual(status, 200)
        self.assertEqual(len(month_live["days"]), 1)
        self.assertEqual(month_live["days"][0]["trading_date"], "2026-03-02")
        self.assertEqual(month_live["days"][0]["daily_pnl"], "1990.00")
        self.assertEqual(month_live["days"][0]["source"], "live")

        # 3. 盘后 15:05 行情触发自动留存（且相同数据二次到达不重复写库）
        self._now = datetime(2026, 3, 2, 15, 5, tzinfo=CHINA_TZ)
        writes_before = self._metrics.snapshot().counters.get("ledger_write_ok", 0)
        self._service.update_quotes(
            {
                "sh600519": Quote(
                    symbol="sh600519",
                    name="贵州茅台",
                    last_price=Decimal("52.00"),
                    prev_close=Decimal("50.00"),
                )
            },
            source_name="tencent",
        )
        writes_after_first = self._metrics.snapshot().counters.get("ledger_write_ok", 0)
        self.assertEqual(writes_after_first, writes_before + 1)

        self._service.update_quotes(
            {
                "sh600519": Quote(
                    symbol="sh600519",
                    name="贵州茅台",
                    last_price=Decimal("52.00"),
                    prev_close=Decimal("50.00"),
                )
            },
            source_name="tencent",
        )
        self.assertEqual(self._metrics.snapshot().counters.get("ledger_write_ok", 0), writes_after_first)

        # 4. 跨交易日至 2026-03-03，历史记录保留且新日按新行情计算
        self._now = datetime(2026, 3, 3, 10, 0, tzinfo=CHINA_TZ)
        self._service.update_quotes(
            {
                "sh600519": Quote(
                    symbol="sh600519",
                    name="贵州茅台",
                    last_price=Decimal("51.00"),
                    prev_close=Decimal("52.00"),
                )
            },
            source_name="tencent",
        )
        status, year_data = self._call_json("GET", "/api/pnl-calendar?view=year&year=2026")
        self.assertEqual(status, 200)
        self.assertEqual(year_data["view"], "year")
        march = year_data["months"][2]
        self.assertEqual(len(march["days"]), 2)
        self.assertEqual(march["days"][0]["trading_date"], "2026-03-02")
        self.assertEqual(march["days"][0]["source"], "auto")
        self.assertEqual(march["days"][1]["trading_date"], "2026-03-03")
        self.assertEqual(march["days"][1]["daily_pnl"], "-1000.00")
        self.assertEqual(march["days"][1]["source"], "live")
        self.assertEqual(year_data["summary"]["total_pnl"], "990.00")

        # 5. PIN 保护校验 + 手动补录与删除
        denied_status, _ = self._call_json(
            "POST",
            "/api/pnl-calendar/record",
            {"trading_date": "2026-02-27", "daily_pnl": "880.00", "daily_pnl_rate": "0.0088"},
            pin="0000",
        )
        self.assertEqual(denied_status, 401)

        ok_status, rec_res = self._call_json(
            "POST",
            "/api/pnl-calendar/record",
            {
                "trading_date": "2026-02-27",
                "daily_pnl": "880.00",
                "prev_close_total_asset": "100000.00",
                "note": "对账补录",
            },
            pin="1357",
        )
        self.assertEqual(ok_status, 200)
        self.assertEqual(rec_res["record"]["daily_pnl_rate"], "0.008800")
        self.assertEqual(rec_res["record"]["source"], "manual")

        # JSON 导出与恢复完整保留 daily_pnl_records
        exported_json = self._service.export_ledger_json()
        parsed_export = json.loads(exported_json)
        self.assertGreaterEqual(len(parsed_export["daily_pnl_records"]), 2)

        del_status, del_res = self._call_json(
            "POST",
            "/api/pnl-calendar/delete",
            {"trading_date": "2026-02-27"},
            pin="1357",
        )
        self.assertEqual(del_status, 200)
        self.assertTrue(del_res["deleted"])

    def test_backfill_api_reconstructs_historical_days(self) -> None:
        self._now = datetime(2026, 3, 4, 14, 0, tzinfo=CHINA_TZ)
        batch_payload = {
            "reset_ledger": True,
            "entries": [
                {"action": "CASH_IN", "trade_date": "2026-03-02", "amount": "100000"},
                {
                    "action": "BUY",
                    "trade_date": "2026-03-02",
                    "symbol": "600519",
                    "quantity": 1000,
                    "price": "50",
                    "fee_total": "10",
                },
                {
                    "action": "SELL",
                    "trade_date": "2026-03-04",
                    "symbol": "600519",
                    "quantity": 500,
                    "price": "54",
                    "fee_total": "20",
                },
            ],
        }
        status, _ = self._call_json("POST", "/api/trades/batch", batch_payload, pin="1357")
        self.assertEqual(status, 200)

        bf_status, bf_res = self._call_json("POST", "/api/pnl-calendar/backfill", {}, pin="1357")
        self.assertEqual(bf_status, 200)
        self.assertEqual(bf_res["filled_count"], 2)

        cal_status, cal_res = self._call_json("GET", "/api/pnl-calendar?view=month&year=2026&month=3")
        self.assertEqual(cal_status, 200)
        by_date = {row["trading_date"]: row for row in cal_res["days"]}
        self.assertEqual(by_date["2026-03-02"]["daily_pnl"], "1990.00")
        self.assertEqual(by_date["2026-03-03"]["daily_pnl"], "-1000.00")

    def test_json_store_and_legacy_sqlite_compat(self) -> None:
        # 1. JSON 存储后端增删查一致
        json_store = LedgerStore(self._root / "json_ledger.json", self._root / "json_backups")
        ledger = PortfolioLedger(trading_date="2026-03-04")
        rec = DailyPnlRecord("2026-03-03", Decimal("250.50"), Decimal("0.002505"), source="manual")
        json_store.upsert_daily_pnl_record(ledger, rec)
        reloaded = json_store.load()
        self.assertEqual(len(reloaded.daily_pnl_records), 1)
        self.assertEqual(json_store.get_daily_pnl_years(reloaded), [2026])
        self.assertTrue(json_store.delete_daily_pnl_record(reloaded, "2026-03-03"))
        self.assertEqual(json_store.query_daily_pnl_records(reloaded), [])

        # 2. 不含 daily_pnl_records 表的旧版 SQLite 备份仍能通过校验并加载
        legacy_db = self._root / "legacy.db"
        with closing(sqlite3.connect(str(legacy_db))) as conn:
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute(
                "CREATE TABLE trades (id INTEGER PRIMARY KEY AUTOINCREMENT, trade_date TEXT NOT NULL, "
                "symbol TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', side TEXT NOT NULL, quantity INTEGER NOT NULL, "
                "price TEXT NOT NULL, fee_total TEXT NOT NULL, fee_is_estimated INTEGER NOT NULL DEFAULT 1, "
                "timestamp TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE cash_transfers (id INTEGER PRIMARY KEY AUTOINCREMENT, transfer_date TEXT NOT NULL, "
                "direction TEXT NOT NULL, amount TEXT NOT NULL, timestamp TEXT NOT NULL, note TEXT NOT NULL DEFAULT '')"
            )
            conn.execute(
                "INSERT INTO meta(key, value) VALUES('ledger_state_json', ?)",
                (json.dumps(PortfolioLedger().to_hot_state_dict()),),
            )
            conn.commit()

        legacy_store = SqliteLedgerStore(legacy_db, self._root / "legacy_bak")
        loaded = legacy_store.load()
        self.assertEqual(legacy_store.query_daily_pnl_records(loaded), [])


if __name__ == "__main__":
    unittest.main()
