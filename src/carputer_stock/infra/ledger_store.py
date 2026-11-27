"""版本化 JSON 账本原子持久化存储。

职责：
1. 采用临时文件 + fsync + os.replace 实现防断电截断的原子写盘；
2. 每次写入前保留滚动备份（最多 max_backups 份）；
3. 启动加载主文件损坏时，自动按时间倒序回滚至最近一份校验通过的备份。
边界：只负责账本序列化读写与备份轮转，不执行持仓财务计算。
"""

from datetime import datetime, timezone
from pathlib import Path
import json
import os

from carputer_stock.domain.models import PortfolioLedger
from carputer_stock.infra.observability import MetricsRegistry, get_logger


_LOGGER = get_logger("infra.ledger_store")


class LedgerStore:
    """本地持仓账本的原子文件存储适配器。

    线程安全：调用方（PortfolioService）须持锁串行化读写操作。
    """

    def __init__(
        self,
        ledger_path: Path,
        backup_dir: Path,
        max_backups: int = 5,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self._ledger_path = ledger_path
        self._backup_dir = backup_dir
        self._max_backups = max(1, max_backups)
        self._metrics = metrics

    @property
    def ledger_path(self) -> Path:
        """主账本文件路径。"""
        return self._ledger_path

    def load(self) -> PortfolioLedger:
        """加载本地账本；若不存在返回空账本，若主文件损坏则自动从最新有效备份恢复。

        Returns:
            校验通过的 PortfolioLedger 实例。
        """
        if not self._ledger_path.exists():
            recovered = self._try_recover_from_backups()
            if recovered is not None:
                return recovered

            _LOGGER.info("账本文件不存在，初始化新账本: %s", str(self._ledger_path))
            return PortfolioLedger()

        try:
            return self._read_and_validate(self._ledger_path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            _LOGGER.error("主账本读取失败(%s)，尝试从备份恢复: %s", str(self._ledger_path), str(exc))
            recovered = self._try_recover_from_backups()
            if recovered is not None:
                return recovered

            _LOGGER.warning("无可用备份，回退为空账本")
            return PortfolioLedger()

    def save(self, ledger: PortfolioLedger) -> None:
        """将账本原子写入磁盘并轮转历史备份。

        Args:
            ledger: 待保存的账本对象。

        Raises:
            OSError: 磁盘空间不足或权限错误导致写入失败。
        """
        self._ledger_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(ledger.to_dict(), ensure_ascii=False, indent=2) + "\n"

        if self._ledger_path.exists():
            self._create_backup_copy()

        tmp_path = self._ledger_path.with_suffix(".json.tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())

            os.replace(tmp_path, self._ledger_path)
        except OSError as exc:
            if self._metrics is not None:
                self._metrics.increment("ledger_write_error")
            _LOGGER.error("账本原子写入失败: %s", str(exc))
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise

        if self._metrics is not None:
            self._metrics.increment("ledger_write_ok")

    def export_json_text(self, ledger: PortfolioLedger) -> str:
        """导出带缩进的 UTF-8 JSON 文本，供 Web 下载备份。"""
        return json.dumps(ledger.to_dict(), ensure_ascii=False, indent=2) + "\n"

    def parse_json_text(self, json_text: str) -> PortfolioLedger:
        """校验并解析用户上传的 JSON 备份文本。"""
        raw_data = json.loads(json_text)
        return PortfolioLedger.from_dict(raw_data)

    def _read_and_validate(self, path: Path) -> PortfolioLedger:
        """读取单个账本文件并执行 schema 与字段校验。"""
        raw_text = path.read_text(encoding="utf-8")
        raw_data = json.loads(raw_text)
        return PortfolioLedger.from_dict(raw_data)

    def _create_backup_copy(self) -> None:
        """在覆盖主文件前复制一份时间戳备份，并清理超出上限的旧备份。"""
        try:
            self._backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            backup_path = self._backup_dir / f"ledger_{stamp}.json"
            backup_path.write_bytes(self._ledger_path.read_bytes())
            self._prune_old_backups()
        except OSError as exc:
            _LOGGER.warning("创建账本备份失败（不阻塞主写入）: %s", str(exc))

    def _prune_old_backups(self) -> None:
        """仅保留最近 max_backups 份滚动备份。"""
        backups = sorted(self._backup_dir.glob("ledger_*.json"), reverse=True)
        for stale_file in backups[self._max_backups :]:
            try:
                stale_file.unlink()
            except OSError:
                pass

    def _try_recover_from_backups(self) -> PortfolioLedger | None:
        """按时间倒序尝试从有效备份恢复账本。"""
        if not self._backup_dir.exists():
            return None

        backups = sorted(self._backup_dir.glob("ledger_*.json"), reverse=True)
        for backup_file in backups:
            try:
                recovered = self._read_and_validate(backup_file)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                _LOGGER.warning("跳过损坏备份 %s: %s", str(backup_file.name), str(exc))
                continue

            if self._metrics is not None:
                self._metrics.increment("ledger_backup_recovery")
            _LOGGER.warning("已从备份恢复账本: %s", str(backup_file.name))
            return recovered

        return None
