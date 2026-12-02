"""A 股与场内 ETF 交易税费自动估算器。

职责：按 FeeProfile 与标的类型计算佣金（含最低佣金约束）、过户费和卖出印花税。
边界：纯函数计算，统一采用 Decimal 并保留 2 位小数（分），不依赖外部服务。
"""

from decimal import Decimal, ROUND_HALF_UP

from carputer_stock.domain.models import FeeBreakdown, FeeProfile, TradeSide, ZERO
from carputer_stock.domain.symbol import SecurityType


_CENT = Decimal("0.01")


def _quantize_cent(amount: Decimal) -> Decimal:
    """将金额按四舍五入规整到分（0.01 元）。"""
    return amount.quantize(_CENT, rounding=ROUND_HALF_UP)


def estimate_trade_fee(
    price: Decimal,
    quantity: int,
    side: TradeSide,
    security_type: SecurityType,
    fee_profile: FeeProfile,
) -> FeeBreakdown:
    """估算单笔 A 股股票或场内 ETF 交易的佣金、印花税与过户费。

    Args:
        price: 成交单价（元，必须 > 0）。
        quantity: 成交股数（正整数）。
        side: 成交方向（BUY 或 SELL）。
        security_type: 标的类型（STOCK 或 ETF；ETF 免印花税与过户费）。
        fee_profile: 券商费率模板。

    Returns:
        精确到分的 FeeBreakdown 对象。

    Raises:
        ValueError: 价格或股数非法。
    """
    if price <= ZERO:
        raise ValueError("成交价格必须大于 0")

    if quantity <= 0:
        raise ValueError("成交股数必须为正整数")

    gross_amount = price * Decimal(quantity)

    if security_type == SecurityType.ETF:
        raw_commission = _quantize_cent(gross_amount * fee_profile.etf_commission_rate)
        commission = max(raw_commission, _quantize_cent(fee_profile.etf_min_commission))
        return FeeBreakdown(commission=commission, stamp_duty=ZERO, transfer_fee=ZERO, regulatory_fee=ZERO)

    raw_commission = _quantize_cent(gross_amount * fee_profile.stock_commission_rate)
    commission = max(raw_commission, _quantize_cent(fee_profile.stock_min_commission))

    # 净佣模式下，交易所经手费(0.0341‰)与证管费(0.02‰)合并为规费单独收取；全佣模式已含在佣金内
    regulatory_fee = ZERO
    if not fee_profile.commission_includes_regulatory and fee_profile.regulatory_fee_rate > ZERO:
        regulatory_fee = _quantize_cent(gross_amount * fee_profile.regulatory_fee_rate)

    transfer_fee = _quantize_cent(gross_amount * fee_profile.transfer_fee_rate)
    stamp_duty = ZERO
    if side == TradeSide.SELL:
        stamp_duty = _quantize_cent(gross_amount * fee_profile.stamp_duty_rate)

    return FeeBreakdown(
        commission=commission,
        stamp_duty=stamp_duty,
        transfer_fee=transfer_fee,
        regulatory_fee=regulatory_fee,
    )
