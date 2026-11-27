"""持仓协调服务（PortfolioService Facade）。

职责：
1. 作为账本读写、行情融合、只读快照发布的唯一权威协调入口；
2. 保证多线程（后台行情同步线程、Web 请求线程、UI 渲染线程）并发安全；
3. 对上只返回不可变 PortfolioSnapshot / Result，屏蔽底层持久化与领域内部可变状态。
边界：不直接发起网络请求（由 MarketSyncService 调用 update_quotes），不操作 UI 控件。
"""

from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from typing import Callable
import threading
import time

from carputer_stock.domain.calculator import (
    calibrate_ledger_snapshot,
    compute_portfolio_snapshot,
    record_cash_transfer,
    record_trade,
    rollover_trading_day_if_needed,
)
from carputer_stock.domain.fees import estimate_trade_fee
from carputer_stock.domain.market_hours import now_china
from carputer_stock.domain.models import (
    FeeBreakdown,
    FeeProfile,
    PortfolioLedger,
    PortfolioSnapshot,
    Quote,
    Result,
    SyncHealthState,
    TradeRecord,
    TradeSide,
    to_decimal,
)
from carputer_stock.domain.symbol import SecurityType, infer_security_type, normalize_symbol
from carputer_stock.infra.broker_import import parse_broker_holdings_table
from carputer_stock.infra.ledger_store import LedgerStore
from carputer_stock.infra.observability import MetricsRegistry, MetricsSnapshot, get_logger
from carputer_stock.infra.ocr_provider import OcrProvider, build_calibration_diff


_LOGGER = get_logger("service.portfolio")
SnapshotListener = Callable[[PortfolioSnapshot], None]


class PortfolioService:
    """线程安全的持仓管理与快照发布协调服务。

    线程安全：所有公共方法均可从任意线程（UI / Web / 后台行情轮询）并发安全调用。
    """

    def __init__(
        self,
        store: LedgerStore,
        metrics: MetricsRegistry,
        ocr_provider: OcrProvider | None = None,
        clock: Callable[[], datetime] = now_china,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._metrics = metrics
        self._ocr_provider = ocr_provider
        self._clock = clock
        self._monotonic = monotonic_clock

        self._lock = threading.RLock()
        self._ledger: PortfolioLedger = self._store.load()
        self._quotes: dict[str, Quote] = {}
        self._sync_health: SyncHealthState = SyncHealthState.INIT
        self._active_source: str = ""
        self._last_quote_monotonic: float | None = None
        self._last_error: str = ""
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
        """返回当前需要拉取行情的所有有效持仓标准代码列表。"""
        with self._lock:
            return [position.symbol for position in self._ledger.positions if position.quantity > 0]

    def get_ledger_dict(self) -> dict[str, object]:
        """返回账本当前状态的只读字典副本（供 Web 表单回显）。"""
        with self._lock:
            return deepcopy(self._ledger.to_dict())

    def get_metrics(self) -> MetricsSnapshot:
        """返回可观测指标快照。"""
        return self._metrics.snapshot()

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
            rollover_trading_day_if_needed(self._ledger, self._quotes, now_dt)
            try:
                updated_ledger, trade = record_trade(
                    ledger=self._ledger,
                    raw_symbol=raw_symbol,
                    side=side,
                    quantity=quantity,
                    price=price,
                    current_time=now_dt,
                    name=name,
                    security_type=sec_type,
                    fee_override=fee_override,
                )
            except ValueError as exc:
                return Result.failure("TRADE_REJECTED", str(exc))

            snapshot = self._commit_ledger_locked(updated_ledger)

        self._notify_listeners(snapshot)
        _LOGGER.info("已记录成交: %s %s %d股 @ %s", trade.side.value, trade.symbol, trade.quantity, str(trade.price))
        return Result.success(trade)

    def record_cash_transfer(self, amount_raw: object) -> Result[PortfolioSnapshot]:
        """记录银证转入或转出并原子落盘。"""
        try:
            amount = to_decimal(amount_raw, "amount")
        except ValueError as exc:
            return Result.failure("INVALID_AMOUNT", str(exc))

        with self._lock:
            now_dt = self._clock()
            rollover_trading_day_if_needed(self._ledger, self._quotes, now_dt)
            try:
                updated_ledger = record_cash_transfer(self._ledger, amount, now_dt)
            except ValueError as exc:
                return Result.failure("TRANSFER_REJECTED", str(exc))

            snapshot = self._commit_ledger_locked(updated_ledger)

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

            snapshot = self._commit_ledger_locked(updated_ledger)

        self._notify_listeners(snapshot)
        _LOGGER.info("已完成持仓快照校准，当前持仓数=%d", len(snapshot.positions))
        return Result.success(snapshot)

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
        """导出完整账本 JSON 文本。"""
        with self._lock:
            return self._store.export_json_text(self._ledger)

    def import_ledger_json(self, json_text: str) -> Result[PortfolioSnapshot]:
        """校验并导入完整账本 JSON 备份。"""
        try:
            imported_ledger = self._store.parse_json_text(json_text)
        except (ValueError, KeyError) as exc:
            return Result.failure("INVALID_LEDGER_JSON", str(exc))

        with self._lock:
            snapshot = self._commit_ledger_locked(imported_ledger)

        self._notify_listeners(snapshot)
        _LOGGER.info("已导入完整账本备份，持仓数=%d", len(snapshot.positions))
        return Result.success(snapshot)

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

    def parse_ocr_screenshot_draft(
        self,
        image_bytes: bytes,
        mime_type: str = "image/png",
    ) -> Result[dict[str, object]]:
        """调用配置的 OCR 适配器识别持仓截图，返回草稿与 Diff 供人工核对。"""
        if self._ocr_provider is None:
            return Result.failure("OCR_NOT_CONFIGURED", "未配置 OCR 视觉接口")

        try:
            draft = self._ocr_provider.recognize_holdings(image_bytes, mime_type=mime_type)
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
        """接收后台行情服务拉取的新行情，保留历史有效价并发布新快照。"""
        with self._lock:
            now_dt = self._clock()
            self._quotes.update(new_quotes)
            did_rollover = rollover_trading_day_if_needed(self._ledger, self._quotes, now_dt)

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

    def _commit_ledger_locked(self, updated_ledger: PortfolioLedger) -> PortfolioSnapshot:
        """在持锁状态下先原子落盘，成功后更新内存账本与缓存快照。"""
        self._store.save(updated_ledger)
        self._ledger = updated_ledger
        self._cached_snapshot = self._rebuild_snapshot_locked()
        return self._cached_snapshot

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
