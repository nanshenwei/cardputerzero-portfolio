"""CardputerZero 表现层交互状态机（遵循附录 B.1）。

职责：管理 4 个主视图切换、持仓列表选中与滚动、排序维度、隐私脱敏模式与背光档位循环。
边界：纯状态转换逻辑，不发起网络请求、不落盘、不依赖具体渲染框架。
"""

from dataclasses import dataclass
from enum import Enum

from carputer_stock.domain.market_hours import MarketSessionState
from carputer_stock.domain.models import PortfolioSnapshot, PositionSnapshot
from carputer_stock.platform.hardware import KeyAction


class UiView(str, Enum):
    """CardputerZero 四个主界面视图。"""

    HOME = "HOME"
    POSITIONS = "POSITIONS"
    DETAIL = "DETAIL"
    STATUS = "STATUS"


class SortMode(str, Enum):
    """持仓列表排序维度。"""

    DAILY_PNL = "DAILY_PNL"
    CHANGE_PCT = "CHANGE_PCT"
    MARKET_VALUE = "MARKET_VALUE"


_TOP_LEVEL_VIEWS = (UiView.HOME, UiView.POSITIONS, UiView.STATUS)
_SORT_CYCLE = (SortMode.DAILY_PNL, SortMode.CHANGE_PCT, SortMode.MARKET_VALUE)
_BACKLIGHT_LEVELS = (100, 60, 25, 0)
_IDLE_DIM_PERCENT = 15
_IDLE_DIM_TIMEOUT_SECONDS = 300.0


@dataclass
class UiState:
    """当前 UI 交互状态。"""

    active_view: UiView = UiView.HOME
    selected_index: int = 0
    scroll_offset: int = 0
    sort_mode: SortMode = SortMode.DAILY_PNL
    privacy_mode: bool = False
    backlight_index: int = 0
    is_auto_dimmed: bool = False
    should_quit: bool = False

    @property
    def backlight_percent(self) -> int:
        """当前目标背光亮度百分比（自动调暗时返回低功耗档位）。"""
        if self.is_auto_dimmed:
            return min(_BACKLIGHT_LEVELS[self.backlight_index], _IDLE_DIM_PERCENT)

        return _BACKLIGHT_LEVELS[self.backlight_index]


@dataclass(frozen=True)
class UiActionEffect:
    """按键处理后需要外层调度执行的轻量副作用指令。"""

    request_refresh: bool = False
    new_backlight_percent: int | None = None


def sort_positions(
    positions: tuple[PositionSnapshot, ...],
    sort_mode: SortMode,
) -> list[PositionSnapshot]:
    """按当前排序维度返回只读持仓快照的有序列表。"""
    if sort_mode == SortMode.CHANGE_PCT:
        return sorted(positions, key=lambda item: item.change_percent, reverse=True)

    if sort_mode == SortMode.MARKET_VALUE:
        return sorted(positions, key=lambda item: item.market_value, reverse=True)

    return sorted(positions, key=lambda item: item.daily_pnl, reverse=True)


def sort_mode_label(sort_mode: SortMode) -> str:
    """返回排序维度中文短标签。"""
    labels = {
        SortMode.DAILY_PNL: "日盈亏",
        SortMode.CHANGE_PCT: "涨跌幅",
        SortMode.MARKET_VALUE: "市值",
    }
    return labels[sort_mode]


class UiController:
    """驱动 CardputerZero 46 键交互的纯状态控制器。"""

    def __init__(self, visible_rows: int = 4) -> None:
        self._visible_rows = max(1, visible_rows)
        self._state = UiState()
        self._last_interaction_monotonic: float = 0.0

    @property
    def state(self) -> UiState:
        """返回当前 UI 状态对象。"""
        return self._state

    @property
    def visible_rows(self) -> int:
        """持仓列表单屏最大可见行数。"""
        return self._visible_rows

    def evaluate_power_saving(
        self,
        session_state: MarketSessionState,
        now_monotonic: float,
    ) -> int | None:
        """在收盘/休市且超过无操作阈值时自动调暗背光，开盘时自动恢复。

        Returns:
            若背光档位发生变化则返回目标百分比，否则返回 None。
        """
        is_closed = session_state in (MarketSessionState.POST_CLOSE, MarketSessionState.CLOSED_WEEKEND)
        idle_elapsed = max(0.0, now_monotonic - self._last_interaction_monotonic)

        if is_closed and idle_elapsed >= _IDLE_DIM_TIMEOUT_SECONDS:
            if not self._state.is_auto_dimmed:
                self._state.is_auto_dimmed = True
                return self._state.backlight_percent
            return None

        if not is_closed and self._state.is_auto_dimmed:
            self._state.is_auto_dimmed = False
            return self._state.backlight_percent

        return None

    def handle_key(
        self,
        action: KeyAction,
        snapshot: PortfolioSnapshot,
        now_monotonic: float = 0.0,
    ) -> UiActionEffect:
        """根据按键动作更新 UI 状态，并返回需由外层触发的副作用指令。"""
        position_count = len(snapshot.positions)
        self._clamp_selection(position_count)
        self._last_interaction_monotonic = now_monotonic

        if self._state.is_auto_dimmed and action != KeyAction.QUIT:
            self._state.is_auto_dimmed = False
            if action != KeyAction.CYCLE_BACKLIGHT:
                return UiActionEffect(new_backlight_percent=self._state.backlight_percent)

        if action == KeyAction.QUIT:
            self._state.should_quit = True
            return UiActionEffect()

        if action == KeyAction.TOGGLE_PRIVACY:
            self._state.privacy_mode = not self._state.privacy_mode
            return UiActionEffect()

        if action == KeyAction.REFRESH:
            return UiActionEffect(request_refresh=True)

        if action == KeyAction.CYCLE_BACKLIGHT:
            self._state.backlight_index = (self._state.backlight_index + 1) % len(_BACKLIGHT_LEVELS)
            return UiActionEffect(new_backlight_percent=self._state.backlight_percent)

        if action == KeyAction.CYCLE_SORT:
            current_pos = _SORT_CYCLE.index(self._state.sort_mode)
            self._state.sort_mode = _SORT_CYCLE[(current_pos + 1) % len(_SORT_CYCLE)]
            self._state.selected_index = 0
            self._state.scroll_offset = 0
            return UiActionEffect()

        if action == KeyAction.BACK:
            if self._state.active_view == UiView.DETAIL:
                self._state.active_view = UiView.POSITIONS
            else:
                self._state.active_view = UiView.HOME
            return UiActionEffect()

        if action in (KeyAction.LEFT, KeyAction.RIGHT):
            if self._state.active_view == UiView.DETAIL:
                self._state.active_view = UiView.POSITIONS
                return UiActionEffect()

            current_index = _TOP_LEVEL_VIEWS.index(self._state.active_view)
            step = 1 if action == KeyAction.RIGHT else -1
            self._state.active_view = _TOP_LEVEL_VIEWS[(current_index + step) % len(_TOP_LEVEL_VIEWS)]
            return UiActionEffect()

        if action == KeyAction.UP and self._state.active_view == UiView.POSITIONS:
            if position_count > 0:
                self._state.selected_index = max(0, self._state.selected_index - 1)
                self._clamp_selection(position_count)
            return UiActionEffect()

        if action == KeyAction.DOWN and self._state.active_view == UiView.POSITIONS:
            if position_count > 0:
                self._state.selected_index = min(position_count - 1, self._state.selected_index + 1)
                self._clamp_selection(position_count)
            return UiActionEffect()

        if action == KeyAction.ENTER:
            if self._state.active_view == UiView.POSITIONS and position_count > 0:
                self._state.active_view = UiView.DETAIL
            elif self._state.active_view == UiView.DETAIL:
                self._state.active_view = UiView.POSITIONS
            return UiActionEffect()

        return UiActionEffect()

    def _clamp_selection(self, position_count: int) -> None:
        """确保选中行与滚动偏移在合法范围内。"""
        if position_count <= 0:
            self._state.selected_index = 0
            self._state.scroll_offset = 0
            return

        self._state.selected_index = max(0, min(position_count - 1, self._state.selected_index))
        if self._state.selected_index < self._state.scroll_offset:
            self._state.scroll_offset = self._state.selected_index
        elif self._state.selected_index >= self._state.scroll_offset + self._visible_rows:
            self._state.scroll_offset = self._state.selected_index - self._visible_rows + 1
