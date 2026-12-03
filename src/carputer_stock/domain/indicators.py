"""股票走势技术指标与分时/K 线纯领域计算辅助。

职责：
1. 提供 A 股常规分时时段校验（09:30–11:30、13:00–15:00）与 240 等分槽位映射；
2. 计算简单移动平均线（MA5 / MA10 / MA20）与分时对称价格坐标区间；
3. 将实时 Quote 融合到历史日/周/月 K 线末根及当日分时末点，实现零额外历史请求下的盘中实时跳动。
边界：纯内存数值计算，零 IO、零网络、零 UI 依赖。
"""

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP

from carputer_stock.domain.market_hours import CHINA_TZ
from carputer_stock.domain.models import ChartPeriod, IntradayPoint, KlineBar, Quote, ZERO


A_SHARE_INTRADAY_MAX_SLOT = 240
_MA_PREC = Decimal("0.0001")
_MIN_SYMMETRIC_SPAN_RATIO = Decimal("0.005")
_MIN_ABSOLUTE_HALF_SPAN = Decimal("0.01")


def normalize_minute_hhmm(raw_time: str) -> str | None:
    """将 '0930'、'09:30' 或 'YYYY-MM-DD 09:30' 规范为 'HH:MM'，非法格式返回 None。"""
    cleaned = raw_time.strip()
    if not cleaned:
        return None

    if " " in cleaned:
        cleaned = cleaned.rsplit(" ", 1)[-1].strip()

    if len(cleaned) == 4 and cleaned.isdigit():
        hour_str = cleaned[:2]
        minute_str = cleaned[2:]
    elif len(cleaned) >= 5 and cleaned[2] == ":" and cleaned[:2].isdigit() and cleaned[3:5].isdigit():
        hour_str = cleaned[:2]
        minute_str = cleaned[3:5]
    else:
        return None

    hour = int(hour_str)
    minute = int(minute_str)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None

    return f"{hour:02d}:{minute:02d}"


def minute_hhmm_to_slot(minute_hhmm: str) -> int | None:
    """将 A 股常规分时时刻映射为 [0, 240] 槽位，非连续竞价时刻返回 None。

    规则：
    - 上午盘 09:30..11:30 -> 0..120（午休分界精确位于 50%）；
    - 下午盘 13:00..15:00 -> 120..240；
    - 集合竞价（09:15–09:29）与盘后定价交易（15:01–15:30）一律返回 None。
    """
    normalized = normalize_minute_hhmm(minute_hhmm)
    if normalized is None:
        return None

    hour = int(normalized[:2])
    minute = int(normalized[3:5])
    total_minutes = hour * 60 + minute

    morning_open = 9 * 60 + 30
    morning_close = 11 * 60 + 30
    afternoon_open = 13 * 60
    afternoon_close = 15 * 60

    if morning_open <= total_minutes <= morning_close:
        return total_minutes - morning_open

    if afternoon_open <= total_minutes <= afternoon_close:
        return 120 + (total_minutes - afternoon_open)

    return None


def is_regular_intraday_hhmm(minute_hhmm: str) -> bool:
    """判定时刻是否处于 A 股常规分时连续竞价区间（09:30–11:30 或 13:00–15:00）。"""
    return minute_hhmm_to_slot(minute_hhmm) is not None


def compute_sma(values: Sequence[Decimal], window: int) -> tuple[Decimal | None, ...]:
    """以 O(N) 滑动窗口计算简单移动平均线（SMA），窗口不足时返回 None。

    Args:
        values: 按时间升序排列的价格序列。
        window: 均线周期窗口（如 5 / 10 / 20），须为正整数。

    Returns:
        与 values 等长的元组，前 window-1 项为 None，其余保留 4 位小数。
    """
    if window <= 0:
        raise ValueError("均线窗口周期必须为正整数")

    count = len(values)
    if count == 0:
        return ()

    divisor = Decimal(window)
    running_sum = ZERO
    result: list[Decimal | None] = []

    for index, current_value in enumerate(values):
        running_sum += current_value
        if index >= window:
            running_sum -= values[index - window]

        if index + 1 < window:
            result.append(None)
        else:
            avg_value = (running_sum / divisor).quantize(_MA_PREC, rounding=ROUND_HALF_UP)
            result.append(avg_value)

    return tuple(result)


def compute_kline_moving_averages(
    bars: Sequence[KlineBar],
) -> tuple[tuple[Decimal | None, ...], tuple[Decimal | None, ...], tuple[Decimal | None, ...]]:
    """计算 K 线收盘价的 MA5、MA10、MA20 三条均线序列。"""
    closes = [bar.close_price for bar in bars]
    return compute_price_moving_averages(closes)


def compute_price_moving_averages(
    prices: Sequence[Decimal],
) -> tuple[tuple[Decimal | None, ...], tuple[Decimal | None, ...], tuple[Decimal | None, ...]]:
    """按输入的交易分钟或 K 线根数计算 MA5/10/20，保留与价格序列相同的索引。"""
    return (
        compute_sma(prices, 5),
        compute_sma(prices, 10),
        compute_sma(prices, 20),
    )


def compute_symmetric_price_bounds(
    values: Sequence[Decimal],
    anchor_price: Decimal,
) -> tuple[Decimal, Decimal]:
    """计算以昨收价为纵轴中心的对称分时价格上下边界（lo, hi）。

    Args:
        values: 当前分时价格与均价集合。
        anchor_price: 中心锚定基准价（通常为昨收价）。

    Returns:
        (min_price, max_price) 二元组，保证 max_price > min_price。
    """
    if anchor_price <= ZERO:
        valid_values = [val for val in values if val > ZERO]
        if not valid_values:
            return ZERO, Decimal("1")
        lo_val = min(valid_values)
        hi_val = max(valid_values)
        if hi_val <= lo_val:
            pad = max(_MIN_ABSOLUTE_HALF_SPAN, lo_val * _MIN_SYMMETRIC_SPAN_RATIO)
            return max(ZERO, lo_val - pad), hi_val + pad
        return lo_val, hi_val

    max_deviation = ZERO
    for value in values:
        if value <= ZERO:
            continue
        deviation = abs(value - anchor_price)
        if deviation > max_deviation:
            max_deviation = deviation

    min_half_span = max(_MIN_ABSOLUTE_HALF_SPAN, anchor_price * _MIN_SYMMETRIC_SPAN_RATIO)
    half_span = max(max_deviation, min_half_span)
    lower_bound = max(ZERO, anchor_price - half_span)
    upper_bound = anchor_price + half_span
    return lower_bound, upper_bound


def _parse_iso_date(raw_date: str) -> date | None:
    """安全解析 'YYYY-MM-DD' 日期前缀。"""
    prefix = raw_date.strip()[:10]
    if len(prefix) != 10:
        return None
    try:
        return date.fromisoformat(prefix)
    except ValueError:
        return None


def _is_same_period_bucket(last_bar_time: str, trading_date: str, period: ChartPeriod) -> bool:
    """判断末根 K 线时间与当前有效交易日是否落入同一日/周/月桶。"""
    last_date = _parse_iso_date(last_bar_time)
    current_date = _parse_iso_date(trading_date)
    if last_date is None or current_date is None:
        return False

    if period == ChartPeriod.D1:
        return last_date == current_date

    if period == ChartPeriod.W1:
        return last_date.isocalendar()[:2] == current_date.isocalendar()[:2]

    if period == ChartPeriod.MN1:
        return last_date.year == current_date.year and last_date.month == current_date.month

    return False


def merge_live_quote_into_kline_bars(
    bars: Sequence[KlineBar],
    period: ChartPeriod,
    quote: Quote | None,
    trading_date: str,
) -> tuple[KlineBar, ...]:
    """将最新实时 Quote 融合到日/周/月 K 线的末根蜡烛中，免去盘中高频拉取历史接口。

    说明：
    - 仅适用于 D1 / W1 / MN1 周期；分钟 K 线由独立周期 TTL 刷新，不做跨分钟拼接；
    - 若 quote 缺失、停牌或未开盘（last_price <= 0），原样返回 bars。
    """
    bar_list = list(bars)
    if period not in (ChartPeriod.D1, ChartPeriod.W1, ChartPeriod.MN1):
        return tuple(bar_list)

    if quote is None or quote.is_suspended or quote.last_price <= ZERO:
        return tuple(bar_list)

    current_date = _parse_iso_date(trading_date)
    if current_date is None:
        return tuple(bar_list)

    live_price = quote.last_price
    live_open = quote.open_price if quote.open_price > ZERO else live_price
    live_high = max(live_price, quote.high_price) if quote.high_price > ZERO else live_price
    positive_lows = [val for val in (live_price, quote.low_price) if val > ZERO]
    live_low = min(positive_lows)
    live_volume = Decimal(quote.volume_lots) if quote.volume_lots is not None and quote.volume_lots >= 0 else ZERO
    live_amount = (
        quote.amount_wan * Decimal("10000")
        if quote.amount_wan is not None and quote.amount_wan >= ZERO
        else ZERO
    )

    if not bar_list:
        return (
            KlineBar(
                bar_time=current_date.isoformat(),
                open_price=live_open,
                high_price=live_high,
                low_price=live_low,
                close_price=live_price,
                volume=live_volume,
                amount=live_amount,
            ),
        )

    last_bar = bar_list[-1]
    last_date = _parse_iso_date(last_bar.bar_time)
    if last_date is not None and current_date < last_date:
        return tuple(bar_list)

    if _is_same_period_bucket(last_bar.bar_time, trading_date, period):
        merged_high = max(last_bar.high_price, live_high)
        merged_low = min(last_bar.low_price, live_low) if last_bar.low_price > ZERO else live_low
        if period == ChartPeriod.D1:
            merged_open = last_bar.open_price if last_bar.open_price > ZERO else live_open
            merged_volume = max(last_bar.volume, live_volume)
            merged_amount = max(last_bar.amount, live_amount)
            merged_time = current_date.isoformat()
        else:
            merged_open = last_bar.open_price
            merged_volume = last_bar.volume
            merged_amount = last_bar.amount
            merged_time = current_date.isoformat()

        bar_list[-1] = KlineBar(
            bar_time=merged_time,
            open_price=merged_open,
            high_price=merged_high,
            low_price=merged_low,
            close_price=live_price,
            volume=merged_volume,
            amount=merged_amount,
        )
        return tuple(bar_list)

    bar_list.append(
        KlineBar(
            bar_time=current_date.isoformat(),
            open_price=live_open,
            high_price=live_high,
            low_price=live_low,
            close_price=live_price,
            volume=live_volume,
            amount=live_amount,
        )
    )
    return tuple(bar_list)


def merge_live_quote_into_intraday(
    points: Sequence[IntradayPoint],
    quote: Quote | None,
    current_time: datetime,
    trading_date: str,
) -> tuple[IntradayPoint, ...]:
    """盘中将实时 Quote 最新价融合至当日分时序列末点，避免等待整分钟轮询。"""
    point_list = list(points)
    if quote is None or quote.is_suspended or quote.last_price <= ZERO:
        return tuple(point_list)

    local_dt = (
        current_time.replace(tzinfo=CHINA_TZ)
        if current_time.tzinfo is None
        else current_time.astimezone(CHINA_TZ)
    )
    if trading_date and local_dt.date().isoformat() != trading_date:
        return tuple(point_list)

    hhmm = local_dt.strftime("%H:%M")
    slot = minute_hhmm_to_slot(hhmm)
    if slot is None:
        return tuple(point_list)

    live_price = quote.last_price
    if not point_list:
        live_vol = Decimal(quote.volume_lots) if quote.volume_lots is not None and quote.volume_lots >= 0 else ZERO
        return (
            IntradayPoint(
                minute_hhmm=hhmm,
                price=live_price,
                avg_price=live_price,
                volume=live_vol,
                cum_volume=live_vol,
            ),
        )

    last_point = point_list[-1]
    last_slot = minute_hhmm_to_slot(last_point.minute_hhmm)
    if last_slot is not None and slot < last_slot:
        return tuple(point_list)

    if last_point.minute_hhmm == hhmm:
        point_list[-1] = IntradayPoint(
            minute_hhmm=hhmm,
            price=live_price,
            avg_price=last_point.avg_price,
            volume=last_point.volume,
            cum_volume=last_point.cum_volume,
        )
        return tuple(point_list)

    point_list.append(
        IntradayPoint(
            minute_hhmm=hhmm,
            price=live_price,
            avg_price=last_point.avg_price,
            volume=ZERO,
            cum_volume=last_point.cum_volume,
        )
    )
    return tuple(point_list)
