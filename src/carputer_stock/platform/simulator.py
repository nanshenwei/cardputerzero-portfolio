"""跨平台终端 TUI 与键盘模拟后端（适用于 macOS 开发调试与无图形环境 Linux）。

职责：
1. 在交互式 TTY 下进入 cbreak 模式非阻塞读取方向键与快捷键，退出时严格还原终端属性；
2. 以清屏定位方式低闪烁刷新 TUI 文本帧，支持本地完整预览所有界面与交互。
边界：仅用于终端呈现与调试，不访问物理 framebuffer 或电池 sysfs。
"""

import os
import select
import sys
import termios
import tty

from carputer_stock.platform.hardware import (
    DeviceTelemetry,
    KeyAction,
    PlatformBackend,
    detect_lan_ip,
    read_process_rss_mb,
)


_SINGLE_CHAR_KEY_MAP: dict[str, KeyAction] = {
    "\t": KeyAction.RIGHT,
    "\r": KeyAction.ENTER,
    "\n": KeyAction.ENTER,
    "\x7f": KeyAction.BACK,
    "b": KeyAction.CYCLE_BACKLIGHT,
    "B": KeyAction.CYCLE_BACKLIGHT,
    "h": KeyAction.TOGGLE_PRIVACY,
    "H": KeyAction.TOGGLE_PRIVACY,
    "r": KeyAction.REFRESH,
    "R": KeyAction.REFRESH,
    "s": KeyAction.CYCLE_SORT,
    "S": KeyAction.CYCLE_SORT,
    "q": KeyAction.QUIT,
    "Q": KeyAction.QUIT,
    "j": KeyAction.DOWN,
    "k": KeyAction.UP,
}


class TerminalPlatformBackend(PlatformBackend):
    """基于 POSIX 终端的轻量 TUI 后端（零第三方依赖）。"""

    def __init__(self) -> None:
        self._is_tty = sys.stdin.isatty() and sys.stdout.isatty()
        self._saved_termios: list[object] | None = None
        self._backlight_percent = 80
        self._last_frame = ""

        if self._is_tty:
            fd = sys.stdin.fileno()
            self._saved_termios = termios.tcgetattr(fd)
            tty.setcbreak(fd)
            sys.stdout.write("\x1b[?25l\x1b[2J")
            sys.stdout.flush()

    @property
    def supports_rgb_framebuffer(self) -> bool:
        """终端模拟后端仅输出 TUI 文本帧，不使用像素帧缓冲。"""
        return False

    def read_key_nonblocking(self, timeout_seconds: float = 0.05) -> KeyAction | None:
        """在 TTY 下非阻塞读取方向键转义序列或单字符快捷键。"""
        if not self._is_tty:
            return None

        fd = sys.stdin.fileno()
        ready, _, _ = select.select([fd], [], [], max(0.0, timeout_seconds))
        if not ready:
            return None

        raw_bytes = os.read(fd, 1)
        if not raw_bytes:
            return None

        first_char = raw_bytes.decode("utf-8", errors="ignore")
        if first_char == "\x1b":
            return self._read_escape_sequence(fd)

        return _SINGLE_CHAR_KEY_MAP.get(first_char)

    def present_tui_frame(self, text_frame: str) -> None:
        """仅在帧内容变化时重绘，避免终端闪烁。"""
        if text_frame == self._last_frame:
            return

        self._last_frame = text_frame
        if self._is_tty:
            sys.stdout.write("\x1b[H\x1b[J" + text_frame)
            sys.stdout.flush()

    def present_rgb_frame(self, rgb_bytes: bytes, width: int, height: int) -> None:
        """终端后端不支持 RGB 帧缓冲（无操作）。"""
        return

    def set_backlight_percent(self, percent: int) -> int:
        """模拟更新背光档位百分比。"""
        self._backlight_percent = max(0, min(100, int(percent)))
        return self._backlight_percent

    def read_telemetry(self, web_port: int) -> DeviceTelemetry:
        """返回本机局域网 IP、内存与模拟背光档位。"""
        return DeviceTelemetry(
            lan_ip=detect_lan_ip(),
            web_port=web_port,
            battery_percent=None,
            memory_rss_mb=read_process_rss_mb(),
            backlight_percent=self._backlight_percent,
        )

    def close(self) -> None:
        """恢复终端光标与原始 termios 属性。"""
        if self._is_tty and self._saved_termios is not None:
            fd = sys.stdin.fileno()
            termios.tcsetattr(fd, termios.TCSADRAIN, self._saved_termios)
            sys.stdout.write("\x1b[?25h\n")
            sys.stdout.flush()
            self._saved_termios = None

    def _read_escape_sequence(self, fd: int) -> KeyAction | None:
        """解析 ESC 或 ANSI 方向键转义序列（ESC [ A/B/C/D）。"""
        ready, _, _ = select.select([fd], [], [], 0.02)
        if not ready:
            return KeyAction.BACK

        seq = os.read(fd, 2).decode("utf-8", errors="ignore")
        arrow_map = {
            "[A": KeyAction.UP,
            "[B": KeyAction.DOWN,
            "[C": KeyAction.RIGHT,
            "[D": KeyAction.LEFT,
        }
        return arrow_map.get(seq)
