"""持仓账本计算与状态变更引擎（移动加权平均成本 + 固定分母当日盈亏）。

职责：
1. 执行记买卖成交、持仓快照校准、银证转账与交易日切换；
2. 结合实时行情计算只读 PortfolioSnapshot（总资产、当日盈亏、持仓浮盈、已实现盈亏、摊薄保本价、仓位）。
边界：纯领域逻辑，所有修改针对内存中的账本副本或显式传入对象，不负责加锁、网络或落盘。
"""

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from carputer_stock.domain.fees import estimate_trade_fee
from carputer_stock.domain.market_hours import (
    CHINA_TZ,
    MarketSessionState,
    classify_market_session,
    resolve_effective_trading_date,
)
from carputer_stock.domain.models import (
    AccountState,
    CashTransferRecord,
    ClearedPositionSummary,
    PortfolioLedger,
    PortfolioSnapshot,
    PositionRecord,
    PositionSnapshot,
    Quote,
    SyncHealthState,
    TradeRecord,
    normalize_execution_time,
    TradeSide,
    WatchlistGroup,
    WatchlistGroupSnapshot,
    WatchlistItem,
    WatchlistItemSnapshot,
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


def _extract_valuation_fields(
    quote: Quote | None,
    security_type: SecurityType,
) -> dict[str, object]:
    """从 Quote 提取估值与盘口扩展字段；ETF 强制屏蔽 PE/PB 避免展示无意义零值。"""
    if quote is None:
        return {
            "pe_dynamic": None,
            "pe_static": None,
            "pe_ttm": None,
            "pb": None,
            "total_market_cap": None,
            "float_market_cap": None,
            "turnover_rate": None,
            "amplitude": None,
            "volume_lots": None,
            "amount_wan": None,
            "limit_up_price": None,
            "limit_down_price": None,
        }

    is_etf = security_type == SecurityType.ETF
    return {
        "pe_dynamic": None if is_etf else quote.pe_dynamic,
        "pe_static": None if is_etf else quote.pe_static,
        "pe_ttm": None if is_etf else quote.pe_ttm,
        "pb": None if is_etf else quote.pb,
        "total_market_cap": quote.total_market_cap,
        "float_market_cap": quote.float_market_cap,
        "turnover_rate": quote.turnover_rate,
        "amplitude": quote.amplitude,
        "volume_lots": quote.volume_lots,
        "amount_wan": quote.amount_wan,
        "limit_up_price": quote.limit_up_price,
        "limit_down_price": quote.limit_down_price,
    }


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
    today_str = resolve_effective_trading_date(local_dt).isoformat()

    if not ledger.trading_date:
        ledger.trading_date = today_str
        return False

    if ledger.trading_date >= today_str:
        return False

    # 仅在真正进入下一 A 股交易日（交易日 >= 08:30）时归档上一交易日流水并清理已清仓零股
    if ledger.intraday_trades:
        ledger.trade_history.extend(ledger.intraday_trades)
        ledger.intraday_trades = []

    retained_positions: list[PositionRecord] = []
    archived_delta = ZERO
    for position in ledger.positions:
        if position.quantity <= 0:
            archived_delta += position.realized_pnl_cum
            continue

        position.prev_close_quantity = position.quantity
        retained_positions.append(position)

    ledger.positions = retained_positions
    ledger.account.archived_realized_pnl = _q_money(ledger.account.archived_realized_pnl + archived_delta)
    # 重置为 0，由新交易日实时行情中的昨收价自动推导基准（避免周末/盘前误用前一日昨收价）
    ledger.account.prev_close_total_asset = ZERO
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
    execution_time: str = "",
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
        current_time: 记账时刻，确定账本交易日；不能用作分时图的成交坐标。
        execution_time: 该交易日实际成交时刻（HH:MM 或 HH:MM:SS）；未知留空。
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
    today_str = resolve_effective_trading_date(local_dt).isoformat()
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

    resolved_name = name.strip() or (existing.name if existing is not None else symbol)
    trade_record = TradeRecord(
        execution_time=normalize_execution_time(execution_time),
        trade_date=today_str,
        symbol=symbol,
        side=side,
        quantity=quantity,
        price=price,
        fee_total=fee_total,
        fee_is_estimated=fee_is_estimated,
        timestamp=local_dt.isoformat(timespec="seconds"),
        name=resolved_name,
    )
    updated.intraday_trades.append(trade_record)
    updated.updated_at = local_dt.isoformat(timespec="seconds")
    return updated, trade_record


class TradeUndoBaselineMismatch(ValueError):
    """事前基线无法重放出当前状态，调用方可尝试其他可信基线。"""


@dataclass(frozen=True)
class TradeUndoEntry:
    """重放输入。品种参数为空字符串表示当时由系统推断，None 表示旧记录未保存。"""

    trade: TradeRecord
    security_type_input: str | None


def _replay_trade_undo_suffix(
    baseline: PortfolioLedger,
    entries: Sequence[TradeUndoEntry],
    security_types: Mapping[str, SecurityType],
    skip_index: int | None = None,
) -> PortfolioLedger:
    """从同日财务基线按记账顺序重放，使用已入账费用。"""
    replayed = PortfolioLedger(
        trading_date=baseline.trading_date,
        account=deepcopy(baseline.account),
        positions=deepcopy(baseline.positions),
    )
    changed_symbol = entries[skip_index].trade.symbol if skip_index is not None else ""
    for index, entry in enumerate(entries):
        if index == skip_index:
            continue
        trade = entry.trade
        type_input = entry.security_type_input
        if type_input is None:
            # 旧流水只记录了成交结果，移除首笔建仓之后无法证明后续首买的原始品种参数。
            opens_affected_position = (
                trade.symbol == changed_symbol
                and trade.side == TradeSide.BUY
                and _find_position(replayed, trade.symbol) is None
            )
            if opens_affected_position:
                raise ValueError("后续首笔建仓未保存原始证券类型")
            trade_type = security_types.get(trade.symbol)
        else:
            trade_type = SecurityType(type_input) if type_input else None
        replayed, recorded = record_trade(
            ledger=replayed,
            raw_symbol=trade.symbol,
            side=trade.side,
            quantity=trade.quantity,
            price=trade.price,
            current_time=datetime.fromisoformat(trade.timestamp),
            name=trade.name,
            security_type=trade_type,
            fee_override=trade.fee_total,
            execution_time=trade.execution_time,
        )
        if recorded.trade_date != baseline.trading_date:
            raise ValueError("该成交不属于可重放的交易日")
        replayed.intraday_trades.clear()
    return replayed


def undo_trade_from_baseline(
    ledger: PortfolioLedger,
    baseline: PortfolioLedger,
    entries: Sequence[TradeUndoEntry],
    target_index: int,
    current_time: datetime,
) -> PortfolioLedger:
    """先核对完整后缀，再移除指定序号成交并重放，返回更新后的账本副本。

    entries 按实际记账顺序排列，是当前日流水的非空连续后缀。按序号处理同秒同价同量成交。
    基线不匹配时抛出 TradeUndoBaselineMismatch。撤销令后续成交不再有效时抛出 ValueError。
    两个输入账本均保持原状，当前非财务设置沿用至结果。
    """
    if baseline.trading_date != ledger.trading_date or not 0 <= target_index < len(entries):
        raise TradeUndoBaselineMismatch("缺少该成交当日的有效事前状态")
    trades = [entry.trade for entry in entries]
    prefix_count = len(ledger.intraday_trades) - len(trades)
    if prefix_count < 0 or ledger.intraday_trades[prefix_count:] != trades:
        raise TradeUndoBaselineMismatch("事前状态与当前成交顺序不一致")

    security_types = {position.symbol: position.security_type for position in ledger.positions}
    try:
        replayed = _replay_trade_undo_suffix(baseline, entries, security_types)
    except (ValueError, ArithmeticError) as exc:
        raise TradeUndoBaselineMismatch("事前状态无法重放当前成交") from exc

    current_positions = {position.symbol: position for position in ledger.positions}
    replayed_positions = {position.symbol: position for position in replayed.positions}
    if replayed.account != ledger.account or replayed_positions.keys() != current_positions.keys():
        raise TradeUndoBaselineMismatch("事前状态重算结果与当前账本不一致")
    for symbol, position in replayed_positions.items():
        # 实时行情可补全简称，核对财务状态时忽略这一显示字段。
        position.name = current_positions[symbol].name
        if position != current_positions[symbol]:
            raise TradeUndoBaselineMismatch("事前状态重算结果与当前持仓不一致")

    try:
        corrected = _replay_trade_undo_suffix(baseline, entries, security_types, skip_index=target_index)
    except (ValueError, ArithmeticError) as exc:
        raise ValueError("撤销后，后续成交无法按现有持仓重新入账") from exc

    updated = deepcopy(ledger)
    symbol = trades[target_index].symbol
    corrected_position = _find_position(corrected, symbol)
    if corrected_position is None:
        updated.positions = [position for position in updated.positions if position.symbol != symbol]
    else:
        corrected_position.name = current_positions[symbol].name
        updated.positions = [
            corrected_position if position.symbol == symbol else position for position in updated.positions
        ]
    updated.account.cash_available = corrected.account.cash_available
    del updated.intraday_trades[prefix_count + target_index]
    updated.updated_at = _to_china_dt(current_time).isoformat(timespec="seconds")
    return updated


def _estimate_total_asset(ledger: PortfolioLedger, quotes: dict[str, Quote] | None = None) -> Decimal:
    """按最新行情（无行情时回退持仓均价）估算账本当前总资产，用于净值申赎折算份额。"""
    market_val = ZERO
    quote_map = quotes or {}
    for pos in ledger.positions:
        if pos.quantity <= 0:
            continue
        quote = quote_map.get(pos.symbol)
        if quote is not None and quote.last_price > ZERO:
            price = quote.last_price
        elif quote is not None and quote.prev_close > ZERO:
            price = quote.prev_close
        else:
            price = pos.avg_cost_price
        market_val += price * Decimal(pos.quantity)

    return _q_money(market_val + ledger.account.cash_available + ledger.account.cash_frozen)


def record_cash_transfer(
    ledger: PortfolioLedger,
    amount: Decimal,
    current_time: datetime,
    quotes: dict[str, Quote] | None = None,
    note: str = "",
) -> PortfolioLedger:
    """记录银证转入（正数）或转出（负数），按当前单位净值（NAV）申购/赎回份额并更新可用资金。

    Args:
        ledger: 当前账本（不修改原对象）。
        amount: 变动金额（元，非零；正为转入，负为转出）。
        current_time: 操作时间。
        quotes: 可选实时行情字典，用于按转账前精确总资产计算当前单位净值。
        note: 可选转账备注说明（如银行转存/转取）。

    Returns:
        更新后的新 PortfolioLedger（并在 cash_transfers 末尾追加本次转账流水）。
    """
    if amount == ZERO:
        raise ValueError("银证转账金额不能为 0")

    updated = deepcopy(ledger)
    local_dt = _to_china_dt(current_time)
    transfer_date = resolve_effective_trading_date(local_dt).isoformat()
    if not updated.trading_date:
        updated.trading_date = transfer_date

    # 基金净值法：转账前先求当前单位净值，按该净值申购/赎回份额，确保转账前后单位净值严格不变
    pre_asset = _estimate_total_asset(updated, quotes)
    if updated.account.nav_shares <= ZERO and pre_asset > ZERO:
        # 历史账本首次启用净值时，自动按「当前总资产 - 累计总盈亏」反推初始份额
        pre_snap = compute_portfolio_snapshot(updated, quotes or {}, local_dt)
        inferred_shares = pre_asset - pre_snap.total_cum_pnl
        if inferred_shares > ZERO:
            updated.account.nav_shares = _q_price(inferred_shares)

    if updated.account.nav_shares > ZERO and pre_asset > ZERO:
        current_nav = pre_asset / updated.account.nav_shares
        delta_shares = amount / current_nav
        updated.account.nav_shares = max(ZERO, _q_price(updated.account.nav_shares + delta_shares))
    elif amount > ZERO:
        updated.account.nav_shares = _q_price(updated.account.nav_shares + amount)

    updated.account.cash_available = _q_money(updated.account.cash_available + amount)
    updated.account.net_cash_transfer_today = _q_money(updated.account.net_cash_transfer_today + amount)
    direction = "CASH_IN" if amount > ZERO else "CASH_OUT"
    clean_note = note.strip() or ("银证转入" if direction == "CASH_IN" else "银证转出")
    updated.cash_transfers.append(
        CashTransferRecord(
            transfer_date=transfer_date,
            direction=direction,
            amount=_q_money(abs(amount)),
            timestamp=local_dt.isoformat(timespec="seconds"),
            note=clean_note,
        )
    )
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
    当日已清仓记录保留至下一交易日归档；新持仓默认以当前数量初始化昨仓。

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
    local_dt = _to_china_dt(current_time)
    rollover_trading_day_if_needed(updated, {}, local_dt)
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

    # 校准表只描述当前持有的证券。卖清记录仍承载当天买卖净额、昨仓及累计已实现盈亏。
    held_symbols = {position.symbol for position in new_positions}
    new_positions.extend(
        position for position in updated.positions if position.quantity == 0 and position.symbol not in held_symbols
    )
    updated.account = AccountState(
        cash_available=_q_money(cash_available),
        cash_frozen=_q_money(cash_frozen),
        prev_close_total_asset=(
            _q_money(prev_close_total_asset)
            if prev_close_total_asset is not None
            else updated.account.prev_close_total_asset
        ),
        net_cash_transfer_today=updated.account.net_cash_transfer_today,
        archived_realized_pnl=updated.account.archived_realized_pnl,
        nav_shares=updated.account.nav_shares,
    )
    updated.positions = new_positions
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
    today_str = resolve_effective_trading_date(local_dt).isoformat()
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
    total_realized_pnl = ledger.account.archived_realized_pnl
    fallback_daily_pnl_sum = ZERO
    fallback_prev_mv_sum = ZERO
    total_buy_outflow_today = sum(buy_outflow_by_symbol.values(), ZERO)
    total_sell_inflow_today = sum(sell_inflow_by_symbol.values(), ZERO)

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
        fallback_prev_mv_sum += prev_close_mv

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
                "quote": quote,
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

    # 基金单位净值与时间加权累计收益率（不受银证转入/转出干扰）
    if ledger.account.nav_shares > ZERO and total_asset >= ZERO:
        raw_nav = total_asset / ledger.account.nav_shares
        unit_nav = _q_price(raw_nav)
        total_cum_pnl_rate = _q_ratio(raw_nav - Decimal("1"))
    else:
        inferred_principal = total_asset - total_cum_pnl
        if inferred_principal > ZERO and total_asset > ZERO:
            raw_nav = total_asset / inferred_principal
            unit_nav = _q_price(raw_nav)
            total_cum_pnl_rate = _q_ratio(raw_nav - Decimal("1"))
        else:
            unit_nav = Decimal("1.0000")
            total_cum_pnl_rate = ZERO

    if ledger.account.prev_close_total_asset > ZERO:
        account_daily_pnl = _q_money(
            total_asset - ledger.account.prev_close_total_asset - ledger.account.net_cash_transfer_today
        )
        positive_transfer = max(ZERO, ledger.account.net_cash_transfer_today)
        account_daily_base = _q_money(ledger.account.prev_close_total_asset + positive_transfer)
        account_daily_pnl_rate = _safe_divide(account_daily_pnl, account_daily_base)
    else:
        account_daily_pnl = _q_money(fallback_daily_pnl_sum)
        # 反推昨日收盘现金，避免盘中卖出回款同时计入昨仓市值与当前现金导致分母双算
        inferred_prev_cash = _q_money(
            cash_available
            + cash_frozen
            - total_sell_inflow_today
            + total_buy_outflow_today
            - ledger.account.net_cash_transfer_today
        )
        positive_transfer = max(ZERO, ledger.account.net_cash_transfer_today)
        inferred_prev_total = max(ZERO, _q_money(fallback_prev_mv_sum + inferred_prev_cash))
        account_daily_base = _q_money(inferred_prev_total + positive_transfer)
        account_daily_pnl_rate = _safe_divide(account_daily_pnl, account_daily_base)

    position_snapshots: list[PositionSnapshot] = []
    for item in raw_position_metrics:
        position_obj = item["position"]
        assert isinstance(position_obj, PositionRecord)
        quote_obj = item["quote"]
        assert quote_obj is None or isinstance(quote_obj, Quote)
        market_val = item["market_value"]
        assert isinstance(market_val, Decimal)
        weight_ratio = _safe_divide(market_val, total_asset)
        val_fields = _extract_valuation_fields(quote_obj, position_obj.security_type)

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
                pe_dynamic=val_fields["pe_dynamic"],  # type: ignore[arg-type]
                pe_static=val_fields["pe_static"],  # type: ignore[arg-type]
                pe_ttm=val_fields["pe_ttm"],  # type: ignore[arg-type]
                pb=val_fields["pb"],  # type: ignore[arg-type]
                total_market_cap=val_fields["total_market_cap"],  # type: ignore[arg-type]
                float_market_cap=val_fields["float_market_cap"],  # type: ignore[arg-type]
                turnover_rate=val_fields["turnover_rate"],  # type: ignore[arg-type]
                amplitude=val_fields["amplitude"],  # type: ignore[arg-type]
                volume_lots=val_fields["volume_lots"],  # type: ignore[arg-type]
                amount_wan=val_fields["amount_wan"],  # type: ignore[arg-type]
                limit_up_price=val_fields["limit_up_price"],  # type: ignore[arg-type]
                limit_down_price=val_fields["limit_down_price"],  # type: ignore[arg-type]
            )
        )

    held_symbols = {pos.symbol for pos in position_snapshots}
    watchlist_snapshots: list[WatchlistGroupSnapshot] = []
    for group in ledger.watchlist_groups:
        item_snapshots: list[WatchlistItemSnapshot] = []
        for watch_item in group.items:
            quote = quotes.get(watch_item.symbol)
            has_live = False
            is_susp = False
            w_name = watch_item.name
            w_last = ZERO
            w_prev = ZERO
            w_open = ZERO
            w_high = ZERO
            w_low = ZERO
            if quote is not None:
                if quote.name:
                    w_name = quote.name
                w_open = quote.open_price
                w_high = quote.high_price
                w_low = quote.low_price
                is_susp = quote.is_suspended
                if quote.last_price > ZERO:
                    w_last = quote.last_price
                    has_live = True
                elif quote.prev_close > ZERO:
                    w_last = quote.prev_close
                    is_susp = True
                w_prev = quote.prev_close if quote.prev_close > ZERO else w_last

            w_chg = _safe_divide(w_last - w_prev, w_prev) if w_prev > ZERO else ZERO
            w_val = _extract_valuation_fields(quote, watch_item.security_type)
            item_snapshots.append(
                WatchlistItemSnapshot(
                    symbol=watch_item.symbol,
                    name=w_name,
                    security_type=watch_item.security_type,
                    note=watch_item.note,
                    last_price=w_last,
                    prev_close_price=w_prev,
                    open_price=w_open,
                    high_price=w_high,
                    low_price=w_low,
                    change_percent=w_chg,
                    is_held=watch_item.symbol in held_symbols,
                    has_live_quote=has_live,
                    is_suspended=is_susp,
                    pe_dynamic=w_val["pe_dynamic"],  # type: ignore[arg-type]
                    pe_static=w_val["pe_static"],  # type: ignore[arg-type]
                    pe_ttm=w_val["pe_ttm"],  # type: ignore[arg-type]
                    pb=w_val["pb"],  # type: ignore[arg-type]
                    total_market_cap=w_val["total_market_cap"],  # type: ignore[arg-type]
                    float_market_cap=w_val["float_market_cap"],  # type: ignore[arg-type]
                    turnover_rate=w_val["turnover_rate"],  # type: ignore[arg-type]
                    amplitude=w_val["amplitude"],  # type: ignore[arg-type]
                    volume_lots=w_val["volume_lots"],  # type: ignore[arg-type]
                    amount_wan=w_val["amount_wan"],  # type: ignore[arg-type]
                    limit_up_price=w_val["limit_up_price"],  # type: ignore[arg-type]
                    limit_down_price=w_val["limit_down_price"],  # type: ignore[arg-type]
                )
            )
        watchlist_snapshots.append(
            WatchlistGroupSnapshot(
                group_id=group.group_id,
                name=group.name,
                items=tuple(item_snapshots),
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
        watchlist_groups=tuple(watchlist_snapshots),
        last_error=last_error,
        unit_nav=unit_nav,
        total_cum_pnl_rate=total_cum_pnl_rate,
    )


def upsert_watchlist_group(
    ledger: PortfolioLedger,
    group_id: str,
    name: str,
    current_time: datetime,
) -> PortfolioLedger:
    """新建或重命名自选股分组。"""
    clean_id = group_id.strip()
    clean_name = name.strip()
    if not clean_id or not clean_name:
        raise ValueError("分组 ID 和名称不能为空")

    updated = deepcopy(ledger)
    for group in updated.watchlist_groups:
        if group.group_id == clean_id:
            group.name = clean_name
            updated.updated_at = _to_china_dt(current_time).isoformat(timespec="seconds")
            return updated

    updated.watchlist_groups.append(WatchlistGroup(group_id=clean_id, name=clean_name, items=[]))
    updated.updated_at = _to_china_dt(current_time).isoformat(timespec="seconds")
    return updated


def delete_watchlist_group(
    ledger: PortfolioLedger,
    group_id: str,
    current_time: datetime,
) -> PortfolioLedger:
    """删除指定自选分组（至少保留 1 个分组）。"""
    clean_id = group_id.strip()
    updated = deepcopy(ledger)
    remaining = [group for group in updated.watchlist_groups if group.group_id != clean_id]
    if len(remaining) == len(updated.watchlist_groups):
        raise ValueError(f"未找到自选分组: {clean_id}")

    if not remaining:
        raise ValueError("至少需要保留一个自选分组")

    updated.watchlist_groups = remaining
    updated.updated_at = _to_china_dt(current_time).isoformat(timespec="seconds")
    return updated


def add_watchlist_items(
    ledger: PortfolioLedger,
    group_id: str,
    items_input: list[dict[str, object]],
    current_time: datetime,
) -> PortfolioLedger:
    """向指定自选分组批量添加自选股（自动规范代码并去重）。"""
    return add_watchlist_items_to_groups(ledger, [group_id], items_input, current_time)


def add_watchlist_items_to_groups(
    ledger: PortfolioLedger,
    group_ids: list[str],
    items_input: list[dict[str, object]],
    current_time: datetime,
) -> PortfolioLedger:
    """向一个或多个自选分组批量添加自选股（允许单只股票同时属于多个分组）。"""
    clean_ids: list[str] = []
    seen_ids: set[str] = set()
    for raw_id in group_ids:
        cid = str(raw_id).strip()
        if cid and cid not in seen_ids:
            seen_ids.add(cid)
            clean_ids.append(cid)

    if not clean_ids:
        raise ValueError("至少需要指定一个目标自选分组")

    updated = deepcopy(ledger)
    group_map = {group.group_id: group for group in updated.watchlist_groups}
    target_groups: list[WatchlistGroup] = []
    for cid in clean_ids:
        group = group_map.get(cid)
        if group is None:
            raise ValueError(f"未找到自选分组: {cid}")
        target_groups.append(group)

    normalized_entries: list[WatchlistItem] = []
    for raw_item in items_input:
        if isinstance(raw_item, str):
            raw_sym = raw_item
            raw_name = ""
            raw_note = ""
        elif isinstance(raw_item, dict):
            raw_sym = str(raw_item.get("symbol", ""))
            raw_name = str(raw_item.get("name", "")).strip()
            raw_note = str(raw_item.get("note", "")).strip()
        else:
            continue

        symbol = normalize_symbol(raw_sym)
        name = raw_name or symbol
        sec_type = infer_security_type(symbol)
        normalized_entries.append(WatchlistItem(symbol=symbol, name=name, security_type=sec_type, note=raw_note))

    for target_group in target_groups:
        existing_map = {item.symbol: index for index, item in enumerate(target_group.items)}
        for new_item in normalized_entries:
            if new_item.symbol in existing_map:
                old_item = target_group.items[existing_map[new_item.symbol]]
                merged_name = new_item.name if new_item.name != new_item.symbol else old_item.name
                merged_note = new_item.note or old_item.note
                target_group.items[existing_map[new_item.symbol]] = WatchlistItem(
                    symbol=new_item.symbol,
                    name=merged_name,
                    security_type=new_item.security_type,
                    note=merged_note,
                )
            else:
                existing_map[new_item.symbol] = len(target_group.items)
                target_group.items.append(new_item)

    updated.updated_at = _to_china_dt(current_time).isoformat(timespec="seconds")
    return updated


def set_watchlist_item_groups(
    ledger: PortfolioLedger,
    raw_symbol: str,
    target_group_ids: list[str],
    current_time: datetime,
    name: str = "",
    note: str = "",
) -> PortfolioLedger:
    """设置单只自选股所属的多个分组（加入已选分组、移出未选分组）。"""
    symbol = normalize_symbol(raw_symbol)
    updated = deepcopy(ledger)
    valid_ids = {group.group_id for group in updated.watchlist_groups}

    desired_ids: set[str] = set()
    for raw_id in target_group_ids:
        cid = str(raw_id).strip()
        if not cid:
            continue
        if cid not in valid_ids:
            raise ValueError(f"未找到自选分组: {cid}")
        desired_ids.add(cid)

    existing_name = ""
    existing_note = ""
    for group in updated.watchlist_groups:
        for item in group.items:
            if item.symbol == symbol:
                if not existing_name and item.name and item.name != symbol:
                    existing_name = item.name
                if not existing_note and item.note:
                    existing_note = item.note

    resolved_name = name.strip() or existing_name or symbol
    resolved_note = note.strip() or existing_note
    sec_type = infer_security_type(symbol)

    for group in updated.watchlist_groups:
        in_group_idx = next((idx for idx, item in enumerate(group.items) if item.symbol == symbol), None)
        if group.group_id in desired_ids:
            if in_group_idx is None:
                group.items.append(
                    WatchlistItem(
                        symbol=symbol,
                        name=resolved_name,
                        security_type=sec_type,
                        note=resolved_note,
                    )
                )
            else:
                old = group.items[in_group_idx]
                group.items[in_group_idx] = WatchlistItem(
                    symbol=symbol,
                    name=resolved_name if resolved_name != symbol else old.name,
                    security_type=sec_type,
                    note=note.strip() or old.note,
                )
        elif in_group_idx is not None:
            group.items.pop(in_group_idx)

    updated.updated_at = _to_china_dt(current_time).isoformat(timespec="seconds")
    return updated


def import_watchlist_groups(
    ledger: PortfolioLedger,
    groups_input: list[dict[str, object]],
    current_time: datetime,
    replace_all: bool = False,
) -> PortfolioLedger:
    """批量导入多个自选股分组（允许单只股票归属多个分组，不改动持仓与资金）。

    Args:
        ledger: 当前账本（不修改原对象）。
        groups_input: 分组字典列表，每组含 name、items（可选 group_id）。
        current_time: 导入时间。
        replace_all: True 时用导入分组完整替换现有自选分组；False 时按 group_id 或名称合并。

    Returns:
        更新后的新 PortfolioLedger。
    """
    if not isinstance(groups_input, list) or not groups_input:
        raise ValueError("导入数据至少需要包含一个自选股分组")

    updated = deepcopy(ledger)
    if replace_all:
        updated.watchlist_groups = []

    by_id = {group.group_id: group for group in updated.watchlist_groups}
    by_name = {group.name: group for group in updated.watchlist_groups}
    next_seq = len(updated.watchlist_groups) + 1

    for raw_group in groups_input:
        if not isinstance(raw_group, dict):
            continue

        group_name = str(raw_group.get("name", "")).strip()
        raw_gid = str(raw_group.get("group_id", "")).strip()
        if not group_name:
            raise ValueError("导入的自选分组缺少 name 字段")

        raw_items = raw_group.get("items", [])
        if not isinstance(raw_items, list):
            raise ValueError(f"自选分组「{group_name}」的 items 必须为数组")

        target_group = by_id.get(raw_gid) if raw_gid else None
        if target_group is None:
            target_group = by_name.get(group_name)

        if target_group is None:
            resolved_id = raw_gid or f"grp_{next_seq}"
            while resolved_id in by_id:
                next_seq += 1
                resolved_id = f"grp_{next_seq}"
            next_seq += 1
            target_group = WatchlistGroup(group_id=resolved_id, name=group_name, items=[])
            updated.watchlist_groups.append(target_group)
            by_id[resolved_id] = target_group
            by_name[group_name] = target_group
        else:
            target_group.name = group_name
            by_name[group_name] = target_group

        existing_map = {item.symbol: idx for idx, item in enumerate(target_group.items)}
        for raw_entry in raw_items:
            if isinstance(raw_entry, str):
                raw_sym = raw_entry
                item_name = ""
                item_note = ""
            elif isinstance(raw_entry, dict):
                raw_sym = str(raw_entry.get("symbol", ""))
                item_name = str(raw_entry.get("name", "")).strip()
                item_note = str(raw_entry.get("note", "")).strip()
            else:
                continue

            if not raw_sym.strip():
                continue

            symbol = normalize_symbol(raw_sym)
            sec_type = infer_security_type(symbol)
            resolved_name = item_name or symbol
            if symbol in existing_map:
                old = target_group.items[existing_map[symbol]]
                target_group.items[existing_map[symbol]] = WatchlistItem(
                    symbol=symbol,
                    name=resolved_name if resolved_name != symbol else old.name,
                    security_type=sec_type,
                    note=item_note or old.note,
                )
            else:
                existing_map[symbol] = len(target_group.items)
                target_group.items.append(
                    WatchlistItem(
                        symbol=symbol,
                        name=resolved_name,
                        security_type=sec_type,
                        note=item_note,
                    )
                )

    if not updated.watchlist_groups:
        raise ValueError("导入数据中未找到有效的自选股分组")

    updated.updated_at = _to_china_dt(current_time).isoformat(timespec="seconds")
    return updated


def remove_watchlist_item(
    ledger: PortfolioLedger,
    group_id: str,
    raw_symbol: str,
    current_time: datetime,
) -> PortfolioLedger:
    """从指定自选分组移除单只自选股。"""
    clean_id = group_id.strip()
    symbol = normalize_symbol(raw_symbol)
    updated = deepcopy(ledger)

    for group in updated.watchlist_groups:
        if group.group_id == clean_id:
            before = len(group.items)
            group.items = [item for item in group.items if item.symbol != symbol]
            if len(group.items) == before:
                raise ValueError(f"分组中不存在自选股: {symbol}")
            updated.updated_at = _to_china_dt(current_time).isoformat(timespec="seconds")
            return updated

    raise ValueError(f"未找到自选分组: {clean_id}")


def apply_trade_batch(
    ledger: PortfolioLedger,
    entries: list[dict[str, object]],
    current_time: datetime,
    reset_ledger: bool = False,
    final_cash_override: Decimal | None = None,
) -> PortfolioLedger:
    """按时间顺序批量回放流水记录（支持银证转账与买卖成交，用于 AI 交易流水截图导入）。

    Args:
        ledger: 当前账本（不修改原对象）。
        entries: 经用户核对确认的流水条目列表，每条含 action (BUY/SELL/CASH_IN/CASH_OUT)、
                 date/trade_date、symbol、name、quantity、price、fee_total/amount。
        current_time: 当前时刻。
        reset_ledger: True 时保留费率/设置/自选分组，清空持仓与现金后从头按流水重算。
        final_cash_override: 可选末行真实资金余额（用于吸收国债逆回购利息等微小资金差）。

    Returns:
        批量回放后的新 PortfolioLedger。
    """
    local_dt = _to_china_dt(current_time)
    today_str = resolve_effective_trading_date(local_dt).isoformat()

    if reset_ledger:
        working = PortfolioLedger(
            schema_version=ledger.schema_version,
            updated_at=local_dt.isoformat(timespec="seconds"),
            trading_date=today_str,
            fee_profile=deepcopy(ledger.fee_profile),
            runtime_settings=deepcopy(ledger.runtime_settings),
            account=AccountState(),
            positions=[],
            watchlist_groups=deepcopy(ledger.watchlist_groups),
            intraday_trades=[],
            trade_history=[],
            cash_transfers=[],
        )
    else:
        working = deepcopy(ledger)

    for entry in entries:
        action = str(entry.get("action", "")).strip().upper()
        if action in ("", "IGNORE", "SKIP"):
            continue

        entry_date = str(entry.get("trade_date", today_str)).strip() or today_str
        if len(entry_date) == 8 and entry_date.isdigit():
            entry_date = f"{entry_date[:4]}-{entry_date[4:6]}-{entry_date[6:8]}"

        entry_dt = local_dt
        try:
            parsed_d = datetime.fromisoformat(entry_date).replace(
                hour=14,
                minute=30,
                tzinfo=CHINA_TZ,
            )
            entry_dt = parsed_d
        except ValueError:
            entry_dt = local_dt

        if action in ("CASH_IN", "CASH_OUT"):
            raw_amt = Decimal(str(entry.get("amount", "0")))
            signed_amt = abs(raw_amt) if action == "CASH_IN" else -abs(raw_amt)
            if signed_amt == ZERO:
                continue
            pre_asset = _estimate_total_asset(working)
            if working.account.nav_shares > ZERO and pre_asset > ZERO:
                current_nav = pre_asset / working.account.nav_shares
                working.account.nav_shares = max(
                    ZERO,
                    _q_price(working.account.nav_shares + signed_amt / current_nav),
                )
            elif signed_amt > ZERO:
                working.account.nav_shares = _q_price(working.account.nav_shares + signed_amt)

            working.account.cash_available = _q_money(working.account.cash_available + signed_amt)
            if entry_date == today_str:
                working.account.net_cash_transfer_today = _q_money(
                    working.account.net_cash_transfer_today + signed_amt
                )
            transfer_note = str(entry.get("name", "")).strip() or (
                "银行转存" if action == "CASH_IN" else "银行转取"
            )
            working.cash_transfers.append(
                CashTransferRecord(
                    transfer_date=entry_date,
                    direction=action,
                    amount=_q_money(abs(raw_amt)),
                    timestamp=entry_dt.isoformat(timespec="seconds"),
                    note=transfer_note,
                )
            )
            continue

        if action in ("BUY", "SELL"):
            side = TradeSide(action)
            raw_symbol = str(entry.get("symbol", "")).strip()
            qty = abs(int(Decimal(str(entry.get("quantity", 0)))))
            price = Decimal(str(entry.get("price", "0")))
            fee_raw = entry.get("fee_total")
            fee_override = Decimal(str(fee_raw)) if fee_raw is not None and str(fee_raw).strip() != "" else None
            name = str(entry.get("name", "")).strip()

            working, trade_rec = record_trade(
                ledger=working,
                raw_symbol=raw_symbol,
                side=side,
                quantity=qty,
                price=price,
                current_time=entry_dt,
                name=name,
                fee_override=fee_override,
                execution_time=entry.get("execution_time", ""),
            )
            if trade_rec.trade_date != today_str:
                working.intraday_trades.pop()
                working.trade_history.append(trade_rec)

    # 历史流水重放完毕后，将持仓昨仓数与当日成交对齐
    today_buy_qty: dict[str, int] = {}
    today_sell_qty: dict[str, int] = {}
    for trade in working.intraday_trades:
        if trade.trade_date != today_str:
            continue
        if trade.side == TradeSide.BUY:
            today_buy_qty[trade.symbol] = today_buy_qty.get(trade.symbol, 0) + trade.quantity
        else:
            today_sell_qty[trade.symbol] = today_sell_qty.get(trade.symbol, 0) + trade.quantity

    for pos in working.positions:
        inferred_prev = pos.quantity - today_buy_qty.get(pos.symbol, 0) + today_sell_qty.get(pos.symbol, 0)
        pos.prev_close_quantity = max(0, inferred_prev)

    if final_cash_override is not None:
        working.account.cash_available = _q_money(final_cash_override)

    working.trading_date = today_str
    working.updated_at = local_dt.isoformat(timespec="seconds")
    return working


def compute_cleared_positions(
    trades: Sequence[TradeRecord],
    current_positions: Sequence[PositionRecord],
    archived_positions: Sequence[tuple[str, PositionRecord]] = (),
    name_map: Mapping[str, str] | None = None,
) -> tuple[ClearedPositionSummary, ...]:
    """汇总所有当前已清仓（未持有）标的的历史买卖成本、均价、费用与落袋盈亏。

    Args:
        trades: 全部买卖成交记录（按时间正序或插入顺序）。
        current_positions: 当前账本持仓列表（quantity > 0 视为持仓中，quantity == 0 为当日已清仓）。
        archived_positions: 跨日归档的 (cleared_date, PositionRecord) 列表，兜底快照校准后卖出的标的。
        name_map: 可选证券代码到已知简称的映射。

    Returns:
        按最近清仓日期倒序排列的 ClearedPositionSummary 元组。
    """
    held_symbols = {pos.symbol for pos in current_positions if pos.quantity > 0}
    known_names = name_map or {}

    # 汇总当日零股与跨日归档记录，作为仅有卖出流水的兜底成本/已实现盈亏来源
    fallback_map: dict[str, dict[str, object]] = {}
    for cleared_date, pos in archived_positions:
        if pos.symbol in held_symbols:
            continue
        entry = fallback_map.get(pos.symbol)
        if entry is None:
            fallback_map[pos.symbol] = {
                "name": pos.name,
                "security_type": pos.security_type.value,
                "avg_cost_price": pos.avg_cost_price,
                "realized_pnl_cum": pos.realized_pnl_cum,
                "cleared_date": cleared_date,
            }
        else:
            entry["realized_pnl_cum"] = _q_money(
                entry["realized_pnl_cum"] + pos.realized_pnl_cum  # type: ignore[operator]
            )
            if pos.avg_cost_price > ZERO:
                entry["avg_cost_price"] = pos.avg_cost_price
            if cleared_date > str(entry["cleared_date"]):
                entry["cleared_date"] = cleared_date
            if pos.name and pos.name != pos.symbol:
                entry["name"] = pos.name

    for pos in current_positions:
        if pos.quantity > 0:
            continue
        entry = fallback_map.get(pos.symbol)
        if entry is None:
            fallback_map[pos.symbol] = {
                "name": pos.name,
                "security_type": pos.security_type.value,
                "avg_cost_price": pos.avg_cost_price,
                "realized_pnl_cum": pos.realized_pnl_cum,
                "cleared_date": "",
            }
        else:
            entry["realized_pnl_cum"] = _q_money(
                entry["realized_pnl_cum"] + pos.realized_pnl_cum  # type: ignore[operator]
            )
            if pos.avg_cost_price > ZERO:
                entry["avg_cost_price"] = pos.avg_cost_price
            if pos.name and pos.name != pos.symbol:
                entry["name"] = pos.name

    trades_by_symbol: dict[str, list[TradeRecord]] = {}
    for trade in trades:
        if trade.symbol in held_symbols:
            continue
        trades_by_symbol.setdefault(trade.symbol, []).append(trade)

    candidate_symbols = set(trades_by_symbol.keys()) | set(fallback_map.keys())
    summaries: list[ClearedPositionSummary] = []

    for symbol in candidate_symbols:
        sym_trades = sorted(
            trades_by_symbol.get(symbol, []),
            key=lambda t: (t.trade_date, t.timestamp),
        )
        fallback = fallback_map.get(symbol)

        buy_qty = 0
        buy_cost = ZERO
        sell_qty = 0
        sell_gross = ZERO
        sell_proceeds = ZERO
        total_fees = ZERO
        first_date = ""
        last_sell_date = ""
        trade_name = ""

        for tr in sym_trades:
            if not first_date or (tr.trade_date and tr.trade_date < first_date):
                first_date = tr.trade_date
            if tr.name and tr.name != symbol:
                trade_name = tr.name

            gross = tr.price * Decimal(tr.quantity)
            total_fees += tr.fee_total
            if tr.side == TradeSide.BUY:
                buy_qty += tr.quantity
                buy_cost += gross + tr.fee_total
            else:
                sell_qty += tr.quantity
                sell_gross += gross
                sell_proceeds += gross - tr.fee_total
                if tr.trade_date > last_sell_date:
                    last_sell_date = tr.trade_date

        # 仅展示确实发生过清仓或有已实现盈亏记录的标的
        if sell_qty == 0 and fallback is None:
            continue

        total_fees = _q_money(total_fees)
        total_sell_proceeds = _q_money(sell_proceeds)
        avg_sell_price = _q_price(sell_gross / Decimal(sell_qty)) if sell_qty > 0 else ZERO

        if buy_qty > 0 and sell_qty > 0 and buy_qty == sell_qty:
            total_buy_qty = buy_qty
            total_buy_cost = _q_money(buy_cost)
            avg_buy_price = _q_price(buy_cost / Decimal(buy_qty))
            realized_pnl = _q_money(sell_proceeds - buy_cost)
        elif fallback is not None:
            fb_cost = fallback["avg_cost_price"]
            fb_pnl = fallback["realized_pnl_cum"]
            assert isinstance(fb_cost, Decimal)
            assert isinstance(fb_pnl, Decimal)
            total_buy_qty = max(buy_qty, sell_qty)
            avg_buy_price = _q_price(fb_cost)
            total_buy_cost = (
                _q_money(fb_cost * Decimal(total_buy_qty))
                if total_buy_qty > 0 and fb_cost > ZERO
                else _q_money(buy_cost)
            )
            realized_pnl = _q_money(fb_pnl)
            if not last_sell_date:
                last_sell_date = str(fallback["cleared_date"])
        else:
            # 历史流水不完整且无归档兜底（例如只导入了卖出），按已知买卖差值估算
            total_buy_qty = buy_qty
            total_buy_cost = _q_money(buy_cost)
            avg_buy_price = _q_price(buy_cost / Decimal(buy_qty)) if buy_qty > 0 else ZERO
            realized_pnl = _q_money(sell_proceeds - buy_cost) if buy_qty > 0 else ZERO

        if sell_qty == 0 and realized_pnl == ZERO:
            continue

        resolved_name = (
            known_names.get(symbol, "")
            or (str(fallback["name"]) if fallback is not None and str(fallback["name"]) != symbol else "")
            or trade_name
            or symbol
        )
        sec_type = (
            str(fallback["security_type"])
            if fallback is not None
            else infer_security_type(symbol).value
        )
        realized_pnl_rate = _safe_divide(realized_pnl, total_buy_cost)

        summaries.append(
            ClearedPositionSummary(
                symbol=symbol,
                name=resolved_name,
                security_type=sec_type,
                first_trade_date=first_date or last_sell_date,
                last_sell_date=last_sell_date or first_date,
                trade_count=len(sym_trades),
                total_buy_qty=total_buy_qty,
                total_sell_qty=sell_qty,
                avg_buy_price=avg_buy_price,
                avg_sell_price=avg_sell_price,
                total_buy_cost=total_buy_cost,
                total_sell_proceeds=total_sell_proceeds,
                total_fees=total_fees,
                realized_pnl=realized_pnl,
                realized_pnl_rate=realized_pnl_rate,
            )
        )

    summaries.sort(key=lambda item: (item.last_sell_date, item.symbol), reverse=True)
    return tuple(summaries)
