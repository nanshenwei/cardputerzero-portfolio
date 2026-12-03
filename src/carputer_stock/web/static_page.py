"""局域网宽屏交易终端静态页面加载桥接（零前端构建依赖、零外网 CDN）。

职责：从同级 assets/ 目录读取模块化前端入口 index.html 并对外提供 get_index_html() 与兼容常量 INDEX_HTML。
边界：仅负责本地只读静态模板加载；CSS 与 JS 资源经 WebApiRouter 的白名单 /assets/* 路由提供。
"""

from pathlib import Path


_ASSETS_DIR = Path(__file__).resolve().parent / "assets"
_INDEX_PATH = _ASSETS_DIR / "index.html"


def get_index_html() -> str:
    """读取并返回局域网宽屏终端入口 index.html 文本。"""
    return _INDEX_PATH.read_text(encoding="utf-8")


INDEX_HTML: str = get_index_html()
