"""交易日收益日历聚合与历史每日盈亏回溯计算模块。

职责：
1. 按月度与年度聚合每日盈亏金额、时间加权复合收益率、胜率与极值交易日统计；
2. 基于当前账本持仓/资金状态、历史买卖/转账流水与前复权日 K 线，倒推回填历史交易日的每日盈亏。
边界：纯领域计算逻辑，不执行磁盘读写、数据库查询或公网请求。
"""

from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from carputer_stock.domain.models import (
    CashTransferRecord,
    DailyPnlRecord,
    KlineBar,
    PortfolioLedger,
    TradeRecord,
    TradeSide,
    ZERO,
)


_MONEY_PREC = Decimal("0.01")
_RATIO_PREC = Decimal("0.000001")
_ONE = Decimal("1")


def _q_money(value: Decimal) -> Decimal:
    """金额保留 2 位小数。"""
    return value.quantize(_MONEY_PREC, rounding=ROUND_HALF_UP)


def _q_ratio(value: Decimal) -> Decimal:
    """比率保留 6 位小数。"""
    return value.quantize(_RATIO_PREC, rounding=ROUND_HALF_UP)


def _safe_divide(numerator: Decimal, denominator: Decimal) -> Decimal:
    """安全除法：分母 <= 0 时返回 0。"""
    if denominator <= ZERO:
        return ZERO
    return _q_ratio(numerator / denominator)


@dataclass(frozen=True)
class PeriodPnlSummary:
    """月度或年度区间盈亏聚合统计契约。"""

    total_pnl: Decimal
    return_rate: Decimal
    trading_days: int
    profit_days: int
    loss_days: int
    flat_days: int
    win_rate: Decimal
    avg_daily_pnl: Decimal
    max_profit_day: DailyPnlRecord | None = None
    max_loss_day: DailyPnlRecord | None = None

    def to_dict(self) -> dict[str, object]:
        """序列化为 JSON 兼容字典。"""
        return {
            "total_pnl": str(_q_money(self.total_pnl)),
            "return_rate": str(_q_ratio(self.return_rate)),
            "trading_days": self.trading_days,
            "profit_days": self.profit_days,
            "loss_days": self.loss_days,
            "flat_days": self.flat_days,
            "win_rate": str(_q_ratio(self.win_rate)),
            "avg_daily_pnl": str(_q_money(self.avg_daily_pnl)),
            "max_profit_day": (
                {
                    "trading_date": self.max_profit_day.trading_date,
                    "daily_pnl": str(_q_money(self.max_profit_day.daily_pnl)),
                    "daily_pnl_rate": str(_q_ratio(self.max_profit_day.daily_pnl_rate)),
                }
                if self.max_profit_day is not None
                else None
            ),
            "max_loss_day": (
                {
                    "trading_date": self.max_loss_day.trading_date,
                    "daily_pnl": str(_q_money(self.max_loss_day.daily_pnl)),
                    "daily_pnl_rate": str(_q_ratio(self.max_loss_day.daily_pnl_rate)),
                }
                if self.max_loss_day is not None
                else None
            ),
        }


def compute_period_summary(records: Sequence[DailyPnlRecord]) -> PeriodPnlSummary:
    """计算一组交易日盈亏记录的区间总盈亏、时间加权复合收益率与胜率统计。"""
    if not records:
        return PeriodPnlSummary(
            total_pnl=ZERO,
            return_rate=ZERO,
            trading_days=0,
            profit_days=0,
            loss_days=0,
            flat_days=0,
            win_rate=ZERO,
            avg_daily_pnl=ZERO,
            max_profit_day=None,
            max_loss_day=None,
        )

    ordered = sorted(records, key=lambda item: item.trading_date)
    total_pnl = ZERO
    compound_factor = _ONE
    profit_days = 0
    loss_days = 0
    flat_days = 0
    max_profit_day: DailyPnlRecord | None = None
    max_loss_day: DailyPnlRecord | None = None

    for record in ordered:
        total_pnl += record.daily_pnl
        daily_factor = max(ZERO, _ONE + record.daily_pnl_rate)
        compound_factor *= daily_factor

        if record.daily_pnl > ZERO:
            profit_days += 1
            if max_profit_day is None or record.daily_pnl > max_profit_day.daily_pnl:
                max_profit_day = record
        elif record.daily_pnl < ZERO:
            loss_days += 1
            if max_loss_day is None or record.daily_pnl < max_loss_day.daily_pnl:
                max_loss_day = record
        else:
            flat_days += 1

    trading_days = len(ordered)
    win_rate = _safe_divide(Decimal(profit_days), Decimal(trading_days))
    avg_daily_pnl = _q_money(total_pnl / Decimal(trading_days))
    return_rate = _q_ratio(compound_factor - _ONE)

    return PeriodPnlSummary(
        total_pnl=_q_money(total_pnl),
        return_rate=return_rate,
        trading_days=trading_days,
        profit_days=profit_days,
        loss_days=loss_days,
        flat_days=flat_days,
        win_rate=win_rate,
        avg_daily_pnl=avg_daily_pnl,
        max_profit_day=max_profit_day,
        max_loss_day=max_loss_day,
    )


def build_month_calendar_report(
    year: int,
    month: int,
    records: Sequence[DailyPnlRecord],
    today_date: str,
    available_years: Sequence[int],
) -> dict[str, object]:
    """构建月度收益日历接口响应契约。"""
    month_prefix = f"{year:04d}-{month:02d}-"
    month_days = sorted(
        (record for record in records if record.trading_date.startswith(month_prefix)),
        key=lambda item: item.trading_date,
    )
    summary = compute_period_summary(month_days)
    years_sorted = sorted({*available_years, year})

    return {
        "ok": True,
        "view": "month",
        "year": year,
        "month": month,
        "today": today_date,
        "available_years": years_sorted,
        "summary": summary.to_dict(),
        "days": [record.to_dict() for record in month_days],
    }


def build_year_calendar_report(
    year: int,
    records: Sequence[DailyPnlRecord],
    today_date: str,
    available_years: Sequence[int],
) -> dict[str, object]:
    """构建年度收益日历接口响应契约（含全年统计及 1–12 月聚合与每日明细）。"""
    year_prefix = f"{year:04d}-"
    year_days = sorted(
        (record for record in records if record.trading_date.startswith(year_prefix)),
        key=lambda item: item.trading_date,
    )
    by_month: dict[int, list[DailyPnlRecord]] = {month_num: [] for month_num in range(1, 13)}
    for record in year_days:
        month_num = int(record.trading_date[5:7])
        if 1 <= month_num <= 12:
            by_month[month_num].append(record)

    months_payload: list[dict[str, object]] = []
    for month_num in range(1, 13):
        month_records = by_month[month_num]
        month_summary = compute_period_summary(month_records)
        months_payload.append(
            {
                "year": year,
                "month": month_num,
                "summary": month_summary.to_dict(),
                "days": [record.to_dict() for record in month_records],
            }
        )

    year_summary = compute_period_summary(year_days)
    years_sorted = sorted({*available_years, year})

    return {
        "ok": True,
        "view": "year",
        "year": year,
        "today": today_date,
        "available_years": years_sorted,
        "summary": year_summary.to_dict(),
        "months": months_payload,
    }


def _build_close_series(
    kline_bars_by_symbol: Mapping[str, Sequence[KlineBar]],
) -> tuple[dict[str, tuple[list[str], list[Decimal]]], list[str]]:
    """从各标的日 K 线中提取有序收盘价索引与去重后的市场交易日列表。"""
    series_by_symbol: dict[str, tuple[list[str], list[Decimal]]] = {}
    all_dates: set[str] = set()

    for symbol, bars in kline_bars_by_symbol.items():
        close_by_day: dict[str, Decimal] = {}
        for bar in bars:
            day_str = str(bar.bar_time or "").strip()[:10]
            if len(day_str) == 10 and bar.close_price > ZERO:
                close_by_day[day_str] = bar.close_price
        if not close_by_day:
            continue
        sorted_days = sorted(close_by_day)
        sorted_closes = [close_by_day[day_str] for day_str in sorted_days]
        series_by_symbol[symbol] = (sorted_days, sorted_closes)
        all_dates.update(sorted_days)

    return series_by_symbol, sorted(all_dates)


def _lookup_close_on_or_before(
    series: tuple[list[str], list[Decimal]] | None,
    day_str: str,
) -> Decimal | None:
    """查询标的在指定交易日当天或之前最近一个有效收盘价（兼容停牌日）。"""
    if series is None:
        return None
    dates, closes = series
    idx = bisect_right(dates, day_str) - 1
    if idx < 0:
        return None
    return closes[idx]


def _lookup_prev_close(
    series: tuple[list[str], list[Decimal]] | None,
    day_str: str,
) -> Decimal | None:
    """查询标的在指定交易日之前最近一个有效收盘价。"""
    if series is None:
        return None
    dates, closes = series
    idx = bisect_left(dates, day_str) - 1
    if idx < 0:
        return None
    return closes[idx]


def _unwind_day_activity(
    qty_after: dict[str, int],
    cash_after: Decimal,
    trades: Sequence[TradeRecord],
    transfers: Sequence[CashTransferRecord],
) -> tuple[dict[str, int], Decimal, Decimal, Decimal, Decimal, bool]:
    """将指定日期区间内的买卖成交与银证转账倒推还原至日初状态。

    Returns:
        (qty_before, cash_before, buy_outflow, sell_inflow, net_transfer, is_consistent)
    """
    qty_before = dict(qty_after)
    cash_before = cash_after
    buy_outflow = ZERO
    sell_inflow = ZERO
    net_transfer = ZERO
    is_consistent = True

    for trade in trades:
        gross = trade.price * Decimal(trade.quantity)
        if trade.side == TradeSide.BUY:
            outflow = _q_money(gross + trade.fee_total)
            buy_outflow += outflow
            cash_before = _q_money(cash_before + outflow)
            prev_qty = qty_before.get(trade.symbol, 0) - trade.quantity
            if prev_qty < 0:
                is_consistent = False
                prev_qty = 0
            if prev_qty == 0:
                qty_before.pop(trade.symbol, None)
            else:
                qty_before[trade.symbol] = prev_qty
        else:
            inflow = _q_money(gross - trade.fee_total)
            sell_inflow += inflow
            cash_before = _q_money(cash_before - inflow)
            qty_before[trade.symbol] = qty_before.get(trade.symbol, 0) + trade.quantity

    for transfer in transfers:
        signed_amount = transfer.signed_amount
        net_transfer = _q_money(net_transfer + signed_amount)
        cash_before = _q_money(cash_before - signed_amount)

    return (
        qty_before,
        cash_before,
        _q_money(buy_outflow),
        _q_money(sell_inflow),
        _q_money(net_transfer),
        is_consistent,
    )


def reconstruct_daily_pnl_records(
    current_ledger: PortfolioLedger,
    all_trades: Sequence[TradeRecord],
    all_transfers: Sequence[CashTransferRecord],
    kline_bars_by_symbol: Mapping[str, Sequence[KlineBar]],
    exclude_date: str,
    updated_at: str,
    existing_records: Mapping[str, DailyPnlRecord] | None = None,
    overwrite_existing: bool = False,
) -> tuple[list[DailyPnlRecord], int, list[str]]:
    """从当前账本倒推历史各交易日持仓与现金，结合日 K 线收盘价回填每日盈亏记录。

    Args:
        current_ledger: 当前内存账本（提供最新收盘/实时持仓股数与现金）。
        all_trades: 账本全部买卖成交流水。
        all_transfers: 账本全部银证转账流水。
        kline_bars_by_symbol: 各涉及标的的前复权日 K 线序列。
        exclude_date: 排除的当日交易日（当日由实时快照展示，不作为历史回填写入）。
        updated_at: 写入记录的 ISO 时间戳。
        existing_records: 已有每日盈亏记录映射；默认保留手动与自动实盘记录不被覆盖。
        overwrite_existing: True 时允许覆盖已有 backfill 与 auto 记录（仍不覆盖 manual）。

    Returns:
        (新生成的 DailyPnlRecord 列表按日期升序, 跳过的已有记录数, 诊断提示列表)。
    """
    warnings: list[str] = []
    activity_dates = [
        item.trade_date for item in all_trades if item.trade_date and item.trade_date < exclude_date
    ] + [
        item.transfer_date for item in all_transfers if item.transfer_date and item.transfer_date < exclude_date
    ]
    if not activity_dates:
        warnings.append("账本中暂无历史交易日的成交或转账流水，无法回溯推算历史收益")
        return [], 0, warnings

    earliest_activity_date = min(activity_dates)
    series_by_symbol, market_dates = _build_close_series(kline_bars_by_symbol)
    target_days = [
        day_str
        for day_str in market_dates
        if earliest_activity_date <= day_str < exclude_date
    ]
    if not target_days:
        warnings.append("未获取到覆盖历史流水区间的日 K 线数据，请确认网络或行情缓存")
        return [], 0, warnings

    trades_by_date: dict[str, list[TradeRecord]] = {}
    for trade in all_trades:
        if trade.trade_date:
            trades_by_date.setdefault(trade.trade_date, []).append(trade)

    transfers_by_date: dict[str, list[CashTransferRecord]] = {}
    for transfer in all_transfers:
        if transfer.transfer_date:
            transfers_by_date.setdefault(transfer.transfer_date, []).append(transfer)

    qty_end: dict[str, int] = {
        pos.symbol: pos.quantity for pos in current_ledger.positions if pos.quantity > 0
    }
    cash_end = _q_money(current_ledger.account.cash_available + current_ledger.account.cash_frozen)

    # 先将当日（及晚于最后回填交易日）的买卖与转账倒推还原至上一交易日收盘状态
    last_target_day = target_days[-1]
    later_trades = [t for day, rows in trades_by_date.items() if day > last_target_day for t in rows]
    later_transfers = [x for day, rows in transfers_by_date.items() if day > last_target_day for x in rows]
    qty_end, cash_end, _, _, _, tail_ok = _unwind_day_activity(qty_end, cash_end, later_trades, later_transfers)
    if not tail_ok:
        warnings.append("当日流水与当前持仓存在快照校准差异，部分历史持仓已做保底裁剪")

    existing_map = existing_records or {}
    generated: list[DailyPnlRecord] = []
    skipped_existing = 0
    missing_price_days = 0

    for idx in range(len(target_days) - 1, -1, -1):
        day_str = target_days[idx]
        prev_market_day = target_days[idx - 1] if idx > 0 else ""

        day_trades = [
            trade
            for trade_day, rows in trades_by_date.items()
            if (prev_market_day < trade_day <= day_str if prev_market_day else trade_day <= day_str)
            for trade in rows
        ]
        day_transfers = [
            transfer
            for transfer_day, rows in transfers_by_date.items()
            if (prev_market_day < transfer_day <= day_str if prev_market_day else transfer_day <= day_str)
            for transfer in rows
        ]

        qty_start, cash_start, buy_outflow, sell_inflow, net_transfer, is_consistent = _unwind_day_activity(
            qty_end,
            cash_end,
            day_trades,
            day_transfers,
        )
        if not is_consistent:
            warnings.append(f"回溯至 {day_str} 时检测到历史快照校准断层，更早交易日已停止推算")
            break

        involved_symbols = set(qty_end.keys()) | set(qty_start.keys())
        has_position_or_trade = bool(involved_symbols or day_trades)
        if has_position_or_trade:
            mv_end = ZERO
            mv_prev = ZERO
            price_missing = False

            for symbol in involved_symbols:
                end_qty = qty_end.get(symbol, 0)
                start_qty = qty_start.get(symbol, 0)
                series = series_by_symbol.get(symbol)

                if end_qty > 0:
                    close_price = _lookup_close_on_or_before(series, day_str)
                    if close_price is None:
                        price_missing = True
                        break
                    mv_end += close_price * Decimal(end_qty)

                if start_qty > 0:
                    prev_close_price = _lookup_prev_close(series, day_str)
                    if prev_close_price is None:
                        price_missing = True
                        break
                    mv_prev += prev_close_price * Decimal(start_qty)

            if price_missing:
                missing_price_days += 1
            else:
                mv_end = _q_money(mv_end)
                mv_prev = _q_money(mv_prev)
                daily_pnl = _q_money(mv_end - mv_prev + sell_inflow - buy_outflow)
                total_asset_end = max(ZERO, _q_money(mv_end + cash_end))
                prev_close_total_asset = max(ZERO, _q_money(mv_prev + cash_start))
                daily_base = _q_money(prev_close_total_asset + max(ZERO, net_transfer))
                if daily_base <= ZERO:
                    daily_base = _q_money(mv_prev + buy_outflow)
                daily_pnl_rate = _safe_divide(daily_pnl, daily_base)

                existing = existing_map.get(day_str)
                should_keep_existing = existing is not None and (
                    existing.source == "manual" or (not overwrite_existing and existing.source == "auto")
                )
                if should_keep_existing:
                    skipped_existing += 1
                else:
                    generated.append(
                        DailyPnlRecord(
                            trading_date=day_str,
                            daily_pnl=daily_pnl,
                            daily_pnl_rate=daily_pnl_rate,
                            total_asset=total_asset_end,
                            prev_close_total_asset=prev_close_total_asset,
                            net_cash_transfer=net_transfer,
                            source="backfill",
                            note="",
                            updated_at=updated_at,
                        )
                    )

        qty_end = qty_start
        cash_end = cash_start

    if missing_price_days > 0:
        warnings.append(f"有 {missing_price_days} 个历史交易日缺少对应标的日 K 收盘价，已跳过")

    generated.reverse()
    return generated, skipped_existing, warnings
