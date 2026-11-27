"""局域网 Web 管理后台 API 集成测试（基于 WebApiRouter 无套接字全链路验证）。

职责：验证首页 HTML、健康指标、PIN 鉴权拦截、税费预估、记买卖、减仓均价不变、
      快照校准、长江导出表导入草稿、OCR 未配置显式提示与 JSON 备份导出恢复全链路。
"""

from datetime import datetime
from pathlib import Path
import base64
import json
import tempfile
import unittest

from carputer_stock.domain.market_hours import CHINA_TZ
from carputer_stock.infra.ledger_store import LedgerStore
from carputer_stock.infra.observability import MetricsRegistry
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
        self._service = PortfolioService(store=store, metrics=self._metrics, clock=lambda: fixed_now)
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

    def test_end_to_end_pin_trade_calibrate_import_export(self) -> None:
        # 1. 首页 HTML 与只读健康检查
        home_resp = self._router.dispatch("GET", "/", {})
        self.assertEqual(int(home_resp.status), 200)
        self.assertIn("carputerStock", home_resp.body.decode("utf-8"))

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

        # 7. JSON 备份导出与恢复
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


if __name__ == "__main__":
    unittest.main()
