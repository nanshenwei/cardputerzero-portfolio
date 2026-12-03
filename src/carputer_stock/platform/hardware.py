"""平台层抽象接口与跨平台设备状态读取。

职责：
1. 定义 KeyAction、DeviceTelemetry 与 PlatformBackend 抽象契约；
2. 提供零依赖的局域网 IP、进程 RSS 内存采集辅助函数。
边界：不包含具体硬件驱动写入或 UI 绘制逻辑。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
import socket
import sys


class KeyAction(str, Enum):
    """统一物理键盘/终端按键语义动作。"""

    LEFT = "LEFT"
    RIGHT = "RIGHT"
    UP = "UP"
    DOWN = "DOWN"
    ENTER = "ENTER"
    BACK = "BACK"
    REFRESH = "REFRESH"
    TOGGLE_PRIVACY = "TOGGLE_PRIVACY"
    CYCLE_SORT = "CYCLE_SORT"
    INVERT_SORT = "INVERT_SORT"
    SORT_MARKET_VALUE = "SORT_MARKET_VALUE"
    SORT_DAILY_PNL = "SORT_DAILY_PNL"
    SORT_CHANGE_PCT = "SORT_CHANGE_PCT"
    SORT_HOLDING_PNL = "SORT_HOLDING_PNL"
    SORT_HOLDING_PNL_RATE = "SORT_HOLDING_PNL_RATE"
    CYCLE_GROUP = "CYCLE_GROUP"
    CYCLE_BACKLIGHT = "CYCLE_BACKLIGHT"
    TOGGLE_MA = "TOGGLE_MA"
    TOGGLE_LIST_STYLE = "TOGGLE_LIST_STYLE"
    TOGGLE_UI_STYLE = "TOGGLE_UI_STYLE"
    CHART_ZOOM_IN = "CHART_ZOOM_IN"
    CHART_ZOOM_OUT = "CHART_ZOOM_OUT"
    CHART_PAN_LEFT = "CHART_PAN_LEFT"
    CHART_PAN_RIGHT = "CHART_PAN_RIGHT"
    CHART_VIEW_RESET = "CHART_VIEW_RESET"
    JUMP_HOME = "JUMP_HOME"
    JUMP_POSITIONS = "JUMP_POSITIONS"
    JUMP_WATCHLIST = "JUMP_WATCHLIST"
    JUMP_STATUS = "JUMP_STATUS"
    QUIT = "QUIT"


@dataclass(frozen=True)
class DeviceTelemetry:
    """只读设备运行状态快照（供顶栏与状态页展示）。"""

    lan_ip: str
    web_port: int
    battery_percent: int | None
    memory_rss_mb: float
    backlight_percent: int
    cpu_percent: float | None = None
    mem_used_percent: float | None = None
    mem_used_mb: float | None = None
    mem_total_mb: float | None = None
    cpu_temp_c: float | None = None
    battery_temp_c: float | None = None
    battery_voltage_v: float | None = None
    battery_status: str = ""


def detect_lan_ip() -> str:
    """尝试探测本机局域网 IP 地址，离线时回退 127.0.0.1。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.168.1.1", 80))
        address = str(sock.getsockname()[0])
        if address:
            return address
    except OSError:
        pass
    finally:
        sock.close()

    return "127.0.0.1"


def read_process_rss_mb() -> float:
    """读取当前进程常驻内存（MB，兼容 macOS 字节与 Linux KiB 单位差异）。"""
    try:
        from resource import RUSAGE_SELF, getrusage

        usage = getrusage(RUSAGE_SELF)
        max_rss = float(usage.ru_maxrss)
        if sys.platform == "darwin":
            return round(max_rss / (1024.0 * 1024.0), 1)

        return round(max_rss / 1024.0, 1)
    except (ImportError, OSError):
        return 0.0


class PlatformBackend(ABC):
    """显示、输入与硬件控制统一平台后端接口。"""

    @property
    @abstractmethod
    def supports_rgb_framebuffer(self) -> bool:
        """是否支持直接输出 RGB 像素帧缓冲。"""

    @abstractmethod
    def read_key_nonblocking(self, timeout_seconds: float = 0.05) -> KeyAction | None:
        """非阻塞或有界超时读取一次按键语义动作。"""

    @abstractmethod
    def present_tui_frame(self, text_frame: str) -> None:
        """向终端输出一帧 TUI 文本界面。"""

    @abstractmethod
    def present_rgb_frame(self, rgb_bytes: bytes, width: int, height: int) -> None:
        """向物理 LCD 帧缓冲输出一帧 RGB888 图像数据。"""

    @abstractmethod
    def set_backlight_percent(self, percent: int) -> int:
        """设置背光亮度百分比（0~100），返回实际生效值。"""

    @abstractmethod
    def read_telemetry(self, web_port: int) -> DeviceTelemetry:
        """读取设备电量、内存、IP 与当前背光状态。"""

    def get_esc_hold_progress(self) -> float | None:
        """返回长按 ESC 退出倒计时进度（0.0~1.0），未触发显示阈值时返回 None。"""
        return None

    @abstractmethod
    def close(self) -> None:
        """释放打开的设备句柄与终端状态。"""
