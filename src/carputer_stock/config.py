"""应用运行配置与唯一权威默认值定义。

职责：集中维护轮询周期、网络超时、存储路径、Web 服务绑定、安全 PIN 与 OCR 配置。
边界：只负责配置结构与文件加载/校验，不持有业务状态，不直接操作 UI 或行情连接。
"""

from dataclasses import dataclass
from pathlib import Path
import json
import os
import tempfile
from urllib.parse import urlsplit


DEFAULT_WEB_HOST = "0.0.0.0"
DEFAULT_WEB_PORT = 8080
DEFAULT_TRADING_POLL_SECONDS = 4.0
DEFAULT_IDLE_POLL_SECONDS = 60.0
DEFAULT_HTTP_TIMEOUT_SECONDS = 4.0
DEFAULT_MAX_BACKOFF_SECONDS = 60.0
DEFAULT_STALE_WARN_SECONDS = 20.0
DEFAULT_MAX_BACKUPS = 5
DEFAULT_LOG_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT = 3
DEFAULT_DISPLAY_WIDTH = 320
DEFAULT_DISPLAY_HEIGHT = 170
DEFAULT_FRAMEBUFFER_PATH = "/dev/fb0"
DEFAULT_UI_FPS = 5.0


def ocr_service_origin(endpoint: str) -> tuple[str, str, int] | None:
    """返回决定 OCR 密钥归属的协议、主机和有效端口；空值和无效地址不拥有密钥。"""
    try:
        parsed = urlsplit(endpoint)
        if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username is not None:
            return None
        port = parsed.port
        if port is None:
            port = 443 if parsed.scheme == "https" else 80
        return parsed.scheme, parsed.hostname, port
    except ValueError:
        return None


@dataclass(frozen=True)
class OcrConfig:
    """外部多模态视觉 OCR 接口配置（支持 OpenAI 兼容协议或局域网 Mac 桥接服务）。"""

    endpoint_url: str = ""
    api_key: str = ""
    model: str = "gpt-4o-mini"
    timeout_seconds: float = 25.0
    local_preset_endpoint: str = ""

    @property
    def is_configured(self) -> bool:
        """判断 OCR 端点是否已配置。"""
        return bool(self.endpoint_url.strip())

    def masked_api_key(self) -> str:
        """返回脱敏后的 API Key 展示文本，避免前端回显明文密钥。"""
        return "****" if self.api_key.strip() else ""

    def to_public_dict(self) -> dict[str, object]:
        """导出不含明文密钥的展示字典，供 Web 设置页回显。"""
        return {
            "endpoint_url": self.endpoint_url,
            "model": self.model,
            "timeout_seconds": self.timeout_seconds,
            "local_preset_endpoint": self.local_preset_endpoint,
            "has_api_key": bool(self.api_key.strip()),
            "api_key_masked": self.masked_api_key(),
            "is_configured": self.is_configured,
        }


@dataclass(frozen=True)
class AppConfig:
    """应用全局只读运行配置。"""

    data_dir: Path = Path("data")
    log_dir: Path = Path("logs")
    web_host: str = DEFAULT_WEB_HOST
    web_port: int = DEFAULT_WEB_PORT
    write_pin: str = ""
    trading_poll_seconds: float = DEFAULT_TRADING_POLL_SECONDS
    idle_poll_seconds: float = DEFAULT_IDLE_POLL_SECONDS
    http_timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS
    max_backoff_seconds: float = DEFAULT_MAX_BACKOFF_SECONDS
    stale_warn_seconds: float = DEFAULT_STALE_WARN_SECONDS
    max_backups: int = DEFAULT_MAX_BACKUPS
    log_level: str = "INFO"
    log_max_bytes: int = DEFAULT_LOG_MAX_BYTES
    log_backup_count: int = DEFAULT_LOG_BACKUP_COUNT
    display_width: int = DEFAULT_DISPLAY_WIDTH
    display_height: int = DEFAULT_DISPLAY_HEIGHT
    framebuffer_path: str = DEFAULT_FRAMEBUFFER_PATH
    font_path: str = ""
    pixel_font_dir: str = ""
    ui_style: str = "terminal"
    ui_fps: float = DEFAULT_UI_FPS
    color_scheme: str = "cn"
    ocr: OcrConfig = OcrConfig()

    @property
    def ledger_path(self) -> Path:
        """旧版主账本 JSON 文件路径（用于首次启动自动无感迁移）。"""
        return self.data_dir / "ledger.json"

    @property
    def db_path(self) -> Path:
        """主账本 SQLite 单文件数据库路径。"""
        return self.data_dir / "ledger.db"

    @property
    def market_cache_db_path(self) -> Path:
        """独立历史行情缓存 SQLite 数据库路径（与个人账本物理隔离）。"""
        return self.data_dir / "market_cache.db"

    @property
    def backup_dir(self) -> Path:
        """账本滚动备份目录路径。"""
        return self.data_dir / "backups"

    @property
    def log_file_path(self) -> Path:
        """主滚动日志文件路径。"""
        return self.log_dir / "carputer_stock.log"


def _read_positive_float(raw_value: object, default_value: float, min_value: float) -> float:
    """解析并校验正浮点数配置项，非法值回退默认值。"""
    if isinstance(raw_value, (int, float)):
        parsed = float(raw_value)
        if parsed >= min_value:
            return parsed

    return default_value


def _read_int_in_range(raw_value: object, default_value: int, min_value: int, max_value: int) -> int:
    """解析并校验整数范围配置项，非法值回退默认值。"""
    if isinstance(raw_value, int) and not isinstance(raw_value, bool):
        if min_value <= raw_value <= max_value:
            return raw_value

    return default_value


def load_app_config(config_path: Path | None = None) -> AppConfig:
    """从可选本地 JSON 文件加载配置，缺失字段统一使用权威默认值。

    Args:
        config_path: 本地配置文件路径（如 config/local.json）；不存在或为 None 时返回默认配置。

    Returns:
        校验后的不可变 AppConfig 实例。
    """
    if config_path is None:
        return AppConfig()

    if not config_path.exists():
        return AppConfig()

    try:
        raw_text = config_path.read_text(encoding="utf-8")
        raw_data = json.loads(raw_text)
    except (OSError, json.JSONDecodeError):
        return AppConfig()

    if not isinstance(raw_data, dict):
        return AppConfig()

    ocr_raw = raw_data.get("ocr")
    ocr_dict = ocr_raw if isinstance(ocr_raw, dict) else {}
    ocr_config = OcrConfig(
        endpoint_url=str(ocr_dict.get("endpoint_url", "")).strip(),
        api_key=str(ocr_dict.get("api_key", "")).strip(),
        model=str(ocr_dict.get("model", "gpt-4o-mini")).strip() or "gpt-4o-mini",
        timeout_seconds=_read_positive_float(ocr_dict.get("timeout_seconds"), 25.0, 2.0),
        local_preset_endpoint=str(ocr_dict.get("local_preset_endpoint", "")).strip(),
    )

    color_scheme = str(raw_data.get("color_scheme", "cn")).strip().lower()
    if color_scheme not in ("cn", "us"):
        color_scheme = "cn"

    ui_style = str(raw_data.get("ui_style", "terminal")).strip().lower()
    if ui_style not in ("terminal", "pixel"):
        ui_style = "terminal"

    log_level = str(raw_data.get("log_level", "INFO")).strip().upper()
    if log_level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        log_level = "INFO"

    return AppConfig(
        data_dir=Path(str(raw_data.get("data_dir", "data"))),
        log_dir=Path(str(raw_data.get("log_dir", "logs"))),
        web_host=str(raw_data.get("web_host", DEFAULT_WEB_HOST)).strip() or DEFAULT_WEB_HOST,
        web_port=_read_int_in_range(raw_data.get("web_port"), DEFAULT_WEB_PORT, 1, 65535),
        write_pin=str(raw_data.get("write_pin", "")).strip(),
        trading_poll_seconds=_read_positive_float(
            raw_data.get("trading_poll_seconds"),
            DEFAULT_TRADING_POLL_SECONDS,
            1.0,
        ),
        idle_poll_seconds=_read_positive_float(
            raw_data.get("idle_poll_seconds"),
            DEFAULT_IDLE_POLL_SECONDS,
            5.0,
        ),
        http_timeout_seconds=_read_positive_float(
            raw_data.get("http_timeout_seconds"),
            DEFAULT_HTTP_TIMEOUT_SECONDS,
            1.0,
        ),
        max_backoff_seconds=_read_positive_float(
            raw_data.get("max_backoff_seconds"),
            DEFAULT_MAX_BACKOFF_SECONDS,
            5.0,
        ),
        stale_warn_seconds=_read_positive_float(
            raw_data.get("stale_warn_seconds"),
            DEFAULT_STALE_WARN_SECONDS,
            5.0,
        ),
        max_backups=_read_int_in_range(raw_data.get("max_backups"), DEFAULT_MAX_BACKUPS, 1, 50),
        log_level=log_level,
        display_width=_read_int_in_range(
            raw_data.get("display_width"),
            DEFAULT_DISPLAY_WIDTH,
            128,
            1920,
        ),
        display_height=_read_int_in_range(
            raw_data.get("display_height"),
            DEFAULT_DISPLAY_HEIGHT,
            64,
            1080,
        ),
        framebuffer_path=str(raw_data.get("framebuffer_path", DEFAULT_FRAMEBUFFER_PATH)).strip()
        or DEFAULT_FRAMEBUFFER_PATH,
        font_path=str(raw_data.get("font_path", "")).strip(),
        pixel_font_dir=str(raw_data.get("pixel_font_dir", "")).strip(),
        ui_style=ui_style,
        ui_fps=_read_positive_float(raw_data.get("ui_fps"), DEFAULT_UI_FPS, 1.0),
        color_scheme=color_scheme,
        ocr=ocr_config,
    )


def save_ocr_config(config_path: Path, ocr_config: OcrConfig) -> None:
    """将 OCR 视觉接口配置原子写入本地 config/local.json（不污染 ledger.json 备份）。

    Args:
        config_path: 本地配置文件路径（如 config/local.json）。
        ocr_config: 校验后的新 OcrConfig 对象。
    """
    existing: dict[str, object] = {}
    if config_path.exists():
        try:
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                existing = raw
        except (OSError, json.JSONDecodeError):
            existing = {}

    existing["ocr"] = {
        "endpoint_url": ocr_config.endpoint_url.strip(),
        "api_key": ocr_config.api_key.strip(),
        "model": ocr_config.model.strip() or "google/gemini-2.5-flash",
        "timeout_seconds": float(ocr_config.timeout_seconds),
        "local_preset_endpoint": ocr_config.local_preset_endpoint,
    }

    config_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(existing, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=config_path.name + ".", suffix=".tmp", dir=config_path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, config_path)
    finally:
        tmp_path.unlink(missing_ok=True)
