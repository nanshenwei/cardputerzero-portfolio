"""券商客户端持仓导出表（CSV/TSV）解析器。

职责：兼容解析长江证券汇智版（Mac/Win）与同花顺导出的持仓明细表，输出结构化校准草稿。
边界：纯文本解码与表头映射校验，不直接修改本地账本（须由用户核对后经协调层提交）。
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import csv
import io

from carputer_stock.domain.symbol import infer_security_type, normalize_symbol


_SYMBOL_HEADERS = ("证券代码", "股票代码", "代码", "symbol", "code")
_NAME_HEADERS = ("证券名称", "股票名称", "名称", "简称", "name")
_QTY_HEADERS = ("当前持仓", "股票余额", "证券数量", "持仓数量", "持仓股数", "股份余额", "quantity")
_COST_HEADERS = ("成本价", "参考成本价", "持仓成本", "买入均价", "avg_cost_price", "cost_price")


@dataclass(frozen=True)
class ImportedPositionDraft:
    """从券商导出表解析出的单条持仓草稿。"""

    symbol: str
    name: str
    security_type: str
    quantity: int
    avg_cost_price: Decimal


@dataclass(frozen=True)
class BrokerImportDraft:
    """持仓表解析结果（含可用条目与逐行警告信息）。"""

    positions: tuple[ImportedPositionDraft, ...]
    warnings: tuple[str, ...]
    detected_encoding: str


def _decode_table_bytes(raw_bytes: bytes) -> tuple[str, str]:
    """按常见中文券商导出编码顺序尝试解码（UTF-8-SIG → GB18030 → GBK）。"""
    for encoding_name in ("utf-8-sig", "gb18030", "gbk"):
        try:
            return raw_bytes.decode(encoding_name), encoding_name
        except UnicodeDecodeError:
            continue

    return raw_bytes.decode("utf-8", errors="replace"), "utf-8-replace"


def _find_header_column(headers: list[str], candidates: tuple[str, ...]) -> int | None:
    """在清洗后的表头列表中查找首个匹配候选列名的下标。"""
    normalized_headers = [header.strip().lower() for header in headers]
    for candidate in candidates:
        lowered = candidate.lower()
        for index, header in enumerate(normalized_headers):
            if header == lowered:
                return index

    return None


def _clean_number_text(raw_value: str) -> str:
    """去除千分位逗号、引号与首尾空白。"""
    return raw_value.strip().strip('"').strip("'").replace(",", "")


def parse_broker_holdings_table(raw_bytes: bytes) -> BrokerImportDraft:
    """解析长江证券汇智版或同花顺导出的 CSV/TSV 持仓文本。

    Args:
        raw_bytes: 上传文件的原始字节流。

    Returns:
        包含标准化持仓草稿与解析警告的 BrokerImportDraft。

    Raises:
        ValueError: 文件为空或无法识别必要的表头列（代码/数量/成本价）。
    """
    if not raw_bytes or not raw_bytes.strip():
        raise ValueError("上传的持仓文件内容为空")

    text, encoding_name = _decode_table_bytes(raw_bytes)
    non_empty_lines = [line for line in text.splitlines() if line.strip()]
    if len(non_empty_lines) < 2:
        raise ValueError("持仓文件缺少表头或数据行")

    first_line = non_empty_lines[0]
    delimiter = "\t" if first_line.count("\t") >= first_line.count(",") else ","

    reader = csv.reader(io.StringIO("\n".join(non_empty_lines)), delimiter=delimiter)
    rows = list(reader)
    headers = rows[0]

    symbol_col = _find_header_column(headers, _SYMBOL_HEADERS)
    qty_col = _find_header_column(headers, _QTY_HEADERS)
    cost_col = _find_header_column(headers, _COST_HEADERS)
    name_col = _find_header_column(headers, _NAME_HEADERS)

    if symbol_col is None or qty_col is None or cost_col is None:
        raise ValueError(
            "未识别到必需表头列（需要包含：证券代码、当前持仓/股票余额、成本价/参考成本价）"
        )

    drafts: list[ImportedPositionDraft] = []
    warnings: list[str] = []
    seen_symbols: set[str] = set()

    for line_number, row in enumerate(rows[1:], start=2):
        max_required = max(symbol_col, qty_col, cost_col)
        if len(row) <= max_required:
            warnings.append(f"第 {line_number} 行列数不足，已跳过")
            continue

        raw_code = _clean_number_text(row[symbol_col])
        if not raw_code or raw_code in ("合计", "总计"):
            continue

        try:
            symbol = normalize_symbol(raw_code)
        except ValueError:
            warnings.append(f"第 {line_number} 行证券代码无法识别({raw_code!r})，已跳过")
            continue

        if symbol in seen_symbols:
            warnings.append(f"第 {line_number} 行存在重复代码 {symbol}，已忽略重复项")
            continue

        try:
            qty_decimal = Decimal(_clean_number_text(row[qty_col]))
            quantity = int(qty_decimal)
            avg_cost = Decimal(_clean_number_text(row[cost_col]))
        except (InvalidOperation, ValueError):
            warnings.append(f"第 {line_number} 行({symbol})数量或成本价格式异常，已跳过")
            continue

        if quantity <= 0:
            warnings.append(f"第 {line_number} 行({symbol})持仓数量 <= 0，已跳过")
            continue

        if avg_cost < Decimal("0") or not avg_cost.is_finite():
            warnings.append(f"第 {line_number} 行({symbol})成本价非法，已跳过")
            continue

        raw_name = ""
        if name_col is not None and len(row) > name_col:
            raw_name = row[name_col].strip().strip('"')

        seen_symbols.add(symbol)
        drafts.append(
            ImportedPositionDraft(
                symbol=symbol,
                name=raw_name or symbol,
                security_type=infer_security_type(symbol).value,
                quantity=quantity,
                avg_cost_price=avg_cost,
            )
        )

    if not drafts:
        raise ValueError("未从文件中解析出任何有效持仓行")

    return BrokerImportDraft(
        positions=tuple(drafts),
        warnings=tuple(warnings),
        detected_encoding=encoding_name,
    )
