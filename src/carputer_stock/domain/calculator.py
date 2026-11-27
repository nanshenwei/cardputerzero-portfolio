"""持仓账本计算与状态变更引擎（移动加权平均成本 + 固定分母当日盈亏）。

职责：
1. 执行记买卖成交、持仓快照校准、银证转账与交易日切换；
2. 结合实时行情计算只读 PortfolioSnapshot（总资产、当日盈亏、持仓浮盈、已实现盈亏、摊薄保本价、仓位）。
边界：纯领域逻辑，所有修改针对内存中的账本副本或显式传入对象，不负责加锁、网络或落盘。
"""

from copy import deepcopy
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from carputer_stock.domain.fees import estimate_trade_fee
from carputer_stock.domain.market_hours import CHINA_TZ, MarketSessionState, classify_market_session
from carputer_stock.domain.models import (
    AccountState,
    PortfolioLedger,
    PortfolioSnapshot,
    PositionRecord,
    PositionSnapshot,
    Quote,
    SyncHealthState,
    TradeRecord,
    TradeSide,
    ZERO,
)
from carputer_stock.domain.symbol import SecurityType, infer_security_type, normalize_symbol


_PRICE_PREC = Decimal("0.0001")
_MONEY_PREC = Decimal("0.01")
_RATIO_PREC = Decimal("0.000001")


def _q_price(value: Decimal) -> Decimal:
    """成本价保留 4 位小数以减小反复加仓的舍入误差。"""
    return value.quantize(_PRICE_PREC, rounding=ROUND_HALF_UP)


def _q_money(value: Decimal) -> Decimal:
    """金额保留 2 位小数（分）。"""
    return value.quantize(_MONEY_PREC, rounding=ROUND_HALF_UP)


def _q_ratio(value: Decimal) -> Decimal:
    """比率保留 6 位小数（如 0.166667 对应 16.67%）。"""
    return value.quantize(_RATIO_PREC, rounding=ROUND_HALF_UP)


def _safe_divide(numerator: Decimal, denominator: Decimal) -> Decimal:
    """安全除法：分母 <= 0 时返回 0，避免除零异常。"""
    if denominator <= ZERO:
        return ZERO

    return _q_ratio(numerator / denominator)


def _to_china_dt(current_time: datetime) -> datetime:
    """将任意 datetime 规范为带中国标准时区（UTC+8）的时间对象。"""
    if current_time.tzinfo is None:
        return current_time.replace(tzinfo=CHINA_TZ)

    return current_time.astimezone(CHINA_TZ)


def _find_position(ledger: PortfolioLedger, symbol: str) -> PositionRecord | None:
    """按标准代码查找持仓记录。"""
    for position in ledger.positions:
        if position.symbol == symbol:
            return position

    return None


def rollover_trading_day_if_needed(
    ledger: PortfolioLedger,
    quotes: dict[str, Quote],
    current_time: datetime,
) -> bool:
    """跨交易日时归档昨日流水并刷新日初基准总资产与昨仓股数。

    Args:
        ledger: 待检查的账本对象（原地更新）。
        quotes: 当前可用行情字典，优先采用其中的昨收价计算昨日收盘基准市值。
        current_time: 当前时刻。

    Returns:
        若执行了跨日切换返回 True，否则返回 False。
    """
    local_dt = _to_china_dt(current_time)
    today_str = local_dt.date().isoformat()

    if ledger.trading_date == today_str:
        return False

    if not ledger.trading_date:
        ledger.trading_date = today_str
        return False

    # 归档上一交易日流水并清理已清仓的零股记录
    if ledger.intraday_trades:
        ledger.trade_history.extend(ledger.intraday_trades)
        ledger.intraday_trades = []

    baseline_market_value = ZERO
    retained_positions: list[PositionRecord] = []
    for position in ledger.positions:
        if position.quantity <= 0:
            continue

        position.prev_close_quantity = position.quantity
        quote = quotes.get(position.symbol)
        if quote is not None and quote.prev_close > ZERO:
            ref_price = quote.prev_close
        elif quote is not None and quote.last_price > ZERO:
            ref_price = quote.last_price
        else:
            ref_price = position.avg_cost_price

        baseline_market_value += ref_price * Decimal(position.quantity)
        retained_positions.append(position)

    ledger.positions = retained_positions
    ledger.account.prev_close_total_asset = _q_money(
        baseline_market_value + ledger.account.cash_available + ledger.account.cash_frozen
    )
    ledger.account.net_cash_transfer_today = ZERO
    ledger.trading_date = today_str
    ledger.updated_at = local_dt.isoformat(timespec="seconds")
    return True


def record_trade(
    ledger: PortfolioLedger,
    raw_symbol: str,
    side: TradeSide,
    quantity: int,
    price: Decimal,
    current_time: datetime,
    name: str = "",
    security_type: SecurityType | None = None,
    fee_override: Decimal | None = None,
) -> tuple[PortfolioLedger, TradeRecord]:
    """在账本副本上应用一笔买入或卖出成交（移动加权平均成本法）。

    规则：
    - 买入：含费计入移动加权平均成本，并扣减可用资金；
    - 卖出：剩余持仓均价不变，卖出净盈亏单独计入 realized_pnl_cum，扣费后回款至可用资金。

    Args:
        ledger: 当前账本（不修改原对象）。
        raw_symbol: 证券代码（支持 6 位纯数字或带市场前缀）。
        side: 买卖方向。
        quantity: 成交股数（正整数）。
        price: 成交价格（> 0）。
        current_time: 成交记录时间。
        name: 可选股票名称。
        security_type: 可选标的类型，未传入时按代码自动推断。
        fee_override: 可选用户手工覆盖的总费用；为 None 时按 fee_profile 自动估算。

    Returns:
        (更新后的新 PortfolioLedger, 新增的 TradeRecord)。

    Raises:
        ValueError: 参数非法或卖出股数超过当前持仓。
    """
    if quantity <= 0:
        raise ValueError("成交股数必须为正整数")

    if price <= ZERO:
        raise ValueError("成交价格必须大于 0")

    if fee_override is not None and fee_override < ZERO:
        raise ValueError("交易费用不能为负数")

    symbol = normalize_symbol(raw_symbol)
    updated = deepcopy(ledger)
    local_dt = _to_china_dt(current_time)
    today_str = local_dt.date().isoformat()
    if not updated.trading_date:
        updated.trading_date = today_str

    existing = _find_position(updated, symbol)
    resolved_type = security_type
    if resolved_type is None:
        resolved_type = existing.security_type if existing is not None else infer_security_type(symbol)

    if fee_override is None:
        breakdown = estimate_trade_fee(
            price=price,
            quantity=quantity,
            side=side,
            security_type=resolved_type,
            fee_profile=updated.fee_profile,
        )
        fee_total = breakdown.total
        fee_is_estimated = True
    else:
        fee_total = _q_money(fee_override)
        fee_is_estimated = False

    gross_amount = price * Decimal(quantity)

    if side == TradeSide.BUY:
        net_outflow = _q_money(gross_amount + fee_total)
        updated.account.cash_available = _q_money(updated.account.cash_available - net_outflow)

        if existing is None:
            new_avg_cost = _q_price(net_outflow / Decimal(quantity))
            updated.positions.append(
                PositionRecord(
                    symbol=symbol,
                    name=name.strip() or symbol,
                    security_type=resolved_type,
                    quantity=quantity,
                    avg_cost_price=new_avg_cost,
                    realized_pnl_cum=ZERO,
                    net_invested_amount=net_outflow,
                    prev_close_quantity=0,
                )
            )
        else:
            old_total_cost = existing.avg_cost_price * Decimal(existing.quantity)
            new_quantity = existing.quantity + quantity
            existing.quantity = new_quantity
            existing.avg_cost_price = _q_price((old_total_cost + net_outflow) / Decimal(new_quantity))
            existing.net_invested_amount = _q_money(existing.net_invested_amount + net_outflow)
            if name.strip():
                existing.name = name.strip()
    else:
        if existing is None or existing.quantity < quantity:
            held_qty = 0 if existing is None else existing.quantity
            raise ValueError(f"卖出股数({quantity})超过当前持仓({held_qty})")

        net_inflow = _q_money(gross_amount - fee_total)
        realized_delta = _q_money((price - existing.avg_cost_price) * Decimal(quantity) - fee_total)

        updated.account.cash_available = _q_money(updated.account.cash_available + net_inflow)
        existing.quantity -= quantity
        existing.realized_pnl_cum = _q_money(existing.realized_pnl_cum + realized_delta)
        existing.net_invested_amount = _q_money(existing.net_invested_amount - net_inflow)
        # 关键规则：减仓不改变剩余股数的移动加权平均成本价 avg_cost_price

    trade_record = TradeRecord(
        trade_date=today_str,
        symbol=symbol,
        side=side,
        quantity=quantity,
        price=price,
        fee_total=fee_total,
        fee_is_estimated=fee_is_estimated,
        timestamp=local_dt.isoformat(timespec="seconds"),
    )
    updated.intraday_trades.append(trade_record)
    updated.updated_at = local_dt.isoformat(timespec="seconds")
    return updated, trade_record


def record_cash_transfer(
    ledger: PortfolioLedger,
    amount: Decimal,
    current_time: datetime,
) -> PortfolioLedger:
    """记录银证转入（正数）或转出（负数），同步更新可用资金与当日净转入。

    Args:
        ledger: 当前账本（不修改原对象）。
        amount: 变动金额（元，非零；正为转入，负为转出）。
        current_time: 操作时间。

    Returns:
        更新后的新 PortfolioLedger。
    """
    if amount == ZERO:
        raise ValueError("银证转账金额不能为 0")

    updated = deepcopy(ledger)
    local_dt = _to_china_dt(current_time)
    if not updated.trading_date:
        updated.trading_date = local_dt.date().isoformat()

    updated.account.cash_available = _q_money(updated.account.cash_available + amount)
    updated.account.net_cash_transfer_today = _q_money(updated.account.net_cash_transfer_today + amount)
    updated.updated_at = local_dt.isoformat(timespec="seconds")
    return updated


def calibrate_ledger_snapshot(
    ledger: PortfolioLedger,
    cash_available: Decimal,
    cash_frozen: Decimal,
    positions_input: list[dict[str, object]],
    current_time: datetime,
    prev_close_total_asset: Decimal | None = None,
) -> PortfolioLedger:
    """按用户核对后的持仓与资金快照批量校准账本。

    说明：校准会保留匹配代码已有的 realized_pnl_cum（除非显式传入覆盖），
    且默认将新持仓的 prev_close_quantity 对齐到当前 quantity（用于首次初始化当日基准）。

    Args:
        ledger: 当前账本（不修改原对象）。
        cash_available: 校准后的可用资金。
        cash_frozen: 校准后的冻结资金。
        positions_input: 持仓字典列表，每项需含 symbol、quantity、avg_cost_price，
                         可选 name、security_type、realized_pnl_cum、prev_close_quantity、net_invested_amount。
        current_time: 校准时间。
        prev_close_total_asset: 可选显式指定的昨日收盘总资产基准。

    Returns:
        更新后的新 PortfolioLedger。
    """
    if cash_frozen < ZERO:
        raise ValueError("冻结资金不能为负数")

    if prev_close_total_asset is not None and prev_close_total_asset < ZERO:
        raise ValueError("昨日收盘总资产不能为负数")

    updated = deepcopy(ledger)
    existing_map = {position.symbol: position for position in updated.positions}

    new_positions: list[PositionRecord] = []
    seen_symbols: set[str] = set()
    for raw_item in positions_input:
        symbol = normalize_symbol(str(raw_item.get("symbol", "")))
        if symbol in seen_symbols:
            raise ValueError(f"校准列表中存在重复证券代码: {symbol}")
        seen_symbols.add(symbol)

        raw_qty = raw_item.get("quantity", 0)
        if not isinstance(raw_qty, int) or isinstance(raw_qty, bool) or raw_qty < 0:
            raise ValueError(f"证券 {symbol} 股数必须为非负整数")

        if raw_qty == 0:
            continue

        avg_cost = _q_price(Decimal(str(raw_item.get("avg_cost_price", "0"))))
        if avg_cost < ZERO:
            raise ValueError(f"证券 {symbol} 成本价不能为负数")

        old_pos = existing_map.get(symbol)
        raw_name = str(raw_item.get("name", "")).strip()
        resolved_name = raw_name or (old_pos.name if old_pos is not None else symbol)

        raw_type = str(raw_item.get("security_type", "")).strip().upper()
        if raw_type in (SecurityType.STOCK.value, SecurityType.ETF.value):
            resolved_type = SecurityType(raw_type)
        elif old_pos is not None:
            resolved_type = old_pos.security_type
        else:
            resolved_type = infer_security_type(symbol)

        if "realized_pnl_cum" in raw_item and raw_item["realized_pnl_cum"] is not None:
            realized_cum = _q_money(Decimal(str(raw_item["realized_pnl_cum"])))
        elif old_pos is not None:
            realized_cum = old_pos.realized_pnl_cum
        else:
            realized_cum = ZERO

        if "prev_close_quantity" in raw_item and raw_item["prev_close_quantity"] is not None:
            prev_qty = int(raw_item["prev_close_quantity"])
            if prev_qty < 0:
                raise ValueError(f"证券 {symbol} 昨仓股数不能为负数")
        elif old_pos is not None:
            prev_qty = old_pos.prev_close_quantity
        else:
            prev_qty = raw_qty

        if "net_invested_amount" in raw_item and raw_item["net_invested_amount"] is not None:
            net_invested = _q_money(Decimal(str(raw_item["net_invested_amount"])))
        else:
            net_invested = _q_money(avg_cost * Decimal(raw_qty) - realized_cum)

        new_positions.append(
            PositionRecord(
                symbol=symbol,
                name=resolved_name,
                security_type=resolved_type,
                quantity=raw_qty,
                avg_cost_price=avg_cost,
                realized_pnl_cum=realized_cum,
                net_invested_amount=net_invested,
                prev_close_quantity=prev_qty,
            )
        )

    local_dt = _to_china_dt(current_time)
    updated.account = AccountState(
        cash_available=_q_money(cash_available),
        cash_frozen=_q_money(cash_frozen),
        prev_close_total_asset=(
            _q_money(prev_close_total_asset)
            if prev_close_total_asset is not None
            else updated.account.prev_close_total_asset
        ),
        net_cash_transfer_today=updated.account.net_cash_transfer_today,
    )
    updated.positions = new_positions
    updated.trading_date = local_dt.date().isoformat()
    updated.updated_at = local_dt.isoformat(timespec="seconds")
    return updated


def compute_portfolio_snapshot(
    ledger: PortfolioLedger,
    quotes: dict[str, Quote],
    current_time: datetime,
    sync_health: SyncHealthState = SyncHealthState.INIT,
    active_source: str = "",
    stale_seconds: float = 0.0,
    last_error: str = "",
) -> PortfolioSnapshot:
    """结合账本与实时行情生成供 UI/Web 消费的只读 PortfolioSnapshot。

    Args:
        ledger: 本地持仓账本。
        quotes: 以标准代码为键的实时行情字典。
        current_time: 当前时刻。
        sync_health: 行情链路健康态。
        active_source: 当前生效行情源名称。
        stale_seconds: 距离上次成功刷新的秒数。
        last_error: 最近一次链路错误信息。

    Returns:
        不可变 PortfolioSnapshot。
    """
    local_dt = _to_china_dt(current_time)
    today_str = local_dt.date().isoformat()
    session_state = classify_market_session(local_dt)

    # 聚合当日各标的买卖资金流（用于单票当日盈亏与固定分母计算）
    buy_outflow_by_symbol: dict[str, Decimal] = {}
    sell_inflow_by_symbol: dict[str, Decimal] = {}
    for trade in ledger.intraday_trades:
        if trade.trade_date != today_str:
            continue

        gross = trade.price * Decimal(trade.quantity)
        if trade.side == TradeSide.BUY:
            buy_outflow_by_symbol[trade.symbol] = (
                buy_outflow_by_symbol.get(trade.symbol, ZERO) + gross + trade.fee_total
            )
        else:
            sell_inflow_by_symbol[trade.symbol] = (
                sell_inflow_by_symbol.get(trade.symbol, ZERO) + gross - trade.fee_total
            )

    raw_position_metrics: list[dict[str, object]] = []
    total_market_value = ZERO
    total_holding_cost = ZERO
    total_holding_pnl = ZERO
    total_realized_pnl = ZERO
    fallback_daily_pnl_sum = ZERO
    fallback_daily_base_sum = ZERO

    for position in ledger.positions:
        total_realized_pnl += position.realized_pnl_cum
        quote = quotes.get(position.symbol)
        buy_outflow = buy_outflow_by_symbol.get(position.symbol, ZERO)
        sell_inflow = sell_inflow_by_symbol.get(position.symbol, ZERO)

        has_live_quote = False
        is_suspended = False
        open_price = ZERO
        high_price = ZERO
        low_price = ZERO
        resolved_name = position.name

        if quote is not None:
            if quote.name:
                resolved_name = quote.name
            open_price = quote.open_price
            high_price = quote.high_price
            low_price = quote.low_price
            is_suspended = quote.is_suspended

            if quote.last_price > ZERO:
                last_price = quote.last_price
                has_live_quote = True
            elif quote.prev_close > ZERO:
                last_price = quote.prev_close
                is_suspended = True
            else:
                last_price = position.avg_cost_price

            prev_close_price = quote.prev_close if quote.prev_close > ZERO else last_price
        else:
            last_price = position.avg_cost_price
            prev_close_price = position.avg_cost_price

        market_value = _q_money(last_price * Decimal(position.quantity))
        prev_close_mv = _q_money(prev_close_price * Decimal(position.prev_close_quantity))
        daily_pnl = _q_money(market_value - prev_close_mv + sell_inflow - buy_outflow)
        daily_base = _q_money(prev_close_mv + buy_outflow)
        fallback_daily_pnl_sum += daily_pnl
        fallback_daily_base_sum += daily_base

        if position.quantity <= 0:
            continue

        holding_cost = _q_money(position.avg_cost_price * Decimal(position.quantity))
        holding_pnl = _q_money(market_value - holding_cost)
        holding_pnl_rate = _safe_divide(holding_pnl, holding_cost)
        cum_pnl = _q_money(holding_pnl + position.realized_pnl_cum)
        diluted_cost_price = _q_price(position.net_invested_amount / Decimal(position.quantity))
        change_percent = _safe_divide(last_price - prev_close_price, prev_close_price)
        daily_pnl_rate = _safe_divide(daily_pnl, daily_base)

        total_market_value += market_value
        total_holding_cost += holding_cost
        total_holding_pnl += holding_pnl

        raw_position_metrics.append(
            {
                "position": position,
                "resolved_name": resolved_name,
                "last_price": last_price,
                "prev_close_price": prev_close_price,
                "open_price": open_price,
                "high_price": high_price,
                "low_price": low_price,
                "change_percent": change_percent,
                "market_value": market_value,
                "holding_cost": holding_cost,
                "holding_pnl": holding_pnl,
                "holding_pnl_rate": holding_pnl_rate,
                "cum_pnl": cum_pnl,
                "diluted_cost_price": diluted_cost_price,
                "daily_pnl": daily_pnl,
                "daily_pnl_rate": daily_pnl_rate,
                "has_live_quote": has_live_quote,
                "is_suspended": is_suspended,
            }
        )

    total_market_value = _q_money(total_market_value)
    total_holding_cost = _q_money(total_holding_cost)
    total_holding_pnl = _q_money(total_holding_pnl)
    total_realized_pnl = _q_money(total_realized_pnl)
    total_cum_pnl = _q_money(total_holding_pnl + total_realized_pnl)

    cash_available = _q_money(ledger.account.cash_available)
    cash_frozen = _q_money(ledger.account.cash_frozen)
    total_asset = _q_money(total_market_value + cash_available + cash_frozen)
    position_ratio = _safe_divide(total_market_value, total_asset)
    total_holding_pnl_rate = _safe_divide(total_holding_pnl, total_holding_cost)

    if ledger.account.prev_close_total_asset > ZERO:
        account_daily_pnl = _q_money(
            total_asset - ledger.account.prev_close_total_asset - ledger.account.net_cash_transfer_today
        )
        positive_transfer = max(ZERO, ledger.account.net_cash_transfer_today)
        account_daily_base = _q_money(ledger.account.prev_close_total_asset + positive_transfer)
        account_daily_pnl_rate = _safe_divide(account_daily_pnl, account_daily_base)
    else:
        account_daily_pnl = _q_money(fallback_daily_pnl_sum)
        fallback_total_base = _q_money(fallback_daily_base_sum + cash_available + cash_frozen)
        account_daily_pnl_rate = _safe_divide(account_daily_pnl, fallback_total_base)

    position_snapshots: list[PositionSnapshot] = []
    for item in raw_position_metrics:
        position_obj = item["position"]
        assert isinstance(position_obj, PositionRecord)
        market_val = item["market_value"]
        assert isinstance(market_val, Decimal)
        weight_ratio = _safe_divide(market_val, total_asset)

        position_snapshots.append(
            PositionSnapshot(
                symbol=position_obj.symbol,
                name=str(item["resolved_name"]),
                security_type=position_obj.security_type,
                quantity=position_obj.quantity,
                prev_close_quantity=position_obj.prev_close_quantity,
                avg_cost_price=position_obj.avg_cost_price,
                diluted_cost_price=item["diluted_cost_price"],  # type: ignore[arg-type]
                last_price=item["last_price"],  # type: ignore[arg-type]
                prev_close_price=item["prev_close_price"],  # type: ignore[arg-type]
                open_price=item["open_price"],  # type: ignore[arg-type]
                high_price=item["high_price"],  # type: ignore[arg-type]
                low_price=item["low_price"],  # type: ignore[arg-type]
                change_percent=item["change_percent"],  # type: ignore[arg-type]
                market_value=market_val,
                holding_cost=item["holding_cost"],  # type: ignore[arg-type]
                holding_pnl=item["holding_pnl"],  # type: ignore[arg-type]
                holding_pnl_rate=item["holding_pnl_rate"],  # type: ignore[arg-type]
                realized_pnl_cum=position_obj.realized_pnl_cum,
                cum_pnl=item["cum_pnl"],  # type: ignore[arg-type]
                daily_pnl=item["daily_pnl"],  # type: ignore[arg-type]
                daily_pnl_rate=item["daily_pnl_rate"],  # type: ignore[arg-type]
                weight_ratio=weight_ratio,
                has_live_quote=bool(item["has_live_quote"]),
                is_suspended=bool(item["is_suspended"]),
            )
        )

    return PortfolioSnapshot(
        generated_at=local_dt.isoformat(timespec="seconds"),
        trading_date=ledger.trading_date or today_str,
        session_state=session_state,
        sync_health=sync_health,
        active_source=active_source,
        stale_seconds=max(0.0, stale_seconds),
        total_asset=total_asset,
        total_market_value=total_market_value,
        cash_available=cash_available,
        cash_frozen=cash_frozen,
        position_ratio=position_ratio,
        daily_pnl=account_daily_pnl,
        daily_pnl_rate=account_daily_pnl_rate,
        total_holding_pnl=total_holding_pnl,
        total_holding_pnl_rate=total_holding_pnl_rate,
        total_realized_pnl=total_realized_pnl,
        total_cum_pnl=total_cum_pnl,
        positions=tuple(position_snapshots),
        last_error=last_error,
    )
