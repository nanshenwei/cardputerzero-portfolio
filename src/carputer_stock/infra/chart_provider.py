"""公开免费 A 股分时走势与多周期 K 线适配器（主：腾讯财经，备：东方财富）。

职责：
1. 定义 ChartProvider 抽象接口及标准返回契约（IntradaySeriesResult / KlineSeriesResult）；
2. 实现 TencentChartProvider（分时 minute/query、前复权日周月 fqkline、分钟线 mkline）；
3. 实现 EastMoneyChartProvider（trends2 分时与 kline 前复权多周期备源）；
4. 统一规整外部接口的 OCHL 字段顺序差异，过滤集合竞价与盘后定价噪点，计算分时均价线。
边界：仅负责外部 HTTP 拉取与防御性解析，不管理缓存落盘、不持有轮询线程、不操作 UI。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import urllib.error
import urllib.request

from carputer_stock.domain.indicators import is_regular_intraday_hhmm, normalize_minute_hhmm
from carputer_stock.domain.models import ChartPeriod, IntradayPoint, KlineBar, ZERO
from carputer_stock.domain.symbol import normalize_symbol
from carputer_stock.infra.observability import MetricsRegistry, get_logger


_LOGGER = get_logger("infra.chart_provider")
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_AVG_PREC = Decimal("0.0001")
_SHARES_PER_LOT = Decimal("100")
_VWAP_SCALE_TOLERANCE = Decimal("5")

# ifzq.gtimg.cn 优先，web.ifzq.gtimg.cn 作同协议备机（规避单节点 501 限流）
_TENCENT_MINUTE_URLS = (
    "https://ifzq.gtimg.cn/appstock/app/minute/query?code={symbol}",
    "https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={symbol}",
)
_TENCENT_FQKLINE_URLS = (
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},{period_key},,,{count},qfq",
    "https://ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},{period_key},,,{count},qfq",
)
_TENCENT_MKLINE_URLS = (
    "https://ifzq.gtimg.cn/appstock/app/kline/mkline?param={symbol},{period_key},,{count}",
    "https://web.ifzq.gtimg.cn/appstock/app/kline/mkline?param={symbol},{period_key},,{count}",
)

_TENCENT_FQ_PERIOD_KEYS: dict[ChartPeriod, str] = {
    ChartPeriod.D1: "day",
    ChartPeriod.W1: "week",
    ChartPeriod.MN1: "month",
}

_TENCENT_MINUTE_PERIOD_KEYS: dict[ChartPeriod, str] = {
    ChartPeriod.M5: "m5",
    ChartPeriod.M15: "m15",
    ChartPeriod.M30: "m30",
    ChartPeriod.M60: "m60",
}

_EASTMONEY_TRENDS_URL = (
    "https://push2his.eastmoney.com/api/qt/stock/trends2/get"
    "?secid={secid}&fields1=f1,f2,f3,f4,f5,f6,f7,f8"
    "&fields2=f51,f52,f53,f54,f55,f56,f57,f58&ndays=1"
)
_EASTMONEY_KLINE_URL = (
    "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    "?secid={secid}&fields1=f1,f2,f3,f4,f5,f6"
    "&fields2=f51,f52,f53,f54,f55,f56,f57,f58"
    "&klt={klt}&fqt=1&end=20500101&lmt={count}"
)

_EASTMONEY_KLT_MAP: dict[ChartPeriod, int] = {
    ChartPeriod.M5: 5,
    ChartPeriod.M15: 15,
    ChartPeriod.M30: 30,
    ChartPeriod.M60: 60,
    ChartPeriod.D1: 101,
    ChartPeriod.W1: 102,
    ChartPeriod.MN1: 103,
}


@dataclass(frozen=True)
class IntradaySeriesResult:
    """外部行情源返回的标准化单日分时序列结果。"""

    symbol: str
    trading_date: str
    prev_close: Decimal
    points: tuple[IntradayPoint, ...]
    source: str


@dataclass(frozen=True)
class KlineSeriesResult:
    """外部行情源返回的标准化多周期前复权 K 线结果。"""

    symbol: str
    period: ChartPeriod
    bars: tuple[KlineBar, ...]
    source: str


def _parse_decimal_or_none(raw_value: object) -> Decimal | None:
    """将任意标量安全解析为有限 Decimal，非法值返回 None。"""
    if isinstance(raw_value, bool) or raw_value is None:
        return None

    text = str(raw_value).strip()
    if not text:
        return None

    try:
        parsed = Decimal(text)
    except InvalidOperation:
        return None

    if not parsed.is_finite():
        return None

    return parsed


def _parse_positive_price(raw_value: object) -> Decimal | None:
    """解析严格大于 0 的有限价格。"""
    parsed = _parse_decimal_or_none(raw_value)
    if parsed is None or parsed <= ZERO:
        return None

    return parsed


def _parse_non_negative_decimal(raw_value: object) -> Decimal:
    """解析非负数量或成交额，异常时安全归零。"""
    parsed = _parse_decimal_or_none(raw_value)
    if parsed is None or parsed < ZERO:
        return ZERO

    return parsed


def _format_iso_date(raw_date: str) -> str:
    """将 '20261202' 或 '2026-12-02' 规范为 'YYYY-MM-DD'。"""
    cleaned = raw_date.strip()
    if len(cleaned) == 8 and cleaned.isdigit():
        return f"{cleaned[:4]}-{cleaned[4:6]}-{cleaned[6:8]}"

    if len(cleaned) >= 10 and cleaned[4] == "-" and cleaned[7] == "-":
        return cleaned[:10]

    return cleaned


def _format_kline_bar_time(raw_time: str, is_minute_period: bool) -> str:
    """统一规整 K 线时间戳格式（日周月 'YYYY-MM-DD'，分钟线 'YYYY-MM-DD HH:MM'）。"""
    cleaned = raw_time.strip()
    if not is_minute_period:
        return _format_iso_date(cleaned)

    if len(cleaned) == 12 and cleaned.isdigit():
        return f"{cleaned[:4]}-{cleaned[4:6]}-{cleaned[6:8]} {cleaned[8:10]}:{cleaned[10:12]}"

    if len(cleaned) >= 16 and cleaned[4] == "-" and cleaned[10] == " ":
        return cleaned[:16]

    return cleaned


def _symbol_to_eastmoney_secid(symbol: str) -> str:
    """将标准代码转换为东方财富 secid（沪市 '1.xxxxxx'，深市与北交所 '0.xxxxxx'）。"""
    normalized = normalize_symbol(symbol)
    market = normalized[:2]
    digits = normalized[2:]
    prefix = "1" if market == "sh" else "0"
    return f"{prefix}.{digits}"


class ChartProvider(ABC):
    """分时走势与多周期历史 K 线外部数据源抽象接口。"""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """返回数据源稳定英文标识。"""

    @abstractmethod
    def fetch_intraday(self, symbol: str) -> IntradaySeriesResult:
        """拉取指定标准证券代码的当日分时走势序列。"""

    @abstractmethod
    def fetch_kline(self, symbol: str, period: ChartPeriod, count: int = 160) -> KlineSeriesResult:
        """拉取指定标准证券代码与周期的前复权 K 线序列。"""


class TencentChartProvider(ChartProvider):
    """腾讯财经分时与前复权 K 线适配器（主数据源）。"""

    def __init__(
        self,
        timeout_seconds: float = 6.0,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self._timeout_seconds = max(1.0, timeout_seconds)
        self._metrics = metrics

    @property
    def provider_name(self) -> str:
        """返回腾讯图表数据源标识。"""
        return "tencent"

    def fetch_intraday(self, symbol: str) -> IntradaySeriesResult:
        """从腾讯财经双接入节点拉取单只标的当日分时走势。"""
        normalized = normalize_symbol(symbol)
        urls = tuple(template.format(symbol=normalized) for template in _TENCENT_MINUTE_URLS)
        payload = self._fetch_json_with_fallback(urls)
        return self.parse_intraday_payload(normalized, payload)

    def fetch_kline(self, symbol: str, period: ChartPeriod, count: int = 160) -> KlineSeriesResult:
        """从腾讯财经接口拉取分钟 K 线或前复权日/周/月 K 线。"""
        normalized = normalize_symbol(symbol)
        safe_count = max(1, min(320, int(count)))

        if period in _TENCENT_FQ_PERIOD_KEYS:
            period_key = _TENCENT_FQ_PERIOD_KEYS[period]
            urls = tuple(
                template.format(symbol=normalized, period_key=period_key, count=safe_count)
                for template in _TENCENT_FQKLINE_URLS
            )
        elif period in _TENCENT_MINUTE_PERIOD_KEYS:
            period_key = _TENCENT_MINUTE_PERIOD_KEYS[period]
            urls = tuple(
                template.format(symbol=normalized, period_key=period_key, count=safe_count)
                for template in _TENCENT_MKLINE_URLS
            )
        else:
            raise ValueError(f"腾讯 K 线接口不支持周期: {period.value}")

        payload = self._fetch_json_with_fallback(urls)
        return self.parse_kline_payload(normalized, period, payload)

    def parse_intraday_payload(self, symbol: str, payload: dict[str, object]) -> IntradaySeriesResult:
        """防御性解析腾讯分时 JSON 响应，过滤非连续竞价时段并推导分时均价。

        说明：腾讯返回点格式为 'HHMM price cum_vol cum_amount'，且可能附带 15:05–15:30
        盘后定价交易点；本函数严格保留 09:30–11:30 与 13:00–15:00 常规时段点。
        不同标的的累计量可能以股或手表示，整段采用同一单位计算均价。
        无有效样本或同票时沿用按手处理，缺少累计量或成交额的分钟使用成交价。
        """
        data_root = payload.get("data")
        if not isinstance(data_root, dict):
            raise ValueError("腾讯分时响应缺少 data 节点")

        sym_node = data_root.get(symbol)
        if not isinstance(sym_node, dict):
            raise ValueError(f"腾讯分时响应缺少标的节点: {symbol}")

        inner = sym_node.get("data")
        if not isinstance(inner, dict):
            raise ValueError(f"腾讯分时响应缺少 data.data 明细: {symbol}")

        trading_date = _format_iso_date(str(inner.get("date", "")))
        raw_lines = inner.get("data")
        if not isinstance(raw_lines, list):
            raise ValueError(f"腾讯分时序列非法: {symbol}")

        prev_close = self._extract_prev_close_from_qt(sym_node, symbol)
        rows: list[tuple[str, Decimal, Decimal, Decimal]] = []
        shares_samples = 0
        lots_samples = 0
        min_price_ratio = Decimal(1) / _VWAP_SCALE_TOLERANCE
        min_lots_ratio = _SHARES_PER_LOT / _VWAP_SCALE_TOLERANCE
        max_lots_ratio = _SHARES_PER_LOT * _VWAP_SCALE_TOLERANCE

        for raw_entry in raw_lines:
            if not isinstance(raw_entry, str):
                continue

            parts = raw_entry.strip().split()
            if len(parts) < 3:
                continue

            hhmm = normalize_minute_hhmm(parts[0])
            if hhmm is None or not is_regular_intraday_hhmm(hhmm):
                continue

            price = _parse_positive_price(parts[1])
            if price is None:
                continue

            cum_vol = _parse_non_negative_decimal(parts[2])
            cum_amount = _parse_non_negative_decimal(parts[3]) if len(parts) >= 4 else ZERO
            rows.append((hhmm, price, cum_vol, cum_amount))

            if cum_vol > ZERO and cum_amount > ZERO:
                ratio = cum_amount / (cum_vol * price)
                if min_price_ratio <= ratio <= _VWAP_SCALE_TOLERANCE:
                    shares_samples += 1
                elif min_lots_ratio <= ratio <= max_lots_ratio:
                    lots_samples += 1

        # 多个有效分钟投票，缺失成交额或离群值不决定单位。
        shares_per_unit = Decimal(1) if shares_samples > lots_samples else _SHARES_PER_LOT
        points_by_minute: dict[str, IntradayPoint] = {}
        last_cum_volume = ZERO
        for hhmm, price, cum_vol, cum_amount in rows:
            delta_vol = cum_vol - last_cum_volume if cum_vol >= last_cum_volume else ZERO
            if cum_vol > last_cum_volume:
                last_cum_volume = cum_vol

            if cum_vol > ZERO and cum_amount > ZERO:
                avg_price = (cum_amount / (cum_vol * shares_per_unit)).quantize(_AVG_PREC, rounding=ROUND_HALF_UP)
                if avg_price <= ZERO:
                    avg_price = price
            else:
                avg_price = price

            points_by_minute[hhmm] = IntradayPoint(
                minute_hhmm=hhmm,
                price=price,
                avg_price=avg_price,
                volume=delta_vol,
                cum_volume=cum_vol,
            )

        ordered_points = tuple(points_by_minute[key] for key in sorted(points_by_minute.keys()))
        if prev_close <= ZERO and ordered_points:
            prev_close = ordered_points[0].price

        return IntradaySeriesResult(
            symbol=symbol,
            trading_date=trading_date,
            prev_close=prev_close,
            points=ordered_points,
            source=self.provider_name,
        )

    def parse_kline_payload(
        self,
        symbol: str,
        period: ChartPeriod,
        payload: dict[str, object],
    ) -> KlineSeriesResult:
        """防御性解析腾讯 K 线响应（注意腾讯数组顺序为 OCHL：[时间, 开, 收, 高, 低, 量]）。"""
        data_root = payload.get("data")
        if not isinstance(data_root, dict):
            raise ValueError("腾讯 K 线响应缺少 data 节点")

        sym_node = data_root.get(symbol)
        if not isinstance(sym_node, dict):
            raise ValueError(f"腾讯 K 线响应缺少标的节点: {symbol}")

        is_minute = period in _TENCENT_MINUTE_PERIOD_KEYS
        if is_minute:
            key = _TENCENT_MINUTE_PERIOD_KEYS[period]
            raw_rows = sym_node.get(key)
        else:
            base_key = _TENCENT_FQ_PERIOD_KEYS[period]
            raw_rows = sym_node.get(f"qfq{base_key}")
            if not isinstance(raw_rows, list) or not raw_rows:
                raw_rows = sym_node.get(base_key)

        if not isinstance(raw_rows, list):
            raise ValueError(f"腾讯 K 线缺少 {period.value} 序列: {symbol}")

        bars_by_time: dict[str, KlineBar] = {}
        for row in raw_rows:
            if not isinstance(row, list) or len(row) < 6:
                continue

            bar_time = _format_kline_bar_time(str(row[0]), is_minute_period=is_minute)
            open_price = _parse_positive_price(row[1])
            close_price = _parse_positive_price(row[2])
            high_price = _parse_positive_price(row[3])
            low_price = _parse_positive_price(row[4])
            volume = _parse_non_negative_decimal(row[5])

            if not bar_time or None in (open_price, close_price, high_price, low_price):
                continue

            assert open_price is not None
            assert close_price is not None
            assert high_price is not None
            assert low_price is not None
            norm_high = max(high_price, open_price, close_price)
            norm_low = min(low_price, open_price, close_price)
            bars_by_time[bar_time] = KlineBar(
                bar_time=bar_time,
                open_price=open_price,
                high_price=norm_high,
                low_price=norm_low,
                close_price=close_price,
                volume=volume,
                amount=ZERO,
            )

        ordered_bars = tuple(bars_by_time[key] for key in sorted(bars_by_time.keys()))
        return KlineSeriesResult(
            symbol=symbol,
            period=period,
            bars=ordered_bars,
            source=self.provider_name,
        )

    def _extract_prev_close_from_qt(self, sym_node: dict[str, object], symbol: str) -> Decimal:
        """尝试从腾讯附带的 qt 实时字段中提取昨收价（索引 4）。"""
        qt_node = sym_node.get("qt")
        if not isinstance(qt_node, dict):
            return ZERO

        fields = qt_node.get(symbol)
        if not isinstance(fields, list) or len(fields) <= 4:
            return ZERO

        parsed = _parse_positive_price(fields[4])
        return parsed if parsed is not None else ZERO

    def _fetch_json_with_fallback(self, urls: tuple[str, ...]) -> dict[str, object]:
        """依次尝试腾讯主/备接入域名，规避单域名临时 501 或限流。"""
        last_error: Exception | None = None
        for url in urls:
            try:
                return self._fetch_json(url)
            except (RuntimeError, ValueError) as exc:
                last_error = exc

        raise last_error if last_error is not None else RuntimeError("腾讯图表接口无可用地址")

    def _fetch_json(self, url: str) -> dict[str, object]:
        """发起 HTTPS 请求并解码 JSON 响应字典。"""
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": _USER_AGENT,
                "Referer": "https://gu.qq.com/",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds) as response:
                raw_bytes = response.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"腾讯图表接口请求失败: {exc}") from exc

        try:
            parsed = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            self._count_parse_error(f"腾讯图表 JSON 解析失败: {exc}")
            raise ValueError(f"腾讯图表 JSON 解析失败: {exc}") from exc

        if not isinstance(parsed, dict):
            raise ValueError("腾讯图表响应根节点不是 JSON 对象")

        return parsed

    def _count_parse_error(self, detail: str) -> None:
        """记录图表报文解析失败指标与告警日志。"""
        if self._metrics is not None:
            self._metrics.increment("chart_parse_error")
        _LOGGER.warning("图表解析异常: %s", detail)


class EastMoneyChartProvider(ChartProvider):
    """东方财富分时与前复权 K 线适配器（备用数据源）。"""

    def __init__(
        self,
        timeout_seconds: float = 6.0,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self._timeout_seconds = max(1.0, timeout_seconds)
        self._metrics = metrics

    @property
    def provider_name(self) -> str:
        """返回东方财富图表数据源标识。"""
        return "eastmoney"

    def fetch_intraday(self, symbol: str) -> IntradaySeriesResult:
        """从 push2his.eastmoney.com 拉取当日分时走势。"""
        normalized = normalize_symbol(symbol)
        secid = _symbol_to_eastmoney_secid(normalized)
        url = _EASTMONEY_TRENDS_URL.format(secid=secid)
        payload = self._fetch_json(url)
        return self.parse_intraday_payload(normalized, payload)

    def fetch_kline(self, symbol: str, period: ChartPeriod, count: int = 160) -> KlineSeriesResult:
        """从 push2his.eastmoney.com 拉取前复权多周期 K 线。"""
        normalized = normalize_symbol(symbol)
        klt = _EASTMONEY_KLT_MAP.get(period)
        if klt is None:
            raise ValueError(f"东方财富 K 线接口不支持周期: {period.value}")

        safe_count = max(1, min(320, int(count)))
        secid = _symbol_to_eastmoney_secid(normalized)
        url = _EASTMONEY_KLINE_URL.format(secid=secid, klt=klt, count=safe_count)
        payload = self._fetch_json(url)
        return self.parse_kline_payload(normalized, period, payload)

    def parse_intraday_payload(self, symbol: str, payload: dict[str, object]) -> IntradaySeriesResult:
        """防御性解析东财 trends2 分时 JSON，过滤 09:15–09:29 集合竞价点。"""
        data_node = payload.get("data")
        if not isinstance(data_node, dict):
            raise ValueError("东财分时响应缺少 data 节点")

        trends = data_node.get("trends")
        if not isinstance(trends, list):
            raise ValueError(f"东财分时响应缺少 trends 序列: {symbol}")

        prev_close = _parse_positive_price(data_node.get("preClose")) or ZERO
        trading_date = ""
        points_by_minute: dict[str, IntradayPoint] = {}
        cum_volume = ZERO

        for raw_entry in trends:
            if not isinstance(raw_entry, str):
                continue

            parts = raw_entry.strip().split(",")
            if len(parts) < 8:
                continue

            timestamp_str = parts[0].strip()
            if len(timestamp_str) >= 10 and not trading_date:
                trading_date = _format_iso_date(timestamp_str[:10])

            hhmm = normalize_minute_hhmm(timestamp_str)
            if hhmm is None or not is_regular_intraday_hhmm(hhmm):
                continue

            price = _parse_positive_price(parts[2])
            if price is None:
                continue

            avg_price = _parse_positive_price(parts[7]) or price
            volume = _parse_non_negative_decimal(parts[5])
            cum_volume += volume

            points_by_minute[hhmm] = IntradayPoint(
                minute_hhmm=hhmm,
                price=price,
                avg_price=avg_price,
                volume=volume,
                cum_volume=cum_volume,
            )

        ordered_points = tuple(points_by_minute[key] for key in sorted(points_by_minute.keys()))
        if prev_close <= ZERO and ordered_points:
            prev_close = ordered_points[0].price

        return IntradaySeriesResult(
            symbol=symbol,
            trading_date=trading_date,
            prev_close=prev_close,
            points=ordered_points,
            source=self.provider_name,
        )

    def parse_kline_payload(
        self,
        symbol: str,
        period: ChartPeriod,
        payload: dict[str, object],
    ) -> KlineSeriesResult:
        """防御性解析东财前复权 K 线（字段顺序为 OCHL：时间,开,收,高,低,量,额,振幅）。"""
        data_node = payload.get("data")
        if not isinstance(data_node, dict):
            raise ValueError("东财 K 线响应缺少 data 节点")

        raw_lines = data_node.get("klines")
        if not isinstance(raw_lines, list):
            raise ValueError(f"东财 K 线响应缺少 klines 序列: {symbol}")

        is_minute = period in (ChartPeriod.M5, ChartPeriod.M15, ChartPeriod.M30, ChartPeriod.M60)
        bars_by_time: dict[str, KlineBar] = {}

        for raw_entry in raw_lines:
            if not isinstance(raw_entry, str):
                continue

            parts = raw_entry.strip().split(",")
            if len(parts) < 7:
                continue

            bar_time = _format_kline_bar_time(parts[0], is_minute_period=is_minute)
            open_price = _parse_positive_price(parts[1])
            close_price = _parse_positive_price(parts[2])
            high_price = _parse_positive_price(parts[3])
            low_price = _parse_positive_price(parts[4])
            volume = _parse_non_negative_decimal(parts[5])
            amount = _parse_non_negative_decimal(parts[6])

            if not bar_time or None in (open_price, close_price, high_price, low_price):
                continue

            assert open_price is not None
            assert close_price is not None
            assert high_price is not None
            assert low_price is not None
            norm_high = max(high_price, open_price, close_price)
            norm_low = min(low_price, open_price, close_price)
            bars_by_time[bar_time] = KlineBar(
                bar_time=bar_time,
                open_price=open_price,
                high_price=norm_high,
                low_price=norm_low,
                close_price=close_price,
                volume=volume,
                amount=amount,
            )

        ordered_bars = tuple(bars_by_time[key] for key in sorted(bars_by_time.keys()))
        return KlineSeriesResult(
            symbol=symbol,
            period=period,
            bars=ordered_bars,
            source=self.provider_name,
        )

    def _fetch_json(self, url: str) -> dict[str, object]:
        """发起 HTTPS 请求并解码 JSON 响应字典。"""
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": _USER_AGENT,
                "Referer": "https://quote.eastmoney.com/",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds) as response:
                raw_bytes = response.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"东财图表接口请求失败: {exc}") from exc

        try:
            parsed = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            self._count_parse_error(f"东财图表 JSON 解析失败: {exc}")
            raise ValueError(f"东财图表 JSON 解析失败: {exc}") from exc

        if not isinstance(parsed, dict):
            raise ValueError("东财图表响应根节点不是 JSON 对象")

        return parsed

    def _count_parse_error(self, detail: str) -> None:
        """记录图表报文解析失败指标与告警日志。"""
        if self._metrics is not None:
            self._metrics.increment("chart_parse_error")
        _LOGGER.warning("图表解析异常: %s", detail)
