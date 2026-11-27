"""领域模型与跨层稳定契约对象（DTO / Snapshot / Result）。

职责：定义持久化账本结构、行情模型、只读展示快照与结构化错误返回。
边界：仅包含数据结构与序列化/反序列化校验辅助；不执行磁盘读写或网络访问。
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Generic, TypeVar

from carputer_stock.domain.market_hours import MarketSessionState
from carputer_stock.domain.symbol import SecurityType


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
    """用户券商费率模板（A 股默认：股票万2.5最低5元、卖出印花税万5、双向过户费十万分之一；ETF免税）。"""

    stock_commission_rate: Decimal = Decimal("0.00025")
    stock_min_commission: Decimal = Decimal("5.00")
    etf_commission_rate: Decimal = Decimal("0.00010")
    etf_min_commission: Decimal = Decimal("0.10")
    stamp_duty_rate: Decimal = Decimal("0.00050")
    transfer_fee_rate: Decimal = Decimal("0.00001")

    def to_dict(self) -> dict[str, str]:
        """序列化为字符串保留精度的字典。"""
        return {
            "stock_commission_rate": str(self.stock_commission_rate),
            "stock_min_commission": str(self.stock_min_commission),
            "etf_commission_rate": str(self.etf_commission_rate),
            "etf_min_commission": str(self.etf_min_commission),
            "stamp_duty_rate": str(self.stamp_duty_rate),
            "transfer_fee_rate": str(self.transfer_fee_rate),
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

        for field_name, field_value in (
            ("stock_commission_rate", stock_rate),
            ("stock_min_commission", stock_min),
            ("etf_commission_rate", etf_rate),
            ("etf_min_commission", etf_min),
            ("stamp_duty_rate", stamp_rate),
            ("transfer_fee_rate", transfer_rate),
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
        )


@dataclass(frozen=True)
class FeeBreakdown:
    """单笔成交的税费估算明细。"""

    commission: Decimal
    stamp_duty: Decimal
    transfer_fee: Decimal

    @property
    def total(self) -> Decimal:
        """总费用（元）。"""
        return self.commission + self.stamp_duty + self.transfer_fee


@dataclass
class AccountState:
    """资金账户状态（持久化于 ledger.json）。"""

    cash_available: Decimal = ZERO
    cash_frozen: Decimal = ZERO
    prev_close_total_asset: Decimal = ZERO
    net_cash_transfer_today: Decimal = ZERO

    def to_dict(self) -> dict[str, str]:
        """序列化为字典。"""
        return {
            "cash_available": str(self.cash_available),
            "cash_frozen": str(self.cash_frozen),
            "prev_close_total_asset": str(self.prev_close_total_asset),
            "net_cash_transfer_today": str(self.net_cash_transfer_today),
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

        if cash_frozen < ZERO:
            raise ValueError("冻结资金不能为负数")

        if prev_close_total_asset < ZERO:
            raise ValueError("昨日收盘基准总资产不能为负数")

        return cls(
            cash_available=cash_available,
            cash_frozen=cash_frozen,
            prev_close_total_asset=prev_close_total_asset,
            net_cash_transfer_today=net_cash_transfer_today,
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

    def to_dict(self) -> dict[str, object]:
        """序列化为持久化字典。"""
        return {
            "trade_date": self.trade_date,
            "symbol": self.symbol,
            "side": self.side.value,
            "quantity": self.quantity,
            "price": str(self.price),
            "fee_total": str(self.fee_total),
            "fee_is_estimated": self.fee_is_estimated,
            "timestamp": self.timestamp,
        }

    @classmethod
    def from_dict(cls, raw_data: dict[str, object]) -> "TradeRecord":
        """从字典校验构造 TradeRecord。"""
        trade_date = str(raw_data.get("trade_date", "")).strip()
        symbol = str(raw_data.get("symbol", "")).strip()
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
        )


@dataclass
class PortfolioLedger:
    """完整本地持仓账本（版本化持久化根对象）。"""

    schema_version: int = LEDGER_SCHEMA_VERSION
    updated_at: str = ""
    trading_date: str = ""
    fee_profile: FeeProfile = field(default_factory=FeeProfile)
    account: AccountState = field(default_factory=AccountState)
    positions: list[PositionRecord] = field(default_factory=list)
    intraday_trades: list[TradeRecord] = field(default_factory=list)
    trade_history: list[TradeRecord] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        """序列化为可写入 JSON 的字典。"""
        return {
            "schema_version": self.schema_version,
            "updated_at": self.updated_at,
            "trading_date": self.trading_date,
            "fee_profile": self.fee_profile.to_dict(),
            "account": self.account.to_dict(),
            "positions": [position.to_dict() for position in self.positions],
            "intraday_trades": [trade.to_dict() for trade in self.intraday_trades],
            "trade_history": [trade.to_dict() for trade in self.trade_history],
        }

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

        intraday_raw = raw_data.get("intraday_trades", [])
        if not isinstance(intraday_raw, list):
            raise ValueError("intraday_trades 必须为数组")
        intraday_trades = [TradeRecord.from_dict(item) for item in intraday_raw if isinstance(item, dict)]

        history_raw = raw_data.get("trade_history", [])
        if not isinstance(history_raw, list):
            raise ValueError("trade_history 必须为数组")
        trade_history = [TradeRecord.from_dict(item) for item in history_raw if isinstance(item, dict)]

        return cls(
            schema_version=raw_version,
            updated_at=str(raw_data.get("updated_at", "")).strip(),
            trading_date=str(raw_data.get("trading_date", "")).strip(),
            fee_profile=fee_profile,
            account=account,
            positions=positions,
            intraday_trades=intraday_trades,
            trade_history=trade_history,
        )


@dataclass(frozen=True)
class Quote:
    """单只证券的实时行情不可变快照。"""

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


@dataclass(frozen=True)
class PositionSnapshot:
    """供 UI 与 Web 消费的单只持仓只读快照。"""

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
    last_error: str = ""
