"""持仓协调服务（PortfolioService Facade）。

职责：
1. 作为账本读写、行情融合、只读快照发布的唯一权威协调入口；
2. 保证多线程（后台行情同步线程、Web 请求线程、UI 渲染线程）并发安全；
3. 对上只返回不可变 PortfolioSnapshot / Result，屏蔽底层持久化与领域内部可变状态。
边界：不直接发起网络请求（由 MarketSyncService 调用 update_quotes），不操作 UI 控件。
"""

from collections.abc import Sequence
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Callable
import json
import re
from secrets import token_hex
import threading
import time

from carputer_stock.config import OcrConfig, ocr_service_origin, save_ocr_config
from carputer_stock.domain.calculator import (
    add_watchlist_items,
    add_watchlist_items_to_groups,
    apply_trade_batch,
    calibrate_ledger_snapshot,
    compute_cleared_positions,
    compute_portfolio_snapshot,
    delete_watchlist_group,
    import_watchlist_groups,
    record_cash_transfer,
    record_trade,
    remove_watchlist_item,
    rollover_trading_day_if_needed,
    set_watchlist_item_groups,
    TradeUndoEntry,
    undo_trade_from_baseline,
    upsert_watchlist_group,
)
from carputer_stock.domain.fees import estimate_trade_fee
from carputer_stock.domain.market_hours import CHINA_TZ, MarketSessionState, now_china, resolve_effective_trading_date
from carputer_stock.domain.models import (
    ActivityLogItem,
    ActivityLogPage,
    ClearedPositionSummary,
    DailyPnlRecord,
    FeeBreakdown,
    FeeProfile,
    KlineBar,
    PortfolioLedger,
    PortfolioSnapshot,
    Quote,
    Result,
    RuntimeSettings,
    SyncHealthState,
    TradeRecord,
    TradeSide,
    TradeUndoFinancialView,
    TradeUndoPreview,
    WebMonitorConfig,
    ZERO,
    normalize_iso_date,
    to_decimal,
)
from carputer_stock.domain.pnl_calendar import (
    build_month_calendar_report,
    build_year_calendar_report,
    reconstruct_daily_pnl_records,
)
from carputer_stock.domain.symbol import SecurityType, infer_security_type, normalize_symbol
from carputer_stock.infra.broker_import import parse_broker_holdings_table
from carputer_stock.infra.ledger_store import LedgerStore, make_trade_signature, make_transfer_signature
from carputer_stock.infra.observability import MetricsRegistry, MetricsSnapshot, get_logger
from carputer_stock.infra.ocr_provider import (
    OcrProvider,
    OpenAICompatibleVisionOcrProvider,
    build_calibration_diff,
)
from carputer_stock.infra.sqlite_store import MAX_SQLITE_RECORD_ID, SqliteLedgerStore


_LOGGER = get_logger("service.portfolio")
SnapshotListener = Callable[[PortfolioSnapshot], None]
LedgerStoreLike = LedgerStore | SqliteLedgerStore
_UNDO_TOKEN_PATTERN = re.compile(r"[0-9a-f]{64}")


def _match_execution_time(recorded: list[str], clock: str) -> str | None:
    """优先匹配实际时刻；分钟精度可匹配同分钟秒值，未知时刻沿用日期/价量查重。"""
    if clock in recorded:
        return clock
    for candidate in recorded:
        if clock[:5] == candidate[:5] and min(len(clock), len(candidate)) == 5:
            return candidate
    if "" in recorded:
        return ""
    return recorded[0] if not clock and recorded else None


def _merge_quote_valuations(previous: Quote | None, incoming: Quote) -> Quote:
    """切备源（如新浪）缺失估值字段时保留同交易日已有有效估值，价格与涨跌始终用最新源。"""
    if previous is None:
        return incoming

    return Quote(
        symbol=incoming.symbol,
        name=incoming.name or previous.name,
        last_price=incoming.last_price,
        prev_close=incoming.prev_close,
        open_price=incoming.open_price,
        high_price=incoming.high_price,
        low_price=incoming.low_price,
        quote_time=incoming.quote_time,
        source=incoming.source,
        is_suspended=incoming.is_suspended,
        pe_dynamic=incoming.pe_dynamic if incoming.pe_dynamic is not None else previous.pe_dynamic,
        pe_static=incoming.pe_static if incoming.pe_static is not None else previous.pe_static,
        pe_ttm=incoming.pe_ttm if incoming.pe_ttm is not None else previous.pe_ttm,
        pb=incoming.pb if incoming.pb is not None else previous.pb,
        total_market_cap=(
            incoming.total_market_cap if incoming.total_market_cap is not None else previous.total_market_cap
        ),
        float_market_cap=(
            incoming.float_market_cap if incoming.float_market_cap is not None else previous.float_market_cap
        ),
        turnover_rate=incoming.turnover_rate if incoming.turnover_rate is not None else previous.turnover_rate,
        amplitude=incoming.amplitude if incoming.amplitude is not None else previous.amplitude,
        volume_lots=incoming.volume_lots if incoming.volume_lots is not None else previous.volume_lots,
        amount_wan=incoming.amount_wan if incoming.amount_wan is not None else previous.amount_wan,
        limit_up_price=incoming.limit_up_price if incoming.limit_up_price is not None else previous.limit_up_price,
        limit_down_price=(
            incoming.limit_down_price if incoming.limit_down_price is not None else previous.limit_down_price
        ),
    )


class PortfolioService:
    """线程安全的持仓管理与快照发布协调服务。

    线程安全：所有公共方法均可从任意线程（UI / Web / 后台行情轮询）并发安全调用。
    """

    def __init__(
        self,
        store: LedgerStoreLike,
        metrics: MetricsRegistry,
        ocr_provider: OcrProvider | None = None,
        ocr_config: OcrConfig | None = None,
        config_path: Path | None = None,
        clock: Callable[[], datetime] = now_china,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._metrics = metrics
        self._ocr_config: OcrConfig = ocr_config or OcrConfig()
        self._config_path = config_path
        self._ocr_provider = ocr_provider
        if self._ocr_provider is None and self._ocr_config.is_configured:
            self._ocr_provider = OpenAICompatibleVisionOcrProvider(self._ocr_config)
        self._clock = clock
        self._monotonic = monotonic_clock

        self._lock = threading.RLock()
        self._trade_revision = 0
        self._undo_generation = token_hex(16)
        self._ledger: PortfolioLedger = self._store.load()
        self._quotes: dict[str, Quote] = {}
        self._sync_health: SyncHealthState = SyncHealthState.INIT
        self._active_source: str = ""
        self._last_quote_monotonic: float | None = None
        self._last_error: str = ""
        self._last_persisted_daily_pnl_sig: tuple[str, Decimal, Decimal, Decimal, Decimal] | None = None
        self._listeners: list[SnapshotListener] = []
        self._cached_snapshot: PortfolioSnapshot = self._rebuild_snapshot_locked()

    def subscribe_snapshot(self, listener: SnapshotListener) -> None:
        """注册快照变更监听器（用于在持仓或行情更新后通知上层刷新）。"""
        with self._lock:
            self._listeners.append(listener)

    def get_snapshot(self) -> PortfolioSnapshot:
        """获取最新只读持仓快照（UI 渲染帧调用，零 IO、零网络）。"""
        with self._lock:
            stale_seconds = self._compute_stale_seconds_locked()
            if abs(stale_seconds - self._cached_snapshot.stale_seconds) >= 1.0:
                self._cached_snapshot = self._rebuild_snapshot_locked()

            return self._cached_snapshot

    def get_tracked_symbols(self) -> list[str]:
        """返回需要拉取行情的全部标准代码（合并持仓股、当日清仓股与自选股并去重）。

        说明：当日已清仓但有昨仓（prev_close_quantity > 0）的标的仍需拉取昨收价，
        否则当日盈亏会因缺少昨收价而错误回退到持仓均价。
        """
        with self._lock:
            ordered_symbols: list[str] = []
            seen: set[str] = set()
            for position in self._ledger.positions:
                if (position.quantity > 0 or position.prev_close_quantity > 0) and position.symbol not in seen:
                    seen.add(position.symbol)
                    ordered_symbols.append(position.symbol)

            for group in self._ledger.watchlist_groups:
                for item in group.items:
                    if item.symbol not in seen:
                        seen.add(item.symbol)
                        ordered_symbols.append(item.symbol)

            for preset in self._ledger.web_monitor_config.presets:
                for tile in preset.tiles:
                    if tile.symbol not in seen:
                        seen.add(tile.symbol)
                        ordered_symbols.append(tile.symbol)

            return ordered_symbols

    def get_ledger_dict(self) -> dict[str, object]:
        """返回账本当前状态的只读字典副本（供 Web 表单回显）。"""
        with self._lock:
            return deepcopy(self._ledger.to_dict())

    def get_metrics(self) -> MetricsSnapshot:
        """返回可观测指标快照。"""
        return self._metrics.snapshot()

    def get_quote(self, raw_symbol: str) -> Quote | None:
        """返回指定标准代码的最新实时行情与估值快照（零网络 IO）。"""
        try:
            symbol = normalize_symbol(raw_symbol)
        except ValueError:
            return None

        with self._lock:
            return self._quotes.get(symbol)

    def get_trade_revision(self) -> int:
        """流水写入或替换后递增，供图表缓存判断是否需要重新查询成交。"""
        with self._lock:
            return self._trade_revision

    def get_chart_trades(self, symbol: str, first_day: str, last_day: str) -> list[TradeRecord]:
        """读取一只证券在图表覆盖日期内的实际成交，包括已经清仓的标的。"""
        with self._lock:
            if first_day == last_day == self._ledger.trading_date:
                return [trade for trade in self._ledger.intraday_trades if trade.symbol == symbol]
            return self._store.get_chart_trades(self._ledger, symbol, first_day, last_day)

    def get_position_avg_cost(self, raw_symbol: str) -> Decimal | None:
        """若当前持有该标的，返回其移动加权平均成本价；未持仓返回 None。"""
        try:
            symbol = normalize_symbol(raw_symbol)
        except ValueError:
            return None

        with self._lock:
            for pos in self._ledger.positions:
                if pos.symbol == symbol and pos.quantity > 0:
                    return pos.avg_cost_price

        return None

    def get_symbol_display_name(self, raw_symbol: str) -> str:
        """按实时行情 > 持仓 > 自选优先级返回标的中文简称。"""
        try:
            symbol = normalize_symbol(raw_symbol)
        except ValueError:
            return str(raw_symbol).strip()

        with self._lock:
            name_map = self._build_symbol_name_map_locked()
            return name_map.get(symbol, symbol)

    def estimate_fee_for_input(
        self,
        raw_symbol: str,
        side_str: str,
        quantity: int,
        price_raw: object,
        security_type_str: str = "",
    ) -> Result[FeeBreakdown]:
        """根据当前账本费率模板实时预估单笔买卖税费明细。"""
        try:
            symbol = normalize_symbol(raw_symbol)
            side = TradeSide(side_str.strip().upper())
            price = to_decimal(price_raw, "price")
            if security_type_str.strip():
                sec_type = SecurityType(security_type_str.strip().upper())
            else:
                sec_type = infer_security_type(symbol)

            with self._lock:
                fee_profile = self._ledger.fee_profile

            breakdown = estimate_trade_fee(
                price=price,
                quantity=int(quantity),
                side=side,
                security_type=sec_type,
                fee_profile=fee_profile,
            )
            return Result.success(breakdown)
        except (ValueError, TypeError) as exc:
            return Result.failure("INVALID_FEE_INPUT", str(exc))

    def record_trade(
        self,
        raw_symbol: str,
        side_str: str,
        quantity: int,
        price_raw: object,
        name: str = "",
        security_type_str: str = "",
        fee_override_raw: object | None = None,
        execution_time: str = "",
    ) -> Result[TradeRecord]:
        """记录一笔买入或卖出成交并原子落盘，随后刷新快照。"""
        try:
            side = TradeSide(side_str.strip().upper())
            price = to_decimal(price_raw, "price")
            if isinstance(quantity, bool) or not isinstance(quantity, int):
                raise ValueError("成交股数必须为整数")

            sec_type: SecurityType | None = None
            if security_type_str.strip():
                sec_type = SecurityType(security_type_str.strip().upper())

            fee_override: Decimal | None = None
            if fee_override_raw is not None and str(fee_override_raw).strip() != "":
                fee_override = to_decimal(fee_override_raw, "fee_override")
        except (ValueError, TypeError) as exc:
            return Result.failure("INVALID_TRADE_INPUT", str(exc))

        with self._lock:
            now_dt = self._clock()
            self._rollover_if_needed_locked(now_dt)
            resolved_name = name.strip()
            if not resolved_name:
                try:
                    norm_sym = normalize_symbol(raw_symbol)
                    quote = self._quotes.get(norm_sym)
                    if quote is not None and quote.name:
                        resolved_name = quote.name
                except ValueError:
                    pass

            try:
                updated_ledger, trade = record_trade(
                    ledger=self._ledger,
                    raw_symbol=raw_symbol,
                    side=side,
                    quantity=quantity,
                    price=price,
                    current_time=now_dt,
                    name=resolved_name,
                    security_type=sec_type,
                    fee_override=fee_override,
                    execution_time=execution_time,
                )
            except ValueError as exc:
                return Result.failure("TRADE_REJECTED", str(exc))

            if isinstance(self._store, SqliteLedgerStore):
                self._store.commit_trade(updated_ledger, trade, baseline=self._ledger, security_type_input=sec_type)
            else:
                self._store.commit_trade(updated_ledger, trade)
            self._trade_revision += 1
            self._ledger = updated_ledger
            self._cached_snapshot = self._rebuild_snapshot_locked()
            self._maybe_persist_daily_pnl_locked(self._cached_snapshot)
            snapshot = self._cached_snapshot

        self._notify_listeners(snapshot)
        _LOGGER.info("已记录成交: %s %s %d股 @ %s", trade.side.value, trade.symbol, trade.quantity, str(trade.price))
        return Result.success(trade)

    def undo_trade(
        self, record_id: int, undo_token: str, confirmation_token: str | None = None,
    ) -> Result[PortfolioSnapshot | TradeUndoPreview]:
        """预览同日成交撤销，或用确认指纹提交，再同步快照与图表版本。"""
        if not isinstance(self._store, SqliteLedgerStore):
            return Result.failure("TRADE_UNDO_UNSUPPORTED", "当前账本类型不支持单笔撤销")
        invalid_confirmation = confirmation_token is not None and (
            not isinstance(confirmation_token, str) or not _UNDO_TOKEN_PATTERN.fullmatch(confirmation_token)
        )
        if (
            isinstance(record_id, bool) or not isinstance(record_id, int)
            or not 1 <= record_id <= MAX_SQLITE_RECORD_ID
            or not isinstance(undo_token, str) or not _UNDO_TOKEN_PATTERN.fullmatch(undo_token)
            or invalid_confirmation
        ):
            return Result.failure("INVALID_TRADE_UNDO", "成交标识无效，请刷新流水")

        with self._lock:
            now_dt = self._clock()
            if self._ledger.trading_date != resolve_effective_trading_date(now_dt).isoformat():
                return Result.failure("TRADE_UNDO_REJECTED", "当前账本已跨交易日，无法安全撤销")

            def replay(
                baseline: PortfolioLedger, entries: Sequence[TradeUndoEntry], target_index: int,
            ) -> PortfolioLedger:
                return undo_trade_from_baseline(self._ledger, baseline, entries, target_index, now_dt)

            try:
                if confirmation_token is None:
                    review = self._store.preview_trade_undo(
                        self._ledger, record_id, undo_token, self._undo_generation, replay,
                    )
                    symbol = review.target.symbol
                    return Result.success(TradeUndoPreview(
                        from_backup=review.from_backup,
                        confirmation_token=review.confirmation_token,
                        before=self._trade_undo_financial_view(self._ledger, symbol),
                        after=self._trade_undo_financial_view(review.updated, symbol),
                    ))
                self._ledger = self._store.undo_trade(
                    self._ledger, record_id, undo_token, self._undo_generation, confirmation_token, replay,
                )
            except ValueError as exc:
                return Result.failure("TRADE_UNDO_REJECTED", str(exc))
            except OSError:
                if confirmation_token is None:
                    return Result.failure("TRADE_UNDO_READ_FAILED", "未能读取撤销预览")
                return Result.failure("TRADE_UNDO_SAVE_FAILED", "未能保存撤销，账本未修改")

            self._trade_revision += 1
            self._cached_snapshot = self._rebuild_snapshot_locked()
            self._maybe_persist_daily_pnl_locked(self._cached_snapshot)
            snapshot = self._cached_snapshot

        self._notify_listeners(snapshot)
        _LOGGER.info("已撤销单笔成交")
        return Result.success(snapshot)

    @staticmethod
    def _trade_undo_financial_view(ledger: PortfolioLedger, symbol: str) -> TradeUndoFinancialView:
        """只暴露当前标的和账户可用现金，用于用户核对单笔撤销。"""
        position = next((item for item in ledger.positions if item.symbol == symbol), None)
        return TradeUndoFinancialView(
            cash_available=ledger.account.cash_available,
            quantity=position.quantity if position is not None else 0,
            avg_cost_price=position.avg_cost_price if position is not None else None,
            realized_pnl_cum=position.realized_pnl_cum if position is not None else Decimal("0"),
        )

    def record_cash_transfer(self, amount_raw: object, note: str = "") -> Result[PortfolioSnapshot]:
        """记录银证转入或转出并原子落盘。"""
        try:
            amount = to_decimal(amount_raw, "amount")
        except ValueError as exc:
            return Result.failure("INVALID_AMOUNT", str(exc))

        with self._lock:
            now_dt = self._clock()
            self._rollover_if_needed_locked(now_dt)
            try:
                updated_ledger = record_cash_transfer(
                    self._ledger,
                    amount,
                    now_dt,
                    quotes=self._quotes,
                    note=note,
                )
            except ValueError as exc:
                return Result.failure("TRANSFER_REJECTED", str(exc))

            transfer_record = updated_ledger.cash_transfers[-1]
            if self._store.keeps_history_external:
                updated_ledger.cash_transfers = []

            self._store.commit_cash_transfer(updated_ledger, transfer_record)
            self._ledger = updated_ledger
            self._cached_snapshot = self._rebuild_snapshot_locked()
            self._maybe_persist_daily_pnl_locked(self._cached_snapshot)
            snapshot = self._cached_snapshot

        self._notify_listeners(snapshot)
        _LOGGER.info("已记录银证转账: %s", str(amount))
        return Result.success(snapshot)

    def calibrate_snapshot(
        self,
        cash_available_raw: object,
        cash_frozen_raw: object,
        positions_input: list[dict[str, object]],
        prev_close_total_asset_raw: object | None = None,
    ) -> Result[PortfolioSnapshot]:
        """按用户核对后的持仓和资金快照批量校准账本并落盘。"""
        try:
            cash_available = to_decimal(cash_available_raw, "cash_available")
            cash_frozen = to_decimal(cash_frozen_raw, "cash_frozen")
            prev_close_total: Decimal | None = None
            if prev_close_total_asset_raw is not None and str(prev_close_total_asset_raw).strip() != "":
                prev_close_total = to_decimal(prev_close_total_asset_raw, "prev_close_total_asset")
        except ValueError as exc:
            return Result.failure("INVALID_CALIBRATION_INPUT", str(exc))

        with self._lock:
            now_dt = self._clock()
            try:
                updated_ledger = calibrate_ledger_snapshot(
                    ledger=self._ledger,
                    cash_available=cash_available,
                    cash_frozen=cash_frozen,
                    positions_input=positions_input,
                    current_time=now_dt,
                    prev_close_total_asset=prev_close_total,
                )
            except (ValueError, ArithmeticError) as exc:
                return Result.failure("CALIBRATION_REJECTED", str(exc))

            snapshot = self._commit_ledger_locked(updated_ledger, close_undo_range=True)
            self._maybe_persist_daily_pnl_locked(snapshot)

        self._notify_listeners(snapshot)
        _LOGGER.info("已完成持仓快照校准，当前持仓数=%d", len(snapshot.positions))
        return Result.success(snapshot)

    def get_runtime_settings(self) -> RuntimeSettings:
        """返回当前生效的运行策略设置（轮询频率与可选背光接管）。"""
        with self._lock:
            return self._ledger.runtime_settings

    def update_runtime_settings(self, raw_settings: dict[str, object]) -> Result[RuntimeSettings]:
        """校验并更新运行策略设置（支持局部字段增量更新），原子落盘后立即生效。"""
        with self._lock:
            merged_raw: dict[str, object] = dict(self._ledger.runtime_settings.to_dict())
            merged_raw.update(raw_settings)
            try:
                new_settings = RuntimeSettings.from_dict(merged_raw)
            except ValueError as exc:
                return Result.failure("INVALID_RUNTIME_SETTINGS", str(exc))

            updated_ledger = deepcopy(self._ledger)
            updated_ledger.runtime_settings = new_settings
            updated_ledger.updated_at = self._clock().isoformat(timespec="seconds")
            snapshot = self._commit_ledger_locked(updated_ledger)

        self._notify_listeners(snapshot)
        _LOGGER.info(
            "已更新运行设置: poll=%ss idle=%ss ui_style=%s backlight_takeover=%s "
            "screen_off_idle=%ss keep_on=%s zeropower_takeover=%s",
            str(new_settings.trading_poll_seconds),
            str(new_settings.idle_poll_seconds),
            new_settings.ui_style,
            str(new_settings.backlight_takeover),
            str(new_settings.screen_off_idle_seconds),
            str(new_settings.screen_schedule_keep_on),
            str(new_settings.zeropower_takeover),
        )
        return Result.success(new_settings)

    def get_web_monitor_config(self) -> WebMonitorConfig:
        """返回服务端持久化的 Web 监控墙方案与主题配置只读契约。"""
        with self._lock:
            return self._ledger.web_monitor_config

    def update_web_monitor_config(self, raw_config: dict[str, object]) -> Result[WebMonitorConfig]:
        """校验并更新 Web 监控墙方案与宽屏风格（支持局部增量合并），原子落盘后多端同步。"""
        with self._lock:
            current = self._ledger.web_monitor_config
            try:
                if "preset_reorder" in raw_config:
                    if len(raw_config) != 1:
                        raise ValueError("卡片排序须单独提交")
                    new_config = current.with_preset_order(raw_config["preset_reorder"])
                else:
                    updates = dict(raw_config)
                    preserve_order = updates.pop("preserve_tile_order", False)
                    if not isinstance(preserve_order, bool):
                        raise ValueError("preserve_tile_order 必须为布尔值")
                    new_config = current.with_updates(updates, preserve_tile_order=preserve_order)
            except ValueError as exc:
                return Result.failure("INVALID_MONITOR_CONFIG", str(exc))

            updated_ledger = deepcopy(self._ledger)
            updated_ledger.web_monitor_config = new_config
            updated_ledger.updated_at = self._clock().isoformat(timespec="seconds")
            snapshot = self._commit_ledger_locked(updated_ledger)

        self._notify_listeners(snapshot)
        _LOGGER.info(
            "已更新 Web 监控墙配置: active=%s theme=%s presets=%d",
            new_config.active_preset_id,
            new_config.web_theme,
            len(new_config.presets),
        )
        return Result.success(new_config)

    def update_fee_profile(self, raw_profile: dict[str, object]) -> Result[FeeProfile]:
        """更新券商费率模板并原子落盘。"""
        try:
            new_profile = FeeProfile.from_dict(raw_profile)
        except ValueError as exc:
            return Result.failure("INVALID_FEE_PROFILE", str(exc))

        with self._lock:
            updated_ledger = deepcopy(self._ledger)
            updated_ledger.fee_profile = new_profile
            updated_ledger.updated_at = self._clock().isoformat(timespec="seconds")
            snapshot = self._commit_ledger_locked(updated_ledger)

        self._notify_listeners(snapshot)
        _LOGGER.info("已更新费率模板: stock_rate=%s", str(new_profile.stock_commission_rate))
        return Result.success(new_profile)

    def export_ledger_json(self) -> str:
        """导出完整账本 JSON 文本（含全部买卖与银证转账历史）。"""
        with self._lock:
            return self._store.export_json_text(self._ledger)

    def import_ledger_json(self, json_text: str) -> Result[PortfolioSnapshot]:
        """校验并导入完整账本 JSON 备份。"""
        try:
            imported_ledger = self._store.parse_json_text(json_text)
        except (ValueError, KeyError) as exc:
            return Result.failure("INVALID_LEDGER_JSON", str(exc))

        with self._lock:
            hot_ledger = self._store.replace_from_ledger(imported_ledger)
            self._trade_revision += 1
            self._undo_generation = token_hex(16)
            self._ledger = hot_ledger
            self._cached_snapshot = self._rebuild_snapshot_locked()
            snapshot = self._cached_snapshot

        self._notify_listeners(snapshot)
        _LOGGER.info("已导入完整账本备份，持仓数=%d", len(snapshot.positions))
        return Result.success(snapshot)

    def supports_db_backup(self) -> bool:
        """返回当前存储后端是否支持单文件 SQLite .db 备份导出与恢复。"""
        return self._store.keeps_history_external

    def export_db_bytes(self) -> Result[bytes]:
        """导出独立一致的单文件 SQLite .db 备份字节流。"""
        with self._lock:
            try:
                db_bytes = self._store.export_db_bytes()
            except (OSError, ValueError) as exc:
                return Result.failure("DB_EXPORT_FAILED", str(exc))

        if db_bytes is None:
            return Result.failure("DB_BACKUP_UNSUPPORTED", "当前存储模式不支持导出 SQLite .db 备份")

        return Result.success(db_bytes)

    def import_db_bytes(self, raw_bytes: bytes) -> Result[PortfolioSnapshot]:
        """校验并从上传的 SQLite .db 备份原子恢复账本与全部历史流水。"""
        with self._lock:
            try:
                hot_ledger = self._store.restore_db_bytes(raw_bytes)
            except (OSError, ValueError) as exc:
                return Result.failure("INVALID_DB_BACKUP", str(exc))

            self._trade_revision += 1
            self._undo_generation = token_hex(16)
            self._ledger = hot_ledger
            self._cached_snapshot = self._rebuild_snapshot_locked()
            snapshot = self._cached_snapshot

        self._notify_listeners(snapshot)
        _LOGGER.info("已从 SQLite .db 备份恢复账本，持仓数=%d", len(snapshot.positions))
        return Result.success(snapshot)

    def query_activity_log(
        self,
        page: int = 1,
        page_size: int = 25,
        action_filter: str = "",
        symbol_filter: str = "",
        date_from: str = "",
        date_to: str = "",
    ) -> ActivityLogPage:
        """按条件分页查询买卖成交与银证转账联合流水（按时间倒序）。"""
        with self._lock:
            raw_page = self._store.query_activity_log(
                ledger=self._ledger,
                page=page,
                page_size=page_size,
                action_filter=action_filter,
                symbol_filter=symbol_filter,
                date_from=date_from,
                date_to=date_to,
                undo_generation=self._undo_generation,
            )
            name_map = self._build_symbol_name_map_locked()

        enriched_items: list[ActivityLogItem] = []
        for item in raw_page.items:
            if item.record_type == "TRADE" and (not item.name or item.name == item.symbol):
                known_name = name_map.get(item.symbol, "")
                if known_name and known_name != item.symbol:
                    item = replace(item, name=known_name)
            enriched_items.append(item)

        return ActivityLogPage(
            items=tuple(enriched_items),
            total=raw_page.total,
            page=raw_page.page,
            page_size=raw_page.page_size,
        )

    def get_cleared_positions(self) -> tuple[ClearedPositionSummary, ...]:
        """返回历史已清仓（当前未持有）标的的聚合复盘统计列表（按最近清仓日期倒序）。"""
        with self._lock:
            all_trades, archived_positions = self._store.load_all_trades_and_archived(self._ledger)
            positions_copy = list(self._ledger.positions)
            name_map = self._build_symbol_name_map_locked()

        return compute_cleared_positions(
            trades=all_trades,
            current_positions=positions_copy,
            archived_positions=archived_positions,
            name_map=name_map,
        )

    def get_pnl_calendar(
        self,
        view: str = "month",
        year: int | None = None,
        month: int | None = None,
    ) -> Result[dict[str, object]]:
        """返回月度或年度交易日收益日历（历史落盘记录 + 当日实时快照叠层）。"""
        clean_view = (view or "month").strip().lower()
        if clean_view not in ("month", "year"):
            return Result.failure("INVALID_CALENDAR_VIEW", "view 参数仅支持 month 或 year")

        with self._lock:
            snapshot = self._cached_snapshot
            now_dt = self._clock()
            effective_today = snapshot.trading_date or resolve_effective_trading_date(now_dt).isoformat()
            default_year = int(effective_today[:4])
            default_month = int(effective_today[5:7])
            target_year = default_year if year is None else year
            target_month = default_month if month is None else month

            if not (2000 <= target_year <= 2100):
                return Result.failure("INVALID_CALENDAR_YEAR", "年份须在 2000~2100 之间")
            if clean_view == "month" and not (1 <= target_month <= 12):
                return Result.failure("INVALID_CALENDAR_MONTH", "月份须在 1~12 之间")

            if clean_view == "month":
                date_from = f"{target_year:04d}-{target_month:02d}-01"
                date_to = f"{target_year:04d}-{target_month:02d}-31"
            else:
                date_from = f"{target_year:04d}-01-01"
                date_to = f"{target_year:04d}-12-31"

            stored_records = self._store.query_daily_pnl_records(
                self._ledger,
                date_from=date_from,
                date_to=date_to,
            )
            available_years = self._store.get_daily_pnl_years(self._ledger)
            records_by_date = {record.trading_date: record for record in stored_records}

            if date_from <= effective_today <= date_to:
                existing_today = records_by_date.get(effective_today)
                should_overlay_live = (
                    existing_today is None or existing_today.source != "manual"
                ) and (
                    self._last_quote_monotonic is not None
                    or (existing_today is None and snapshot.daily_pnl != ZERO)
                )
                if should_overlay_live:
                    records_by_date[effective_today] = self._build_daily_pnl_record_from_snapshot_locked(
                        snapshot=snapshot,
                        source="live",
                        note=existing_today.note if existing_today is not None else "",
                    )

            merged_records = [records_by_date[key] for key in sorted(records_by_date)]
            years_with_today = sorted({*available_years, default_year})

        if clean_view == "month":
            report = build_month_calendar_report(
                year=target_year,
                month=target_month,
                records=merged_records,
                today_date=effective_today,
                available_years=years_with_today,
            )
        else:
            report = build_year_calendar_report(
                year=target_year,
                records=merged_records,
                today_date=effective_today,
                available_years=years_with_today,
            )

        return Result.success(report)

    def upsert_daily_pnl_record(
        self,
        trading_date_raw: object,
        daily_pnl_raw: object,
        daily_pnl_rate_raw: object | None = None,
        total_asset_raw: object | None = None,
        prev_close_total_asset_raw: object | None = None,
        net_cash_transfer_raw: object | None = None,
        note: str = "",
    ) -> Result[DailyPnlRecord]:
        """手动补录或校准单个交易日的盈亏金额与收益率并原子落盘。"""
        try:
            trading_date = normalize_iso_date(trading_date_raw, "trading_date")
            daily_pnl = to_decimal(daily_pnl_raw, "daily_pnl")
            total_asset = (
                to_decimal(total_asset_raw, "total_asset")
                if total_asset_raw is not None and str(total_asset_raw).strip() != ""
                else ZERO
            )
            prev_close_asset = (
                to_decimal(prev_close_total_asset_raw, "prev_close_total_asset")
                if prev_close_total_asset_raw is not None and str(prev_close_total_asset_raw).strip() != ""
                else ZERO
            )
            net_transfer = (
                to_decimal(net_cash_transfer_raw, "net_cash_transfer")
                if net_cash_transfer_raw is not None and str(net_cash_transfer_raw).strip() != ""
                else ZERO
            )

            if daily_pnl_rate_raw is not None and str(daily_pnl_rate_raw).strip() != "":
                daily_pnl_rate = to_decimal(daily_pnl_rate_raw, "daily_pnl_rate")
            else:
                denom = prev_close_asset + max(ZERO, net_transfer)
                daily_pnl_rate = (daily_pnl / denom) if denom > ZERO else ZERO

            if daily_pnl_rate < Decimal("-1") or daily_pnl_rate > Decimal("100"):
                raise ValueError("当日收益率超出合理范围（-100% ~ +10000%）")

            now_iso = self._clock().isoformat(timespec="seconds")
            record = DailyPnlRecord.from_dict(
                {
                    "trading_date": trading_date,
                    "daily_pnl": daily_pnl,
                    "daily_pnl_rate": daily_pnl_rate,
                    "total_asset": total_asset,
                    "prev_close_total_asset": prev_close_asset,
                    "net_cash_transfer": net_transfer,
                    "source": "manual",
                    "note": str(note or "").strip(),
                    "updated_at": now_iso,
                }
            )
        except (ValueError, TypeError) as exc:
            return Result.failure("INVALID_DAILY_PNL", str(exc))

        with self._lock:
            try:
                self._store.upsert_daily_pnl_record(self._ledger, record)
            except OSError as exc:
                return Result.failure("DAILY_PNL_SAVE_FAILED", str(exc))
            if trading_date == self._ledger.trading_date:
                self._last_persisted_daily_pnl_sig = None

        _LOGGER.info("已手动记录交易日盈亏: %s pnl=%s rate=%s", trading_date, str(record.daily_pnl), str(record.daily_pnl_rate))
        return Result.success(record)

    def delete_daily_pnl_record(self, trading_date_raw: object) -> Result[bool]:
        """删除指定交易日的每日盈亏持久化记录。"""
        try:
            trading_date = normalize_iso_date(trading_date_raw, "trading_date")
        except ValueError as exc:
            return Result.failure("INVALID_DAILY_PNL_DATE", str(exc))

        with self._lock:
            try:
                deleted = self._store.delete_daily_pnl_record(self._ledger, trading_date)
            except OSError as exc:
                return Result.failure("DAILY_PNL_DELETE_FAILED", str(exc))
            if trading_date == self._ledger.trading_date:
                self._last_persisted_daily_pnl_sig = None

        return Result.success(deleted)

    def backfill_daily_pnl_from_history(
        self,
        kline_loader: Callable[[str], Sequence[KlineBar]],
        overwrite_existing: bool = False,
    ) -> Result[dict[str, object]]:
        """结合历史成交/转账流水与各标的日 K 线收盘价，倒推回填历史交易日每日盈亏。

        线程安全：日 K 线拉取在锁外执行，避免阻塞行情同步与快照读取。
        """
        with self._lock:
            all_trades, _ = self._store.load_all_trades_and_transfers(self._ledger)
            symbols = sorted(
                {
                    *(pos.symbol for pos in self._ledger.positions if pos.quantity > 0),
                    *(trade.symbol for trade in all_trades if trade.symbol),
                }
            )

        kline_bars_by_symbol: dict[str, Sequence[KlineBar]] = {}
        fetch_warnings: list[str] = []
        for symbol in symbols:
            try:
                bars = tuple(kline_loader(symbol))
            except Exception as exc:
                _LOGGER.warning("回填历史收益拉取日 K 失败(%s): %s", symbol, str(exc))
                fetch_warnings.append(f"{symbol} 日 K 获取失败，可能影响部分交易日回填")
                continue
            if bars:
                kline_bars_by_symbol[symbol] = bars

        with self._lock:
            now_dt = self._clock()
            today_date = self._ledger.trading_date or resolve_effective_trading_date(now_dt).isoformat()
            all_trades, all_transfers = self._store.load_all_trades_and_transfers(self._ledger)
            existing_list = self._store.query_daily_pnl_records(self._ledger)
            existing_map = {item.trading_date: item for item in existing_list}

            generated, skipped_existing, calc_warnings = reconstruct_daily_pnl_records(
                current_ledger=self._ledger,
                all_trades=all_trades,
                all_transfers=all_transfers,
                kline_bars_by_symbol=kline_bars_by_symbol,
                exclude_date=today_date,
                updated_at=now_dt.isoformat(timespec="seconds"),
                existing_records=existing_map,
                overwrite_existing=overwrite_existing,
            )
            if generated:
                try:
                    self._store.upsert_daily_pnl_records(self._ledger, generated)
                except OSError as exc:
                    return Result.failure("DAILY_PNL_BACKFILL_SAVE_FAILED", str(exc))

        all_warnings = [*fetch_warnings, *calc_warnings]
        _LOGGER.info(
            "已完成历史每日盈亏回填: 新增/更新=%d 跳过已有=%d 涉及标的=%d",
            len(generated),
            skipped_existing,
            len(symbols),
        )
        return Result.success(
            {
                "filled_count": len(generated),
                "skipped_count": skipped_existing,
                "symbols_queried": len(symbols),
                "warnings": all_warnings,
            }
        )

    def parse_broker_export_draft(self, raw_bytes: bytes) -> Result[dict[str, object]]:
        """解析长江证券汇智版/同花顺持仓导出表，返回草稿与 Diff 供人工确认。"""
        try:
            draft = parse_broker_holdings_table(raw_bytes)
        except ValueError as exc:
            return Result.failure("BROKER_IMPORT_PARSE_ERROR", str(exc))

        draft_positions: list[dict[str, object]] = [
            {
                "symbol": item.symbol,
                "name": item.name,
                "security_type": item.security_type,
                "quantity": item.quantity,
                "avg_cost_price": str(item.avg_cost_price),
            }
            for item in draft.positions
        ]

        with self._lock:
            diff_items = build_calibration_diff(self._ledger, draft_positions)
            current_cash = str(self._ledger.account.cash_available)

        return Result.success(
            {
                "detected_encoding": draft.detected_encoding,
                "cash_available": current_cash,
                "positions": draft_positions,
                "warnings": list(draft.warnings),
                "diff": [item.__dict__ for item in diff_items],
            }
        )

    def get_ocr_public_config(self) -> dict[str, object]:
        """返回脱敏后的 AI 视觉接口配置（不暴露明文 API Key）。"""
        with self._lock:
            return self._ocr_config.to_public_dict()

    def update_ocr_config(self, raw_data: dict[str, object]) -> Result[dict[str, object]]:
        """校验、持久化并热更新 AI 视觉解析（OpenRouter / 兼容 API）配置。"""
        endpoint_url = str(raw_data.get("endpoint_url", "")).strip()
        model = str(raw_data.get("model", "")).strip() or "google/gemini-2.5-flash"
        raw_api_key = str(raw_data.get("api_key", "")).strip()
        raw_timeout = raw_data.get("timeout_seconds", 30.0)

        try:
            timeout_val = float(to_decimal(raw_timeout, "timeout_seconds"))
        except ValueError as exc:
            return Result.failure("INVALID_OCR_CONFIG", str(exc))

        if timeout_val < 5.0 or timeout_val > 120.0:
            return Result.failure("INVALID_OCR_CONFIG", "OCR 超时须在 5~120 秒之间")

        origin = ocr_service_origin(endpoint_url)
        if endpoint_url and origin is None:
            return Result.failure("INVALID_OCR_CONFIG", "请填写带主机名的 HTTP(S) 地址，密钥请填在 API Key 栏")

        with self._lock:
            resolved_key = raw_api_key if origin is not None else ""
            if not resolved_key and origin is not None and origin == ocr_service_origin(self._ocr_config.endpoint_url):
                resolved_key = self._ocr_config.api_key
            new_config = OcrConfig(
                endpoint_url=endpoint_url,
                api_key=resolved_key,
                model=model,
                timeout_seconds=timeout_val,
                local_preset_endpoint=self._ocr_config.local_preset_endpoint,
            )
            if self._config_path is not None:
                try:
                    save_ocr_config(self._config_path, new_config)
                except OSError as exc:
                    return Result.failure("OCR_CONFIG_SAVE_FAILED", str(exc))

            self._ocr_config = new_config
            self._ocr_provider = OpenAICompatibleVisionOcrProvider(new_config) if new_config.is_configured else None
            public_view = new_config.to_public_dict()

        _LOGGER.info("已更新 AI 视觉配置，端点已配置=%s", new_config.is_configured)
        return Result.success(public_view)

    def apply_trade_batch(
        self,
        entries: list[dict[str, object]],
        reset_ledger: bool = False,
        final_cash_raw: object | None = None,
    ) -> Result[PortfolioSnapshot]:
        """批量应用经用户确认的流水记录（转账/买入/卖出）并原子落盘。"""
        final_cash: Decimal | None = None
        if final_cash_raw is not None and str(final_cash_raw).strip() != "":
            try:
                final_cash = to_decimal(final_cash_raw, "final_cash_balance")
            except ValueError as exc:
                return Result.failure("INVALID_BATCH_INPUT", str(exc))

        with self._lock:
            now_dt = self._clock()
            self._rollover_if_needed_locked(now_dt)
            old_intra_len = len(self._ledger.intraday_trades)
            old_hist_len = len(self._ledger.trade_history)
            old_transfer_len = len(self._ledger.cash_transfers)
            try:
                updated_ledger = apply_trade_batch(
                    ledger=self._ledger,
                    entries=entries,
                    current_time=now_dt,
                    reset_ledger=reset_ledger,
                    final_cash_override=final_cash,
                )
            except (ValueError, ArithmeticError) as exc:
                return Result.failure("TRADE_BATCH_REJECTED", str(exc))

            if reset_ledger:
                new_trades = [*updated_ledger.trade_history, *updated_ledger.intraday_trades]
                new_transfers = list(updated_ledger.cash_transfers)
            else:
                new_trades = [
                    *updated_ledger.trade_history[old_hist_len:],
                    *updated_ledger.intraday_trades[old_intra_len:],
                ]
                new_transfers = list(updated_ledger.cash_transfers[old_transfer_len:])

            if self._store.keeps_history_external:
                updated_ledger.trade_history = []
                updated_ledger.cash_transfers = []

            self._store.commit_batch(
                updated_ledger,
                new_trades=new_trades,
                new_transfers=new_transfers,
                replace_all_history=reset_ledger,
            )
            self._trade_revision += 1
            self._ledger = updated_ledger
            self._cached_snapshot = self._rebuild_snapshot_locked()
            self._maybe_persist_daily_pnl_locked(self._cached_snapshot)
            snapshot = self._cached_snapshot

        self._notify_listeners(snapshot)
        _LOGGER.info("已批量入账交易流水，当前持仓数=%d", len(snapshot.positions))
        return Result.success(snapshot)

    def upsert_watchlist_group(self, group_id: str, name: str) -> Result[PortfolioSnapshot]:
        """新建或重命名自选股分组并原子落盘。"""
        with self._lock:
            try:
                updated = upsert_watchlist_group(self._ledger, group_id, name, self._clock())
            except ValueError as exc:
                return Result.failure("WATCHLIST_GROUP_REJECTED", str(exc))

            snapshot = self._commit_ledger_locked(updated)

        self._notify_listeners(snapshot)
        return Result.success(snapshot)

    def delete_watchlist_group(self, group_id: str) -> Result[PortfolioSnapshot]:
        """删除指定自选股分组并原子落盘。"""
        with self._lock:
            try:
                updated = delete_watchlist_group(self._ledger, group_id, self._clock())
            except ValueError as exc:
                return Result.failure("WATCHLIST_GROUP_REJECTED", str(exc))

            snapshot = self._commit_ledger_locked(updated)

        self._notify_listeners(snapshot)
        return Result.success(snapshot)

    def add_watchlist_items(self, group_id: str, items_input: list[dict[str, object]]) -> Result[PortfolioSnapshot]:
        """向指定自选股分组批量添加标的并原子落盘。"""
        return self.add_watchlist_items_to_groups([group_id], items_input)

    def add_watchlist_items_to_groups(
        self,
        group_ids: list[str],
        items_input: list[dict[str, object]],
    ) -> Result[PortfolioSnapshot]:
        """向一个或多个自选股分组批量添加标的并原子落盘。"""
        with self._lock:
            try:
                updated = add_watchlist_items_to_groups(self._ledger, group_ids, items_input, self._clock())
            except ValueError as exc:
                return Result.failure("WATCHLIST_ITEM_REJECTED", str(exc))

            snapshot = self._commit_ledger_locked(updated)

        self._notify_listeners(snapshot)
        return Result.success(snapshot)

    def set_watchlist_item_groups(
        self,
        raw_symbol: str,
        group_ids: list[str],
        name: str = "",
        note: str = "",
    ) -> Result[PortfolioSnapshot]:
        """设置单只自选股所属的多个分组并原子落盘。"""
        with self._lock:
            try:
                updated = set_watchlist_item_groups(
                    self._ledger,
                    raw_symbol=raw_symbol,
                    target_group_ids=group_ids,
                    current_time=self._clock(),
                    name=name,
                    note=note,
                )
            except ValueError as exc:
                return Result.failure("WATCHLIST_ITEM_REJECTED", str(exc))

            snapshot = self._commit_ledger_locked(updated)

        self._notify_listeners(snapshot)
        return Result.success(snapshot)

    def export_watchlist_json(self) -> str:
        """导出全部自选股分组 JSON（不含资金、持仓或密钥）。"""
        with self._lock:
            payload = {
                "schema": "carputerStock.watchlist.v1",
                "exported_at": self._clock().isoformat(timespec="seconds"),
                "watchlist_groups": [group.to_dict() for group in self._ledger.watchlist_groups],
            }
        return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

    def import_watchlist_json(
        self,
        json_text: str,
        replace_all: bool = False,
    ) -> Result[PortfolioSnapshot]:
        """解析并导入自选股分组 JSON（支持合并或替换自选分组，不影响持仓与资金）。"""
        try:
            parsed = json.loads(json_text)
        except json.JSONDecodeError as exc:
            return Result.failure("INVALID_WATCHLIST_JSON", f"JSON 格式错误: {exc.msg}")

        groups_input: object
        if isinstance(parsed, list):
            groups_input = parsed
        elif isinstance(parsed, dict):
            if "watchlist_groups" in parsed:
                groups_input = parsed["watchlist_groups"]
            elif "groups" in parsed:
                groups_input = parsed["groups"]
            else:
                return Result.failure("INVALID_WATCHLIST_JSON", "JSON 缺少 watchlist_groups 或 groups 数组字段")
        else:
            return Result.failure("INVALID_WATCHLIST_JSON", "JSON 根节点必须为对象或分组数组")

        if not isinstance(groups_input, list):
            return Result.failure("INVALID_WATCHLIST_JSON", "watchlist_groups 必须为数组")

        with self._lock:
            try:
                updated = import_watchlist_groups(
                    ledger=self._ledger,
                    groups_input=groups_input,
                    current_time=self._clock(),
                    replace_all=replace_all,
                )
            except ValueError as exc:
                return Result.failure("WATCHLIST_IMPORT_REJECTED", str(exc))

            snapshot = self._commit_ledger_locked(updated)

        self._notify_listeners(snapshot)
        _LOGGER.info("已导入自选股分组: 分组数=%d replace_all=%s", len(snapshot.watchlist_groups), str(replace_all))
        return Result.success(snapshot)

    def remove_watchlist_item(self, group_id: str, raw_symbol: str) -> Result[PortfolioSnapshot]:
        """从指定自选股分组移除标的并原子落盘。"""
        with self._lock:
            try:
                updated = remove_watchlist_item(self._ledger, group_id, raw_symbol, self._clock())
            except ValueError as exc:
                return Result.failure("WATCHLIST_ITEM_REJECTED", str(exc))

            snapshot = self._commit_ledger_locked(updated)

        self._notify_listeners(snapshot)
        return Result.success(snapshot)

    def parse_ocr_screenshot_draft(
        self,
        image_bytes: bytes,
        mime_type: str = "image/png",
        mode: str = "holdings",
    ) -> Result[dict[str, object]]:
        """调用已配置的 AI 视觉适配器解析截图（支持 holdings / trades / watchlist 三模式）。"""
        with self._lock:
            provider = self._ocr_provider

        if provider is None:
            return Result.failure(
                "OCR_NOT_CONFIGURED",
                "未配置 AI 视觉解析接口，请先在「设置」页填写 OpenRouter 或兼容 API 地址与密钥",
            )

        clean_mode = mode.strip().lower() or "holdings"
        try:
            if clean_mode == "trades":
                trade_draft = provider.recognize_trades(image_bytes, mime_type=mime_type)
                with self._lock:
                    annotated_entries, duplicate_count = self._annotate_duplicate_trade_entries_locked(
                        list(trade_draft.entries)
                    )
                warnings = list(trade_draft.warnings)
                if duplicate_count > 0:
                    warnings.insert(
                        0,
                        f"检测到 {duplicate_count} 条记录与账本已有流水重复，已默认取消勾选（若为同价多笔成交可手动重新勾选）",
                    )
                return Result.success(
                    {
                        "mode": "trades",
                        "final_cash_balance": (
                            str(trade_draft.final_cash_balance)
                            if trade_draft.final_cash_balance is not None
                            else ""
                        ),
                        "entries": annotated_entries,
                        "duplicate_count": duplicate_count,
                        "warnings": warnings,
                    }
                )

            if clean_mode == "watchlist":
                watch_draft = provider.recognize_watchlist(image_bytes, mime_type=mime_type)
                return Result.success(
                    {
                        "mode": "watchlist",
                        "items": list(watch_draft.items),
                        "warnings": list(watch_draft.warnings),
                    }
                )

            draft = provider.recognize_holdings(image_bytes, mime_type=mime_type)
        except (RuntimeError, ValueError) as exc:
            return Result.failure("OCR_FAILED", str(exc))

        draft_positions = list(draft.positions)
        with self._lock:
            diff_items = build_calibration_diff(self._ledger, draft_positions)
            resolved_cash = (
                str(draft.cash_available)
                if draft.cash_available is not None
                else str(self._ledger.account.cash_available)
            )

        return Result.success(
            {
                "mode": "holdings",
                "cash_available": resolved_cash,
                "positions": draft_positions,
                "warnings": list(draft.warnings),
                "diff": [item.__dict__ for item in diff_items],
            }
        )

    def update_quotes(
        self,
        new_quotes: dict[str, Quote],
        source_name: str,
        health_state: SyncHealthState = SyncHealthState.HEALTHY,
    ) -> PortfolioSnapshot:
        """接收后台行情服务拉取的新行情，保留同日有效估值字段并发布新快照。"""
        with self._lock:
            now_dt = self._clock()
            did_rollover = self._rollover_if_needed_locked(now_dt)
            if did_rollover:
                self._quotes.clear()

            for sym, incoming in new_quotes.items():
                previous = self._quotes.get(sym)
                self._quotes[sym] = _merge_quote_valuations(previous, incoming)

            # 若行情带来了更准确的股票中文名，顺手回填内存账本显示名
            name_updated = False
            for position in self._ledger.positions:
                quote = self._quotes.get(position.symbol)
                if quote is not None and quote.name and position.name == position.symbol:
                    position.name = quote.name
                    name_updated = True

            if did_rollover or name_updated:
                try:
                    self._store.save(self._ledger)
                except OSError as exc:
                    _LOGGER.warning("行情触发的账本元数据回写失败: %s", str(exc))

            self._active_source = source_name
            self._sync_health = health_state
            self._last_quote_monotonic = self._monotonic()
            self._last_error = ""
            self._cached_snapshot = self._rebuild_snapshot_locked()
            self._maybe_persist_daily_pnl_locked(self._cached_snapshot)
            snapshot = self._cached_snapshot

        self._notify_listeners(snapshot)
        return snapshot

    def report_sync_failure(self, health_state: SyncHealthState, error_message: str) -> PortfolioSnapshot:
        """记录行情链路失败，保留最后一帧有效行情不归零并标示降级/断连态。"""
        with self._lock:
            self._sync_health = health_state
            self._last_error = error_message
            self._cached_snapshot = self._rebuild_snapshot_locked()
            snapshot = self._cached_snapshot

        self._notify_listeners(snapshot)
        return snapshot

    def _commit_ledger_locked(
        self, updated_ledger: PortfolioLedger, *, close_undo_range: bool = False,
    ) -> PortfolioSnapshot:
        """在持锁状态下先原子落盘，成功后更新内存账本与缓存快照。"""
        advanced_day = bool(self._ledger.trading_date and self._ledger.trading_date < updated_ledger.trading_date)
        if isinstance(self._store, SqliteLedgerStore):
            if advanced_day:
                # 校准先于新日首轮行情到达时，也须一次性归档原日零股明细。
                updated_ledger.trade_history = []
            self._store.save(
                updated_ledger, rollover_from=self._ledger if advanced_day else None, close_undo_range=close_undo_range,
            )
        else:
            self._store.save(updated_ledger)
        if advanced_day:
            self._trade_revision += 1
            self._quotes.clear()
        self._ledger = updated_ledger
        self._cached_snapshot = self._rebuild_snapshot_locked()
        return self._cached_snapshot

    def _rollover_if_needed_locked(self, now_dt: datetime) -> bool:
        """跨交易日切换；先封存上一交易日收盘盈亏与清仓零股，再切入新交易日。"""
        prev_trading_date = self._ledger.trading_date
        effective_today = resolve_effective_trading_date(now_dt).isoformat()
        if prev_trading_date and prev_trading_date < effective_today and self._last_quote_monotonic is not None:
            try:
                closing_dt = datetime.fromisoformat(prev_trading_date).replace(
                    hour=15,
                    minute=0,
                    tzinfo=CHINA_TZ,
                )
            except ValueError:
                closing_dt = now_dt
            closing_snapshot = compute_portfolio_snapshot(
                ledger=self._ledger,
                quotes=self._quotes,
                current_time=closing_dt,
                sync_health=self._sync_health,
                active_source=self._active_source,
                stale_seconds=self._compute_stale_seconds_locked(),
                last_error=self._last_error,
            )
            self._maybe_persist_daily_pnl_locked(closing_snapshot, force=True, target_date=prev_trading_date)

        zero_positions = [deepcopy(pos) for pos in self._ledger.positions if pos.quantity <= 0]
        did_rollover = rollover_trading_day_if_needed(self._ledger, self._quotes, now_dt)
        if did_rollover:
            self._trade_revision += 1
            self._last_persisted_daily_pnl_sig = None
            if zero_positions:
                try:
                    self._store.archive_cleared_positions(zero_positions, prev_trading_date)
                except OSError as exc:
                    _LOGGER.warning("跨日归档已清仓标的失败（不阻塞切换）: %s", str(exc))
            if self._store.keeps_history_external:
                self._ledger.trade_history = []
        return did_rollover

    def _build_daily_pnl_record_from_snapshot_locked(
        self,
        snapshot: PortfolioSnapshot,
        source: str,
        note: str = "",
        target_date: str = "",
    ) -> DailyPnlRecord:
        """基于当前只读 PortfolioSnapshot 与账户状态构造单日盈亏记录。"""
        resolved_date = target_date or snapshot.trading_date
        net_transfer = self._ledger.account.net_cash_transfer_today
        if self._ledger.account.prev_close_total_asset > ZERO:
            prev_asset = self._ledger.account.prev_close_total_asset
        else:
            prev_asset = max(ZERO, snapshot.total_asset - snapshot.daily_pnl - net_transfer)

        return DailyPnlRecord.from_dict(
            {
                "trading_date": resolved_date,
                "daily_pnl": snapshot.daily_pnl,
                "daily_pnl_rate": snapshot.daily_pnl_rate,
                "total_asset": snapshot.total_asset,
                "prev_close_total_asset": prev_asset,
                "net_cash_transfer": net_transfer,
                "source": source,
                "note": note,
                "updated_at": snapshot.generated_at,
            }
        )

    def _maybe_persist_daily_pnl_locked(
        self,
        snapshot: PortfolioSnapshot,
        *,
        force: bool = False,
        target_date: str = "",
    ) -> None:
        """在收盘/休市或跨日切换前自动留存当日最终盈亏（跳过无变化重复写与用户手动记录）。"""
        resolved_date = target_date or snapshot.trading_date
        if not resolved_date or self._last_quote_monotonic is None:
            return
        if not force and snapshot.session_state not in (
            MarketSessionState.POST_CLOSE,
            MarketSessionState.CLOSED_WEEKEND,
        ):
            return

        net_transfer = self._ledger.account.net_cash_transfer_today
        sig = (
            resolved_date,
            snapshot.daily_pnl,
            snapshot.daily_pnl_rate,
            snapshot.total_asset,
            net_transfer,
        )
        if not force and sig == self._last_persisted_daily_pnl_sig:
            return

        try:
            existing = self._store.query_daily_pnl_records(
                self._ledger,
                date_from=resolved_date,
                date_to=resolved_date,
            )
            if existing and existing[0].source == "manual":
                self._last_persisted_daily_pnl_sig = sig
                return

            record = self._build_daily_pnl_record_from_snapshot_locked(
                snapshot=snapshot,
                source="auto",
                note=existing[0].note if existing else "",
                target_date=resolved_date,
            )
            self._store.upsert_daily_pnl_record(self._ledger, record)
            self._last_persisted_daily_pnl_sig = sig
        except (OSError, ValueError) as exc:
            _LOGGER.warning("自动留存每日盈亏失败（不阻塞行情刷新）: %s", str(exc))

    def _build_symbol_name_map_locked(self) -> dict[str, str]:
        """构建证券代码到已知中文简称的只读映射，用于补全历史成交中的空名称。"""
        name_map: dict[str, str] = {}
        for group in self._ledger.watchlist_groups:
            for item in group.items:
                if item.name and item.name != item.symbol:
                    name_map[item.symbol] = item.name

        for pos in self._ledger.positions:
            if pos.name and pos.name != pos.symbol:
                name_map[pos.symbol] = pos.name

        for sym, quote in self._quotes.items():
            if quote.name:
                name_map[sym] = quote.name

        return name_map

    def _annotate_duplicate_trade_entries_locked(
        self,
        entries: list[dict[str, object]],
    ) -> tuple[list[dict[str, object]], int]:
        """按多重集合频次比对 OCR 流水草稿与账本已有记录，标记疑似重复项并默认取消勾选。"""
        today_str = resolve_effective_trading_date(self._clock()).isoformat()
        query_dates: set[str] = set()
        for entry in entries:
            raw_date = str(entry.get("trade_date", "")).strip() or today_str
            query_dates.add(raw_date)

        trade_times, transfer_counts = self._store.get_existing_signatures(self._ledger, query_dates)
        annotated = [dict(entry) for entry in entries]
        duplicate_count = 0
        # 先匹配精确到秒的记录，再匹配仅到分钟和日期的记录，避免模糊项抢占精确匹配。
        for item in sorted(annotated, key=lambda row: len(str(row.get("execution_time") or "")), reverse=True):
            action = str(item.get("action", "")).strip().upper()
            entry_date = str(item.get("trade_date", "")).strip() or today_str
            is_dup = False
            reason = ""

            if action in ("BUY", "SELL"):
                try:
                    norm_sym = normalize_symbol(str(item.get("symbol", "")))
                    qty = abs(int(Decimal(str(item.get("quantity", 0)).strip())))
                    price = to_decimal(item.get("price", "0"), "price")
                    sig = make_trade_signature(entry_date, norm_sym, action, qty, price)
                    times = trade_times.get(sig, [])
                    clock = str(item.get("execution_time") or "")
                    match = _match_execution_time(times, clock)
                    if match is not None:
                        times.remove(match)
                        is_dup = True
                        reason = "账本中已有相同日期/代码/价量成交"
                except (ValueError, ArithmeticError):
                    pass
            elif action in ("CASH_IN", "CASH_OUT"):
                try:
                    amount = abs(to_decimal(item.get("amount", "0"), "amount"))
                    sig = make_transfer_signature(entry_date, action, amount)
                    if transfer_counts.get(sig, 0) > 0:
                        transfer_counts[sig] -= 1
                        is_dup = True
                        reason = "账本中已有相同日期与金额的银证转账"
                except ValueError:
                    pass

            item["is_duplicate"] = is_dup
            item["duplicate_reason"] = reason
            if is_dup:
                item["selected"] = False
                duplicate_count += 1

        return annotated, duplicate_count

    def _compute_stale_seconds_locked(self) -> float:
        """计算距离上次成功拉取行情的单调时间差（秒）。"""
        if self._last_quote_monotonic is None:
            return 0.0

        return max(0.0, self._monotonic() - self._last_quote_monotonic)

    def _rebuild_snapshot_locked(self) -> PortfolioSnapshot:
        """在持锁状态下重建只读 PortfolioSnapshot。"""
        return compute_portfolio_snapshot(
            ledger=self._ledger,
            quotes=self._quotes,
            current_time=self._clock(),
            sync_health=self._sync_health,
            active_source=self._active_source,
            stale_seconds=self._compute_stale_seconds_locked(),
            last_error=self._last_error,
        )

    def _notify_listeners(self, snapshot: PortfolioSnapshot) -> None:
        """在锁外通知快照监听器，避免回调重入死锁。"""
        with self._lock:
            listeners = list(self._listeners)

        for listener in listeners:
            try:
                listener(snapshot)
            except Exception as exc:
                _LOGGER.error("快照监听器执行异常: %s", str(exc))
