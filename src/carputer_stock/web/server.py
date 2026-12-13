"""局域网轻量 HTTP 管理后台服务与纯内存路由器（WebApiRouter + StockWebServer）。

职责：
1. WebApiRouter 封装全部路由分发、PIN 写保护、体量上限校验与 JSON 编解码，不绑定套接字便于单测；
2. StockWebServer 基于标准库 ThreadingHTTPServer 挂载 WebApiRouter 提供局域网多线程访问；
3. 写操作成功后自动唤醒 MarketSyncService 立即同步新标的实时行情。
边界：不直接读写账本文件，所有业务命令统一经 PortfolioService 执行。
"""

from dataclasses import dataclass
from decimal import Decimal
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Mapping
from urllib.parse import parse_qs, urlsplit
import base64
import hmac
import json
import threading

from carputer_stock.domain.market_hours import session_display_label
from carputer_stock.domain.models import ChartPeriod, PortfolioSnapshot, Quote, TradeUndoPreview, normalize_chart_period
from carputer_stock.domain.symbol import SecurityType, infer_security_type, normalize_symbol
from carputer_stock.infra.observability import MetricsRegistry, get_logger
from carputer_stock.service.market_chart_service import MarketChartService
from carputer_stock.service.portfolio_service import PortfolioService
from carputer_stock.web import static_page as _static_page


_LOGGER = get_logger("web.server")
_MAX_BODY_BYTES = 16 * 1024 * 1024
_MAX_BATCH_CHART_ITEMS = 20
_ASSETS_DIR = Path(__file__).resolve().parent / "assets"
_FONT_SEARCH_DIRS = (
    Path(__file__).resolve().parents[3] / "assets" / "fonts",
    Path.cwd() / "assets" / "fonts",
    Path("/home/pi/carputerStock/assets/fonts"),
)
_STATIC_ASSET_MIME_TYPES: dict[str, str] = {
    "styles.css": "text/css; charset=utf-8",
    "charts.js": "application/javascript; charset=utf-8",
    "monitor.js": "application/javascript; charset=utf-8",
    "calendar.js": "application/javascript; charset=utf-8",
    "panels.js": "application/javascript; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
}
_STATIC_FONT_MIME_TYPES: dict[str, str] = {
    "fusion-pixel-12px-monospaced-zh_hans.otf": "font/otf",
    "fusion-pixel-10px-monospaced-zh_hans.otf": "font/otf",
}


@dataclass(frozen=True)
class HttpResponseData:
    """无套接字耦合的 HTTP 响应契约对象。"""

    status: HTTPStatus
    content_type: str
    body: bytes
    extra_headers: tuple[tuple[str, str], ...] = ()


def _opt_str(value: object) -> str | None:
    """将可选数值转换为字符串，None 保持为 None。"""
    return None if value is None else str(value)


def _serialize_valuation_fields(item: object) -> dict[str, object]:
    """序列化持仓/自选/Quote 对象的 12 项估值与盘口扩展字段。"""
    return {
        "pe_dynamic": _opt_str(getattr(item, "pe_dynamic", None)),
        "pe_static": _opt_str(getattr(item, "pe_static", None)),
        "pe_ttm": _opt_str(getattr(item, "pe_ttm", None)),
        "pb": _opt_str(getattr(item, "pb", None)),
        "total_market_cap": _opt_str(getattr(item, "total_market_cap", None)),
        "float_market_cap": _opt_str(getattr(item, "float_market_cap", None)),
        "turnover_rate": _opt_str(getattr(item, "turnover_rate", None)),
        "amplitude": _opt_str(getattr(item, "amplitude", None)),
        "volume_lots": getattr(item, "volume_lots", None),
        "amount_wan": _opt_str(getattr(item, "amount_wan", None)),
        "limit_up_price": _opt_str(getattr(item, "limit_up_price", None)),
        "limit_down_price": _opt_str(getattr(item, "limit_down_price", None)),
    }


def serialize_snapshot(snapshot: PortfolioSnapshot) -> dict[str, object]:
    """将只读 PortfolioSnapshot 序列化为稳定的 JSON 兼容字典。"""
    return {
        "generated_at": snapshot.generated_at,
        "trading_date": snapshot.trading_date,
        "session_state": snapshot.session_state.value,
        "session_label": session_display_label(snapshot.session_state),
        "sync_health": snapshot.sync_health.value,
        "active_source": snapshot.active_source,
        "stale_seconds": round(snapshot.stale_seconds, 1),
        "total_asset": str(snapshot.total_asset),
        "total_market_value": str(snapshot.total_market_value),
        "cash_available": str(snapshot.cash_available),
        "cash_frozen": str(snapshot.cash_frozen),
        "position_ratio": str(snapshot.position_ratio),
        "daily_pnl": str(snapshot.daily_pnl),
        "daily_pnl_rate": str(snapshot.daily_pnl_rate),
        "total_holding_pnl": str(snapshot.total_holding_pnl),
        "total_holding_pnl_rate": str(snapshot.total_holding_pnl_rate),
        "total_realized_pnl": str(snapshot.total_realized_pnl),
        "total_cum_pnl": str(snapshot.total_cum_pnl),
        "unit_nav": str(snapshot.unit_nav),
        "total_cum_pnl_rate": str(snapshot.total_cum_pnl_rate),
        "last_error": snapshot.last_error,
        "positions": [
            {
                "symbol": pos.symbol,
                "name": pos.name,
                "security_type": pos.security_type.value,
                "quantity": pos.quantity,
                "prev_close_quantity": pos.prev_close_quantity,
                "avg_cost_price": str(pos.avg_cost_price),
                "diluted_cost_price": str(pos.diluted_cost_price),
                "last_price": str(pos.last_price),
                "prev_close_price": str(pos.prev_close_price),
                "open_price": str(pos.open_price),
                "high_price": str(pos.high_price),
                "low_price": str(pos.low_price),
                "change_percent": str(pos.change_percent),
                "market_value": str(pos.market_value),
                "holding_cost": str(pos.holding_cost),
                "holding_pnl": str(pos.holding_pnl),
                "holding_pnl_rate": str(pos.holding_pnl_rate),
                "realized_pnl_cum": str(pos.realized_pnl_cum),
                "cum_pnl": str(pos.cum_pnl),
                "daily_pnl": str(pos.daily_pnl),
                "daily_pnl_rate": str(pos.daily_pnl_rate),
                "weight_ratio": str(pos.weight_ratio),
                "has_live_quote": pos.has_live_quote,
                "is_suspended": pos.is_suspended,
                **_serialize_valuation_fields(pos),
            }
            for pos in snapshot.positions
        ],
        "watchlist_groups": [
            {
                "group_id": group.group_id,
                "name": group.name,
                "items": [
                    {
                        "symbol": item.symbol,
                        "name": item.name,
                        "security_type": item.security_type.value,
                        "note": item.note,
                        "last_price": str(item.last_price),
                        "prev_close_price": str(item.prev_close_price),
                        "open_price": str(item.open_price),
                        "high_price": str(item.high_price),
                        "low_price": str(item.low_price),
                        "change_percent": str(item.change_percent),
                        "is_held": item.is_held,
                        "has_live_quote": item.has_live_quote,
                        "is_suspended": item.is_suspended,
                        **_serialize_valuation_fields(item),
                    }
                    for item in group.items
                ],
            }
            for group in snapshot.watchlist_groups
        ],
    }


def _json_response(status: HTTPStatus, payload: dict[str, object]) -> HttpResponseData:
    """构造标准 JSON 响应对象。"""
    raw_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return HttpResponseData(
        status=status,
        content_type="application/json; charset=utf-8",
        body=raw_bytes,
        extra_headers=(("Cache-Control", "no-store"),),
    )


class WebApiRouter:
    """局域网 Web 管理后台的无状态请求路由器（可脱离套接字直接单测）。

    线程安全：依赖线程安全的 PortfolioService 与 MetricsRegistry，可并发调用 dispatch。
    """

    def __init__(
        self,
        portfolio_service: PortfolioService,
        metrics: MetricsRegistry,
        write_pin: str = "",
        refresh_trigger: Callable[[], None] | None = None,
        chart_service: MarketChartService | None = None,
    ) -> None:
        self._service = portfolio_service
        self._metrics = metrics
        self._write_pin = write_pin.strip()
        self._refresh_trigger = refresh_trigger
        self._chart_service = chart_service

    def dispatch(
        self,
        method: str,
        raw_path: str,
        headers: Mapping[str, str],
        body_bytes: bytes = b"",
    ) -> HttpResponseData:
        """分发单个 HTTP 请求并返回结构化 HttpResponseData。"""
        self._metrics.increment("web_requests")
        parsed_url = urlsplit(raw_path)
        path = parsed_url.path
        query_params = parse_qs(parsed_url.query)
        verb = method.strip().upper()

        if verb == "GET":
            return self._handle_get(path, query_params)

        if verb == "POST":
            return self._handle_post(path, headers, body_bytes)

        return _json_response(
            HTTPStatus.METHOD_NOT_ALLOWED,
            {"ok": False, "error_code": "METHOD_NOT_ALLOWED", "message": "不支持的请求方法"},
        )

    def _handle_get(
        self,
        path: str,
        query_params: dict[str, list[str]],
    ) -> HttpResponseData:
        """处理所有只读 GET 路由。"""
        if path == "/":
            return HttpResponseData(
                status=HTTPStatus.OK,
                content_type="text/html; charset=utf-8",
                body=_static_page.get_index_html().encode("utf-8"),
                extra_headers=(("Cache-Control", "no-store"),),
            )

        if path.startswith("/assets/fonts/"):
            return self._serve_static_font(path[len("/assets/fonts/"):])

        if path.startswith("/assets/"):
            return self._serve_static_asset(path[len("/assets/"):])

        if path == "/api/health":
            snap = self._service.get_snapshot()
            metric_snap = self._service.get_metrics()
            health_payload: dict[str, object] = {
                "ok": True,
                "sync_health": snap.sync_health.value,
                "active_source": snap.active_source,
                "stale_seconds": round(snap.stale_seconds, 1),
                "pin_enabled": bool(self._write_pin),
                "db_backup_supported": self._service.supports_db_backup(),
                "chart_supported": self._chart_service is not None,
                "metrics": {
                    "counters": metric_snap.counters,
                    "last_quote_latency_ms": metric_snap.last_quote_latency_ms,
                    "avg_quote_latency_ms": metric_snap.avg_quote_latency_ms,
                },
            }
            if self._chart_service is not None:
                health_payload["market_cache"] = self._chart_service.get_cache_stats().to_dict()
            return _json_response(HTTPStatus.OK, health_payload)

        if path == "/api/chart":
            if self._chart_service is None:
                return _json_response(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"ok": False, "error_code": "CHART_UNAVAILABLE", "message": "图表服务未启用"},
                )

            raw_sym = self._parse_query_str(query_params, "symbol")
            if not raw_sym:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": "MISSING_SYMBOL", "message": "缺少 symbol 参数"},
                )

            try:
                norm_sym = normalize_symbol(raw_sym)
            except ValueError as exc:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": "INVALID_SYMBOL", "message": str(exc)},
                )

            raw_period = self._parse_query_str(query_params, "period")
            period = normalize_chart_period(raw_period, default=ChartPeriod.INTRADAY)
            force_flag = self._parse_query_str(query_params, "force") in ("1", "true", "yes")
            payload = self._build_single_chart_payload(norm_sym, period, force_flag)
            return _json_response(HTTPStatus.OK, payload)

        if path == "/api/charts/batch":
            if self._chart_service is None:
                return _json_response(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"ok": False, "error_code": "CHART_UNAVAILABLE", "message": "图表服务未启用"},
                )

            default_period = normalize_chart_period(
                self._parse_query_str(query_params, "period"),
                default=ChartPeriod.INTRADAY,
            )
            force_flag = self._parse_query_str(query_params, "force") in ("1", "true", "yes")
            raw_items = self._parse_query_str(query_params, "items")
            raw_symbols = self._parse_query_str(query_params, "symbols")
            specs = self._parse_batch_chart_specs(raw_items, raw_symbols, default_period)
            if not specs:
                return _json_response(HTTPStatus.OK, {"ok": True, "items": {}})

            batch_items: dict[str, dict[str, object]] = {}
            for norm_sym, item_period in specs:
                key = f"{norm_sym}:{item_period.value}"
                batch_items[key] = self._build_single_chart_payload(norm_sym, item_period, force_flag)

            return _json_response(HTTPStatus.OK, {"ok": True, "items": batch_items})

        if path == "/api/monitor-config":
            return _json_response(
                HTTPStatus.OK,
                {"ok": True, "monitor_config": self._service.get_web_monitor_config().to_dict()},
            )

        if path == "/api/sparklines":
            if self._chart_service is None:
                return _json_response(HTTPStatus.OK, {"ok": True, "items": {}})

            raw_symbols = self._parse_query_str(query_params, "symbols")
            symbol_list = (
                [token.strip() for token in raw_symbols.split(",") if token.strip()]
                if raw_symbols
                else None
            )
            sparks = self._chart_service.get_sparklines(symbol_list)
            return _json_response(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "items": {sym: spark.to_dict() for sym, spark in sparks.items()},
                },
            )

        if path == "/api/market-cache/stats":
            if self._chart_service is None:
                return _json_response(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"ok": False, "error_code": "CHART_UNAVAILABLE", "message": "行情缓存服务未启用"},
                )

            return _json_response(
                HTTPStatus.OK,
                {"ok": True, "stats": self._chart_service.get_cache_stats().to_dict()},
            )

        if path == "/api/snapshot":
            return _json_response(HTTPStatus.OK, serialize_snapshot(self._service.get_snapshot()))

        if path == "/api/ui-state":
            snap = self._service.get_snapshot()
            metric_snap = self._service.get_metrics()
            settings = self._service.get_runtime_settings()
            return _json_response(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "snapshot": serialize_snapshot(snap),
                    "runtime_settings": settings.to_dict(),
                    "metrics": {
                        "counters": metric_snap.counters,
                        "last_quote_latency_ms": metric_snap.last_quote_latency_ms,
                        "avg_quote_latency_ms": metric_snap.avg_quote_latency_ms,
                    },
                },
            )

        if path == "/api/ledger":
            return _json_response(HTTPStatus.OK, self._service.get_ledger_dict())

        if path == "/api/activity-log":
            page_num = self._parse_query_int(query_params, "page", default_val=1, min_val=1, max_val=100000)
            page_size = self._parse_query_int(query_params, "page_size", default_val=25, min_val=1, max_val=200)
            action_filter = self._parse_query_str(query_params, "action")
            symbol_filter = self._parse_query_str(query_params, "symbol")
            date_from = self._parse_query_str(query_params, "date_from")
            date_to = self._parse_query_str(query_params, "date_to")
            log_page = self._service.query_activity_log(
                page=page_num,
                page_size=page_size,
                action_filter=action_filter,
                symbol_filter=symbol_filter,
                date_from=date_from,
                date_to=date_to,
            )
            return _json_response(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "items": [item.to_dict() for item in log_page.items],
                    "total": log_page.total,
                    "page": log_page.page,
                    "page_size": log_page.page_size,
                    "total_pages": log_page.total_pages,
                },
            )

        if path == "/api/cleared-positions":
            cleared_items = self._service.get_cleared_positions()
            total_pnl = sum((item.realized_pnl for item in cleared_items), Decimal("0.00"))
            total_fees = sum((item.total_fees for item in cleared_items), Decimal("0.00"))
            win_count = sum(1 for item in cleared_items if item.realized_pnl > Decimal("0"))
            total_count = len(cleared_items)
            win_rate = (
                f"{(Decimal(win_count) / Decimal(total_count)):.6f}"
                if total_count > 0
                else "0.000000"
            )
            return _json_response(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "items": [item.to_dict() for item in cleared_items],
                    "count": total_count,
                    "win_count": win_count,
                    "win_rate": win_rate,
                    "total_realized_pnl": f"{total_pnl:.2f}",
                    "total_fees": f"{total_fees:.2f}",
                },
            )

        if path == "/api/pnl-calendar":
            view = self._parse_query_str(query_params, "view") or "month"
            raw_year = self._parse_query_str(query_params, "year")
            raw_month = self._parse_query_str(query_params, "month")
            year_val: int | None = None
            month_val: int | None = None
            if raw_year:
                try:
                    year_val = int(raw_year)
                except ValueError:
                    return _json_response(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error_code": "INVALID_CALENDAR_YEAR", "message": "year 参数必须为整数"},
                    )
            if raw_month:
                try:
                    month_val = int(raw_month)
                except ValueError:
                    return _json_response(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error_code": "INVALID_CALENDAR_MONTH", "message": "month 参数必须为整数"},
                    )

            cal_result = self._service.get_pnl_calendar(view=view, year=year_val, month=month_val)
            if not cal_result.ok or cal_result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": cal_result.error_code, "message": cal_result.message},
                )
            return _json_response(HTTPStatus.OK, cal_result.value)

        if path == "/api/ocr-config":
            return _json_response(HTTPStatus.OK, {"ok": True, "ocr": self._service.get_ocr_public_config()})

        if path == "/api/export":
            exported_bytes = self._service.export_ledger_json().encode("utf-8")
            return HttpResponseData(
                status=HTTPStatus.OK,
                content_type="application/json; charset=utf-8",
                body=exported_bytes,
                extra_headers=(("Content-Disposition", 'attachment; filename="ledger_backup.json"'),),
            )

        if path == "/api/export/db":
            db_res = self._service.export_db_bytes()
            if not db_res.ok or db_res.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": db_res.error_code, "message": db_res.message},
                )

            return HttpResponseData(
                status=HTTPStatus.OK,
                content_type="application/x-sqlite3",
                body=db_res.value,
                extra_headers=(
                    ("Content-Disposition", 'attachment; filename="ledger_backup.db"'),
                    ("Cache-Control", "no-store"),
                ),
            )

        if path == "/api/watchlist/export":
            wl_bytes = self._service.export_watchlist_json().encode("utf-8")
            return HttpResponseData(
                status=HTTPStatus.OK,
                content_type="application/json; charset=utf-8",
                body=wl_bytes,
                extra_headers=(("Content-Disposition", 'attachment; filename="watchlist_groups.json"'),),
            )

        return _json_response(
            HTTPStatus.NOT_FOUND,
            {"ok": False, "error_code": "NOT_FOUND", "message": "接口不存在"},
        )

    def _handle_post(
        self,
        path: str,
        headers: Mapping[str, str],
        body_bytes: bytes,
    ) -> HttpResponseData:
        """处理只读计算与带 PIN 鉴权的写操作 POST 路由。"""
        if len(body_bytes) > _MAX_BODY_BYTES:
            return _json_response(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"ok": False, "error_code": "BODY_TOO_LARGE", "message": "请求体超过大小限制"},
            )

        if path == "/api/refresh":
            if self._refresh_trigger is not None:
                self._refresh_trigger()
            return _json_response(HTTPStatus.OK, {"ok": True})

        body, parse_error = self._parse_json_body(body_bytes)
        if parse_error is not None or body is None:
            return parse_error or _json_response(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error_code": "INVALID_JSON", "message": "请求体解析失败"},
            )

        if path == "/api/fee-estimate":
            raw_qty = body.get("quantity", 0)
            try:
                quantity = int(raw_qty)
            except (TypeError, ValueError):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": "INVALID_QTY", "message": "成交股数必须为整数"},
                )

            result = self._service.estimate_fee_for_input(
                raw_symbol=str(body.get("symbol", "")),
                side_str=str(body.get("side", "BUY")),
                quantity=quantity,
                price_raw=body.get("price", "0"),
                security_type_str=str(body.get("security_type", "")),
            )
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            breakdown = result.value
            return _json_response(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "commission": str(breakdown.commission),
                    "regulatory_fee": str(breakdown.regulatory_fee),
                    "stamp_duty": str(breakdown.stamp_duty),
                    "transfer_fee": str(breakdown.transfer_fee),
                    "total": str(breakdown.total),
                },
            )

        if not self._verify_write_pin(headers):
            self._metrics.increment("web_auth_denied")
            return _json_response(
                HTTPStatus.UNAUTHORIZED,
                {"ok": False, "error_code": "UNAUTHORIZED", "message": "写入 PIN 校验失败"},
            )

        if path == "/api/trades":
            raw_qty = body.get("quantity")
            if not isinstance(raw_qty, int) or isinstance(raw_qty, bool):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": "INVALID_QTY", "message": "成交股数必须为整数"},
                )

            result = self._service.record_trade(
                raw_symbol=str(body.get("symbol", "")),
                side_str=str(body.get("side", "")),
                quantity=raw_qty,
                price_raw=body.get("price", "0"),
                name=str(body.get("name", "")),
                security_type_str=str(body.get("security_type", "")),
                fee_override_raw=body.get("fee_override"),
                execution_time=body.get("execution_time", ""),
            )
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            if self._refresh_trigger is not None:
                self._refresh_trigger()
            return _json_response(HTTPStatus.OK, {"ok": True, "trade": result.value.to_dict()})

        if path in ("/api/trades/undo/preview", "/api/trades/undo"):
            record_id = body.get("record_id")
            undo_token = body.get("undo_token")
            preview = path.endswith("/preview")
            confirmation_token = None if preview else body.get("confirmation_token")
            valid_identity = type(record_id) is int and isinstance(undo_token, str)
            if not valid_identity or (not preview and not isinstance(confirmation_token, str)):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": "INVALID_TRADE_UNDO", "message": "请重新打开撤销预览并确认"},
                )
            result = self._service.undo_trade(record_id, undo_token, confirmation_token)
            if not result.ok or result.value is None:
                error_status = HTTPStatus.CONFLICT
                if result.error_code == "INVALID_TRADE_UNDO":
                    error_status = HTTPStatus.BAD_REQUEST
                elif result.error_code in ("TRADE_UNDO_READ_FAILED", "TRADE_UNDO_SAVE_FAILED"):
                    error_status = HTTPStatus.INTERNAL_SERVER_ERROR
                return _json_response(
                    error_status,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )
            if isinstance(result.value, TradeUndoPreview):
                return _json_response(HTTPStatus.OK, {"ok": True, **result.value.to_dict()})
            if self._refresh_trigger is not None:
                self._refresh_trigger()
            return _json_response(HTTPStatus.OK, {"ok": True, "snapshot": serialize_snapshot(result.value)})

        if path == "/api/cash-transfer":
            result = self._service.record_cash_transfer(
                body.get("amount", "0"),
                note=str(body.get("note", "")),
            )
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            return _json_response(HTTPStatus.OK, {"ok": True, "snapshot": serialize_snapshot(result.value)})

        if path == "/api/calibrate":
            positions_raw = body.get("positions", [])
            if not isinstance(positions_raw, list):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": "INVALID_POSITIONS", "message": "positions 必须为数组"},
                )

            result = self._service.calibrate_snapshot(
                cash_available_raw=body.get("cash_available", "0"),
                cash_frozen_raw=body.get("cash_frozen", "0"),
                positions_input=positions_raw,
                prev_close_total_asset_raw=body.get("prev_close_total_asset"),
            )
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            if self._refresh_trigger is not None:
                self._refresh_trigger()
            return _json_response(HTTPStatus.OK, {"ok": True, "snapshot": serialize_snapshot(result.value)})

        if path == "/api/fee-profile":
            result = self._service.update_fee_profile(body)
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            return _json_response(HTTPStatus.OK, {"ok": True, "fee_profile": result.value.to_dict()})

        if path == "/api/settings":
            result = self._service.update_runtime_settings(body)
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            if self._refresh_trigger is not None:
                self._refresh_trigger()
            return _json_response(HTTPStatus.OK, {"ok": True, "runtime_settings": result.value.to_dict()})

        if path == "/api/monitor-config":
            result = self._service.update_web_monitor_config(body)
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            if self._refresh_trigger is not None:
                self._refresh_trigger()
            return _json_response(HTTPStatus.OK, {"ok": True, "monitor_config": result.value.to_dict()})

        if path == "/api/market-cache/clear":
            if self._chart_service is None:
                return _json_response(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"ok": False, "error_code": "CHART_UNAVAILABLE", "message": "行情缓存服务未启用"},
                )

            stats = self._chart_service.clear_cache()
            return _json_response(HTTPStatus.OK, {"ok": True, "stats": stats.to_dict()})

        if path == "/api/ocr-config":
            result = self._service.update_ocr_config(body)
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            return _json_response(HTTPStatus.OK, {"ok": True, "ocr": result.value})

        if path == "/api/trades/batch":
            entries_raw = body.get("entries", [])
            if not isinstance(entries_raw, list):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": "INVALID_ENTRIES", "message": "entries 必须为数组"},
                )

            result = self._service.apply_trade_batch(
                entries=entries_raw,
                reset_ledger=bool(body.get("reset_ledger", False)),
                final_cash_raw=body.get("final_cash_balance"),
            )
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            if self._refresh_trigger is not None:
                self._refresh_trigger()
            return _json_response(HTTPStatus.OK, {"ok": True, "snapshot": serialize_snapshot(result.value)})

        if path == "/api/watchlist/groups":
            result = self._service.upsert_watchlist_group(
                group_id=str(body.get("group_id", "")),
                name=str(body.get("name", "")),
            )
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            return _json_response(HTTPStatus.OK, {"ok": True, "snapshot": serialize_snapshot(result.value)})

        if path == "/api/watchlist/groups/delete":
            result = self._service.delete_watchlist_group(str(body.get("group_id", "")))
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            return _json_response(HTTPStatus.OK, {"ok": True, "snapshot": serialize_snapshot(result.value)})

        if path == "/api/watchlist/items":
            items_raw = body.get("items", [])
            if not isinstance(items_raw, list):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": "INVALID_ITEMS", "message": "items 必须为数组"},
                )

            raw_group_ids = body.get("group_ids")
            if isinstance(raw_group_ids, list) and raw_group_ids:
                group_ids = [str(gid) for gid in raw_group_ids]
            else:
                group_ids = [str(body.get("group_id", "default"))]

            result = self._service.add_watchlist_items_to_groups(
                group_ids=group_ids,
                items_input=items_raw,
            )
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            if self._refresh_trigger is not None:
                self._refresh_trigger()
            return _json_response(HTTPStatus.OK, {"ok": True, "snapshot": serialize_snapshot(result.value)})

        if path == "/api/watchlist/item-groups":
            raw_group_ids = body.get("group_ids", [])
            if not isinstance(raw_group_ids, list):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": "INVALID_GROUP_IDS", "message": "group_ids 必须为数组"},
                )

            result = self._service.set_watchlist_item_groups(
                raw_symbol=str(body.get("symbol", "")),
                group_ids=[str(gid) for gid in raw_group_ids],
                name=str(body.get("name", "")),
                note=str(body.get("note", "")),
            )
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            if self._refresh_trigger is not None:
                self._refresh_trigger()
            return _json_response(HTTPStatus.OK, {"ok": True, "snapshot": serialize_snapshot(result.value)})

        if path == "/api/watchlist/import":
            replace_all = bool(body.get("replace_all", False))
            if "json_text" in body:
                json_text = str(body.get("json_text", ""))
            else:
                json_text = json.dumps(body, ensure_ascii=False)

            result = self._service.import_watchlist_json(json_text, replace_all=replace_all)
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            if self._refresh_trigger is not None:
                self._refresh_trigger()
            return _json_response(HTTPStatus.OK, {"ok": True, "snapshot": serialize_snapshot(result.value)})

        if path == "/api/watchlist/items/remove":
            result = self._service.remove_watchlist_item(
                group_id=str(body.get("group_id", "default")),
                raw_symbol=str(body.get("symbol", "")),
            )
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            return _json_response(HTTPStatus.OK, {"ok": True, "snapshot": serialize_snapshot(result.value)})

        if path == "/api/import/json":
            json_text = str(body.get("json_text", ""))
            result = self._service.import_ledger_json(json_text)
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            if self._refresh_trigger is not None:
                self._refresh_trigger()
            return _json_response(HTTPStatus.OK, {"ok": True, "snapshot": serialize_snapshot(result.value)})

        if path == "/api/import/db":
            content_b64 = str(body.get("content_base64", "")).strip()
            try:
                raw_bytes = base64.b64decode(content_b64, validate=True)
            except ValueError:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": "INVALID_BASE64", "message": "数据库文件 Base64 解码失败"},
                )

            result = self._service.import_db_bytes(raw_bytes)
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            if self._refresh_trigger is not None:
                self._refresh_trigger()
            return _json_response(HTTPStatus.OK, {"ok": True, "snapshot": serialize_snapshot(result.value)})

        if path == "/api/import/broker-table":
            content_b64 = str(body.get("content_base64", "")).strip()
            try:
                raw_bytes = base64.b64decode(content_b64, validate=True)
            except ValueError:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": "INVALID_BASE64", "message": "文件内容 Base64 解码失败"},
                )

            result = self._service.parse_broker_export_draft(raw_bytes)
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            return _json_response(HTTPStatus.OK, {"ok": True, "draft": result.value})

        if path == "/api/import/ocr":
            image_b64 = str(body.get("image_base64", "")).strip()
            mime_type = str(body.get("mime_type", "image/png")).strip() or "image/png"
            ocr_mode = str(body.get("mode", "holdings")).strip().lower() or "holdings"
            try:
                image_bytes = base64.b64decode(image_b64, validate=True)
            except ValueError:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": "INVALID_BASE64", "message": "图片 Base64 解码失败"},
                )

            result = self._service.parse_ocr_screenshot_draft(
                image_bytes,
                mime_type=mime_type,
                mode=ocr_mode,
            )
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )

            return _json_response(HTTPStatus.OK, {"ok": True, "draft": result.value})

        if path == "/api/pnl-calendar/record":
            result = self._service.upsert_daily_pnl_record(
                trading_date_raw=body.get("trading_date"),
                daily_pnl_raw=body.get("daily_pnl"),
                daily_pnl_rate_raw=body.get("daily_pnl_rate"),
                total_asset_raw=body.get("total_asset"),
                prev_close_total_asset_raw=body.get("prev_close_total_asset"),
                net_cash_transfer_raw=body.get("net_cash_transfer"),
                note=str(body.get("note", "")),
            )
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )
            return _json_response(HTTPStatus.OK, {"ok": True, "record": result.value.to_dict()})

        if path == "/api/pnl-calendar/delete":
            result = self._service.delete_daily_pnl_record(body.get("trading_date"))
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )
            return _json_response(HTTPStatus.OK, {"ok": True, "deleted": result.value})

        if path == "/api/pnl-calendar/backfill":
            if self._chart_service is None:
                return _json_response(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"ok": False, "error_code": "CHART_UNAVAILABLE", "message": "图表服务未启用，无法拉取日 K 回填"},
                )

            overwrite_existing = bool(body.get("overwrite_existing", False))
            chart_service = self._chart_service
            result = self._service.backfill_daily_pnl_from_history(
                kline_loader=lambda sym: chart_service.get_chart(sym, ChartPeriod.D1, force_refresh=False).bars,
                overwrite_existing=overwrite_existing,
            )
            if not result.ok or result.value is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error_code": result.error_code, "message": result.message},
                )
            return _json_response(HTTPStatus.OK, {"ok": True, **result.value})

        return _json_response(
            HTTPStatus.NOT_FOUND,
            {"ok": False, "error_code": "NOT_FOUND", "message": "接口不存在"},
        )

    def _serve_static_asset(self, filename: str) -> HttpResponseData:
        """按严格白名单返回本地静态前端文件，杜绝路径穿越风险。"""
        clean_name = filename.strip()
        mime_type = _STATIC_ASSET_MIME_TYPES.get(clean_name)
        if mime_type is None:
            return _json_response(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error_code": "ASSET_NOT_FOUND", "message": "静态资源不存在"},
            )

        target_path = _ASSETS_DIR / clean_name
        if not target_path.is_file():
            return _json_response(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error_code": "ASSET_MISSING", "message": "静态资源文件缺失"},
            )

        return HttpResponseData(
            status=HTTPStatus.OK,
            content_type=mime_type,
            body=target_path.read_bytes(),
            extra_headers=(("Cache-Control", "no-store"),),
        )

    def _serve_static_font(self, filename: str) -> HttpResponseData:
        """按白名单直出项目内置开源点阵像素字体并附带长效缓存头，局域网仅首次拉取。"""
        clean_name = filename.strip()
        mime_type = _STATIC_FONT_MIME_TYPES.get(clean_name)
        if mime_type is None:
            return _json_response(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error_code": "FONT_NOT_FOUND", "message": "字体资源不存在"},
            )

        for directory in _FONT_SEARCH_DIRS:
            candidate = directory / clean_name
            if candidate.is_file():
                return HttpResponseData(
                    status=HTTPStatus.OK,
                    content_type=mime_type,
                    body=candidate.read_bytes(),
                    extra_headers=(("Cache-Control", "public, max-age=604800, immutable"),),
                )

        return _json_response(
            HTTPStatus.NOT_FOUND,
            {"ok": False, "error_code": "FONT_MISSING", "message": "点阵字体文件未安装"},
        )

    def _build_single_chart_payload(
        self,
        norm_sym: str,
        period: ChartPeriod,
        force_flag: bool,
    ) -> dict[str, object]:
        """构造单个标的指定周期的图表与实时估值响应字典（供单图与批量接口共用）。"""
        assert self._chart_service is not None
        chart_snap = self._chart_service.get_chart(norm_sym, period, force_refresh=force_flag)
        avg_cost = self._service.get_position_avg_cost(norm_sym)
        live_quote = self._service.get_quote(norm_sym)
        sec_type = infer_security_type(norm_sym)
        valuation = self._build_chart_valuation_payload(live_quote, sec_type)
        payload = chart_snap.to_dict()
        payload["ok"] = True
        payload["security_type"] = sec_type.value
        payload["avg_cost_price"] = str(avg_cost) if avg_cost is not None else None
        payload["valuation"] = valuation
        return payload

    @staticmethod
    def _parse_batch_chart_specs(
        raw_items: str,
        raw_symbols: str,
        default_period: ChartPeriod,
    ) -> list[tuple[str, ChartPeriod]]:
        """解析批量图表请求项（支持 symbol:period 混合或 symbols+period），限流最多 20 项。"""
        tokens: list[str] = []
        if raw_items:
            tokens = [tok.strip() for tok in raw_items.split(",") if tok.strip()]
        elif raw_symbols:
            tokens = [tok.strip() for tok in raw_symbols.split(",") if tok.strip()]

        specs: list[tuple[str, ChartPeriod]] = []
        seen: set[tuple[str, ChartPeriod]] = set()
        for token in tokens:
            if len(specs) >= _MAX_BATCH_CHART_ITEMS:
                break
            if ":" in token:
                sym_part, period_part = token.split(":", 1)
                period = normalize_chart_period(period_part, default=default_period)
            else:
                sym_part = token
                period = default_period
            try:
                norm_sym = normalize_symbol(sym_part)
            except ValueError:
                continue
            pair = (norm_sym, period)
            if pair in seen:
                continue
            seen.add(pair)
            specs.append(pair)
        return specs

    @staticmethod
    def _build_chart_valuation_payload(
        quote: Quote | None,
        security_type: SecurityType,
    ) -> dict[str, object]:
        """构造图表接口附带的实时盘口与估值指标字典（ETF 隐藏 PE/PB）。"""
        if quote is None:
            return {
                "last_price": None,
                "prev_close": None,
                "open_price": None,
                "high_price": None,
                "low_price": None,
                **_serialize_valuation_fields(object()),
            }

        fields = _serialize_valuation_fields(quote)
        if security_type == SecurityType.ETF:
            fields["pe_dynamic"] = None
            fields["pe_static"] = None
            fields["pe_ttm"] = None
            fields["pb"] = None

        return {
            "last_price": str(quote.last_price),
            "prev_close": str(quote.prev_close),
            "open_price": str(quote.open_price),
            "high_price": str(quote.high_price),
            "low_price": str(quote.low_price),
            **fields,
        }

    def _parse_query_str(self, query_params: dict[str, list[str]], key: str) -> str:
        """从 URL 查询参数安全读取首个字符串值。"""
        values = query_params.get(key)
        if not values:
            return ""
        return str(values[0]).strip()

    def _parse_query_int(
        self,
        query_params: dict[str, list[str]],
        key: str,
        default_val: int,
        min_val: int,
        max_val: int,
    ) -> int:
        """从 URL 查询参数安全解析并钳制整数分页参数。"""
        raw = self._parse_query_str(query_params, key)
        if not raw:
            return default_val
        try:
            parsed = int(raw)
        except ValueError:
            return default_val
        return max(min_val, min(max_val, parsed))

    def _verify_write_pin(self, headers: Mapping[str, str]) -> bool:
        """常量时间比对请求头中的写入 PIN（大小写不敏感匹配头名）。"""
        if not self._write_pin:
            return True

        supplied = ""
        for header_name, header_value in headers.items():
            if header_name.lower() == "x-write-pin":
                supplied = str(header_value).strip()
                break

        return hmac.compare_digest(supplied, self._write_pin)

    def _parse_json_body(self, body_bytes: bytes) -> tuple[dict[str, object] | None, HttpResponseData | None]:
        """解析并校验 JSON 对象请求体。"""
        if not body_bytes:
            return {}, None

        try:
            parsed = json.loads(body_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, _json_response(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error_code": "INVALID_JSON", "message": "请求体不是合法 JSON"},
            )

        if not isinstance(parsed, dict):
            return None, _json_response(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error_code": "INVALID_JSON", "message": "请求体根节点必须为 JSON 对象"},
            )

        return parsed, None


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    """允许端口快速复用的多线程 HTTP 服务，避免 systemd 重启时触发 TIME_WAIT 端口占用。"""

    allow_reuse_address = True


class StockWebServer:
    """内嵌式多线程局域网 Web 管理服务。

    线程安全：start/stop 可由主线程调用，工作线程统一委托 WebApiRouter。
    """

    def __init__(
        self,
        host: str,
        port: int,
        portfolio_service: PortfolioService,
        metrics: MetricsRegistry,
        write_pin: str = "",
        refresh_trigger: Callable[[], None] | None = None,
        chart_service: MarketChartService | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._router = WebApiRouter(
            portfolio_service=portfolio_service,
            metrics=metrics,
            write_pin=write_pin,
            refresh_trigger=refresh_trigger,
            chart_service=chart_service,
        )
        handler_cls = self._build_handler_class()
        self._httpd = _ReusableThreadingHTTPServer((self._host, self._port), handler_cls)
        self._httpd.daemon_threads = True
        self._thread: threading.Thread | None = None

    @property
    def bound_port(self) -> int:
        """返回实际绑定的 TCP 端口号。"""
        return int(self._httpd.server_address[1])

    def start(self) -> None:
        """在后台守护线程中启动 HTTP 服务。"""
        if self._thread is not None and self._thread.is_alive():
            return

        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="lan-web-server",
            daemon=True,
        )
        self._thread.start()
        _LOGGER.info("局域网 Web 服务已监听: http://%s:%d", self._host, self.bound_port)

    def stop(self) -> None:
        """关闭 HTTP 服务并释放监听套接字。"""
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        _LOGGER.info("局域网 Web 服务已停止")

    def _build_handler_class(self) -> type[BaseHTTPRequestHandler]:
        """构造委托给 WebApiRouter 的 HTTP 请求处理器类。"""
        router = self._router

        class RequestHandler(BaseHTTPRequestHandler):
            """薄 HTTP 传输适配器。"""

            def log_message(self, format_str: str, *args: object) -> None:
                """将标准库访问日志转发至统一日志模块。"""
                _LOGGER.debug("HTTP %s - %s", self.address_string(), format_str % args)

            def do_GET(self) -> None:
                """转发 GET 请求至 WebApiRouter。"""
                response = router.dispatch("GET", self.path, dict(self.headers.items()))
                self._write_response(response)

            def do_POST(self) -> None:
                """转发 POST 请求至 WebApiRouter。"""
                raw_length = self.headers.get("Content-Length", "0")
                try:
                    content_length = int(raw_length)
                except ValueError:
                    self._write_response(
                        _json_response(
                            HTTPStatus.BAD_REQUEST,
                            {"ok": False, "error_code": "INVALID_LENGTH", "message": "非法 Content-Length"},
                        )
                    )
                    return

                if content_length < 0 or content_length > _MAX_BODY_BYTES:
                    self._write_response(
                        _json_response(
                            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                            {"ok": False, "error_code": "BODY_TOO_LARGE", "message": "请求体超过大小限制"},
                        )
                    )
                    return

                body_bytes = self.rfile.read(content_length) if content_length > 0 else b""
                response = router.dispatch("POST", self.path, dict(self.headers.items()), body_bytes)
                self._write_response(response)

            def _write_response(self, response: HttpResponseData) -> None:
                """向 HTTP 套接字写出状态码、头信息与响应体。"""
                self.send_response(int(response.status))
                self.send_header("Content-Type", response.content_type)
                self.send_header("Content-Length", str(len(response.body)))
                for header_name, header_value in response.extra_headers:
                    self.send_header(header_name, header_value)
                self.end_headers()
                self.wfile.write(response.body)

        return RequestHandler
