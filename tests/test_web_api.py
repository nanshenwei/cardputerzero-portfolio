"""局域网 Web 管理后台 API 集成测试（基于 WebApiRouter 无套接字全链路验证）。

职责：验证首页 HTML、健康指标、PIN 鉴权拦截、税费预估、记买卖、减仓均价不变、
      快照校准、长江导出表导入草稿、OCR 未配置显式提示与 JSON 备份导出恢复全链路。
"""

from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import base64
import json
import os
import re
import sqlite3
import stat
import tempfile
import unittest
from unittest.mock import patch

from carputer_stock.config import load_app_config
from carputer_stock.domain.calculator import record_trade
from carputer_stock.domain.market_hours import CHINA_TZ
from carputer_stock.domain.models import ChartPeriod, IntradayPoint, KlineBar, PortfolioLedger, TradeSide
from carputer_stock.infra.chart_provider import ChartProvider, IntradaySeriesResult, KlineSeriesResult
from carputer_stock.infra.ledger_store import LedgerStore
from carputer_stock.infra.market_cache_store import SqliteMarketCacheStore
from carputer_stock.infra.observability import MetricsRegistry
from carputer_stock.infra.ocr_provider import OcrHoldingsDraft, OcrProvider, OcrTradesDraft, OcrWatchlistDraft
from carputer_stock.infra.sqlite_store import SqliteLedgerStore
from carputer_stock.service.daemon_client import DaemonSnapshotClient, deserialize_ui_state_payload
from carputer_stock.service.market_chart_service import MarketChartService
from carputer_stock.service.portfolio_service import PortfolioService
from carputer_stock.web.server import WebApiRouter


class TestWebApiIntegration(unittest.TestCase):
    """通过 WebApiRouter 进行零端口依赖的端到端请求测试。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self._metrics = MetricsRegistry()
        store = LedgerStore(root / "ledger.json", root / "backups", metrics=self._metrics)
        fixed_now = datetime(2026, 11, 27, 11, 0, tzinfo=CHINA_TZ)
        self._config_path = root / "local.json"
        self._service = PortfolioService(
            store=store,
            metrics=self._metrics,
            config_path=self._config_path,
            clock=lambda: fixed_now,
        )
        self._refresh_count = 0

        def _on_refresh() -> None:
            self._refresh_count += 1

        self._router = WebApiRouter(
            portfolio_service=self._service,
            metrics=self._metrics,
            write_pin="2468",
            refresh_trigger=_on_refresh,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _call_json(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
        pin: str | None = None,
    ) -> tuple[int, dict[str, object]]:
        headers: dict[str, str] = {}
        body = b""
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if pin is not None:
            headers["X-Write-Pin"] = pin

        response = self._router.dispatch(method, path, headers, body)
        return int(response.status), json.loads(response.body.decode("utf-8"))

    def test_ocr_key_belongs_to_endpoint_origin(self) -> None:
        def save(endpoint, key=""):
            status, result = self._call_json(
                "POST", "/api/ocr-config", {"endpoint_url": endpoint, "api_key": key}, pin="2468",
            )
            self.assertEqual(status, 200)
            return result["ocr"]

        saved = save("https://model.example/v1", "unit-test-credential")
        self.assertEqual(saved["api_key_masked"], "****")
        self.assertNotIn("unit-test-credential", json.dumps(saved))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self._config_path.stat().st_mode), 0o600)
        self.assertTrue(save("https://MODEL.example:443/v2")["has_api_key"])
        self.assertEqual(load_app_config(self._config_path).ocr.api_key, "unit-test-credential")
        for changed in ("https://other.example/v1", "https://model.example:8443/v1", "http://model.example/v1", ""):
            with self.subTest(endpoint=changed):
                save("https://model.example/v1", "unit-test-credential")
                self.assertFalse(save(changed)["has_api_key"])
                self.assertEqual(load_app_config(self._config_path).ocr.api_key, "")
        self.assertTrue(save("https://other.example/v1", "replacement")["has_api_key"])
        self.assertEqual(load_app_config(self._config_path).ocr.api_key, "replacement")

    def test_end_to_end_pin_trade_calibrate_import_export(self) -> None:
        # 1. 首页 HTML 与只读健康检查（确保批量流水默认采用安全的追加模式，防误清空原账本）
        home_resp = self._router.dispatch("GET", "/", {})
        self.assertEqual(int(home_resp.status), 200)
        home_html = home_resp.body.decode("utf-8")
        self.assertIn("<title>CardputerZero Portfolio</title>", home_html)
        append_opt_pos = home_html.find('<option value="false" selected>追加记入当前账本')
        reset_opt_pos = home_html.find('<option value="true">清空原持仓与历史')
        self.assertGreater(append_opt_pos, 0)
        self.assertGreater(reset_opt_pos, append_opt_pos)
        self.assertIn('id="ocrPasteZone"', home_html)
        panels_resp = self._router.dispatch("GET", "/assets/panels.js", {})
        self.assertEqual(int(panels_resp.status), 200)
        panels_js = panels_resp.body.decode("utf-8")
        self.assertIn("window.confirm(warnText)", panels_js)
        self.assertIn("handleOcrPaste", panels_js)

        status, health = self._call_json("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["pin_enabled"])

        # 2. 税费预估（只读免 PIN）
        status, fee_res = self._call_json(
            "POST",
            "/api/fee-estimate",
            {"symbol": "600519", "side": "BUY", "price": "100", "quantity": 100},
        )
        self.assertEqual(status, 200)
        self.assertEqual(fee_res["total"], "5.10")

        # 3. 错误 PIN 拦截写接口并递增拒绝计数
        status, denied = self._call_json(
            "POST",
            "/api/cash-transfer",
            {"amount": "50000"},
            pin="0000",
        )
        self.assertEqual(status, 401)
        self.assertEqual(denied["error_code"], "UNAUTHORIZED")
        self.assertEqual(self._metrics.snapshot().counters["web_auth_denied"], 1)

        # 4. 正确 PIN 银证转入 + 记买入 + 记减仓（验证均价不变、落袋与保本价分算）
        status, _ = self._call_json("POST", "/api/cash-transfer", {"amount": "20000"}, pin="2468")
        self.assertEqual(status, 200)

        status, buy_res = self._call_json(
            "POST",
            "/api/trades",
            {"symbol": "600519", "side": "BUY", "price": "60", "quantity": 200, "fee_override": "0"},
            pin="2468",
        )
        self.assertEqual(status, 200)
        self.assertTrue(buy_res["ok"])

        status, sell_res = self._call_json(
            "POST",
            "/api/trades",
            {"symbol": "600519", "side": "SELL", "price": "70", "quantity": 100, "fee_override": "0"},
            pin="2468",
        )
        self.assertEqual(status, 200)
        self.assertTrue(sell_res["ok"])
        self.assertGreaterEqual(self._refresh_count, 2)

        status, snap = self._call_json("GET", "/api/snapshot")
        self.assertEqual(status, 200)
        pos = snap["positions"][0]
        self.assertEqual(pos["avg_cost_price"], "60.0000")
        self.assertEqual(pos["realized_pnl_cum"], "1000.00")
        self.assertEqual(pos["diluted_cost_price"], "50.0000")

        # 5. 解析长江证券导出表返回草稿 Diff（不直接覆盖账本）
        csv_bytes = "证券代码,证券名称,当前持仓,成本价\n510300,沪深300ETF,1000,3.90\n".encode("utf-8")
        status, import_res = self._call_json(
            "POST",
            "/api/import/broker-table",
            {"content_base64": base64.b64encode(csv_bytes).decode("ascii")},
            pin="2468",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(import_res["draft"]["positions"]), 1)

        # 6. OCR 未配置时明确返回 OCR_NOT_CONFIGURED（遵守 §5 禁止假完整）
        status, ocr_res = self._call_json(
            "POST",
            "/api/import/ocr",
            {"image_base64": base64.b64encode(b"fake_png").decode("ascii"), "mime_type": "image/png"},
            pin="2468",
        )
        self.assertEqual(status, 400)
        self.assertEqual(ocr_res["error_code"], "OCR_NOT_CONFIGURED")

        # 7. 运行与背光设置热更新接口校验
        status, settings_res = self._call_json(
            "POST",
            "/api/settings",
            {
                "trading_poll_seconds": "2.5",
                "idle_poll_seconds": "60",
                "screen_off_idle_seconds": 180,
                "screen_schedule_enabled": True,
                "screen_schedule_keep_on": False,
                "zeropower_takeover": False,
                "backlight_takeover": True,
                "backlight_active_percent": 80,
                "backlight_dim_percent": 15,
                "backlight_idle_timeout_seconds": 180,
            },
            pin="2468",
        )
        self.assertEqual(status, 200)
        self.assertEqual(settings_res["runtime_settings"]["trading_poll_seconds"], 2.5)
        self.assertEqual(settings_res["runtime_settings"]["screen_off_idle_seconds"], 180)
        self.assertTrue(settings_res["runtime_settings"]["screen_schedule_enabled"])
        self.assertFalse(settings_res["runtime_settings"]["screen_schedule_keep_on"])
        self.assertFalse(settings_res["runtime_settings"]["zeropower_takeover"])
        self.assertTrue(settings_res["runtime_settings"]["backlight_takeover"])

        # 8. AI 视觉接口配置热更新与脱敏回显
        status, ocr_cfg = self._call_json(
            "POST",
            "/api/ocr-config",
            {
                "endpoint_url": "https://openrouter.ai/api/v1/chat/completions",
                "model": "google/gemini-2.5-flash",
                "api_key": "demo-0000-key",
                "timeout_seconds": 30,
            },
            pin="2468",
        )
        self.assertEqual(status, 200)
        self.assertTrue(ocr_cfg["ocr"]["is_configured"])
        self.assertNotIn("0000", str(ocr_cfg["ocr"]["api_key_masked"]))

        # 9. 自选股多分组 CRUD、单票多归属、以及 JSON 导出/导入（不影响持仓与资金）
        status, grp_res = self._call_json(
            "POST",
            "/api/watchlist/groups",
            {"group_id": "ai", "name": "AI算力"},
            pin="2468",
        )
        self.assertEqual(status, 200)
        status, grp2_res = self._call_json(
            "POST",
            "/api/watchlist/groups",
            {"group_id": "semi", "name": "半导体"},
            pin="2468",
        )
        self.assertEqual(status, 200)
        status, wl_res = self._call_json(
            "POST",
            "/api/watchlist/items",
            {"group_ids": ["ai", "semi"], "items": [{"symbol": "603296", "note": "观察"}, {"symbol": "589560"}]},
            pin="2468",
        )
        self.assertEqual(status, 200)
        self.assertIn("sh603296", self._service.get_tracked_symbols())
        self.assertIn("sh589560", self._service.get_tracked_symbols())
        # 同一只股票同时存在于 ai 和 semi 两个分组，但 tracked_symbols 自动去重
        self.assertEqual(self._service.get_tracked_symbols().count("sh603296"), 1)

        # 通过 item-groups 将 589560 改为仅归属 default 与 ai 两组
        status, ig_res = self._call_json(
            "POST",
            "/api/watchlist/item-groups",
            {"symbol": "589560", "group_ids": ["default", "ai"]},
            pin="2468",
        )
        self.assertEqual(status, 200)
        group_symbols = {
            g["group_id"]: [item["symbol"] for item in g["items"]]
            for g in ig_res["snapshot"]["watchlist_groups"]
        }
        self.assertIn("sh589560", group_symbols["default"])
        self.assertIn("sh589560", group_symbols["ai"])
        self.assertNotIn("sh589560", group_symbols["semi"])

        # 自选股 JSON 导出与替换导入（不影响已有持仓）
        wl_export = self._router.dispatch("GET", "/api/watchlist/export", {})
        self.assertEqual(int(wl_export.status), 200)
        import_payload = json.dumps(
            {
                "watchlist_groups": [
                    {
                        "group_id": "core",
                        "name": "非常打算持有",
                        "items": [{"symbol": "600584", "name": "长电科技"}, {"symbol": "000938", "name": "紫光股份"}],
                    },
                    {
                        "group_id": "chip",
                        "name": "半导体",
                        "items": [{"symbol": "600584", "name": "长电科技"}, {"symbol": "603893", "name": "瑞芯微"}],
                    },
                ]
            },
            ensure_ascii=False,
        )
        status, wl_imp = self._call_json(
            "POST",
            "/api/watchlist/import",
            {"json_text": import_payload, "replace_all": True},
            pin="2468",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(wl_imp["snapshot"]["watchlist_groups"]), 2)
        # 验证原持仓 600519 毫发无损
        self.assertEqual(wl_imp["snapshot"]["positions"][0]["symbol"], "sh600519")

        # 10. 批量交易流水入账（含精确手续费与减仓均价不变）
        status, batch_res = self._call_json(
            "POST",
            "/api/trades/batch",
            {
                "reset_ledger": True,
                "final_cash_balance": "54448.51",
                "entries": [
                    {"trade_date": "2026-11-13", "action": "CASH_IN", "amount": "50000"},
                    {
                        "trade_date": "2026-11-20",
                        "action": "BUY",
                        "symbol": "603296",
                        "name": "华勤技术",
                        "quantity": 200,
                        "price": "58.490",
                        "fee_total": "5.12",
                    },
                    {
                        "trade_date": "2026-11-27",
                        "action": "SELL",
                        "symbol": "603296",
                        "name": "华勤技术",
                        "quantity": 100,
                        "price": "64.460",
                        "fee_total": "8.28",
                    },
                ],
            },
            pin="2468",
        )
        self.assertEqual(status, 200)
        pos_after = batch_res["snapshot"]["positions"][0]
        self.assertEqual(pos_after["quantity"], 100)
        # (200 * 58.49 + 5.12) / 200 = 58.5156，减仓后均价严格不变
        self.assertEqual(pos_after["avg_cost_price"], "58.5156")
        self.assertEqual(batch_res["snapshot"]["cash_available"], "54448.51")

        # 11. /api/ui-state 守护接口与前台客户端反序列化无损往返校验
        client = DaemonSnapshotClient("http://127.0.0.1:18080")
        self.assertIsNone(client.get_metrics().last_quote_latency_ms)
        status, ui_state_payload = self._call_json("GET", "/api/ui-state")
        self.assertEqual(status, 200)
        restored_snap, restored_settings, restored_metrics = deserialize_ui_state_payload(ui_state_payload)
        self.assertEqual(len(restored_snap.positions), 1)
        self.assertEqual(restored_snap.positions[0].symbol, "sh603296")
        self.assertEqual(len(restored_snap.watchlist_groups), 2)
        self.assertEqual(restored_settings.trading_poll_seconds, 2.5)
        self.assertTrue(restored_settings.backlight_takeover)
        self.assertGreater(restored_metrics.counters.get("web_requests", 0), 0)

        # 12. JSON 备份导出与恢复
        export_resp = self._router.dispatch("GET", "/api/export", {})
        self.assertEqual(int(export_resp.status), 200)
        status, restore_res = self._call_json(
            "POST",
            "/api/import/json",
            {"json_text": export_resp.body.decode("utf-8")},
            pin="2468",
        )
        self.assertEqual(status, 200)
        self.assertTrue(restore_res["ok"])


class _FakeTradesOcrProvider(OcrProvider):
    """测试用交易流水 OCR 桩适配器。"""

    def __init__(self, draft: OcrTradesDraft) -> None:
        self._draft = draft

    def recognize_holdings(self, image_bytes: bytes, mime_type: str = "image/png") -> OcrHoldingsDraft:
        _ = (image_bytes, mime_type)
        return OcrHoldingsDraft(cash_available=None, positions=(), warnings=())

    def recognize_trades(self, image_bytes: bytes, mime_type: str = "image/png") -> OcrTradesDraft:
        _ = (image_bytes, mime_type)
        return self._draft

    def recognize_watchlist(self, image_bytes: bytes, mime_type: str = "image/png") -> OcrWatchlistDraft:
        _ = (image_bytes, mime_type)
        return OcrWatchlistDraft(items=(), warnings=())


class TestSqliteWebApiAndOcrDedup(unittest.TestCase):
    """测试 SQLite 后端下的分页流水查询、.db 备份恢复与 AI 交易流水多重集合查重。"""

    def test_activity_log_db_backup_and_ocr_multiset_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            metrics = MetricsRegistry()
            store = SqliteLedgerStore(
                db_path=root / "ledger.db",
                backup_dir=root / "backups",
                metrics=metrics,
            )
            fixed_now = datetime(2026, 11, 30, 14, 0, tzinfo=CHINA_TZ)
            fake_draft = OcrTradesDraft(
                final_cash_balance=Decimal("10000.00"),
                entries=(
                    {
                        "trade_date": "2026-11-30",
                        "symbol": "",
                        "name": "银行转存",
                        "action": "CASH_IN",
                        "quantity": 0,
                        "price": "0",
                        "amount": "50000.000",
                        "fee_total": "0.00",
                        "selected": True,
                    },
                    {
                        "trade_date": "2026-11-30",
                        "symbol": "sh600519",
                        "name": "贵州茅台",
                        "action": "BUY",
                        "quantity": 100,
                        "price": "150.000",
                        "amount": "-15005.00",
                        "fee_total": "5.00",
                        "selected": True,
                    },
                    {
                        "trade_date": "2026-11-30",
                        "symbol": "sh600519",
                        "name": "贵州茅台",
                        "action": "BUY",
                        "quantity": 100,
                        "price": "150.000",
                        "amount": "-15005.00",
                        "fee_total": "5.00",
                        "selected": True,
                    },
                    {
                        "trade_date": "2026-11-30",
                        "symbol": "sh600519",
                        "name": "贵州茅台",
                        "action": "SELL",
                        "quantity": 100,
                        "price": "155.00",
                        "amount": "15490.00",
                        "fee_total": "10.00",
                        "selected": True,
                    },
                ),
                warnings=(),
            )
            service = PortfolioService(
                store=store,
                metrics=metrics,
                ocr_provider=_FakeTradesOcrProvider(fake_draft),
                clock=lambda: fixed_now,
            )
            router = WebApiRouter(portfolio_service=service, metrics=metrics, write_pin="1357")

            def _call(
                method: str,
                path: str,
                payload: dict[str, object] | None = None,
                pin: str | None = None,
            ) -> tuple[int, dict[str, object]]:
                headers: dict[str, str] = {}
                body = b""
                if payload is not None:
                    body = json.dumps(payload).encode("utf-8")
                    headers["Content-Type"] = "application/json"
                if pin is not None:
                    headers["X-Write-Pin"] = pin
                resp = router.dispatch(method, path, headers, body)
                return int(resp.status), json.loads(resp.body.decode("utf-8"))

            # 1. 健康检查报告支持 SQLite 单文件备份
            status, health = _call("GET", "/api/health")
            self.assertEqual(status, 200)
            self.assertTrue(health["db_backup_supported"])

            # 2. 先记一笔当日银证转入 + 一笔当日买入（模拟盘中手工已记）
            status, _ = _call(
                "POST",
                "/api/cash-transfer",
                {"amount": "50000", "note": "招行转入"},
                pin="1357",
            )
            self.assertEqual(status, 200)
            status, _ = _call(
                "POST",
                "/api/trades",
                {
                    "symbol": "600519",
                    "side": "BUY",
                    "price": "150",
                    "quantity": 100,
                    "name": "贵州茅台",
                    "fee_override": "5.00",
                },
                pin="1357",
            )
            self.assertEqual(status, 200)

            # 3. 查分页操作流水与筛选（按时间倒序）
            status, log_all = _call("GET", "/api/activity-log?page=1&page_size=1")
            self.assertEqual(status, 200)
            self.assertEqual(log_all["total"], 2)
            self.assertEqual(log_all["total_pages"], 2)
            self.assertEqual(log_all["items"][0]["action"], "BUY")
            self.assertEqual(log_all["items"][0]["name"], "贵州茅台")

            status, log_transfer = _call("GET", "/api/activity-log?action=TRANSFER")
            self.assertEqual(status, 200)
            self.assertEqual(log_transfer["total"], 1)
            self.assertEqual(log_transfer["items"][0]["action"], "CASH_IN")
            self.assertEqual(log_transfer["items"][0]["note"], "招行转入")

            # 4. AI 交易流水识图多重集合查重：
            #    第 1 条转账重复(不勾选)，第 2 条买入重复(不勾选)，第 3 条同价第二笔买入保留勾选，第 4 条新卖出保留勾选
            status, ocr_res = _call(
                "POST",
                "/api/import/ocr",
                {
                    "image_base64": base64.b64encode(b"fake_img").decode("ascii"),
                    "mime_type": "image/png",
                    "mode": "trades",
                },
                pin="1357",
            )
            self.assertEqual(status, 200)
            draft = ocr_res["draft"]
            self.assertEqual(draft["duplicate_count"], 2)
            entries = draft["entries"]
            self.assertTrue(entries[0]["is_duplicate"])
            self.assertFalse(entries[0]["selected"])
            self.assertTrue(entries[1]["is_duplicate"])
            self.assertFalse(entries[1]["selected"])
            self.assertFalse(entries[2]["is_duplicate"])
            self.assertTrue(entries[2]["selected"])
            self.assertFalse(entries[3]["is_duplicate"])
            self.assertTrue(entries[3]["selected"])

            # 5. 导出 SQLite 单文件备份、篡改状态后再通过 /api/import/db 原子恢复
            db_export = router.dispatch("GET", "/api/export/db", {})
            self.assertEqual(int(db_export.status), 200)
            self.assertTrue(db_export.body.startswith(b"SQLite format 3\x00"))

            status, _ = _call(
                "POST",
                "/api/calibrate",
                {"cash_available": "10", "cash_frozen": "0", "positions": []},
                pin="1357",
            )
            self.assertEqual(status, 200)

            # 错误数据应被拒绝
            status, bad_db = _call(
                "POST",
                "/api/import/db",
                {"content_base64": base64.b64encode(b"not_sqlite").decode("ascii")},
                pin="1357",
            )
            self.assertEqual(status, 400)
            self.assertEqual(bad_db["error_code"], "INVALID_DB_BACKUP")

            # 正确 .db 备份恢复原现金与流水
            status, restored = _call(
                "POST",
                "/api/import/db",
                {"content_base64": base64.b64encode(db_export.body).decode("ascii")},
                pin="1357",
            )
            self.assertEqual(status, 200)
            self.assertEqual(restored["snapshot"]["cash_available"], "34995.00")
            self.assertEqual(len(restored["snapshot"]["positions"]), 1)

            # 6. 清仓该股并验证 /api/cleared-positions 返回完整买卖均价、费用、落袋盈亏与胜率
            status, _ = _call(
                "POST",
                "/api/trades",
                {
                    "symbol": "600519",
                    "side": "SELL",
                    "price": "165",
                    "quantity": 100,
                    "name": "贵州茅台",
                    "fee_override": "15.00",
                },
                pin="1357",
            )
            self.assertEqual(status, 200)

            status, cleared = _call("GET", "/api/cleared-positions")
            self.assertEqual(status, 200)
            self.assertEqual(cleared["count"], 1)
            self.assertEqual(cleared["win_count"], 1)
            # 买投入 = 15005.00，卖净得 = 16485.00，落袋盈亏 = +1480.00，总费用 = 20.00
            self.assertEqual(cleared["total_realized_pnl"], "1480.00")
            self.assertEqual(cleared["items"][0]["symbol"], "sh600519")
            self.assertEqual(cleared["items"][0]["total_buy_qty"], 100)
            self.assertEqual(cleared["items"][0]["total_sell_qty"], 100)
            self.assertEqual(cleared["items"][0]["total_fees"], "20.00")
            self.assertEqual(cleared["items"][0]["realized_pnl"], "1480.00")

            # 7. 验证 page_size 支持到 200
            status, big_page = _call("GET", "/api/activity-log?page=1&page_size=200")
            self.assertEqual(status, 200)
            self.assertEqual(big_page["page_size"], 200)
            self.assertEqual(big_page["total"], 3)

    def test_cleared_position_persists_across_trading_day_rollover_from_calibration(self) -> None:
        """验证经快照校准建仓后清仓、即使跨交易日清理零股后仍可在历史已清仓列表查到准确盈亏。"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            metrics = MetricsRegistry()
            store = SqliteLedgerStore(db_path=root / "ledger.db", backup_dir=root / "backups", metrics=metrics)
            clock_state = {"now": datetime(2026, 11, 30, 14, 0, tzinfo=CHINA_TZ)}
            service = PortfolioService(store=store, metrics=metrics, clock=lambda: clock_state["now"])

            # 快照校准建仓（无 BUY 流水），当日卖出清仓
            res = service.calibrate_snapshot(
                cash_available_raw="10000",
                cash_frozen_raw="0",
                positions_input=[
                    {"symbol": "002261", "name": "拓维信息", "quantity": 1000, "avg_cost_price": "20.0000"},
                ],
            )
            self.assertTrue(res.ok)
            sell_res = service.record_trade(
                raw_symbol="002261",
                side_str="SELL",
                quantity=1000,
                price_raw="22.00",
                fee_override_raw="20.00",
            )
            self.assertTrue(sell_res.ok)

            # 推进到次交易日 09:30 并触发跨日清理零股，验证归档后仍保留清仓统计
            clock_state["now"] = datetime(2026, 12, 1, 9, 30, tzinfo=CHINA_TZ)
            service.update_quotes({}, source_name="tencent")
            self.assertEqual(len(service.get_snapshot().positions), 0)

            cleared = service.get_cleared_positions()
            self.assertEqual(len(cleared), 1)
            self.assertEqual(cleared[0].symbol, "sz002261")
            self.assertEqual(cleared[0].name, "拓维信息")
            self.assertEqual(cleared[0].avg_buy_price, Decimal("20.0000"))
            self.assertEqual(cleared[0].realized_pnl, Decimal("1980.00"))

    def test_web_chart_modal_html_and_style_settings(self) -> None:
        """验证 Phase 5.4 Web 走势弹窗、原生 Canvas、零外网 CDN 依赖及风格/图表/缓存全链路。"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            metrics = MetricsRegistry()
            store = SqliteLedgerStore(db_path=root / "ledger.db", backup_dir=root / "backups", metrics=metrics)
            cache_store = SqliteMarketCacheStore(db_path=root / "market_cache.db")
            fixed_now = datetime(2026, 12, 2, 16, 0, tzinfo=CHINA_TZ)
            service = PortfolioService(store=store, metrics=metrics, clock=lambda: fixed_now)
            class _StubChartProvider(ChartProvider):
                @property
                def provider_name(self) -> str:
                    return "stub_chart"

                def fetch_intraday(self, symbol: str) -> IntradaySeriesResult:
                    return IntradaySeriesResult(
                        symbol=symbol,
                        trading_date="2026-12-02",
                        prev_close=Decimal("1480.00"),
                        points=(
                            IntradayPoint(
                                "09:30",
                                Decimal("1485.00"),
                                Decimal("1485.00"),
                                Decimal("100"),
                                Decimal("100"),
                            ),
                            IntradayPoint(
                                "15:00",
                                Decimal("1492.00"),
                                Decimal("1488.50"),
                                Decimal("150"),
                                Decimal("250"),
                            ),
                        ),
                        source="stub_chart",
                    )

                def fetch_kline(self, symbol: str, period: ChartPeriod, count: int = 160) -> KlineSeriesResult:
                    return KlineSeriesResult(
                        symbol=symbol,
                        period=period,
                        bars=(
                            KlineBar(
                                "2026-12-02",
                                Decimal("1480.00"),
                                Decimal("1495.00"),
                                Decimal("1478.00"),
                                Decimal("1492.00"),
                                Decimal("250"),
                            ),
                        ),
                        source="stub_chart",
                    )

            chart_service = MarketChartService(
                cache_store=cache_store,
                portfolio_service=service,
                metrics=metrics,
                providers=[_StubChartProvider()],
                clock=lambda: fixed_now,
            )
            router = WebApiRouter(
                portfolio_service=service,
                metrics=metrics,
                write_pin="2468",
                chart_service=chart_service,
            )

            def _call(
                method: str,
                path: str,
                payload: dict[str, object] | None = None,
                pin: str | None = None,
            ) -> tuple[int, dict[str, object]]:
                headers: dict[str, str] = {}
                body = b""
                if payload is not None:
                    body = json.dumps(payload).encode("utf-8")
                    headers["Content-Type"] = "application/json"
                if pin is not None:
                    headers["X-Write-Pin"] = pin
                resp = router.dispatch(method, path, headers, body)
                return int(resp.status), json.loads(resp.body.decode("utf-8"))

            home_resp = router.dispatch("GET", "/", {})
            self.assertEqual(int(home_resp.status), 200)
            html = home_resp.body.decode("utf-8")

            # 确认零外部 CDN 静态资源引用（纯局域网离线可用）
            ext_cdn = re.findall(r"<(?:script|link)\b[^>]+(?:src|href)\s*=\s*['\"]https?://", html, re.IGNORECASE)
            self.assertEqual(ext_cdn, [])

            # 确认宽屏 HUD、监控墙、行内 Sparkline、8 周期按钮、双风格与缓存控件均存在
            for token in (
                'class="hud-bar"',
                'id="ws-monitor"',
                'id="monGrid"',
                'id="inspectorChartCanvas"',
                'id="chartModalBackdrop"',
                'id="stockChartCanvas"',
                'id="chartValGrid"',
                'data-period="intraday"',
                'data-period="5m"',
                'data-period="15m"',
                'data-period="30m"',
                'data-period="60m"',
                'data-period="1D"',
                'data-period="1W"',
                'data-period="1M"',
                'id="webThemeBtn"',
                'id="sUiStyle"',
                'id="sChartDefaultPeriod"',
                'id="sChartShowMa"',
                'id="sChartShowCostLine"',
                'id="mcDbSize"',
                "clearMarketCache()",
                "PE动 / PB",
                '/assets/styles.css',
                '/assets/charts.js',
                '/assets/monitor.js',
                '/assets/panels.js',
                '/assets/app.js',
            ):
                self.assertIn(token, html)

            # 验证全部模块化静态资源路由 200 返回与关键绘制/监控函数存在
            for asset_name, expected_mime, expected_token in (
                ("styles.css", "text/css", '[data-web-theme="pixel"]'),
                ("charts.js", "application/javascript", "drawSparklineCanvas"),
                ("charts.js", "application/javascript", "drawIntradayCanvas"),
                ("charts.js", "application/javascript", "drawKlineCanvas"),
                ("monitor.js", "application/javascript", "renderMonitorWall"),
                ("panels.js", "application/javascript", "renderPositionsView"),
                ("app.js", "application/javascript", "switchWorkspace"),
            ):
                asset_resp = router.dispatch("GET", f"/assets/{asset_name}", {})
                self.assertEqual(int(asset_resp.status), 200)
                self.assertIn(expected_mime, asset_resp.content_type)
                self.assertIn(expected_token, asset_resp.body.decode("utf-8"))

            # 验证 /api/settings 热更新 ui_style 与图表配置并持久化到 /api/ledger
            status, updated = _call(
                "POST",
                "/api/settings",
                {
                    "ui_style": "pixel",
                    "chart_default_period": "1D",
                    "chart_show_ma": False,
                    "chart_show_cost_line": False,
                },
                pin="2468",
            )
            self.assertEqual(status, 200)
            rs = updated["runtime_settings"]
            self.assertEqual(rs["ui_style"], "pixel")
            self.assertEqual(rs["chart_default_period"], "1D")
            self.assertFalse(rs["chart_show_ma"])
            self.assertFalse(rs["chart_show_cost_line"])

            status, ledger = _call("GET", "/api/ledger")
            self.assertEqual(status, 200)
            self.assertEqual(ledger["runtime_settings"]["ui_style"], "pixel")
            self.assertEqual(ledger["runtime_settings"]["chart_default_period"], "1D")

            # 验证 /api/chart 返回前端 Canvas 渲染所需的完整契约字段
            status, chart_res = _call("GET", "/api/chart?symbol=600519&period=intraday")
            self.assertEqual(status, 200)
            self.assertTrue(chart_res["ok"])
            self.assertEqual(chart_res["symbol"], "sh600519")
            self.assertEqual(len(chart_res["intraday_points"]), 2)
            self.assertIn("valuation", chart_res)
            self.assertIn("security_type", chart_res)

            # 验证 /api/market-cache/stats 与 PIN 保护的 /api/market-cache/clear
            status, stats_res = _call("GET", "/api/market-cache/stats")
            self.assertEqual(status, 200)
            self.assertTrue(stats_res["ok"])
            self.assertIn("db_size_kb", stats_res["stats"])
            self.assertEqual(stats_res["stats"]["intraday_point_count"], 2)

            status, denied = _call("POST", "/api/market-cache/clear", {}, pin="0000")
            self.assertEqual(status, 401)
            self.assertEqual(denied["error_code"], "UNAUTHORIZED")

            status, cleared = _call("POST", "/api/market-cache/clear", {}, pin="2468")
            self.assertEqual(status, 200)
            self.assertEqual(cleared["stats"]["kline_bar_count"], 0)

            # 验证 Phase 6.1 服务端监控墙配置读写、PIN 保护、自定义标的自动跟踪及批量图表接口
            status, mon_get = _call("GET", "/api/monitor-config")
            self.assertEqual(status, 200)
            self.assertEqual(mon_get["monitor_config"]["web_theme"], "terminal")
            self.assertGreaterEqual(len(mon_get["monitor_config"]["presets"]), 2)

            new_mon_payload = {
                "web_theme": "pixel",
                "active_preset_id": "wall_21_9",
                "presets": [
                    {
                        "preset_id": "wall_21_9",
                        "name": "21:9 核心盯盘",
                        "source_mode": "custom",
                        "rows": 3,
                        "cols": 4,
                        "default_period": "intraday",
                        "show_ma": True,
                        "show_cost_line": True,
                        "tiles": [
                            {"symbol": "600519", "period": ""},
                            {"symbol": "510300", "period": "1D"},
                        ],
                    },
                    {
                        "preset_id": "watchlist_order",
                        "name": "自选排序",
                        "source_mode": "watchlist_group",
                        "tile_order": ["510300", "600519", "sh510300"],
                    },
                ],
            }
            status, mon_denied = _call("POST", "/api/monitor-config", new_mon_payload, pin="0000")
            self.assertEqual(status, 401)
            self.assertEqual(mon_denied["error_code"], "UNAUTHORIZED")

            status, mon_saved = _call("POST", "/api/monitor-config", new_mon_payload, pin="2468")
            self.assertEqual(status, 200)
            self.assertEqual(mon_saved["monitor_config"]["web_theme"], "pixel")
            self.assertEqual(mon_saved["monitor_config"]["presets"][0]["cols"], 4)
            self.assertEqual(mon_saved["monitor_config"]["presets"][0]["tile_order"], [])
            status, mon_reloaded = _call("GET", "/api/monitor-config")
            self.assertEqual(status, 200)
            self.assertEqual(mon_reloaded["monitor_config"]["presets"][1]["tile_order"], ["sh510300", "sh600519"])
            self.assertIn("sh600519", service.get_tracked_symbols())
            self.assertIn("sh510300", service.get_tracked_symbols())

            automatic_order = {
                "preset_id": "watchlist_order",
                "source_mode": "watchlist_group",
                "watchlist_group_id": "default",
                "tile_order": ["600519", "510300"],
            }
            status, _ = _call("POST", "/api/monitor-config", {"preset_reorder": automatic_order}, pin="2468")
            self.assertEqual(status, 200)
            custom_order = {
                "preset_id": "wall_21_9",
                "source_mode": "custom",
                "tile_order": ["510300", "600519"],
            }
            status, reordered = _call("POST", "/api/monitor-config", {"preset_reorder": custom_order}, pin="2468")
            self.assertEqual(status, 200)
            custom, automatic = reordered["monitor_config"]["presets"]
            self.assertEqual([tile["symbol"] for tile in custom["tiles"]], ["sh510300", "sh600519"])
            self.assertEqual(custom["tiles"][0]["period"], "1D")
            self.assertEqual(automatic["tile_order"], ["sh600519", "sh510300"])

            # 旧版客户端更新布局时省略排序字段，应保留原来源的排序。
            old_client = {key: value for key, value in automatic.items() if key != "tile_order"}
            old_client["cols"] = 3
            status, saved = _call("POST", "/api/monitor-config", {"presets": [custom, old_client]}, pin="2468")
            self.assertEqual(status, 200)
            self.assertEqual(saved["monitor_config"]["presets"][1]["tile_order"], ["sh600519", "sh510300"])

            # 另一端仍持有拖动前的两套方案。改列数和周期时只应用设置，不把排序写回旧值。
            stale_custom, stale_automatic = mon_reloaded["monitor_config"]["presets"]
            stale_custom["cols"] = 3
            stale_custom["tiles"][0]["period"] = "5m"
            stale_patch = {"presets": [stale_custom, stale_automatic], "preserve_tile_order": True}
            status, reconciled = _call("POST", "/api/monitor-config", stale_patch, pin="2468")
            self.assertEqual(status, 200)
            synced_custom, synced_automatic = reconciled["monitor_config"]["presets"]
            self.assertEqual([tile["symbol"] for tile in synced_custom["tiles"]], ["sh510300", "sh600519"])
            self.assertEqual(synced_custom["tiles"][1]["period"], "5m")
            self.assertEqual(synced_custom["cols"], 3)
            self.assertEqual(synced_automatic["tile_order"], ["sh600519", "sh510300"])

            wrong_group = {**automatic_order, "watchlist_group_id": "other"}
            status, _ = _call("POST", "/api/monitor-config", {"preset_reorder": wrong_group}, pin="2468")
            self.assertEqual(status, 400)

            # 越界列数应被防御性拒绝
            bad_cols = {
                "presets": [
                    {
                        "preset_id": "bad",
                        "name": "越界",
                        "source_mode": "positions",
                        "rows": 2,
                        "cols": 9,
                    }
                ]
            }
            status, mon_bad = _call("POST", "/api/monitor-config", bad_cols, pin="2468")
            self.assertEqual(status, 400)
            self.assertEqual(mon_bad["error_code"], "INVALID_MONITOR_CONFIG")

            # 重新加载 SQLite 验证持久化跨重启生效
            reloaded_service = PortfolioService(store=store, metrics=metrics, clock=lambda: fixed_now)
            reloaded_cfg = reloaded_service.get_web_monitor_config()
            self.assertEqual(reloaded_cfg.web_theme, "pixel")
            self.assertEqual(reloaded_cfg.active_preset_id, "wall_21_9")
            self.assertEqual(reloaded_cfg.presets[0].tiles[0].symbol, "sh510300")
            self.assertEqual(reloaded_cfg.presets[0].tiles[0].period, "1D")
            self.assertEqual(reloaded_cfg.presets[1].tile_order, ("sh600519", "sh510300"))
            narrowed = reloaded_cfg.with_preset_order({**automatic_order, "tile_order": ["510300"]})
            self.assertEqual(narrowed.presets[1].tile_order, ("sh510300", "sh600519"))
            legacy_update = reloaded_cfg.with_updates({"presets": [stale_custom, stale_automatic]})
            self.assertEqual(legacy_update.presets[0].tiles[0].symbol, "sh600519")

            # 批量图表接口（混合周期）与静态资源路径穿越拦截
            status, batch_res = _call("GET", "/api/charts/batch?items=600519:intraday,510300:1D")
            self.assertEqual(status, 200)
            self.assertIn("sh600519:intraday", batch_res["items"])
            self.assertIn("sh510300:1D", batch_res["items"])

            traversal_resp = router.dispatch("GET", "/assets/../../etc/passwd", {})
            self.assertEqual(int(traversal_resp.status), 404)

            # 验证本地开源点阵像素字体路由（带长效强缓存头与白名单防穿越）
            font_resp = router.dispatch("GET", "/assets/fonts/fusion-pixel-12px-monospaced-zh_hans.otf", {})
            self.assertEqual(int(font_resp.status), 200)
            self.assertEqual(font_resp.content_type, "font/otf")
            self.assertGreater(len(font_resp.body), 100_000)
            font_headers = dict(font_resp.extra_headers)
            self.assertIn("max-age=604800", font_headers.get("Cache-Control", ""))

            bad_font = router.dispatch("GET", "/assets/fonts/../secret.txt", {})
            self.assertEqual(int(bad_font.status), 404)


class TestSingleTradeUndo(unittest.TestCase):
    """用临时 SQLite 账本验证旧流水、身份确认及原子单笔撤销。"""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.now = datetime(2026, 12, 4, 14, 40, tzinfo=CHINA_TZ)
        self.open_service()
        self.call("POST", "/api/calibrate", {
            "cash_available": "50000",
            "cash_frozen": "0",
            "positions": [{"symbol": "600183", "quantity": 300, "avg_cost_price": "40.0000"}],
        })

    def open_service(self) -> None:
        metrics = MetricsRegistry()
        self.store = SqliteLedgerStore(self.root / "ledger.db", self.root / "backups", metrics=metrics)
        self.service = PortfolioService(store=self.store, metrics=metrics, clock=lambda: self.now)
        self.router = WebApiRouter(portfolio_service=self.service, metrics=metrics, write_pin="2468")

    def call(self, method, path, payload=None, *, pin="2468", expected=200):
        body = json.dumps(payload).encode("utf-8") if payload is not None else b""
        headers = {"Content-Type": "application/json", "X-Write-Pin": pin}
        response = self.router.dispatch(method, path, headers, body)
        decoded = json.loads(response.body)
        self.assertEqual(int(response.status), expected, decoded)
        return decoded

    def record(self, side, quantity, price, fee, symbol="600183", **fields):
        return self.call("POST", "/api/trades", {
            "symbol": symbol, "side": side, "quantity": quantity, "price": price, "fee_override": fee,
            **fields,
        })

    def trades(self):
        return self.call("GET", "/api/activity-log?action=TRADE")["items"]

    def preview(self, trade, *, pin="2468", expected=200):
        return self.call("POST", "/api/trades/undo/preview", {
            "record_id": trade["record_id"], "undo_token": trade["undo_token"],
        }, pin=pin, expected=expected)

    def confirm(self, trade, token, *, pin="2468", expected=200):
        return self.call("POST", "/api/trades/undo", {
            "record_id": trade["record_id"], "undo_token": trade["undo_token"], "confirmation_token": token,
        }, pin=pin, expected=expected)

    def undo(self, trade):
        return self.confirm(trade, self.preview(trade)["confirmation_token"])

    def test_legacy_trade_replays_only_from_verified_backup_and_keeps_later_trades(self) -> None:
        backup = self.store.export_db_bytes()
        self.assertIsNotNone(backup)
        self.store._backup_dir.mkdir(exist_ok=True)
        candidate = self.store._backup_dir / "ledger_20261204T064335123456Z.db"
        candidate.write_bytes(backup)

        # 模拟上线前入账。正常保留流水，但不写入新版本的事前基线。
        self.now = self.now.replace(minute=43, second=35)
        ledger = PortfolioLedger.from_dict(self.service.get_ledger_dict())
        updated, mistaken = record_trade(
            ledger, "600183", TradeSide.BUY, 100, Decimal("44"), self.now, fee_override=Decimal("5"),
        )
        self.store.commit_trade(updated, mistaken)
        self.open_service()
        self.record("BUY", 100, "20", "3", symbol="600519")
        self.record("SELL", 50, "45", "2")
        before = self.trades()
        mistaken_row = next(trade for trade in before if trade["symbol"] == "sh600183" and trade["action"] == "BUY")
        preview = self.preview(mistaken_row)
        self.assertEqual(preview["basis"], "backup")
        self.assertEqual(preview["after"]["quantity"], 250)
        self.assertEqual(preview["after"]["avg_cost_price"], "40.0000")
        self.call("POST", "/api/trades/undo", {
            "record_id": mistaken_row["record_id"], "undo_token": mistaken_row["undo_token"],
        }, expected=400)
        self.assertEqual(self.trades(), before)
        old_revision = self.service.get_trade_revision()
        self.confirm(mistaken_row, preview["confirmation_token"])

        after = self.trades()
        self.assertEqual(after, [trade for trade in before if trade != mistaken_row])
        state = self.service.get_ledger_dict()
        self.assertEqual(Decimal(state["account"]["cash_available"]), Decimal("50245"))
        position = next(item for item in state["positions"] if item["symbol"] == "sh600183")
        self.assertEqual(position["quantity"], 250)
        self.assertEqual(Decimal(position["avg_cost_price"]), Decimal("40"))
        self.assertEqual(Decimal(position["realized_pnl_cum"]), Decimal("248"))
        self.assertEqual(self.service.get_trade_revision(), old_revision + 1)
        self.assertEqual([trade.side for trade in self.service.get_chart_trades(
            "sh600183", "2026-12-04", "2026-12-04",
        )], [TradeSide.SELL])

        self.open_service()
        self.assertEqual([item["record_id"] for item in self.trades()], [item["record_id"] for item in after])
        self.assertEqual(self.service.get_ledger_dict(), state)
        self.record("SELL", 100, "44", "5")
        updated_positions = self.service.get_ledger_dict()["positions"]
        updated_position = next(item for item in updated_positions if item["symbol"] == "sh600183")
        self.assertEqual(updated_position["quantity"], 150)

    def test_identical_trades_are_individually_addressable_and_retry_is_safe(self) -> None:
        self.record("BUY", 100, "44", "5", execution_time="14:11:12")
        self.record("BUY", 100, "44", "5", execution_time="14:13:16")
        newest, oldest = self.trades()
        self.assertNotEqual(newest["undo_token"], oldest["undo_token"])
        self.assertEqual(newest["execution_time"], "14:13:16")
        self.assertEqual(oldest["execution_time"], "14:11:12")
        self.preview(oldest, pin="wrong", expected=401)
        self.preview({**oldest, "undo_token": newest["undo_token"]}, expected=409)
        self.preview({**oldest, "record_id": 2**63}, expected=400)
        self.preview({**oldest, "undo_token": "!" * 64}, expected=400)
        preview = self.preview(oldest)
        invalid = self.service.undo_trade(oldest["record_id"], oldest["undo_token"], 3)
        self.assertEqual(invalid.error_code, "INVALID_TRADE_UNDO")
        self.confirm(oldest, preview["confirmation_token"], pin="wrong", expected=401)
        self.confirm(oldest, preview["confirmation_token"])
        self.assertEqual(self.trades(), [newest])
        self.confirm(oldest, preview["confirmation_token"], expected=409)

        self.open_service()
        self.preview(newest, expected=409)
        self.undo(self.trades()[0])
        self.assertEqual(self.trades(), [])
        self.assertEqual(self.service.get_ledger_dict()["positions"][0]["quantity"], 300)

    def test_dependent_sell_and_write_failure_leave_state_untouched(self) -> None:
        self.record("BUY", 100, "44", "5")
        self.record("SELL", 350, "45", "2")
        sale, buy = self.trades()
        original_state = self.service.get_ledger_dict()
        rejected = self.preview(buy, expected=409)
        self.assertIn("后续成交", rejected["message"])
        self.assertEqual(self.trades(), [sale, buy])
        self.assertEqual(self.service.get_ledger_dict(), original_state)

        preview = self.preview(sale)
        with patch.object(self.store, "_upsert_hot_state", side_effect=sqlite3.OperationalError):
            rejected = self.confirm(sale, preview["confirmation_token"], expected=500)
            self.assertEqual(rejected["error_code"], "TRADE_UNDO_SAVE_FAILED")
        self.open_service()
        self.assertEqual([item["record_id"] for item in self.trades()], [sale["record_id"], buy["record_id"]])
        self.assertEqual(self.service.get_ledger_dict(), original_state)

    def test_later_cash_transfer_and_new_trading_day_block_undo(self) -> None:
        self.record("BUY", 100, "44", "5")
        before_transfer = self.trades()[0]
        self.call("POST", "/api/cash-transfer", {"amount": "1000"})
        self.preview(before_transfer, expected=409)
        self.assertEqual(self.trades()[0]["undo_token"], "")
        self.record("SELL", 100, "45", "5")
        after_transfer = self.trades()[0]
        self.assertTrue(after_transfer["undo_token"])
        self.now += timedelta(days=3)
        self.preview(after_transfer, expected=409)
        self.assertEqual(len(self.trades()), 2)

    def test_rebuilding_position_replays_the_original_security_type(self) -> None:
        self.record("BUY", 100, "20", "3", symbol="600519", security_type="STOCK")
        self.record("BUY", 100, "21", "3", symbol="600519", security_type="ETF")
        _, first_trade = self.trades()
        self.undo(first_trade)
        position = next(item for item in self.service.get_ledger_dict()["positions"] if item["symbol"] == "sh600519")
        self.assertEqual(position["security_type"], "ETF")
        self.assertEqual(position["quantity"], 100)

    def test_restore_and_changed_preview_require_new_confirmation(self) -> None:
        db_bytes = self.store.export_db_bytes()
        self.assertIsNotNone(db_bytes)
        self.record("BUY", 100, "44", "5")
        previous = self.trades()[0]
        self.call("POST", "/api/import/db", {"content_base64": base64.b64encode(db_bytes).decode("ascii")})
        self.record("BUY", 100, "44", "5")
        current = self.trades()[0]
        self.assertEqual(current["record_id"], previous["record_id"])
        self.assertNotEqual(current["undo_token"], previous["undo_token"])
        self.preview(previous, expected=409)

        preview = self.preview(current)
        self.record("BUY", 100, "20", "3", symbol="600519")
        rejected = self.confirm(current, preview["confirmation_token"], expected=409)
        self.assertIn("预览已变化", rejected["message"])
        self.assertEqual(len(self.trades()), 2)

    def test_corrupt_undo_metadata_preserves_read_only_activity_log(self) -> None:
        self.record("BUY", 100, "44", "5")
        recorded = self.trades()[0]
        with closing(sqlite3.connect(self.root / "ledger.db")) as connection:
            with connection:
                connection.execute(
                    "UPDATE meta SET value = ? WHERE key = 'trade_undo_barrier'", ("invalid",),
                )
        self.assertEqual(self.trades()[0]["undo_token"], "")
        self.preview(recorded, expected=409)
        self.record("SELL", 100, "45", "5")
        sale = self.trades()[0]
        self.assertTrue(sale["undo_token"])
        self.undo(sale)
        self.assertEqual(len(self.trades()), 1)


if __name__ == "__main__":
    unittest.main()
