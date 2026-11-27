"""CardputerZero Linux 硬件后端（ioctl+mmap Framebuffer / tca8418c evdev / sysfs）。

职责：
1. 通过 FBIOGET_VSCREENINFO/FBIOGET_FSCREENINFO 与 mmap 精确匹配 /dev/fb0（实机 320×170 16bpp）
   的真实 stride、偏移与 RGB 位域，优先使用 numpy 向量化写入，无 numpy 时回退纯 Python；
2. 默认读取 CardputerZero 46 键矩阵键盘节点 /dev/input/by-path/platform-3f804000.i2c-event，
   遵循 APPLaunch 交互规范：长按 ESC（1.5 秒）返回启动器，短按 ESC 返回上一页；
3. 读取 /sys/class/power_supply/bq27220-0 电量并控制 /sys/class/backlight/backlight 亮度。
边界：仅限 Linux 实机运行；硬件节点不可用时显式记录日志并安全降级，不崩溃业务主循环。
"""

from pathlib import Path
import fcntl
import mmap
import os
import select
import struct
import time

from carputer_stock.infra.observability import get_logger
from carputer_stock.platform.hardware import (
    DeviceTelemetry,
    KeyAction,
    PlatformBackend,
    detect_lan_ip,
    read_process_rss_mb,
)
from carputer_stock.platform.simulator import TerminalPlatformBackend


_LOGGER = get_logger("platform.linux_zero")

FBIOGET_VSCREENINFO = 0x4600
FBIOGET_FSCREENINFO = 0x4602
DEFAULT_CARDPUTER_EVDEV = "/dev/input/by-path/platform-3f804000.i2c-event"
ESC_HOLD_QUIT_SECONDS = 1.5

# Linux input_event (原生字长): tv_sec(l), tv_usec(l), type(H), code(H), value(i)
_EVDEV_EVENT_STRUCT = struct.Struct("@llHHi")
_EV_KEY = 1
_KEY_ESC = 1

_EVDEV_KEY_MAP: dict[int, KeyAction] = {
    105: KeyAction.LEFT,
    106: KeyAction.RIGHT,
    103: KeyAction.UP,
    108: KeyAction.DOWN,
    15: KeyAction.RIGHT,
    28: KeyAction.ENTER,
    14: KeyAction.BACK,
    19: KeyAction.REFRESH,
    35: KeyAction.TOGGLE_PRIVACY,
    31: KeyAction.CYCLE_SORT,
    48: KeyAction.CYCLE_BACKLIGHT,
    16: KeyAction.QUIT,
}


def convert_rgb888_to_rgb565(rgb_bytes: bytes) -> bytes:
    """将紧凑 RGB888 字节流转换为小端 RGB565（兼容无 numpy 环境与单元测试）。"""
    pixel_count = len(rgb_bytes) // 3
    output = bytearray(pixel_count * 2)

    src_index = 0
    dst_index = 0
    while src_index + 2 < len(rgb_bytes):
        red = rgb_bytes[src_index]
        green = rgb_bytes[src_index + 1]
        blue = rgb_bytes[src_index + 2]
        value565 = ((red & 0xF8) << 8) | ((green & 0xFC) << 3) | (blue >> 3)
        output[dst_index] = value565 & 0xFF
        output[dst_index + 1] = (value565 >> 8) & 0xFF
        src_index += 3
        dst_index += 2

    return bytes(output)


def convert_rgb888_to_bgra32(rgb_bytes: bytes) -> bytes:
    """将紧凑 RGB888 字节流转换为 32 位 BGRA/XRGB8888 像素格式。"""
    pixel_count = len(rgb_bytes) // 3
    output = bytearray(pixel_count * 4)

    src_index = 0
    dst_index = 0
    while src_index + 2 < len(rgb_bytes):
        output[dst_index] = rgb_bytes[src_index + 2]
        output[dst_index + 1] = rgb_bytes[src_index + 1]
        output[dst_index + 2] = rgb_bytes[src_index]
        output[dst_index + 3] = 0xFF
        src_index += 3
        dst_index += 4

    return bytes(output)


def rotate_rgb888_90_cw(rgb_bytes: bytes, width: int, height: int) -> bytes:
    """将 width×height 的 RGB888 图像顺时针旋转 90 度（输出 height×width）。"""
    output = bytearray(width * height * 3)
    for row in range(height):
        for col in range(width):
            src_offset = (row * width + col) * 3
            dst_row = col
            dst_col = height - 1 - row
            dst_offset = (dst_row * height + dst_col) * 3
            output[dst_offset : dst_offset + 3] = rgb_bytes[src_offset : src_offset + 3]

    return bytes(output)


def encode_rgb888_for_channels(
    rgb_bytes: bytes,
    width: int,
    height: int,
    bpp: int,
    channels: tuple[tuple[int, int, int], ...],
) -> bytes:
    """按 framebuffer 真实位域布局（R/G/B offset & length）编码像素字节流。"""
    try:
        import numpy as np

        rgb = np.frombuffer(rgb_bytes, dtype=np.uint8).reshape((height, width, 3)).astype(np.uint32)
        pixels = np.zeros((height, width), dtype=np.uint32)
        for channel_index, (bit_offset, bit_length, _) in enumerate(channels):
            pixels |= (rgb[:, :, channel_index] >> (8 - bit_length)) << bit_offset

        dtype = "<u2" if bpp == 16 else "<u4"
        return pixels.astype(dtype).tobytes()
    except ImportError:
        if bpp == 16:
            return convert_rgb888_to_rgb565(rgb_bytes)
        return convert_rgb888_to_bgra32(rgb_bytes)


class EscHoldTracker:
    """APPLaunch 规范 ESC 按键状态跟踪器：长按 >= 1.5s 触发退出，短按松开触发返回。"""

    def __init__(self, hold_seconds: float = ESC_HOLD_QUIT_SECONDS) -> None:
        self._hold_seconds = hold_seconds
        self._pressed_at: float | None = None
        self._quit_emitted = False

    def on_esc_event(self, key_value: int, now_monotonic: float) -> KeyAction | None:
        """处理 ESC 键的按下(1)/连发(2)/松开(0)事件。"""
        if key_value == 1:
            self._pressed_at = now_monotonic
            self._quit_emitted = False
            return None

        if key_value == 2:
            return self.poll_timeout(now_monotonic)

        if key_value == 0:
            was_pressed = self._pressed_at is not None
            already_quit = self._quit_emitted
            self._pressed_at = None
            self._quit_emitted = False
            if was_pressed and not already_quit:
                return KeyAction.BACK

        return None

    def poll_timeout(self, now_monotonic: float) -> KeyAction | None:
        """在无新事件到达时检查 ESC 是否已持续按满退出阈值。"""
        if self._pressed_at is None or self._quit_emitted:
            return None

        if now_monotonic - self._pressed_at >= self._hold_seconds:
            self._quit_emitted = True
            return KeyAction.QUIT

        return None


class _MappedFramebuffer:
    """基于 ioctl + mmap 的 Linux Framebuffer 写入封装。"""

    def __init__(self, path: Path) -> None:
        self._file = open(path, "r+b", buffering=0)
        try:
            var_buf = bytearray(160)
            fix_buf = bytearray(80)
            fcntl.ioctl(self._file, FBIOGET_VSCREENINFO, var_buf, True)
            fcntl.ioctl(self._file, FBIOGET_FSCREENINFO, fix_buf, True)

            self.width, self.height = struct.unpack_from("=II", var_buf, 0)
            self.xoffset, self.yoffset, self.bpp = struct.unpack_from("=III", var_buf, 16)
            self.channels = tuple(struct.unpack_from("=III", var_buf, offset) for offset in (32, 44, 56))
            self.stride = int(struct.unpack_from("=I", fix_buf, 48)[0])
            smem_len = int(struct.unpack_from("=I", fix_buf, 24)[0])

            bytes_per_pixel = self.bpp // 8
            if self.bpp not in (16, 32) or self.width <= 0 or self.height <= 0:
                raise RuntimeError(f"不支持的 framebuffer 规格: {self.width}x{self.height}@{self.bpp}bpp")

            if self.stride < (self.xoffset + self.width) * bytes_per_pixel:
                raise RuntimeError("framebuffer stride 小于可见行宽")

            if smem_len < self.stride * (self.yoffset + self.height):
                raise RuntimeError("framebuffer 映射长度不足")

            self._memory = mmap.mmap(
                self._file.fileno(),
                smem_len,
                mmap.MAP_SHARED,
                mmap.PROT_WRITE | mmap.PROT_READ,
            )
        except Exception:
            self._file.close()
            raise

    def write_rgb888(self, rgb_bytes: bytes, width: int, height: int) -> None:
        """将 RGB888 图像按可见行 stride 写入 mmap 帧缓冲。"""
        payload = rgb_bytes
        if self.width == height and self.height == width:
            payload = rotate_rgb888_90_cw(rgb_bytes, width, height)

        encoded = encode_rgb888_for_channels(
            rgb_bytes=payload,
            width=self.width,
            height=self.height,
            bpp=self.bpp,
            channels=self.channels,
        )
        bytes_per_pixel = self.bpp // 8
        row_bytes = self.width * bytes_per_pixel
        x_byte_offset = self.xoffset * bytes_per_pixel

        for row in range(self.height):
            dst_start = (self.yoffset + row) * self.stride + x_byte_offset
            src_start = row * row_bytes
            self._memory[dst_start : dst_start + row_bytes] = encoded[src_start : src_start + row_bytes]

    def close(self) -> None:
        """解除 mmap 映射并关闭文件描述符。"""
        self._memory.close()
        self._file.close()


class LinuxZeroPlatformBackend(PlatformBackend):
    """CardputerZero Linux 实机驱动后端（适配 Debian 13 + APPLaunch）。"""

    def __init__(
        self,
        framebuffer_path: str = "/dev/fb0",
        evdev_path: str = "",
    ) -> None:
        self._fb_path = Path(framebuffer_path)
        self._fb: _MappedFramebuffer | None = self._open_framebuffer()
        self._backlight_dir = self._find_first_sysfs_dir(Path("/sys/class/backlight"))
        self._battery_dir = self._find_battery_sysfs_dir(Path("/sys/class/power_supply"))
        self._backlight_percent = self._read_current_backlight_percent()
        self._esc_tracker = EscHoldTracker()

        resolved_evdev = evdev_path.strip() or DEFAULT_CARDPUTER_EVDEV
        self._evdev_fd: int | None = self._open_evdev(resolved_evdev)
        self._terminal_fallback = TerminalPlatformBackend() if self._evdev_fd is None else None

    @property
    def supports_rgb_framebuffer(self) -> bool:
        """判断 mmap framebuffer 是否已成功打开。"""
        return self._fb is not None

    def read_key_nonblocking(self, timeout_seconds: float = 0.05) -> KeyAction | None:
        """优先从 tca8418c evdev 读取物理按键（含长按 ESC 退出检测），不可用时回退终端。"""
        if self._evdev_fd is None:
            if self._terminal_fallback is not None:
                return self._terminal_fallback.read_key_nonblocking(timeout_seconds)
            return None

        now_mono = time.monotonic()
        esc_quit = self._esc_tracker.poll_timeout(now_mono)
        if esc_quit is not None:
            return esc_quit

        ready, _, _ = select.select([self._evdev_fd], [], [], max(0.0, timeout_seconds))
        if not ready:
            return self._esc_tracker.poll_timeout(time.monotonic())

        try:
            raw_event = os.read(self._evdev_fd, _EVDEV_EVENT_STRUCT.size)
        except OSError:
            return None

        if len(raw_event) != _EVDEV_EVENT_STRUCT.size:
            return None

        _, _, event_type, key_code, key_value = _EVDEV_EVENT_STRUCT.unpack(raw_event)
        if event_type != _EV_KEY:
            return None

        if key_code == _KEY_ESC:
            return self._esc_tracker.on_esc_event(key_value, time.monotonic())

        if key_value in (1, 2):
            return _EVDEV_KEY_MAP.get(key_code)

        return None

    def present_tui_frame(self, text_frame: str) -> None:
        """在未使用 framebuffer 时通过终端回退输出。"""
        if self._terminal_fallback is not None:
            self._terminal_fallback.present_tui_frame(text_frame)

    def present_rgb_frame(self, rgb_bytes: bytes, width: int, height: int) -> None:
        """将渲染完成的 320×170 RGB888 帧通过 mmap 写入 /dev/fb0。"""
        if self._fb is None:
            return

        try:
            self._fb.write_rgb888(rgb_bytes, width, height)
        except OSError as exc:
            _LOGGER.warning("写入 framebuffer(%s) 失败: %s", str(self._fb_path), str(exc))

    def set_backlight_percent(self, percent: int) -> int:
        """通过 /sys/class/backlight 设置屏幕亮度百分比。"""
        clamped = max(0, min(100, int(percent)))
        self._backlight_percent = clamped

        if self._backlight_dir is None:
            return clamped

        try:
            max_val = int((self._backlight_dir / "max_brightness").read_text(encoding="utf-8").strip())
            target_val = int(round(max_val * clamped / 100.0))
            (self._backlight_dir / "brightness").write_text(f"{target_val}\n", encoding="utf-8")
        except (OSError, ValueError) as exc:
            _LOGGER.warning("设置背光失败: %s", str(exc))

        return clamped

    def read_telemetry(self, web_port: int) -> DeviceTelemetry:
        """读取 CardputerZero 电量、内存与局域网地址。"""
        battery_percent = self._read_battery_percent()
        return DeviceTelemetry(
            lan_ip=detect_lan_ip(),
            web_port=web_port,
            battery_percent=battery_percent,
            memory_rss_mb=read_process_rss_mb(),
            backlight_percent=self._backlight_percent,
        )

    def close(self) -> None:
        """释放 framebuffer 映射、键盘描述符与终端回退后端。"""
        if self._evdev_fd is not None:
            try:
                os.close(self._evdev_fd)
            except OSError:
                pass
            self._evdev_fd = None

        if self._fb is not None:
            self._fb.close()
            self._fb = None

        if self._terminal_fallback is not None:
            self._terminal_fallback.close()

    def _open_framebuffer(self) -> _MappedFramebuffer | None:
        """打开并映射 framebuffer，失败时记录日志并安全降级。"""
        if not self._fb_path.exists():
            return None

        try:
            mapped = _MappedFramebuffer(self._fb_path)
            _LOGGER.info(
                "已打开 framebuffer %s (%dx%d@%dbpp stride=%d)",
                str(self._fb_path),
                mapped.width,
                mapped.height,
                mapped.bpp,
                mapped.stride,
            )
            return mapped
        except (OSError, RuntimeError) as exc:
            _LOGGER.warning("打开 framebuffer(%s) 失败，将回退 TUI: %s", str(self._fb_path), str(exc))
            return None

    def _find_first_sysfs_dir(self, parent_dir: Path) -> Path | None:
        """查找 sysfs 目录下首个子设备节点。"""
        if not parent_dir.exists():
            return None

        for child in sorted(parent_dir.iterdir()):
            if child.is_dir():
                return child

        return None

    def _find_battery_sysfs_dir(self, power_dir: Path) -> Path | None:
        """查找包含 capacity 节点的电池 sysfs 目录。"""
        if not power_dir.exists():
            return None

        for child in sorted(power_dir.iterdir()):
            if (child / "capacity").exists():
                return child

        return None

    def _read_current_backlight_percent(self) -> int:
        """读取设备当前背光百分比作为初始状态。"""
        if self._backlight_dir is None:
            return 80

        try:
            cur_val = int((self._backlight_dir / "brightness").read_text(encoding="utf-8").strip())
            max_val = int((self._backlight_dir / "max_brightness").read_text(encoding="utf-8").strip())
            if max_val > 0:
                return max(0, min(100, int(round(cur_val * 100.0 / max_val))))
        except (OSError, ValueError):
            pass

        return 80

    def _read_battery_percent(self) -> int | None:
        """读取电池剩余电量百分比（不可读时返回 None）。"""
        if self._battery_dir is None:
            return None

        try:
            raw_val = int((self._battery_dir / "capacity").read_text(encoding="utf-8").strip())
            return max(0, min(100, raw_val))
        except (OSError, ValueError):
            return None

    def _open_evdev(self, evdev_path: str) -> int | None:
        """尝试以非阻塞只读方式打开键盘 evdev 节点。"""
        candidate_path = evdev_path.strip()
        if not candidate_path:
            return None

        try:
            return os.open(candidate_path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError as exc:
            _LOGGER.warning("打开键盘节点 %s 失败，将回退终端输入: %s", candidate_path, str(exc))
            return None
