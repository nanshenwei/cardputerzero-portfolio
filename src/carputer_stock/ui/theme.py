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
    """集中式 LCD RGB 与终端 ANSI 主题色表（融合像素终端高对比层级）。"""

    bg_rgb: tuple[int, int, int]
    card_rgb: tuple[int, int, int]
    sel_rgb: tuple[int, int, int]
    border_rgb: tuple[int, int, int]
    faint_rgb: tuple[int, int, int]
    text_rgb: tuple[int, int, int]
    muted_rgb: tuple[int, int, int]
    accent_rgb: tuple[int, int, int]
    up_rgb: tuple[int, int, int]
    down_rgb: tuple[int, int, int]
    flat_rgb: tuple[int, int, int]
    warn_rgb: tuple[int, int, int]
    vwap_rgb: tuple[int, int, int]
    ma5_rgb: tuple[int, int, int]
    ma10_rgb: tuple[int, int, int]
    ma20_rgb: tuple[int, int, int]
    cost_line_rgb: tuple[int, int, int]
    up_ansi: str
    down_ansi: str
    flat_ansi: str
    warn_ansi: str
    accent_ansi: str
    muted_ansi: str


CN_THEME = ThemePalette(
    bg_rgb=(12, 15, 22),
    card_rgb=(20, 26, 38),
    sel_rgb=(30, 40, 58),
    border_rgb=(36, 44, 58),
    faint_rgb=(74, 84, 102),
    text_rgb=(236, 240, 246),
    muted_rgb=(134, 146, 166),
    accent_rgb=(104, 182, 255),
    up_rgb=(232, 72, 72),
    down_rgb=(38, 186, 120),
    flat_rgb=(126, 136, 152),
    warn_rgb=(245, 194, 66),
    vwap_rgb=(248, 206, 68),
    ma5_rgb=(248, 206, 68),
    ma10_rgb=(216, 124, 255),
    ma20_rgb=(88, 196, 255),
    cost_line_rgb=(56, 212, 228),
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
    sel_rgb=CN_THEME.sel_rgb,
    border_rgb=CN_THEME.border_rgb,
    faint_rgb=CN_THEME.faint_rgb,
    text_rgb=CN_THEME.text_rgb,
    muted_rgb=CN_THEME.muted_rgb,
    accent_rgb=CN_THEME.accent_rgb,
    up_rgb=(38, 186, 120),
    down_rgb=(232, 72, 72),
    flat_rgb=CN_THEME.flat_rgb,
    warn_rgb=CN_THEME.warn_rgb,
    vwap_rgb=CN_THEME.vwap_rgb,
    ma5_rgb=CN_THEME.ma5_rgb,
    ma10_rgb=CN_THEME.ma10_rgb,
    ma20_rgb=CN_THEME.ma20_rgb,
    cost_line_rgb=CN_THEME.cost_line_rgb,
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


def format_valuation(value: Decimal | None, digits: int = 2) -> str:
    """格式化 PE / PB 等估值倍数；缺失或 ETF 统一显示 '--'。"""
    if value is None:
        return "--"

    abs_val = abs(value)
    if abs_val >= Decimal("1000"):
        return f"{value:.0f}"

    if abs_val >= Decimal("100"):
        return f"{value:.1f}"

    return f"{value:.{digits}f}"


def format_market_cap_yi(cap_yi: Decimal | None) -> str:
    """将单位为亿元的市值格式化为紧凑字符串（如 '1.85万亿' / '9847亿' / '22.4亿'）。"""
    if cap_yi is None or cap_yi <= ZERO:
        return "--"

    if cap_yi >= Decimal("10000"):
        return f"{cap_yi / Decimal('10000'):.2f}万亿"

    if cap_yi >= Decimal("1000"):
        return f"{cap_yi:.0f}亿"

    return f"{cap_yi:.1f}亿"


def format_amount_wan(amount_wan: Decimal | None) -> str:
    """将单位为万元的成交额格式化为紧凑字符串（如 '59.0亿' / '8540万'）。"""
    if amount_wan is None or amount_wan <= ZERO:
        return "--"

    if amount_wan >= Decimal("10000"):
        return f"{amount_wan / Decimal('10000'):.1f}亿"

    return f"{amount_wan:.0f}万"


def format_volume_lots(volume_lots: int | None) -> str:
    """将单位为手的成交量格式化为紧凑字符串（如 '4.0万手' / '850手'）。"""
    if volume_lots is None or volume_lots <= 0:
        return "--"

    if volume_lots >= 100_000_000:
        return f"{volume_lots / 100_000_000.0:.2f}亿手"

    if volume_lots >= 10_000:
        return f"{volume_lots / 10_000.0:.1f}万手"

    return f"{volume_lots}手"


def format_percent_direct(percent_value: Decimal | None, digits: int = 2) -> str:
    """格式化本身已是百分数的指标（如换手率 1.74 -> '1.74%'）。"""
    if percent_value is None:
        return "--"

    return f"{percent_value:.{digits}f}%"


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
