"""领域模型与跨层稳定契约对象（DTO / Snapshot / Result）。

职责：定义持久化账本结构、行情模型、只读展示快照与结构化错误返回。
边界：仅包含数据结构与序列化/反序列化校验辅助；不执行磁盘读写或网络访问。
"""

from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import date, time
from enum import Enum
import re
from typing import Generic, TypeVar

from carputer_stock.domain.market_hours import MarketSessionState
from carputer_stock.domain.symbol import SecurityType, normalize_symbol


LEDGER_SCHEMA_VERSION = 1
ZERO = Decimal("0")
T = TypeVar("T")


def to_decimal(value: object, field_name: str) -> Decimal:
    """将字符串/数字安全转换为 Decimal，拒绝 NaN/Inf/非数值。

    Args:
        value: 待解析值。
        field_name: 字段名，用于构造可定位的错误提示。

    Returns:
        合法有限 Decimal 值。

    Raises:
        ValueError: 输入无法解析或不是有限数值。
    """
    if isinstance(value, bool):
        raise ValueError(f"字段 {field_name} 不能为布尔值")

    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError) as exc:
        raise ValueError(f"字段 {field_name} 不是合法数字: {value!r}") from exc

    if not parsed.is_finite():
        raise ValueError(f"字段 {field_name} 必须为有限数字: {value!r}")

    return parsed


class TradeSide(str, Enum):
    """成交方向枚举。"""

    BUY = "BUY"
    SELL = "SELL"


class SyncHealthState(str, Enum):
    """行情链路同步状态（与市场业务交易时段独立，遵循附录 A.5）。"""

    INIT = "INIT"
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    OFFLINE = "OFFLINE"


class UiStyle(str, Enum):
    """CardputerZero 屏幕视觉风格枚举。"""

    TERMINAL = "terminal"
    PIXEL = "pixel"


class ChartPeriod(str, Enum):
    """个股走势图周期枚举（支持 A 股分时与多周期前复权 K 线）。"""

    INTRADAY = "intraday"
    M5 = "5m"
    M15 = "15m"
    M30 = "30m"
    M60 = "60m"
    D1 = "1D"
    W1 = "1W"
    MN1 = "1M"


CHART_PERIOD_ORDER: tuple[ChartPeriod, ...] = (
    ChartPeriod.INTRADAY,
    ChartPeriod.D1,
    ChartPeriod.W1,
    ChartPeriod.MN1,
    ChartPeriod.M5,
    ChartPeriod.M15,
    ChartPeriod.M30,
    ChartPeriod.M60,
)

_CHART_PERIOD_LABELS: dict[ChartPeriod, str] = {
    ChartPeriod.INTRADAY: "分时",
    ChartPeriod.M5: "5m",
    ChartPeriod.M15: "15m",
    ChartPeriod.M30: "30m",
    ChartPeriod.M60: "60m",
    ChartPeriod.D1: "日K",
    ChartPeriod.W1: "周K",
    ChartPeriod.MN1: "月K",
}

_CHART_PERIOD_ALIASES: dict[str, ChartPeriod] = {
    "intraday": ChartPeriod.INTRADAY,
    "min": ChartPeriod.INTRADAY,
    "minute": ChartPeriod.INTRADAY,
    "分时": ChartPeriod.INTRADAY,
    "5m": ChartPeriod.M5,
    "m5": ChartPeriod.M5,
    "15m": ChartPeriod.M15,
    "m15": ChartPeriod.M15,
    "30m": ChartPeriod.M30,
    "m30": ChartPeriod.M30,
    "60m": ChartPeriod.M60,
    "m60": ChartPeriod.M60,
    "1h": ChartPeriod.M60,
    "1d": ChartPeriod.D1,
    "d1": ChartPeriod.D1,
    "day": ChartPeriod.D1,
    "日k": ChartPeriod.D1,
    "1w": ChartPeriod.W1,
    "w1": ChartPeriod.W1,
    "week": ChartPeriod.W1,
    "周k": ChartPeriod.W1,
    "1m": ChartPeriod.MN1,
    "mn1": ChartPeriod.MN1,
    "month": ChartPeriod.MN1,
    "月k": ChartPeriod.MN1,
}


def chart_period_label(period: ChartPeriod) -> str:
    """返回图表周期的紧凑中文/英文短标签。"""
    return _CHART_PERIOD_LABELS[period]


def normalize_chart_period(raw_value: object, default: ChartPeriod = ChartPeriod.INTRADAY) -> ChartPeriod:
    """将用户输入或配置值规范化为 ChartPeriod；无法识别时回退默认值。"""
    if isinstance(raw_value, ChartPeriod):
        return raw_value

    raw_text = str(raw_value or "").strip()
    if not raw_text:
        return default

    for period in CHART_PERIOD_ORDER:
        if raw_text == period.value:
            return period

    return _CHART_PERIOD_ALIASES.get(raw_text.lower(), default)


def normalize_ui_style(raw_value: object, default: str = UiStyle.TERMINAL.value) -> str:
    """将视觉风格配置值规范化为 'terminal' 或 'pixel'。"""
    cleaned = str(raw_value or "").strip().lower()
    if cleaned in (UiStyle.TERMINAL.value, UiStyle.PIXEL.value):
        return cleaned

    return default


@dataclass(frozen=True)
class Result(Generic[T]):
    """跨模块统一结构化结果契约。"""

    ok: bool
    value: T | None = None
    error_code: str = ""
    message: str = ""

    @classmethod
    def success(cls, value: T) -> "Result[T]":
        """构造成功结果。"""
        return cls(ok=True, value=value)

    @classmethod
    def failure(cls, error_code: str, message: str) -> "Result[T]":
        """构造含稳定错误码与诊断信息的失败结果。"""
        return cls(ok=False, value=None, error_code=error_code, message=message)


@dataclass(frozen=True)
class FeeProfile:
    """用户券商费率模板（参考长江证券 2025-07-04 费用公示）。

    说明：
    - 默认全佣模式（commission_includes_regulatory=True）：佣金已含经手费(0.0341‰)与证管费(0.02‰)；
    - 若券商采用净佣模式（commission_includes_regulatory=False）：另加收 regulatory_fee_rate(默认 0.0000541)；
    - 股票双向过户费 0.001%(0.00001)、卖出印花税 0.05%(0.0005)；ETF 免印花税与过户费。
    """

    stock_commission_rate: Decimal = Decimal("0.0002154")
    stock_min_commission: Decimal = Decimal("5.00")
    etf_commission_rate: Decimal = Decimal("0.0002154")
    etf_min_commission: Decimal = Decimal("5.00")
    stamp_duty_rate: Decimal = Decimal("0.00050")
    transfer_fee_rate: Decimal = Decimal("0.00001")
    regulatory_fee_rate: Decimal = Decimal("0.0000541")
    commission_includes_regulatory: bool = True

    def to_dict(self) -> dict[str, object]:
        """序列化为字符串保留精度的字典。"""
        return {
            "stock_commission_rate": str(self.stock_commission_rate),
            "stock_min_commission": str(self.stock_min_commission),
            "etf_commission_rate": str(self.etf_commission_rate),
            "etf_min_commission": str(self.etf_min_commission),
            "stamp_duty_rate": str(self.stamp_duty_rate),
            "transfer_fee_rate": str(self.transfer_fee_rate),
            "regulatory_fee_rate": str(self.regulatory_fee_rate),
            "commission_includes_regulatory": self.commission_includes_regulatory,
        }

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "FeeProfile":
        """从字典校验构造 FeeProfile。"""
        default_profile = cls()
        stock_rate = to_decimal(
            raw_data.get("stock_commission_rate", default_profile.stock_commission_rate),
            "stock_commission_rate",
        )
        stock_min = to_decimal(
            raw_data.get("stock_min_commission", default_profile.stock_min_commission),
            "stock_min_commission",
        )
        etf_rate = to_decimal(
            raw_data.get("etf_commission_rate", default_profile.etf_commission_rate),
            "etf_commission_rate",
        )
        etf_min = to_decimal(
            raw_data.get("etf_min_commission", default_profile.etf_min_commission),
            "etf_min_commission",
        )
        stamp_rate = to_decimal(
            raw_data.get("stamp_duty_rate", default_profile.stamp_duty_rate),
            "stamp_duty_rate",
        )
        transfer_rate = to_decimal(
            raw_data.get("transfer_fee_rate", default_profile.transfer_fee_rate),
            "transfer_fee_rate",
        )
        regulatory_rate = to_decimal(
            raw_data.get("regulatory_fee_rate", default_profile.regulatory_fee_rate),
            "regulatory_fee_rate",
        )
        raw_incl = raw_data.get(
            "commission_includes_regulatory",
            default_profile.commission_includes_regulatory,
        )
        if isinstance(raw_incl, str):
            includes_regulatory = raw_incl.strip().lower() not in ("false", "0", "no")
        else:
            includes_regulatory = bool(raw_incl)

        for field_name, field_value in (
            ("stock_commission_rate", stock_rate),
            ("stock_min_commission", stock_min),
            ("etf_commission_rate", etf_rate),
            ("etf_min_commission", etf_min),
            ("stamp_duty_rate", stamp_rate),
            ("transfer_fee_rate", transfer_rate),
            ("regulatory_fee_rate", regulatory_rate),
        ):
            if field_value < ZERO:
                raise ValueError(f"费率字段 {field_name} 不能为负数")

        return cls(
            stock_commission_rate=stock_rate,
            stock_min_commission=stock_min,
            etf_commission_rate=etf_rate,
            etf_min_commission=etf_min,
            stamp_duty_rate=stamp_rate,
            transfer_fee_rate=transfer_rate,
            regulatory_fee_rate=regulatory_rate,
            commission_includes_regulatory=includes_regulatory,
        )


@dataclass(frozen=True)
class FeeBreakdown:
    """单笔成交的税费估算明细。"""

    commission: Decimal
    stamp_duty: Decimal
    transfer_fee: Decimal
    regulatory_fee: Decimal = ZERO

    @property
    def total(self) -> Decimal:
        """总费用（元）。"""
        return self.commission + self.regulatory_fee + self.stamp_duty + self.transfer_fee


@dataclass
class AccountState:
    """资金账户状态（持久化于 ledger.json）。"""

    cash_available: Decimal = ZERO
    cash_frozen: Decimal = ZERO
    prev_close_total_asset: Decimal = ZERO
    net_cash_transfer_today: Decimal = ZERO
    archived_realized_pnl: Decimal = ZERO
    nav_shares: Decimal = ZERO

    def to_dict(self) -> dict[str, str]:
        """序列化为字典。"""
        return {
            "cash_available": str(self.cash_available),
            "cash_frozen": str(self.cash_frozen),
            "prev_close_total_asset": str(self.prev_close_total_asset),
            "net_cash_transfer_today": str(self.net_cash_transfer_today),
            "archived_realized_pnl": str(self.archived_realized_pnl),
            "nav_shares": str(self.nav_shares),
        }

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "AccountState":
        """从字典校验构造 AccountState。"""
        cash_available = to_decimal(raw_data.get("cash_available", "0"), "cash_available")
        cash_frozen = to_decimal(raw_data.get("cash_frozen", "0"), "cash_frozen")
        prev_close_total_asset = to_decimal(
            raw_data.get("prev_close_total_asset", "0"),
            "prev_close_total_asset",
        )
        net_cash_transfer_today = to_decimal(
            raw_data.get("net_cash_transfer_today", "0"),
            "net_cash_transfer_today",
        )
        archived_realized_pnl = to_decimal(
            raw_data.get("archived_realized_pnl", "0"),
            "archived_realized_pnl",
        )
        nav_shares = to_decimal(raw_data.get("nav_shares", "0"), "nav_shares")

        if cash_frozen < ZERO:
            raise ValueError("冻结资金不能为负数")

        if prev_close_total_asset < ZERO:
            raise ValueError("昨日收盘基准总资产不能为负数")

        if nav_shares < ZERO:
            raise ValueError("账户净值份额不能为负数")

        return cls(
            cash_available=cash_available,
            cash_frozen=cash_frozen,
            prev_close_total_asset=prev_close_total_asset,
            net_cash_transfer_today=net_cash_transfer_today,
            archived_realized_pnl=archived_realized_pnl,
            nav_shares=nav_shares,
        )


@dataclass
class PositionRecord:
    """单只标的的本地账本持仓记录。

    说明：
    - avg_cost_price 采用移动加权平均成本（买入加权更新，减仓不变）。
    - realized_pnl_cum 独立记录累计卖出落袋盈亏。
    - net_invested_amount 记录建仓至今净投入资金，用于计算参考摊薄保本价。
    """

    symbol: str
    name: str
    security_type: SecurityType
    quantity: int
    avg_cost_price: Decimal
    realized_pnl_cum: Decimal = ZERO
    net_invested_amount: Decimal = ZERO
    prev_close_quantity: int = 0

    def to_dict(self) -> dict[str, object]:
        """序列化为持久化字典。"""
        return {
            "symbol": self.symbol,
            "name": self.name,
            "security_type": self.security_type.value,
            "quantity": self.quantity,
            "avg_cost_price": str(self.avg_cost_price),
            "realized_pnl_cum": str(self.realized_pnl_cum),
            "net_invested_amount": str(self.net_invested_amount),
            "prev_close_quantity": self.prev_close_quantity,
        }

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "PositionRecord":
        """从字典校验构造 PositionRecord。"""
        symbol = str(raw_data.get("symbol", "")).strip()
        if not symbol:
            raise ValueError("持仓记录缺少 symbol")

        name = str(raw_data.get("name", "")).strip() or symbol
        raw_type = str(raw_data.get("security_type", SecurityType.STOCK.value)).strip().upper()
        security_type = SecurityType(raw_type)

        raw_qty = raw_data.get("quantity", 0)
        if not isinstance(raw_qty, int) or isinstance(raw_qty, bool) or raw_qty < 0:
            raise ValueError(f"持仓股数必须为非负整数: {raw_qty!r}")

        raw_prev_qty = raw_data.get("prev_close_quantity", raw_qty)
        if not isinstance(raw_prev_qty, int) or isinstance(raw_prev_qty, bool) or raw_prev_qty < 0:
            raise ValueError(f"昨仓股数必须为非负整数: {raw_prev_qty!r}")

        avg_cost_price = to_decimal(raw_data.get("avg_cost_price", "0"), "avg_cost_price")
        if avg_cost_price < ZERO:
            raise ValueError("持仓均价不能为负数")

        realized_pnl_cum = to_decimal(raw_data.get("realized_pnl_cum", "0"), "realized_pnl_cum")
        default_net_invested = avg_cost_price * Decimal(raw_qty)
        net_invested_amount = to_decimal(
            raw_data.get("net_invested_amount", default_net_invested),
            "net_invested_amount",
        )

        return cls(
            symbol=symbol,
            name=name,
            security_type=security_type,
            quantity=raw_qty,
            avg_cost_price=avg_cost_price,
            realized_pnl_cum=realized_pnl_cum,
            net_invested_amount=net_invested_amount,
            prev_close_quantity=raw_prev_qty,
        )


def normalize_execution_time(value: object) -> str:
    """只接受用户明确提供的本地成交时刻；空值表示未知，不从记账时间推断。"""
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{2}:[0-9]{2}(:[0-9]{2})?", value):
        raise ValueError("实际成交时间应为 HH:MM 或 HH:MM:SS")
    try:
        time.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("实际成交时间超出有效范围") from exc
    return value


@dataclass(frozen=True)
class TradeRecord:
    """单笔买卖成交流水记录。"""

    trade_date: str
    symbol: str
    side: TradeSide
    quantity: int
    price: Decimal
    fee_total: Decimal
    fee_is_estimated: bool
    timestamp: str
    name: str = ""
    execution_time: str = ""

    def to_dict(self) -> dict[str, object]:
        """序列化为持久化字典。"""
        return {
            "trade_date": self.trade_date,
            "symbol": self.symbol,
            "name": self.name,
            "side": self.side.value,
            "quantity": self.quantity,
            "price": str(self.price),
            "fee_total": str(self.fee_total),
            "fee_is_estimated": self.fee_is_estimated,
            "timestamp": self.timestamp,
            "execution_time": self.execution_time,
        }

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "TradeRecord":
        """从字典校验构造 TradeRecord。"""
        trade_date = str(raw_data.get("trade_date", "")).strip()
        symbol = str(raw_data.get("symbol", "")).strip()
        name = str(raw_data.get("name", "")).strip()
        side = TradeSide(str(raw_data.get("side", "")).strip().upper())

        raw_qty = raw_data.get("quantity", 0)
        if not isinstance(raw_qty, int) or isinstance(raw_qty, bool) or raw_qty <= 0:
            raise ValueError(f"成交股数必须为正整数: {raw_qty!r}")

        price = to_decimal(raw_data.get("price", "0"), "price")
        if price <= ZERO:
            raise ValueError("成交价格必须大于 0")

        fee_total = to_decimal(raw_data.get("fee_total", "0"), "fee_total")
        if fee_total < ZERO:
            raise ValueError("成交费用不能为负数")

        fee_is_estimated = bool(raw_data.get("fee_is_estimated", True))
        timestamp = str(raw_data.get("timestamp", "")).strip()

        return cls(
            trade_date=trade_date,
            symbol=symbol,
            side=side,
            quantity=raw_qty,
            price=price,
            fee_total=fee_total,
            fee_is_estimated=fee_is_estimated,
            timestamp=timestamp,
            execution_time=normalize_execution_time(raw_data.get("execution_time")),
            name=name,
        )


@dataclass(frozen=True)
class CashTransferRecord:
    """单笔银证转账（转入/转出）流水记录。"""

    transfer_date: str
    direction: str
    amount: Decimal
    timestamp: str
    note: str = ""

    @property
    def signed_amount(self) -> Decimal:
        """带符号转账金额（转入为正，转出为负）。"""
        return self.amount if self.direction == "CASH_IN" else -self.amount

    def to_dict(self) -> dict[str, object]:
        """序列化为持久化字典。"""
        return {
            "transfer_date": self.transfer_date,
            "direction": self.direction,
            "amount": str(self.amount),
            "timestamp": self.timestamp,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "CashTransferRecord":
        """从字典校验构造 CashTransferRecord。"""
        transfer_date = str(raw_data.get("transfer_date", "")).strip()
        direction = str(raw_data.get("direction", "")).strip().upper()
        if direction not in ("CASH_IN", "CASH_OUT"):
            raise ValueError(f"银证转账方向非法: {direction!r}")

        amount = abs(to_decimal(raw_data.get("amount", "0"), "amount"))
        if amount <= ZERO:
            raise ValueError("银证转账金额必须大于 0")

        timestamp = str(raw_data.get("timestamp", "")).strip()
        note = str(raw_data.get("note", "")).strip()
        return cls(
            transfer_date=transfer_date,
            direction=direction,
            amount=amount,
            timestamp=timestamp,
            note=note,
        )


_DAILY_PNL_MONEY_PREC = Decimal("0.01")
_DAILY_PNL_RATE_PREC = Decimal("0.000001")
_VALID_DAILY_PNL_SOURCES = frozenset({"auto", "backfill", "manual", "live"})


def normalize_iso_date(raw_value: object, field_name: str = "trading_date") -> str:
    """校验并规范化 YYYY-MM-DD 日期字符串。"""
    text = str(raw_value or "").strip()
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise ValueError(f"{field_name} 须为 YYYY-MM-DD 格式: {raw_value!r}")
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field_name} 不是有效日期: {raw_value!r}") from exc
    return parsed.isoformat()


@dataclass(frozen=True)
class DailyPnlRecord:
    """单个交易日的账户盈亏金额与收益率持久化记录。

    source 取值：
    - auto: 收盘/跨日时由后台根据实时行情自动记录；
    - backfill: 根据历史成交、转账与前复权日 K 线回溯推算；
    - manual: 用户手动补录或校准（自动记录与回填均不覆盖手动记录）；
    - live: 仅用于当日实时快照内存叠层展示，不写入持久化表。
    """

    trading_date: str
    daily_pnl: Decimal
    daily_pnl_rate: Decimal
    total_asset: Decimal = ZERO
    prev_close_total_asset: Decimal = ZERO
    net_cash_transfer: Decimal = ZERO
    source: str = "auto"
    note: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, object]:
        """序列化为 JSON 兼容字典（保留固定精度字符串）。"""
        return {
            "trading_date": self.trading_date,
            "daily_pnl": str(self.daily_pnl.quantize(_DAILY_PNL_MONEY_PREC, rounding=ROUND_HALF_UP)),
            "daily_pnl_rate": str(self.daily_pnl_rate.quantize(_DAILY_PNL_RATE_PREC, rounding=ROUND_HALF_UP)),
            "total_asset": str(self.total_asset.quantize(_DAILY_PNL_MONEY_PREC, rounding=ROUND_HALF_UP)),
            "prev_close_total_asset": str(
                self.prev_close_total_asset.quantize(_DAILY_PNL_MONEY_PREC, rounding=ROUND_HALF_UP)
            ),
            "net_cash_transfer": str(self.net_cash_transfer.quantize(_DAILY_PNL_MONEY_PREC, rounding=ROUND_HALF_UP)),
            "source": self.source,
            "note": self.note,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "DailyPnlRecord":
        """从字典校验并构造 DailyPnlRecord。"""
        if not isinstance(raw_data, dict):
            raise ValueError("每日盈亏记录必须为对象")

        trading_date = normalize_iso_date(raw_data.get("trading_date"), "trading_date")
        daily_pnl = to_decimal(raw_data.get("daily_pnl", "0"), "daily_pnl").quantize(
            _DAILY_PNL_MONEY_PREC, rounding=ROUND_HALF_UP
        )
        daily_pnl_rate = to_decimal(raw_data.get("daily_pnl_rate", "0"), "daily_pnl_rate").quantize(
            _DAILY_PNL_RATE_PREC, rounding=ROUND_HALF_UP
        )
        total_asset = to_decimal(raw_data.get("total_asset", "0"), "total_asset").quantize(
            _DAILY_PNL_MONEY_PREC, rounding=ROUND_HALF_UP
        )
        prev_close_total_asset = to_decimal(
            raw_data.get("prev_close_total_asset", "0"),
            "prev_close_total_asset",
        ).quantize(_DAILY_PNL_MONEY_PREC, rounding=ROUND_HALF_UP)
        net_cash_transfer = to_decimal(
            raw_data.get("net_cash_transfer", "0"),
            "net_cash_transfer",
        ).quantize(_DAILY_PNL_MONEY_PREC, rounding=ROUND_HALF_UP)

        if total_asset < ZERO:
            raise ValueError("收盘总资产不能为负数")
        if prev_close_total_asset < ZERO:
            raise ValueError("昨日收盘总资产不能为负数")

        source = str(raw_data.get("source", "auto") or "auto").strip().lower()
        if source not in _VALID_DAILY_PNL_SOURCES:
            raise ValueError(f"不支持的每日盈亏来源: {source!r}")

        note = str(raw_data.get("note", "") or "").strip()[:120]
        updated_at = str(raw_data.get("updated_at", "") or "").strip()
        return cls(
            trading_date=trading_date,
            daily_pnl=daily_pnl,
            daily_pnl_rate=daily_pnl_rate,
            total_asset=total_asset,
            prev_close_total_asset=prev_close_total_asset,
            net_cash_transfer=net_cash_transfer,
            source=source,
            note=note,
            updated_at=updated_at,
        )


def _parse_bool_flag(raw_value: object, default_value: bool) -> bool:
    """安全解析布尔字段，兼容 JSON 布尔与表单字符串。"""
    if raw_value is None:
        return default_value
    if isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, str):
        return raw_value.strip().lower() not in ("false", "0", "no", "")
    return bool(raw_value)


def normalize_hhmm(raw_value: object, field_name: str) -> str:
    """校验并规范化 24 小时制时刻字符串（如 '9:10' -> '09:10'）。"""
    text = str(raw_value).strip()
    parts = text.split(":")
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise ValueError(f"{field_name} 须为 HH:MM 格式（如 09:10）")

    hour = int(parts[0])
    minute = int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"{field_name} 超出 00:00~23:59 范围: {text!r}")

    return f"{hour:02d}:{minute:02d}"


@dataclass(frozen=True)
class RuntimeSettings:
    """可通过局域网 Web 热更新的运行策略配置（行情轮询、自动息屏、界面风格与图表默认项）。"""

    trading_poll_seconds: float = 3.0
    idle_poll_seconds: float = 60.0
    backlight_takeover: bool = False
    backlight_active_percent: int = 80
    backlight_dim_percent: int = 15
    backlight_idle_timeout_seconds: int = 300
    screen_off_idle_seconds: int = 0
    screen_schedule_enabled: bool = False
    screen_wake_time: str = "09:10"
    screen_sleep_time: str = "15:30"
    screen_schedule_trading_days_only: bool = True
    screen_schedule_keep_on: bool = True
    zeropower_takeover: bool = True
    ui_style: str = UiStyle.TERMINAL.value
    chart_default_period: str = ChartPeriod.INTRADAY.value
    chart_show_ma: bool = True
    chart_show_cost_line: bool = True

    def has_screen_power_control(self) -> bool:
        """判断是否启用了任意一项应用内屏幕省电或定时开关屏规则。"""
        return (
            self.screen_schedule_enabled
            or self.screen_off_idle_seconds > 0
            or self.backlight_takeover
        )

    def to_dict(self) -> dict[str, object]:
        """序列化为 JSON 兼容字典。"""
        return {
            "trading_poll_seconds": self.trading_poll_seconds,
            "idle_poll_seconds": self.idle_poll_seconds,
            "backlight_takeover": self.backlight_takeover,
            "backlight_active_percent": self.backlight_active_percent,
            "backlight_dim_percent": self.backlight_dim_percent,
            "backlight_idle_timeout_seconds": self.backlight_idle_timeout_seconds,
            "screen_off_idle_seconds": self.screen_off_idle_seconds,
            "screen_schedule_enabled": self.screen_schedule_enabled,
            "screen_wake_time": self.screen_wake_time,
            "screen_sleep_time": self.screen_sleep_time,
            "screen_schedule_trading_days_only": self.screen_schedule_trading_days_only,
            "screen_schedule_keep_on": self.screen_schedule_keep_on,
            "zeropower_takeover": self.zeropower_takeover,
            "ui_style": self.ui_style,
            "chart_default_period": self.chart_default_period,
            "chart_show_ma": self.chart_show_ma,
            "chart_show_cost_line": self.chart_show_cost_line,
        }

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "RuntimeSettings":
        """从字典校验构造 RuntimeSettings，拒绝越界参数并兼容旧版配置缺省字段。"""
        default = cls()
        trading_poll = float(
            to_decimal(
                raw_data.get("trading_poll_seconds", default.trading_poll_seconds),
                "trading_poll_seconds",
            )
        )
        idle_poll = float(
            to_decimal(
                raw_data.get("idle_poll_seconds", default.idle_poll_seconds),
                "idle_poll_seconds",
            )
        )

        if not (1.0 <= trading_poll <= 60.0):
            raise ValueError("盘中刷新间隔须在 1.0~60.0 秒之间")

        if not (5.0 <= idle_poll <= 600.0):
            raise ValueError("休市刷新间隔须在 5.0~600.0 秒之间")

        takeover = _parse_bool_flag(raw_data.get("backlight_takeover"), default.backlight_takeover)
        active_pct = int(
            to_decimal(
                raw_data.get("backlight_active_percent", default.backlight_active_percent),
                "backlight_active_percent",
            )
        )
        dim_pct = int(
            to_decimal(
                raw_data.get("backlight_dim_percent", default.backlight_dim_percent),
                "backlight_dim_percent",
            )
        )
        timeout_sec = int(
            to_decimal(
                raw_data.get("backlight_idle_timeout_seconds", default.backlight_idle_timeout_seconds),
                "backlight_idle_timeout_seconds",
            )
        )
        screen_off_sec = int(
            to_decimal(
                raw_data.get("screen_off_idle_seconds", default.screen_off_idle_seconds),
                "screen_off_idle_seconds",
            )
        )
        schedule_enabled = _parse_bool_flag(
            raw_data.get("screen_schedule_enabled"),
            default.screen_schedule_enabled,
        )
        wake_time = normalize_hhmm(
            raw_data.get("screen_wake_time", default.screen_wake_time),
            "screen_wake_time",
        )
        sleep_time = normalize_hhmm(
            raw_data.get("screen_sleep_time", default.screen_sleep_time),
            "screen_sleep_time",
        )
        trading_days_only = _parse_bool_flag(
            raw_data.get("screen_schedule_trading_days_only"),
            default.screen_schedule_trading_days_only,
        )
        schedule_keep_on = _parse_bool_flag(
            raw_data.get("screen_schedule_keep_on"),
            default.screen_schedule_keep_on,
        )
        zeropower_takeover = _parse_bool_flag(
            raw_data.get("zeropower_takeover"),
            default.zeropower_takeover,
        )

        raw_ui_style = raw_data.get("ui_style", default.ui_style)
        ui_style_clean = str(raw_ui_style).strip().lower() if raw_ui_style is not None else default.ui_style
        if ui_style_clean not in (UiStyle.TERMINAL.value, UiStyle.PIXEL.value):
            raise ValueError("界面风格仅支持 terminal（像素终端风）或 pixel（纯正点阵像素风）")

        raw_period = raw_data.get("chart_default_period", default.chart_default_period)
        chart_default_period = normalize_chart_period(raw_period, default=ChartPeriod.INTRADAY).value
        chart_show_ma = _parse_bool_flag(raw_data.get("chart_show_ma"), default.chart_show_ma)
        chart_show_cost_line = _parse_bool_flag(
            raw_data.get("chart_show_cost_line"),
            default.chart_show_cost_line,
        )

        if not (10 <= active_pct <= 100):
            raise ValueError("正常背光亮度须在 10~100 之间")

        if not (0 <= dim_pct <= 100):
            raise ValueError("调暗背光亮度须在 0~100 之间")

        if not (10 <= timeout_sec <= 3600):
            raise ValueError("自动调暗超时须在 10~3600 秒之间")

        if screen_off_sec != 0 and not (30 <= screen_off_sec <= 86400):
            raise ValueError("无操作自动息屏时长须为 0（关闭）或 30~86400 秒之间")

        if wake_time == sleep_time:
            raise ValueError("定时亮屏与定时息屏时间不能相同")

        return cls(
            trading_poll_seconds=round(trading_poll, 1),
            idle_poll_seconds=round(idle_poll, 1),
            backlight_takeover=takeover,
            backlight_active_percent=active_pct,
            backlight_dim_percent=dim_pct,
            backlight_idle_timeout_seconds=timeout_sec,
            screen_off_idle_seconds=screen_off_sec,
            screen_schedule_enabled=schedule_enabled,
            screen_wake_time=wake_time,
            screen_sleep_time=sleep_time,
            screen_schedule_trading_days_only=trading_days_only,
            screen_schedule_keep_on=schedule_keep_on,
            zeropower_takeover=zeropower_takeover,
            ui_style=ui_style_clean,
            chart_default_period=chart_default_period,
            chart_show_ma=chart_show_ma,
            chart_show_cost_line=chart_show_cost_line,
        )


@dataclass(frozen=True)
class WatchlistItem:
    """自选股条目（独立于持仓，不要求已持有该标的）。"""

    symbol: str
    name: str
    security_type: SecurityType
    note: str = ""

    def to_dict(self) -> dict[str, str]:
        """序列化为字典。"""
        return {
            "symbol": self.symbol,
            "name": self.name,
            "security_type": self.security_type.value,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "WatchlistItem":
        """从字典校验构造 WatchlistItem。"""
        symbol = str(raw_data.get("symbol", "")).strip()
        if not symbol:
            raise ValueError("自选股条目缺少 symbol")

        name = str(raw_data.get("name", "")).strip() or symbol
        raw_type = str(raw_data.get("security_type", SecurityType.STOCK.value)).strip().upper()
        security_type = SecurityType(raw_type)
        note = str(raw_data.get("note", "")).strip()
        return cls(symbol=symbol, name=name, security_type=security_type, note=note)


@dataclass
class WatchlistGroup:
    """自选股分组（支持按题材/策略自由分组管理）。"""

    group_id: str
    name: str
    items: list[WatchlistItem] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        """序列化为字典。"""
        return {
            "group_id": self.group_id,
            "name": self.name,
            "items": [item.to_dict() for item in self.items],
        }

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "WatchlistGroup":
        """从字典校验构造 WatchlistGroup。"""
        group_id = str(raw_data.get("group_id", "")).strip()
        name = str(raw_data.get("name", "")).strip()
        if not group_id or not name:
            raise ValueError("自选分组缺少 group_id 或 name")

        raw_items = raw_data.get("items", [])
        if not isinstance(raw_items, list):
            raise ValueError("自选分组 items 必须为数组")

        items: list[WatchlistItem] = []
        seen: set[str] = set()
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            item = WatchlistItem.from_dict(entry)
            if item.symbol in seen:
                continue
            seen.add(item.symbol)
            items.append(item)

        return cls(group_id=group_id, name=name, items=items)


def _default_watchlist_groups() -> list[WatchlistGroup]:
    """返回包含默认自选组的初始列表。"""
    return [WatchlistGroup(group_id="default", name="默认自选", items=[])]


_MONITOR_SOURCE_MODES = frozenset({"positions", "watchlist_group", "custom"})
_MAX_MONITOR_PRESETS = 10
_MAX_MONITOR_TILES = 24
_MAX_MONITOR_ROWS = 5
_MAX_MONITOR_COLS = 6
_MAX_MONITOR_ORDER = _MAX_MONITOR_ROWS * _MAX_MONITOR_COLS


def _parse_monitor_tile_order(raw_order: object) -> tuple[str, ...]:
    """按输入顺序规范化并去重，保留最大布局可展示的标的。"""
    if not isinstance(raw_order, list):
        raise ValueError("监控格排序必须为股票代码数组")
    if len(raw_order) > _MAX_MONITOR_ORDER:
        raise ValueError(f"监控格排序最多包含 {_MAX_MONITOR_ORDER} 只标的")
    if any(not isinstance(code, str) for code in raw_order):
        raise ValueError("监控格排序必须为股票代码数组")
    return tuple(dict.fromkeys(normalize_symbol(code) for code in raw_order))


@dataclass(frozen=True)
class MonitorTileConfig:
    """实时监控墙单个自定义走势格配置契约。"""

    symbol: str
    period: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, str]:
        """序列化为 JSON 兼容字典。"""
        return {
            "symbol": self.symbol,
            "period": self.period,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "MonitorTileConfig":
        """从字典校验并构造 MonitorTileConfig（允许 period 为空表示跟随方案默认周期）。"""
        raw_sym = str(raw_data.get("symbol", "")).strip()
        if not raw_sym:
            raise ValueError("监控格缺少股票代码 symbol")
        norm_sym = normalize_symbol(raw_sym)

        raw_period = str(raw_data.get("period", "")).strip()
        clean_period = ""
        if raw_period:
            clean_period = normalize_chart_period(raw_period, default=ChartPeriod.INTRADAY).value

        note = str(raw_data.get("note", "")).strip()[:40]
        return cls(symbol=norm_sym, period=clean_period, note=note)


def _ordered_monitor_tiles(
    tiles: tuple[MonitorTileConfig, ...],
    order: tuple[str, ...],
) -> tuple[MonitorTileConfig, ...]:
    """按指定代码重排已有卡片，新增或未指定的卡片留在末尾。"""
    remaining = {tile.symbol: tile for tile in tiles}
    ordered = tuple(remaining.pop(symbol) for symbol in order if symbol in remaining)
    return ordered + tuple(remaining.values())


@dataclass(frozen=True)
class MonitorWallPreset:
    """宽屏监控墙方案。自动来源按 tile_order 优先排序，自定义来源按 tiles 的顺序展示。"""

    preset_id: str
    name: str
    source_mode: str = "positions"
    watchlist_group_id: str = "default"
    rows: int = 2
    cols: int = 3
    default_period: str = ChartPeriod.INTRADAY.value
    show_ma: bool = True
    show_cost_line: bool = True
    tiles: tuple[MonitorTileConfig, ...] = ()
    tile_order: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """序列化为 JSON 兼容字典。"""
        return {
            "preset_id": self.preset_id,
            "name": self.name,
            "source_mode": self.source_mode,
            "watchlist_group_id": self.watchlist_group_id,
            "rows": self.rows,
            "cols": self.cols,
            "default_period": self.default_period,
            "show_ma": self.show_ma,
            "show_cost_line": self.show_cost_line,
            "tiles": [tile.to_dict() for tile in self.tiles],
            "tile_order": list(self.tile_order),
        }

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "MonitorWallPreset":
        """从字典校验并构造 MonitorWallPreset，防御性限制行列与标的上限。"""
        preset_id = str(raw_data.get("preset_id", "")).strip()[:48]
        name = str(raw_data.get("name", "")).strip()[:32]
        if not preset_id or not name:
            raise ValueError("监控墙方案缺少 preset_id 或 name")

        source_mode = str(raw_data.get("source_mode", "positions")).strip().lower()
        if source_mode not in _MONITOR_SOURCE_MODES:
            raise ValueError(f"不支持的监控墙数据来源: {source_mode}")

        group_id = str(raw_data.get("watchlist_group_id", "default")).strip()[:48] or "default"

        rows = int(to_decimal(raw_data.get("rows", 2), "rows"))
        cols = int(to_decimal(raw_data.get("cols", 3), "cols"))
        if not (1 <= rows <= _MAX_MONITOR_ROWS):
            raise ValueError(f"监控墙行数须在 1~{_MAX_MONITOR_ROWS} 之间")
        if not (1 <= cols <= _MAX_MONITOR_COLS):
            raise ValueError(f"监控墙列数须在 1~{_MAX_MONITOR_COLS} 之间")

        default_period = normalize_chart_period(
            raw_data.get("default_period", ChartPeriod.INTRADAY.value),
            default=ChartPeriod.INTRADAY,
        ).value
        show_ma = _parse_bool_flag(raw_data.get("show_ma"), True)
        show_cost_line = _parse_bool_flag(raw_data.get("show_cost_line"), True)

        raw_tiles = raw_data.get("tiles", [])
        if not isinstance(raw_tiles, list):
            raise ValueError("监控墙 tiles 必须为数组")

        tiles: list[MonitorTileConfig] = []
        seen_symbols: set[str] = set()
        for entry in raw_tiles:
            if len(tiles) >= _MAX_MONITOR_TILES:
                break
            if isinstance(entry, str):
                tile = MonitorTileConfig.from_dict({"symbol": entry})
            elif isinstance(entry, dict):
                tile = MonitorTileConfig.from_dict(entry)
            else:
                continue
            if tile.symbol in seen_symbols:
                continue
            seen_symbols.add(tile.symbol)
            tiles.append(tile)

        tile_order = _parse_monitor_tile_order(raw_data.get("tile_order", []))

        return cls(
            preset_id=preset_id,
            name=name,
            source_mode=source_mode,
            watchlist_group_id=group_id,
            rows=rows,
            cols=cols,
            default_period=default_period,
            show_ma=show_ma,
            show_cost_line=show_cost_line,
            tiles=tuple(tiles),
            tile_order=tile_order,
        )


def _default_monitor_presets() -> tuple[MonitorWallPreset, ...]:
    """返回面向 16:9 与 21:9 宽屏的默认双套监控墙预设。"""
    return (
        MonitorWallPreset(
            preset_id="preset_positions",
            name="持仓盯盘墙",
            source_mode="positions",
            rows=2,
            cols=3,
            default_period=ChartPeriod.INTRADAY.value,
            show_ma=True,
            show_cost_line=True,
        ),
        MonitorWallPreset(
            preset_id="preset_custom",
            name="自定义观察墙",
            source_mode="custom",
            rows=2,
            cols=4,
            default_period=ChartPeriod.INTRADAY.value,
            show_ma=True,
            show_cost_line=True,
        ),
    )


@dataclass(frozen=True)
class WebMonitorConfig:
    """服务端持久化的 Web 监控墙方案集与宽屏终端风格配置（多端同步）。"""

    active_preset_id: str = "preset_positions"
    web_theme: str = UiStyle.TERMINAL.value
    presets: tuple[MonitorWallPreset, ...] = field(default_factory=_default_monitor_presets)

    def to_dict(self) -> dict[str, object]:
        """序列化为 JSON 兼容字典。"""
        return {
            "active_preset_id": self.active_preset_id,
            "web_theme": self.web_theme,
            "presets": [preset.to_dict() for preset in self.presets],
        }

    def with_preset_order(self, raw_order: object) -> "WebMonitorConfig":
        """对当前配置的指定方案排序，来源已变化时拒绝，保留并发新加的自定义卡片。"""
        if not isinstance(raw_order, dict):
            raise ValueError("监控格排序须指定方案与标的顺序")
        preset_id = raw_order.get("preset_id")
        index = next((index for index, preset in enumerate(self.presets) if preset.preset_id == preset_id), -1)
        if index < 0:
            raise ValueError("排序的监控方案已不存在")

        preset = self.presets[index]
        same_source = preset.source_mode == raw_order.get("source_mode")
        same_group = preset.source_mode != "watchlist_group" or (
            preset.watchlist_group_id == raw_order.get("watchlist_group_id")
        )
        if not same_source or not same_group:
            raise ValueError("监控方案的数据来源已变化，请重新拖动")

        order = _parse_monitor_tile_order(raw_order.get("tile_order"))
        if preset.source_mode == "custom":
            updated = replace(preset, tiles=_ordered_monitor_tiles(preset.tiles, order))
        else:
            visible = set(order)
            hidden = tuple(symbol for symbol in preset.tile_order if symbol not in visible) if order else ()
            updated = replace(preset, tile_order=(order + hidden)[:_MAX_MONITOR_ORDER])
        return replace(self, presets=self.presets[:index] + (updated,) + self.presets[index + 1:])

    def with_updates(self, raw_data: dict[str, object], preserve_tile_order: bool = False) -> "WebMonitorConfig":
        """保留同来源的自动顺序，显式要求保序时也保留自定义卡片的顺序。"""
        merged = self.to_dict()
        merged.update(raw_data)
        config = self.from_dict(merged)
        if "presets" not in raw_data:
            return config

        previous_by_id = {preset.preset_id: preset for preset in self.presets}
        updated = []
        for preset in config.presets:
            previous = previous_by_id.get(preset.preset_id)
            same_group = preset.source_mode != "watchlist_group" or (
                previous is not None and previous.watchlist_group_id == preset.watchlist_group_id
            )
            if previous is not None and previous.source_mode == preset.source_mode and same_group:
                if preset.source_mode == "custom" and preserve_tile_order:
                    order = tuple(tile.symbol for tile in previous.tiles)
                    preset = replace(preset, tiles=_ordered_monitor_tiles(preset.tiles, order))
                elif preset.source_mode != "custom":
                    preset = replace(preset, tile_order=previous.tile_order)
            updated.append(preset)
        return replace(config, presets=tuple(updated))

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "WebMonitorConfig":
        """从字典校验并构造 WebMonitorConfig，兼容旧账本缺省状态。"""
        if not isinstance(raw_data, dict):
            return cls()

        raw_theme = raw_data.get("web_theme", UiStyle.TERMINAL.value)
        clean_theme = str(raw_theme or UiStyle.TERMINAL.value).strip().lower()
        if clean_theme not in (UiStyle.TERMINAL.value, UiStyle.PIXEL.value):
            raise ValueError("Web 界面风格仅支持 terminal（专业暗色终端）或 pixel（紧凑像素终端）")

        raw_presets = raw_data.get("presets")
        presets: list[MonitorWallPreset] = []
        if isinstance(raw_presets, list):
            seen_ids: set[str] = set()
            for entry in raw_presets:
                if len(presets) >= _MAX_MONITOR_PRESETS:
                    break
                if not isinstance(entry, dict):
                    continue
                preset = MonitorWallPreset.from_dict(entry)
                if preset.preset_id in seen_ids:
                    continue
                seen_ids.add(preset.preset_id)
                presets.append(preset)

        if not presets:
            presets = list(_default_monitor_presets())

        active_id = str(raw_data.get("active_preset_id", "")).strip()
        valid_ids = {p.preset_id for p in presets}
        if active_id not in valid_ids:
            active_id = presets[0].preset_id

        return cls(
            active_preset_id=active_id,
            web_theme=clean_theme,
            presets=tuple(presets),
        )


@dataclass
class PortfolioLedger:
    """完整本地持仓账本（版本化持久化根对象）。"""

    schema_version: int = LEDGER_SCHEMA_VERSION
    updated_at: str = ""
    trading_date: str = ""
    fee_profile: FeeProfile = field(default_factory=FeeProfile)
    runtime_settings: RuntimeSettings = field(default_factory=RuntimeSettings)
    web_monitor_config: WebMonitorConfig = field(default_factory=WebMonitorConfig)
    account: AccountState = field(default_factory=AccountState)
    positions: list[PositionRecord] = field(default_factory=list)
    watchlist_groups: list[WatchlistGroup] = field(default_factory=_default_watchlist_groups)
    intraday_trades: list[TradeRecord] = field(default_factory=list)
    trade_history: list[TradeRecord] = field(default_factory=list)
    cash_transfers: list[CashTransferRecord] = field(default_factory=list)
    daily_pnl_records: list[DailyPnlRecord] = field(default_factory=list)

    def to_hot_state_dict(self) -> dict[str, object]:
        """仅序列化不含历史流水数组的热状态（供 SQLite meta 紧凑原子保存）。"""
        return {
            "schema_version": self.schema_version,
            "updated_at": self.updated_at,
            "trading_date": self.trading_date,
            "fee_profile": self.fee_profile.to_dict(),
            "runtime_settings": self.runtime_settings.to_dict(),
            "web_monitor_config": self.web_monitor_config.to_dict(),
            "account": self.account.to_dict(),
            "positions": [position.to_dict() for position in self.positions],
            "watchlist_groups": [group.to_dict() for group in self.watchlist_groups],
        }

    def to_dict(self) -> dict[str, object]:
        """序列化为可写入 JSON 的完整字典。"""
        payload = self.to_hot_state_dict()
        payload["intraday_trades"] = [trade.to_dict() for trade in self.intraday_trades]
        payload["trade_history"] = [trade.to_dict() for trade in self.trade_history]
        payload["cash_transfers"] = [transfer.to_dict() for transfer in self.cash_transfers]
        payload["daily_pnl_records"] = [record.to_dict() for record in self.daily_pnl_records]
        return payload

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "PortfolioLedger":
        """从字典校验并构造 PortfolioLedger。"""
        if not isinstance(raw_data, dict):
            raise ValueError("账本根节点必须为 JSON 对象")

        raw_version = raw_data.get("schema_version", LEDGER_SCHEMA_VERSION)
        if not isinstance(raw_version, int) or isinstance(raw_version, bool):
            raise ValueError("schema_version 必须为整数")

        if raw_version > LEDGER_SCHEMA_VERSION:
            raise ValueError(f"不支持更高版本的账本 schema_version={raw_version}")

        fee_raw = raw_data.get("fee_profile")
        fee_profile = FeeProfile.from_dict(fee_raw) if isinstance(fee_raw, dict) else FeeProfile()

        settings_raw = raw_data.get("runtime_settings")
        runtime_settings = (
            RuntimeSettings.from_dict(settings_raw)
            if isinstance(settings_raw, dict)
            else RuntimeSettings()
        )

        monitor_raw = raw_data.get("web_monitor_config")
        web_monitor_config = (
            WebMonitorConfig.from_dict(monitor_raw)
            if isinstance(monitor_raw, dict)
            else WebMonitorConfig()
        )

        account_raw = raw_data.get("account")
        account = AccountState.from_dict(account_raw) if isinstance(account_raw, dict) else AccountState()

        positions_raw = raw_data.get("positions", [])
        if not isinstance(positions_raw, list):
            raise ValueError("positions 必须为数组")

        positions: list[PositionRecord] = []
        seen_symbols: set[str] = set()
        for item in positions_raw:
            if not isinstance(item, dict):
                raise ValueError("持仓项必须为对象")
            record = PositionRecord.from_dict(item)
            if record.symbol in seen_symbols:
                raise ValueError(f"持仓记录存在重复代码: {record.symbol}")
            seen_symbols.add(record.symbol)
            positions.append(record)

        watchlist_raw = raw_data.get("watchlist_groups")
        watchlist_groups: list[WatchlistGroup] = []
        if isinstance(watchlist_raw, list):
            seen_group_ids: set[str] = set()
            for group_entry in watchlist_raw:
                if not isinstance(group_entry, dict):
                    continue
                group_obj = WatchlistGroup.from_dict(group_entry)
                if group_obj.group_id in seen_group_ids:
                    continue
                seen_group_ids.add(group_obj.group_id)
                watchlist_groups.append(group_obj)

        if not watchlist_groups:
            watchlist_groups = _default_watchlist_groups()

        intraday_raw = raw_data.get("intraday_trades", [])
        if not isinstance(intraday_raw, list):
            raise ValueError("intraday_trades 必须为数组")
        intraday_trades = [TradeRecord.from_dict(item) for item in intraday_raw if isinstance(item, dict)]

        history_raw = raw_data.get("trade_history", [])
        if not isinstance(history_raw, list):
            raise ValueError("trade_history 必须为数组")
        trade_history = [TradeRecord.from_dict(item) for item in history_raw if isinstance(item, dict)]

        transfers_raw = raw_data.get("cash_transfers", [])
        if not isinstance(transfers_raw, list):
            raise ValueError("cash_transfers 必须为数组")
        cash_transfers = [CashTransferRecord.from_dict(item) for item in transfers_raw if isinstance(item, dict)]

        daily_pnl_raw = raw_data.get("daily_pnl_records", [])
        if not isinstance(daily_pnl_raw, list):
            raise ValueError("daily_pnl_records 必须为数组")
        daily_pnl_by_date: dict[str, DailyPnlRecord] = {}
        for item in daily_pnl_raw:
            if not isinstance(item, dict):
                continue
            record = DailyPnlRecord.from_dict(item)
            daily_pnl_by_date[record.trading_date] = record
        daily_pnl_records = [daily_pnl_by_date[key] for key in sorted(daily_pnl_by_date)]

        return cls(
            schema_version=raw_version,
            updated_at=str(raw_data.get("updated_at", "")).strip(),
            trading_date=str(raw_data.get("trading_date", "")).strip(),
            fee_profile=fee_profile,
            runtime_settings=runtime_settings,
            web_monitor_config=web_monitor_config,
            account=account,
            positions=positions,
            watchlist_groups=watchlist_groups,
            intraday_trades=intraday_trades,
            trade_history=trade_history,
            cash_transfers=cash_transfers,
            daily_pnl_records=daily_pnl_records,
        )


@dataclass(frozen=True)
class Quote:
    """单只证券的实时行情与估值不可变快照。

    说明：
    - 估值字段（pe_dynamic / pe_static / pe_ttm / pb）对股票有效，亏损股 PE 允许为负；
      场内 ETF 不具备 PE/PB 语义，解析层与计算层统一置 None。
    - 市值单位为亿元，成交量单位为手，成交额单位为万元，换手率与振幅单位为百分比数值（如 1.74 表示 1.74%）。
    """

    symbol: str
    name: str
    last_price: Decimal
    prev_close: Decimal
    open_price: Decimal = ZERO
    high_price: Decimal = ZERO
    low_price: Decimal = ZERO
    quote_time: str = ""
    source: str = ""
    is_suspended: bool = False
    pe_dynamic: Decimal | None = None
    pe_static: Decimal | None = None
    pe_ttm: Decimal | None = None
    pb: Decimal | None = None
    total_market_cap: Decimal | None = None
    float_market_cap: Decimal | None = None
    turnover_rate: Decimal | None = None
    amplitude: Decimal | None = None
    volume_lots: int | None = None
    amount_wan: Decimal | None = None
    limit_up_price: Decimal | None = None
    limit_down_price: Decimal | None = None


@dataclass(frozen=True)
class PositionSnapshot:
    """供 UI 与 Web 消费的单只持仓只读快照（含实时估值与盘口指标）。"""

    symbol: str
    name: str
    security_type: SecurityType
    quantity: int
    prev_close_quantity: int
    avg_cost_price: Decimal
    diluted_cost_price: Decimal
    last_price: Decimal
    prev_close_price: Decimal
    open_price: Decimal
    high_price: Decimal
    low_price: Decimal
    change_percent: Decimal
    market_value: Decimal
    holding_cost: Decimal
    holding_pnl: Decimal
    holding_pnl_rate: Decimal
    realized_pnl_cum: Decimal
    cum_pnl: Decimal
    daily_pnl: Decimal
    daily_pnl_rate: Decimal
    weight_ratio: Decimal
    has_live_quote: bool
    is_suspended: bool
    pe_dynamic: Decimal | None = None
    pe_static: Decimal | None = None
    pe_ttm: Decimal | None = None
    pb: Decimal | None = None
    total_market_cap: Decimal | None = None
    float_market_cap: Decimal | None = None
    turnover_rate: Decimal | None = None
    amplitude: Decimal | None = None
    volume_lots: int | None = None
    amount_wan: Decimal | None = None
    limit_up_price: Decimal | None = None
    limit_down_price: Decimal | None = None


@dataclass(frozen=True)
class WatchlistItemSnapshot:
    """供 UI 与 Web 消费的单只自选股实时快照（含估值与盘口指标）。"""

    symbol: str
    name: str
    security_type: SecurityType
    note: str
    last_price: Decimal
    prev_close_price: Decimal
    open_price: Decimal
    high_price: Decimal
    low_price: Decimal
    change_percent: Decimal
    is_held: bool
    has_live_quote: bool
    is_suspended: bool
    pe_dynamic: Decimal | None = None
    pe_static: Decimal | None = None
    pe_ttm: Decimal | None = None
    pb: Decimal | None = None
    total_market_cap: Decimal | None = None
    float_market_cap: Decimal | None = None
    turnover_rate: Decimal | None = None
    amplitude: Decimal | None = None
    volume_lots: int | None = None
    amount_wan: Decimal | None = None
    limit_up_price: Decimal | None = None
    limit_down_price: Decimal | None = None


@dataclass(frozen=True)
class WatchlistGroupSnapshot:
    """供 UI 与 Web 消费的自选股分组只读快照。"""

    group_id: str
    name: str
    items: tuple[WatchlistItemSnapshot, ...]


@dataclass(frozen=True)
class PortfolioSnapshot:
    """供 CardputerZero UI 与 Web 后台只读消费的完整账户快照。"""

    generated_at: str
    trading_date: str
    session_state: MarketSessionState
    sync_health: SyncHealthState
    active_source: str
    stale_seconds: float
    total_asset: Decimal
    total_market_value: Decimal
    cash_available: Decimal
    cash_frozen: Decimal
    position_ratio: Decimal
    daily_pnl: Decimal
    daily_pnl_rate: Decimal
    total_holding_pnl: Decimal
    total_holding_pnl_rate: Decimal
    total_realized_pnl: Decimal
    total_cum_pnl: Decimal
    positions: tuple[PositionSnapshot, ...]
    watchlist_groups: tuple[WatchlistGroupSnapshot, ...] = ()
    last_error: str = ""
    unit_nav: Decimal = Decimal("1.0000")
    total_cum_pnl_rate: Decimal = ZERO


@dataclass(frozen=True)
class ActivityLogItem:
    """供 Web 分页查询展示的统一成交与银证转账流水项。

    execution_time 是用户录入的实际成交时间，空值表示未知或转账。
    undo_token 非空表示流水可发起撤销请求，能否提交以账本重放核对结果为准。
    """

    record_id: int
    record_type: str
    trade_date: str
    timestamp: str
    action: str
    symbol: str
    name: str
    quantity: int
    price: Decimal
    amount: Decimal
    fee_total: Decimal
    fee_is_estimated: bool = False
    note: str = ""
    execution_time: str = ""
    undo_token: str = ""

    def to_dict(self) -> dict[str, object]:
        """序列化为 JSON 兼容字典。"""
        return {
            "record_id": self.record_id,
            "record_type": self.record_type,
            "trade_date": self.trade_date,
            "timestamp": self.timestamp,
            "action": self.action,
            "symbol": self.symbol,
            "name": self.name,
            "quantity": self.quantity,
            "price": str(self.price),
            "amount": str(self.amount),
            "fee_total": str(self.fee_total),
            "fee_is_estimated": self.fee_is_estimated,
            "note": self.note,
            "execution_time": self.execution_time,
            "undo_token": self.undo_token,
        }


@dataclass(frozen=True)
class TradeUndoFinancialView:
    """撤销前后用于确认的目标持仓与可用资金快照。"""

    cash_available: Decimal
    quantity: int
    avg_cost_price: Decimal | None
    realized_pnl_cum: Decimal

    def to_dict(self) -> dict[str, object]:
        return {
            "cash_available": str(self.cash_available),
            "quantity": self.quantity,
            "avg_cost_price": str(self.avg_cost_price) if self.avg_cost_price is not None else None,
            "realized_pnl_cum": str(self.realized_pnl_cum),
        }


@dataclass(frozen=True)
class TradeUndoPreview:
    """单笔撤销预览。确认指纹仅适用于这次展示的结果和账本版本。"""

    from_backup: bool
    confirmation_token: str
    before: TradeUndoFinancialView
    after: TradeUndoFinancialView

    def to_dict(self) -> dict[str, object]:
        return {
            "basis": "backup" if self.from_backup else "recorded",
            "confirmation_token": self.confirmation_token,
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
        }


@dataclass(frozen=True)
class ActivityLogPage:
    """分页操作流水查询结果契约。"""

    items: tuple[ActivityLogItem, ...]
    total: int
    page: int
    page_size: int

    @property
    def total_pages(self) -> int:
        """计算总页数（至少返回 1）。"""
        if self.page_size <= 0 or self.total <= 0:
            return 1

        return (self.total + self.page_size - 1) // self.page_size


@dataclass(frozen=True)
class ClearedPositionSummary:
    """历史已清仓股票的聚合复盘统计只读契约。"""

    symbol: str
    name: str
    security_type: str
    first_trade_date: str
    last_sell_date: str
    trade_count: int
    total_buy_qty: int
    total_sell_qty: int
    avg_buy_price: Decimal
    avg_sell_price: Decimal
    total_buy_cost: Decimal
    total_sell_proceeds: Decimal
    total_fees: Decimal
    realized_pnl: Decimal
    realized_pnl_rate: Decimal

    def to_dict(self) -> dict[str, object]:
        """序列化为 JSON 兼容字典。"""
        return {
            "symbol": self.symbol,
            "name": self.name,
            "security_type": self.security_type,
            "first_trade_date": self.first_trade_date,
            "last_sell_date": self.last_sell_date,
            "trade_count": self.trade_count,
            "total_buy_qty": self.total_buy_qty,
            "total_sell_qty": self.total_sell_qty,
            "avg_buy_price": str(self.avg_buy_price),
            "avg_sell_price": str(self.avg_sell_price),
            "total_buy_cost": str(self.total_buy_cost),
            "total_sell_proceeds": str(self.total_sell_proceeds),
            "total_fees": str(self.total_fees),
            "realized_pnl": str(self.realized_pnl),
            "realized_pnl_rate": str(self.realized_pnl_rate),
        }


@dataclass(frozen=True)
class KlineBar:
    """单根前复权 K 线不可变数据契约（开/高/低/收/量/额）。"""

    bar_time: str
    open_price: Decimal
    high_price: Decimal
    low_price: Decimal
    close_price: Decimal
    volume: Decimal
    amount: Decimal = ZERO

    def to_dict(self) -> dict[str, str]:
        """序列化为 JSON 兼容字典。"""
        return {
            "bar_time": self.bar_time,
            "open": str(self.open_price),
            "high": str(self.high_price),
            "low": str(self.low_price),
            "close": str(self.close_price),
            "volume": str(self.volume),
            "amount": str(self.amount),
        }


@dataclass(frozen=True)
class IntradayPoint:
    """单分钟 A 股分时走势点（仅覆盖常规连续竞价时段 09:30–11:30、13:00–15:00）。"""

    minute_hhmm: str
    price: Decimal
    avg_price: Decimal
    volume: Decimal
    cum_volume: Decimal = ZERO

    def to_dict(self) -> dict[str, str]:
        """序列化为 JSON 兼容字典。"""
        return {
            "minute": self.minute_hhmm,
            "price": str(self.price),
            "avg_price": str(self.avg_price),
            "volume": str(self.volume),
            "cum_volume": str(self.cum_volume),
        }


@dataclass(frozen=True)
class ChartTradeFill:
    """面向图表的逐笔实成交；时刻为空表示只知道交易日期。"""

    day: str
    time: str
    quantity: int
    price: Decimal

    def to_dict(self) -> dict[str, object]:
        return {"day": self.day, "time": self.time, "quantity": self.quantity, "price": str(self.price)}


@dataclass(frozen=True)
class ChartTradeMarker:
    """同方向的成交组；anchor 为分时时刻或 K 线 bar_time，留空表示仅能作日期摘要。"""

    anchor: str
    side: TradeSide
    fills: tuple[ChartTradeFill, ...]

    quantity: int = field(init=False)
    average_price: Decimal = field(init=False)

    def __post_init__(self) -> None:
        if not self.fills or any(fill.quantity <= 0 or fill.price <= ZERO for fill in self.fills):
            raise ValueError("图表成交组包含无效成交")
        quantity = sum(fill.quantity for fill in self.fills)
        gross = sum(fill.quantity * fill.price for fill in self.fills)
        object.__setattr__(self, "quantity", quantity)
        object.__setattr__(self, "average_price", gross / quantity)

    def to_dict(self) -> dict[str, object]:
        return {
            "anchor": self.anchor,
            "side": self.side.value,
            "quantity": self.quantity,
            "average_price": str(self.average_price.quantize(Decimal("0.0001"))),
            "fills": [fill.to_dict() for fill in self.fills],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> "ChartTradeMarker":
        if not isinstance(raw, dict) or not isinstance(raw.get("fills"), list):
            raise ValueError("图表成交组格式错误")
        fills = []
        for row in raw["fills"]:
            if not isinstance(row, dict) or type(row.get("quantity")) is not int or not isinstance(row.get("day"), str):
                raise ValueError("图表逐笔成交字段缺失或类型错误")
            fills.append(ChartTradeFill(
                day=row["day"], time=normalize_execution_time(row.get("time")),
                quantity=row["quantity"], price=to_decimal(row.get("price"), "price"),
            ))
        if not isinstance(raw.get("anchor"), str):
            raise ValueError("图表成交组缺少坐标")
        return cls(raw["anchor"], TradeSide(raw.get("side")), tuple(fills))

    @classmethod
    def decode_list(cls, raw: object) -> tuple["ChartTradeMarker", ...]:
        if not isinstance(raw, list):
            raise ValueError("图表成交标记必须为数组")
        return tuple(cls.from_dict(item) for item in raw)


@dataclass(frozen=True)
class ChartSnapshot:
    """供 CardputerZero LCD 与局域网 Web 只读消费的个股走势图表快照。"""

    symbol: str
    name: str
    period: ChartPeriod
    trading_date: str
    prev_close: Decimal
    bars: tuple[KlineBar, ...] = ()
    intraday_points: tuple[IntradayPoint, ...] = ()
    ma5: tuple[Decimal | None, ...] = ()
    ma10: tuple[Decimal | None, ...] = ()
    ma20: tuple[Decimal | None, ...] = ()
    source: str = ""
    cache_hit: bool = False
    fetched_at: str = ""
    is_stale: bool = False
    error_message: str = ""
    trade_markers: tuple[ChartTradeMarker, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """序列化为 JSON 兼容字典。"""
        return {
            "symbol": self.symbol,
            "name": self.name,
            "period": self.period.value,
            "period_label": chart_period_label(self.period),
            "trading_date": self.trading_date,
            "prev_close": str(self.prev_close),
            "bars": [bar.to_dict() for bar in self.bars],
            "intraday_points": [point.to_dict() for point in self.intraday_points],
            "ma": {
                "ma5": [None if value is None else str(value) for value in self.ma5],
                "ma10": [None if value is None else str(value) for value in self.ma10],
                "ma20": [None if value is None else str(value) for value in self.ma20],
            },
            "source": self.source,
            "cache_hit": self.cache_hit,
            "fetched_at": self.fetched_at,
            "is_stale": self.is_stale,
            "error_message": self.error_message,
            "trade_markers": [marker.to_dict() for marker in self.trade_markers],
        }


@dataclass(frozen=True)
class SparklineSnapshot:
    """供列表行渲染的迷你分时折线只读快照。"""

    symbol: str
    trading_date: str
    prev_close: Decimal
    points: tuple[tuple[str, Decimal], ...]
    trade_markers: tuple[ChartTradeMarker, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """序列化为紧凑 JSON 兼容字典。"""
        return {
            "symbol": self.symbol,
            "trading_date": self.trading_date,
            "prev_close": str(self.prev_close),
            "points": [[minute_hhmm, str(price)] for minute_hhmm, price in self.points],
            "trade_markers": [marker.to_dict() for marker in self.trade_markers],
        }


@dataclass(frozen=True)
class MarketCacheStats:
    """独立行情历史缓存库（data/market_cache.db）统计快照。"""

    db_path: str
    db_size_bytes: int
    symbol_count: int
    kline_bar_count: int
    intraday_point_count: int
    cache_hit_count: int = 0
    cache_miss_count: int = 0

    def to_dict(self) -> dict[str, object]:
        """序列化为 JSON 兼容字典。"""
        total_queries = self.cache_hit_count + self.cache_miss_count
        hit_rate = round(self.cache_hit_count * 100.0 / total_queries, 1) if total_queries > 0 else 0.0
        return {
            "db_path": self.db_path,
            "db_size_bytes": self.db_size_bytes,
            "db_size_kb": round(self.db_size_bytes / 1024.0, 1),
            "symbol_count": self.symbol_count,
            "kline_bar_count": self.kline_bar_count,
            "intraday_point_count": self.intraday_point_count,
            "cache_hit_count": self.cache_hit_count,
            "cache_miss_count": self.cache_miss_count,
            "hit_rate_percent": hit_rate,
        }
