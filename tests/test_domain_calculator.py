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
from carputer_stock.domain.market_hours import CHINA_TZ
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


if __name__ == "__main__":
    unittest.main()
