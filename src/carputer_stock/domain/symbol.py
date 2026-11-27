"""A 股证券代码标准化与标的类型（股票/ETF）识别。

职责：统一将不同来源的股票代码规整为 sh/sz/bj + 6位数字格式，并推断 STOCK 或 ETF。
边界：纯字符串与规则校验，不访问行情源或本地文件。
"""

from enum import Enum
import re


class SecurityType(str, Enum):
    """证券标的类型（决定是否适用印花税与过户费规则）。"""

    STOCK = "STOCK"
    ETF = "ETF"


_FULL_SYMBOL_PATTERN = re.compile(r"^(sh|sz|bj)(\d{6})$")
_DOT_SUFFIX_PATTERN = re.compile(r"^(\d{6})\.(sh|sz|bj)$")
_PLAIN_CODE_PATTERN = re.compile(r"^(\d{6})$")

# 沪市常见场内基金/ETF 代码前两位：50/51/52/56/58
_SH_ETF_PREFIXES = ("50", "51", "52", "56", "58")
# 深市常见场内基金/ETF/LOF 代码前两位：15/16/18
_SZ_ETF_PREFIXES = ("15", "16", "18")


def infer_market_prefix(six_digit_code: str) -> str:
    """根据 6 位 A 股数字代码推断交易所前缀（sh/sz/bj）。

    Args:
        six_digit_code: 6 位数字证券代码。

    Returns:
        小写市场前缀：'sh'、'sz' 或 'bj'。

    Raises:
        ValueError: 代码不是合法的 6 位 A 股/场内基金号段。
    """
    if not _PLAIN_CODE_PATTERN.match(six_digit_code):
        raise ValueError(f"非法证券数字代码: {six_digit_code!r}")

    if six_digit_code.startswith(("6", "5")):
        return "sh"

    if six_digit_code.startswith(("0", "3", "1", "2")):
        return "sz"

    if six_digit_code.startswith(("4", "8", "92")):
        return "bj"

    raise ValueError(f"无法识别交易所号段: {six_digit_code!r}")


def normalize_symbol(raw_symbol: str) -> str:
    """将输入证券代码标准化为小写 '<market><6digits>' 格式（如 'sh600519'）。

    支持输入示例：'600519'、'SH600519'、'600519.SH'、'sz159915'、'000001.sz'。

    Args:
        raw_symbol: 外部或用户输入的原始证券代码。

    Returns:
        标准化后的证券代码字符串。

    Raises:
        ValueError: 输入为空或格式非法。
    """
    if not isinstance(raw_symbol, str):
        raise ValueError("证券代码必须为字符串")

    cleaned = raw_symbol.strip().lower()
    if not cleaned:
        raise ValueError("证券代码不能为空")

    full_match = _FULL_SYMBOL_PATTERN.match(cleaned)
    if full_match is not None:
        return f"{full_match.group(1)}{full_match.group(2)}"

    dot_match = _DOT_SUFFIX_PATTERN.match(cleaned)
    if dot_match is not None:
        return f"{dot_match.group(2)}{dot_match.group(1)}"

    plain_match = _PLAIN_CODE_PATTERN.match(cleaned)
    if plain_match is not None:
        digits = plain_match.group(1)
        prefix = infer_market_prefix(digits)
        return f"{prefix}{digits}"

    raise ValueError(f"不支持的证券代码格式: {raw_symbol!r}")


def infer_security_type(symbol: str) -> SecurityType:
    """根据标准证券代码推断标的类型（STOCK 或 ETF）。

    Args:
        symbol: 原始或标准证券代码。

    Returns:
        SecurityType.ETF 或 SecurityType.STOCK。
    """
    normalized = normalize_symbol(symbol)
    market = normalized[:2]
    digits = normalized[2:]

    if market == "sh" and digits.startswith(_SH_ETF_PREFIXES):
        return SecurityType.ETF

    if market == "sz" and digits.startswith(_SZ_ETF_PREFIXES):
        return SecurityType.ETF

    return SecurityType.STOCK


def extract_plain_code(symbol: str) -> str:
    """从标准证券代码中提取 6 位纯数字代码。"""
    normalized = normalize_symbol(symbol)
    return normalized[2:]
