"""公开免费 A 股行情源适配器（主：腾讯行情，备：新浪行情）与外部持仓源预留接口。

职责：
1. 定义 QuoteProvider 抽象接口；
2. 实现 TencentQuoteProvider 与 SinaQuoteProvider 的批量请求与防御性解析；
3. 按规划 §1.3 有意预留只读 PortfolioSourceAdapter 接口（供未来接入 QMT/PTrade 桥接）。
边界：仅负责外部 HTTP 报文拉取、编码解码与字段校验，不持有账本或轮询线程。
"""

from abc import ABC, abstractmethod
from decimal import Decimal, InvalidOperation
from typing import Sequence
import re
import urllib.error
import urllib.request

from carputer_stock.domain.models import PortfolioLedger, Quote, ZERO
from carputer_stock.domain.symbol import SecurityType, infer_security_type, normalize_symbol
from carputer_stock.infra.observability import MetricsRegistry, get_logger


_LOGGER = get_logger("infra.quote_provider")
_TENCENT_URL_TEMPLATE = "https://qt.gtimg.cn/q={symbols}"
_SINA_URL_TEMPLATE = "https://hq.sinajs.cn/list={symbols}"
_TENCENT_LINE_PATTERN = re.compile(r'^v_([a-z]{2}\d{6})="(.*)";?$')
_SINA_LINE_PATTERN = re.compile(r'^var\s+hq_str_([a-z]{2}\d{6})="(.*)";?$')
_USER_AGENT = "carputerStock/0.1 (+https://local.cardputerzero)"


def _parse_non_negative_decimal(raw_field: str) -> Decimal | None:
    """将行情字段解析为非负有限 Decimal；非法或负数返回 None。"""
    cleaned = raw_field.strip()
    if not cleaned:
        return None

    try:
        parsed = Decimal(cleaned)
    except InvalidOperation:
        return None

    if not parsed.is_finite() or parsed < ZERO:
        return None

    return parsed


def _parse_signed_decimal(raw_field: str) -> Decimal | None:
    """将可正可负的估值字段（如亏损股 PE）解析为有限 Decimal；空串或非法值返回 None。"""
    cleaned = raw_field.strip()
    if not cleaned:
        return None

    try:
        parsed = Decimal(cleaned)
    except InvalidOperation:
        return None

    if not parsed.is_finite():
        return None

    return parsed


def _parse_positive_decimal(raw_field: str) -> Decimal | None:
    """将须严格大于 0 的盘口字段（总市值、涨跌停价等）解析为正有限 Decimal。"""
    parsed = _parse_signed_decimal(raw_field)
    if parsed is None or parsed <= ZERO:
        return None

    return parsed


def _parse_non_negative_int(raw_field: str) -> int | None:
    """将成交量（手）解析为非负整数；允许带小数位的整数字符串。"""
    parsed = _parse_non_negative_decimal(raw_field)
    if parsed is None:
        return None

    return int(parsed)


def _part_at(parts: list[str], index: int) -> str:
    """安全按索引读取腾讯报文分段，越界时返回空串。"""
    if 0 <= index < len(parts):
        return parts[index]

    return ""


class QuoteProvider(ABC):
    """实时行情数据源抽象接口。"""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """返回数据源稳定英文标识。"""

    @abstractmethod
    def fetch_quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        """批量拉取指定标准证券代码的实时行情。

        Args:
            symbols: 标准证券代码序列（如 ['sh600519', 'sz000001']）。

        Returns:
            以标准代码为键的 Quote 字典（无效/解析失败条目被过滤并计数）。

        Raises:
            RuntimeError: 网络请求超时或上游 HTTP 不可用。
        """


class TencentQuoteProvider(QuoteProvider):
    """腾讯公开行情适配器（主数据源，单次批量拉取全部持仓）。"""

    def __init__(
        self,
        timeout_seconds: float = 4.0,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._metrics = metrics

    @property
    def provider_name(self) -> str:
        """返回腾讯数据源标识。"""
        return "tencent"

    def fetch_quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        """从 qt.gtimg.cn 批量拉取并解析行情。"""
        normalized_list = [normalize_symbol(code) for code in symbols]
        if not normalized_list:
            return {}

        url = _TENCENT_URL_TEMPLATE.format(symbols=",".join(normalized_list))
        request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds) as response:
                raw_bytes = response.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"腾讯行情请求失败: {exc}") from exc

        return self.parse_response_bytes(raw_bytes)

    def parse_response_bytes(self, raw_bytes: bytes) -> dict[str, Quote]:
        """防御性解析腾讯行情 GBK 响应报文。

        腾讯报文按 '~' 分隔，核心字段索引：
        1=名称, 3=最新价, 4=昨收, 5=今开, 30=时间戳, 33=最高价, 34=最低价。
        """
        decoded_text = raw_bytes.decode("gbk", errors="replace")
        quotes: dict[str, Quote] = {}

        for raw_line in decoded_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue

            match = _TENCENT_LINE_PATTERN.match(line)
            if match is None:
                self._count_parse_error("腾讯报文行格式无法匹配")
                continue

            symbol = match.group(1)
            body = match.group(2)
            if not body:
                self._count_parse_error(f"腾讯行情空体: {symbol}")
                continue

            parts = body.split("~")
            if len(parts) < 35:
                self._count_parse_error(f"腾讯行情字段截断({len(parts)}): {symbol}")
                continue

            last_price = _parse_non_negative_decimal(parts[3])
            prev_close = _parse_non_negative_decimal(parts[4])
            open_price = _parse_non_negative_decimal(parts[5]) or ZERO
            high_price = _parse_non_negative_decimal(parts[33]) or ZERO
            low_price = _parse_non_negative_decimal(parts[34]) or ZERO

            if last_price is None or prev_close is None:
                self._count_parse_error(f"腾讯行情价格非法: {symbol}")
                continue

            if last_price == ZERO and prev_close == ZERO:
                self._count_parse_error(f"腾讯行情现价与昨收均为0: {symbol}")
                continue

            is_suspended = last_price == ZERO and prev_close > ZERO
            is_etf = infer_security_type(symbol) == SecurityType.ETF

            volume_lots = _parse_non_negative_int(_part_at(parts, 36) or _part_at(parts, 6))
            amount_wan = _parse_non_negative_decimal(_part_at(parts, 57)) or _parse_non_negative_decimal(
                _part_at(parts, 37)
            )
            turnover_rate = _parse_non_negative_decimal(_part_at(parts, 38))
            amplitude = _parse_non_negative_decimal(_part_at(parts, 43))
            float_market_cap = _parse_positive_decimal(_part_at(parts, 44))
            total_market_cap = _parse_positive_decimal(_part_at(parts, 45))
            limit_up_price = _parse_positive_decimal(_part_at(parts, 47))
            limit_down_price = _parse_positive_decimal(_part_at(parts, 48))

            if is_etf:
                pe_ttm = None
                pe_dynamic = None
                pe_static = None
                pb_value = None
            else:
                pe_ttm = _parse_signed_decimal(_part_at(parts, 39))
                pe_dynamic = _parse_signed_decimal(_part_at(parts, 52))
                pe_static = _parse_signed_decimal(_part_at(parts, 53))
                raw_pb = _parse_signed_decimal(_part_at(parts, 46))
                pb_value = raw_pb if (raw_pb is not None and raw_pb != ZERO) else None

            quotes[symbol] = Quote(
                symbol=symbol,
                name=parts[1].strip() or symbol,
                last_price=last_price,
                prev_close=prev_close,
                open_price=open_price,
                high_price=high_price,
                low_price=low_price,
                quote_time=parts[30].strip(),
                source=self.provider_name,
                is_suspended=is_suspended,
                pe_dynamic=pe_dynamic,
                pe_static=pe_static,
                pe_ttm=pe_ttm,
                pb=pb_value,
                total_market_cap=total_market_cap,
                float_market_cap=float_market_cap,
                turnover_rate=turnover_rate,
                amplitude=amplitude,
                volume_lots=volume_lots,
                amount_wan=amount_wan,
                limit_up_price=limit_up_price,
                limit_down_price=limit_down_price,
            )

        return quotes

    def _count_parse_error(self, detail: str) -> None:
        """记录单条行情报文解析失败计数与告警日志。"""
        if self._metrics is not None:
            self._metrics.increment("quote_parse_error")
        _LOGGER.warning("行情解析异常: %s", detail)


class SinaQuoteProvider(QuoteProvider):
    """新浪公开行情适配器（备用数据源，自动附带合法 Referer）。"""

    def __init__(
        self,
        timeout_seconds: float = 4.0,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._metrics = metrics

    @property
    def provider_name(self) -> str:
        """返回新浪数据源标识。"""
        return "sina"

    def fetch_quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        """从 hq.sinajs.cn 批量拉取并解析行情。"""
        normalized_list = [normalize_symbol(code) for code in symbols]
        if not normalized_list:
            return {}

        url = _SINA_URL_TEMPLATE.format(symbols=",".join(normalized_list))
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": _USER_AGENT,
                "Referer": "https://finance.sina.com.cn/",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds) as response:
                raw_bytes = response.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"新浪行情请求失败: {exc}") from exc

        return self.parse_response_bytes(raw_bytes)

    def parse_response_bytes(self, raw_bytes: bytes) -> dict[str, Quote]:
        """防御性解析新浪行情 GBK 响应报文。

        新浪报文按 ',' 分隔，核心字段索引：
        0=名称, 1=今开, 2=昨收, 3=最新价, 4=最高价, 5=最低价, 30=日期, 31=时间。
        """
        decoded_text = raw_bytes.decode("gbk", errors="replace")
        quotes: dict[str, Quote] = {}

        for raw_line in decoded_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue

            match = _SINA_LINE_PATTERN.match(line)
            if match is None:
                self._count_parse_error("新浪报文行格式无法匹配")
                continue

            symbol = match.group(1)
            body = match.group(2)
            if not body:
                self._count_parse_error(f"新浪行情空体: {symbol}")
                continue

            parts = body.split(",")
            if len(parts) < 32:
                self._count_parse_error(f"新浪行情字段截断({len(parts)}): {symbol}")
                continue

            open_price = _parse_non_negative_decimal(parts[1]) or ZERO
            prev_close = _parse_non_negative_decimal(parts[2])
            last_price = _parse_non_negative_decimal(parts[3])
            high_price = _parse_non_negative_decimal(parts[4]) or ZERO
            low_price = _parse_non_negative_decimal(parts[5]) or ZERO

            if last_price is None or prev_close is None:
                self._count_parse_error(f"新浪行情价格非法: {symbol}")
                continue

            if last_price == ZERO and prev_close == ZERO:
                self._count_parse_error(f"新浪行情现价与昨收均为0: {symbol}")
                continue

            is_suspended = last_price == ZERO and prev_close > ZERO
            quote_time = f"{parts[30].strip()} {parts[31].strip()}".strip()
            quotes[symbol] = Quote(
                symbol=symbol,
                name=parts[0].strip() or symbol,
                last_price=last_price,
                prev_close=prev_close,
                open_price=open_price,
                high_price=high_price,
                low_price=low_price,
                quote_time=quote_time,
                source=self.provider_name,
                is_suspended=is_suspended,
            )

        return quotes

    def _count_parse_error(self, detail: str) -> None:
        """记录单条行情报文解析失败计数与告警日志。"""
        if self._metrics is not None:
            self._metrics.increment("quote_parse_error")
        _LOGGER.warning("行情解析异常: %s", detail)


class PortfolioSourceAdapter(ABC):
    """【有意预留 · Phase 4】外部只读持仓数据源适配器接口（遵循规范 §5）。

    预留原因：若用户后续在长江证券开通 miniQMT/PTrade 并搭建局域网只读桥接服务，
    可实现本接口替代手工校准同步，无需改动领域层与 UI 表现层。
    当前阶段未实现具体桥接后端，且不在 UI 上暴露任何入口。
    """

    @abstractmethod
    def fetch_readonly_ledger(self) -> PortfolioLedger:
        """从外部只读持仓源拉取最新账本快照。"""
