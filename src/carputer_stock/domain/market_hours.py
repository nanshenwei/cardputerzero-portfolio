"""A 股交易时段状态机与轮询频率决策。

职责：基于中国标准时间（UTC+8）判定当前处于盘前集合竞价、连续竞价、午休还是休市，
      并给出对应的推荐行情轮询间隔。
边界：纯时间判断逻辑；法定节假日以显式日期集合注入，默认处理周一至周五常规时段。
"""

from datetime import date, datetime, time, timedelta, timezone
from enum import Enum


CHINA_TZ = timezone(timedelta(hours=8))

_TRADING_DAY_ROLLOVER = time(8, 30)
_PRE_MARKET_START = time(9, 15)
_MORNING_OPEN = time(9, 30)
_MORNING_CLOSE = time(11, 30)
_MORNING_TAIL = time(11, 35)
_AFTERNOON_PRE = time(12, 55)
_AFTERNOON_OPEN = time(13, 0)
_AFTERNOON_CLOSE = time(15, 0)
_AFTERNOON_TAIL = time(15, 5)
CONTINUOUS_SESSIONS = ((_MORNING_OPEN, _MORNING_CLOSE), (_AFTERNOON_OPEN, _AFTERNOON_CLOSE))


class MarketSessionState(str, Enum):
    """A 股市场交易时段显式状态。"""

    PRE_OPEN = "PRE_OPEN"
    CALL_AUCTION = "CALL_AUCTION"
    TRADING = "TRADING"
    MIDDAY_BREAK = "MIDDAY_BREAK"
    POST_CLOSE = "POST_CLOSE"
    CLOSED_WEEKEND = "CLOSED_WEEKEND"


def now_china() -> datetime:
    """返回当前中国标准时间（UTC+8）。"""
    return datetime.now(tz=CHINA_TZ)


def resolve_effective_trading_date(
    current_time: datetime,
    holidays: frozenset[date] | None = None,
) -> date:
    """解析当前时刻对应的有效 A 股交易日（与券商/同花顺 08:30 切日规则对齐）。

    规则：
    - 非交易日（周末或法定节假日）以及交易日 08:30 之前，行情源仍展示上一交易日收盘数据，
      有效交易日回溯至最近一个交易日；
    - 交易日 08:30（含）起，切入当日新交易日。
    """
    if current_time.tzinfo is None:
        local_dt = current_time.replace(tzinfo=CHINA_TZ)
    else:
        local_dt = current_time.astimezone(CHINA_TZ)

    holiday_set = holidays or frozenset()
    candidate = local_dt.date()
    is_today_trading = candidate.weekday() < 5 and candidate not in holiday_set
    if is_today_trading and local_dt.time() >= _TRADING_DAY_ROLLOVER:
        return candidate

    candidate -= timedelta(days=1)
    while candidate.weekday() >= 5 or candidate in holiday_set:
        candidate -= timedelta(days=1)

    return candidate


def classify_market_session(
    current_time: datetime,
    holidays: frozenset[date] | None = None,
) -> MarketSessionState:
    """判定指定时刻所处的 A 股交易时段状态。

    Args:
        current_time: 待判定的时间（若无时区信息，按中国标准时间解释）。
        holidays: 可选额外法定休市日期集合。

    Returns:
        MarketSessionState 枚举值。
    """
    if current_time.tzinfo is None:
        local_dt = current_time.replace(tzinfo=CHINA_TZ)
    else:
        local_dt = current_time.astimezone(CHINA_TZ)

    if local_dt.weekday() >= 5:
        return MarketSessionState.CLOSED_WEEKEND

    if holidays is not None and local_dt.date() in holidays:
        return MarketSessionState.CLOSED_WEEKEND

    clock = local_dt.time()
    if clock < _PRE_MARKET_START:
        return MarketSessionState.PRE_OPEN

    if _PRE_MARKET_START <= clock < _MORNING_OPEN:
        return MarketSessionState.CALL_AUCTION

    if _MORNING_OPEN <= clock <= _MORNING_CLOSE:
        return MarketSessionState.TRADING

    if _MORNING_CLOSE < clock < _AFTERNOON_OPEN:
        return MarketSessionState.MIDDAY_BREAK

    if _AFTERNOON_OPEN <= clock <= _AFTERNOON_CLOSE:
        return MarketSessionState.TRADING

    return MarketSessionState.POST_CLOSE


def is_active_polling_window(
    current_time: datetime,
    holidays: frozenset[date] | None = None,
) -> bool:
    """判断当前是否处于需要高频拉取行情的活跃窗口（含开收盘前后 5 分钟缓冲）。"""
    if current_time.tzinfo is None:
        local_dt = current_time.replace(tzinfo=CHINA_TZ)
    else:
        local_dt = current_time.astimezone(CHINA_TZ)

    if local_dt.weekday() >= 5:
        return False

    if holidays is not None and local_dt.date() in holidays:
        return False

    clock = local_dt.time()
    in_morning_window = _PRE_MARKET_START <= clock <= _MORNING_TAIL
    in_afternoon_window = _AFTERNOON_PRE <= clock <= _AFTERNOON_TAIL
    return in_morning_window or in_afternoon_window


def recommended_poll_interval(
    current_time: datetime,
    trading_poll_seconds: float,
    idle_poll_seconds: float,
    holidays: frozenset[date] | None = None,
) -> float:
    """根据当前交易时段返回推荐的行情轮询间隔（秒）。"""
    if is_active_polling_window(current_time, holidays=holidays):
        return trading_poll_seconds

    return idle_poll_seconds


def session_display_label(state: MarketSessionState) -> str:
    """返回适合小屏状态栏展示的中文时段标签。"""
    labels = {
        MarketSessionState.PRE_OPEN: "盘前",
        MarketSessionState.CALL_AUCTION: "竞价",
        MarketSessionState.TRADING: "交易中",
        MarketSessionState.MIDDAY_BREAK: "午休",
        MarketSessionState.POST_CLOSE: "已收盘",
        MarketSessionState.CLOSED_WEEKEND: "休市",
    }
    return labels[state]
