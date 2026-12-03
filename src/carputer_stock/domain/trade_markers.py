"""将账本成交归并到图表时间坐标；只使用交易日期和明确提供的实际成交时间。"""

from collections.abc import Sequence
from datetime import date, time, timedelta

from carputer_stock.domain.market_hours import CONTINUOUS_SESSIONS
from carputer_stock.domain.models import ChartPeriod, ChartSnapshot, ChartTradeFill, ChartTradeMarker, TradeRecord


def chart_trade_dates(chart: ChartSnapshot) -> tuple[str, str] | None:
    """返回当前图表覆盖的交易日期；周/月 K 查询包含首根所属周/月的起始日期。"""
    if chart.period == ChartPeriod.INTRADAY:
        return (chart.trading_date, chart.trading_date) if chart.trading_date else None
    days = [day for bar in chart.bars if (day := _valid_day(bar.bar_time[:10])) is not None]
    if not days:
        return None
    first, last = min(days), max(days)
    if chart.period == ChartPeriod.W1:
        first -= timedelta(days=first.weekday())
        last += timedelta(days=6 - last.weekday())
    elif chart.period == ChartPeriod.MN1:
        first = first.replace(day=1)
        last = (last.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return first.isoformat(), last.isoformat()


def _valid_day(text: str) -> date | None:
    """一条有损的历史日期不应使同图其他行情及成交无法显示。"""
    try:
        value = date.fromisoformat(text)
    except ValueError:
        return None
    return value if value.isoformat() == text else None


def _calendar_bucket(day: str, period: ChartPeriod) -> str:
    if period == ChartPeriod.MN1:
        return day[:7]
    if period == ChartPeriod.W1:
        value = date.fromisoformat(day)
        return (value - timedelta(days=value.weekday())).isoformat()
    return day


def _minute_bar_end(trade: TradeRecord, minutes: int) -> str:
    """按上午/下午各自开盘起算，映射到 (起点, 终点] 的分钟 K，开盘瞬间归首根。"""
    clock = time.fromisoformat(trade.execution_time)
    second = clock.hour * 3600 + clock.minute * 60 + clock.second
    for start, finish in CONTINUOUS_SESSIONS:
        if start <= clock <= finish:
            opening = start.hour * 3600 + start.minute * 60
            closing = finish.hour * 3600 + finish.minute * 60
            elapsed = second - opening
            bar_seconds = minutes * 60
            # 仅知 HH:MM 的边界分钟可能跨两根柱：如 09:35:00 与 09:35:23，保留摘要。
            if len(trade.execution_time) == 5 and opening < second < closing and elapsed % bar_seconds == 0:
                return ""
            bucket = max(1, (elapsed + bar_seconds - 1) // bar_seconds)
            end = min(closing, opening + bucket * bar_seconds)
            return f"{trade.trade_date} {end // 3600:02d}:{end // 60 % 60:02d}"
    return ""


def group_chart_trades(chart: ChartSnapshot, trades: Sequence[TradeRecord]) -> tuple[ChartTradeMarker, ...]:
    """按坐标和买卖方向归并；无实际时间或缺少对应分钟柱时，保留当日摘要和逐笔详情。"""
    calendar = chart.period in (ChartPeriod.D1, ChartPeriod.W1, ChartPeriod.MN1)
    bar_times = {bar.bar_time for bar in chart.bars}
    calendar_bars = {}
    if calendar:
        calendar_bars = {
            _calendar_bucket(bar.bar_time[:10], chart.period): bar.bar_time for bar in chart.bars
            if _valid_day(bar.bar_time[:10]) is not None
        }
    groups = {}
    for trade in trades:
        if trade.symbol != chart.symbol or _valid_day(trade.trade_date) is None:
            continue
        if chart.period == ChartPeriod.INTRADAY and trade.trade_date != chart.trading_date:
            continue
        anchor = ""
        if calendar:
            anchor = calendar_bars.get(_calendar_bucket(trade.trade_date, chart.period), "")
            if not anchor:
                continue
        elif trade.execution_time:
            if chart.period == ChartPeriod.INTRADAY:
                minute = trade.execution_time[:5]
                clock = time.fromisoformat(trade.execution_time)
                if any(start <= clock <= finish for start, finish in CONTINUOUS_SESSIONS):
                    anchor = minute
            else:
                end = _minute_bar_end(trade, int(chart.period.value[:-1]))
                if end in bar_times:
                    anchor = end

        key = (anchor, "" if anchor else trade.trade_date, trade.side)
        fill = ChartTradeFill(trade.trade_date, trade.execution_time, trade.quantity, trade.price)
        groups.setdefault(key, []).append(fill)
    return tuple(ChartTradeMarker(anchor, side, tuple(fills)) for (anchor, _, side), fills in groups.items())
