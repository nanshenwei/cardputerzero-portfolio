"""统一日志与可观测计数器模块（遵循规范 §4.1 与附录 A.7）。

职责：
1. 集中初始化滚动文件与控制台分级日志，禁止业务模块直接 print 或裸写日志流；
2. 提供线程安全的 MetricsRegistry，统计成功/失败/丢弃计数与最近延迟。
边界：日志模块不反向依赖 UI，UI 与 Web 状态页只读消费指标快照。
"""

from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
import logging
import threading


_LOGGER_ROOT_NAME = "carputer_stock"


@dataclass(frozen=True)
class MetricsSnapshot:
    """只读可观测指标快照，供状态页与诊断接口展示。"""

    counters: dict[str, int]
    last_quote_latency_ms: float | None
    avg_quote_latency_ms: float | None


class MetricsRegistry:
    """线程安全运行期指标计数器。

    线程安全：任意线程可并发调用 increment/record_latency/snapshot。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {
            "quote_fetch_ok": 0,
            "quote_fetch_error": 0,
            "quote_parse_error": 0,
            "quote_source_switch": 0,
            "ledger_write_ok": 0,
            "ledger_write_error": 0,
            "ledger_backup_recovery": 0,
            "web_requests": 0,
            "web_auth_denied": 0,
        }
        self._last_latency_ms: float | None = None
        self._latency_sum_ms = 0.0
        self._latency_samples = 0

    def increment(self, metric_name: str, delta: int = 1) -> None:
        """递增指定计数器。"""
        with self._lock:
            current = self._counters.get(metric_name, 0)
            self._counters[metric_name] = current + delta

    def record_quote_latency_ms(self, latency_ms: float) -> None:
        """记录单次行情拉取耗时（毫秒）。"""
        safe_latency = max(0.0, float(latency_ms))
        with self._lock:
            self._last_latency_ms = safe_latency
            self._latency_sum_ms += safe_latency
            self._latency_samples += 1

    def snapshot(self) -> MetricsSnapshot:
        """返回当前指标的不可变副本。"""
        with self._lock:
            copied_counters = dict(self._counters)
            if self._latency_samples > 0 and self._last_latency_ms is not None:
                avg_latency: float | None = round(self._latency_sum_ms / self._latency_samples, 1)
                last_latency: float | None = round(self._last_latency_ms, 1)
            else:
                avg_latency = None
                last_latency = None

        return MetricsSnapshot(
            counters=copied_counters,
            last_quote_latency_ms=last_latency,
            avg_quote_latency_ms=avg_latency,
        )


def configure_logging(
    log_file: Path | None,
    level_name: str = "INFO",
    max_bytes: int = 2 * 1024 * 1024,
    backup_count: int = 3,
    enable_console: bool = False,
) -> logging.Logger:
    """配置应用根日志器（幂等重配，避免重复挂载 handler）。

    Args:
        log_file: 滚动日志文件路径；为 None 时不写文件。
        level_name: 日志级别（DEBUG/INFO/WARNING/ERROR）。
        max_bytes: 单日志文件上限字节数（保护 SD 卡空间）。
        backup_count: 滚动保留历史日志文件份数。
        enable_console: 是否输出到 stderr（TUI 模式下应关闭以避免破坏屏幕排版）。

    Returns:
        配置完成的根 Logger 实例。
    """
    logger = logging.getLogger(_LOGGER_ROOT_NAME)
    level = getattr(logging, level_name.upper(), logging.INFO)
    logger.setLevel(level)
    logger.propagate = False

    for existing_handler in list(logger.handlers):
        logger.removeHandler(existing_handler)
        existing_handler.close()

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            filename=str(log_file),
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    if enable_console:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)

    if not logger.handlers:
        logger.addHandler(logging.NullHandler())

    return logger


def get_logger(module_tag: str) -> logging.Logger:
    """获取统一命名空间下的模块分类日志器。"""
    return logging.getLogger(f"{_LOGGER_ROOT_NAME}.{module_tag}")
