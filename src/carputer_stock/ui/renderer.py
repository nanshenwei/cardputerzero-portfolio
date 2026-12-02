"""CardputerZero 纯展示渲染器（TUI 文本帧 + Pillow 320×170 高清晰度 LCD 帧）。

职责：消费只读 PortfolioSnapshot、UiState、DeviceTelemetry 与 MetricsSnapshot，生成渲染帧。
设计要点：
1. 针对 1.9" 320×170 低像素密度屏，正文字号 ≥ 13px，数字使用 JetBrainsMono-Bold 等宽粗体防锯齿；
2. 顶栏采用左对齐清晰排布（电量百分比 + 交易时段 + 链路状态），右侧用 textbbox 精确贴边不裁切；
3. 非交易时段按空闲轮询周期放宽陈旧阈值，避免收盘后误报“陈旧 XXs”；无采样时延迟显示 '--'。
边界：遵循附录 B.2，绝不在渲染函数中发起网络请求、磁盘读写或修改业务状态。
"""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from carputer_stock.domain.market_hours import MarketSessionState, session_display_label
from carputer_stock.domain.models import PortfolioSnapshot, SyncHealthState
from carputer_stock.domain.symbol import SecurityType
from carputer_stock.infra.observability import MetricsSnapshot
from carputer_stock.platform.hardware import DeviceTelemetry
from carputer_stock.ui.controller import (
    STATUS_HELP_ITEMS,
    STATUS_HELP_VISIBLE_ROWS,
    SortColumn,
    SortMode,
    UiState,
    UiView,
    sort_column_for_mode,
    sort_column_label,
    sort_mode_label,
    sort_positions,
)
from carputer_stock.ui.theme import (
    ANSI_BOLD,
    ANSI_RESET,
    ThemePalette,
    direction_ansi,
    direction_rgb,
    format_money,
    format_percent,
    get_theme,
    pad_display,
    truncate_display,
)


_CJK_FONT_CANDIDATES = (
    "/usr/share/APPLaunch/share/font/AlibabaPuHuiTi-3-55-Regular.ttf",
    "/usr/share/APPLaunch/share/font/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
)

_MONO_BOLD_FONT_CANDIDATES = (
    "/usr/share/APPLaunch/share/font/JetBrainsMono-Bold.ttf",
    "/usr/share/APPLaunch/share/font/Montserrat-Bold.ttf",
    "/usr/share/APPLaunch/share/font/DejaVuSansMono.ttf",
    "/usr/share/APPLaunch/share/font/AlibabaPuHuiTi-3-55-Regular.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
)


def _sync_badge(
    snapshot: PortfolioSnapshot,
    stale_warn_seconds: float,
    idle_poll_seconds: float = 60.0,
) -> tuple[str, bool]:
    """生成链路状态徽标，返回 (文案, 是否告警色)。

    盘中采用 stale_warn_seconds（默认 20s）；收盘/休市轮询周期为 60s，
    放宽阈值至 2.5 倍空闲周期，避免正常收盘状态下频繁误报“陈旧”。
    """
    if snapshot.sync_health == SyncHealthState.OFFLINE:
        return f"断连{int(snapshot.stale_seconds)}s", True

    if snapshot.sync_health == SyncHealthState.DEGRADED:
        return f"降级{int(snapshot.stale_seconds)}s", True

    is_active_session = snapshot.session_state in (
        MarketSessionState.CALL_AUCTION,
        MarketSessionState.TRADING,
    )
    effective_stale_limit = (
        stale_warn_seconds
        if is_active_session
        else max(stale_warn_seconds, idle_poll_seconds * 2.5)
    )
    if snapshot.stale_seconds >= effective_stale_limit and snapshot.active_source:
        return f"陈旧{int(snapshot.stale_seconds)}s", True

    if snapshot.sync_health == SyncHealthState.INIT:
        return "待同步", False

    has_any_tracked = bool(snapshot.positions) or any(group.items for group in snapshot.watchlist_groups)
    if not has_any_tracked:
        return "待录入", False

    return snapshot.active_source or "正常", False


def _format_fixed_two_digit(value: float) -> str:
    """将百分比或温度数值格式化为固定两位宽度（00~99），防止 1 位/2 位跳变引发抖动。"""
    rounded = max(0, int(round(value)))
    if rounded >= 100:
        return str(rounded)
    return f"{rounded:02d}"


def _format_status_hardware_line(telemetry: DeviceTelemetry) -> str:
    """生成状态页固定宽度硬件体检行（分离显示 CPU / MEM / CT / BT / VBAT）。"""
    parts: list[str] = []
    if telemetry.cpu_percent is not None:
        parts.append(f"CPU:{_format_fixed_two_digit(telemetry.cpu_percent)}%")

    if telemetry.mem_used_percent is not None:
        parts.append(f"MEM:{_format_fixed_two_digit(telemetry.mem_used_percent)}%")

    if telemetry.cpu_temp_c is not None:
        parts.append(f"CT:{_format_fixed_two_digit(telemetry.cpu_temp_c)}°")

    if telemetry.battery_temp_c is not None:
        parts.append(f"BT:{_format_fixed_two_digit(telemetry.battery_temp_c)}°")

    if telemetry.battery_voltage_v is not None:
        parts.append(f"VBAT:{telemetry.battery_voltage_v:4.2f}V")

    return " ".join(parts)


def _format_latency_text(metrics: MetricsSnapshot) -> str:
    """格式化行情延迟文案，尚未发起过真实网络请求时返回 '--'。"""
    if metrics.last_quote_latency_ms is None:
        return "--"

    if metrics.avg_quote_latency_ms is None:
        return f"{metrics.last_quote_latency_ms:.0f}ms"

    return f"{metrics.last_quote_latency_ms:.0f}ms (均{metrics.avg_quote_latency_ms:.0f}ms)"


def _position_bar(ratio: Decimal, width: int = 12) -> str:
    """绘制 ASCII 仓位进度条。"""
    clamped = max(Decimal("0"), min(Decimal("1"), ratio))
    filled = int(round(float(clamped) * width))
    return "[" + "#" * filled + "-" * (width - filled) + "]"


def render_tui_frame(
    snapshot: PortfolioSnapshot,
    ui_state: UiState,
    telemetry: DeviceTelemetry,
    metrics: MetricsSnapshot,
    color_scheme: str = "cn",
    stale_warn_seconds: float = 20.0,
    idle_poll_seconds: float = 60.0,
    visible_rows: int = 3,
) -> str:
    """渲染适用于终端调试与小屏预览的 ANSI 文本帧。"""
    theme = get_theme(color_scheme)
    privacy = ui_state.privacy_mode
    session_label = session_display_label(snapshot.session_state)
    sync_label, is_warn = _sync_badge(snapshot, stale_warn_seconds, idle_poll_seconds)
    sync_color = theme.warn_ansi if is_warn else theme.muted_ansi

    time_part = snapshot.generated_at[11:19] if len(snapshot.generated_at) >= 19 else "--:--:--"
    lock_part = " [脱敏]" if privacy else ""
    batt_part = f"电量{telemetry.battery_percent}% " if telemetry.battery_percent is not None else ""
    hw_parts: list[str] = []
    if telemetry.cpu_percent is not None:
        hw_parts.append(f"C{_format_fixed_two_digit(telemetry.cpu_percent)}%")
    if telemetry.mem_used_percent is not None:
        hw_parts.append(f"M{_format_fixed_two_digit(telemetry.mem_used_percent)}%")
    if telemetry.cpu_temp_c is not None:
        hw_parts.append(f"{_format_fixed_two_digit(telemetry.cpu_temp_c)}°")
    if telemetry.battery_voltage_v is not None:
        hw_parts.append(f"{telemetry.battery_voltage_v:4.2f}V")
    hw_part = (" " + " ".join(hw_parts)) if hw_parts else ""

    header = (
        f"{theme.accent_ansi}{ANSI_BOLD}{batt_part}{ANSI_RESET}"
        f"[{session_label}] {sync_color}{sync_label}{ANSI_RESET}{hw_part} "
        f"{time_part}{lock_part}"
    )
    divider = f"{theme.muted_ansi}" + ("-" * 56) + ANSI_RESET

    lines: list[str] = [header, divider]

    if ui_state.active_view == UiView.HOME:
        daily_color = direction_ansi(snapshot.daily_pnl, theme)
        hold_color = direction_ansi(snapshot.total_holding_pnl, theme)
        daily_amt = format_money(snapshot.daily_pnl, signed=True, privacy_mode=privacy)
        daily_pct = format_percent(snapshot.daily_pnl_rate, signed=True)
        total_asset_str = format_money(snapshot.total_asset, privacy_mode=privacy)
        hold_amt = format_money(snapshot.total_holding_pnl, signed=True, compact=True, privacy_mode=privacy)
        hold_pct = format_percent(snapshot.total_holding_pnl_rate, signed=True)
        realized_amt = format_money(snapshot.total_realized_pnl, signed=True, compact=True, privacy_mode=privacy)
        cash_amt = format_money(snapshot.cash_available, compact=True, privacy_mode=privacy)
        pos_pct = format_percent(snapshot.position_ratio, signed=False)
        bar = _position_bar(snapshot.position_ratio)

        lines.append(f"  当日盈亏: {daily_color}{ANSI_BOLD}{daily_amt}  ({daily_pct}){ANSI_RESET}")
        lines.append(f"  总 资 产: {ANSI_BOLD}{total_asset_str}{ANSI_RESET}   可用现金: {cash_amt}")
        lines.append(f"  持仓浮盈: {hold_color}{hold_amt} ({hold_pct}){ANSI_RESET}  已实现: {realized_amt}")
        lines.append(f"  实时仓位: {pos_pct} {theme.accent_ansi}{bar}{ANSI_RESET}  持仓数: {len(snapshot.positions)}")

    elif ui_state.active_view == UiView.POSITIONS:
        ordered = sort_positions(snapshot.positions, ui_state.sort_mode, ui_state.sort_descending)
        sort_tag = sort_mode_label(ui_state.sort_mode, ui_state.sort_descending)
        active_col = sort_column_for_mode(ui_state.sort_mode)
        arrow = "▼" if ui_state.sort_descending else "▲"

        col_chips: list[str] = []
        for col in (SortColumn.MARKET_VALUE, SortColumn.DAILY, SortColumn.HOLDING):
            label = sort_column_label(col, ui_state.sort_mode)
            if col == active_col:
                label = f"{label}{arrow}"
            if ui_state.sort_header_focused and col == ui_state.sort_header_column:
                col_chips.append(f"{theme.accent_ansi}{ANSI_BOLD}[{label}]{ANSI_RESET}")
            elif col == active_col:
                col_chips.append(f"{theme.accent_ansi}{label}{ANSI_RESET}")
            else:
                col_chips.append(f"{theme.muted_ansi}{label}{ANSI_RESET}")

        header_hint = "[表头聚焦: A/D切列 Enter排序 S回列表]" if ui_state.sort_header_focused else "[O表头 I反序 5-9直达]"
        lines.append(
            f"  持仓明细 ({len(ordered)}只)  排序:{theme.accent_ansi}{sort_tag}{ANSI_RESET}  {header_hint}"
        )
        lines.append("  表头: " + "  |  ".join(col_chips))
        lines.append(
            f"  {pad_display('名称', 12)} {pad_display('现价', 8, True)} "
            f"{pad_display('涨跌%', 8, True)} {pad_display('日盈亏', 11, True)} "
            f"{pad_display('浮盈%', 8, True)} {pad_display('仓位', 6, True)}"
        )

        if not ordered:
            lines.append(f"  {theme.muted_ansi}暂无持仓，请通过浏览器打开管理后台录入持仓{ANSI_RESET}")
        else:
            start = ui_state.scroll_offset
            end = min(len(ordered), start + visible_rows)
            for idx in range(start, end):
                pos = ordered[idx]
                is_selected = (not ui_state.sort_header_focused) and (idx == ui_state.selected_index)
                cursor = ">" if is_selected else " "
                chg_color = direction_ansi(pos.change_percent, theme)
                day_color = direction_ansi(pos.daily_pnl, theme)
                chg_str = format_percent(pos.change_percent, signed=True)
                day_str = format_money(pos.daily_pnl, signed=True, compact=True, privacy_mode=privacy)
                hold_pct_str = format_percent(pos.holding_pnl_rate, signed=True)
                weight_str = format_percent(pos.weight_ratio, signed=False)
                lines.append(
                    f"{cursor} {pad_display(pos.name, 12)} "
                    f"{chg_color}{pad_display(f'{pos.last_price:.2f}', 8, True)} "
                    f"{pad_display(chg_str, 8, True)}{ANSI_RESET} "
                    f"{day_color}{pad_display(day_str, 11, True)}{ANSI_RESET} "
                    f"{pad_display(hold_pct_str, 8, True)} {pad_display(weight_str, 6, True)}"
                )

    elif ui_state.active_view == UiView.DETAIL:
        ordered = sort_positions(snapshot.positions, ui_state.sort_mode, ui_state.sort_descending)
        if not ordered:
            lines.append("  暂无持仓记录")
        else:
            index = min(ui_state.selected_index, len(ordered) - 1)
            pos = ordered[index]
            pnl_color = direction_ansi(pos.holding_pnl, theme)
            day_color = direction_ansi(pos.daily_pnl, theme)
            lines.append(
                f"  {ANSI_BOLD}{pos.name}{ANSI_RESET} ({pos.symbol})  [{pos.security_type.value}]  "
                f"现价:{pos.last_price:.3f} ({format_percent(pos.change_percent)})"
            )
            lines.append(
                f"  持仓均价: {pos.avg_cost_price:.4f}   摊薄保本价: {pos.diluted_cost_price:.4f}"
            )
            lines.append(
                f"  持仓浮盈: {pnl_color}{format_money(pos.holding_pnl, True, False, privacy)} "
                f"({format_percent(pos.holding_pnl_rate)}){ANSI_RESET}  "
                f"已实现: {format_money(pos.realized_pnl_cum, True, False, privacy)}"
            )
            qty_str = "****" if privacy else str(pos.quantity)
            lines.append(
                f"  当日盈亏: {day_color}{format_money(pos.daily_pnl, True, False, privacy)} "
                f"({format_percent(pos.daily_pnl_rate)}){ANSI_RESET}  "
                f"股数:{qty_str}  仓位:{format_percent(pos.weight_ratio, False)}"
            )

    elif ui_state.active_view == UiView.WATCHLIST:
        groups = snapshot.watchlist_groups
        if not groups:
            lines.append("  暂无自选分组")
        else:
            group_idx = min(ui_state.watchlist_group_index, len(groups) - 1)
            active_group = groups[group_idx]
            lines.append(
                f"  自选股 [{active_group.name} {group_idx + 1}/{len(groups)}] ({len(active_group.items)}只) [G切组]"
            )
            if not active_group.items:
                lines.append(f"  {theme.muted_ansi}本组暂无自选股，请在 Web 后台手动添加或截图导入{ANSI_RESET}")
            else:
                start = ui_state.watchlist_scroll_offset
                end = min(len(active_group.items), start + visible_rows)
                for idx in range(start, end):
                    item = active_group.items[idx]
                    cursor = ">" if idx == ui_state.watchlist_selected_index else " "
                    row_color = direction_ansi(item.change_percent, theme)
                    held_tag = "[持]" if item.is_held else "    "
                    price_str = _format_stock_price(item.last_price, item.security_type == SecurityType.ETF)
                    lines.append(
                        f"{cursor} {pad_display(item.name, 12)} {held_tag} "
                        f"{pad_display(price_str, 8, True)} "
                        f"{row_color}{pad_display(format_percent(item.change_percent), 8, True)}{ANSI_RESET}"
                    )

    elif ui_state.active_view == UiView.WATCHLIST_DETAIL:
        groups = snapshot.watchlist_groups
        if groups:
            active_group = groups[min(ui_state.watchlist_group_index, len(groups) - 1)]
            if active_group.items:
                item = active_group.items[min(ui_state.watchlist_selected_index, len(active_group.items) - 1)]
                row_color = direction_ansi(item.change_percent, theme)
                lines.append(
                    f"  {ANSI_BOLD}{item.name}{ANSI_RESET} ({item.symbol}) [{active_group.name}] "
                    f"{'已持仓' if item.is_held else '仅自选'}"
                )
                lines.append(
                    f"  现价: {row_color}{_format_stock_price(item.last_price, item.security_type == SecurityType.ETF)} "
                    f"({format_percent(item.change_percent)}){ANSI_RESET}  昨收: {item.prev_close_price:.3f}"
                )
                lines.append(
                    f"  今开: {item.open_price:.3f}  最高: {item.high_price:.3f}  最低: {item.low_price:.3f}"
                )
                if item.note:
                    lines.append(f"  备注: {item.note}")

    else:
        counters = metrics.counters
        latency_str = _format_latency_text(metrics)
        lines.append(
            f"  后台: http://{telemetry.lan_ip}:{telemetry.web_port}  "
            f"源:{snapshot.active_source or '-'}  延迟: {latency_str}  内存: {telemetry.memory_rss_mb:.1f}MB"
        )
        lines.append(
            f"  成功:{counters.get('quote_fetch_ok', 0)}  "
            f"失败:{counters.get('quote_fetch_error', 0)}  切换:{counters.get('quote_source_switch', 0)}  "
            f"背光:{telemetry.backlight_percent}%"
        )
        hw_detail = _format_status_hardware_line(telemetry)
        if hw_detail:
            lines.append(f"  硬件: {hw_detail}")
        if snapshot.last_error:
            lines.append(f"  {theme.warn_ansi}最近告警: {truncate_display(snapshot.last_error, 44)}{ANSI_RESET}")

        total_help = len(STATUS_HELP_ITEMS)
        max_offset = max(0, total_help - STATUS_HELP_VISIBLE_ROWS)
        start = max(0, min(max_offset, ui_state.status_scroll_offset))
        end = min(total_help, start + STATUS_HELP_VISIBLE_ROWS)
        lines.append(
            f"  {theme.accent_ansi}快捷键教程 ({start + 1}-{end}/{total_help}, W/S滚动){ANSI_RESET}"
        )
        for key_label, desc_text in STATUS_HELP_ITEMS[start:end]:
            lines.append(f"  {theme.accent_ansi}{pad_display(key_label, 11)}{ANSI_RESET} {desc_text}")

    lines.append(divider)
    lines.append(
        f"{theme.muted_ansi}[A/D或1-4切页] [W/S选股] [O表头 I反序 5-9排序] [G切组] [H脱敏] [R刷新]{ANSI_RESET}"
    )
    return "\n".join(lines) + "\n"


def _find_first_font(candidates: tuple[str, ...], override_path: str = "") -> str | None:
    """查找首个存在的 TrueType/OpenType 字体路径。"""
    if override_path.strip() and Path(override_path.strip()).exists():
        return override_path.strip()

    for candidate in candidates:
        if Path(candidate).exists():
            return candidate

    return None


@lru_cache(maxsize=4)
def _load_font_set(font_path: str) -> dict[str, object]:
    """加载并缓存中文字体与粗体等宽数字字体集合，避免逐帧重复解析 TrueType 文件。"""
    from PIL import ImageFont

    cjk_file = _find_first_font(_CJK_FONT_CANDIDATES, font_path)
    mono_file = _find_first_font(_MONO_BOLD_FONT_CANDIDATES) or cjk_file
    basic_layout = getattr(getattr(ImageFont, "Layout", None), "BASIC", None)

    def _make(path: str | None, size: int) -> object:
        if path is not None:
            try:
                if basic_layout is not None:
                    return ImageFont.truetype(path, size, layout_engine=basic_layout)
                return ImageFont.truetype(path, size)
            except (OSError, TypeError):
                try:
                    return ImageFont.truetype(path, size)
                except OSError:
                    pass
        return ImageFont.load_default()

    return {
        "cjk_lg": _make(cjk_file, 16),
        "cjk_md": _make(cjk_file, 15),
        "cjk_sm": _make(cjk_file, 13),
        "cjk_xs": _make(cjk_file, 12),
        "num_hero": _make(mono_file, 26),
        "num_hero_compact": _make(mono_file, 21),
        "num_lg": _make(mono_file, 17),
        "num_md": _make(mono_file, 15),
        "num_sm": _make(mono_file, 13),
        "num_xs": _make(mono_file, 12),
    }


def _select_font_for_text(text: str, mono_font: object, cjk_font: object) -> object:
    """纯 ASCII 与温度符号 ° 优先用 JetBrainsMono-Bold，含中文（如 万/亿/密）自动切中文字体防方框乱码。"""
    if all(ord(ch) < 128 or ch == "°" for ch in text):
        return mono_font

    return cjk_font


def _format_card_money(amount: Decimal, signed: bool, privacy: bool) -> str:
    """面向 100px 窄卡片的紧凑金额格式：万/亿级用紧凑单位，千元级去角分防裁切。"""
    if privacy:
        return "****"

    prefix = ""
    if signed:
        if amount > Decimal("0"):
            prefix = "+"
        elif amount < Decimal("0"):
            prefix = "-"
    elif amount < Decimal("0"):
        prefix = "-"

    abs_val = abs(amount)
    if abs_val >= Decimal("100000000"):
        return f"{prefix}{abs_val / Decimal('100000000'):.2f}亿"

    if abs_val >= Decimal("10000"):
        return f"{prefix}{abs_val / Decimal('10000'):.2f}万"

    if abs_val >= Decimal("1000"):
        return f"{prefix}{abs_val:,.0f}"

    return f"{prefix}{abs_val:,.2f}"


def _format_stock_price(price: Decimal, is_etf: bool) -> str:
    """按 A 股惯例格式化现价：场内 ETF 显示 3 位小数，股票显示 2 位小数。"""
    if is_etf:
        return f"{price:.3f}"

    return f"{price:.2f}"


@lru_cache(maxsize=512)
def _measure_text_cached(font: object, text: str) -> int:
    """缓存文本渲染像素宽度，避免高频翻页/选股时重复触发 FreeType 度量。"""
    if not text:
        return 0

    getbbox = getattr(font, "getbbox", None)
    if callable(getbbox):
        bbox = getbbox(text)
        return int(bbox[2] - bbox[0])

    return len(text) * 8


@lru_cache(maxsize=512)
def _rasterize_text_cached(font: object, text: str) -> tuple[object | None, int, int]:
    """缓存单行文本的 L 通道光栅化掩码及基线偏移（有界 512 项，约 350KB 上限）。"""
    if not text:
        return None, 0, 0

    getmask2 = getattr(font, "getmask2", None)
    if not callable(getmask2):
        return None, 0, 0

    from PIL import Image

    core_mask, offset = getmask2(text)
    width_px, height_px = core_mask.size
    if width_px <= 0 or height_px <= 0:
        return None, int(offset[0]), int(offset[1])

    mask_image = Image.frombytes("L", (width_px, height_px), bytes(core_mask))
    return mask_image, int(offset[0]), int(offset[1])


def _measure_width(draw: object, text: str, font: object) -> int:
    """精确测量文本渲染像素宽度（优先走缓存），确保右对齐与防溢出准确。"""
    if getattr(font, "getbbox", None) is not None:
        return _measure_text_cached(font, text)

    bbox = draw.textbbox((0, 0), text, font=font)  # type: ignore[attr-defined]
    return int(bbox[2] - bbox[0])


def _draw_text(
    draw: object,
    xy: tuple[int, int],
    text: str,
    fill: tuple[int, int, int],
    font: object,
) -> None:
    """优先使用缓存光栅掩码高速贴图绘制单行文本，缺失能力时回退标准 draw.text。"""
    if not text:
        return

    mask_image, offset_x, offset_y = _rasterize_text_cached(font, text)
    if mask_image is not None:
        draw.bitmap((xy[0] + offset_x, xy[1] + offset_y), mask_image, fill=fill)  # type: ignore[attr-defined]
        return

    draw.text(xy, text, fill=fill, font=font)  # type: ignore[attr-defined]


def _draw_right_aligned(
    draw: object,
    right_x: int,
    top_y: int,
    text: str,
    fill: tuple[int, int, int],
    font: object,
) -> None:
    """按精确像素宽度右对齐绘制文本。"""
    text_w = _measure_width(draw, text, font)
    _draw_text(draw, (max(0, right_x - text_w), top_y), text, fill=fill, font=font)


def _draw_battery_icon(
    draw: object,
    left_x: int,
    top_y: int,
    percent: int,
    theme: ThemePalette,
) -> None:
    """在顶栏左侧绘制清晰的像素电池图标。"""
    body_w = 18
    body_h = 10
    draw.rectangle(  # type: ignore[attr-defined]
        (left_x, top_y, left_x + body_w, top_y + body_h),
        outline=theme.muted_rgb,
        width=1,
    )
    draw.rectangle(  # type: ignore[attr-defined]
        (left_x + body_w + 1, top_y + 3, left_x + body_w + 3, top_y + body_h - 3),
        fill=theme.muted_rgb,
    )
    fill_w = max(1, int(round((body_w - 4) * max(0, min(100, percent)) / 100.0)))
    fill_color = theme.warn_rgb if percent <= 20 else theme.down_rgb
    draw.rectangle(  # type: ignore[attr-defined]
        (left_x + 2, top_y + 2, left_x + 2 + fill_w, top_y + body_h - 2),
        fill=fill_color,
    )


def _draw_sort_arrow(
    draw: object,
    left_x: int,
    center_y: int,
    descending: bool,
    fill: tuple[int, int, int],
) -> None:
    """用矢量多边形绘制 7×4 像素排序方向三角，避免依赖字体中 ▲/▼ 字形。"""
    if descending:
        points = (
            (left_x, center_y - 2),
            (left_x + 6, center_y - 2),
            (left_x + 3, center_y + 2),
        )
    else:
        points = (
            (left_x, center_y + 2),
            (left_x + 6, center_y + 2),
            (left_x + 3, center_y - 2),
        )

    draw.polygon(points, fill=fill)  # type: ignore[attr-defined]


def _draw_sort_header_chip(
    draw: object,
    anchor_x: int,
    align_right: bool,
    label: str,
    is_active: bool,
    is_focused: bool,
    descending: bool,
    font: object,
    theme: ThemePalette,
) -> None:
    """绘制持仓页可聚焦排序表头标签，支持激活高亮、方向三角与聚焦选择框。"""
    pad_x = 4
    arrow_gap = 3
    arrow_width = 7
    text_width = _measure_width(draw, label, font)
    content_width = text_width + (arrow_gap + arrow_width if is_active else 0)

    if align_right:
        box_right = anchor_x
        box_left = max(0, box_right - content_width - pad_x * 2)
    else:
        box_left = anchor_x
        box_right = box_left + content_width + pad_x * 2

    if is_focused:
        draw.rounded_rectangle(  # type: ignore[attr-defined]
            (box_left, 25, box_right, 43),
            radius=3,
            fill=theme.border_rgb,
            outline=theme.accent_rgb,
        )

    text_color = theme.accent_rgb if (is_active or is_focused) else theme.muted_rgb
    text_x = box_left + pad_x
    _draw_text(draw, (text_x, 27), label, fill=text_color, font=font)

    if is_active:
        _draw_sort_arrow(
            draw=draw,
            left_x=text_x + text_width + arrow_gap,
            center_y=34,
            descending=descending,
            fill=text_color,
        )


def render_rgb_frame(
    snapshot: PortfolioSnapshot,
    ui_state: UiState,
    telemetry: DeviceTelemetry,
    metrics: MetricsSnapshot,
    width: int = 320,
    height: int = 170,
    color_scheme: str = "cn",
    stale_warn_seconds: float = 20.0,
    idle_poll_seconds: float = 60.0,
    font_path: str = "",
    visible_rows: int = 3,
) -> bytes | None:
    """使用可选 Pillow 将当前视图渲染为 320×170 RGB888 字节帧（供 /dev/fb0 显示）。

    若当前环境未安装 Pillow，安全返回 None，由调用方自动走 TUI 回退路径。
    """
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None

    theme: ThemePalette = get_theme(color_scheme)
    image = Image.new("RGB", (width, height), theme.bg_rgb)
    draw = ImageDraw.Draw(image)
    fonts = _load_font_set(font_path)
    privacy = ui_state.privacy_mode

    # 顶栏（24px，方案 A）：左段电量+时段（仅告警/未就绪时显示同步徽标），中段动态排布系统遥测，右段精确右对齐时间
    draw.rectangle((0, 0, width - 1, 23), fill=theme.card_rgb)
    draw.line((0, 23, width - 1, 23), fill=theme.border_rgb, width=1)

    cursor_x = 6
    if telemetry.battery_percent is not None:
        _draw_battery_icon(draw, cursor_x, 7, telemetry.battery_percent, theme)
        cursor_x += 23
        batt_str = f"{telemetry.battery_percent}%"
        _draw_text(draw, (cursor_x, 4), batt_str, fill=theme.text_rgb, font=fonts["num_sm"])
        cursor_x = max(66, cursor_x + _measure_width(draw, batt_str, fonts["num_sm"]) + 6)

    session_label = session_display_label(snapshot.session_state)
    _draw_text(draw, (cursor_x, 4), session_label, fill=theme.accent_rgb, font=fonts["cjk_xs"])
    cursor_x += _measure_width(draw, session_label, fonts["cjk_xs"]) + 6

    sync_label, is_warn = _sync_badge(snapshot, stale_warn_seconds, idle_poll_seconds)
    show_sync_in_topbar = is_warn or sync_label in ("待同步", "待录入")
    if show_sync_in_topbar:
        _draw_text(
            draw,
            (cursor_x, 4),
            sync_label,
            fill=theme.warn_rgb if is_warn else theme.muted_rgb,
            font=fonts["cjk_xs"],
        )
        cursor_x += _measure_width(draw, sync_label, fonts["cjk_xs"]) + 6
    else:
        # 正常态将中段硬件遥测锚定在固定 X 起点，避免“午休/交易中”或电量位数变化引起抖动
        cursor_x = max(cursor_x, 108)

    time_part = snapshot.generated_at[11:16] if len(snapshot.generated_at) >= 16 else "--:--"
    right_label = f"密 {time_part}" if privacy else time_part
    right_font = _select_font_for_text(right_label, fonts["num_sm"], fonts["cjk_xs"])
    right_text_width = _measure_width(draw, right_label, right_font)
    right_edge_limit = width - 6 - right_text_width - 6
    _draw_right_aligned(draw, width - 6, 4, right_label, theme.text_rgb, right_font)

    # 顶栏中段：统一使用 JetBrainsMono-Bold 固定宽度展示 CPU / 内存 / CPU温度 / 电压，绝不抖动或重叠
    topbar_tokens: list[tuple[str, tuple[int, int, int]]] = []
    if telemetry.cpu_percent is not None:
        cpu_color = theme.warn_rgb if telemetry.cpu_percent >= 85.0 else theme.muted_rgb
        topbar_tokens.append((f"C{_format_fixed_two_digit(telemetry.cpu_percent)}%", cpu_color))
    if telemetry.mem_used_percent is not None:
        mem_color = theme.warn_rgb if telemetry.mem_used_percent >= 88.0 else theme.muted_rgb
        topbar_tokens.append((f"M{_format_fixed_two_digit(telemetry.mem_used_percent)}%", mem_color))
    if telemetry.cpu_temp_c is not None:
        temp_color = theme.warn_rgb if telemetry.cpu_temp_c >= 70.0 else theme.muted_rgb
        topbar_tokens.append((f"{_format_fixed_two_digit(telemetry.cpu_temp_c)}°", temp_color))
    if telemetry.battery_voltage_v is not None:
        volt_color = theme.warn_rgb if telemetry.battery_voltage_v <= 3.50 else theme.muted_rgb
        topbar_tokens.append((f"{telemetry.battery_voltage_v:4.2f}V", volt_color))

    for token_text, token_color in topbar_tokens:
        token_font = _select_font_for_text(token_text, fonts["num_xs"], fonts["cjk_xs"])
        token_width = _measure_width(draw, token_text, token_font)
        if cursor_x + token_width > right_edge_limit:
            break
        _draw_text(draw, (cursor_x, 5), token_text, fill=token_color, font=token_font)
        cursor_x += token_width + 6

    if ui_state.active_view == UiView.HOME:
        daily_color = direction_rgb(snapshot.daily_pnl, theme)
        hold_color = direction_rgb(snapshot.total_holding_pnl, theme)
        daily_amt = format_money(snapshot.daily_pnl, signed=True, privacy_mode=privacy)
        daily_pct = format_percent(snapshot.daily_pnl_rate, signed=True)
        asset_str = format_money(snapshot.total_asset, privacy_mode=privacy)

        _draw_text(draw, (8, 28), "当日盈亏", fill=theme.muted_rgb, font=fonts["cjk_xs"])

        hero_font = fonts["num_hero"]
        pct_width = _measure_width(draw, daily_pct, fonts["num_lg"])
        if _measure_width(draw, daily_amt, hero_font) + pct_width + 24 > width:
            hero_font = fonts["num_hero_compact"]

        _draw_text(draw, (8, 43), daily_amt, fill=daily_color, font=hero_font)
        _draw_right_aligned(draw, width - 8, 49, daily_pct, daily_color, fonts["num_lg"])

        _draw_text(draw, (8, 77), "总资产", fill=theme.muted_rgb, font=fonts["cjk_sm"])
        _draw_text(draw, (58, 76), asset_str, fill=theme.text_rgb, font=fonts["num_lg"])
        ratio_tag = f"仓 {format_percent(snapshot.position_ratio, False)}"
        ratio_font = _select_font_for_text(ratio_tag, fonts["num_sm"], fonts["cjk_sm"])
        _draw_right_aligned(draw, width - 8, 78, ratio_tag, theme.accent_rgb, ratio_font)

        # 底栏三列卡片（y=102..164，宽 100px，字号清晰且中英文自动选字防乱码）
        card_top = 102
        card_bottom = height - 5
        col_width = (width - 20) // 3
        cum_color = direction_rgb(snapshot.total_cum_pnl, theme)
        realized_short = _format_card_money(snapshot.total_realized_pnl, signed=True, privacy=privacy)
        cards = [
            (
                "持仓浮盈",
                _format_card_money(snapshot.total_holding_pnl, signed=True, privacy=privacy),
                format_percent(snapshot.total_holding_pnl_rate, True),
                hold_color,
            ),
            (
                "累计总盈亏",
                _format_card_money(snapshot.total_cum_pnl, signed=True, privacy=privacy),
                format_percent(snapshot.total_cum_pnl_rate, True),
                cum_color,
            ),
            (
                "可用资金",
                _format_card_money(snapshot.cash_available, signed=False, privacy=privacy),
                f"落袋 {realized_short}",
                theme.text_rgb,
            ),
        ]
        for idx, (label, val_main, val_sub, val_color) in enumerate(cards):
            left = 5 + idx * (col_width + 5)
            right = left + col_width
            draw.rounded_rectangle(
                (left, card_top, right, card_bottom),
                radius=5,
                fill=theme.card_rgb,
                outline=theme.border_rgb,
            )
            _draw_text(draw, (left + 6, card_top + 4), label, fill=theme.muted_rgb, font=fonts["cjk_xs"])
            main_font = _select_font_for_text(val_main, fonts["num_md"], fonts["cjk_md"])
            if _measure_width(draw, val_main, main_font) > col_width - 10:
                main_font = _select_font_for_text(val_main, fonts["num_sm"], fonts["cjk_sm"])
            _draw_text(draw, (left + 6, card_top + 22), val_main, fill=val_color, font=main_font)
            sub_font = _select_font_for_text(val_sub, fonts["num_sm"], fonts["cjk_xs"])
            _draw_text(
                draw,
                (left + 6, card_top + 42),
                truncate_display(val_sub, 14),
                fill=theme.muted_rgb,
                font=sub_font,
            )

    elif ui_state.active_view == UiView.POSITIONS:
        ordered = sort_positions(snapshot.positions, ui_state.sort_mode, ui_state.sort_descending)
        active_col = sort_column_for_mode(ui_state.sort_mode)

        count_text = f"持仓({len(ordered)})"
        _draw_text(draw, (6, 27), count_text, fill=theme.muted_rgb, font=fonts["cjk_xs"])
        left_chip_x = 6 + _measure_width(draw, count_text, fonts["cjk_xs"]) + 4

        header_specs = (
            (SortColumn.MARKET_VALUE, left_chip_x, False),
            (SortColumn.DAILY, 214, True),
            (SortColumn.HOLDING, width - 6, True),
        )
        for col, anchor_x, align_right in header_specs:
            _draw_sort_header_chip(
                draw=draw,
                anchor_x=anchor_x,
                align_right=align_right,
                label=sort_column_label(col, ui_state.sort_mode),
                is_active=(col == active_col),
                is_focused=(ui_state.sort_header_focused and col == ui_state.sort_header_column),
                descending=ui_state.sort_descending,
                font=fonts["cjk_xs"],
                theme=theme,
            )

        if not ordered:
            _draw_text(draw, (24, 78), "暂无持仓，请通过浏览器后台录入", fill=theme.muted_rgb, font=fonts["cjk_md"])
            url_hint = f"http://{telemetry.lan_ip}:{telemetry.web_port}"
            _draw_text(draw, (24, 104), url_hint, fill=theme.accent_rgb, font=fonts["num_sm"])
        else:
            start = ui_state.scroll_offset
            end = min(len(ordered), start + visible_rows)
            for row_idx, idx in enumerate(range(start, end)):
                pos = ordered[idx]
                row_top = 46 + row_idx * 40
                is_selected = (not ui_state.sort_header_focused) and (idx == ui_state.selected_index)
                fill_bg = theme.border_rgb if is_selected else theme.card_rgb
                draw.rounded_rectangle(
                    (5, row_top, width - 6, row_top + 36),
                    radius=4,
                    fill=fill_bg,
                    outline=theme.accent_rgb if is_selected else theme.border_rgb,
                )

                # 左列：证券简称 + 常驻仓位占比（市值排序时高亮） + 现价与涨跌幅（按涨跌红绿着色）
                name_text = truncate_display(pos.name, 9)
                price_text = _format_stock_price(pos.last_price, pos.security_type == SecurityType.ETF)
                chg_color = direction_rgb(pos.change_percent, theme)
                chg_text = format_percent(pos.change_percent, True)
                weight_color = theme.accent_rgb if ui_state.sort_mode == SortMode.MARKET_VALUE else theme.muted_rgb
                _draw_text(draw, (9, row_top + 2), name_text, fill=theme.text_rgb, font=fonts["cjk_sm"])
                weight_x = 9 + _measure_width(draw, name_text, fonts["cjk_sm"]) + 5
                _draw_text(
                    draw,
                    (weight_x, row_top + 3),
                    format_percent(pos.weight_ratio, False),
                    fill=weight_color,
                    font=fonts["num_xs"],
                )
                _draw_text(draw, (9, row_top + 19), price_text, fill=chg_color, font=fonts["num_xs"])
                chg_x = 9 + _measure_width(draw, price_text, fonts["num_xs"]) + 5
                _draw_text(draw, (chg_x, row_top + 19), chg_text, fill=chg_color, font=fonts["num_xs"])

                # 中列：今日盈亏额 + 今日盈亏率
                day_color = direction_rgb(pos.daily_pnl, theme)
                day_amt_text = _format_card_money(pos.daily_pnl, signed=True, privacy=privacy)
                day_amt_font = _select_font_for_text(day_amt_text, fonts["num_sm"], fonts["cjk_sm"])
                _draw_right_aligned(draw, 210, row_top + 3, day_amt_text, day_color, day_amt_font)
                _draw_right_aligned(
                    draw,
                    210,
                    row_top + 19,
                    format_percent(pos.daily_pnl_rate, True),
                    day_color,
                    fonts["num_xs"],
                )

                # 右列：持仓盈亏额 + 持仓盈亏率（移动加权平均成本口径）
                hold_color = direction_rgb(pos.holding_pnl, theme)
                hold_amt_text = _format_card_money(pos.holding_pnl, signed=True, privacy=privacy)
                hold_amt_font = _select_font_for_text(hold_amt_text, fonts["num_sm"], fonts["cjk_sm"])
                _draw_right_aligned(draw, width - 10, row_top + 3, hold_amt_text, hold_color, hold_amt_font)
                _draw_right_aligned(
                    draw,
                    width - 10,
                    row_top + 19,
                    format_percent(pos.holding_pnl_rate, True),
                    hold_color,
                    fonts["num_xs"],
                )

    elif ui_state.active_view == UiView.DETAIL:
        ordered = sort_positions(snapshot.positions, ui_state.sort_mode, ui_state.sort_descending)
        if not ordered:
            _draw_text(draw, (24, 78), "暂无持仓记录", fill=theme.muted_rgb, font=fonts["cjk_md"])
        else:
            pos = ordered[min(ui_state.selected_index, len(ordered) - 1)]
            pnl_color = direction_rgb(pos.holding_pnl, theme)
            day_color = direction_rgb(pos.daily_pnl, theme)
            price_text = _format_stock_price(pos.last_price, pos.security_type == SecurityType.ETF)

            _draw_text(draw, (8, 28), truncate_display(pos.name, 10), fill=theme.text_rgb, font=fonts["cjk_lg"])
            price_line = f"{price_text} {format_percent(pos.change_percent)}"
            _draw_right_aligned(draw, width - 8, 30, price_line, day_color, fonts["num_md"])

            cards_2x2 = [
                (
                    8,
                    54,
                    "持仓均价 / 摊薄保本",
                    f"{pos.avg_cost_price:.3f}",
                    f"保本 {pos.diluted_cost_price:.3f}",
                    theme.text_rgb,
                ),
                (
                    164,
                    54,
                    "持仓浮盈",
                    _format_card_money(pos.holding_pnl, signed=True, privacy=privacy),
                    format_percent(pos.holding_pnl_rate, True),
                    pnl_color,
                ),
                (
                    8,
                    112,
                    "当日盈亏",
                    _format_card_money(pos.daily_pnl, signed=True, privacy=privacy),
                    format_percent(pos.daily_pnl_rate, True),
                    day_color,
                ),
                (
                    164,
                    112,
                    "已实现 / 仓位",
                    _format_card_money(pos.realized_pnl_cum, signed=True, privacy=privacy),
                    f"{'****' if privacy else pos.quantity}股 · {format_percent(pos.weight_ratio, False)}",
                    theme.accent_rgb,
                ),
            ]
            for left_x, top_y, label, main_val, sub_val, val_color in cards_2x2:
                draw.rounded_rectangle(
                    (left_x, top_y, left_x + 148, top_y + 52),
                    radius=5,
                    fill=theme.card_rgb,
                    outline=theme.border_rgb,
                )
                _draw_text(draw, (left_x + 6, top_y + 3), label, fill=theme.muted_rgb, font=fonts["cjk_xs"])
                val_font = _select_font_for_text(main_val, fonts["num_md"], fonts["cjk_md"])
                _draw_text(draw, (left_x + 6, top_y + 19), main_val, fill=val_color, font=val_font)
                sub_font = _select_font_for_text(sub_val, fonts["num_sm"], fonts["cjk_xs"])
                _draw_text(draw, (left_x + 6, top_y + 36), sub_val, fill=theme.muted_rgb, font=sub_font)

    elif ui_state.active_view == UiView.WATCHLIST:
        groups = snapshot.watchlist_groups
        if not groups:
            _draw_text(draw, (24, 78), "暂无自选分组，请在 Web 后台添加", fill=theme.muted_rgb, font=fonts["cjk_md"])
        else:
            group_idx = min(ui_state.watchlist_group_index, len(groups) - 1)
            active_group = groups[group_idx]
            header_title = f"自选·{truncate_display(active_group.name, 12)} ({group_idx + 1}/{len(groups)})"
            _draw_text(draw, (8, 27), header_title, fill=theme.accent_rgb, font=fonts["cjk_xs"])
            _draw_right_aligned(draw, width - 8, 27, "G切组", theme.muted_rgb, fonts["cjk_xs"])

            if not active_group.items:
                _draw_text(draw, (20, 78), "本组暂无自选股，请在后台录入/识图", fill=theme.muted_rgb, font=fonts["cjk_sm"])
                url_hint = f"http://{telemetry.lan_ip}:{telemetry.web_port}"
                _draw_text(draw, (20, 104), url_hint, fill=theme.accent_rgb, font=fonts["num_sm"])
            else:
                start = ui_state.watchlist_scroll_offset
                end = min(len(active_group.items), start + visible_rows)
                for row_idx, idx in enumerate(range(start, end)):
                    item = active_group.items[idx]
                    row_top = 46 + row_idx * 40
                    is_selected = idx == ui_state.watchlist_selected_index
                    fill_bg = theme.border_rgb if is_selected else theme.card_rgb
                    draw.rounded_rectangle(
                        (5, row_top, width - 6, row_top + 36),
                        radius=4,
                        fill=fill_bg,
                        outline=theme.accent_rgb if is_selected else theme.border_rgb,
                    )
                    row_color = direction_rgb(item.change_percent, theme)
                    price_text = _format_stock_price(item.last_price, item.security_type == SecurityType.ETF)
                    name_text = truncate_display(item.name, 10)
                    _draw_text(draw, (10, row_top + 2), name_text, fill=theme.text_rgb, font=fonts["cjk_md"])
                    sub_code = f"{item.symbol[2:]} {'持' if item.is_held else ''}".strip()
                    sub_font = _select_font_for_text(sub_code, fonts["num_sm"], fonts["cjk_xs"])
                    sub_color = theme.accent_rgb if item.is_held else theme.muted_rgb
                    _draw_text(draw, (10, row_top + 20), sub_code, fill=sub_color, font=sub_font)
                    _draw_right_aligned(draw, 212, row_top + 9, price_text, theme.text_rgb, fonts["num_md"])
                    _draw_right_aligned(
                        draw,
                        width - 12,
                        row_top + 9,
                        format_percent(item.change_percent, True),
                        row_color,
                        fonts["num_md"],
                    )

    elif ui_state.active_view == UiView.WATCHLIST_DETAIL:
        groups = snapshot.watchlist_groups
        if groups:
            active_group = groups[min(ui_state.watchlist_group_index, len(groups) - 1)]
            if active_group.items:
                item = active_group.items[min(ui_state.watchlist_selected_index, len(active_group.items) - 1)]
                row_color = direction_rgb(item.change_percent, theme)
                is_etf = item.security_type == SecurityType.ETF
                _draw_text(draw, (8, 28), truncate_display(item.name, 10), fill=theme.text_rgb, font=fonts["cjk_lg"])
                tag_str = truncate_display(
                    f"{active_group.name} · {'已持仓' if item.is_held else '仅自选'}",
                    16,
                )
                _draw_right_aligned(draw, width - 8, 30, tag_str, theme.accent_rgb, fonts["cjk_xs"])

                last_str = _format_stock_price(item.last_price, is_etf)
                prev_str = _format_stock_price(item.prev_close_price, is_etf)
                open_str = f"开 {_format_stock_price(item.open_price, is_etf)}"
                high_str = _format_stock_price(item.high_price, is_etf)
                low_str = f"低 {_format_stock_price(item.low_price, is_etf)}"
                note_str = truncate_display(item.note or item.security_type.value, 14)

                cards_2x2 = [
                    (8, 54, "最新价 / 涨跌幅", last_str, format_percent(item.change_percent, True), row_color),
                    (164, 54, "昨收 / 今开", prev_str, open_str, theme.text_rgb),
                    (8, 112, "最高 / 最低", high_str, low_str, theme.text_rgb),
                    (164, 112, "代码 / 备注", item.symbol, note_str, theme.muted_rgb),
                ]
                for left_x, top_y, label, main_val, sub_val, val_color in cards_2x2:
                    draw.rounded_rectangle(
                        (left_x, top_y, left_x + 148, top_y + 52),
                        radius=5,
                        fill=theme.card_rgb,
                        outline=theme.border_rgb,
                    )
                    _draw_text(draw, (left_x + 6, top_y + 3), label, fill=theme.muted_rgb, font=fonts["cjk_xs"])
                    val_font = _select_font_for_text(main_val, fonts["num_md"], fonts["cjk_md"])
                    _draw_text(draw, (left_x + 6, top_y + 19), main_val, fill=val_color, font=val_font)
                    sub_font = _select_font_for_text(sub_val, fonts["num_sm"], fonts["cjk_xs"])
                    _draw_text(draw, (left_x + 6, top_y + 36), sub_val, fill=theme.muted_rgb, font=sub_font)
    else:
        counters = metrics.counters
        url_line = f"http://{telemetry.lan_ip}:{telemetry.web_port}"
        _draw_text(draw, (6, 26), "后台", fill=theme.muted_rgb, font=fonts["cjk_xs"])
        url_x = 6 + _measure_width(draw, "后台", fonts["cjk_xs"]) + 5
        _draw_text(draw, (url_x, 27), url_line, fill=theme.accent_rgb, font=fonts["num_xs"])
        _draw_right_aligned(
            draw,
            width - 6,
            26,
            f"亮{telemetry.backlight_percent}%",
            theme.muted_rgb,
            fonts["cjk_xs"],
        )

        if snapshot.last_error:
            err_line = f"告警:{truncate_display(snapshot.last_error, 34)}"
            _draw_text(draw, (6, 41), err_line, fill=theme.warn_rgb, font=fonts["cjk_xs"])
        else:
            short_latency = "--" if metrics.last_quote_latency_ms is None else f"{metrics.last_quote_latency_ms:.0f}ms"
            stat_line = (
                f"源:{snapshot.active_source or '-'}  成{counters.get('quote_fetch_ok', 0)}"
                f"/错{counters.get('quote_fetch_error', 0)}  延:{short_latency}  "
                f"进程{telemetry.memory_rss_mb:.0f}M"
            )
            _draw_text(draw, (6, 41), stat_line, fill=theme.text_rgb, font=fonts["cjk_xs"])

        hw_line = _format_status_hardware_line(telemetry) or f"RSS:{telemetry.memory_rss_mb:.0f}MB"
        hw_font = _select_font_for_text(hw_line, fonts["num_xs"], fonts["cjk_xs"])
        _draw_text(draw, (6, 57), hw_line, fill=theme.muted_rgb, font=hw_font)

        total_help = len(STATUS_HELP_ITEMS)
        max_offset = max(0, total_help - STATUS_HELP_VISIBLE_ROWS)
        start = max(0, min(max_offset, ui_state.status_scroll_offset))
        end = min(total_help, start + STATUS_HELP_VISIBLE_ROWS)

        _draw_text(draw, (6, 71), "快捷键教程", fill=theme.accent_rgb, font=fonts["cjk_xs"])
        scroll_hint = f"W/S滚动 {start + 1}-{end}/{total_help}"
        _draw_right_aligned(draw, width - 6, 71, scroll_hint, theme.muted_rgb, fonts["cjk_xs"])

        card_right = width - 11
        draw.rounded_rectangle(
            (5, 86, card_right, height - 4),
            radius=4,
            fill=theme.card_rgb,
            outline=theme.border_rgb,
        )

        for row_idx, (key_label, desc_text) in enumerate(STATUS_HELP_ITEMS[start:end]):
            row_y = 89 + row_idx * 18
            _draw_text(draw, (10, row_y), key_label, fill=theme.accent_rgb, font=fonts["cjk_xs"])
            _draw_text(draw, (84, row_y), desc_text, fill=theme.text_rgb, font=fonts["cjk_xs"])

        track_top = 88
        track_bottom = height - 6
        track_height = track_bottom - track_top
        draw.rectangle((width - 7, track_top, width - 5, track_bottom), fill=theme.border_rgb)
        if total_help > 0:
            thumb_height = max(12, int(round(track_height * min(total_help, STATUS_HELP_VISIBLE_ROWS) / total_help)))
            thumb_offset = (
                int(round((track_height - thumb_height) * start / max_offset))
                if max_offset > 0
                else 0
            )
            thumb_top = track_top + thumb_offset
            draw.rectangle(
                (width - 7, thumb_top, width - 5, min(track_bottom, thumb_top + thumb_height)),
                fill=theme.accent_rgb,
            )

    return image.tobytes()
