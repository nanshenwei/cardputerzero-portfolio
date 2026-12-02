"""领域层单元测试：证券代码标准化、交易时段状态机与 A 股/ETF 税费估算。

职责：验证 symbol.py、market_hours.py 与 fees.py 的常规与边界行为。
"""

from datetime import date, datetime
from decimal import Decimal
import unittest

from carputer_stock.domain.fees import estimate_trade_fee
from carputer_stock.domain.market_hours import (
    CHINA_TZ,
    MarketSessionState,
    classify_market_session,
    recommended_poll_interval,
)
from carputer_stock.domain.models import FeeProfile, TradeSide
from carputer_stock.domain.symbol import SecurityType, infer_security_type, normalize_symbol


class TestSymbolNormalization(unittest.TestCase):
    """测试证券代码格式化与 STOCK/ETF 识别。"""

    def test_normalize_various_formats(self) -> None:
        self.assertEqual(normalize_symbol("600519"), "sh600519")
        self.assertEqual(normalize_symbol("SH600519"), "sh600519")
        self.assertEqual(normalize_symbol("600519.SH"), "sh600519")
        self.assertEqual(normalize_symbol("000001"), "sz000001")
        self.assertEqual(normalize_symbol("300750.sz"), "sz300750")
        self.assertEqual(normalize_symbol("510300"), "sh510300")
        self.assertEqual(normalize_symbol("159915"), "sz159915")
        self.assertEqual(normalize_symbol("830799"), "bj830799")

    def test_infer_security_type(self) -> None:
        self.assertEqual(infer_security_type("600519"), SecurityType.STOCK)
        self.assertEqual(infer_security_type("000001"), SecurityType.STOCK)
        self.assertEqual(infer_security_type("510300"), SecurityType.ETF)
        self.assertEqual(infer_security_type("159915"), SecurityType.ETF)
        self.assertEqual(infer_security_type("588000"), SecurityType.ETF)

    def test_invalid_symbols_raise(self) -> None:
        for invalid in ("", "   ", "12345", "abcdef", "usAAPL", "999999"):
            with self.assertRaises(ValueError):
                normalize_symbol(invalid)


class TestMarketHours(unittest.TestCase):
    """测试 A 股交易时段分类与轮询间隔选择。"""

    def test_weekday_sessions(self) -> None:
        # 2026-11-27 为周五
        pre_open = datetime(2026, 11, 27, 9, 0, tzinfo=CHINA_TZ)
        auction = datetime(2026, 11, 27, 9, 20, tzinfo=CHINA_TZ)
        morning_trade = datetime(2026, 11, 27, 10, 15, tzinfo=CHINA_TZ)
        midday = datetime(2026, 11, 27, 12, 0, tzinfo=CHINA_TZ)
        afternoon_trade = datetime(2026, 11, 27, 14, 30, tzinfo=CHINA_TZ)
        post_close = datetime(2026, 11, 27, 15, 30, tzinfo=CHINA_TZ)

        self.assertEqual(classify_market_session(pre_open), MarketSessionState.PRE_OPEN)
        self.assertEqual(classify_market_session(auction), MarketSessionState.CALL_AUCTION)
        self.assertEqual(classify_market_session(morning_trade), MarketSessionState.TRADING)
        self.assertEqual(classify_market_session(midday), MarketSessionState.MIDDAY_BREAK)
        self.assertEqual(classify_market_session(afternoon_trade), MarketSessionState.TRADING)
        self.assertEqual(classify_market_session(post_close), MarketSessionState.POST_CLOSE)

    def test_weekend_and_holiday_closed(self) -> None:
        saturday = datetime(2026, 11, 28, 10, 0, tzinfo=CHINA_TZ)
        self.assertEqual(classify_market_session(saturday), MarketSessionState.CLOSED_WEEKEND)

        friday = datetime(2026, 11, 27, 10, 0, tzinfo=CHINA_TZ)
        holidays = frozenset({date(2026, 11, 27)})
        self.assertEqual(classify_market_session(friday, holidays=holidays), MarketSessionState.CLOSED_WEEKEND)

    def test_recommended_poll_interval(self) -> None:
        trading_dt = datetime(2026, 11, 27, 10, 0, tzinfo=CHINA_TZ)
        closed_dt = datetime(2026, 11, 27, 20, 0, tzinfo=CHINA_TZ)

        self.assertEqual(recommended_poll_interval(trading_dt, 4.0, 60.0), 4.0)
        self.assertEqual(recommended_poll_interval(closed_dt, 4.0, 60.0), 60.0)


class TestFeeEstimation(unittest.TestCase):
    """测试 A 股股票与 ETF 费率模板估算（含最低 5 元、免 5 与印花税/过户费规则）。"""

    def test_stock_buy_with_min_commission(self) -> None:
        profile = FeeProfile(
            stock_commission_rate=Decimal("0.00025"),
            stock_min_commission=Decimal("5.00"),
            stamp_duty_rate=Decimal("0.0005"),
            transfer_fee_rate=Decimal("0.00001"),
        )
        # 10,000 元买入：理论佣金 2.50 -> 最低 5.00，过户费 0.10，无印花税
        breakdown = estimate_trade_fee(
            price=Decimal("10.00"),
            quantity=1000,
            side=TradeSide.BUY,
            security_type=SecurityType.STOCK,
            fee_profile=profile,
        )
        self.assertEqual(breakdown.commission, Decimal("5.00"))
        self.assertEqual(breakdown.stamp_duty, Decimal("0.00"))
        self.assertEqual(breakdown.transfer_fee, Decimal("0.10"))
        self.assertEqual(breakdown.total, Decimal("5.10"))

    def test_stock_sell_large_amount(self) -> None:
        profile = FeeProfile(
            stock_commission_rate=Decimal("0.00015"),
            stock_min_commission=Decimal("5.00"),
            stamp_duty_rate=Decimal("0.0005"),
            transfer_fee_rate=Decimal("0.00001"),
        )
        # 100,000 元卖出：佣金 15.00，印花税 50.00，过户费 1.00
        breakdown = estimate_trade_fee(
            price=Decimal("100.00"),
            quantity=1000,
            side=TradeSide.SELL,
            security_type=SecurityType.STOCK,
            fee_profile=profile,
        )
        self.assertEqual(breakdown.commission, Decimal("15.00"))
        self.assertEqual(breakdown.stamp_duty, Decimal("50.00"))
        self.assertEqual(breakdown.transfer_fee, Decimal("1.00"))
        self.assertEqual(breakdown.total, Decimal("66.00"))

    def test_etf_exempt_from_stamp_and_transfer(self) -> None:
        profile = FeeProfile(
            etf_commission_rate=Decimal("0.0001"),
            etf_min_commission=Decimal("0.10"),
        )
        breakdown = estimate_trade_fee(
            price=Decimal("4.00"),
            quantity=10000,
            side=TradeSide.SELL,
            security_type=SecurityType.ETF,
            fee_profile=profile,
        )
        self.assertEqual(breakdown.commission, Decimal("4.00"))
        self.assertEqual(breakdown.stamp_duty, Decimal("0"))
        self.assertEqual(breakdown.transfer_fee, Decimal("0"))
        self.assertEqual(breakdown.total, Decimal("4.00"))

    def test_changjiang_full_and_net_commission_modes(self) -> None:
        # 1. 长江全佣模式（万2.3 扣减 2023 年经手费降幅 0.0146‰ = 0.0002154）对账 1900 股 @ 21.880
        full_profile = FeeProfile()
        full_res = estimate_trade_fee(
            price=Decimal("21.880"),
            quantity=1900,
            side=TradeSide.SELL,
            security_type=SecurityType.STOCK,
            fee_profile=full_profile,
        )
        self.assertEqual(full_res.commission, Decimal("8.95"))
        self.assertEqual(full_res.regulatory_fee, Decimal("0"))
        self.assertEqual(full_res.stamp_duty, Decimal("20.79"))
        self.assertEqual(full_res.transfer_fee, Decimal("0.42"))
        self.assertEqual(full_res.total, Decimal("30.16"))

        # 2. 长江净佣模式（commission_includes_regulatory=False）：额外单收规费 0.0541‰（经手0.0341‰+证管0.02‰）
        net_profile = FeeProfile(
            stock_commission_rate=Decimal("0.0001613"),
            stock_min_commission=Decimal("5.00"),
            regulatory_fee_rate=Decimal("0.0000541"),
            commission_includes_regulatory=False,
        )
        net_res = estimate_trade_fee(
            price=Decimal("100.00"),
            quantity=100,
            side=TradeSide.BUY,
            security_type=SecurityType.STOCK,
            fee_profile=net_profile,
        )
        # 10,000 元买入：净佣最低 5.00 + 规费 0.54 + 过户费 0.10 = 5.64
        self.assertEqual(net_res.commission, Decimal("5.00"))
        self.assertEqual(net_res.regulatory_fee, Decimal("0.54"))
        self.assertEqual(net_res.transfer_fee, Decimal("0.10"))
        self.assertEqual(net_res.total, Decimal("5.64"))


if __name__ == "__main__":
    unittest.main()
