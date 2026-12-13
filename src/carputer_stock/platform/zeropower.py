"""CardputerZero ZeroPower（zeropowerd）系统息屏接管与恢复适配器。

职责：在 CardputerZero 实机前台（--mode fb）启用应用内屏幕省电或定时开关屏时，
通过原子更新 ~/.config/zeropower/power.conf 中的 screen_timeout 临时让出全局息屏控制，
并在前台退出或异常崩溃后自动恢复用户原始配置；zeropowerd 会通过 stat() 热加载该文件。
边界：仅依赖 Python 标准库，不修改 ZeroPower 其他配置项，不触发服务重启或信号；
在未安装 ZeroPower 或非 Linux/headless 环境下保持安全无操作。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Callable

from carputer_stock.infra.observability import get_logger

_LOGGER = get_logger("platform.zeropower")
_SCREEN_TIMEOUT_LINE_RE = re.compile(r"^([ \t]*screen_timeout[ \t]*=[ \t]*)(\d+)([ \t]*(?:#.*)?)$")
_BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")


def resolve_zeropower_config_path(
    env: Mapping[str, str] | None = None,
    home_dir: Path | None = None,
) -> Path:
    """按 zeropowerd 约定解析 power.conf 路径（优先 $XDG_CONFIG_HOME，否则 ~/.config）。"""
    active_env = os.environ if env is None else env
    xdg_config_home = str(active_env.get("XDG_CONFIG_HOME", "")).strip()
    if xdg_config_home:
        config_root = Path(xdg_config_home)
    else:
        resolved_home = Path.home() if home_dir is None else home_dir
        config_root = resolved_home / ".config"

    return config_root / "zeropower" / "power.conf"


def read_screen_timeout(config_text: str) -> int | None:
    """从 ZeroPower power.conf 文本中解析 screen_timeout 数值（秒），未命中返回 None。"""
    for line in config_text.splitlines():
        matched = _SCREEN_TIMEOUT_LINE_RE.match(line)
        if matched is not None:
            return int(matched.group(2))

    return None


def replace_screen_timeout(config_text: str, new_timeout: int) -> str | None:
    """无损替换 power.conf 中的 screen_timeout 值，保留注释、其他键与原有换行风格。"""
    if new_timeout < 0:
        raise ValueError("screen_timeout 不能为负数")

    lines = config_text.splitlines(keepends=True)
    replaced = False
    output_lines: list[str] = []

    for raw_line in lines:
        line_ending = ""
        if raw_line.endswith("\r\n"):
            body = raw_line[:-2]
            line_ending = "\r\n"
        elif raw_line.endswith("\n"):
            body = raw_line[:-1]
            line_ending = "\n"
        else:
            body = raw_line

        if not replaced:
            matched = _SCREEN_TIMEOUT_LINE_RE.match(body)
            if matched is not None:
                body = f"{matched.group(1)}{int(new_timeout)}{matched.group(3)}"
                replaced = True

        output_lines.append(body + line_ending)

    if not replaced:
        return None

    return "".join(output_lines)


def _read_linux_boot_id() -> str | None:
    """读取 Linux 当前启动会话标识，用于识别断电重启后的陈旧接管租约。"""
    if not sys.platform.startswith("linux"):
        return None

    try:
        text = _BOOT_ID_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return None

    return text or None


def _default_is_pid_alive(pid: int) -> bool:
    """判断持租前台进程是否仍存活（Linux 额外核验僵尸态与命令行防 PID 复用误判）。"""
    if pid <= 0:
        return False

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False

    if not sys.platform.startswith("linux"):
        return True

    stat_path = Path(f"/proc/{pid}/stat")
    try:
        stat_text = stat_path.read_text(encoding="utf-8")
    except OSError:
        return False

    close_paren = stat_text.rfind(")")
    if close_paren >= 0:
        after_comm = stat_text[close_paren + 1 :].lstrip()
        if after_comm.startswith("Z"):
            return False

    cmdline_path = Path(f"/proc/{pid}/cmdline")
    try:
        cmdline_raw = cmdline_path.read_bytes()
    except OSError:
        return False

    if cmdline_raw:
        cmdline_text = cmdline_raw.replace(b"\x00", b" ").decode("utf-8", errors="ignore")
        if "carputer_stock" not in cmdline_text:
            return False

    return True


def _atomic_write_text(target_path: Path, content: str, preserve_mode: bool = False) -> None:
    """原子写入文本文件（同目录临时文件 + fsync + replace），确保 zeropowerd stat() 稳定感知。"""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    preserved_mode: int | None = None
    if preserve_mode and target_path.exists():
        try:
            preserved_mode = stat.S_IMODE(target_path.stat().st_mode)
        except OSError:
            preserved_mode = None

    tmp_path = target_path.with_name(f".{target_path.name}.carputer_tmp.{os.getpid()}")
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())

        if preserved_mode is not None:
            os.chmod(tmp_path, preserved_mode)

        os.replace(tmp_path, target_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


class ZeroPowerScreenGuard:
    """管理 ZeroPower screen_timeout 的前台接管租约与异常退出兜底恢复。

    设计不变量：
    1. 修改 power.conf 之前必须先持久化租约文件（记录原 screen_timeout、owner_pid 与 boot_id）；
    2. 仅当 power.conf 当前仍为 0 时才写回原值，避免覆盖用户在运行期间手动新设的超时值；
    3. 后台守护进程可通过 recover_stale_lease() 定期巡检，前台崩溃或断电重启后自动恢复。
    """

    def __init__(
        self,
        lease_path: Path,
        power_conf_path: Path | None = None,
        owner_pid: int | None = None,
        boot_id_provider: Callable[[], str | None] | None = None,
        pid_alive_checker: Callable[[int], bool] | None = None,
    ) -> None:
        self._lease_path = lease_path
        self._power_conf_path = (
            resolve_zeropower_config_path() if power_conf_path is None else power_conf_path
        )
        self._owner_pid = os.getpid() if owner_pid is None else int(owner_pid)
        self._boot_id_provider = _read_linux_boot_id if boot_id_provider is None else boot_id_provider
        self._is_pid_alive = _default_is_pid_alive if pid_alive_checker is None else pid_alive_checker
        self._holding = False
        self._last_desired: bool | None = None

    @property
    def is_holding(self) -> bool:
        """返回当前进程是否正持有 ZeroPower 息屏接管租约。"""
        return self._holding

    def sync_takeover(self, should_takeover: bool) -> bool:
        """按当前运行策略同步接管状态，状态稳定时零磁盘 I/O。"""
        if should_takeover:
            if self._holding:
                return True
            if self._last_desired is True:
                return False

            self._last_desired = True
            return self.acquire()

        self._last_desired = False
        if self._holding or self._lease_path.exists():
            self.release()
        return False

    def acquire(self) -> bool:
        """尝试接管 ZeroPower screen_timeout（备份原值后原子设为 0）。"""
        if not self._power_conf_path.exists():
            return False

        existing_lease = self._read_lease()
        original_timeout: int | None = None

        if existing_lease is not None:
            lease_pid = int(existing_lease.get("owner_pid", 0))
            lease_original = int(existing_lease.get("original_screen_timeout", 0))
            if lease_pid == self._owner_pid and lease_original > 0:
                if self._ensure_zero_timeout():
                    self._holding = True
                    return True
                return False

            if self._is_lease_stale(existing_lease):
                if lease_original > 0:
                    original_timeout = lease_original
            else:
                return False

        if original_timeout is None:
            try:
                config_text = self._power_conf_path.read_text(encoding="utf-8")
            except OSError as exc:
                _LOGGER.warning("读取 ZeroPower 配置失败(%s): %s", str(self._power_conf_path), str(exc))
                return False

            current_timeout = read_screen_timeout(config_text)
            if current_timeout is None or current_timeout <= 0:
                return False

            original_timeout = current_timeout

        lease_payload = {
            "owner_pid": self._owner_pid,
            "boot_id": self._boot_id_provider(),
            "original_screen_timeout": original_timeout,
            "power_conf_path": str(self._power_conf_path),
            "taken_over_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        try:
            _atomic_write_text(
                self._lease_path,
                json.dumps(lease_payload, ensure_ascii=False, indent=2) + "\n",
                preserve_mode=False,
            )
        except OSError as exc:
            _LOGGER.warning("写入 ZeroPower 接管租约失败(%s): %s", str(self._lease_path), str(exc))
            return False

        if not self._ensure_zero_timeout():
            self._unlink_lease()
            return False

        self._holding = True
        _LOGGER.info(
            "已接管 ZeroPower 自动息屏（%s: screen_timeout %ds -> 0s）",
            str(self._power_conf_path),
            original_timeout,
        )
        return True

    def release(self) -> bool:
        """主动释放当前前台进程的接管租约，并恢复 ZeroPower 原 screen_timeout。"""
        self._holding = False
        self._last_desired = None

        lease = self._read_lease()
        if lease is None:
            return False

        if int(lease.get("owner_pid", 0)) != self._owner_pid:
            return False

        restored = self._restore_from_lease(lease, reason="前台退出")
        self._unlink_lease()
        return restored

    def recover_stale_lease(self) -> bool:
        """检查并恢复因前台异常崩溃或断电重启遗留的陈旧接管租约。"""
        if not self._lease_path.exists():
            return False

        lease = self._read_lease()
        if lease is None:
            self._unlink_lease()
            return False

        if not self._is_lease_stale(lease):
            return False

        restored = self._restore_from_lease(lease, reason="检测到陈旧接管租约")
        self._unlink_lease()
        return restored

    def _ensure_zero_timeout(self) -> bool:
        """确保 power.conf 中的 screen_timeout 为 0（若已是 0 则不重复写盘）。"""
        try:
            config_text = self._power_conf_path.read_text(encoding="utf-8")
        except OSError as exc:
            _LOGGER.warning("读取 ZeroPower 配置失败(%s): %s", str(self._power_conf_path), str(exc))
            return False

        current_timeout = read_screen_timeout(config_text)
        if current_timeout is None:
            return False

        if current_timeout == 0:
            return True

        updated_text = replace_screen_timeout(config_text, 0)
        if updated_text is None:
            return False

        try:
            _atomic_write_text(self._power_conf_path, updated_text, preserve_mode=True)
        except OSError as exc:
            _LOGGER.warning("更新 ZeroPower 配置失败(%s): %s", str(self._power_conf_path), str(exc))
            return False

        return True

    def _restore_from_lease(self, lease: dict[str, object], reason: str) -> bool:
        """按租约恢复原 screen_timeout；若用户运行期间手动设了新非零值则予以保留。"""
        original_timeout = int(lease.get("original_screen_timeout", 0))
        if original_timeout <= 0 or not self._power_conf_path.exists():
            return False

        try:
            config_text = self._power_conf_path.read_text(encoding="utf-8")
        except OSError as exc:
            _LOGGER.warning("读取 ZeroPower 配置失败(%s): %s", str(self._power_conf_path), str(exc))
            return False

        current_timeout = read_screen_timeout(config_text)
        if current_timeout is None:
            return False

        if current_timeout != 0:
            _LOGGER.info(
                "%s：检测到 ZeroPower screen_timeout 已被手动改为 %ds，保留当前值",
                reason,
                current_timeout,
            )
            return False

        updated_text = replace_screen_timeout(config_text, original_timeout)
        if updated_text is None:
            return False

        try:
            _atomic_write_text(self._power_conf_path, updated_text, preserve_mode=True)
        except OSError as exc:
            _LOGGER.warning("恢复 ZeroPower 配置失败(%s): %s", str(self._power_conf_path), str(exc))
            return False

        _LOGGER.info(
            "%s：已恢复 ZeroPower 自动息屏（%s: screen_timeout 0s -> %ds）",
            reason,
            str(self._power_conf_path),
            original_timeout,
        )
        return True

    def _read_lease(self) -> dict[str, object] | None:
        """读取并校验租约 JSON，损坏或缺失时返回 None。"""
        if not self._lease_path.exists():
            return None

        try:
            raw = json.loads(self._lease_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

        if not isinstance(raw, dict):
            return None

        try:
            owner_pid = int(raw.get("owner_pid", 0))
            original_timeout = int(raw.get("original_screen_timeout", 0))
        except (TypeError, ValueError):
            return None

        if owner_pid <= 0 or original_timeout <= 0:
            return None

        return raw

    def _is_lease_stale(self, lease: dict[str, object]) -> bool:
        """判断租约所属进程是否因重启或崩溃已失效。"""
        lease_boot_id = lease.get("boot_id")
        current_boot_id = self._boot_id_provider()
        if (
            isinstance(lease_boot_id, str)
            and lease_boot_id
            and current_boot_id
            and lease_boot_id != current_boot_id
        ):
            return True

        owner_pid = int(lease.get("owner_pid", 0))
        return not self._is_pid_alive(owner_pid)

    def _unlink_lease(self) -> None:
        """安全删除租约文件，忽略已不存在的竞态。"""
        try:
            self._lease_path.unlink(missing_ok=True)
        except OSError:
            pass
