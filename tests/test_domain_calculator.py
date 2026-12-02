"""领域层核心财务计算单元测试。

职责：重点验证移动加权平均成本（减仓不变成本）、已实现盈亏与摊薄保本价分算、
      盘中减仓固定日初分母（解决同花顺百分比虚高）、日内做 T、停牌回退与跨日切换。
"""

from datetime import datetime
from decimal import Decimal
import unittest

from carputer_stock.domain.calculator import (
    calibrate_ledger_snapshot,
    compute_portfolio_snapshot,
    record_cash_transfer,
    record_trade,
    rollover_trading_day_if_needed,
)
from carputer_stock.domain.market_hours import CHINA_TZ, resolve_effective_trading_date
from carputer_stock.domain.models import AccountState, PortfolioLedger, Quote, TradeSide


class TestDomainCalculator(unittest.TestCase):
    """覆盖用户核心场景与财务边界条件的单测。"""

    def test_partial_sell_preserves_avg_cost_and_fixes_daily_rate(self) -> None:
        """复现用户反馈的同花顺减仓痛点：200股成本60，涨到70卖100股（免税费对照）。"""
        day_one = datetime(2026, 11, 26, 10, 0, tzinfo=CHINA_TZ)
        day_two = datetime(2026, 11, 27, 10, 30, tzinfo=CHINA_TZ)

        ledger = PortfolioLedger(
            trading_date="2026-11-26",
            account=AccountState(cash_available=Decimal("12000.00")),
        )
        ledger, _ = record_trade(
            ledger=ledger,
            raw_symbol="600519",
            side=TradeSide.BUY,
            quantity=200,
            price=Decimal("60.00"),
            current_time=day_one,
            name="测试股",
            fee_override=Decimal("0"),
        )

        # 次日开盘：昨收 60.00，今日涨至 70.00
        quotes = {
            "sh600519": Quote(
                symbol="sh600519",
                name="测试股",
                last_price=Decimal("70.00"),
                prev_close=Decimal("60.00"),
            )
        }
        rollover_trading_day_if_needed(ledger, quotes, day_two)

        # 减仓前：成本 60，浮盈 2000，浮盈率 16.6667%，当日盈亏 2000，当日率 16.6667%
        before = compute_portfolio_snapshot(ledger, quotes, day_two)
        self.assertEqual(before.total_asset, Decimal("14000.00"))
        self.assertEqual(before.daily_pnl, Decimal("2000.00"))
        self.assertAlmostEqual(float(before.daily_pnl_rate), 1.0 / 6.0, places=5)
        self.assertAlmostEqual(float(before.positions[0].holding_pnl_rate), 1.0 / 6.0, places=5)

        # 70 元卖出 100 股
        ledger, _ = record_trade(
            ledger=ledger,
            raw_symbol="600519",
            side=TradeSide.SELL,
            quantity=100,
            price=Decimal("70.00"),
            current_time=day_two,
            fee_override=Decimal("0"),
        )
        after = compute_portfolio_snapshot(ledger, quotes, day_two)
        pos = after.positions[0]

        # 1. 剩余 100 股持仓均价保持 60.0000 不变，绝不跌成 50
        self.assertEqual(pos.avg_cost_price, Decimal("60.0000"))
        # 2. 持仓浮盈率依然是精准的 +16.6667%，绝不飙升为 +40%
        self.assertEqual(pos.holding_pnl, Decimal("1000.00"))
        self.assertAlmostEqual(float(pos.holding_pnl_rate), 1.0 / 6.0, places=5)
        # 3. 落袋已实现盈亏单独清晰统计为 +1000.00，累计总盈亏 +2000.00
        self.assertEqual(pos.realized_pnl_cum, Decimal("1000.00"))
        self.assertEqual(pos.cum_pnl, Decimal("2000.00"))
        # 4. 摊薄保本价作为辅助参考单独列为 50.0000
        self.assertEqual(pos.diluted_cost_price, Decimal("50.0000"))
        # 5. 当日盈亏率分母锚定日初 12000，保持 +16.6667% 不虚高
        self.assertEqual(pos.daily_pnl, Decimal("2000.00"))
        self.assertAlmostEqual(float(pos.daily_pnl_rate), 1.0 / 6.0, places=5)
        self.assertEqual(after.daily_pnl, Decimal("2000.00"))
        self.assertAlmostEqual(float(after.daily_pnl_rate), 1.0 / 6.0, places=5)
        # 6. 总资产依然 14000（7000市值 + 7000现金），仓位准确变为 50%
        self.assertEqual(after.total_asset, Decimal("14000.00"))
        self.assertEqual(after.cash_available, Decimal("7000.00"))
        self.assertEqual(after.position_ratio, Decimal("0.500000"))

    def test_multiple_buys_weighted_average_with_fees(self) -> None:
        now_dt = datetime(2026, 11, 27, 10, 0, tzinfo=CHINA_TZ)
        ledger = PortfolioLedger(account=AccountState(cash_available=Decimal("50000.00")))

        ledger, _ = record_trade(
            ledger=ledger,
            raw_symbol="000001",
            side=TradeSide.BUY,
            quantity=1000,
            price=Decimal("10.00"),
            current_time=now_dt,
            fee_override=Decimal("5.00"),
        )
        ledger, _ = record_trade(
            ledger=ledger,
            raw_symbol="000001",
            side=TradeSide.BUY,
            quantity=1000,
            price=Decimal("12.00"),
            current_time=now_dt,
            fee_override=Decimal("5.00"),
        )

        # 总投入 = 10005 + 12005 = 22010，2000 股 -> 均价 11.0050
        self.assertEqual(ledger.positions[0].quantity, 2000)
        self.assertEqual(ledger.positions[0].avg_cost_price, Decimal("11.0050"))
        self.assertEqual(ledger.account.cash_available, Decimal("27990.00"))

    def test_intraday_new_buy_does_not_fabricate_daily_gain(self) -> None:
        """今天涨停价 11 元新买 1000 股（昨收 10 元），现价仍 11 元，当日盈亏应为 0（扣费）。"""
        now_dt = datetime(2026, 11, 27, 10, 0, tzinfo=CHINA_TZ)
        ledger = PortfolioLedger(
            trading_date="2026-11-27",
            account=AccountState(
                cash_available=Decimal("20000.00"),
                prev_close_total_asset=Decimal("20000.00"),
            ),
        )
        ledger, _ = record_trade(
            ledger=ledger,
            raw_symbol="000001",
            side=TradeSide.BUY,
            quantity=1000,
            price=Decimal("11.00"),
            current_time=now_dt,
            fee_override=Decimal("5.00"),
        )
        quotes = {
            "sz000001": Quote(
                symbol="sz000001",
                name="平安银行",
                last_price=Decimal("11.00"),
                prev_close=Decimal("10.00"),
            )
        }
        snap = compute_portfolio_snapshot(ledger, quotes, now_dt)
        self.assertEqual(snap.daily_pnl, Decimal("-5.00"))
        self.assertEqual(snap.positions[0].daily_pnl, Decimal("-5.00"))

    def test_cash_transfer_excluded_from_daily_pnl(self) -> None:
        now_dt = datetime(2026, 11, 27, 10, 0, tzinfo=CHINA_TZ)
        ledger = PortfolioLedger(
            trading_date="2026-11-27",
            account=AccountState(
                cash_available=Decimal("10000.00"),
                prev_close_total_asset=Decimal("10000.00"),
            ),
        )
        ledger = record_cash_transfer(ledger, Decimal("5000.00"), now_dt)
        snap = compute_portfolio_snapshot(ledger, {}, now_dt)
        self.assertEqual(snap.total_asset, Decimal("15000.00"))
        self.assertEqual(snap.daily_pnl, Decimal("0.00"))

    def test_suspended_stock_falls_back_to_prev_close(self) -> None:
        now_dt = datetime(2026, 11, 27, 10, 0, tzinfo=CHINA_TZ)
        ledger = calibrate_ledger_snapshot(
            ledger=PortfolioLedger(),
            cash_available=Decimal("1000.00"),
            cash_frozen=Decimal("0"),
            positions_input=[
                {"symbol": "600000", "name": "浦发银行", "quantity": 500, "avg_cost_price": "8.00"},
            ],
            current_time=now_dt,
        )
        quotes = {
            "sh600000": Quote(
                symbol="sh600000",
                name="浦发银行",
                last_price=Decimal("0"),
                prev_close=Decimal("9.00"),
                is_suspended=True,
            )
        }
        snap = compute_portfolio_snapshot(ledger, quotes, now_dt)
        self.assertEqual(snap.positions[0].last_price, Decimal("9.00"))
        self.assertTrue(snap.positions[0].is_suspended)
        self.assertEqual(snap.total_market_value, Decimal("4500.00"))
        self.assertEqual(snap.total_asset, Decimal("5500.00"))

    def test_oversell_rejected(self) -> None:
        now_dt = datetime(2026, 11, 27, 10, 0, tzinfo=CHINA_TZ)
        ledger = PortfolioLedger(account=AccountState(cash_available=Decimal("10000.00")))
        with self.assertRaises(ValueError):
            record_trade(
                ledger=ledger,
                raw_symbol="600519",
                side=TradeSide.SELL,
                quantity=100,
                price=Decimal("100.00"),
                current_time=now_dt,
            )

    def test_weekend_midnight_does_not_rollover_until_next_trading_day_0830(self) -> None:
        """周五收盘后跨零点进入周六/周日/周一08:29前不切日，保留周五当日盈亏，周一08:30才切日。"""
        friday_afternoon = datetime(2026, 11, 27, 14, 30, tzinfo=CHINA_TZ)
        saturday_midnight = datetime(2026, 11, 28, 0, 6, tzinfo=CHINA_TZ)
        monday_before_open = datetime(2026, 11, 30, 8, 29, tzinfo=CHINA_TZ)
        monday_rollover = datetime(2026, 11, 30, 8, 30, tzinfo=CHINA_TZ)

        self.assertEqual(resolve_effective_trading_date(saturday_midnight).isoformat(), "2026-11-27")
        self.assertEqual(resolve_effective_trading_date(monday_before_open).isoformat(), "2026-11-27")
        self.assertEqual(resolve_effective_trading_date(monday_rollover).isoformat(), "2026-11-30")

        ledger = calibrate_ledger_snapshot(
            ledger=PortfolioLedger(),
            cash_available=Decimal("10000"),
            cash_frozen=Decimal("0"),
            positions_input=[
                {
                    "symbol": "002261",
                    "name": "拓维信息",
                    "quantity": 1900,
                    "avg_cost_price": "20.4976",
                    "prev_close_quantity": 1900,
                },
            ],
            current_time=friday_afternoon,
        )
        ledger, _ = record_trade(
            ledger=ledger,
            raw_symbol="002261",
            side=TradeSide.SELL,
            quantity=1900,
            price=Decimal("21.880"),
            current_time=friday_afternoon,
            fee_override=Decimal("30.16"),
        )
        quotes = {
            "sz002261": Quote(
                symbol="sz002261",
                name="拓维信息",
                last_price=Decimal("23.06"),
                prev_close=Decimal("20.96"),
            )
        }

        # 周六 00:06 与周一 08:29 不切日，周五清仓盈亏 1717.84 完整保留
        self.assertFalse(rollover_trading_day_if_needed(ledger, quotes, saturday_midnight))
        self.assertFalse(rollover_trading_day_if_needed(ledger, quotes, monday_before_open))
        sat_snap = compute_portfolio_snapshot(ledger, quotes, saturday_midnight)
        self.assertEqual(sat_snap.daily_pnl, Decimal("1717.84"))
        self.assertEqual(len(ledger.intraday_trades), 1)

        # 周一 08:30 正式切入新交易日，归档周五流水并清理零股，但永久保留已清仓股的累计实现盈亏
        self.assertTrue(rollover_trading_day_if_needed(ledger, quotes, monday_rollover))
        self.assertEqual(ledger.trading_date, "2026-11-30")
        self.assertEqual(len(ledger.intraday_trades), 0)
        self.assertEqual(len(ledger.positions), 0)

        # 银证转出 5000 元，验证累计总盈亏 (total_cum_pnl) 与净值收益率 (unit_nav) 均不受转出影响
        mon_before = compute_portfolio_snapshot(ledger, quotes, monday_rollover)
        ledger_after_out = record_cash_transfer(ledger, Decimal("-5000.00"), monday_rollover, quotes=quotes)
        mon_snap = compute_portfolio_snapshot(ledger_after_out, quotes, monday_rollover)
        # (21.880 - 20.4976) * 1900 - 30.16 = 2626.56 - 30.16 = 2596.40
        self.assertEqual(mon_snap.total_realized_pnl, Decimal("2596.40"))
        self.assertEqual(mon_snap.total_cum_pnl, Decimal("2596.40"))
        self.assertEqual(mon_snap.unit_nav, mon_before.unit_nav)
        self.assertAlmostEqual(float(mon_snap.total_cum_pnl_rate), float(mon_before.total_cum_pnl_rate), places=5)

    def test_nav_invariant_across_large_cash_in_and_out(self) -> None:
        """投入 10 万赚到 11 万（净值 1.1000 / +10%），转出 9 万后净值仍严格为 1.1000 / +10%。"""
        t1 = datetime(2026, 11, 26, 10, 0, tzinfo=CHINA_TZ)
        ledger = PortfolioLedger()
        ledger = record_cash_transfer(ledger, Decimal("100000"), t1)
        self.assertEqual(ledger.account.nav_shares, Decimal("100000.0000"))

        ledger, _ = record_trade(
            ledger=ledger,
            raw_symbol="600519",
            side=TradeSide.BUY,
            quantity=100,
            price=Decimal("1000"),
            current_time=t1,
            fee_override=Decimal("0"),
        )
        # 涨到 1100 元卖出落袋 1 万，总资产 11 万 -> 净值 1.1000 (+10.00%)
        ledger, _ = record_trade(
            ledger=ledger,
            raw_symbol="600519",
            side=TradeSide.SELL,
            quantity=100,
            price=Decimal("1100"),
            current_time=t1,
            fee_override=Decimal("0"),
        )
        snap_before = compute_portfolio_snapshot(ledger, {}, t1)
        self.assertEqual(snap_before.unit_nav, Decimal("1.1000"))
        self.assertAlmostEqual(float(snap_before.total_cum_pnl_rate), 0.10, places=5)

        # 大额转出 9 万，净资产剩 2 万，但单位净值与累计收益率严格不变
        ledger = record_cash_transfer(ledger, Decimal("-90000"), t1)
        snap_after = compute_portfolio_snapshot(ledger, {}, t1)
        self.assertEqual(snap_after.total_asset, Decimal("20000.00"))
        self.assertEqual(snap_after.unit_nav, Decimal("1.1000"))
        self.assertAlmostEqual(float(snap_after.total_cum_pnl_rate), 0.10, places=5)


if __name__ == "__main__":
    unittest.main()
