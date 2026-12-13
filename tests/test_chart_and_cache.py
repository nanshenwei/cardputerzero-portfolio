"""Phase 5.1 估值字段解析、技术指标、图表源适配器与独立行情缓存库单元测试。

职责：离线验证腾讯估值解析、分时/K 线主备源解析、均线与实时末根融合及 market_cache.db 读写裁剪。
边界：零外部网络访问，全部数据库测试使用临时目录隔离。
"""

from datetime import datetime
from decimal import Decimal
from http import HTTPStatus
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from carputer_stock.domain.calculator import compute_portfolio_snapshot
from carputer_stock.domain.indicators import (
    compute_kline_moving_averages,
    compute_sma,
    compute_symmetric_price_bounds,
    is_regular_intraday_hhmm,
    merge_live_quote_into_intraday,
    merge_live_quote_into_kline_bars,
    minute_hhmm_to_slot,
)
from carputer_stock.domain.market_hours import CHINA_TZ
from carputer_stock.domain.models import (
    ChartPeriod,
    IntradayPoint,
    KlineBar,
    PortfolioLedger,
    PositionRecord,
    Quote,
    RuntimeSettings,
    SyncHealthState,
    WatchlistGroup,
    WatchlistItem,
)
from carputer_stock.domain.symbol import SecurityType
from carputer_stock.infra.chart_provider import (
    ChartProvider,
    EastMoneyChartProvider,
    IntradaySeriesResult,
    KlineSeriesResult,
    TencentChartProvider,
)
from carputer_stock.infra.market_cache_store import SqliteMarketCacheStore
from carputer_stock.infra.observability import MetricsRegistry
from carputer_stock.infra.quote_provider import TencentQuoteProvider
from carputer_stock.infra.sqlite_store import SqliteLedgerStore
from carputer_stock.service.daemon_client import (
    deserialize_chart_snapshot,
    deserialize_snapshot,
    deserialize_sparklines,
)
from carputer_stock.service.market_chart_service import MarketChartService
from carputer_stock.service.portfolio_service import PortfolioService
from carputer_stock.web.server import WebApiRouter, serialize_snapshot


class TestValuationParsingAndSnapshot(unittest.TestCase):
    """验证腾讯实时行情估值字段（PE动/静/TTM、PB、市值、换手）解析与快照透传。"""

    def test_tencent_parses_stock_negative_pe_and_strips_etf_pb(self) -> None:
        stock_parts = [""] * 60
        stock_parts[1] = "贵州茅台"
        stock_parts[3] = "1481.78"
        stock_parts[4] = "1481.06"
        stock_parts[5] = "1470.58"
        stock_parts[30] = "20261202150000"
        stock_parts[33] = "1494.74"
        stock_parts[34] = "1462.00"
        stock_parts[36] = "39828"
        stock_parts[37] = "589756"
        stock_parts[38] = "0.32"
        stock_parts[39] = "22.55"
        stock_parts[43] = "2.21"
        stock_parts[44] = "18523.46"
        stock_parts[45] = "18523.46"
        stock_parts[46] = "6.83"
        stock_parts[47] = "1629.17"
        stock_parts[48] = "1332.95"
        stock_parts[52] = "21.55"
        stock_parts[53] = "22.50"
        stock_parts[57] = "589755.6354"

        loss_parts = list(stock_parts)
        loss_parts[1] = "诺思兰德"
        loss_parts[3] = "8.17"
        loss_parts[4] = "8.17"
        loss_parts[39] = "-35.67"
        loss_parts[46] = "9.68"
        loss_parts[47] = "-1"
        loss_parts[48] = "-1"
        loss_parts[52] = "-36.61"
        loss_parts[53] = "-41.71"

        etf_parts = list(stock_parts)
        etf_parts[1] = "沪深300ETF"
        etf_parts[3] = "4.151"
        etf_parts[4] = "4.159"
        etf_parts[38] = "1.86"
        etf_parts[39] = ""
        etf_parts[46] = "0.00"
        etf_parts[52] = ""
        etf_parts[53] = ""

        raw_text = (
            f'v_sh600519="{"~".join(stock_parts)}";\n'
            f'v_bj430047="{"~".join(loss_parts)}";\n'
            f'v_sh510300="{"~".join(etf_parts)}";\n'
        )
        quotes = TencentQuoteProvider().parse_response_bytes(raw_text.encode("gbk"))

        moutai = quotes["sh600519"]
        self.assertEqual(moutai.pe_dynamic, Decimal("21.55"))
        self.assertEqual(moutai.pe_static, Decimal("22.50"))
        self.assertEqual(moutai.pe_ttm, Decimal("22.55"))
        self.assertEqual(moutai.pb, Decimal("6.83"))
        self.assertEqual(moutai.total_market_cap, Decimal("18523.46"))
        self.assertEqual(moutai.turnover_rate, Decimal("0.32"))
        self.assertEqual(moutai.amplitude, Decimal("2.21"))
        self.assertEqual(moutai.volume_lots, 39828)
        self.assertEqual(moutai.amount_wan, Decimal("589755.6354"))
        self.assertEqual(moutai.limit_up_price, Decimal("1629.17"))

        loss_stock = quotes["bj430047"]
        self.assertEqual(loss_stock.pe_dynamic, Decimal("-36.61"))
        self.assertEqual(loss_stock.pe_static, Decimal("-41.71"))
        self.assertEqual(loss_stock.pe_ttm, Decimal("-35.67"))
        self.assertEqual(loss_stock.pb, Decimal("9.68"))
        self.assertIsNone(loss_stock.limit_up_price)
        self.assertIsNone(loss_stock.limit_down_price)

        etf = quotes["sh510300"]
        self.assertIsNone(etf.pe_dynamic)
        self.assertIsNone(etf.pe_static)
        self.assertIsNone(etf.pe_ttm)
        self.assertIsNone(etf.pb)
        self.assertEqual(etf.turnover_rate, Decimal("1.86"))

        ledger = PortfolioLedger(
            positions=[
                PositionRecord("sh600519", "贵州茅台", SecurityType.STOCK, 100, Decimal("1400")),
                PositionRecord("sh510300", "沪深300ETF", SecurityType.ETF, 1000, Decimal("4.0")),
            ],
            watchlist_groups=[
                WatchlistGroup(
                    group_id="default",
                    name="默认自选",
                    items=[WatchlistItem("sh600519", "贵州茅台", SecurityType.STOCK)],
                )
            ],
        )
        snap = compute_portfolio_snapshot(ledger, quotes, datetime(2026, 12, 2, 14, 0, tzinfo=CHINA_TZ))
        pos_map = {item.symbol: item for item in snap.positions}
        self.assertEqual(pos_map["sh600519"].pe_dynamic, Decimal("21.55"))
        self.assertEqual(pos_map["sh600519"].pb, Decimal("6.83"))
        self.assertIsNone(pos_map["sh510300"].pe_dynamic)
        self.assertIsNone(pos_map["sh510300"].pb)
        self.assertEqual(snap.watchlist_groups[0].items[0].pe_static, Decimal("22.50"))

    def test_runtime_settings_backward_compatible_and_validates_ui_style(self) -> None:
        legacy = RuntimeSettings.from_dict({"trading_poll_seconds": 5, "idle_poll_seconds": 60})
        self.assertEqual(legacy.ui_style, "terminal")
        self.assertEqual(legacy.chart_default_period, "intraday")
        self.assertTrue(legacy.chart_show_ma)
        self.assertTrue(legacy.chart_show_cost_line)

        pixel_cfg = RuntimeSettings.from_dict(
            {
                "ui_style": "pixel",
                "chart_default_period": "1D",
                "chart_show_ma": False,
                "chart_show_cost_line": False,
            }
        )
        self.assertEqual(pixel_cfg.ui_style, "pixel")
        self.assertEqual(pixel_cfg.chart_default_period, "1D")
        self.assertFalse(pixel_cfg.chart_show_ma)
        self.assertFalse(pixel_cfg.chart_show_cost_line)

        with self.assertRaises(ValueError):
            RuntimeSettings.from_dict({"ui_style": "neon"})


class TestDomainIndicators(unittest.TestCase):
    """验证分时槽位映射、SMA 均线、对称价格边界与实时 Quote 融合。"""

    def test_intraday_slot_mapping_and_session_filter(self) -> None:
        self.assertEqual(minute_hhmm_to_slot("09:30"), 0)
        self.assertEqual(minute_hhmm_to_slot("10:30"), 60)
        self.assertEqual(minute_hhmm_to_slot("11:30"), 120)
        self.assertEqual(minute_hhmm_to_slot("13:00"), 120)
        self.assertEqual(minute_hhmm_to_slot("15:00"), 240)
        self.assertFalse(is_regular_intraday_hhmm("09:25"))
        self.assertFalse(is_regular_intraday_hhmm("12:00"))
        self.assertFalse(is_regular_intraday_hhmm("15:05"))
        self.assertFalse(is_regular_intraday_hhmm("15:30"))

    def test_sma_and_symmetric_bounds(self) -> None:
        vals = [Decimal("10"), Decimal("12"), Decimal("14"), Decimal("16"), Decimal("18")]
        ma3 = compute_sma(vals, 3)
        self.assertEqual(ma3, (None, None, Decimal("12.0000"), Decimal("14.0000"), Decimal("16.0000")))

        bars = [
            KlineBar(
                f"2026-11-{day:02d}",
                Decimal("10"),
                Decimal("11"),
                Decimal("9"),
                Decimal(str(day)),
                Decimal("100"),
            )
            for day in range(1, 22)
        ]
        ma5, ma10, ma20 = compute_kline_moving_averages(bars)
        self.assertIsNone(ma5[3])
        self.assertEqual(ma5[4], Decimal("3.0000"))
        self.assertIsNone(ma10[8])
        self.assertEqual(ma20[19], Decimal("10.5000"))

        lo, hi = compute_symmetric_price_bounds([Decimal("100"), Decimal("105")], Decimal("100"))
        self.assertEqual(lo, Decimal("95"))
        self.assertEqual(hi, Decimal("105"))

    def test_merge_live_quote_into_kline_and_intraday(self) -> None:
        hist = [
            KlineBar("2026-12-01", Decimal("100"), Decimal("102"), Decimal("99"), Decimal("101"), Decimal("500")),
        ]
        live_quote = Quote(
            symbol="sh600519",
            name="贵州茅台",
            last_price=Decimal("104"),
            prev_close=Decimal("101"),
            open_price=Decimal("101.5"),
            high_price=Decimal("105"),
            low_price=Decimal("100.5"),
            volume_lots=800,
        )
        appended = merge_live_quote_into_kline_bars(hist, ChartPeriod.D1, live_quote, "2026-12-02")
        self.assertEqual(len(appended), 2)
        self.assertEqual(appended[-1].bar_time, "2026-12-02")
        self.assertEqual(appended[-1].close_price, Decimal("104"))

        updated_same_day = merge_live_quote_into_kline_bars(appended, ChartPeriod.D1, live_quote, "2026-12-02")
        self.assertEqual(len(updated_same_day), 2)

        updated_week = merge_live_quote_into_kline_bars(hist, ChartPeriod.W1, live_quote, "2026-12-02")
        self.assertEqual(len(updated_week), 1)
        self.assertEqual(updated_week[0].open_price, Decimal("100"))
        self.assertEqual(updated_week[0].high_price, Decimal("105"))
        self.assertEqual(updated_week[0].close_price, Decimal("104"))

        pts = [IntradayPoint("09:30", Decimal("101.5"), Decimal("101.5"), Decimal("10"), Decimal("10"))]
        merged_pts = merge_live_quote_into_intraday(
            pts,
            live_quote,
            datetime(2026, 12, 2, 9, 31, tzinfo=CHINA_TZ),
            "2026-12-02",
        )
        self.assertEqual(len(merged_pts), 2)
        self.assertEqual(merged_pts[-1].minute_hhmm, "09:31")
        self.assertEqual(merged_pts[-1].price, Decimal("104"))


class TestChartProvidersAndMarketCache(unittest.TestCase):
    """验证腾讯/东财图表解析与独立 market_cache.db 增量读写、裁剪和自愈。"""

    def test_tencent_intraday_recognizes_share_volume(self) -> None:
        symbol = "sh688629"
        payload = {
            "data": {
                symbol: {
                    "data": {
                        "date": "20261204",
                        "data": [
                            "0930 150.00 300 45000.00",
                            "0931 156.00 900 138600.00",
                            "0932 155.00 1000",
                        ],
                    },
                },
            },
        }
        result = TencentChartProvider().parse_intraday_payload(symbol, payload)
        self.assertEqual(
            [point.avg_price for point in result.points],
            [Decimal("150.0000"), Decimal("154.0000"), Decimal("155.00")],
        )
        self.assertEqual(result.points[1].volume, Decimal("600"))
        self.assertEqual(result.points[1].cum_volume, Decimal("900"))

    def test_tencent_chart_parsers_ochl_and_post_close_filter(self) -> None:
        provider = TencentChartProvider()
        minute_payload: dict[str, object] = {
            "data": {
                "sh600519": {
                    "data": {
                        "date": "20261202",
                        "data": [
                            "0925 1470.00 100 14700000.00",
                            "0930 1470.58 333 48970314.00",
                            "0931 1472.00 533 78410314.00",
                            "1500 1481.78 1000 147600000.00",
                            "1530 1481.78 1010 149081780.00",
                        ],
                    },
                    "qt": {"sh600519": ["1", "贵州茅台", "600519", "1481.78", "1481.06"]},
                }
            }
        }
        intraday = provider.parse_intraday_payload("sh600519", minute_payload)
        self.assertEqual(intraday.trading_date, "2026-12-02")
        self.assertEqual(intraday.prev_close, Decimal("1481.06"))
        self.assertEqual([pt.minute_hhmm for pt in intraday.points], ["09:30", "09:31", "15:00"])
        self.assertEqual(intraday.points[0].avg_price, Decimal("1470.5800"))
        self.assertEqual(intraday.points[1].volume, Decimal("200"))

        kline_payload: dict[str, object] = {
            "data": {
                "sh600519": {
                    # 腾讯顺序为 OCHL: [date, open, close, high, low, volume]
                    "qfqday": [
                        ["2026-12-01", "1464.33", "1481.06", "1486.43", "1450.10", "38560"],
                    ]
                }
            }
        }
        kline = provider.parse_kline_payload("sh600519", ChartPeriod.D1, kline_payload)
        self.assertEqual(len(kline.bars), 1)
        bar = kline.bars[0]
        self.assertEqual(bar.open_price, Decimal("1464.33"))
        self.assertEqual(bar.close_price, Decimal("1481.06"))
        self.assertEqual(bar.high_price, Decimal("1486.43"))
        self.assertEqual(bar.low_price, Decimal("1450.10"))

        mkline_payload: dict[str, object] = {
            "data": {
                "sh600519": {
                    "m5": [["202612021455", "1486.08", "1487.12", "1488.85", "1485.32", "933.00", {}, "0.75"]]
                }
            }
        }
        mkline = provider.parse_kline_payload("sh600519", ChartPeriod.M5, mkline_payload)
        self.assertEqual(mkline.bars[0].bar_time, "2026-12-02 14:55")

    def test_eastmoney_chart_parsers_filter_auction_and_map_ochl(self) -> None:
        provider = EastMoneyChartProvider()
        trends_payload: dict[str, object] = {
            "data": {
                "preClose": 1481.06,
                "trends": [
                    "2026-12-02 09:15,1481.06,1481.06,1481.06,1481.06,0,0.00,1481.060",
                    "2026-12-02 09:30,1470.58,1471.00,1472.00,1470.00,333,48970314.00,1470.800",
                ],
            }
        }
        intraday = provider.parse_intraday_payload("sh600519", trends_payload)
        self.assertEqual(intraday.trading_date, "2026-12-02")
        self.assertEqual(len(intraday.points), 1)
        self.assertEqual(intraday.points[0].price, Decimal("1471.00"))
        self.assertEqual(intraday.points[0].avg_price, Decimal("1470.800"))

        kline_payload: dict[str, object] = {
            "data": {
                "klines": [
                    "2026-12-02,1470.58,1481.78,1494.74,1462.00,39828,5897556354.00,2.21",
                ]
            }
        }
        kline = provider.parse_kline_payload("sh600519", ChartPeriod.D1, kline_payload)
        self.assertEqual(kline.bars[0].high_price, Decimal("1494.74"))
        self.assertEqual(kline.bars[0].low_price, Decimal("1462.00"))
        self.assertEqual(kline.bars[0].close_price, Decimal("1481.78"))

    def test_market_cache_store_upsert_prune_ex_rights_and_self_heal(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "market_cache.db"
            store = SqliteMarketCacheStore(db_path)

            bars = [
                KlineBar(
                    bar_time=f"2026-10-{day:02d}",
                    open_price=Decimal("100"),
                    high_price=Decimal("105"),
                    low_price=Decimal("98"),
                    close_price=Decimal("102"),
                    volume=Decimal("1000"),
                )
                for day in range(1, 26)
            ]
            store.save_kline_bars("sh600519", ChartPeriod.D1, bars, "tencent", 1000.0, True, "2026-10-25", max_keep=20)
            loaded_bars, meta = store.load_kline_bars("sh600519", ChartPeriod.D1, limit=50)
            self.assertEqual(len(loaded_bars), 20)
            self.assertEqual(loaded_bars[0].bar_time, "2026-10-06")
            self.assertIsNotNone(meta)
            assert meta is not None
            self.assertEqual(meta.last_bar_time, "2026-10-25")

            # 检测前复权除权价格跳变（偏差 > 1%）
            adjusted = [
                KlineBar(
                    "2026-10-20",
                    Decimal("90"),
                    Decimal("94"),
                    Decimal("88"),
                    Decimal("91"),
                    Decimal("1000"),
                )
            ]
            self.assertTrue(store.has_ex_rights_price_jump("sh600519", ChartPeriod.D1, adjusted))

            # 分时按最近 max_days 裁剪
            for day_idx in range(1, 5):
                day_str = f"2026-12-0{day_idx}"
                pts = [
                    IntradayPoint("09:30", Decimal("100"), Decimal("100"), Decimal("10"), Decimal("10")),
                    IntradayPoint("15:00", Decimal("102"), Decimal("101"), Decimal("20"), Decimal("30")),
                ]
                store.save_intraday_series(
                    "sh600519", day_str, Decimal("100"), pts, "tencent", 2000.0 + day_idx, is_final=True, max_days=2
                )

            latest_pts, latest_meta = store.load_intraday_series("sh600519")
            self.assertEqual(len(latest_pts), 2)
            assert latest_meta is not None
            self.assertEqual(latest_meta.trading_date, "2026-12-04")
            self.assertTrue(latest_meta.is_final)

            old_pts, old_meta = store.load_intraday_series("sh600519", "2026-12-01")
            self.assertEqual(old_pts, ())
            self.assertIsNone(old_meta)

            sparks = store.load_latest_sparklines(["sh600519"])
            self.assertIn("sh600519", sparks)
            self.assertEqual(len(sparks["sh600519"].points), 2)

            stats = store.get_stats(cache_hit_count=9, cache_miss_count=1)
            self.assertEqual(stats.symbol_count, 1)
            self.assertEqual(stats.kline_bar_count, 20)
            self.assertEqual(stats.intraday_point_count, 4)

            # 模拟损坏文件自动重建，绝不崩溃
            db_path.write_bytes(b"corrupted-not-sqlite")
            corrupted_bars, corrupted_meta = store.load_kline_bars("sh600519", ChartPeriod.D1)
            self.assertEqual(corrupted_bars, ())
            self.assertIsNone(corrupted_meta)

            store.clear_all()
            self.assertEqual(store.get_stats().kline_bar_count, 0)


class _StubChartProvider(ChartProvider):
    """用于离线测试缓存命中与主备切换的桩图表数据源。"""

    def __init__(self, name: str, should_fail: bool = False) -> None:
        self._name = name
        self.should_fail = should_fail
        self.intraday_calls = 0
        self.kline_calls = 0

    @property
    def provider_name(self) -> str:
        return self._name

    def fetch_intraday(self, symbol: str) -> IntradaySeriesResult:
        self.intraday_calls += 1
        if self.should_fail:
            raise RuntimeError(f"{self._name} unavailable")
        return IntradaySeriesResult(
            symbol=symbol,
            trading_date="2026-12-02",
            prev_close=Decimal("1481.06"),
            points=(
                IntradayPoint("09:30", Decimal("1470.58"), Decimal("1470.58"), Decimal("333"), Decimal("333")),
                IntradayPoint("15:00", Decimal("1481.78"), Decimal("1478.20"), Decimal("500"), Decimal("39828")),
            ),
            source=self._name,
        )

    def fetch_kline(self, symbol: str, period: ChartPeriod, count: int = 160) -> KlineSeriesResult:
        self.kline_calls += 1
        if self.should_fail:
            raise RuntimeError(f"{self._name} unavailable")
        if period == ChartPeriod.M5:
            bar_time = "2026-12-02 15:00"
        else:
            bar_time = "2026-12-02"
        bars = (
            KlineBar(
                "2026-12-01",
                Decimal("1464.33"),
                Decimal("1486.43"),
                Decimal("1450.10"),
                Decimal("1481.06"),
                Decimal("38560"),
            ),
            KlineBar(
                bar_time,
                Decimal("1470.58"),
                Decimal("1494.74"),
                Decimal("1462.00"),
                Decimal("1481.78"),
                Decimal("39828"),
            ),
        )
        return KlineSeriesResult(symbol=symbol, period=period, bars=bars, source=self._name)


class TestMarketChartServiceAndWebApi(unittest.TestCase):
    """验证 Phase 5.2 图表服务缓存命中、主备切换、估值保活及 Web/Daemon 序列化往返。"""

    def test_reuses_legacy_and_mixed_source_cache_with_corrected_averages(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            symbol = "sh688629"
            trading_date = "2026-12-04"
            now = datetime(2026, 12, 4, 19, 30, tzinfo=CHINA_TZ)
            store = SqliteMarketCacheStore(Path(tmpdir) / "market_cache.db")
            previous_close = Decimal("142.74")
            legacy_points = (
                IntradayPoint("09:30", Decimal("150"), Decimal("1.5001"), Decimal("300"), Decimal("300")),
                IntradayPoint("11:30", Decimal("152"), Decimal("1e999999"), Decimal("100"), Decimal("400")),
                IntradayPoint("15:00", Decimal("155"), Decimal("152.67"), Decimal("600"), Decimal("900")),
            )
            store.save_intraday_series(
                symbol, trading_date, previous_close, legacy_points, "tencent", now.timestamp(), is_final=True,
            )
            portfolio = Mock()
            portfolio.get_quote.return_value = None
            portfolio.get_symbol_display_name.return_value = symbol
            portfolio.get_trade_revision.return_value = 0
            portfolio.get_chart_trades.return_value = ()
            provider = _StubChartProvider("tencent", should_fail=True)
            service = MarketChartService(
                store, [provider], portfolio, MetricsRegistry(), clock=lambda: now, epoch_clock=now.timestamp,
            )

            cached = service.get_chart(symbol, ChartPeriod.INTRADAY)
            self.assertTrue(cached.cache_hit)
            self.assertEqual(provider.intraday_calls, 0)
            self.assertEqual(cached.intraday_points[0].avg_price, Decimal("150.01"))
            self.assertEqual(cached.intraday_points[0].volume, legacy_points[0].volume)
            self.assertEqual(cached.intraday_points[1:], legacy_points[1:])

            # 同日换源只覆盖最新分钟时，元数据已经是东财，未覆盖的腾讯旧点仍需修复。
            store.save_intraday_series(
                symbol, trading_date, previous_close, legacy_points[1:], "eastmoney", now.timestamp(), is_final=True,
            )
            mixed = service.get_chart(symbol, ChartPeriod.INTRADAY)
            self.assertEqual(mixed.source, "eastmoney")
            self.assertEqual(mixed.intraday_points, cached.intraday_points)
            self.assertEqual(provider.intraday_calls, 0)

            fallback = service.get_chart(symbol, ChartPeriod.INTRADAY, force_refresh=True)
            self.assertTrue(fallback.is_stale)
            self.assertEqual(fallback.intraday_points, cached.intraday_points)
            self.assertEqual(store.load_intraday_series(symbol)[0], legacy_points)

    def test_sparkline_warmer_continues_past_first_batch_and_failed_symbols(self) -> None:
        symbols = [f"sh{600000 + index}" for index in range(46)]
        portfolio = Mock()
        portfolio.get_tracked_symbols.return_value = symbols
        service = MarketChartService(Mock(), [Mock()], portfolio, MetricsRegistry())
        success = Mock(intraday_points=(object(),), error_message="", cache_hit=True)
        failure = Mock(intraday_points=(), error_message="无行情", cache_hit=True)
        with patch.object(service, "get_chart", side_effect=[success] * 30 + [failure] * 2 + [success] * 30) as fetch:
            self.assertEqual(service.warm_sparklines_once(), 30)
            self.assertEqual(service.warm_sparklines_once(), 0)
            self.assertEqual(service.warm_sparklines_once(), 30)
        attempted = [call.args[0] for call in fetch.call_args_list]
        self.assertEqual(attempted, symbols + symbols[:16])

    def test_post_close_cache_hit_failover_and_web_api_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            metrics = MetricsRegistry()
            ledger_store = SqliteLedgerStore(root / "ledger.db", root / "backups", metrics=metrics)
            post_close_dt = datetime(2026, 12, 2, 19, 30, tzinfo=CHINA_TZ)
            epoch_val = post_close_dt.timestamp()

            portfolio = PortfolioService(
                store=ledger_store,
                metrics=metrics,
                clock=lambda: post_close_dt,
            )
            portfolio.calibrate_snapshot(
                cash_available_raw="50000",
                cash_frozen_raw="0",
                positions_input=[
                    {"symbol": "sh600519", "name": "贵州茅台", "quantity": 50, "avg_cost_price": "1420.00"},
                ],
            )
            # 先喂入带估值的腾讯行情，再切新浪备源（无估值），验证同日估值保留不丢失
            portfolio.update_quotes(
                {
                    "sh600519": Quote(
                        symbol="sh600519",
                        name="贵州茅台",
                        last_price=Decimal("1481.78"),
                        prev_close=Decimal("1481.06"),
                        open_price=Decimal("1470.58"),
                        high_price=Decimal("1494.74"),
                        low_price=Decimal("1462.00"),
                        source="tencent",
                        pe_dynamic=Decimal("21.55"),
                        pe_static=Decimal("22.50"),
                        pe_ttm=Decimal("22.55"),
                        pb=Decimal("6.83"),
                        total_market_cap=Decimal("18523.46"),
                        turnover_rate=Decimal("0.32"),
                    )
                },
                source_name="tencent",
                health_state=SyncHealthState.HEALTHY,
            )
            portfolio.update_quotes(
                {
                    "sh600519": Quote(
                        symbol="sh600519",
                        name="贵州茅台",
                        last_price=Decimal("1482.00"),
                        prev_close=Decimal("1481.06"),
                        source="sina",
                    )
                },
                source_name="sina",
                health_state=SyncHealthState.HEALTHY,
            )
            preserved = portfolio.get_quote("sh600519")
            assert preserved is not None
            self.assertEqual(preserved.last_price, Decimal("1482.00"))
            self.assertEqual(preserved.pe_dynamic, Decimal("21.55"))
            self.assertEqual(preserved.pb, Decimal("6.83"))

            # 局部更新 ui_style 不覆盖其他运行设置
            portfolio.update_runtime_settings({"trading_poll_seconds": 5.0})
            res_style = portfolio.update_runtime_settings({"ui_style": "pixel"})
            self.assertTrue(res_style.ok)
            assert res_style.value is not None
            self.assertEqual(res_style.value.ui_style, "pixel")
            self.assertEqual(res_style.value.trading_poll_seconds, 5.0)

            primary = _StubChartProvider("tencent", should_fail=True)
            backup = _StubChartProvider("eastmoney", should_fail=False)
            cache_store = SqliteMarketCacheStore(root / "market_cache.db")
            chart_service = MarketChartService(
                cache_store=cache_store,
                providers=[primary, backup],
                portfolio_service=portfolio,
                metrics=metrics,
                clock=lambda: post_close_dt,
                epoch_clock=lambda: epoch_val,
            )

            # 首次查询：主源失败自动切备源，落库 market_cache.db
            snap1 = chart_service.get_chart("sh600519", ChartPeriod.INTRADAY)
            self.assertFalse(snap1.cache_hit)
            self.assertEqual(snap1.source, "eastmoney")
            self.assertEqual(len(snap1.intraday_points), 2)
            self.assertEqual(backup.intraday_calls, 1)

            # 二次查询（盘后）：100% 命中本地缓存，零网络请求
            snap2 = chart_service.get_chart("sh600519", ChartPeriod.INTRADAY)
            self.assertTrue(snap2.cache_hit)
            self.assertEqual(backup.intraday_calls, 1)

            # 屏幕帧消费带成交标记的缓存；静态输入下没有逐帧账本查询或重新分组。
            with patch.object(portfolio, "get_chart_trades", side_effect=AssertionError("UI 重读账本")):
                first_spark = chart_service.get_sparklines(["sh600519"])["sh600519"]
                next_spark = chart_service.get_cached_sparklines_nonblocking()["sh600519"]
                self.assertIs(first_spark, next_spark)
                self.assertEqual(first_spark.trade_markers, snap2.trade_markers)

            # 日K 首次拉取与二次零请求命中
            d1_first = chart_service.get_chart("sh600519", ChartPeriod.D1)
            self.assertFalse(d1_first.cache_hit)
            self.assertEqual(backup.kline_calls, 1)
            d1_second = chart_service.get_chart("sh600519", ChartPeriod.D1)
            self.assertTrue(d1_second.cache_hit)
            self.assertEqual(backup.kline_calls, 1)
            # 融合了实时价 1482.00 到末根日K收盘价
            self.assertEqual(d1_second.bars[-1].close_price, Decimal("1482.00"))

            # WebApiRouter 路由 + PIN 保护 + DaemonClient 反序列化往返验证
            router = WebApiRouter(
                portfolio_service=portfolio,
                metrics=metrics,
                write_pin="2468",
                chart_service=chart_service,
            )

            chart_resp = router.dispatch("GET", "/api/chart?symbol=600519&period=1D", {})
            self.assertEqual(chart_resp.status, HTTPStatus.OK)
            chart_json = json.loads(chart_resp.body.decode("utf-8"))
            self.assertTrue(chart_json["ok"])
            self.assertEqual(chart_json["avg_cost_price"], "1420.0000")
            self.assertEqual(chart_json["valuation"]["pe_dynamic"], "21.55")
            self.assertEqual(chart_json["valuation"]["pb"], "6.83")
            roundtrip_chart = deserialize_chart_snapshot(chart_json)
            self.assertEqual(roundtrip_chart.symbol, "sh600519")
            self.assertEqual(len(roundtrip_chart.bars), 2)

            spark_resp = router.dispatch("GET", "/api/sparklines", {})
            self.assertEqual(spark_resp.status, HTTPStatus.OK)
            spark_map = deserialize_sparklines(json.loads(spark_resp.body.decode("utf-8")))
            self.assertIn("sh600519", spark_map)

            snap_roundtrip = deserialize_snapshot(serialize_snapshot(portfolio.get_snapshot()))
            self.assertEqual(snap_roundtrip.positions[0].pe_ttm, Decimal("22.55"))
            self.assertEqual(snap_roundtrip.positions[0].pb, Decimal("6.83"))

            # 清空缓存接口须校验 PIN
            denied = router.dispatch("POST", "/api/market-cache/clear", {}, b"{}")
            self.assertEqual(denied.status, HTTPStatus.UNAUTHORIZED)

            cleared = router.dispatch("POST", "/api/market-cache/clear", {"X-Write-Pin": "2468"}, b"{}")
            self.assertEqual(cleared.status, HTTPStatus.OK)
            cleared_json = json.loads(cleared.body.decode("utf-8"))
            self.assertEqual(cleared_json["stats"]["kline_bar_count"], 0)
            # 确认清空行情缓存丝毫不影响个人持仓账本
            self.assertEqual(len(portfolio.get_snapshot().positions), 1)

    def test_tencent_dual_host_fallback_and_warmer_backoff(self) -> None:
        """验证腾讯双域名故障转移（规避单域名 501 限流）与 Sparkline 预热连续失败提前退避。"""
        attempted_urls: list[str] = []

        class _HostFallbackTencent(TencentChartProvider):
            def _fetch_json(self, url: str) -> dict[str, object]:
                attempted_urls.append(url)
                if len(attempted_urls) == 1:
                    raise RuntimeError("HTTP Error 501: Not Implemented")
                return {
                    "data": {
                        "sh600519": {
                            "data": {
                                "date": "20261202",
                                "data": ["0930 1470.58 333 48970314.00"],
                            },
                            "qt": {"sh600519": ["1", "贵州茅台", "600519", "1470.58", "1468.00"]},
                        }
                    }
                }

        provider = _HostFallbackTencent()
        series = provider.fetch_intraday("sh600519")
        self.assertEqual(len(attempted_urls), 2)
        self.assertIn("ifzq.gtimg.cn", attempted_urls[0])
        self.assertIn("web.ifzq.gtimg.cn", attempted_urls[1])
        self.assertEqual(len(series.points), 1)

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            metrics = MetricsRegistry()
            ledger_store = SqliteLedgerStore(root / "ledger.db", root / "backups", metrics=metrics)
            portfolio = PortfolioService(store=ledger_store, metrics=metrics)
            portfolio.add_watchlist_items_to_groups(
                ["default"],
                [{"symbol": "600519"}, {"symbol": "300750"}, {"symbol": "510300"}, {"symbol": "603296"}],
            )
            failing = _StubChartProvider("tencent", should_fail=True)
            cache_store = SqliteMarketCacheStore(root / "market_cache.db")
            chart_service = MarketChartService(
                cache_store=cache_store,
                providers=[failing],
                portfolio_service=portfolio,
                metrics=metrics,
            )
            warmed = chart_service.warm_sparklines_once()
            self.assertEqual(warmed, 0)
            # 连续失败 2 次后提前终止预热循环，不会打满全部 4 只股票
            self.assertEqual(failing.intraday_calls, 2)

    def test_get_sparklines_fuses_live_quote_without_network_during_trading(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            trading_now = datetime(2026, 12, 2, 10, 15, tzinfo=CHINA_TZ)
            store = SqliteMarketCacheStore(root / "market_cache.db")
            store.save_intraday_series(
                symbol="sh600519",
                trading_date="2026-12-02",
                prev_close=Decimal("1460.00"),
                points=(
                    IntradayPoint("09:30", Decimal("1465.00"), Decimal("1465.00"), Decimal("100"), Decimal("100")),
                    IntradayPoint("10:14", Decimal("1470.00"), Decimal("1468.00"), Decimal("200"), Decimal("300")),
                ),
                source="tencent",
                fetched_epoch=trading_now.timestamp(),
                is_final=False,
            )

            live_quote = Quote(
                symbol="sh600519",
                name="贵州茅台",
                last_price=Decimal("1488.50"),
                prev_close=Decimal("1460.00"),
                open_price=Decimal("1465.00"),
                high_price=Decimal("1490.00"),
                low_price=Decimal("1462.00"),
                source="tencent",
            )
            portfolio = Mock()
            portfolio.get_tracked_symbols.return_value = ["sh600519"]
            portfolio.get_quote.return_value = live_quote
            portfolio.get_trade_revision.return_value = 0
            portfolio.get_chart_trades.return_value = ()

            provider = _StubChartProvider("tencent", should_fail=True)
            service = MarketChartService(
                cache_store=store,
                providers=[provider],
                portfolio_service=portfolio,
                metrics=MetricsRegistry(),
                clock=lambda: trading_now,
                epoch_clock=trading_now.timestamp,
            )

            sparks = service.get_sparklines(["sh600519"])
            self.assertEqual(provider.intraday_calls, 0)
            self.assertIn("sh600519", sparks)
            self.assertEqual(sparks["sh600519"].points[-1], ("10:15", Decimal("1488.50")))

            # 休市时段不再向历史日期或收市序列追加盘中点
            closed_now = datetime(2026, 12, 2, 16, 0, tzinfo=CHINA_TZ)
            service_closed = MarketChartService(
                cache_store=store,
                providers=[provider],
                portfolio_service=portfolio,
                metrics=MetricsRegistry(),
                clock=lambda: closed_now,
                epoch_clock=closed_now.timestamp,
            )
            closed_sparks = service_closed.get_sparklines(["sh600519"])
            self.assertEqual(closed_sparks["sh600519"].points[-1], ("10:14", Decimal("1470.00")))

    def test_memory_fast_path_skips_sqlite_and_ma_until_quote_or_store_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            trading_now = datetime(2026, 12, 2, 10, 15, tzinfo=CHINA_TZ)
            store = SqliteMarketCacheStore(root / "market_cache.db")
            store.save_intraday_series(
                symbol="sh600519",
                trading_date="2026-12-02",
                prev_close=Decimal("1460.00"),
                points=(
                    IntradayPoint("09:30", Decimal("1465.00"), Decimal("1465.00"), Decimal("100"), Decimal("100")),
                    IntradayPoint("10:14", Decimal("1470.00"), Decimal("1468.00"), Decimal("200"), Decimal("300")),
                ),
                source="tencent",
                fetched_epoch=trading_now.timestamp(),
                is_final=False,
            )

            current_quote = Quote(
                symbol="sh600519",
                name="贵州茅台",
                last_price=Decimal("1472.00"),
                prev_close=Decimal("1460.00"),
                open_price=Decimal("1465.00"),
                high_price=Decimal("1475.00"),
                low_price=Decimal("1462.00"),
                source="tencent",
            )
            portfolio = Mock()
            portfolio.get_quote.side_effect = lambda _sym: current_quote
            portfolio.get_symbol_display_name.return_value = "贵州茅台"
            portfolio.get_trade_revision.return_value = 1
            portfolio.get_chart_trades.return_value = ()

            provider = _StubChartProvider("tencent", should_fail=True)
            service = MarketChartService(
                cache_store=store,
                providers=[provider],
                portfolio_service=portfolio,
                metrics=MetricsRegistry(),
                clock=lambda: trading_now,
                epoch_clock=trading_now.timestamp,
            )

            # 首次查询从 SQLite 载入并写入内存镜像
            first = service.get_chart("sh600519", ChartPeriod.INTRADAY)
            self.assertTrue(first.cache_hit)
            self.assertEqual(first.intraday_points[-1].price, Decimal("1472.00"))

            # 同价同分钟再次查询：零 SQLite 读取、零均线重算
            with (
                patch.object(store, "load_intraday_series", wraps=store.load_intraday_series) as db_read,
                patch(
                    "carputer_stock.service.market_chart_service.compute_price_moving_averages",
                    side_effect=AssertionError("同价缓存命中不应重算均线"),
                ) as ma_calc,
            ):
                second = service.get_chart("sh600519", ChartPeriod.INTRADAY)
                self.assertEqual(db_read.call_count, 0)
                self.assertEqual(ma_calc.call_count, 0)
                self.assertTrue(second.cache_hit)
                self.assertEqual(second.intraday_points[-1].price, Decimal("1472.00"))

            # 实时价跳动：仍跳过 SQLite 读取，直接从内存基础序列融合最新价
            current_quote = Quote(
                symbol="sh600519",
                name="贵州茅台",
                last_price=Decimal("1488.88"),
                prev_close=Decimal("1460.00"),
                open_price=Decimal("1465.00"),
                high_price=Decimal("1490.00"),
                low_price=Decimal("1462.00"),
                source="tencent",
            )
            with patch.object(store, "load_intraday_series", wraps=store.load_intraday_series) as db_read:
                third = service.get_chart("sh600519", ChartPeriod.INTRADAY)
                self.assertEqual(db_read.call_count, 0)
                self.assertTrue(third.cache_hit)
                self.assertEqual(third.intraday_points[-1].price, Decimal("1488.88"))

            # 底层 SQLite 发生写入后，write_revision 变化触发自动失效并重读
            store.save_intraday_series(
                symbol="sh600519",
                trading_date="2026-12-02",
                prev_close=Decimal("1460.00"),
                points=(
                    IntradayPoint("09:30", Decimal("1465.00"), Decimal("1465.00"), Decimal("100"), Decimal("100")),
                    IntradayPoint("10:15", Decimal("1489.00"), Decimal("1475.00"), Decimal("500"), Decimal("800")),
                ),
                source="eastmoney",
                fetched_epoch=trading_now.timestamp(),
                is_final=False,
            )
            with patch.object(store, "load_intraday_series", wraps=store.load_intraday_series) as db_read:
                fourth = service.get_chart("sh600519", ChartPeriod.INTRADAY)
                self.assertEqual(db_read.call_count, 1)
                self.assertEqual(fourth.source, "eastmoney")

    def test_idle_chart_cache_eviction_and_warmer_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            now_holder = [datetime(2026, 12, 2, 10, 15, tzinfo=CHINA_TZ)]
            store = SqliteMarketCacheStore(root / "market_cache.db")
            store.save_intraday_series(
                symbol="sh600519",
                trading_date="2026-12-02",
                prev_close=Decimal("1460.00"),
                points=(
                    IntradayPoint("09:30", Decimal("1465.00"), Decimal("1465.00"), Decimal("100"), Decimal("100")),
                    IntradayPoint("10:15", Decimal("1470.00"), Decimal("1468.00"), Decimal("200"), Decimal("300")),
                ),
                source="tencent",
                fetched_epoch=now_holder[0].timestamp(),
                is_final=False,
            )

            portfolio = Mock()
            portfolio.get_tracked_symbols.return_value = ["sh600519"]
            portfolio.get_quote.return_value = None
            portfolio.get_symbol_display_name.return_value = "贵州茅台"
            portfolio.get_trade_revision.return_value = 0
            portfolio.get_chart_trades.return_value = ()

            provider = _StubChartProvider("tencent", should_fail=True)
            service = MarketChartService(
                cache_store=store,
                providers=[provider],
                portfolio_service=portfolio,
                metrics=MetricsRegistry(),
                clock=lambda: now_holder[0],
                epoch_clock=lambda: now_holder[0].timestamp(),
            )

            # 1. 后台缩略线预热不应把完整图表塞进 _chart_lru / _base_lru / _render_lru
            self.assertEqual(service.warm_sparklines_once(), 1)
            self.assertEqual(service.get_cached_chart_nonblocking("sh600519", ChartPeriod.INTRADAY), None)
            self.assertEqual(service.evict_idle_chart_cache(), 0)

            # 2. 用户主动查询后写入内存镜像，盘中 5 分钟内不被回收
            snap = service.get_chart("sh600519", ChartPeriod.INTRADAY)
            self.assertTrue(snap.cache_hit)
            self.assertIsNotNone(service.get_cached_chart_nonblocking("sh600519", ChartPeriod.INTRADAY))
            t0 = now_holder[0].timestamp()
            self.assertEqual(service.evict_idle_chart_cache(now_epoch=t0 + 299.0), 0)

            # 3. 盘中超过 5 分钟无人访问自动回收内存镜像，释放后仍可从 SQLite 无网重读
            self.assertEqual(service.evict_idle_chart_cache(now_epoch=t0 + 301.0), 1)
            self.assertIsNone(service.get_cached_chart_nonblocking("sh600519", ChartPeriod.INTRADAY))
            reloaded = service.get_chart("sh600519", ChartPeriod.INTRADAY)
            self.assertTrue(reloaded.cache_hit)
            self.assertEqual(provider.intraday_calls, 0)

            # 4. 盘后/休市只需闲置 60 秒即回收内存镜像
            closed_dt = datetime(2026, 12, 2, 16, 0, tzinfo=CHINA_TZ)
            now_holder[0] = closed_dt
            service.get_chart("sh600519", ChartPeriod.INTRADAY)
            self.assertEqual(
                service.evict_idle_chart_cache(now_epoch=closed_dt.timestamp() + 61.0),
                1,
            )
            self.assertIsNone(service.get_cached_chart_nonblocking("sh600519", ChartPeriod.INTRADAY))


if __name__ == "__main__":
    unittest.main()
