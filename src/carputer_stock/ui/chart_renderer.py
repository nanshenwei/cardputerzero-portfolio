"""CardputerZero 320×170 走势图表、迷你分时 Sparkline 与像素交互控件渲染器。

职责：
1. 绘制 A 股分时走势图（09:30–15:00 等比坐标、1px 昨收虚线、现价折线、黄色均价线、分时量柱、持仓成本线）；
2. 绘制多周期前复权 K 线图（3px 实体 + 1px 影线 + 2px 间距、MA5/10/20、半亮度成交量柱、右轴现价胶囊）；
3. 绘制列表行迷你分时 Sparkline、实心涨跌%胶囊、长按 ESC 底部红色退出进度条；
4. 顶部紧凑呈现个股现价/涨跌/高低价与 PE(动)/PB（ETF 自动切换为成交额/换手率）。
边界：纯展示绘制模块，只消费只读快照对象，绝不发起网络或磁盘读写（遵循附录 B.2）。
"""

from bisect import bisect_left, bisect_right
from collections.abc import Callable
from decimal import Decimal

from carputer_stock.domain.indicators import (
    A_SHARE_INTRADAY_MAX_SLOT,
    compute_symmetric_price_bounds,
    minute_hhmm_to_slot,
)
from carputer_stock.domain.market_hours import session_display_label
from carputer_stock.domain.models import (
    CHART_PERIOD_ORDER,
    ChartPeriod,
    ChartSnapshot,
    ChartTradeMarker,
    TradeSide,
    PortfolioSnapshot,
    PositionSnapshot,
    SparklineSnapshot,
    WatchlistItemSnapshot,
    ZERO,
    chart_period_label,
)
from carputer_stock.domain.symbol import SecurityType
from carputer_stock.ui.controller import (
    IntradayViewport,
    KLINE_DEFAULT_ZOOM_LEVEL,
    KLINE_ZOOM_SLOT_WIDTHS,
    UiState,
    UiView,
    kline_visible_count_for_zoom,
    sort_positions,
)
from carputer_stock.ui.pixel_font import (
    draw_centered_text,
    draw_dotted_hline,
    draw_dotted_vline,
    draw_pill,
    draw_right_aligned,
    draw_text,
    measure_ink_size,
    measure_width,
    select_font_for_text,
)
from carputer_stock.ui.theme import (
    ThemePalette,
    direction_rgb,
    format_amount_wan,
    format_percent,
    format_percent_direct,
    format_valuation,
    truncate_display,
)


_CHART_BOX = (6, 49, 266, 123)
_VOL_BOX = (6, 126, 266, 138)
_ESC_BAR_HEIGHT = 20


def _half_rgb(rgb: tuple[int, int, int]) -> tuple[int, int, int]:
    """将涨跌红绿色降至半亮度，供副图成交量柱区分视觉层级。"""
    return (rgb[0] // 2, rgb[1] // 2, rgb[2] // 2)


def _format_price(price: Decimal, is_etf: bool) -> str:
    """按 A 股惯例格式化现价（ETF 3 位小数，股票 2 位小数）。"""
    return f"{price:.3f}" if is_etf else f"{price:.2f}"


def _format_axis_price(price: Decimal, is_etf: bool) -> str:
    """格式化 50px 窄价格轴标签，高价股自动省略多余小数防裁切。"""
    if abs(price) >= Decimal("1000"):
        return f"{price:.0f}"
    if is_etf or abs(price) < Decimal("10"):
        return f"{price:.3f}"
    return f"{price:.2f}"


def _resolve_kline_slot_and_body(zoom_level: int) -> tuple[int, int]:
    """根据缩放档位返回单根 K 线占位宽度与蜡烛实体像素宽度。"""
    idx = max(0, min(len(KLINE_ZOOM_SLOT_WIDTHS) - 1, zoom_level))
    slot_w = KLINE_ZOOM_SLOT_WIDTHS[idx]
    if slot_w <= 2:
        body_w = 1
    elif slot_w == 3:
        body_w = 2
    else:
        body_w = max(3, slot_w - 2)
    return slot_w, body_w


def _slice_kline_window(total_bars: int, visible_count: int, pan_offset: int) -> tuple[int, int, int]:
    """计算水平缩放与平移后的 K 线切片区间 [start_idx, end_idx) 及合法偏移量。"""
    if total_bars <= 0:
        return 0, 0, 0
    max_pan = max(0, total_bars - visible_count)
    clamped_pan = max(0, min(max_pan, pan_offset))
    end_idx = max(0, total_bars - clamped_pan)
    start_idx = max(0, end_idx - visible_count)
    return start_idx, end_idx, clamped_pan


def _format_kline_span(
    chart: ChartSnapshot,
    visible_count: int,
    pan_offset: int = 0,
) -> str:
    """格式化周期条右侧的时间/日期区间短标签。"""
    if chart.period == ChartPeriod.INTRADAY:
        if not chart.intraday_points:
            return chart.trading_date[5:] if len(chart.trading_date) >= 10 else ""
        date_short = chart.trading_date[5:].replace("-", "/") if len(chart.trading_date) >= 10 else ""
        first_m = chart.intraday_points[0].minute_hhmm
        last_m = chart.intraday_points[-1].minute_hhmm
        return f"{date_short} {first_m}-{last_m}".strip()

    if not chart.bars:
        return ""

    start_idx, end_idx, _ = _slice_kline_window(len(chart.bars), visible_count, pan_offset)
    visible = chart.bars[start_idx:end_idx]
    if not visible:
        return ""
    start_t = visible[0].bar_time
    end_t = visible[-1].bar_time
    if chart.period in (ChartPeriod.W1, ChartPeriod.MN1):
        return f"{start_t[:7].replace('-', '/')}-{end_t[2:7].replace('-', '/')}"
    if chart.period == ChartPeriod.D1:
        return f"{start_t[2:10].replace('-', '/')}-{end_t[5:10].replace('-', '/')}"
    if start_t[:10] == end_t[:10]:
        return f"{start_t[5:10].replace('-', '/')} {start_t[11:16]}-{end_t[11:16]}"
    return f"{start_t[5:10].replace('-', '/')}-{end_t[5:10].replace('-', '/')}"


def draw_change_chip(
    draw: object,
    box: tuple[int, int, int, int],
    change_ratio: Decimal,
    theme: ThemePalette,
    font: object,
    is_pixel: bool = False,
) -> None:
    """绘制高对比实心涨跌幅胶囊（红/绿/灰底 + 深空黑字）。"""
    chip_color = direction_rgb(change_ratio, theme)
    text_color = theme.bg_rgb if change_ratio != ZERO else theme.text_rgb
    draw_pill(draw, box, fill=chip_color, is_pixel=is_pixel, radius=3)
    pct_text = format_percent(change_ratio, signed=True)
    draw_centered_text(draw, box, pct_text, fill=text_color, font=font, is_pixel=is_pixel)


def draw_sparkline(
    draw: object,
    box: tuple[int, int, int, int],
    sparkline: SparklineSnapshot | None,
    line_color: tuple[int, int, int],
    theme: ThemePalette,
    show_trades: bool = False,
) -> None:
    """绘制列表行 54×14px 迷你分时折线（含 1px 昨收点阵基准线，盘中按 240 槽留白）。"""
    x0, y0, x1, y1 = box
    mid_y = (y0 + y1) // 2
    if sparkline is None or len(sparkline.points) < 2:
        draw_dotted_hline(draw, x0, x1, mid_y, theme.faint_rgb, step=4)
        return

    prev_close = sparkline.prev_close
    prices = [pt[1] for pt in sparkline.points]
    lo_val, hi_val = compute_symmetric_price_bounds(prices, prev_close)
    span = float(hi_val - lo_val) or 1.0
    box_w = max(1, x1 - x0)
    box_h = max(1, y1 - y0)

    def _to_y(val: Decimal) -> int:
        ratio = float(val - lo_val) / span
        clamped = max(0.0, min(1.0, ratio))
        return int(round(y1 - clamped * box_h))

    if prev_close > ZERO:
        draw_dotted_hline(draw, x0, x1, _to_y(prev_close), theme.faint_rgb, step=4)

    coords: list[tuple[int, int]] = []
    total_pts = len(sparkline.points)
    for idx, (hhmm, price) in enumerate(sparkline.points):
        slot = minute_hhmm_to_slot(hhmm)
        if slot is not None:
            px = x0 + int(round(slot * box_w / float(A_SHARE_INTRADAY_MAX_SLOT)))
        else:
            px = x0 + int(round(idx * box_w / float(max(1, total_pts - 1))))
        coords.append((px, _to_y(price)))

    if len(coords) >= 2:
        draw.line(coords, fill=line_color, width=1)  # type: ignore[attr-defined]

    if not show_trades:
        return
    for group in sparkline.trade_markers:
        if not group.anchor:
            continue
        slot = minute_hhmm_to_slot(group.anchor)
        if slot is None:
            continue
        px = x0 + round(slot * box_w / A_SHARE_INTRADAY_MAX_SLOT)
        py = max(y0 + 2, min(y1 - 2, _to_y(group.average_price)))
        buy = group.side == TradeSide.BUY
        base = py + 2 if buy else py - 2
        draw.polygon([(px, py), (px - 2, base), (px + 2, base)], fill=theme.up_rgb if buy else theme.down_rgb)


def draw_esc_hold_bar(
    draw: object,
    width: int,
    height: int,
    progress: float,
    font: object,
    theme: ThemePalette,
    is_pixel: bool = False,
) -> None:
    """在屏幕底部绘制长按 ESC 退出红色倒计时进度条。"""
    clamped = max(0.0, min(1.0, progress))
    bar_top = height - _ESC_BAR_HEIGHT
    draw.rectangle((0, bar_top, width - 1, height - 1), fill=theme.card_rgb)  # type: ignore[attr-defined]
    fill_w = int(round(width * clamped))
    if fill_w > 0:
        draw.rectangle((0, bar_top, fill_w - 1, height - 1), fill=theme.up_rgb)  # type: ignore[attr-defined]

    remain_sec = max(0.0, 1.5 * (1.0 - clamped))
    label = f"继续长按 ESC 退出  {remain_sec:.1f}s"
    draw_centered_text(
        draw,
        (0, bar_top, width - 1, height - 1),
        label,
        fill=theme.text_rgb,
        font=font,
        is_pixel=is_pixel,
    )


def _resolve_active_security(
    snapshot: PortfolioSnapshot,
    ui_state: UiState,
) -> tuple[PositionSnapshot | None, WatchlistItemSnapshot | None]:
    """解析当前走势图表页聚焦的持仓或自选标的快照。"""
    if ui_state.chart_source_view == UiView.WATCHLIST:
        groups = snapshot.watchlist_groups
        if not groups:
            return None, None
        group = groups[min(ui_state.watchlist_group_index, len(groups) - 1)]
        if not group.items:
            return None, None
        watch_item = group.items[min(ui_state.watchlist_selected_index, len(group.items) - 1)]
        held_pos = next((pos for pos in snapshot.positions if pos.symbol == watch_item.symbol), None)
        return held_pos, watch_item

    ordered = sort_positions(snapshot.positions, ui_state.sort_mode, ui_state.sort_descending)
    if not ordered:
        return None, None
    pos = ordered[min(ui_state.selected_index, len(ordered) - 1)]
    return pos, None


def render_chart_view(
    draw: object,
    width: int,
    height: int,
    snapshot: PortfolioSnapshot,
    ui_state: UiState,
    chart_snapshot: ChartSnapshot | None,
    theme: ThemePalette,
    fonts: dict[str, object],
    is_pixel: bool = False,
) -> None:
    """渲染 320×170 个股走势图表全屏视图（分时走势 / 多周期 K 线 + 成交量 + 估值头）。"""
    held_pos, watch_item = _resolve_active_security(snapshot, ui_state)
    target = held_pos if held_pos is not None else watch_item
    if target is None:
        draw_centered_text(
            draw,
            (0, 40, width - 1, height - 20),
            "暂无标的，按 ESC 返回",
            fill=theme.muted_rgb,
            font=fonts["cjk_md"],
            is_pixel=is_pixel,
        )
        return

    privacy = ui_state.privacy_mode
    is_etf = target.security_type == SecurityType.ETF
    chg_color = direction_rgb(target.change_percent, theme)
    price_delta = target.last_price - target.prev_close_price

    # 第 1 行（y=3..18）：简称 + 6位代码 + 持仓简标 + 右侧 1px 描边时段徽标
    name_text = truncate_display(target.name, 10)
    draw_text(draw, (6, 3), name_text, fill=theme.accent_rgb, font=fonts["cjk_md"], is_pixel=is_pixel)
    cursor_x = 6 + measure_width(draw, name_text, fonts["cjk_md"]) + 4

    short_code = target.symbol[2:]
    draw_text(draw, (cursor_x, 5), short_code, fill=theme.muted_rgb, font=fonts["num_tiny"], is_pixel=is_pixel)
    cursor_x += measure_width(draw, short_code, fonts["num_tiny"]) + 5

    session_tag = session_display_label(snapshot.session_state)
    tag_w = measure_width(draw, session_tag, fonts["cjk_tiny"]) + 8
    tag_box = (width - 6 - tag_w, 3, width - 6, 16)
    tag_color = theme.down_rgb if session_tag == "交易中" else theme.faint_rgb
    draw_pill(draw, tag_box, outline=tag_color, is_pixel=is_pixel, radius=2)
    draw_centered_text(draw, tag_box, session_tag, fill=tag_color, font=fonts["cjk_tiny"], is_pixel=is_pixel)

    if held_pos is not None:
        held_label = "持" if privacy else f"持 {format_percent(held_pos.holding_pnl_rate, True)}"
        held_font = select_font_for_text(held_label, fonts["num_tiny"], fonts["cjk_tiny"])
        held_w = measure_width(draw, held_label, held_font)
        if cursor_x + held_w + 4 < tag_box[0]:
            held_col = theme.accent_rgb if privacy else direction_rgb(held_pos.holding_pnl, theme)
            draw_text(draw, (cursor_x, 5), held_label, fill=held_col, font=held_font, is_pixel=is_pixel)

    # 第 2 行（y=19..46）：大号现价 + 涨跌额/率 + 右侧两行高低价与核心估值(PE动/PB)
    price_str = _format_price(target.last_price, is_etf)
    hero_font = fonts["num_hero"]
    if measure_width(draw, price_str, hero_font) > 106:
        hero_font = fonts["num_hero_compact"]
    draw_text(draw, (6, 20), price_str, fill=theme.text_rgb, font=hero_font, is_pixel=is_pixel)

    delta_x = 6 + measure_width(draw, price_str, hero_font) + 5
    delta_prefix = "+" if price_delta > ZERO else ""
    delta_str = f"{delta_prefix}{_format_price(price_delta, is_etf)}"
    pct_str = format_percent(target.change_percent, True)
    draw_text(draw, (delta_x, 21), delta_str, fill=chg_color, font=fonts["num_xs"], is_pixel=is_pixel)
    draw_text(draw, (delta_x, 34), pct_str, fill=chg_color, font=fonts["num_xs"], is_pixel=is_pixel)

    hi_str = _format_price(target.high_price, is_etf) if target.high_price > ZERO else "--"
    lo_str = _format_price(target.low_price, is_etf) if target.low_price > ZERO else "--"
    hl_line = f"高 {hi_str}  低 {lo_str}"
    hl_font = select_font_for_text(hl_line, fonts["num_tiny"], fonts["cjk_tiny"])
    draw_right_aligned(draw, width - 6, 21, hl_line, theme.muted_rgb, hl_font, is_pixel=is_pixel)

    if is_etf:
        val_line = f"额 {format_amount_wan(target.amount_wan)}  换 {format_percent_direct(target.turnover_rate, 1)}"
    else:
        val_line = f"PE动 {format_valuation(target.pe_dynamic, 1)}  PB {format_valuation(target.pb, 2)}"
    val_font = select_font_for_text(val_line, fonts["num_tiny"], fonts["cjk_tiny"])
    draw_right_aligned(draw, width - 6, 34, val_line, theme.muted_rgb, val_font, is_pixel=is_pixel)

    # 主图区（y=49..123）+ 副图成交量区（y=126..138）
    cost_price = (
        held_pos.avg_cost_price
        if (held_pos is not None and not privacy and ui_state.chart_show_cost_line and held_pos.avg_cost_price > ZERO)
        else None
    )
    plot_w = _CHART_BOX[2] - _CHART_BOX[0]
    visible_candles = kline_visible_count_for_zoom(ui_state.chart_kline_zoom_level, plot_width=plot_w)
    clamped_pan = 0
    shown_bars = 0

    span_text = ""
    if chart_snapshot is None:
        draw_dotted_hline(draw, _CHART_BOX[0], _CHART_BOX[2], (_CHART_BOX[1] + _CHART_BOX[3]) // 2, theme.border_rgb, 3)
        draw_centered_text(
            draw,
            _CHART_BOX,
            "正在加载走势缓存...",
            fill=theme.faint_rgb,
            font=fonts["cjk_xs"],
            is_pixel=is_pixel,
        )
    elif ui_state.chart_period == ChartPeriod.INTRADAY:
        if chart_snapshot.intraday_points:
            span_text = _draw_intraday_plot(
                draw=draw,
                width=width,
                chart=chart_snapshot,
                show_trades=not privacy,
                is_etf=is_etf,
                viewport=ui_state.intraday_viewport,
                show_ma=ui_state.chart_show_ma,
                cost_price=cost_price,
                theme=theme,
                fonts=fonts,
                is_pixel=is_pixel,
            )
        else:
            msg = chart_snapshot.error_message[:22] if chart_snapshot.error_message else "暂无分时走势数据"
            draw_centered_text(draw, _CHART_BOX, msg, fill=theme.faint_rgb, font=fonts["cjk_xs"], is_pixel=is_pixel)
    else:
        if chart_snapshot.bars:
            start_i, end_i, clamped_pan = _slice_kline_window(
                len(chart_snapshot.bars),
                visible_candles,
                ui_state.chart_kline_pan_offset,
            )
            shown_bars = end_i - start_i
            _draw_kline_plot(
                draw=draw,
                width=width,
                chart=chart_snapshot,
                show_trades=not privacy,
                zoom_level=ui_state.chart_kline_zoom_level,
                pan_offset=clamped_pan,
                is_etf=is_etf,
                show_ma=ui_state.chart_show_ma,
                cost_price=cost_price,
                theme=theme,
                fonts=fonts,
                is_pixel=is_pixel,
            )
            span_text = _format_kline_span(chart_snapshot, visible_candles, pan_offset=clamped_pan)
        else:
            msg = chart_snapshot.error_message[:22] if chart_snapshot.error_message else "暂无该周期 K 线数据"
            draw_centered_text(draw, _CHART_BOX, msg, fill=theme.faint_rgb, font=fonts["cjk_xs"], is_pixel=is_pixel)

    # 周期切换条（y=140..153）
    pill_x = 6
    for period in CHART_PERIOD_ORDER:
        label = chart_period_label(period)
        p_font = select_font_for_text(label, fonts["num_tiny"], fonts["cjk_tiny"])
        pill_w = measure_width(draw, label, p_font) + 5
        is_active = period == ui_state.chart_period
        p_box = (pill_x, 140, pill_x + pill_w, 153)
        if is_active:
            draw_pill(draw, p_box, fill=theme.accent_rgb, is_pixel=is_pixel, radius=2)
        draw_centered_text(
            draw,
            p_box,
            label,
            fill=theme.bg_rgb if is_active else theme.muted_rgb,
            font=p_font,
            is_pixel=is_pixel,
        )
        pill_x += pill_w + 2

    if span_text and pill_x + measure_width(draw, span_text, fonts["num_tiny"]) + 4 < width - 4:
        draw_right_aligned(draw, width - 6, 142, span_text, theme.muted_rgb, fonts["num_tiny"], is_pixel=is_pixel)

    # 底部状态与按键提示（y=156..169）
    if chart_snapshot is None:
        status_text = "拉取中..."
        status_col = theme.muted_rgb
    elif chart_snapshot.is_stale:
        status_text = f"离线缓存 {chart_snapshot.fetched_at[:5]}"
        status_col = theme.warn_rgb
    elif chart_snapshot.cache_hit:
        status_text = f"缓存 {chart_snapshot.fetched_at[:5]}"
        status_col = theme.faint_rgb
    else:
        status_text = f"实时 {chart_snapshot.fetched_at[:5]}"
        status_col = theme.faint_rgb

    is_kline_mode = ui_state.chart_period != ChartPeriod.INTRADAY
    is_custom_kline_view = is_kline_mode and (
        clamped_pan > 0 or ui_state.chart_kline_zoom_level != KLINE_DEFAULT_ZOOM_LEVEL
    )
    ma_hint = "M均线" if ui_state.chart_show_ma else "M均线关"
    footer_status = f"{status_text} {ma_hint}"
    if is_custom_kline_view and shown_bars > 0:
        pan_tag = f" 历史-{clamped_pan}" if clamped_pan > 0 else ""
        footer_status = f"{shown_bars}根{pan_tag} {ma_hint}"
        status_col = theme.warn_rgb if clamped_pan > 0 else theme.accent_rgb
        hint_text = "Q/E缩放 Shift+A/D平移 0复位"
    elif is_kline_mode:
        hint_text = "A/D切周期 Q/E缩放 Shift+A/D平移"
    else:
        if ui_state.intraday_viewport.level:
            mode = "历史" if ui_state.intraday_viewport.historical_end is not None else "跟随"
            footer_status = f"{mode}{ui_state.intraday_viewport.minutes}分 {ma_hint}"
            hint_text = "Q/E缩放 Shift+A/D平移 0全天"
        else:
            hint_text = "A/D切周期 W/S切股 Q/E缩放"

    st_font = select_font_for_text(footer_status, fonts["num_tiny"], fonts["cjk_tiny"])
    draw_text(draw, (6, height - 13), footer_status, fill=status_col, font=st_font, is_pixel=is_pixel)
    if ui_state.chart_show_ma:
        legend_x = 9 + measure_width(draw, footer_status, st_font)
        ma5_color = theme.ma5_rgb if is_kline_mode else theme.text_rgb
        for label, color in (("5", ma5_color), ("10", theme.ma10_rgb), ("20", theme.ma20_rgb)):
            draw_text(draw, (legend_x, height - 13), label, color, fonts["num_tiny"], is_pixel=is_pixel)
            legend_x += measure_width(draw, label, fonts["num_tiny"]) + 3
    hint_font = select_font_for_text(hint_text, fonts["num_tiny"], fonts["cjk_tiny"])
    draw_right_aligned(draw, width - 6, height - 13, hint_text, theme.faint_rgb, hint_font, is_pixel=is_pixel)


def _intraday_time_label(slot: int, start_edge: bool) -> str:
    """午间两端共用一个交易槽：左边界显示下午开盘，右边界显示上午收盘。"""
    midday = A_SHARE_INTRADAY_MAX_SLOT // 2
    minutes = 9 * 60 + 30 + slot
    if slot > midday or (slot == midday and start_edge):
        minutes += 90
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _price_tag_overlaps_tick(tick_y: int, label: str, font: object, tag_y: int) -> bool:
    """按实际字形判断刻度是否与中心位于 tag_y 的 13px 色块相交。"""
    _, top, _, bottom = font.getbbox(label)
    return tick_y - 5 + top <= tag_y + 6 and tick_y - 5 + bottom > tag_y - 6


def _draw_intraday_grid(
    draw: object,
    low: Decimal,
    high: Decimal,
    prev_close: Decimal,
    price_y: Callable[[Decimal], int],
    theme: ThemePalette,
    font: object,
    is_pixel: bool,
    last_price: Decimal | None = None,
) -> tuple[int, list[tuple[Decimal, int]]]:
    """绘制横向网格与左轴百分比，并返回绘图区左沿和右侧价格轴共用的价位与像素坐标。"""
    left, _, right, _ = _CHART_BOX
    candidates = [prev_close] if ZERO < prev_close and low <= prev_close <= high else []
    candidates.extend((high, low))
    candidates.extend(low + (high - low) * step / 4 for step in (2, 1, 3))

    ticks: list[tuple[Decimal, int]] = []
    percent_labels: list[tuple[int, str, Decimal]] = []
    digits = 3 if (high - low) * 100 < Decimal("0.05") * prev_close else 2
    for price in candidates:
        y = price_y(price)
        if any(abs(y - placed_y) < 12 for _, placed_y in ticks):
            continue
        ticks.append((price, y))
        if prev_close > ZERO:
            change = (price - prev_close) * 100 / prev_close
            label = f"{change:+.{digits}f}%" if change else "0%"
            percent_labels.append((y, label, change))

    if percent_labels:
        label_right = 2 + max(measure_width(draw, label, font) for _, label, _ in percent_labels)
        if last_price is not None:
            marker_label = format_percent((last_price - prev_close) / prev_close, signed=True)
            label_right = max(label_right, measure_width(draw, marker_label, font) + 4)
            marker_y = price_y(last_price)
        left = label_right + 4
        for y, label, change in percent_labels:
            if last_price is not None and _price_tag_overlaps_tick(y, label, font, marker_y):
                continue
            draw_right_aligned(draw, label_right, y - 5, label, direction_rgb(change, theme), font, is_pixel=is_pixel)
        if last_price is not None:
            marker_box = (0, marker_y - 6, left - 2, marker_y + 6)
            draw_pill(draw, marker_box, fill=direction_rgb(last_price - prev_close, theme), is_pixel=is_pixel)
            draw_centered_text(draw, marker_box, marker_label, theme.bg_rgb, font, is_pixel=is_pixel)

    for price, y in ticks:
        grid_color = theme.faint_rgb if price == prev_close else theme.border_rgb
        draw_dotted_hline(draw, left, right, y, grid_color, step=3)
    return left, ticks


def _draw_trade_summary(
    draw: object, x: int, y: int, groups: list[ChartTradeMarker], theme: ThemePalette, font: object, is_pixel: bool,
) -> int:
    """无可定位时间的成交放在独立摘要行，按方向显示股数，不挤进时间轴。"""
    days = {group.fills[0].day for group in groups}
    day_label = next(iter(days))[5:] if len(days) == 1 else f"{len(days)}日"
    parts = [f"{day_label} 汇总"]
    for side, label in ((TradeSide.BUY, "买"), (TradeSide.SELL, "卖")):
        quantity = sum(group.quantity for group in groups if group.side == side)
        if quantity:
            parts.append(f"{label}{quantity}股")
    draw_text(draw, (x, y), " ".join(parts), theme.muted_rgb, font, is_pixel=is_pixel)
    return y + 13


def _draw_trade_badge(
    draw: object, x: int, y: int, group: ChartTradeMarker, box: tuple[int, int, int, int],
    theme: ThemePalette, font: object, is_pixel: bool, edge: str = "",
) -> None:
    """将 B/S 标签约束在可见绘图区内，按实际字形尺寸对称留白并居中绘制。"""
    left, top, right, bottom = box
    buy = group.side == TradeSide.BUY
    label = ("B" if buy else "S") + edge
    ink_w, ink_h = measure_ink_size(draw, label, font, is_pixel=is_pixel)
    pad_x = 2
    pad_y = 2
    badge_w = max(7, ink_w + pad_x * 2)
    badge_h = max(11, ink_h + pad_y * 2)
    half_left = badge_w // 2
    half_right = badge_w - 1 - half_left
    half_top = badge_h // 2
    half_bottom = badge_h - 1 - half_top
    cx = max(left + half_left, min(right - half_right, x))
    offset_y = half_top + 1 if buy else -(half_bottom + 1)
    cy = max(top + half_top, min(bottom - half_bottom, y + offset_y))
    bounds = (cx - half_left, cy - half_top, cx + half_right, cy + half_bottom)
    draw_pill(draw, bounds, fill=theme.up_rgb if buy else theme.down_rgb, is_pixel=is_pixel, radius=1)
    draw_centered_text(draw, bounds, label, theme.bg_rgb, font, is_pixel=is_pixel)


def _draw_intraday_plot(
    draw: object,
    width: int,
    chart: ChartSnapshot,
    is_etf: bool,
    show_ma: bool,
    cost_price: Decimal | None,
    theme: ThemePalette,
    fonts: dict[str, object],
    is_pixel: bool,
    viewport: IntradayViewport = IntradayViewport(),
    show_trades: bool = True,
) -> str:
    """按可见交易时段绘制价格、均价、完整历史算出的 MA 与量柱，返回窗口时间标签。"""
    x0, y0, x1, y1 = _CHART_BOX
    _, vy0, _, vy1 = _VOL_BOX
    all_points = chart.intraday_points
    slots = []
    for index, point in enumerate(all_points):
        slot = minute_hhmm_to_slot(point.minute_hhmm)
        slots.append(slot if slot is not None else min(index, A_SHARE_INTRADAY_MAX_SLOT))
    window_start, window_end = viewport.bounds(slots[-1])
    first = bisect_left(slots, window_start)
    stop = bisect_right(slots, window_end)
    points = all_points[first:stop]
    if viewport.level:
        span_text = f"{_intraday_time_label(window_start, True)}-{_intraday_time_label(window_end, False)}"
    else:
        span_text = _format_kline_span(chart, len(points))
    if not points:
        draw_centered_text(draw, _CHART_BOX, "此时段无分时数据", theme.muted_rgb, fonts["cjk_xs"], is_pixel=is_pixel)
        return span_text

    prev_close = chart.prev_close if chart.prev_close > ZERO else all_points[0].price
    last_price = points[-1].price
    price_color = direction_rgb(all_points[-1].price - prev_close, theme)
    ma_lines = ()
    if show_ma:
        ma_lines = (
            (chart.ma5[first:stop], theme.text_rgb),
            (chart.ma10[first:stop], theme.ma10_rgb),
            (chart.ma20[first:stop], theme.ma20_rgb),
        )

    price_vals = [pt.price for pt in points] + [pt.avg_price for pt in points if pt.avg_price > ZERO]
    if viewport.level:
        for series, _ in ma_lines:
            price_vals.extend(value for value in series if value is not None)
        low, high = min(price_vals), max(price_vals)
        tick = Decimal("0.001") if is_etf else Decimal("0.01")
        padding = max((high - low) / 20, tick)
        lo_val, hi_val = max(ZERO, low - padding), high + padding
    else:
        lo_val, hi_val = compute_symmetric_price_bounds(price_vals, prev_close)
    span = float(hi_val - lo_val) or 1.0
    markers = chart.trade_markers if show_trades else ()
    summaries = [marker for marker in markers if not marker.anchor]
    if summaries:
        y0 = _draw_trade_summary(draw, x0, y0, summaries, theme, fonts["cjk_tiny"], is_pixel)
    chart_h = max(1, y1 - y0)

    def _to_y(val: Decimal) -> int:
        ratio = float(val - lo_val) / span
        clamped = max(0.0, min(1.0, ratio))
        return int(round(y1 - clamped * chart_h))

    def _to_x(slot: int) -> int:
        return x0 + round((slot - window_start) * chart_w / viewport.minutes)

    x0, grid_ticks = _draw_intraday_grid(
        draw, lo_val, hi_val, chart.prev_close, _to_y, theme, fonts["num_tiny"], is_pixel, last_price,
    )
    chart_w = max(1, x1 - x0)
    lunch_slot = A_SHARE_INTRADAY_MAX_SLOT // 2
    if window_start < lunch_slot < window_end:
        draw_dotted_vline(draw, _to_x(lunch_slot), y0, y1, theme.border_rgb, step=4)

    # 分时均价黄线（先画）与现价折线（后画置顶）
    avg_coords: list[tuple[int, int]] = []
    price_coords: list[tuple[int, int]] = []
    for idx, pt in enumerate(points):
        px = _to_x(slots[first + idx])
        price_coords.append((px, _to_y(pt.price)))
        if pt.avg_price > ZERO:
            avg_coords.append((px, _to_y(pt.avg_price)))

    if len(avg_coords) >= 2:
        draw.line(avg_coords, fill=theme.vwap_rgb, width=1)  # type: ignore[attr-defined]

    # 分时 MA5 用浅白色，与每日成交均价的黄线区分。现价线最后绘制。
    for series, color in ma_lines:
        coords = [(point_x, _to_y(avg)) for (point_x, _), avg in zip(price_coords, series) if avg is not None]
        if len(coords) >= 2:
            draw.line(coords, fill=color, width=1)  # type: ignore[attr-defined]

    if len(price_coords) >= 2:
        draw.line(price_coords, fill=price_color, width=1)  # type: ignore[attr-defined]

    # 分时成交量柱
    max_vol = max((float(pt.volume) for pt in points), default=0.0)
    if max_vol > 0.0:
        vol_h = max(1, vy1 - vy0)
        prev_pt_price = all_points[first - 1].price if first else prev_close
        for idx, pt in enumerate(points):
            bar_x = _to_x(slots[first + idx])
            bar_h = max(1, int(round(vol_h * float(pt.volume) / max_vol)))
            v_col = theme.up_rgb if pt.price >= prev_pt_price else theme.down_rgb
            draw.line((bar_x, vy1 - bar_h, bar_x, vy1), fill=_half_rgb(v_col), width=1)  # type: ignore[attr-defined]
            prev_pt_price = pt.price

    # 分时右轴逐线标价，末点由独立色块和水平参考线标出。
    last_y = _to_y(last_price)
    _draw_right_price_axis(
        draw=draw,
        width=width,
        x0=x0,
        x1=x1,
        y0=y0,
        y1=y1,
        hi_val=hi_val,
        lo_val=lo_val,
        last_val=last_price,
        last_y=last_y,
        last_col=direction_rgb(last_price - prev_close, theme),
        grid_ticks=grid_ticks,
        is_etf=is_etf,
        theme=theme,
        fonts=fonts,
        is_pixel=is_pixel,
    )
    if cost_price is not None:
        _draw_cost_overlay(
            draw, (x0, y0, x1, y1), cost_price, lo_val, hi_val, _to_y, theme, fonts["cjk_tiny"], is_pixel,
        )
    for marker in markers:
        slot = minute_hhmm_to_slot(marker.anchor)
        if slot is not None and window_start <= slot <= window_end:
            price = marker.average_price
            edge = "↑" if price > hi_val else "↓" if price < lo_val else ""
            _draw_trade_badge(draw, _to_x(slot), _to_y(price), marker, (x0, y0, x1, y1),
                              theme, fonts["num_tiny"], is_pixel, edge)
    return span_text


def _draw_kline_plot(
    draw: object,
    width: int,
    chart: ChartSnapshot,
    zoom_level: int,
    pan_offset: int,
    is_etf: bool,
    show_ma: bool,
    cost_price: Decimal | None,
    theme: ThemePalette,
    fonts: dict[str, object],
    is_pixel: bool,
    show_trades: bool = True,
) -> None:
    """绘制多档缩放与可平移窗口 K 线、MA5/10/20、半亮度成交量柱、历史滑块与右侧价格轴。"""
    x0, y0, x1, y1 = _CHART_BOX
    _, vy0, _, vy1 = _VOL_BOX
    plot_w = max(1, x1 - x0)
    slot_w, body_w = _resolve_kline_slot_and_body(zoom_level)
    visible_count = kline_visible_count_for_zoom(zoom_level, plot_width=plot_w)

    total_bars = len(chart.bars)
    start_idx, end_idx, clamped_pan = _slice_kline_window(total_bars, visible_count, pan_offset)
    visible = chart.bars[start_idx:end_idx]
    if not visible:
        return

    hi_val = max(bar.high_price for bar in visible)
    lo_val = min(bar.low_price for bar in visible)
    if show_ma:
        for ma_series in (chart.ma5, chart.ma10, chart.ma20):
            for val in ma_series[start_idx:end_idx]:
                if val is not None:
                    if val > hi_val:
                        hi_val = val
                    if val < lo_val:
                        lo_val = val

    if hi_val <= lo_val:
        pad = max(Decimal("0.01"), hi_val * Decimal("0.01"))
        hi_val += pad
        lo_val = max(ZERO, lo_val - pad)

    span = float(hi_val - lo_val) or 1.0
    markers = chart.trade_markers if show_trades else ()
    visible_days = {bar.bar_time[:10] for bar in visible}
    summaries = [marker for marker in markers if not marker.anchor and marker.fills[0].day in visible_days]
    if summaries:
        y0 = _draw_trade_summary(draw, x0, y0, summaries, theme, fonts["cjk_tiny"], is_pixel)
    chart_h = max(1, y1 - y0)

    def _to_y(val: Decimal) -> int:
        ratio = float(val - lo_val) / span
        clamped = max(0.0, min(1.0, ratio))
        return int(round(y1 - clamped * chart_h))

    # 3 条横向 1px 虚线网格
    for gy in (y0, (y0 + y1) // 2, y1):
        draw_dotted_hline(draw, x0, x1, gy, theme.border_rgb, step=3)

    # 蜡烛与量柱（右对齐排布，动态匹配缩放档位宽度）
    max_vol = max((float(bar.volume) for bar in visible), default=0.0)
    vol_h = max(1, vy1 - vy0)
    bar_x_list: list[int] = []

    for idx, bar in enumerate(visible):
        cx = x1 - (len(visible) - idx) * slot_w + slot_w // 2
        bar_x_list.append(cx)
        is_up = bar.close_price >= bar.open_price
        col = theme.up_rgb if is_up else theme.down_rgb

        wick_seg = (cx, _to_y(bar.high_price), cx, _to_y(bar.low_price))
        draw.line(wick_seg, fill=col, width=1)  # type: ignore[attr-defined]
        body_top = _to_y(max(bar.open_price, bar.close_price))
        body_bot = _to_y(min(bar.open_price, bar.close_price))
        b_left = cx - body_w // 2
        b_right = b_left + body_w - 1
        draw.rectangle((b_left, body_top, b_right, max(body_top, body_bot)), fill=col)  # type: ignore[attr-defined]

        if max_vol > 0.0 and bar.volume > ZERO:
            vh = max(1, int(round(vol_h * float(bar.volume) / max_vol)))
            draw.rectangle((b_left, vy1 - vh, b_right, vy1), fill=_half_rgb(col))  # type: ignore[attr-defined]

    # 可选 MA5 / MA10 / MA20 均线
    if show_ma:
        ma_specs = (
            (chart.ma5, theme.ma5_rgb),
            (chart.ma10, theme.ma10_rgb),
            (chart.ma20, theme.ma20_rgb),
        )
        for series, ma_col in ma_specs:
            if len(series) < total_bars:
                continue
            segment: list[tuple[int, int]] = []
            for idx, val in enumerate(series[start_idx:end_idx]):
                if val is None:
                    if len(segment) >= 2:
                        draw.line(segment, fill=ma_col, width=1)  # type: ignore[attr-defined]
                    segment = []
                else:
                    segment.append((bar_x_list[idx], _to_y(val)))
            if len(segment) >= 2:
                draw.line(segment, fill=ma_col, width=1)  # type: ignore[attr-defined]

    # 若存在更多历史数据，在主图与副图之间绘制 2px 迷你视口滑块提示当前历史位置
    if total_bars > len(visible):
        track_y = y1 + 1
        draw.line((x0, track_y, x1, track_y), fill=theme.border_rgb, width=1)  # type: ignore[attr-defined]
        thumb_x0 = x0 + int(round(plot_w * start_idx / float(total_bars)))
        thumb_x1 = max(thumb_x0 + 4, x0 + int(round(plot_w * end_idx / float(total_bars))))
        thumb_x1 = min(x1, thumb_x1)
        thumb_col = theme.warn_rgb if clamped_pan > 0 else theme.accent_rgb
        draw.rectangle((thumb_x0, track_y, thumb_x1, track_y + 1), fill=thumb_col)  # type: ignore[attr-defined]

    last_bar = visible[-1]
    last_y = _to_y(last_bar.close_price)
    last_col = theme.up_rgb if last_bar.close_price >= last_bar.open_price else theme.down_rgb
    _draw_right_price_axis(
        draw=draw,
        width=width,
        x0=x0,
        x1=x1,
        y0=y0,
        y1=y1,
        hi_val=hi_val,
        lo_val=lo_val,
        last_val=last_bar.close_price,
        last_y=last_y,
        last_col=last_col,
        is_etf=is_etf,
        theme=theme,
        fonts=fonts,
        is_pixel=is_pixel,
    )
    if cost_price is not None:
        _draw_cost_overlay(
            draw, (x0, y0, x1, y1), cost_price, lo_val, hi_val, _to_y, theme, fonts["cjk_tiny"], is_pixel,
        )
    if markers:
        candles = {bar.bar_time: (bar, cx) for bar, cx in zip(visible, bar_x_list)}
        for marker in markers:
            if marker.anchor in candles:
                bar, cx = candles[marker.anchor]
                price = bar.low_price if marker.side == TradeSide.BUY else bar.high_price
                _draw_trade_badge(draw, cx, _to_y(price), marker, (x0, y0, x1, y1),
                                  theme, fonts["num_tiny"], is_pixel)


def _draw_cost_overlay(
    draw: object,
    box: tuple[int, int, int, int],
    cost: Decimal,
    low: Decimal,
    high: Decimal,
    price_y: Callable[[Decimal], int],
    theme: ThemePalette,
    font: object,
    is_pixel: bool,
) -> None:
    """在行情图上层标记持仓成本；越界只显示方向，不改变坐标范围。"""
    left, top, right, bottom = box
    if cost > high:
        label = "成本↑"
        label_y = top
    elif cost < low:
        label = "成本↓"
        label_y = bottom - 12
    else:
        label = "成本"
        line_y = price_y(cost)
        draw_dotted_hline(draw, left, right, line_y, theme.cost_line_rgb, step=5)
        label_y = max(top, min(bottom - 12, line_y - 12))

    label_x = left + 2
    label_width = measure_width(draw, label, font)
    draw.rectangle((label_x, label_y, label_x + label_width + 2, label_y + 11), fill=theme.bg_rgb)
    draw_text(draw, (label_x + 1, label_y), label, fill=theme.cost_line_rgb, font=font, is_pixel=is_pixel)


def _draw_right_price_axis(
    draw: object,
    width: int,
    x0: int,
    x1: int,
    y0: int,
    y1: int,
    hi_val: Decimal,
    lo_val: Decimal,
    last_val: Decimal,
    last_y: int,
    last_col: tuple[int, int, int],
    is_etf: bool,
    theme: ThemePalette,
    fonts: dict[str, object],
    is_pixel: bool,
    grid_ticks: list[tuple[Decimal, int]] | None = None,
) -> None:
    """分时逐条标注网格价格；K 线使用高低参考价。两者均单独标出可见末价。"""
    axis_x = x1 + 4
    if grid_ticks is None:
        format_price = _format_axis_price
        tag_top = max(y0 - 2, min(y1 - 10, last_y - 6))
        ticks = [(price, y) for price, y in ((hi_val, y0), (lo_val, y1)) if abs(y - last_y) > 12]
    else:
        format_price = _format_price
        tag_top = last_y - 6
        ticks = grid_ticks

    tag_box = (x1 + 2, tag_top, width - 2, tag_top + 12)
    price_font = fonts["num_tiny"]
    for price, y in ticks:
        label = format_price(price, is_etf)
        label_top = y - 5 if grid_ticks is not None else max(y0 - 4, y - 5)
        if grid_ticks is not None and _price_tag_overlaps_tick(y, label, price_font, last_y):
            continue
        draw_text(
            draw, (axis_x, label_top), label,
            fill=theme.muted_rgb, font=price_font, is_pixel=is_pixel,
        )
    draw_dotted_hline(draw, x0, x1, last_y, last_col, step=3)
    draw_pill(draw, tag_box, fill=last_col, is_pixel=is_pixel, radius=2)
    draw_centered_text(
        draw,
        tag_box,
        format_price(last_val, is_etf),
        fill=theme.bg_rgb,
        font=fonts["num_tiny"],
        is_pixel=is_pixel,
    )
