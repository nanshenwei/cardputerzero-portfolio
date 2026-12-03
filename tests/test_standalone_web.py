"""验证独立 Web 入口可以在没有设备驱动、终端界面或第三方包时加载。"""

from pathlib import Path
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from carputer_stock.__main__ import _resolve_mode
from carputer_stock.config import AppConfig


class TestStandaloneWeb(unittest.TestCase):
    def test_explicit_headless_imports_no_display_modules(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        script = """
import sys
from unittest.mock import patch

for name in ("fcntl", "resource", "termios", "tty", "PIL", "numpy"):
    sys.modules[name] = None
from carputer_stock.__main__ import _create_platform_backend, _resolve_mode
from carputer_stock.config import AppConfig

config = AppConfig()
with patch("pathlib.Path.exists", side_effect=AssertionError("Web probed a device")):
    mode = _resolve_mode("headless", config)
    assert _create_platform_backend(mode, config, "") is None
assert not any(name.startswith(("carputer_stock.ui.", "carputer_stock.platform.")) for name in sys.modules)
"""
        subprocess.run([sys.executable, "-S", "-c", script], env=env, check=True)

    def test_auto_uses_available_display_or_starts_web(self):
        config = AppConfig()
        for platform, framebuffer, terminal, expected in (
            ("win32", False, True, "headless"),
            ("linux", False, False, "headless"),
            ("linux", False, True, "tui"),
            ("darwin", False, True, "tui"),
            ("linux", True, False, "fb"),
        ):
            with self.subTest(platform=platform, framebuffer=framebuffer, terminal=terminal):
                with (
                    patch("sys.platform", platform),
                    patch("pathlib.Path.exists", return_value=framebuffer),
                    patch("sys.stdin.isatty", return_value=terminal),
                    patch("sys.stdout.isatty", return_value=terminal),
                ):
                    self.assertEqual(_resolve_mode("auto", config), expected)
