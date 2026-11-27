"""手机持仓截图 OCR 适配器与校准 Diff 生成器（遵循 ADR-4 与 ADR-5）。

职责：
1. 将上传的「长江e号/同花顺」持仓截图转发至可配置的外部多模态视觉 API（或局域网 Mac Vision 桥接）；
2. 将识别出的结构化草稿与当前账本比对生成 Diff（新增/变更/移除），供用户人工确认后入账。
边界：不在 CardputerZero 本地运行重型 OCR 模型；绝不跳过人工确认直接覆盖账本。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
import base64
import json
import re
import urllib.error
import urllib.request

from carputer_stock.config import OcrConfig
from carputer_stock.domain.models import PortfolioLedger, to_decimal
from carputer_stock.domain.symbol import infer_security_type, normalize_symbol


_OCR_SYSTEM_PROMPT = (
    "你是中国A股持仓截图识别助手。请从图片中提取账户可用资金（如可见）与每只持仓的"
    "6位证券代码、证券名称、当前持仓股数（整数）、成本价（数字）。"
    "仅返回严格 JSON 对象，格式："
    '{"cash_available": "12345.67"或null, "positions": '
    '[{"symbol": "600519", "name": "贵州茅台", "quantity": 100, "avg_cost_price": "1500.00"}]}。'
    "不要输出任何额外说明或 Markdown 代码块。"
)
_JSON_BLOCK_PATTERN = re.compile(r"\{.*\}", re.DOTALL)


@dataclass(frozen=True)
class OcrHoldingsDraft:
    """截图 OCR 识别出的持仓草稿。"""

    cash_available: Decimal | None
    positions: tuple[dict[str, object], ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class PositionDiffItem:
    """草稿与当前账本的单条差异项。"""

    action: str
    symbol: str
    name: str
    old_quantity: int | None
    new_quantity: int | None
    old_cost: str | None
    new_cost: str | None


class OcrProvider(ABC):
    """持仓截图 OCR 识别抽象接口。"""

    @abstractmethod
    def recognize_holdings(self, image_bytes: bytes, mime_type: str = "image/png") -> OcrHoldingsDraft:
        """从持仓截图字节流识别结构化持仓草稿。"""


def parse_ocr_json_payload(raw_text: str) -> OcrHoldingsDraft:
    """防御性解析 OCR 返回的 JSON 文本为 OcrHoldingsDraft。

    Args:
        raw_text: 模型或桥接服务返回的文本内容。

    Returns:
        结构化 OcrHoldingsDraft。

    Raises:
        ValueError: 返回内容无法提取合法 JSON 或无有效字段。
    """
    match = _JSON_BLOCK_PATTERN.search(raw_text.strip())
    if match is None:
        raise ValueError("OCR 响应中未找到有效 JSON 对象")

    try:
        parsed = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise ValueError(f"OCR 响应 JSON 解析失败: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ValueError("OCR 响应根节点必须为对象")

    warnings: list[str] = []
    cash_available: Decimal | None = None
    raw_cash = parsed.get("cash_available")
    if raw_cash is not None and str(raw_cash).strip() != "":
        try:
            cash_available = to_decimal(raw_cash, "cash_available")
        except ValueError as exc:
            warnings.append(f"可用资金识别异常({exc})，请人工填写")

    raw_positions = parsed.get("positions", [])
    if not isinstance(raw_positions, list):
        raise ValueError("OCR 响应缺少 positions 数组")

    cleaned_positions: list[dict[str, object]] = []
    seen_symbols: set[str] = set()
    for index, item in enumerate(raw_positions, start=1):
        if not isinstance(item, dict):
            warnings.append(f"第 {index} 条识别结果非对象，已跳过")
            continue

        raw_code = str(item.get("symbol", "")).strip()
        try:
            symbol = normalize_symbol(raw_code)
        except ValueError:
            warnings.append(f"第 {index} 条证券代码无法识别({raw_code!r})，已跳过")
            continue

        if symbol in seen_symbols:
            continue

        try:
            quantity = int(Decimal(str(item.get("quantity", 0)).strip()))
            avg_cost = to_decimal(item.get("avg_cost_price", "0"), "avg_cost_price")
        except (ValueError, ArithmeticError):
            warnings.append(f"第 {index} 条({symbol})数量或成本价无法解析，已跳过")
            continue

        if quantity <= 0 or avg_cost < Decimal("0"):
            warnings.append(f"第 {index} 条({symbol})数量或成本价越界，已跳过")
            continue

        seen_symbols.add(symbol)
        cleaned_positions.append(
            {
                "symbol": symbol,
                "name": str(item.get("name", "")).strip() or symbol,
                "security_type": infer_security_type(symbol).value,
                "quantity": quantity,
                "avg_cost_price": str(avg_cost),
            }
        )

    return OcrHoldingsDraft(
        cash_available=cash_available,
        positions=tuple(cleaned_positions),
        warnings=tuple(warnings),
    )


class OpenAICompatibleVisionOcrProvider(OcrProvider):
    """基于 OpenAI Chat Completions 视觉协议（含局域网自定义兼容桥接）的 OCR 适配器。"""

    def __init__(self, config: OcrConfig) -> None:
        self._config = config

    def recognize_holdings(self, image_bytes: bytes, mime_type: str = "image/png") -> OcrHoldingsDraft:
        """发送 base64 编码图片至配置的视觉接口并解析持仓草稿。

        Raises:
            RuntimeError: 未配置接口地址或远程调用失败。
        """
        if not self._config.is_configured:
            raise RuntimeError("未配置 OCR 视觉接口（请在本地配置 config/local.json 的 ocr.endpoint_url 中设置）")

        if not image_bytes:
            raise ValueError("上传的图片内容为空")

        encoded = base64.b64encode(image_bytes).decode("ascii")
        data_uri = f"data:{mime_type};base64,{encoded}"

        request_body = {
            "model": self._config.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": _OCR_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "请提取这张券商持仓截图中的可用资金和持仓列表。"},
                        {"type": "image_url", "image_url": {"url": data_uri}},
                    ],
                },
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self._config.api_key:
            headers["Authorization"] = f"Bearer {self._config.api_key}"

        request = urllib.request.Request(
            self._config.endpoint_url,
            data=json.dumps(request_body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._config.timeout_seconds) as response:
                response_bytes = response.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"OCR 视觉接口调用失败: {exc}") from exc

        try:
            response_json = json.loads(response_bytes.decode("utf-8"))
            choices = response_json.get("choices")
            if isinstance(choices, list) and choices:
                content = str(choices[0]["message"]["content"])
            else:
                content = response_bytes.decode("utf-8")
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(f"OCR 响应结构异常: {exc}") from exc

        return parse_ocr_json_payload(content)


def build_calibration_diff(
    current_ledger: PortfolioLedger,
    draft_positions: list[dict[str, object]],
) -> list[PositionDiffItem]:
    """将导入/OCR 草稿持仓与当前账本比对，生成供人工核对的变更 Diff 列表。"""
    current_map = {
        position.symbol: position
        for position in current_ledger.positions
        if position.quantity > 0
    }
    draft_map: dict[str, dict[str, object]] = {}
    for item in draft_positions:
        symbol = normalize_symbol(str(item["symbol"]))
        draft_map[symbol] = item

    diff_items: list[PositionDiffItem] = []

    for symbol, draft in draft_map.items():
        new_qty = int(draft["quantity"])
        new_cost = str(draft["avg_cost_price"])
        new_name = str(draft.get("name", symbol))
        old_pos = current_map.get(symbol)

        if old_pos is None:
            diff_items.append(
                PositionDiffItem(
                    action="ADD",
                    symbol=symbol,
                    name=new_name,
                    old_quantity=None,
                    new_quantity=new_qty,
                    old_cost=None,
                    new_cost=new_cost,
                )
            )
            continue

        is_changed = old_pos.quantity != new_qty or str(old_pos.avg_cost_price) != new_cost
        action = "UPDATE" if is_changed else "UNCHANGED"
        diff_items.append(
            PositionDiffItem(
                action=action,
                symbol=symbol,
                name=new_name or old_pos.name,
                old_quantity=old_pos.quantity,
                new_quantity=new_qty,
                old_cost=str(old_pos.avg_cost_price),
                new_cost=new_cost,
            )
        )

    for symbol, old_pos in current_map.items():
        if symbol not in draft_map:
            diff_items.append(
                PositionDiffItem(
                    action="REMOVE",
                    symbol=symbol,
                    name=old_pos.name,
                    old_quantity=old_pos.quantity,
                    new_quantity=0,
                    old_cost=str(old_pos.avg_cost_price),
                    new_cost=None,
                )
            )

    return diff_items
