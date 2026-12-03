"""CardputerZero 纯展示渲染器（TUI 文本帧 + Pillow 320×170 双风格 LCD 帧）。

职责：消费只读 PortfolioSnapshot、UiState、ChartSnapshot、SparklineSnapshot、
      DeviceTelemetry、MetricsSnapshot 与 MarketCacheStats，生成渲染帧。
设计要点：
1. 支持 terminal（像素终端风）与 pixel（Fusion Pixel 1-bit 纯正点阵像素风）双风格实时切换；
2. 融合无厚框高对比深空黑布局、1px 细分割线/点阵虚线、实心涨跌胶囊、列表迷你分时 Sparkline；
3. 持仓列表支持 4 行紧凑盈亏账本与 6 行迷你分时视图切换，自选页默认 5 行高密度 Sparkline；
4. 详情页补齐市盈率 PE（动/静/TTM）、市净率 PB、总/流通市值、换手率、振幅与涨跌停价。
边界：遵循附录 B.2，绝不在渲染函数中发起网络请求、磁盘读写或修改业务状态。
"""

from collections.abc import Mapping
from decimal import Decimal

from carputer_stock.domain.market_hours import MarketSessionState, session_display_label
from carputer_stock.domain.models import (
    ChartPeriod,
    ChartSnapshot,
    MarketCacheStats,
    PortfolioSnapshot,
    SparklineSnapshot,
    SyncHealthState,
    UiStyle,
    ZERO,
    chart_period_label,
)
from carputer_stock.domain.symbol import SecurityType
from carputer_stock.infra.observability import MetricsSnapshot
from carputer_stock.platform.hardware import DeviceTelemetry
from carputer_stock.ui.chart_renderer import (
    draw_change_chip,
    draw_esc_hold_bar,
    draw_sparkline,
    render_chart_view,
)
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
from carputer_stock.ui.pixel_font import (
    draw_centered_text,
    draw_dotted_hline,
    draw_pill,
    draw_right_aligned,
    draw_text,
    load_font_set,
    measure_width,
    select_font_for_text,
)
from carputer_stock.ui.theme import (
    ANSI_BOLD,
    ANSI_RESET,
    ThemePalette,
    direction_ansi,
    direction_rgb,
    format_amount_wan,
    format_market_cap_yi,
    format_money,
    format_percent,
    format_percent_direct,
    format_valuation,
    get_theme,
    pad_display,
    truncate_display,
)


def _sync_badge(
    snapshot: PortfolioSnapshot,
    stale_warn_seconds: float,
    idle_poll_seconds: float = 60.0,
) -> tuple[str, bool]:
    """生成链路状态徽标，返回 (文案, 是否告警色)。"""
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
    """将百分比或温度数值格式化为固定两位宽度（00~99），防止跳变抖动。"""
    rounded = max(0, int(round(value)))
    if rounded >= 100:
        return str(rounded)
    return f"{rounded:02d}"


def _format_status_hardware_line(telemetry: DeviceTelemetry) -> str:
    """生成状态页固定宽度硬件体检行。"""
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
    """格式化行情延迟文案，尚未发起真实网络请求时返回 '--'。"""
    if metrics.last_quote_latency_ms is None:
        return "--"

    if metrics.avg_quote_latency_ms is None:
        return f"{metrics.last_quote_latency_ms:.0f}ms"

    return f"{metrics.last_quote_latency_ms:.0f}ms (均{metrics.avg_quote_latency_ms:.0f}ms)"


def _format_card_money(amount: Decimal, signed: bool, privacy: bool) -> str:
    """面向窄栏的紧凑金额格式：万/亿级用紧凑单位，千元级去角分防裁切。"""
    if privacy:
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
    if abs_val >= Decimal("100000000"):
        return f"{prefix}{abs_val / Decimal('100000000'):.2f}亿"

    if abs_val >= Decimal("10000"):
        return f"{prefix}{abs_val / Decimal('10000'):.2f}万"

    if abs_val >= Decimal("1000"):
        return f"{prefix}{abs_val:,.0f}"

    return f"{prefix}{abs_val:,.2f}"


def _format_stock_price(price: Decimal, is_etf: bool) -> str:
    """按 A 股惯例格式化现价：场内 ETF 显示 3 位小数，股票显示 2 位小数。"""
    return f"{price:.3f}" if is_etf else f"{price:.2f}"


def _position_bar(ratio: Decimal, width: int = 12) -> str:
    """绘制 ASCII 仓位进度条。"""
    clamped = max(ZERO, min(Decimal("1"), ratio))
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
    visible_rows: int = 4,
    chart_snapshot: ChartSnapshot | None = None,
    cache_stats: MarketCacheStats | None = None,
    ui_style: str = "terminal",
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
    header = (
        f"{theme.accent_ansi}{ANSI_BOLD}{batt_part}{ANSI_RESET}"
        f"[{session_label}] {sync_color}{sync_label}{ANSI_RESET} {time_part}{lock_part}"
    )
    divider = f"{theme.muted_ansi}" + ("-" * 60) + ANSI_RESET
    lines: list[str] = [header, divider]

    if ui_state.active_view == UiView.HOME:
        daily_color = direction_ansi(snapshot.daily_pnl, theme)
        hold_color = direction_ansi(snapshot.total_holding_pnl, theme)
        lines.append(
            f"  当日盈亏: {daily_color}{ANSI_BOLD}"
            f"{format_money(snapshot.daily_pnl, True, False, privacy)}  "
            f"({format_percent(snapshot.daily_pnl_rate, True)}){ANSI_RESET}"
        )
        lines.append(
            f"  总 资 产: {ANSI_BOLD}{format_money(snapshot.total_asset, False, False, privacy)}{ANSI_RESET}   "
            f"可用现金: {format_money(snapshot.cash_available, False, True, privacy)}"
        )
        lines.append(
            f"  持仓浮盈: {hold_color}{format_money(snapshot.total_holding_pnl, True, True, privacy)} "
            f"({format_percent(snapshot.total_holding_pnl_rate, True)}){ANSI_RESET}  "
            f"已实现: {format_money(snapshot.total_realized_pnl, True, True, privacy)}"
        )
        lines.append(
            f"  实时仓位: {format_percent(snapshot.position_ratio, False)} "
            f"{theme.accent_ansi}{_position_bar(snapshot.position_ratio)}{ANSI_RESET}  "
            f"持仓数: {len(snapshot.positions)}"
        )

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

        mode_tag = "分时简表" if ui_state.positions_sparkline_mode else "盈亏账本"
        lines.append(f"  持仓明细 ({len(ordered)}只 · {mode_tag})  排序:{theme.accent_ansi}{sort_tag}{ANSI_RESET}")
        lines.append("  表头: " + "  |  ".join(col_chips))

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
                price_str = _format_stock_price(pos.last_price, pos.security_type == SecurityType.ETF)
                lines.append(
                    f"{cursor} {pad_display(pos.name, 12)} "
                    f"{chg_color}{pad_display(price_str, 8, True)} "
                    f"{pad_display(format_percent(pos.change_percent, True), 8, True)}{ANSI_RESET} "
                    f"{day_color}{pad_display(format_money(pos.daily_pnl, True, True, privacy), 11, True)}{ANSI_RESET} "
                    f"{pad_display(format_percent(pos.holding_pnl_rate, True), 8, True)}"
                )

    elif ui_state.active_view == UiView.CHART:
        period_lbl = chart_period_label(ui_state.chart_period)
        sym_name = chart_snapshot.name if chart_snapshot is not None else "--"
        sym_code = chart_snapshot.symbol if chart_snapshot is not None else "--"
        lines.append(
            f"  {ANSI_BOLD}走势图 [{period_lbl}]{ANSI_RESET} {sym_name} ({sym_code})  "
            f"均线:{'开' if ui_state.chart_show_ma else '关'}"
        )
        if chart_snapshot is None:
            lines.append("  正在加载走势缓存...")
        elif ui_state.chart_period == ChartPeriod.INTRADAY:
            pts = chart_snapshot.intraday_points
            lines.append(
                f"  交易日:{chart_snapshot.trading_date}  昨收:{chart_snapshot.prev_close}  "
                f"分时点数:{len(pts)}  {'缓存命中' if chart_snapshot.cache_hit else '实时拉取'}"
            )
            if pts:
                lines.append(
                    f"  首点:{pts[0].minute_hhmm} {pts[0].price}  "
                    f"末点:{pts[-1].minute_hhmm} {pts[-1].price} (均:{pts[-1].avg_price})"
                )
        else:
            bars = chart_snapshot.bars
            lines.append(
                f"  K线条数:{len(bars)}  源:{chart_snapshot.source or '-'}  "
                f"{'缓存命中' if chart_snapshot.cache_hit else '实时拉取'}"
            )
            if bars:
                last = bars[-1]
                lines.append(
                    f"  末根 {last.bar_time}: 开{last.open_price} 高{last.high_price} "
                    f"低{last.low_price} 收{last.close_price}"
                )

    elif ui_state.active_view == UiView.DETAIL:
        ordered = sort_positions(snapshot.positions, ui_state.sort_mode, ui_state.sort_descending)
        if not ordered:
            lines.append("  暂无持仓记录")
        else:
            pos = ordered[min(ui_state.selected_index, len(ordered) - 1)]
            pnl_color = direction_ansi(pos.holding_pnl, theme)
            day_color = direction_ansi(pos.daily_pnl, theme)
            lines.append(
                f"  {ANSI_BOLD}{pos.name}{ANSI_RESET} ({pos.symbol}) [{pos.security_type.value}]  "
                f"现价:{pos.last_price:.3f} ({format_percent(pos.change_percent)})"
            )
            lines.append(f"  持仓均价: {pos.avg_cost_price:.4f}   摊薄保本价: {pos.diluted_cost_price:.4f}")
            lines.append(
                f"  持仓浮盈: {pnl_color}{format_money(pos.holding_pnl, True, False, privacy)} "
                f"({format_percent(pos.holding_pnl_rate)}){ANSI_RESET}  "
                f"已实现: {format_money(pos.realized_pnl_cum, True, False, privacy)}"
            )
            qty_str = "****" if privacy else str(pos.quantity)
            lines.append(
                f"  当日盈亏: {day_color}{format_money(pos.daily_pnl, True, False, privacy)} "
                f"({format_percent(pos.daily_pnl_rate)}){ANSI_RESET}  股数:{qty_str}"
            )
            lines.append(
                f"  估值: PE动 {format_valuation(pos.pe_dynamic)} / 静 {format_valuation(pos.pe_static)} / "
                f"TTM {format_valuation(pos.pe_ttm)}  PB {format_valuation(pos.pb)}  "
                f"总市值 {format_market_cap_yi(pos.total_market_cap)}"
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
                lines.append(f"  {theme.muted_ansi}本组暂无自选股，请在 Web 后台添加{ANSI_RESET}")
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
                    f"  PE动: {format_valuation(item.pe_dynamic)}  PE静: {format_valuation(item.pe_static)}  "
                    f"PE(TTM): {format_valuation(item.pe_ttm)}  PB: {format_valuation(item.pb)}"
                )
                lines.append(
                    f"  总市值: {format_market_cap_yi(item.total_market_cap)}  "
                    f"换手: {format_percent_direct(item.turnover_rate)}  振幅: {format_percent_direct(item.amplitude)}"
                )

    else:
        counters = metrics.counters
        latency_str = _format_latency_text(metrics)
        lines.append(
            f"  后台: http://{telemetry.lan_ip}:{telemetry.web_port}  "
            f"源:{snapshot.active_source or '-'}  延迟: {latency_str}  风格:{ui_style}"
        )
        cache_str = (
            f"缓存库:{cache_stats.db_size_bytes / 1024.0:.0f}KB(K:{cache_stats.kline_bar_count})"
            if cache_stats is not None
            else "缓存库:--"
        )
        lines.append(
            f"  成功:{counters.get('quote_fetch_ok', 0)}  失败:{counters.get('quote_fetch_error', 0)}  "
            f"背光:{telemetry.backlight_percent}%  {cache_str}"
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
        lines.append(f"  {theme.accent_ansi}快捷键教程 ({start + 1}-{end}/{total_help}, W/S滚动){ANSI_RESET}")
        for key_label, desc_text in STATUS_HELP_ITEMS[start:end]:
            lines.append(f"  {theme.accent_ansi}{pad_display(key_label, 11)}{ANSI_RESET} {desc_text}")

    lines.append(divider)
    lines.append(
        f"{theme.muted_ansi}[1-4/A·D切页] [Ent走势/详情] [M均线 V分时 T像素风] [H脱敏 R刷新]{ANSI_RESET}"
    )
    return "\n".join(lines) + "\n"


def _draw_battery_icon(
    draw: object,
    left_x: int,
    top_y: int,
    percent: int,
    theme: ThemePalette,
) -> None:
    """在顶栏左侧绘制清晰的像素电池图标。"""
    body_w = 16
    body_h = 9
    body_box = (left_x, top_y, left_x + body_w, top_y + body_h)
    cap_box = (left_x + body_w + 1, top_y + 2, left_x + body_w + 2, top_y + body_h - 2)
    draw.rectangle(body_box, outline=theme.muted_rgb, width=1)  # type: ignore[attr-defined]
    draw.rectangle(cap_box, fill=theme.muted_rgb)  # type: ignore[attr-defined]
    fill_w = max(1, int(round((body_w - 4) * max(0, min(100, percent)) / 100.0)))
    fill_color = theme.warn_rgb if percent <= 20 else theme.down_rgb
    fill_box = (left_x + 2, top_y + 2, left_x + 2 + fill_w, top_y + body_h - 2)
    draw.rectangle(fill_box, fill=fill_color)  # type: ignore[attr-defined]


def _draw_sort_arrow(
    draw: object,
    left_x: int,
    center_y: int,
    descending: bool,
    fill: tuple[int, int, int],
) -> None:
    """绘制 5×4 像素排序方向三角。"""
    if descending:
        points = ((left_x, center_y - 2), (left_x + 4, center_y - 2), (left_x + 2, center_y + 2))
    else:
        points = ((left_x, center_y + 2), (left_x + 4, center_y + 2), (left_x + 2, center_y - 2))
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
    is_pixel: bool,
) -> None:
    """绘制持仓页轻量可聚焦排序表头标签。"""
    pad_x = 3
    arrow_gap = 2
    arrow_w = 5
    text_w = measure_width(draw, label, font)
    content_w = text_w + (arrow_gap + arrow_w if is_active else 0)

    if align_right:
        box_right = anchor_x
        box_left = max(0, box_right - content_w - pad_x * 2)
    else:
        box_left = anchor_x
        box_right = box_left + content_w + pad_x * 2

    if is_focused:
        draw_pill(
            draw,
            (box_left, 24, box_right, 39),
            fill=theme.sel_rgb,
            outline=theme.accent_rgb,
            is_pixel=is_pixel,
            radius=2,
        )

    text_color = theme.accent_rgb if (is_active or is_focused) else theme.muted_rgb
    text_x = box_left + pad_x
    draw_text(draw, (text_x, 26), label, fill=text_color, font=font, is_pixel=is_pixel)
    if is_active:
        _draw_sort_arrow(draw, text_x + text_w + arrow_gap, 31, descending, text_color)


def _draw_topbar(
    draw: object,
    width: int,
    snapshot: PortfolioSnapshot,
    telemetry: DeviceTelemetry,
    privacy: bool,
    stale_warn_seconds: float,
    idle_poll_seconds: float,
    theme: ThemePalette,
    fonts: dict[str, object],
    is_pixel: bool,
) -> None:
    """绘制 22px 无厚底块极简顶栏 + 1px 清晰分割线（y=21）。"""
    draw.line((6, 21, width - 6, 21), fill=theme.border_rgb, width=1)  # type: ignore[attr-defined]

    cursor_x = 6
    if telemetry.battery_percent is not None:
        _draw_battery_icon(draw, cursor_x, 6, telemetry.battery_percent, theme)
        cursor_x += 22
        batt_str = f"{telemetry.battery_percent}%"
        draw_text(draw, (cursor_x, 4), batt_str, fill=theme.text_rgb, font=fonts["num_xs"], is_pixel=is_pixel)
        cursor_x = max(60, cursor_x + measure_width(draw, batt_str, fonts["num_xs"]) + 6)

    # 交易时段圆点/方块指示器 + 中文时段签
    is_trading = snapshot.session_state in (MarketSessionState.TRADING, MarketSessionState.CALL_AUCTION)
    dot_col = theme.down_rgb if is_trading else theme.faint_rgb
    if is_pixel:
        draw.rectangle((cursor_x, 8, cursor_x + 4, 12), fill=dot_col)  # type: ignore[attr-defined]
    else:
        draw.ellipse((cursor_x, 8, cursor_x + 4, 12), fill=dot_col)  # type: ignore[attr-defined]
    cursor_x += 7

    session_label = session_display_label(snapshot.session_state)
    draw_text(draw, (cursor_x, 4), session_label, fill=theme.accent_rgb, font=fonts["cjk_xs"], is_pixel=is_pixel)
    cursor_x += measure_width(draw, session_label, fonts["cjk_xs"]) + 5

    sync_label, is_warn = _sync_badge(snapshot, stale_warn_seconds, idle_poll_seconds)
    show_sync = is_warn or sync_label in ("待同步", "待录入")
    if show_sync:
        draw_text(
            draw,
            (cursor_x, 4),
            sync_label,
            fill=theme.warn_rgb if is_warn else theme.muted_rgb,
            font=fonts["cjk_xs"],
            is_pixel=is_pixel,
        )
        cursor_x += measure_width(draw, sync_label, fonts["cjk_xs"]) + 5
    else:
        cursor_x = max(cursor_x, 108)

    time_part = snapshot.generated_at[11:16] if len(snapshot.generated_at) >= 16 else "--:--"
    right_label = f"密 {time_part}" if privacy else time_part
    right_font = select_font_for_text(right_label, fonts["num_sm"], fonts["cjk_xs"])
    right_edge_limit = width - 6 - measure_width(draw, right_label, right_font) - 6
    draw_right_aligned(draw, width - 6, 4, right_label, theme.muted_rgb, right_font, is_pixel=is_pixel)

    # 中段固定等宽系统遥测（自动避让右侧时间）
    tokens: list[tuple[str, tuple[int, int, int]]] = []
    if telemetry.cpu_percent is not None:
        col = theme.warn_rgb if telemetry.cpu_percent >= 85.0 else theme.faint_rgb
        tokens.append((f"C{_format_fixed_two_digit(telemetry.cpu_percent)}%", col))
    if telemetry.mem_used_percent is not None:
        col = theme.warn_rgb if telemetry.mem_used_percent >= 88.0 else theme.faint_rgb
        tokens.append((f"M{_format_fixed_two_digit(telemetry.mem_used_percent)}%", col))
    if telemetry.cpu_temp_c is not None:
        col = theme.warn_rgb if telemetry.cpu_temp_c >= 70.0 else theme.faint_rgb
        tokens.append((f"{_format_fixed_two_digit(telemetry.cpu_temp_c)}°", col))
    if telemetry.battery_voltage_v is not None:
        col = theme.warn_rgb if telemetry.battery_voltage_v <= 3.50 else theme.faint_rgb
        tokens.append((f"{telemetry.battery_voltage_v:4.2f}V", col))

    for token_text, token_col in tokens:
        t_font = select_font_for_text(token_text, fonts["num_tiny"], fonts["cjk_tiny"])
        tw = measure_width(draw, token_text, t_font)
        if cursor_x + tw > right_edge_limit:
            break
        draw_text(draw, (cursor_x, 5), token_text, fill=token_col, font=t_font, is_pixel=is_pixel)
        cursor_x += tw + 5


def _draw_footer(
    draw: object,
    width: int,
    height: int,
    left_text: str,
    right_text: str,
    theme: ThemePalette,
    fonts: dict[str, object],
    is_pixel: bool,
) -> None:
    """绘制 14px 轻量化底栏（左侧状态，右侧快捷键提示）。"""
    left_font = select_font_for_text(left_text, fonts["num_tiny"], fonts["cjk_tiny"])
    right_font = select_font_for_text(right_text, fonts["num_tiny"], fonts["cjk_tiny"])
    draw_text(draw, (6, height - 13), left_text, fill=theme.faint_rgb, font=left_font, is_pixel=is_pixel)
    draw_right_aligned(draw, width - 6, height - 13, right_text, theme.faint_rgb, right_font, is_pixel=is_pixel)


def _draw_scrollbar(
    draw: object,
    width: int,
    top_y: int,
    bottom_y: int,
    total_items: int,
    visible_items: int,
    scroll_offset: int,
    theme: ThemePalette,
) -> None:
    """绘制右侧 2px 极细像素滚动指示条。"""
    if total_items <= visible_items or total_items <= 0:
        return

    track_h = max(8, bottom_y - top_y)
    thumb_h = max(8, int(round(track_h * visible_items / float(total_items))))
    max_off = max(1, total_items - visible_items)
    thumb_y = top_y + int(round((track_h - thumb_h) * min(max_off, scroll_offset) / float(max_off)))
    thumb_box = (width - 3, thumb_y, width - 2, min(bottom_y, thumb_y + thumb_h))
    draw.rectangle(thumb_box, fill=theme.faint_rgb)  # type: ignore[attr-defined]


def _draw_pixel_progress_bar(
    draw: object,
    box: tuple[int, int, int, int],
    ratio: Decimal,
    theme: ThemePalette,
) -> None:
    """绘制像素分段式仓位进度条。"""
    x0, y0, x1, y1 = box
    clamped = max(0.0, min(1.0, float(ratio)))
    total_w = max(1, x1 - x0)
    seg_w = 6
    gap = 2
    step = seg_w + gap
    seg_count = max(1, total_w // step)
    filled_count = int(round(seg_count * clamped))
    for idx in range(seg_count):
        sx0 = x0 + idx * step
        sx1 = min(x1, sx0 + seg_w - 1)
        col = theme.accent_rgb if idx < filled_count else theme.border_rgb
        draw.rectangle((sx0, y0, sx1, y1), fill=col)  # type: ignore[attr-defined]


def _render_valuation_2x2_cards(
    draw: object,
    item: object,
    is_etf: bool,
    theme: ThemePalette,
    fonts: dict[str, object],
    is_pixel: bool,
) -> None:
    """绘制完整的个股估值与盘口 2×2 轻量信息卡（PE 动/静/TTM、PB、总/流通市值、换手/振幅/涨跌停）。"""
    pe_dyn = format_valuation(getattr(item, "pe_dynamic", None))
    pe_sta = format_valuation(getattr(item, "pe_static", None))
    pe_ttm = format_valuation(getattr(item, "pe_ttm", None))
    pb_str = format_valuation(getattr(item, "pb", None))
    tot_mv = format_market_cap_yi(getattr(item, "total_market_cap", None))
    flt_mv = format_market_cap_yi(getattr(item, "float_market_cap", None))
    turn_str = format_percent_direct(getattr(item, "turnover_rate", None))
    amp_str = format_percent_direct(getattr(item, "amplitude", None))
    amt_str = format_amount_wan(getattr(item, "amount_wan", None))
    hi_p = getattr(item, "high_price", ZERO)
    lo_p = getattr(item, "low_price", ZERO)
    open_p = getattr(item, "open_price", ZERO)
    prev_p = getattr(item, "prev_close_price", ZERO)

    if is_etf:
        card1_main = "场内 ETF"
        card1_sub = "无 PE / PB 指标"
        card2_main = f"额 {amt_str}"
        card2_sub = f"总 {tot_mv}"
    else:
        card1_main = f"动 {pe_dyn}"
        card1_sub = f"静{pe_sta} TTM{pe_ttm}"
        card2_main = f"PB {pb_str}"
        card2_sub = f"总{tot_mv} 流{flt_mv}"

    hi_str = _format_stock_price(hi_p, is_etf) if hi_p > ZERO else "--"
    lo_str = _format_stock_price(lo_p, is_etf) if lo_p > ZERO else "--"
    open_str = _format_stock_price(open_p, is_etf) if open_p > ZERO else "--"
    prev_str = _format_stock_price(prev_p, is_etf) if prev_p > ZERO else "--"

    cards = (
        (6, 48, "市盈率 PE (动/静/TTM)", card1_main, card1_sub, theme.text_rgb),
        (163, 48, "市净率 PB / 市值", card2_main, card2_sub, theme.accent_rgb),
        (6, 102, "最高 / 最低 / 今开", f"{hi_str} / {lo_str}", f"开{open_str} 昨{prev_str}", theme.text_rgb),
        (163, 102, "换手率 / 振幅 / 额", f"{turn_str} · {amp_str}", f"成交额 {amt_str}", theme.text_rgb),
    )
    for left_x, top_y, label, main_val, sub_val, val_col in cards:
        draw_pill(
            draw,
            (left_x, top_y, left_x + 151, top_y + 49),
            fill=theme.card_rgb,
            outline=theme.border_rgb,
            is_pixel=is_pixel,
            radius=3,
        )
        draw_text(draw, (left_x + 6, top_y + 3), label, fill=theme.muted_rgb, font=fonts["cjk_tiny"], is_pixel=is_pixel)
        main_font = select_font_for_text(main_val, fonts["num_sm"], fonts["cjk_sm"])
        draw_text(
            draw,
            (left_x + 6, top_y + 17),
            truncate_display(main_val, 19),
            fill=val_col,
            font=main_font,
            is_pixel=is_pixel,
        )
        s_font = select_font_for_text(sub_val, fonts["num_tiny"], fonts["cjk_tiny"])
        draw_text(
            draw,
            (left_x + 6, top_y + 34),
            truncate_display(sub_val, 22),
            fill=theme.muted_rgb,
            font=s_font,
            is_pixel=is_pixel,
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
    visible_rows: int = 4,
    ui_style: str = UiStyle.TERMINAL.value,
    pixel_font_dir: str = "",
    chart_snapshot: ChartSnapshot | None = None,
    sparklines: Mapping[str, SparklineSnapshot] | None = None,
    cache_stats: MarketCacheStats | None = None,
    esc_hold_progress: float | None = None,
) -> bytes | None:
    """使用可选 Pillow 将当前视图渲染为 320×170 RGB888 字节帧（支持 terminal / pixel 双风格）。"""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None

    theme: ThemePalette = get_theme(color_scheme)
    is_pixel = ui_style == UiStyle.PIXEL.value
    image = Image.new("RGB", (width, height), theme.bg_rgb)
    draw = ImageDraw.Draw(image)
    fonts = load_font_set(font_path=font_path, ui_style=ui_style, pixel_font_dir=pixel_font_dir)
    privacy = ui_state.privacy_mode
    spark_map = sparklines or {}

    # 走势图表页独占全屏高信息密度布局（不画常规顶栏）
    if ui_state.active_view == UiView.CHART:
        render_chart_view(
            draw=draw,
            width=width,
            height=height,
            snapshot=snapshot,
            ui_state=ui_state,
            chart_snapshot=chart_snapshot,
            theme=theme,
            fonts=fonts,
            is_pixel=is_pixel,
        )
        if esc_hold_progress is not None:
            draw_esc_hold_bar(draw, width, height, esc_hold_progress, fonts["cjk_xs"], theme, is_pixel=is_pixel)
        return image.tobytes()

    _draw_topbar(
        draw=draw,
        width=width,
        snapshot=snapshot,
        telemetry=telemetry,
        privacy=privacy,
        stale_warn_seconds=stale_warn_seconds,
        idle_poll_seconds=idle_poll_seconds,
        theme=theme,
        fonts=fonts,
        is_pixel=is_pixel,
    )

    if ui_state.active_view == UiView.HOME:
        daily_color = direction_rgb(snapshot.daily_pnl, theme)
        hold_color = direction_rgb(snapshot.total_holding_pnl, theme)
        cum_color = direction_rgb(snapshot.total_cum_pnl, theme)
        daily_amt = format_money(snapshot.daily_pnl, signed=True, privacy_mode=privacy)
        asset_str = format_money(snapshot.total_asset, privacy_mode=privacy)

        draw_text(draw, (6, 25), "当日盈亏", fill=theme.muted_rgb, font=fonts["cjk_xs"], is_pixel=is_pixel)
        hero_font = fonts["num_hero"]
        if measure_width(draw, daily_amt, hero_font) > width - 86:
            hero_font = fonts["num_hero_compact"]
        draw_text(draw, (6, 40), daily_amt, fill=daily_color, font=hero_font, is_pixel=is_pixel)

        # 右侧高对比实心涨跌幅胶囊
        draw_change_chip(
            draw=draw,
            box=(width - 70, 42, width - 6, 58),
            change_ratio=snapshot.daily_pnl_rate,
            theme=theme,
            font=fonts["num_xs"],
            is_pixel=is_pixel,
        )

        # 总资产 + 仓位 + 像素分段进度条
        draw_text(draw, (6, 70), "总资产", fill=theme.muted_rgb, font=fonts["cjk_xs"], is_pixel=is_pixel)
        draw_text(draw, (48, 69), asset_str, fill=theme.text_rgb, font=fonts["num_md"], is_pixel=is_pixel)
        ratio_tag = f"仓位 {format_percent(snapshot.position_ratio, False)}"
        r_font = select_font_for_text(ratio_tag, fonts["num_xs"], fonts["cjk_xs"])
        draw_right_aligned(draw, width - 6, 70, ratio_tag, theme.accent_rgb, r_font, is_pixel=is_pixel)

        _draw_pixel_progress_bar(draw, (6, 88, width - 6, 92), snapshot.position_ratio, theme)
        draw_dotted_hline(draw, 6, width - 6, 98, theme.border_rgb, step=3)

        # 底部三列轻分区（无厚卡片外框，仅 1px 竖细分割线）
        col_w = (width - 12) // 3
        realized_short = _format_card_money(snapshot.total_realized_pnl, signed=True, privacy=privacy)
        metrics_3 = (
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
        )
        for idx, (label, val_main, val_sub, val_col) in enumerate(metrics_3):
            left_x = 6 + idx * col_w
            if idx > 0:
                sep_seg = (left_x - 3, 104, left_x - 3, 148)
                draw.line(sep_seg, fill=theme.border_rgb, width=1)  # type: ignore[attr-defined]
            draw_text(draw, (left_x + 2, 102), label, fill=theme.muted_rgb, font=fonts["cjk_tiny"], is_pixel=is_pixel)
            main_font = select_font_for_text(val_main, fonts["num_md"], fonts["cjk_sm"])
            if measure_width(draw, val_main, main_font) > col_w - 6:
                main_font = select_font_for_text(val_main, fonts["num_xs"], fonts["cjk_xs"])
            draw_text(draw, (left_x + 2, 117), val_main, fill=val_col, font=main_font, is_pixel=is_pixel)
            sub_font = select_font_for_text(val_sub, fonts["num_tiny"], fonts["cjk_tiny"])
            draw_text(
                draw,
                (left_x + 2, 136),
                truncate_display(val_sub, 14),
                fill=theme.muted_rgb,
                font=sub_font,
                is_pixel=is_pixel,
            )

        style_tag = "像素风" if is_pixel else "终端风"
        _draw_footer(
            draw,
            width,
            height,
            f"持仓 {len(snapshot.positions)}只 · {style_tag}",
            "1-4切页  H脱敏  T切风格",
            theme,
            fonts,
            is_pixel,
        )

    elif ui_state.active_view == UiView.POSITIONS:
        ordered = sort_positions(snapshot.positions, ui_state.sort_mode, ui_state.sort_descending)
        if not ordered:
            draw_text(
                draw,
                (24, 68),
                "暂无持仓，请通过浏览器后台录入",
                fill=theme.muted_rgb,
                font=fonts["cjk_md"],
                is_pixel=is_pixel,
            )
            draw_text(
                draw,
                (24, 94),
                f"http://{telemetry.lan_ip}:{telemetry.web_port}",
                fill=theme.accent_rgb,
                font=fonts["num_sm"],
                is_pixel=is_pixel,
            )
            _draw_footer(draw, width, height, "持仓(0)", "1-4切页  R刷新", theme, fonts, is_pixel)
        elif ui_state.positions_sparkline_mode:
            # 模式 2：迷你分时 Sparkline 高密度视图（一屏 6 只，借鉴 zero-stocks 主屏）
            spark_rows = 6
            row_h = 21
            start_y = 25
            start = ui_state.scroll_offset
            end = min(len(ordered), start + spark_rows)
            for row_idx, idx in enumerate(range(start, end)):
                pos = ordered[idx]
                ry = start_y + row_idx * row_h
                is_sel = idx == ui_state.selected_index
                if is_sel:
                    draw_pill(
                        draw,
                        (3, ry, width - 5, ry + row_h - 2),
                        fill=theme.sel_rgb,
                        is_pixel=is_pixel,
                        radius=3,
                    )

                chg_col = direction_rgb(pos.change_percent, theme)
                draw_text(
                    draw,
                    (7, ry + 3),
                    truncate_display(pos.name, 10),
                    fill=theme.text_rgb,
                    font=fonts["cjk_sm"],
                    is_pixel=is_pixel,
                )
                draw_sparkline(
                    draw, (96, ry + 3, 156, ry + row_h - 6), spark_map.get(pos.symbol), chg_col, theme,
                    trade_font=None if privacy else fonts["cjk_tiny"],
                )
                price_str = _format_stock_price(pos.last_price, pos.security_type == SecurityType.ETF)
                draw_right_aligned(draw, 240, ry + 4, price_str, theme.text_rgb, fonts["num_sm"], is_pixel=is_pixel)
                draw_change_chip(
                    draw,
                    (246, ry + 2, width - 7, ry + row_h - 4),
                    pos.change_percent,
                    theme,
                    fonts["num_tiny"],
                    is_pixel=is_pixel,
                )

            _draw_scrollbar(draw, width, start_y, start_y + spark_rows * row_h, len(ordered), spark_rows, start, theme)
            _draw_footer(
                draw,
                width,
                height,
                f"持仓分时 ({len(ordered)})",
                "Ent走势  V账本  W/S选股",
                theme,
                fonts,
                is_pixel,
            )
        else:
            # 模式 1：无厚框 4 行紧凑盈亏账本视图（保留完整 3 列与 O/I/5-9 排序表头）
            active_col = sort_column_for_mode(ui_state.sort_mode)
            count_text = f"持仓({len(ordered)})"
            draw_text(draw, (6, 26), count_text, fill=theme.muted_rgb, font=fonts["cjk_xs"], is_pixel=is_pixel)
            left_chip_x = 6 + measure_width(draw, count_text, fonts["cjk_xs"]) + 3
            daily_right = width - 76 if is_pixel else 212
            if is_pixel:
                draw_text(draw, (117, 26), "分时", theme.muted_rgb, fonts["cjk_xs"], is_pixel=True)

            for col, anchor_x, align_right in (
                (SortColumn.MARKET_VALUE, left_chip_x, False),
                (SortColumn.DAILY, daily_right + 2, True),
                (SortColumn.HOLDING, width - 6, True),
            ):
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
                    is_pixel=is_pixel,
                )

            ledger_rows = max(1, visible_rows)
            row_h = 28
            start_y = 41
            start = ui_state.scroll_offset
            end = min(len(ordered), start + ledger_rows)
            for row_idx, idx in enumerate(range(start, end)):
                pos = ordered[idx]
                ry = start_y + row_idx * row_h
                is_sel = (not ui_state.sort_header_focused) and (idx == ui_state.selected_index)
                if is_sel:
                    draw_pill(
                        draw,
                        (3, ry, width - 5, ry + row_h - 2),
                        fill=theme.sel_rgb,
                        is_pixel=is_pixel,
                        radius=3,
                    )
                elif row_idx > 0:
                    draw_dotted_hline(draw, 6, width - 8, ry - 1, theme.border_rgb, step=4)

                # 左列：简称 + 仓位% / 现价 + 涨跌%
                name_text = truncate_display(pos.name, 10)
                weight_col = theme.accent_rgb if ui_state.sort_mode == SortMode.MARKET_VALUE else theme.faint_rgb
                draw_text(draw, (7, ry + 1), name_text, fill=theme.text_rgb, font=fonts["cjk_sm"], is_pixel=is_pixel)
                weight_x = 7 + measure_width(draw, name_text, fonts["cjk_sm"]) + 4
                weight_text = format_percent(pos.weight_ratio, False)
                draw_text(
                    draw,
                    (weight_x, ry + 2),
                    weight_text,
                    fill=weight_col,
                    font=fonts["num_tiny"],
                    is_pixel=is_pixel,
                )

                chg_col = direction_rgb(pos.change_percent, theme)
                price_str = _format_stock_price(pos.last_price, pos.security_type == SecurityType.ETF)
                draw_text(draw, (7, ry + 14), price_str, fill=chg_col, font=fonts["num_tiny"], is_pixel=is_pixel)
                chg_x = 7 + measure_width(draw, price_str, fonts["num_tiny"]) + 4
                change_text = format_percent(pos.change_percent, True)
                draw_text(
                    draw,
                    (chg_x, ry + 14),
                    change_text,
                    fill=chg_col,
                    font=fonts["num_tiny"],
                    is_pixel=is_pixel,
                )

                # 中列：今日盈亏额/率
                day_col = direction_rgb(pos.daily_pnl, theme)
                day_amt = _format_card_money(pos.daily_pnl, signed=True, privacy=privacy)
                day_font = select_font_for_text(day_amt, fonts["num_xs"], fonts["cjk_xs"])
                day_rate = format_percent(pos.daily_pnl_rate, True)
                draw_right_aligned(draw, daily_right, ry + 1, day_amt, day_col, day_font, is_pixel=is_pixel)
                draw_right_aligned(
                    draw,
                    daily_right,
                    ry + 14,
                    day_rate,
                    day_col,
                    fonts["num_tiny"],
                    is_pixel=is_pixel,
                )

                # 像素账本在名称与今日盈亏之间绘图，长数字优先保留可读空间。
                if is_pixel:
                    plot_left = max(
                        108,
                        weight_x + measure_width(draw, weight_text, fonts["num_tiny"]) + 4,
                        chg_x + measure_width(draw, change_text, fonts["num_tiny"]) + 4,
                    )
                    day_text_width = max(
                        measure_width(draw, day_amt, day_font),
                        measure_width(draw, day_rate, fonts["num_tiny"]),
                    )
                    plot_right = min(181, daily_right - day_text_width - 4)
                    if plot_right - plot_left >= 16:
                        plot_box = (plot_left, ry + 4, plot_right, ry + row_h - 6)
                        draw_sparkline(
                            draw, plot_box, spark_map.get(pos.symbol), chg_col, theme,
                            trade_font=None if privacy else fonts["cjk_tiny"],
                        )

                # 右列：持仓盈亏额/率
                hold_col = direction_rgb(pos.holding_pnl, theme)
                hold_amt = _format_card_money(pos.holding_pnl, signed=True, privacy=privacy)
                hold_font = select_font_for_text(hold_amt, fonts["num_xs"], fonts["cjk_xs"])
                draw_right_aligned(draw, width - 8, ry + 1, hold_amt, hold_col, hold_font, is_pixel=is_pixel)
                draw_right_aligned(
                    draw,
                    width - 8,
                    ry + 14,
                    format_percent(pos.holding_pnl_rate, True),
                    hold_col,
                    fonts["num_tiny"],
                    is_pixel=is_pixel,
                )

            _draw_scrollbar(
                draw,
                width,
                start_y,
                start_y + ledger_rows * row_h,
                len(ordered),
                ledger_rows,
                start,
                theme,
            )
            sort_text = f"排序:{sort_mode_label(ui_state.sort_mode, ui_state.sort_descending)}"
            _draw_footer(draw, width, height, sort_text, "Ent走势  V分时  O排序", theme, fonts, is_pixel)

    elif ui_state.active_view == UiView.WATCHLIST:
        groups = snapshot.watchlist_groups
        if not groups:
            draw_text(
                draw,
                (24, 72),
                "暂无自选分组，请在 Web 后台添加",
                fill=theme.muted_rgb,
                font=fonts["cjk_md"],
                is_pixel=is_pixel,
            )
        else:
            group_idx = min(ui_state.watchlist_group_index, len(groups) - 1)
            active_group = groups[group_idx]
            header_title = f"自选·{truncate_display(active_group.name, 12)} ({group_idx + 1}/{len(groups)})"
            draw_text(draw, (6, 25), header_title, fill=theme.accent_rgb, font=fonts["cjk_xs"], is_pixel=is_pixel)
            draw_right_aligned(
                draw,
                width - 6,
                25,
                f"{len(active_group.items)}只 · G切组",
                theme.muted_rgb,
                fonts["cjk_tiny"],
                is_pixel=is_pixel,
            )

            if not active_group.items:
                draw_text(
                    draw,
                    (20, 74),
                    "本组暂无自选股，请在后台录入/识图",
                    fill=theme.muted_rgb,
                    font=fonts["cjk_sm"],
                    is_pixel=is_pixel,
                )
                draw_text(
                    draw,
                    (20, 98),
                    f"http://{telemetry.lan_ip}:{telemetry.web_port}",
                    fill=theme.accent_rgb,
                    font=fonts["num_sm"],
                    is_pixel=is_pixel,
                )
            else:
                wl_rows = 5
                row_h = 22
                start_y = 41
                start = ui_state.watchlist_scroll_offset
                end = min(len(active_group.items), start + wl_rows)
                for row_idx, idx in enumerate(range(start, end)):
                    item = active_group.items[idx]
                    ry = start_y + row_idx * row_h
                    is_sel = idx == ui_state.watchlist_selected_index
                    if is_sel:
                        draw_pill(
                            draw,
                            (3, ry, width - 5, ry + row_h - 2),
                            fill=theme.sel_rgb,
                            is_pixel=is_pixel,
                            radius=3,
                        )

                    chg_col = direction_rgb(item.change_percent, theme)
                    name_x = 7
                    if item.is_held:
                        draw.rectangle((6, ry + 7, 8, ry + 11), fill=theme.accent_rgb)  # type: ignore[attr-defined]
                        name_x = 11
                    draw_text(
                        draw,
                        (name_x, ry + 3),
                        truncate_display(item.name, 10),
                        fill=theme.text_rgb,
                        font=fonts["cjk_sm"],
                        is_pixel=is_pixel,
                    )
                    draw_sparkline(
                        draw, (96, ry + 4, 156, ry + row_h - 6), spark_map.get(item.symbol), chg_col, theme,
                        trade_font=None if privacy else fonts["cjk_tiny"],
                    )
                    price_str = _format_stock_price(item.last_price, item.security_type == SecurityType.ETF)
                    draw_right_aligned(draw, 240, ry + 4, price_str, theme.text_rgb, fonts["num_sm"], is_pixel=is_pixel)
                    draw_change_chip(
                        draw,
                        (246, ry + 2, width - 7, ry + row_h - 4),
                        item.change_percent,
                        theme,
                        fonts["num_tiny"],
                        is_pixel=is_pixel,
                    )

                _draw_scrollbar(
                    draw,
                    width,
                    start_y,
                    start_y + wl_rows * row_h,
                    len(active_group.items),
                    wl_rows,
                    start,
                    theme,
                )

        _draw_footer(draw, width, height, "迷你分时缩略", "Ent走势  G切组  W/S选股", theme, fonts, is_pixel)

    elif ui_state.active_view == UiView.DETAIL:
        ordered = sort_positions(snapshot.positions, ui_state.sort_mode, ui_state.sort_descending)
        if not ordered:
            draw_text(draw, (24, 72), "暂无持仓记录", fill=theme.muted_rgb, font=fonts["cjk_md"], is_pixel=is_pixel)
        else:
            pos = ordered[min(ui_state.selected_index, len(ordered) - 1)]
            is_etf = pos.security_type == SecurityType.ETF
            pnl_color = direction_rgb(pos.holding_pnl, theme)
            day_color = direction_rgb(pos.daily_pnl, theme)
            price_text = _format_stock_price(pos.last_price, is_etf)

            short_name = truncate_display(pos.name, 10)
            draw_text(draw, (6, 25), short_name, fill=theme.text_rgb, font=fonts["cjk_md"], is_pixel=is_pixel)
            page_tag = "账本 1/2" if ui_state.detail_page == 0 else "估值 2/2"
            tag_x = 6 + measure_width(draw, short_name, fonts["cjk_md"]) + 6
            draw_text(draw, (tag_x, 27), page_tag, fill=theme.accent_rgb, font=fonts["cjk_tiny"], is_pixel=is_pixel)
            detail_price = f"{price_text} {format_percent(pos.change_percent)}"
            draw_right_aligned(draw, width - 6, 26, detail_price, day_color, fonts["num_sm"], is_pixel=is_pixel)

            if ui_state.detail_page == 0:
                qty_sub = f"{'****' if privacy else pos.quantity}股 · {format_percent(pos.weight_ratio, False)}"
                cards_2x2 = (
                    (
                        6,
                        48,
                        "持仓均价 / 摊薄保本",
                        f"{pos.avg_cost_price:.3f}",
                        f"保本 {pos.diluted_cost_price:.3f}",
                        theme.text_rgb,
                    ),
                    (
                        163,
                        48,
                        "持仓浮盈",
                        _format_card_money(pos.holding_pnl, True, privacy),
                        format_percent(pos.holding_pnl_rate, True),
                        pnl_color,
                    ),
                    (
                        6,
                        102,
                        "当日盈亏",
                        _format_card_money(pos.daily_pnl, True, privacy),
                        format_percent(pos.daily_pnl_rate, True),
                        day_color,
                    ),
                    (
                        163,
                        102,
                        "已实现 / 仓位",
                        _format_card_money(pos.realized_pnl_cum, True, privacy),
                        qty_sub,
                        theme.accent_rgb,
                    ),
                )
                for left_x, top_y, label, main_val, sub_val, val_col in cards_2x2:
                    draw_pill(
                        draw,
                        (left_x, top_y, left_x + 151, top_y + 49),
                        fill=theme.card_rgb,
                        outline=theme.border_rgb,
                        is_pixel=is_pixel,
                        radius=3,
                    )
                    draw_text(
                        draw,
                        (left_x + 6, top_y + 3),
                        label,
                        fill=theme.muted_rgb,
                        font=fonts["cjk_tiny"],
                        is_pixel=is_pixel,
                    )
                    val_font = select_font_for_text(main_val, fonts["num_md"], fonts["cjk_sm"])
                    draw_text(draw, (left_x + 6, top_y + 17), main_val, fill=val_col, font=val_font, is_pixel=is_pixel)
                    sub_font = select_font_for_text(sub_val, fonts["num_tiny"], fonts["cjk_tiny"])
                    draw_text(
                        draw,
                        (left_x + 6, top_y + 34),
                        sub_val,
                        fill=theme.muted_rgb,
                        font=sub_font,
                        is_pixel=is_pixel,
                    )
            else:
                _render_valuation_2x2_cards(draw, pos, is_etf, theme, fonts, is_pixel)

        _draw_footer(draw, width, height, "W/S切账本·估值", "Ent回走势  ESC返回", theme, fonts, is_pixel)

    elif ui_state.active_view == UiView.WATCHLIST_DETAIL:
        groups = snapshot.watchlist_groups
        if groups:
            active_group = groups[min(ui_state.watchlist_group_index, len(groups) - 1)]
            if active_group.items:
                item = active_group.items[min(ui_state.watchlist_selected_index, len(active_group.items) - 1)]
                row_color = direction_rgb(item.change_percent, theme)
                is_etf = item.security_type == SecurityType.ETF
                draw_text(
                    draw,
                    (6, 25),
                    truncate_display(item.name, 10),
                    fill=theme.text_rgb,
                    font=fonts["cjk_md"],
                    is_pixel=is_pixel,
                )
                wl_price = _format_stock_price(item.last_price, is_etf)
                price_line = f"{wl_price} {format_percent(item.change_percent, True)}"
                draw_right_aligned(draw, width - 6, 26, price_line, row_color, fonts["num_sm"], is_pixel=is_pixel)
                _render_valuation_2x2_cards(draw, item, is_etf, theme, fonts, is_pixel)

        _draw_footer(draw, width, height, "基本面估值与盘口", "Ent回走势  ESC返回", theme, fonts, is_pixel)

    else:
        counters = metrics.counters
        url_line = f"http://{telemetry.lan_ip}:{telemetry.web_port}"
        draw_text(draw, (6, 24), "后台", fill=theme.muted_rgb, font=fonts["cjk_tiny"], is_pixel=is_pixel)
        url_x = 6 + measure_width(draw, "后台", fonts["cjk_tiny"]) + 4
        draw_text(draw, (url_x, 25), url_line, fill=theme.accent_rgb, font=fonts["num_tiny"], is_pixel=is_pixel)
        style_short = "像素风" if is_pixel else "终端风"
        draw_right_aligned(
            draw,
            width - 6,
            24,
            f"{style_short} 亮{telemetry.backlight_percent}%",
            theme.muted_rgb,
            fonts["cjk_tiny"],
            is_pixel=is_pixel,
        )

        if snapshot.last_error:
            draw_text(
                draw,
                (6, 38),
                f"告警:{truncate_display(snapshot.last_error, 34)}",
                fill=theme.warn_rgb,
                font=fonts["cjk_tiny"],
                is_pixel=is_pixel,
            )
        else:
            short_latency = "--" if metrics.last_quote_latency_ms is None else f"{metrics.last_quote_latency_ms:.0f}ms"
            stat_line = (
                f"源:{snapshot.active_source or '-'} 成{counters.get('quote_fetch_ok', 0)}/"
                f"错{counters.get('quote_fetch_error', 0)} 延:{short_latency} 进程{telemetry.memory_rss_mb:.0f}M"
            )
            draw_text(draw, (6, 38), stat_line, fill=theme.text_rgb, font=fonts["cjk_tiny"], is_pixel=is_pixel)

        if cache_stats is not None:
            hit_total = cache_stats.cache_hit_count + cache_stats.cache_miss_count
            hit_pct = int(round(cache_stats.cache_hit_count * 100.0 / hit_total)) if hit_total > 0 else 0
            cache_line = (
                f"行情库:{cache_stats.db_size_bytes / 1024.0:.0f}KB  "
                f"K线:{cache_stats.kline_bar_count}  命中:{hit_pct}%"
            )
        else:
            cache_line = _format_status_hardware_line(telemetry) or f"RSS:{telemetry.memory_rss_mb:.0f}MB"
        cache_font = select_font_for_text(cache_line, fonts["num_tiny"], fonts["cjk_tiny"])
        draw_text(draw, (6, 52), cache_line, fill=theme.muted_rgb, font=cache_font, is_pixel=is_pixel)

        total_help = len(STATUS_HELP_ITEMS)
        max_offset = max(0, total_help - STATUS_HELP_VISIBLE_ROWS)
        start = max(0, min(max_offset, ui_state.status_scroll_offset))
        end = min(total_help, start + STATUS_HELP_VISIBLE_ROWS)

        draw_text(draw, (6, 66), "快捷键教程", fill=theme.accent_rgb, font=fonts["cjk_tiny"], is_pixel=is_pixel)
        draw_right_aligned(
            draw,
            width - 6,
            66,
            f"W/S滚动 {start + 1}-{end}/{total_help}",
            theme.muted_rgb,
            fonts["cjk_tiny"],
            is_pixel=is_pixel,
        )

        draw_pill(
            draw,
            (5, 80, width - 9, height - 16),
            fill=theme.card_rgb,
            outline=theme.border_rgb,
            is_pixel=is_pixel,
            radius=3,
        )
        for row_idx, (key_label, desc_text) in enumerate(STATUS_HELP_ITEMS[start:end]):
            row_y = 84 + row_idx * 17
            draw_text(draw, (9, row_y), key_label, fill=theme.accent_rgb, font=fonts["cjk_tiny"], is_pixel=is_pixel)
            draw_text(draw, (76, row_y), desc_text, fill=theme.text_rgb, font=fonts["cjk_tiny"], is_pixel=is_pixel)

        _draw_scrollbar(draw, width, 82, height - 18, total_help, STATUS_HELP_VISIBLE_ROWS, start, theme)
        hw_footer = _format_status_hardware_line(telemetry)[:28]
        _draw_footer(draw, width, height, hw_footer, "T切风格  B背光", theme, fonts, is_pixel)

    if esc_hold_progress is not None:
        draw_esc_hold_bar(draw, width, height, esc_hold_progress, fonts["cjk_xs"], theme, is_pixel=is_pixel)

    return image.tobytes()
