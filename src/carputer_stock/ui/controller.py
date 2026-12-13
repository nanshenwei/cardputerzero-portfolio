"""CardputerZero 表现层交互状态机（遵循附录 B.1）。

职责：管理总览/持仓/自选/状态 4 个主视图及详情页切换、列表选中与滚动、
      自选分组切换、排序维度、隐私脱敏模式与可选背光接管。
边界：纯状态转换逻辑，不发起网络请求、不落盘、不依赖具体渲染框架。
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
import time
from typing import Callable

from carputer_stock.domain.indicators import A_SHARE_INTRADAY_MAX_SLOT
from carputer_stock.domain.market_hours import CHINA_TZ, MarketSessionState, now_china
from carputer_stock.domain.models import (
    CHART_PERIOD_ORDER,
    ChartPeriod,
    PortfolioSnapshot,
    PositionSnapshot,
    RuntimeSettings,
    UiStyle,
    normalize_chart_period,
)
from carputer_stock.platform.hardware import KeyAction


class UiView(str, Enum):
    """CardputerZero 主界面、走势图表与详情视图。"""

    HOME = "HOME"
    POSITIONS = "POSITIONS"
    CHART = "CHART"
    DETAIL = "DETAIL"
    WATCHLIST = "WATCHLIST"
    WATCHLIST_DETAIL = "WATCHLIST_DETAIL"
    STATUS = "STATUS"


class SortMode(str, Enum):
    """持仓列表排序维度。"""

    DAILY_PNL = "DAILY_PNL"
    CHANGE_PCT = "CHANGE_PCT"
    HOLDING_PNL = "HOLDING_PNL"
    HOLDING_PNL_RATE = "HOLDING_PNL_RATE"
    MARKET_VALUE = "MARKET_VALUE"


class SortColumn(str, Enum):
    """持仓页 3 列可视化表头标识（从左到右与 320×170 屏幕三列严格对应）。"""

    MARKET_VALUE = "MARKET_VALUE"
    DAILY = "DAILY"
    HOLDING = "HOLDING"


_TOP_LEVEL_VIEWS = (UiView.HOME, UiView.POSITIONS, UiView.WATCHLIST, UiView.STATUS)
_SORT_COLUMNS = (SortColumn.MARKET_VALUE, SortColumn.DAILY, SortColumn.HOLDING)
_BACKLIGHT_LEVELS = (100, 70, 40, 15)
# 非盘中活跃交易时段（盘前、午间休盘、盘后与周末休市）：允许按超时自动调暗；
# 处于定时开屏保护窗内（如午间休盘）时只调暗不关屏，恢复活跃时段或按键即恢复正常亮度
_DIM_ELIGIBLE_SESSIONS = frozenset(
    {
        MarketSessionState.PRE_OPEN,
        MarketSessionState.MIDDAY_BREAK,
        MarketSessionState.POST_CLOSE,
        MarketSessionState.CLOSED_WEEKEND,
    }
)
# 处于“开屏时段不自动关屏”保护窗内时，自动调暗的最低保底亮度（避免 dim=0 误关屏）
_KEEP_ON_MIN_DIM_PERCENT = 5

# CardputerZero K 线水平缩放档位（260px 绘图区：1px=260根全览 ~ 14px=18根特写，默认索引3=5px/52根）
KLINE_ZOOM_SLOT_WIDTHS: tuple[int, ...] = (1, 2, 3, 5, 7, 10, 14)
KLINE_DEFAULT_ZOOM_LEVEL = 3
_ZERO_CHART_PLOT_WIDTH = 260


def kline_visible_count_for_zoom(zoom_level: int, plot_width: int = _ZERO_CHART_PLOT_WIDTH) -> int:
    """根据缩放档位返回 CardputerZero 主图可容纳的 K 线根数。"""
    clamped_idx = max(0, min(len(KLINE_ZOOM_SLOT_WIDTHS) - 1, zoom_level))
    slot_w = KLINE_ZOOM_SLOT_WIDTHS[clamped_idx]
    return max(8, plot_width // slot_w)


STATUS_HELP_VISIBLE_ROWS = 4
STATUS_HELP_ITEMS: tuple[tuple[str, str], ...] = (
    ("1-4 / A·D", "切换主页面(总览/持仓/自选/状态)"),
    ("W·S / Ent", "选股 · 回车直达走势图(再按切详情)"),
    ("图 A·D/W·S", "切周期(分时/日周月K/分钟K) · 切股"),
    ("M / V / T", "M切换均线 · V分时列表 · T像素风"),
    ("图表缩放/平移", "Q/E 缩放 · Shift+A/D 平移"),
    ("图表 0 键", "分时回全天 · K线回默认窗口"),
    ("O / W到顶", "持仓页进出表头排序选择框"),
    ("表头 A·D", "切列(市值/今日/持仓) Ent排序"),
    ("I 键", "一键反转当前持仓排序 正序/倒序"),
    ("5 / 6 / 7", "直达: 市值 / 今日额 / 今日涨跌%"),
    ("8 / 9", "直达: 持仓额 / 持仓%(再按反序)"),
    ("G 键", "自选股页面切换自选分组"),
    ("H·P / R", "H/P脱敏隐藏 · R刷新 · B调背光"),
    ("ESC 键", "短按逐级返回 · 长按1.5s进度条退出"),
)

# 各列头按 Enter 时的状态循环顺序（双维列与 Web 端保持一致：额▼ -> 额▲ -> %▼ -> %▲）
_COLUMN_SORT_STATES: dict[SortColumn, tuple[tuple[SortMode, bool], ...]] = {
    SortColumn.MARKET_VALUE: (
        (SortMode.MARKET_VALUE, True),
        (SortMode.MARKET_VALUE, False),
    ),
    SortColumn.DAILY: (
        (SortMode.DAILY_PNL, True),
        (SortMode.DAILY_PNL, False),
        (SortMode.CHANGE_PCT, True),
        (SortMode.CHANGE_PCT, False),
    ),
    SortColumn.HOLDING: (
        (SortMode.HOLDING_PNL, True),
        (SortMode.HOLDING_PNL, False),
        (SortMode.HOLDING_PNL_RATE, True),
        (SortMode.HOLDING_PNL_RATE, False),
    ),
}

_DIRECT_SORT_ACTIONS: dict[KeyAction, SortMode] = {
    KeyAction.SORT_MARKET_VALUE: SortMode.MARKET_VALUE,
    KeyAction.SORT_DAILY_PNL: SortMode.DAILY_PNL,
    KeyAction.SORT_CHANGE_PCT: SortMode.CHANGE_PCT,
    KeyAction.SORT_HOLDING_PNL: SortMode.HOLDING_PNL,
    KeyAction.SORT_HOLDING_PNL_RATE: SortMode.HOLDING_PNL_RATE,
}

_SORT_KEY_EXTRACTORS: dict[SortMode, Callable[[PositionSnapshot], Decimal]] = {
    SortMode.DAILY_PNL: lambda item: item.daily_pnl,
    SortMode.CHANGE_PCT: lambda item: item.change_percent,
    SortMode.HOLDING_PNL: lambda item: item.holding_pnl,
    SortMode.HOLDING_PNL_RATE: lambda item: item.holding_pnl_rate,
    SortMode.MARKET_VALUE: lambda item: item.market_value,
}


_INTRADAY_WINDOW_MINUTES = (A_SHARE_INTRADAY_MAX_SLOT, 120, 60, 30, 15)
_INTRADAY_REFRESH_SECONDS = 5
_KLINE_REFRESH_SECONDS = 15
_CHART_REFRESH_SESSIONS = frozenset({MarketSessionState.CALL_AUCTION, MarketSessionState.TRADING})


@dataclass(frozen=True)
class IntradayViewport:
    """以交易分钟为单位；未固定右端时跟随最新行情，回看历史时固定结束槽位。"""

    level: int = 0
    historical_end: int | None = None

    @property
    def minutes(self) -> int:
        return _INTRADAY_WINDOW_MINUTES[self.level]

    def bounds(self, latest_slot: int) -> tuple[int, int]:
        end = latest_slot if self.historical_end is None else min(latest_slot, self.historical_end)
        start = max(0, end - self.minutes)
        return start, start + self.minutes

    def after_key(self, action: KeyAction, latest_slot: int | None) -> "IntradayViewport":
        """单档缩放或移动四分之一窗口；回到最右端即恢复跟随。"""
        if action == KeyAction.CHART_VIEW_RESET:
            return IntradayViewport()

        level = self.level
        if action == KeyAction.CHART_ZOOM_IN:
            level = min(level + 1, len(_INTRADAY_WINDOW_MINUTES) - 1)
        elif action == KeyAction.CHART_ZOOM_OUT:
            level = max(level - 1, 0)
        if level == 0:
            return IntradayViewport()
        if latest_slot is None:
            return IntradayViewport(level)

        window = _INTRADAY_WINDOW_MINUTES[level]
        end = self.historical_end if self.historical_end is not None else latest_slot
        if action == KeyAction.CHART_PAN_LEFT:
            end -= max(1, window // 4)
        elif action == KeyAction.CHART_PAN_RIGHT:
            end += max(1, window // 4)
        end = max(window, end)
        return IntradayViewport(level, end if end < latest_slot else None)


@dataclass
class UiState:
    """当前 UI 交互状态。"""

    active_view: UiView = UiView.HOME
    selected_index: int = 0
    scroll_offset: int = 0
    watchlist_group_index: int = 0
    watchlist_selected_index: int = 0
    watchlist_scroll_offset: int = 0
    sort_mode: SortMode = SortMode.DAILY_PNL
    sort_descending: bool = True
    sort_header_focused: bool = False
    sort_header_column: SortColumn = SortColumn.DAILY
    status_scroll_offset: int = 0
    chart_source_view: UiView = UiView.POSITIONS
    chart_period: ChartPeriod = ChartPeriod.INTRADAY
    chart_show_ma: bool = True
    chart_show_cost_line: bool = True
    chart_kline_zoom_level: int = KLINE_DEFAULT_ZOOM_LEVEL
    chart_kline_pan_offset: int = 0
    intraday_viewport: IntradayViewport = IntradayViewport()
    detail_page: int = 0
    positions_sparkline_mode: bool = False
    ui_style_override: str | None = None
    privacy_mode: bool = False
    backlight_index: int = 0
    is_auto_dimmed: bool = False
    is_screen_off: bool = False
    should_quit: bool = False

    @property
    def backlight_percent(self) -> int:
        """手动切档后的目标背光百分比。"""
        return _BACKLIGHT_LEVELS[self.backlight_index]


@dataclass(frozen=True)
class UiActionEffect:
    """按键处理后需要外层调度执行的轻量副作用指令。"""

    request_refresh: bool = False
    new_backlight_percent: int | None = None
    request_chart_symbol: str = ""
    request_chart_period: ChartPeriod | None = None
    request_chart_force: bool = False
    settings_patch: dict[str, object] | None = None


def sort_column_for_mode(sort_mode: SortMode) -> SortColumn:
    """返回指定排序维度归属的表头列标识。"""
    if sort_mode == SortMode.MARKET_VALUE:
        return SortColumn.MARKET_VALUE

    if sort_mode in (SortMode.HOLDING_PNL, SortMode.HOLDING_PNL_RATE):
        return SortColumn.HOLDING

    return SortColumn.DAILY


def sort_positions(
    positions: tuple[PositionSnapshot, ...],
    sort_mode: SortMode,
    descending: bool = True,
) -> list[PositionSnapshot]:
    """按当前排序维度与方向返回只读持仓快照的稳定有序列表。

    主指标相同时按证券代码升序兜底，避免休市或停牌零值标的在轮询刷新时抖动换位。
    """
    extractor = _SORT_KEY_EXTRACTORS.get(sort_mode, _SORT_KEY_EXTRACTORS[SortMode.DAILY_PNL])
    symbol_ordered = sorted(positions, key=lambda item: item.symbol)
    return sorted(symbol_ordered, key=extractor, reverse=descending)


def sort_mode_label(sort_mode: SortMode, descending: bool | None = None) -> str:
    """返回排序维度中文短标签；提供 descending 时附带方向箭头。"""
    labels = {
        SortMode.DAILY_PNL: "今日额",
        SortMode.CHANGE_PCT: "今日%",
        SortMode.HOLDING_PNL: "持仓额",
        SortMode.HOLDING_PNL_RATE: "持仓%",
        SortMode.MARKET_VALUE: "市值",
    }
    base_label = labels[sort_mode]
    if descending is None:
        return base_label

    arrow = "▼" if descending else "▲"
    return f"{base_label}{arrow}"


def sort_column_label(column: SortColumn, active_mode: SortMode) -> str:
    """返回表头列的基础文案（不含方向箭头，便于 LCD 绘制矢量三角与 TUI 拼接箭头）。"""
    if column == SortColumn.MARKET_VALUE:
        return "市值"

    if column == SortColumn.DAILY:
        if active_mode == SortMode.DAILY_PNL:
            return "今日额"
        if active_mode == SortMode.CHANGE_PCT:
            return "今日%"
        return "今日盈亏"

    if active_mode == SortMode.HOLDING_PNL:
        return "持仓额"
    if active_mode == SortMode.HOLDING_PNL_RATE:
        return "持仓%"
    return "持仓盈亏"


def _hhmm_to_minutes(hhmm: str) -> int:
    """将 HH:MM 时刻字符串换算为自当日 00:00 起的分钟数。"""
    parts = hhmm.strip().split(":")
    if len(parts) != 2:
        return 0
    return int(parts[0]) * 60 + int(parts[1])


def is_in_screen_schedule_window(now_dt: datetime, settings: RuntimeSettings) -> bool:
    """判定指定时刻是否处于用户配置的定时亮屏窗口内（按北京时间计算）。"""
    local_dt = now_dt.replace(tzinfo=CHINA_TZ) if now_dt.tzinfo is None else now_dt.astimezone(CHINA_TZ)
    if settings.screen_schedule_trading_days_only and local_dt.weekday() >= 5:
        return False

    wake_mins = _hhmm_to_minutes(settings.screen_wake_time)
    sleep_mins = _hhmm_to_minutes(settings.screen_sleep_time)
    now_mins = local_dt.hour * 60 + local_dt.minute
    if wake_mins < sleep_mins:
        return wake_mins <= now_mins < sleep_mins

    return now_mins >= wake_mins or now_mins < sleep_mins


class UiController:
    """驱动 CardputerZero 46 键交互的纯状态控制器。

    说明：支持可选的无操作自动关屏、定时自动开关屏（如开盘前亮屏/盘后息屏）
    以及盘后背光调暗；三项全关闭时不干涉系统默认背光与休眠。
    """

    def __init__(
        self,
        visible_rows: int = 4,
        watchlist_visible_rows: int = 5,
        sparkline_visible_rows: int = 6,
        initial_monotonic: float | None = None,
    ) -> None:
        self._visible_rows = max(1, visible_rows)
        self._watchlist_visible_rows = max(1, watchlist_visible_rows)
        self._sparkline_visible_rows = max(1, sparkline_visible_rows)
        self._state = UiState()
        self._settings_synced = False
        self._last_chart_refresh: float | None = None
        self._last_interaction_monotonic: float = (
            initial_monotonic if initial_monotonic is not None else time.monotonic()
        )
        self._last_applied_takeover: bool = False
        self._last_schedule_in_window: bool | None = None
        self._manual_backlight_percent: int | None = None

    @property
    def state(self) -> UiState:
        """返回当前 UI 状态对象。"""
        return self._state

    def chart_refresh_due(
        self,
        now: float,
        session: MarketSessionState,
        period: ChartPeriod,
    ) -> bool:
        """屏幕停在盘中走势图页时按周期定期获取新快照，平移和缩放本身只操作已有数据。"""
        if session not in _CHART_REFRESH_SESSIONS:
            return False

        interval = _INTRADAY_REFRESH_SECONDS if period == ChartPeriod.INTRADAY else _KLINE_REFRESH_SECONDS
        if self._last_chart_refresh is not None and (now - self._last_chart_refresh) < interval:
            return False

        self._last_chart_refresh = now
        return True

    def intraday_refresh_due(self, now: float, session: MarketSessionState) -> bool:
        """兼容入口：按分时周期判定盘中图表是否到期刷新。"""
        return self.chart_refresh_due(now, session, ChartPeriod.INTRADAY)

    @property
    def visible_rows(self) -> int:
        """列表单屏最大可见行数（持仓常规模式）。"""
        return self._visible_rows

    @property
    def watchlist_visible_rows(self) -> int:
        """自选列表单屏最大可见行数。"""
        return self._watchlist_visible_rows

    @property
    def sparkline_visible_rows(self) -> int:
        """持仓迷你分时模式单屏最大可见行数。"""
        return self._sparkline_visible_rows

    def sync_defaults_from_settings(self, settings: RuntimeSettings) -> None:
        """首次启动时从持久化运行设置同步图表默认周期与均线开关。"""
        if self._settings_synced:
            return

        self._settings_synced = True
        self._state.chart_period = normalize_chart_period(
            settings.chart_default_period,
            default=ChartPeriod.INTRADAY,
        )
        self._state.chart_show_ma = bool(settings.chart_show_ma)
        self._state.chart_show_cost_line = bool(settings.chart_show_cost_line)

    def resolve_ui_style(self, settings: RuntimeSettings | None, fallback_style: str = "terminal") -> str:
        """解析当前生效界面风格（优先响应机身按键即时切换，再读取持久化运行设置）。"""
        if self._state.ui_style_override in (UiStyle.TERMINAL.value, UiStyle.PIXEL.value):
            return self._state.ui_style_override

        if settings is not None and settings.ui_style in (UiStyle.TERMINAL.value, UiStyle.PIXEL.value):
            return settings.ui_style

        return fallback_style if fallback_style in (UiStyle.TERMINAL.value, UiStyle.PIXEL.value) else "terminal"

    def visible_sparkline_symbols(self, snapshot: PortfolioSnapshot) -> tuple[str, ...]:
        """返回当前列表页可见行，供后台按需加载分时缩略图。"""
        state = self._state
        if state.active_view == UiView.POSITIONS:
            ordered = sort_positions(snapshot.positions, state.sort_mode, state.sort_descending)
            count = self._sparkline_visible_rows if state.positions_sparkline_mode else self._visible_rows
            rows = ordered[state.scroll_offset:state.scroll_offset + count]
        elif state.active_view == UiView.WATCHLIST and snapshot.watchlist_groups:
            index = min(state.watchlist_group_index, len(snapshot.watchlist_groups) - 1)
            group = snapshot.watchlist_groups[index]
            start = state.watchlist_scroll_offset
            rows = group.items[start:start + self._watchlist_visible_rows]
        else:
            return ()
        return tuple(item.symbol for item in rows)

    def active_chart_symbol(self, snapshot: PortfolioSnapshot) -> str | None:
        """返回当前走势图表页或详情页聚焦的标准证券代码。"""
        if self._state.chart_source_view == UiView.WATCHLIST:
            groups = snapshot.watchlist_groups
            if not groups:
                return None
            group = groups[min(self._state.watchlist_group_index, len(groups) - 1)]
            if not group.items:
                return None
            return group.items[min(self._state.watchlist_selected_index, len(group.items) - 1)].symbol

        ordered = sort_positions(snapshot.positions, self._state.sort_mode, self._state.sort_descending)
        if not ordered:
            return None
        return ordered[min(self._state.selected_index, len(ordered) - 1)].symbol

    def _resolve_active_backlight(self, settings: RuntimeSettings | None) -> int:
        """解析唤醒或亮屏时的目标亮度，优先尊重用户手动 B 键档位。"""
        if self._manual_backlight_percent is not None:
            return self._manual_backlight_percent

        if settings is not None:
            return settings.backlight_active_percent

        return self._state.backlight_percent

    def evaluate_power_saving(
        self,
        session_state: MarketSessionState,
        now_monotonic: float,
        settings: RuntimeSettings,
        now_dt: datetime | None = None,
    ) -> int | None:
        """按用户显式配置评估定时开关屏、无操作自动息屏与休盘/盘后自动调暗。

        规则契约：
        - 定时开屏窗口内且开启 screen_schedule_keep_on 时，禁止无操作自动关屏，
          午间休盘仅允许自动调暗（且不低于 _KEEP_ON_MIN_DIM_PERCENT），下午开盘或按键自动复亮；
        - 定时开屏窗口外（或未开启窗口不关屏保护）时，无操作达到 screen_off_idle_seconds 自动关屏（0%）。
        """
        has_schedule = settings.screen_schedule_enabled
        has_idle_off = settings.screen_off_idle_seconds > 0
        has_takeover = settings.backlight_takeover

        if not settings.has_screen_power_control():
            self._state.is_auto_dimmed = False
            self._state.is_screen_off = False
            self._last_applied_takeover = False
            self._last_schedule_in_window = None
            return None

        active_pct = self._resolve_active_backlight(settings)
        in_schedule_window = False
        if has_schedule:
            current_dt = now_dt if now_dt is not None else now_china()
            in_schedule_window = is_in_screen_schedule_window(current_dt, settings)
            previous_window = self._last_schedule_in_window
            self._last_schedule_in_window = in_schedule_window

            if previous_window is False and in_schedule_window:
                self._state.is_screen_off = False
                self._state.is_auto_dimmed = False
                self._last_interaction_monotonic = now_monotonic
                return active_pct

            if previous_window is True and not in_schedule_window:
                self._state.is_screen_off = True
                self._state.is_auto_dimmed = False
                return 0

            if previous_window is None and in_schedule_window and self._state.is_screen_off:
                self._state.is_screen_off = False
                self._state.is_auto_dimmed = False
                self._last_interaction_monotonic = now_monotonic
                return active_pct
        else:
            self._last_schedule_in_window = None

        keep_screen_on = has_schedule and in_schedule_window and settings.screen_schedule_keep_on
        idle_elapsed = max(0.0, now_monotonic - self._last_interaction_monotonic)
        if has_idle_off and not keep_screen_on:
            if idle_elapsed >= float(settings.screen_off_idle_seconds):
                if not self._state.is_screen_off:
                    self._state.is_screen_off = True
                    self._state.is_auto_dimmed = False
                    return 0
                return None

        if self._state.is_screen_off:
            return None

        if not has_takeover:
            self._state.is_auto_dimmed = False
            self._last_applied_takeover = False
            return None

        outside_schedule_window = has_schedule and not in_schedule_window
        if not self._last_applied_takeover:
            self._last_applied_takeover = True
            self._last_interaction_monotonic = now_monotonic
            self._state.is_auto_dimmed = False
            if outside_schedule_window:
                return None
            return active_pct

        is_dim_eligible = session_state in _DIM_ELIGIBLE_SESSIONS
        if is_dim_eligible and idle_elapsed >= float(settings.backlight_idle_timeout_seconds):
            if not self._state.is_auto_dimmed:
                self._state.is_auto_dimmed = True
                if keep_screen_on:
                    return max(_KEEP_ON_MIN_DIM_PERCENT, settings.backlight_dim_percent)
                return settings.backlight_dim_percent
            return None

        if not is_dim_eligible and self._state.is_auto_dimmed and not outside_schedule_window:
            self._state.is_auto_dimmed = False
            return active_pct

        return None

    def handle_key(
        self,
        action: KeyAction,
        snapshot: PortfolioSnapshot,
        now_monotonic: float | None = None,
        settings: RuntimeSettings | None = None,
        chart_bar_count: int | None = None,
        latest_intraday_slot: int | None = None,
    ) -> UiActionEffect:
        """根据按键动作更新 UI 状态，并返回需由外层触发的副作用指令。"""
        self._clamp_all(snapshot)
        self._last_interaction_monotonic = (
            now_monotonic if now_monotonic is not None else time.monotonic()
        )

        if (self._state.is_screen_off or self._state.is_auto_dimmed) and action != KeyAction.QUIT:
            self._state.is_screen_off = False
            self._state.is_auto_dimmed = False
            if action != KeyAction.CYCLE_BACKLIGHT:
                restore_pct = self._resolve_active_backlight(settings)
                return UiActionEffect(new_backlight_percent=restore_pct)

        if action == KeyAction.QUIT:
            self._state.should_quit = True
            return UiActionEffect()

        if action == KeyAction.TOGGLE_PRIVACY:
            self._state.privacy_mode = not self._state.privacy_mode
            return UiActionEffect()

        if action == KeyAction.REFRESH:
            if self._state.active_view == UiView.CHART:
                sym = self.active_chart_symbol(snapshot) or ""
                return UiActionEffect(
                    request_refresh=True,
                    request_chart_symbol=sym,
                    request_chart_period=self._state.chart_period if sym else None,
                    request_chart_force=bool(sym),
                )
            return UiActionEffect(request_refresh=True)

        if action == KeyAction.TOGGLE_UI_STYLE:
            current_style = self.resolve_ui_style(settings)
            next_style = (
                UiStyle.PIXEL.value
                if current_style == UiStyle.TERMINAL.value
                else UiStyle.TERMINAL.value
            )
            self._state.ui_style_override = next_style
            return UiActionEffect(settings_patch={"ui_style": next_style})

        if action == KeyAction.TOGGLE_LIST_STYLE:
            if self._state.active_view == UiView.POSITIONS:
                self._state.positions_sparkline_mode = not self._state.positions_sparkline_mode
                self._state.sort_header_focused = False
                self._clamp_all(snapshot)
            return UiActionEffect()

        if action == KeyAction.TOGGLE_MA:
            if self._state.active_view == UiView.CHART:
                next_flag = not self._state.chart_show_ma
                self._state.chart_show_ma = next_flag
                return UiActionEffect(settings_patch={"chart_show_ma": next_flag})
            return UiActionEffect()

        if action in (
            KeyAction.CHART_ZOOM_IN,
            KeyAction.CHART_ZOOM_OUT,
            KeyAction.CHART_PAN_LEFT,
            KeyAction.CHART_PAN_RIGHT,
            KeyAction.CHART_VIEW_RESET,
        ):
            if self._state.active_view != UiView.CHART:
                return UiActionEffect()
            if self._state.chart_period == ChartPeriod.INTRADAY:
                viewport = self._state.intraday_viewport
                self._state.intraday_viewport = viewport.after_key(action, latest_intraday_slot)
            else:
                self._handle_kline_viewport_action(action, chart_bar_count=chart_bar_count)
            return UiActionEffect()

        if action == KeyAction.CYCLE_BACKLIGHT:
            self._state.backlight_index = (self._state.backlight_index + 1) % len(_BACKLIGHT_LEVELS)
            self._manual_backlight_percent = self._state.backlight_percent
            return UiActionEffect(new_backlight_percent=self._state.backlight_percent)

        if action == KeyAction.JUMP_HOME:
            self._state.sort_header_focused = False
            self._state.active_view = UiView.HOME
            return UiActionEffect()

        if action == KeyAction.JUMP_POSITIONS:
            self._state.sort_header_focused = False
            self._state.active_view = UiView.POSITIONS
            return UiActionEffect()

        if action == KeyAction.JUMP_WATCHLIST:
            self._state.sort_header_focused = False
            self._state.active_view = UiView.WATCHLIST
            return UiActionEffect()

        if action == KeyAction.JUMP_STATUS:
            self._state.sort_header_focused = False
            self._state.active_view = UiView.STATUS
            return UiActionEffect()

        if action == KeyAction.CYCLE_SORT:
            if not snapshot.positions:
                self._state.sort_header_focused = False
                return UiActionEffect()

            if self._state.active_view != UiView.POSITIONS:
                self._state.active_view = UiView.POSITIONS
                self._enter_sort_header()
            elif self._state.sort_header_focused:
                self._state.sort_header_focused = False
            else:
                self._enter_sort_header()
            return UiActionEffect()

        if action == KeyAction.INVERT_SORT:
            if self._state.active_view == UiView.POSITIONS and snapshot.positions:
                self._apply_sort_state(
                    sort_mode=self._state.sort_mode,
                    descending=not self._state.sort_descending,
                )
            return UiActionEffect()

        if action in _DIRECT_SORT_ACTIONS:
            if self._state.active_view == UiView.POSITIONS and snapshot.positions:
                target_mode = _DIRECT_SORT_ACTIONS[action]
                next_descending = (
                    not self._state.sort_descending
                    if self._state.sort_mode == target_mode
                    else True
                )
                self._apply_sort_state(sort_mode=target_mode, descending=next_descending)
            return UiActionEffect()

        if action == KeyAction.CYCLE_GROUP:
            group_count = len(snapshot.watchlist_groups)
            if group_count > 0:
                self._state.sort_header_focused = False
                self._state.watchlist_group_index = (self._state.watchlist_group_index + 1) % group_count
                self._state.watchlist_selected_index = 0
                self._state.watchlist_scroll_offset = 0
                if self._state.active_view != UiView.WATCHLIST:
                    self._state.active_view = UiView.WATCHLIST
            return UiActionEffect()

        if action == KeyAction.BACK:
            if self._state.active_view == UiView.POSITIONS and self._state.sort_header_focused:
                self._state.sort_header_focused = False
            elif self._state.active_view == UiView.DETAIL:
                self._state.active_view = UiView.CHART
                sym = self.active_chart_symbol(snapshot) or ""
                return UiActionEffect(
                    request_chart_symbol=sym,
                    request_chart_period=self._state.chart_period if sym else None,
                )
            elif self._state.active_view == UiView.WATCHLIST_DETAIL:
                self._state.active_view = UiView.CHART
                sym = self.active_chart_symbol(snapshot) or ""
                return UiActionEffect(
                    request_chart_symbol=sym,
                    request_chart_period=self._state.chart_period if sym else None,
                )
            elif self._state.active_view == UiView.CHART:
                self._state.active_view = self._state.chart_source_view
            else:
                self._state.sort_header_focused = False
                self._state.active_view = UiView.HOME
            return UiActionEffect()

        if action in (KeyAction.LEFT, KeyAction.RIGHT):
            step = 1 if action == KeyAction.RIGHT else -1
            if self._state.active_view == UiView.POSITIONS and self._state.sort_header_focused:
                col_index = _SORT_COLUMNS.index(self._state.sort_header_column)
                self._state.sort_header_column = _SORT_COLUMNS[(col_index + step) % len(_SORT_COLUMNS)]
                return UiActionEffect()

            if self._state.active_view == UiView.CHART:
                cur_idx = CHART_PERIOD_ORDER.index(self._state.chart_period)
                next_period = CHART_PERIOD_ORDER[(cur_idx + step) % len(CHART_PERIOD_ORDER)]
                self._state.chart_period = next_period
                self._state.chart_kline_pan_offset = 0
                self._state.intraday_viewport = IntradayViewport(self._state.intraday_viewport.level)
                sym = self.active_chart_symbol(snapshot) or ""
                return UiActionEffect(
                    request_chart_symbol=sym,
                    request_chart_period=next_period if sym else None,
                    settings_patch={"chart_default_period": next_period.value},
                )

            if self._state.active_view == UiView.DETAIL:
                self._state.detail_page = (self._state.detail_page + step) % 2
                return UiActionEffect()

            if self._state.active_view == UiView.WATCHLIST_DETAIL:
                self._state.active_view = UiView.CHART
                return UiActionEffect()

            self._state.sort_header_focused = False
            current_index = _TOP_LEVEL_VIEWS.index(self._state.active_view)
            self._state.active_view = _TOP_LEVEL_VIEWS[(current_index + step) % len(_TOP_LEVEL_VIEWS)]
            return UiActionEffect()

        if action in (KeyAction.UP, KeyAction.DOWN):
            delta = -1 if action == KeyAction.UP else 1
            if self._state.active_view == UiView.CHART:
                if self._state.chart_source_view == UiView.WATCHLIST and snapshot.watchlist_groups:
                    active_group = snapshot.watchlist_groups[self._state.watchlist_group_index]
                    if active_group.items:
                        self._state.watchlist_selected_index = (
                            self._state.watchlist_selected_index + delta
                        ) % len(active_group.items)
                        self._clamp_all(snapshot)
                elif snapshot.positions:
                    self._state.selected_index = (self._state.selected_index + delta) % len(snapshot.positions)
                    self._clamp_all(snapshot)
                self._state.chart_kline_pan_offset = 0
                self._state.intraday_viewport = IntradayViewport(self._state.intraday_viewport.level)
                sym = self.active_chart_symbol(snapshot) or ""
                return UiActionEffect(
                    request_chart_symbol=sym,
                    request_chart_period=self._state.chart_period if sym else None,
                )

            if self._state.active_view == UiView.DETAIL:
                self._state.detail_page = (self._state.detail_page + delta) % 2
                return UiActionEffect()

            if self._state.active_view == UiView.POSITIONS and snapshot.positions:
                if self._state.sort_header_focused:
                    if action == KeyAction.DOWN:
                        self._state.sort_header_focused = False
                        self._state.selected_index = 0
                        self._state.scroll_offset = 0
                    return UiActionEffect()

                if (
                    not self._state.positions_sparkline_mode
                    and action == KeyAction.UP
                    and self._state.selected_index == 0
                ):
                    self._enter_sort_header()
                    return UiActionEffect()

                self._state.selected_index = max(
                    0,
                    min(len(snapshot.positions) - 1, self._state.selected_index + delta),
                )
                self._clamp_all(snapshot)
            elif self._state.active_view == UiView.WATCHLIST and snapshot.watchlist_groups:
                active_group = snapshot.watchlist_groups[self._state.watchlist_group_index]
                if active_group.items:
                    self._state.watchlist_selected_index = max(
                        0,
                        min(len(active_group.items) - 1, self._state.watchlist_selected_index + delta),
                    )
                    self._clamp_all(snapshot)
            elif self._state.active_view == UiView.STATUS:
                max_status_offset = max(0, len(STATUS_HELP_ITEMS) - STATUS_HELP_VISIBLE_ROWS)
                self._state.status_scroll_offset = max(
                    0,
                    min(max_status_offset, self._state.status_scroll_offset + delta),
                )
            return UiActionEffect()

        if action == KeyAction.ENTER:
            if self._state.active_view == UiView.POSITIONS and snapshot.positions:
                if self._state.sort_header_focused:
                    self._cycle_focused_column_sort()
                    return UiActionEffect()

                self._state.chart_source_view = UiView.POSITIONS
                self._state.active_view = UiView.CHART
                self._state.chart_kline_pan_offset = 0
                self._state.intraday_viewport = IntradayViewport(self._state.intraday_viewport.level)
                sym = self.active_chart_symbol(snapshot) or ""
                return UiActionEffect(
                    request_chart_symbol=sym,
                    request_chart_period=self._state.chart_period if sym else None,
                )
            if self._state.active_view == UiView.WATCHLIST and snapshot.watchlist_groups:
                active_group = snapshot.watchlist_groups[self._state.watchlist_group_index]
                if active_group.items:
                    self._state.chart_source_view = UiView.WATCHLIST
                    self._state.active_view = UiView.CHART
                    self._state.chart_kline_pan_offset = 0
                    self._state.intraday_viewport = IntradayViewport(self._state.intraday_viewport.level)
                    sym = self.active_chart_symbol(snapshot) or ""
                    return UiActionEffect(
                        request_chart_symbol=sym,
                        request_chart_period=self._state.chart_period if sym else None,
                    )
            if self._state.active_view == UiView.CHART:
                self._state.detail_page = 0
                if self._state.chart_source_view == UiView.WATCHLIST:
                    self._state.active_view = UiView.WATCHLIST_DETAIL
                else:
                    self._state.active_view = UiView.DETAIL
                return UiActionEffect()
            if self._state.active_view in (UiView.DETAIL, UiView.WATCHLIST_DETAIL):
                self._state.active_view = UiView.CHART
                sym = self.active_chart_symbol(snapshot) or ""
                return UiActionEffect(
                    request_chart_symbol=sym,
                    request_chart_period=self._state.chart_period if sym else None,
                )
            return UiActionEffect()

        return UiActionEffect()

    def _handle_kline_viewport_action(
        self,
        action: KeyAction,
        chart_bar_count: int | None = None,
    ) -> None:
        """处理 K 线水平范围缩放（放大/缩小可见根数）、左右平移历史窗口与一键复位。"""
        max_zoom_idx = len(KLINE_ZOOM_SLOT_WIDTHS) - 1
        if action == KeyAction.CHART_VIEW_RESET:
            self._state.chart_kline_zoom_level = KLINE_DEFAULT_ZOOM_LEVEL
            self._state.chart_kline_pan_offset = 0
            return

        if action == KeyAction.CHART_ZOOM_IN:
            self._state.chart_kline_zoom_level = min(max_zoom_idx, self._state.chart_kline_zoom_level + 1)
        elif action == KeyAction.CHART_ZOOM_OUT:
            self._state.chart_kline_zoom_level = max(0, self._state.chart_kline_zoom_level - 1)
        elif action in (KeyAction.CHART_PAN_LEFT, KeyAction.CHART_PAN_RIGHT):
            visible = kline_visible_count_for_zoom(self._state.chart_kline_zoom_level)
            step = max(2, visible // 4)
            if action == KeyAction.CHART_PAN_LEFT:
                self._state.chart_kline_pan_offset += step
            else:
                self._state.chart_kline_pan_offset = max(0, self._state.chart_kline_pan_offset - step)

        visible_after = kline_visible_count_for_zoom(self._state.chart_kline_zoom_level)
        if chart_bar_count is not None:
            max_pan = max(0, chart_bar_count - visible_after)
            self._state.chart_kline_pan_offset = max(0, min(max_pan, self._state.chart_kline_pan_offset))
        else:
            self._state.chart_kline_pan_offset = max(0, self._state.chart_kline_pan_offset)

    def _enter_sort_header(self) -> None:
        """进入持仓页表头聚焦态，默认将选择框定位到当前激活的排序列。"""
        self._state.sort_header_focused = True
        self._state.sort_header_column = sort_column_for_mode(self._state.sort_mode)

    def _apply_sort_state(self, sort_mode: SortMode, descending: bool) -> None:
        """更新持仓排序维度与方向，并同步重置列表游标到顶部。"""
        self._state.sort_mode = sort_mode
        self._state.sort_descending = descending
        self._state.sort_header_column = sort_column_for_mode(sort_mode)
        self._state.selected_index = 0
        self._state.scroll_offset = 0

    def _cycle_focused_column_sort(self) -> None:
        """按当前聚焦列头推进排序状态，保持焦点留在表头以便连按切换。"""
        column_states = _COLUMN_SORT_STATES[self._state.sort_header_column]
        current_pair = (self._state.sort_mode, self._state.sort_descending)
        if current_pair in column_states:
            next_idx = (column_states.index(current_pair) + 1) % len(column_states)
            next_mode, next_descending = column_states[next_idx]
        else:
            next_mode, next_descending = column_states[0]

        self._apply_sort_state(sort_mode=next_mode, descending=next_descending)

    def _clamp_all(self, snapshot: PortfolioSnapshot) -> None:
        """确保持仓、自选与状态教程页的选中行、分组索引与滚动偏移均在合法范围内。"""
        max_status_offset = max(0, len(STATUS_HELP_ITEMS) - STATUS_HELP_VISIBLE_ROWS)
        self._state.status_scroll_offset = max(0, min(max_status_offset, self._state.status_scroll_offset))

        pos_rows = self._sparkline_visible_rows if self._state.positions_sparkline_mode else self._visible_rows
        pos_count = len(snapshot.positions)
        if pos_count <= 0:
            self._state.selected_index = 0
            self._state.scroll_offset = 0
            self._state.sort_header_focused = False
        else:
            self._state.selected_index = max(0, min(pos_count - 1, self._state.selected_index))
            if self._state.selected_index < self._state.scroll_offset:
                self._state.scroll_offset = self._state.selected_index
            elif self._state.selected_index >= self._state.scroll_offset + pos_rows:
                self._state.scroll_offset = self._state.selected_index - pos_rows + 1

        group_count = len(snapshot.watchlist_groups)
        if group_count <= 0:
            self._state.watchlist_group_index = 0
            self._state.watchlist_selected_index = 0
            self._state.watchlist_scroll_offset = 0
            return

        self._state.watchlist_group_index = max(0, min(group_count - 1, self._state.watchlist_group_index))
        item_count = len(snapshot.watchlist_groups[self._state.watchlist_group_index].items)
        if item_count <= 0:
            self._state.watchlist_selected_index = 0
            self._state.watchlist_scroll_offset = 0
            return

        wl_rows = self._watchlist_visible_rows
        self._state.watchlist_selected_index = max(0, min(item_count - 1, self._state.watchlist_selected_index))
        if self._state.watchlist_selected_index < self._state.watchlist_scroll_offset:
            self._state.watchlist_scroll_offset = self._state.watchlist_selected_index
        elif self._state.watchlist_selected_index >= self._state.watchlist_scroll_offset + wl_rows:
            self._state.watchlist_scroll_offset = self._state.watchlist_selected_index - wl_rows + 1
