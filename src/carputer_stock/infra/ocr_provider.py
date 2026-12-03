"""多模态 AI 截图解析适配器（支持持仓快照 / 交易流水 / 自选股三模式）与 Diff 生成器。

职责：
1. 支持 OpenRouter / OpenAI 兼容多模态视觉接口（如 google/gemini-2.5-flash、gpt-4o-mini 等）；
2. 支持 3 类中国 A 股券商截图智能解析：
   - holdings：持仓汇总截图 → 可用资金 + 持仓草稿 + 变更 Diff；
   - trades：交易流水/交割单截图 → 自动识别买卖/银证转账、过滤配号与逆回购、按发生金额反算精确手续费；
   - watchlist：自选股列表截图 → 提取标准代码与简称草稿。
边界：不在 CardputerZero 本地跑重型模型；任何解析结果均须经用户人工核对确认后才入账。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
import base64
import json
import re
import urllib.error
import urllib.request

from carputer_stock.config import OcrConfig, ocr_service_origin
from carputer_stock.domain.models import PortfolioLedger, ZERO, normalize_execution_time, to_decimal
from carputer_stock.domain.symbol import infer_security_type, normalize_symbol


_HOLDINGS_PROMPT = (
    "你是中国A股持仓截图识别助手。请从图片中提取账户可用资金（如可见）与每只持仓的"
    "6位证券代码、证券名称、当前持仓股数（整数）、成本价（数字）。"
    "仅返回严格 JSON 对象，不要输出任何额外解释或 Markdown 代码块："
    '{"cash_available": "12345.67"或null, "positions": '
    '[{"symbol": "600519", "name": "贵州茅台", "quantity": 100, "avg_cost_price": "1500.00"}]}'
)

_TRADES_PROMPT = (
    "你是中国A股券商交易流水/交割单截图识别助手。请按从上到下的顺序逐行提取流水记录。"
    "规则：1) 证券买入 action='BUY'；证券卖出 action='SELL'；银行转存/银证转入 action='CASH_IN'；"
    "银行转取/银证转出 action='CASH_OUT'；申购配号/国债逆回购(如R-001/R-003/GC001)/红利税等非股票买卖标为 action='IGNORE'。"
    "2) 提取每行的 trade_date(YYYY-MM-DD)、symbol(6位代码，转账可空)、name、action、quantity(正整数)、"
    "price(成交均价)、net_amount(发生金额，保持正负号)、balance_after(本次资金余额，如可见)。"
    "仅当截图逐行清晰显示实际成交时间时提取 execution_time(HH:MM或HH:MM:SS)，不可见或只是委托时间则留空，禁止推测。"
    "3) final_cash_balance 填最后一行可见的本次资金余额（数字字符串或 null）。"
    "仅返回严格 JSON 对象，不要输出任何说明或代码块："
    '{"final_cash_balance": "54448.51"或null, "entries": ['
    '{"trade_date": "2026-11-17", "symbol": "002261", "name": "拓维信息", "action": "BUY", '
    '"quantity": 100, "price": "22.880", "net_amount": "-2293.020", "balance_after": "35777.270"}]}'
)

_WATCHLIST_PROMPT = (
    "你是中国A股自选股截图识别助手。请从图片中提取所有股票/ETF的6位证券代码与证券名称。"
    "若图中只有名称没有代码，可按你确信的A股6位代码补全；不确定时跳过不要编造。"
    "仅返回严格 JSON 对象，不要输出任何额外说明或代码块："
    '{"items": [{"symbol": "600519", "name": "贵州茅台", "note": ""}]}'
)

_JSON_BLOCK_PATTERN = re.compile(r"\{.*\}", re.DOTALL)
_REPO_OR_NON_STOCK_PREFIXES = ("1318", "2040", "714", "756", "730", "732")


@dataclass(frozen=True)
class OcrHoldingsDraft:
    """持仓截图 OCR 解析草稿。"""

    cash_available: Decimal | None
    positions: tuple[dict[str, object], ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class OcrTradesDraft:
    """交易流水截图 OCR 解析草稿（含反算的精确单笔费用）。"""

    final_cash_balance: Decimal | None
    entries: tuple[dict[str, object], ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class OcrWatchlistDraft:
    """自选股截图 OCR 解析草稿。"""

    items: tuple[dict[str, object], ...]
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
    """多模态 AI 截图识别抽象接口。"""

    @abstractmethod
    def recognize_holdings(self, image_bytes: bytes, mime_type: str = "image/png") -> OcrHoldingsDraft:
        """从持仓截图识别持仓快照草稿。"""

    @abstractmethod
    def recognize_trades(self, image_bytes: bytes, mime_type: str = "image/png") -> OcrTradesDraft:
        """从交易流水/交割单截图识别逐笔成交与转账草稿。"""

    @abstractmethod
    def recognize_watchlist(self, image_bytes: bytes, mime_type: str = "image/png") -> OcrWatchlistDraft:
        """从自选股列表截图识别自选标的草稿。"""


def _extract_json_dict(raw_text: str) -> dict[str, object]:
    """从模型响应中提取并校验根 JSON 对象。"""
    match = _JSON_BLOCK_PATTERN.search(raw_text.strip())
    if match is None:
        raise ValueError("AI 响应中未找到有效 JSON 对象")

    try:
        parsed = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise ValueError(f"AI 响应 JSON 解析失败: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ValueError("AI 响应根节点必须为对象")

    return parsed


def parse_ocr_json_payload(raw_text: str) -> OcrHoldingsDraft:
    """防御性解析持仓快照 OCR JSON 响应。"""
    parsed = _extract_json_dict(raw_text)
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

        if quantity <= 0 or avg_cost < ZERO:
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


def _normalize_date_str(raw_date: str) -> str:
    """将 YYYYMMDD 或 YYYY/MM/DD 规整为 YYYY-MM-DD。"""
    cleaned = raw_date.strip().replace("/", "-")
    if len(cleaned) == 8 and cleaned.isdigit():
        return f"{cleaned[:4]}-{cleaned[4:6]}-{cleaned[6:8]}"

    return cleaned


def parse_trades_ocr_json_payload(raw_text: str) -> OcrTradesDraft:
    """防御性解析交易流水截图 OCR JSON，并按发生金额反算每笔精确手续费。"""
    parsed = _extract_json_dict(raw_text)
    warnings: list[str] = []

    final_cash: Decimal | None = None
    raw_final = parsed.get("final_cash_balance")
    if raw_final is not None and str(raw_final).strip() != "":
        try:
            final_cash = to_decimal(raw_final, "final_cash_balance")
        except ValueError:
            warnings.append("末行资金余额识别异常，请人工核对")

    raw_entries = parsed.get("entries", [])
    if not isinstance(raw_entries, list):
        raise ValueError("交易流水识别响应缺少 entries 数组")

    cleaned_entries: list[dict[str, object]] = []
    for index, item in enumerate(raw_entries, start=1):
        if not isinstance(item, dict):
            continue

        action = str(item.get("action", "IGNORE")).strip().upper()
        trade_date = _normalize_date_str(str(item.get("trade_date", "")))
        name = str(item.get("name", "")).strip()
        raw_code = str(item.get("symbol", "")).strip()

        if action in ("CASH_IN", "CASH_OUT"):
            raw_net = item.get("net_amount", item.get("amount", "0"))
            try:
                net_val = abs(to_decimal(raw_net, "net_amount"))
            except ValueError:
                warnings.append(f"第 {index} 行银证转账金额无法解析，已跳过")
                continue

            cleaned_entries.append(
                {
                    "trade_date": trade_date,
                    "symbol": "",
                    "name": name or ("银行转存" if action == "CASH_IN" else "银行转取"),
                    "action": action,
                    "quantity": 0,
                    "price": "0",
                    "amount": str(net_val),
                    "fee_total": "0.00",
                    "selected": True,
                }
            )
            continue

        # 过滤非股票/ETF（如申购配号、国债逆回购 R-003 等）
        if action not in ("BUY", "SELL") or any(raw_code.startswith(p) for p in _REPO_OR_NON_STOCK_PREFIXES):
            cleaned_entries.append(
                {
                    "trade_date": trade_date,
                    "symbol": raw_code,
                    "name": name,
                    "action": "IGNORE",
                    "quantity": 0,
                    "price": "0",
                    "amount": str(item.get("net_amount", "0")),
                    "fee_total": "0.00",
                    "selected": False,
                }
            )
            continue

        try:
            symbol = normalize_symbol(raw_code)
            qty = abs(int(Decimal(str(item.get("quantity", 0)).strip())))
            price = to_decimal(item.get("price", "0"), "price")
        except (ValueError, ArithmeticError):
            warnings.append(f"第 {index} 行({raw_code} {name})成交字段无法解析，已跳过")
            continue

        if qty <= 0 or price <= ZERO:
            warnings.append(f"第 {index} 行({symbol})数量或价格非正，已跳过")
            continue

        # 关键：用券商交割单的「发生金额」反算精确费用（精准到分）
        fee_total_str = ""
        raw_net = item.get("net_amount")
        if raw_net is not None and str(raw_net).strip() != "":
            try:
                net_abs = abs(to_decimal(raw_net, "net_amount"))
                gross = price * Decimal(qty)
                inferred_fee = (net_abs - gross) if action == "BUY" else (gross - net_abs)
                if inferred_fee >= ZERO and inferred_fee <= gross * Decimal("0.05"):
                    fee_total_str = f"{inferred_fee:.2f}"
            except ValueError:
                pass

        try:
            execution_time = normalize_execution_time(item.get("execution_time"))
        except ValueError:
            execution_time = ""
            warnings.append(f"第 {index} 行成交时间无法确认，请核对或留空")

        cleaned_entries.append(
            {
                "trade_date": trade_date,
                "symbol": symbol,
                "execution_time": execution_time,
                "name": name or symbol,
                "action": action,
                "quantity": qty,
                "price": str(price),
                "amount": str(raw_net or ""),
                "fee_total": fee_total_str,
                "selected": True,
            }
        )

    return OcrTradesDraft(
        final_cash_balance=final_cash,
        entries=tuple(cleaned_entries),
        warnings=tuple(warnings),
    )


def parse_watchlist_ocr_json_payload(raw_text: str) -> OcrWatchlistDraft:
    """防御性解析自选股截图 OCR JSON 响应。"""
    parsed = _extract_json_dict(raw_text)
    raw_items = parsed.get("items", [])
    if not isinstance(raw_items, list):
        raise ValueError("自选股识别响应缺少 items 数组")

    cleaned_items: list[dict[str, object]] = []
    warnings: list[str] = []
    seen: set[str] = set()

    for index, entry in enumerate(raw_items, start=1):
        if not isinstance(entry, dict):
            continue

        raw_code = str(entry.get("symbol", "")).strip()
        try:
            symbol = normalize_symbol(raw_code)
        except ValueError:
            warnings.append(f"第 {index} 条自选代码无法识别({raw_code!r})，已跳过")
            continue

        if symbol in seen:
            continue

        seen.add(symbol)
        cleaned_items.append(
            {
                "symbol": symbol,
                "name": str(entry.get("name", "")).strip() or symbol,
                "security_type": infer_security_type(symbol).value,
                "note": str(entry.get("note", "")).strip(),
            }
        )

    return OcrWatchlistDraft(items=tuple(cleaned_items), warnings=tuple(warnings))


class _OcrRedirectHandler(urllib.request.HTTPRedirectHandler):
    """只接受同源跳转，避免把认证头或持仓截图转发到其他服务。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        origin = ocr_service_origin(req.full_url)
        if origin is None or ocr_service_origin(newurl) != origin:
            raise urllib.error.HTTPError(req.full_url, code, "OCR 服务跨源重定向", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class OpenAICompatibleVisionOcrProvider(OcrProvider):
    """基于 OpenAI Chat Completions 视觉协议（支持 OpenRouter 及自定义兼容端点）的适配器。"""

    def __init__(self, config: OcrConfig) -> None:
        self._config = config

    def recognize_holdings(self, image_bytes: bytes, mime_type: str = "image/png") -> OcrHoldingsDraft:
        """识别持仓汇总截图。"""
        content = self._call_vision_model(
            image_bytes=image_bytes,
            mime_type=mime_type,
            system_prompt=_HOLDINGS_PROMPT,
            user_prompt="请提取这张券商持仓截图中的可用资金和持仓列表。",
        )
        return parse_ocr_json_payload(content)

    def recognize_trades(self, image_bytes: bytes, mime_type: str = "image/png") -> OcrTradesDraft:
        """识别交易流水/交割单截图。"""
        content = self._call_vision_model(
            image_bytes=image_bytes,
            mime_type=mime_type,
            system_prompt=_TRADES_PROMPT,
            user_prompt="请逐行提取这张交易流水截图中的所有转账与买卖成交记录，并保留发生金额与末行本次金额。",
        )
        return parse_trades_ocr_json_payload(content)

    def recognize_watchlist(self, image_bytes: bytes, mime_type: str = "image/png") -> OcrWatchlistDraft:
        """识别自选股截图。"""
        content = self._call_vision_model(
            image_bytes=image_bytes,
            mime_type=mime_type,
            system_prompt=_WATCHLIST_PROMPT,
            user_prompt="请提取这张自选股截图中的股票/ETF代码与名称列表。",
        )
        return parse_watchlist_ocr_json_payload(content)

    def _call_vision_model(
        self,
        image_bytes: bytes,
        mime_type: str,
        system_prompt: str,
        user_prompt: str,
    ) -> str:
        """发送 base64 图片至 OpenRouter/OpenAI 兼容端点并返回文本内容。"""
        if not self._config.is_configured:
            raise RuntimeError("未配置 AI 视觉解析接口，请先在「设置」页配置 OpenRouter 或兼容视觉 API")

        if not image_bytes:
            raise ValueError("上传的图片内容为空")

        encoded = base64.b64encode(image_bytes).decode("ascii")
        data_uri = f"data:{mime_type};base64,{encoded}"

        request_body = {
            "model": self._config.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_prompt},
                        {"type": "image_url", "image_url": {"url": data_uri}},
                    ],
                },
            ],
        }
        headers = {
            "Content-Type": "application/json",
            "HTTP-Referer": "https://local.cardputerzero",
            "X-Title": "carputerStock",
        }
        if self._config.api_key:
            headers["Authorization"] = f"Bearer {self._config.api_key}"

        request = urllib.request.Request(
            self._config.endpoint_url,
            data=json.dumps(request_body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            opener = urllib.request.build_opener(_OcrRedirectHandler())
            with opener.open(request, timeout=self._config.timeout_seconds) as response:
                response_bytes = response.read()
        except urllib.error.HTTPError as exc:
            exc.close()
            raise RuntimeError(f"AI 视觉接口返回 HTTP {exc.code}，请核对服务地址、认证和模型设置") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"AI 视觉接口调用失败: {exc}") from exc

        try:
            response_json = json.loads(response_bytes.decode("utf-8"))
            choices = response_json.get("choices")
            if isinstance(choices, list) and choices:
                return str(choices[0]["message"]["content"])
            return response_bytes.decode("utf-8")
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(f"AI 视觉响应结构异常: {exc}") from exc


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
