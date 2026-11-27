"""CardputerZero 纯展示渲染器（TUI 文本帧 + 可选 Pillow 320×170 RGB 帧）。

职责：消费只读 PortfolioSnapshot、UiState、DeviceTelemetry 与 MetricsSnapshot，生成渲染帧。
边界：遵循附录 B.2，绝不在渲染函数中发起网络请求、磁盘读写或修改业务状态。
"""

from decimal import Decimal
from pathlib import Path

from carputer_stock.domain.market_hours import session_display_label
from carputer_stock.domain.models import PortfolioSnapshot, SyncHealthState
from carputer_stock.infra.observability import MetricsSnapshot
from carputer_stock.platform.hardware import DeviceTelemetry
from carputer_stock.ui.controller import UiState, UiView, sort_mode_label, sort_positions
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
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
)


def _sync_badge(snapshot: PortfolioSnapshot, stale_warn_seconds: float) -> tuple[str, bool]:
    """生成链路状态与陈旧时间提示徽标，返回 (文案, 是否告警色)。"""
    if snapshot.sync_health == SyncHealthState.OFFLINE:
        return f"断连 {int(snapshot.stale_seconds)}s", True

    if snapshot.sync_health == SyncHealthState.DEGRADED:
        return f"降级 {int(snapshot.stale_seconds)}s", True

    if snapshot.stale_seconds >= stale_warn_seconds and snapshot.active_source:
        return f"陈旧 {int(snapshot.stale_seconds)}s", True

    if snapshot.sync_health == SyncHealthState.INIT:
        return "初始化", False

    return f"正常({snapshot.active_source})", False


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
    visible_rows: int = 4,
) -> str:
    """渲染适用于终端调试与小屏预览的 ANSI 文本帧。"""
    theme = get_theme(color_scheme)
    privacy = ui_state.privacy_mode
    session_label = session_display_label(snapshot.session_state)
    sync_label, is_warn = _sync_badge(snapshot, stale_warn_seconds)
    sync_color = theme.warn_ansi if is_warn else theme.muted_ansi

    time_part = snapshot.generated_at[11:19] if len(snapshot.generated_at) >= 19 else "--:--:--"
    lock_part = " [脱敏]" if privacy else ""
    batt_part = f" 电量:{telemetry.battery_percent}%" if telemetry.battery_percent is not None else ""

    header = (
        f"{theme.accent_ansi}{ANSI_BOLD}carputerStock{ANSI_RESET} "
        f"[{session_label}] {sync_color}{sync_label}{ANSI_RESET} "
        f"{time_part}{lock_part}{batt_part}"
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
        ordered = sort_positions(snapshot.positions, ui_state.sort_mode)
        sort_tag = sort_mode_label(ui_state.sort_mode)
        lines.append(
            f"  持仓明细 ({len(ordered)}只)  排序:{theme.accent_ansi}{sort_tag}{ANSI_RESET}  [Enter详情 S切换排序]"
        )
        lines.append(
            f"  {pad_display('名称', 12)} {pad_display('现价', 8, True)} "
            f"{pad_display('涨跌%', 8, True)} {pad_display('日盈亏', 11, True)} {pad_display('浮盈%', 8, True)}"
        )

        if not ordered:
            lines.append(f"  {theme.muted_ansi}暂无持仓，请通过浏览器打开管理后台录入持仓{ANSI_RESET}")
        else:
            start = ui_state.scroll_offset
            end = min(len(ordered), start + visible_rows)
            for idx in range(start, end):
                pos = ordered[idx]
                cursor = ">" if idx == ui_state.selected_index else " "
                row_color = direction_ansi(pos.daily_pnl, theme)
                chg_str = format_percent(pos.change_percent, signed=True)
                day_str = format_money(pos.daily_pnl, signed=True, compact=True, privacy_mode=privacy)
                hold_pct_str = format_percent(pos.holding_pnl_rate, signed=True)
                lines.append(
                    f"{cursor} {pad_display(pos.name, 12)} {pad_display(f'{pos.last_price:.2f}', 8, True)} "
                    f"{row_color}{pad_display(chg_str, 8, True)} {pad_display(day_str, 11, True)}{ANSI_RESET} "
                    f"{pad_display(hold_pct_str, 8, True)}"
                )

    elif ui_state.active_view == UiView.DETAIL:
        ordered = sort_positions(snapshot.positions, ui_state.sort_mode)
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
            lines.append(
                f"  当日盈亏: {day_color}{format_money(pos.daily_pnl, True, False, privacy)} "
                f"({format_percent(pos.daily_pnl_rate)}){ANSI_RESET}  "
                f"股数:{pos.quantity}  仓位:{format_percent(pos.weight_ratio, False)}"
            )

    else:
        counters = metrics.counters
        lines.append(f"  局域网管理后台: http://{telemetry.lan_ip}:{telemetry.web_port}")
        lines.append(
            f"  行情源: {snapshot.active_source or '-'}  成功:{counters.get('quote_fetch_ok', 0)}  "
            f"失败:{counters.get('quote_fetch_error', 0)}  切换:{counters.get('quote_source_switch', 0)}"
        )
        lines.append(
            f"  延迟: {metrics.last_quote_latency_ms:.1f}ms (均值 {metrics.avg_quote_latency_ms:.1f}ms)  "
            f"内存: {telemetry.memory_rss_mb:.1f}MB  背光: {telemetry.backlight_percent}%"
        )
        if snapshot.last_error:
            lines.append(f"  {theme.warn_ansi}最近告警: {truncate_display(snapshot.last_error, 44)}{ANSI_RESET}")
        else:
            lines.append(f"  {theme.muted_ansi}最近告警: 无{ANSI_RESET}")

    lines.append(divider)
    lines.append(
        f"{theme.muted_ansi}[←/→/Tab切页] [↑/↓选择] [Enter详情] [R刷新] [H脱敏] [S排序] [B背光] [Q退出]{ANSI_RESET}"
    )
    return "\n".join(lines) + "\n"


def _load_pillow_fonts(font_path: str) -> tuple[object, object, object]:
    """按优先级加载中文字体（大/中/小三号），找不到时回退 Pillow 默认字体。"""
    from PIL import ImageFont

    candidates: list[str] = []
    if font_path.strip():
        candidates.append(font_path.strip())
    candidates.extend(_CJK_FONT_CANDIDATES)

    for candidate in candidates:
        if Path(candidate).exists():
            try:
                return (
                    ImageFont.truetype(candidate, 24),
                    ImageFont.truetype(candidate, 14),
                    ImageFont.truetype(candidate, 11),
                )
            except OSError:
                continue

    default_font = ImageFont.load_default()
    return default_font, default_font, default_font


def render_rgb_frame(
    snapshot: PortfolioSnapshot,
    ui_state: UiState,
    telemetry: DeviceTelemetry,
    metrics: MetricsSnapshot,
    width: int = 320,
    height: int = 170,
    color_scheme: str = "cn",
    stale_warn_seconds: float = 20.0,
    font_path: str = "",
    visible_rows: int = 4,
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
    font_lg, font_md, font_sm = _load_pillow_fonts(font_path)
    privacy = ui_state.privacy_mode

    # 顶栏（22px）
    draw.rectangle((0, 0, width - 1, 21), fill=theme.card_rgb)
    session_label = session_display_label(snapshot.session_state)
    sync_label, is_warn = _sync_badge(snapshot, stale_warn_seconds)
    time_part = snapshot.generated_at[11:16] if len(snapshot.generated_at) >= 16 else "--:--"
    draw.text((6, 4), f"{session_label}", fill=theme.accent_rgb, font=font_sm)
    draw.text((54, 4), sync_label, fill=theme.warn_rgb if is_warn else theme.muted_rgb, font=font_sm)

    right_text = f"{'*' if privacy else ''}{time_part}"
    if telemetry.battery_percent is not None:
        right_text = f"{right_text} {telemetry.battery_percent}%"
    draw.text((width - 88, 4), right_text, fill=theme.text_rgb, font=font_sm)

    if ui_state.active_view == UiView.HOME:
        daily_color = direction_rgb(snapshot.daily_pnl, theme)
        hold_color = direction_rgb(snapshot.total_holding_pnl, theme)
        daily_amt = format_money(snapshot.daily_pnl, signed=True, privacy_mode=privacy)
        daily_pct = format_percent(snapshot.daily_pnl_rate, signed=True)
        asset_str = format_money(snapshot.total_asset, privacy_mode=privacy)

        draw.text((10, 28), "当日盈亏", fill=theme.muted_rgb, font=font_sm)
        draw.text((10, 44), daily_amt, fill=daily_color, font=font_lg)
        draw.text((210, 50), daily_pct, fill=daily_color, font=font_md)
        draw.text((10, 82), f"总资产 {asset_str}", fill=theme.text_rgb, font=font_md)

        # 底栏三列卡片（54px）
        card_top = 112
        card_bottom = height - 6
        col_width = (width - 24) // 3
        cards = [
            (
                "持仓浮盈",
                format_money(snapshot.total_holding_pnl, True, True, privacy),
                format_percent(snapshot.total_holding_pnl_rate, True),
                hold_color,
            ),
            (
                "实时仓位",
                format_percent(snapshot.position_ratio, False),
                f"{len(snapshot.positions)}只持仓",
                theme.accent_rgb,
            ),
            (
                "可用资金",
                format_money(snapshot.cash_available, False, True, privacy),
                f"落袋 {format_money(snapshot.total_realized_pnl, True, True, privacy)}",
                theme.text_rgb,
            ),
        ]
        for idx, (label, val_main, val_sub, val_color) in enumerate(cards):
            left = 6 + idx * (col_width + 6)
            right = left + col_width
            draw.rectangle((left, card_top, right, card_bottom), fill=theme.card_rgb, outline=theme.border_rgb)
            draw.text((left + 5, card_top + 4), label, fill=theme.muted_rgb, font=font_sm)
            draw.text((left + 5, card_top + 19), val_main, fill=val_color, font=font_md)
            draw.text((left + 5, card_top + 37), val_sub, fill=theme.muted_rgb, font=font_sm)

    elif ui_state.active_view == UiView.POSITIONS:
        ordered = sort_positions(snapshot.positions, ui_state.sort_mode)
        title = f"持仓({len(ordered)}) 排序:{sort_mode_label(ui_state.sort_mode)}"
        draw.text((6, 26), title, fill=theme.muted_rgb, font=font_sm)
        start = ui_state.scroll_offset
        end = min(len(ordered), start + visible_rows)
        for row_idx, idx in enumerate(range(start, end)):
            pos = ordered[idx]
            row_top = 44 + row_idx * 30
            fill_bg = theme.border_rgb if idx == ui_state.selected_index else theme.card_rgb
            draw.rectangle((4, row_top, width - 5, row_top + 26), fill=fill_bg)
            row_color = direction_rgb(pos.daily_pnl, theme)
            draw.text((8, row_top + 6), truncate_display(pos.name, 10), fill=theme.text_rgb, font=font_sm)
            draw.text((92, row_top + 6), f"{pos.last_price:.2f}", fill=theme.text_rgb, font=font_sm)
            draw.text((156, row_top + 6), format_percent(pos.change_percent, True), fill=row_color, font=font_sm)
            draw.text(
                (232, row_top + 6),
                format_money(pos.daily_pnl, True, True, privacy),
                fill=row_color,
                font=font_sm,
            )

    elif ui_state.active_view == UiView.DETAIL:
        ordered = sort_positions(snapshot.positions, ui_state.sort_mode)
        if ordered:
            pos = ordered[min(ui_state.selected_index, len(ordered) - 1)]
            pnl_color = direction_rgb(pos.holding_pnl, theme)
            day_color = direction_rgb(pos.daily_pnl, theme)
            price_line = f"{pos.last_price:.2f} {format_percent(pos.change_percent)}"
            draw.text((8, 28), f"{pos.name} ({pos.symbol})", fill=theme.text_rgb, font=font_md)
            draw.text((210, 28), price_line, fill=day_color, font=font_sm)
            draw.text((8, 54), f"持仓均价: {pos.avg_cost_price:.4f}", fill=theme.text_rgb, font=font_sm)
            draw.text((168, 54), f"保本参考: {pos.diluted_cost_price:.4f}", fill=theme.muted_rgb, font=font_sm)
            hold_line = (
                f"持仓浮盈: {format_money(pos.holding_pnl, True, False, privacy)} "
                f"({format_percent(pos.holding_pnl_rate)})"
            )
            draw.text((8, 78), hold_line, fill=pnl_color, font=font_sm)
            realized_line = f"已实现盈亏: {format_money(pos.realized_pnl_cum, True, False, privacy)}"
            draw.text((8, 102), realized_line, fill=theme.text_rgb, font=font_sm)
            day_line = (
                f"当日盈亏: {format_money(pos.daily_pnl, True, False, privacy)} "
                f"({format_percent(pos.daily_pnl_rate)})"
            )
            draw.text((8, 126), day_line, fill=day_color, font=font_sm)
            draw.text(
                (8, 148),
                f"股数:{pos.quantity}  仓位:{format_percent(pos.weight_ratio, False)}",
                fill=theme.muted_rgb,
                font=font_sm,
            )
    else:
        counters = metrics.counters
        url_line = f"Web: http://{telemetry.lan_ip}:{telemetry.web_port}"
        source_line = (
            f"源:{snapshot.active_source or '-'} 成功:{counters.get('quote_fetch_ok', 0)} "
            f"错:{counters.get('quote_fetch_error', 0)}"
        )
        perf_line = (
            f"延迟:{metrics.last_quote_latency_ms:.0f}ms  内存:{telemetry.memory_rss_mb:.1f}MB  "
            f"背光:{telemetry.backlight_percent}%"
        )
        draw.text((8, 30), url_line, fill=theme.accent_rgb, font=font_sm)
        draw.text((8, 56), source_line, fill=theme.text_rgb, font=font_sm)
        draw.text((8, 82), perf_line, fill=theme.text_rgb, font=font_sm)
        if snapshot.last_error:
            draw.text((8, 110), truncate_display(snapshot.last_error, 38), fill=theme.warn_rgb, font=font_sm)

    return image.tobytes()
