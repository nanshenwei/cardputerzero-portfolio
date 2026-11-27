"""集中式主题配色与金融数字格式化工具（遵循规范 §4.3 与附录 B.4）。

职责：
1. 统一定义中国 A 股红涨绿跌（cn）与美股绿涨红跌（us）RGB / ANSI 配色方案；
2. 提供小屏自适应金额格式化（元/万/亿）、百分比格式化、脱敏占位与中英文等宽截断。
边界：纯展示格式化，不包含任何财务计算或状态管理。
"""

from dataclasses import dataclass
from decimal import Decimal
import unicodedata

from carputer_stock.domain.models import ZERO


ANSI_RESET = "\x1b[0m"
ANSI_BOLD = "\x1b[1m"
ANSI_DIM = "\x1b[2m"


@dataclass(frozen=True)
class ThemePalette:
    """集中式 LCD RGB 与终端 ANSI 主题色表。"""

    bg_rgb: tuple[int, int, int]
    card_rgb: tuple[int, int, int]
    border_rgb: tuple[int, int, int]
    text_rgb: tuple[int, int, int]
    muted_rgb: tuple[int, int, int]
    accent_rgb: tuple[int, int, int]
    up_rgb: tuple[int, int, int]
    down_rgb: tuple[int, int, int]
    flat_rgb: tuple[int, int, int]
    warn_rgb: tuple[int, int, int]
    up_ansi: str
    down_ansi: str
    flat_ansi: str
    warn_ansi: str
    accent_ansi: str
    muted_ansi: str


CN_THEME = ThemePalette(
    bg_rgb=(12, 16, 24),
    card_rgb=(22, 29, 43),
    border_rgb=(45, 58, 82),
    text_rgb=(241, 245, 249),
    muted_rgb=(148, 163, 184),
    accent_rgb=(56, 189, 248),
    up_rgb=(239, 68, 68),
    down_rgb=(34, 197, 94),
    flat_rgb=(203, 213, 225),
    warn_rgb=(250, 204, 21),
    up_ansi="\x1b[91m",
    down_ansi="\x1b[92m",
    flat_ansi="\x1b[37m",
    warn_ansi="\x1b[93m",
    accent_ansi="\x1b[96m",
    muted_ansi="\x1b[90m",
)

US_THEME = ThemePalette(
    bg_rgb=CN_THEME.bg_rgb,
    card_rgb=CN_THEME.card_rgb,
    border_rgb=CN_THEME.border_rgb,
    text_rgb=CN_THEME.text_rgb,
    muted_rgb=CN_THEME.muted_rgb,
    accent_rgb=CN_THEME.accent_rgb,
    up_rgb=(34, 197, 94),
    down_rgb=(239, 68, 68),
    flat_rgb=CN_THEME.flat_rgb,
    warn_rgb=CN_THEME.warn_rgb,
    up_ansi="\x1b[92m",
    down_ansi="\x1b[91m",
    flat_ansi=CN_THEME.flat_ansi,
    warn_ansi=CN_THEME.warn_ansi,
    accent_ansi=CN_THEME.accent_ansi,
    muted_ansi=CN_THEME.muted_ansi,
)


def get_theme(color_scheme: str = "cn") -> ThemePalette:
    """按配置返回集中主题色板。"""
    if color_scheme.strip().lower() == "us":
        return US_THEME

    return CN_THEME


def direction_rgb(value: Decimal, theme: ThemePalette) -> tuple[int, int, int]:
    """根据正负方向返回涨跌 RGB 颜色。"""
    if value > ZERO:
        return theme.up_rgb

    if value < ZERO:
        return theme.down_rgb

    return theme.flat_rgb


def direction_ansi(value: Decimal, theme: ThemePalette) -> str:
    """根据正负方向返回涨跌 ANSI 颜色码。"""
    if value > ZERO:
        return theme.up_ansi

    if value < ZERO:
        return theme.down_ansi

    return theme.flat_ansi


def format_money(
    amount: Decimal,
    signed: bool = False,
    compact: bool = False,
    privacy_mode: bool = False,
) -> str:
    """格式化人民币金额，支持带符号、万/亿紧凑单位及脱敏隐藏。"""
    if privacy_mode:
        return "****"

    prefix = ""
    if signed:
        if amount > ZERO:
            prefix = "+"
        elif amount < ZERO:
            prefix = "-"
    elif amount < ZERO:
        prefix = "-"

    abs_val = abs(amount)
    if compact:
        if abs_val >= Decimal("100000000"):
            return f"{prefix}{abs_val / Decimal('100000000'):.2f}亿"

        if abs_val >= Decimal("100000"):
            return f"{prefix}{abs_val / Decimal('10000'):.2f}万"

    return f"{prefix}{abs_val:,.2f}"


def format_percent(ratio: Decimal, signed: bool = True) -> str:
    """将小数比率（如 0.166667）格式化为百分比字符串（如 '+16.67%'）。"""
    pct = ratio * Decimal("100")
    if signed:
        if pct > ZERO:
            return f"+{pct:.2f}%"

        if pct < ZERO:
            return f"-{abs(pct):.2f}%"

        return "0.00%"

    return f"{pct:.1f}%"


def display_width(text: str) -> int:
    """计算终端等宽字符显示宽度（中文宽字符按 2 列计）。"""
    width = 0
    for char in text:
        east_asian = unicodedata.east_asian_width(char)
        width += 2 if east_asian in ("W", "F") else 1

    return width


def truncate_display(text: str, max_columns: int) -> str:
    """按终端显示列宽安全截断文本，不切断字符。"""
    if display_width(text) <= max_columns:
        return text

    result: list[str] = []
    used = 0
    for char in text:
        char_width = 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        if used + char_width > max_columns:
            break
        result.append(char)
        used += char_width

    return "".join(result)


def pad_display(text: str, target_columns: int, align_right: bool = False) -> str:
    """按终端显示列宽对齐填充空格。"""
    clipped = truncate_display(text, target_columns)
    pad_count = max(0, target_columns - display_width(clipped))
    padding = " " * pad_count
    if align_right:
        return padding + clipped

    return clipped + padding
