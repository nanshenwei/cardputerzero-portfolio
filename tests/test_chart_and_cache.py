"""Phase 5.1 估值字段解析、技术指标、图表源适配器与独立行情缓存库单元测试。

职责：离线验证腾讯估值解析、分时/K 线主备源解析、均线与实时末根融合及 market_cache.db 读写裁剪。
边界：零外部网络访问，全部数据库测试使用临时目录隔离。
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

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
    WatchlistGroup,
    WatchlistItem,
)
from carputer_stock.domain.symbol import SecurityType
from carputer_stock.infra.chart_provider import EastMoneyChartProvider, TencentChartProvider
from carputer_stock.infra.market_cache_store import SqliteMarketCacheStore
from carputer_stock.infra.quote_provider import TencentQuoteProvider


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
            KlineBar(f"2026-11-{day:02d}", Decimal("10"), Decimal("11"), Decimal("9"), Decimal(str(day)), Decimal("100"))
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
            adjusted = [KlineBar("2026-10-20", Decimal("90"), Decimal("94"), Decimal("88"), Decimal("91"), Decimal("1000"))]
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


if __name__ == "__main__":
    unittest.main()
