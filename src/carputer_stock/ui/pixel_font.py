"""双风格字体管理与像素/终端统一基础绘制原语（遵循附录 B.4）。

职责：
1. 集中加载并缓存两套视觉风格字体：
   - terminal（像素终端风）：系统预装 JetBrainsMono + Montserrat-Bold + AlibabaPuHuiTi；
   - pixel（纯正点阵像素风）：开源 Fusion Pixel 12px/10px（SIL OFL 1.1）配合 1-bit 无抗锯齿光栅化；
2. 提供有界文本光栅掩码缓存（512 项）、ASCII/中文字体选择、字体缺失安全回退与 1px 点阵虚线/胶囊原语。
边界：纯视觉资源与绘制原语模块，不持有业务状态，不执行网络请求。
"""

from functools import lru_cache
from pathlib import Path

from carputer_stock.domain.models import UiStyle


_PROJECT_ROOT = Path(__file__).resolve().parents[3]

_CJK_FONT_CANDIDATES = (
    "/usr/share/APPLaunch/share/font/AlibabaPuHuiTi-3-55-Regular.ttf",
    "/usr/share/APPLaunch/share/font/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
)

_MONO_BOLD_CANDIDATES = (
    "/usr/share/APPLaunch/share/font/JetBrainsMono-Bold.ttf",
    "/usr/share/APPLaunch/share/font/Montserrat-Bold.ttf",
    "/usr/share/APPLaunch/share/font/DejaVuSansMono-Bold.ttf",
    "/usr/share/APPLaunch/share/font/DejaVuSansMono.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
)

_MONO_REG_CANDIDATES = (
    "/usr/share/APPLaunch/share/font/JetBrainsMono-Regular.ttf",
    "/usr/share/APPLaunch/share/font/DejaVuSansMono.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "/usr/share/APPLaunch/share/font/JetBrainsMono-Bold.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
)

_HERO_PRICE_CANDIDATES = (
    "/usr/share/APPLaunch/share/font/Montserrat-Bold.ttf",
    "/usr/share/APPLaunch/share/font/JetBrainsMono-Bold.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
)

_PIXEL_12_NAMES = (
    "fusion-pixel-12px-monospaced-zh_hans.otf",
    "fusion-pixel-12px-monospaced-zh_hans.ttf",
)

_PIXEL_10_NAMES = (
    "fusion-pixel-10px-monospaced-zh_hans.otf",
    "fusion-pixel-10px-monospaced-zh_hans.ttf",
)


def _find_first_existing(candidates: tuple[str, ...], override_path: str = "") -> str | None:
    """查找首个存在的字体文件路径。"""
    clean_override = override_path.strip()
    if clean_override and Path(clean_override).exists():
        return clean_override

    for candidate in candidates:
        if Path(candidate).exists():
            return candidate

    return None


def _find_pixel_font(filenames: tuple[str, ...], pixel_font_dir: str = "") -> str | None:
    """按配置目录 > 项目 assets/fonts > 设备部署路径优先级查找点阵像素字体文件。"""
    search_dirs: list[Path] = []
    if pixel_font_dir.strip():
        search_dirs.append(Path(pixel_font_dir.strip()))

    search_dirs.extend(
        (
            _PROJECT_ROOT / "assets" / "fonts",
            Path.cwd() / "assets" / "fonts",
            Path("/home/pi/carputerStock/assets/fonts"),
            Path("/usr/share/APPLaunch/share/font"),
        )
    )

    for directory in search_dirs:
        for name in filenames:
            candidate = directory / name
            if candidate.exists():
                return str(candidate)

    return None


def _make_font(path: str | None, size: int) -> object:
    """使用 BASIC 引擎加载轻量 TrueType/OpenType 字体，缺失时回退 Pillow 默认位图字体。"""
    from PIL import ImageFont

    basic_layout = getattr(getattr(ImageFont, "Layout", None), "BASIC", None)
    if path is not None:
        try:
            if basic_layout is not None:
                return ImageFont.truetype(path, size, layout_engine=basic_layout)
            return ImageFont.truetype(path, size)
        except (OSError, TypeError):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                pass

    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


@lru_cache(maxsize=8)
def load_font_set(
    font_path: str = "",
    ui_style: str = UiStyle.TERMINAL.value,
    pixel_font_dir: str = "",
) -> dict[str, object]:
    """按当前视觉风格加载并缓存全套字号对象，避免逐帧重复解析字体文件。"""
    cjk_file = _find_first_existing(_CJK_FONT_CANDIDATES, font_path)
    mono_bold = _find_first_existing(_MONO_BOLD_CANDIDATES) or cjk_file
    mono_reg = _find_first_existing(_MONO_REG_CANDIDATES) or mono_bold
    hero_file = _find_first_existing(_HERO_PRICE_CANDIDATES) or mono_bold

    if ui_style == UiStyle.PIXEL.value:
        px12 = _find_pixel_font(_PIXEL_12_NAMES, pixel_font_dir)
        px10 = _find_pixel_font(_PIXEL_10_NAMES, pixel_font_dir) or px12
        fallback_12 = px12 or cjk_file
        fallback_10 = px10 or fallback_12
        return {
            "cjk_lg": _make_font(fallback_12, 12),
            "cjk_md": _make_font(fallback_12, 12),
            "cjk_sm": _make_font(fallback_12, 12),
            "cjk_xs": _make_font(fallback_10, 10),
            "cjk_tiny": _make_font(fallback_10, 10),
            "num_hero": _make_font(fallback_12, 24),
            "num_hero_compact": _make_font(fallback_10, 20),
            "num_lg": _make_font(fallback_12, 12),
            "num_md": _make_font(fallback_12, 12),
            "num_sm": _make_font(fallback_12, 12),
            "num_xs": _make_font(fallback_10, 10),
            "num_tiny": _make_font(fallback_10, 10),
            "has_pixel_font": px12 is not None,
        }

    return {
        "cjk_lg": _make_font(cjk_file, 15),
        "cjk_md": _make_font(cjk_file, 13),
        "cjk_sm": _make_font(cjk_file, 12),
        "cjk_xs": _make_font(cjk_file, 11),
        "cjk_tiny": _make_font(cjk_file, 10),
        "num_hero": _make_font(hero_file, 22),
        "num_hero_compact": _make_font(hero_file, 18),
        "num_lg": _make_font(mono_bold, 15),
        "num_md": _make_font(mono_bold, 13),
        "num_sm": _make_font(mono_bold, 12),
        "num_xs": _make_font(mono_reg, 11),
        "num_tiny": _make_font(mono_reg, 10),
        "has_pixel_font": False,
    }


def select_font_for_text(text: str, mono_font: object, cjk_font: object) -> object:
    """纯 ASCII 与常见符号优先用等宽数字字体，含中文自动切换中文字体防乱码。"""
    if all(ord(ch) < 128 or ch in "°·" for ch in text):
        return mono_font

    return cjk_font


@lru_cache(maxsize=512)
def _measure_text_cached(font: object, text: str) -> int:
    """缓存单行文本渲染宽度（像素）。"""
    if not text:
        return 0

    getbbox = getattr(font, "getbbox", None)
    if callable(getbbox):
        bbox = getbbox(text)
        return max(0, int(bbox[2] - bbox[0]))

    return len(text) * 6


@lru_cache(maxsize=512)
def _rasterize_text_cached(
    font: object,
    text: str,
    mode: str,
) -> tuple[object | None, int, int]:
    """缓存单行文本光栅掩码及偏移（terminal 用 L 抗锯齿，pixel 用 1 锐利点阵）。"""
    if not text:
        return None, 0, 0

    getmask2 = getattr(font, "getmask2", None)
    if not callable(getmask2):
        return None, 0, 0

    from PIL import Image

    try:
        core_mask, offset = getmask2(text, mode=mode)
    except TypeError:
        core_mask, offset = getmask2(text)

    width_px, height_px = core_mask.size
    if width_px <= 0 or height_px <= 0:
        return None, int(offset[0]), int(offset[1])

    raw_bytes = bytes(core_mask)
    if mode == "1":
        # 1-bit 点阵：将非零像素硬二值化为 L 通道 0/255，确保 draw.bitmap 跨 Pillow 版本一致锐利
        binary_l = bytes(255 if byte_val else 0 for byte_val in raw_bytes)
        mask_image = Image.frombytes("L", (width_px, height_px), binary_l)
    else:
        mask_image = Image.frombytes("L", (width_px, height_px), raw_bytes)

    return mask_image, int(offset[0]), int(offset[1])


def measure_width(draw: object, text: str, font: object) -> int:
    """精确测量文本渲染像素宽度（优先走缓存）。"""
    if not text:
        return 0

    if getattr(font, "getbbox", None) is not None:
        return _measure_text_cached(font, text)

    bbox = draw.textbbox((0, 0), text, font=font)  # type: ignore[attr-defined]
    return max(0, int(bbox[2] - bbox[0]))


def draw_text(
    draw: object,
    xy: tuple[int, int],
    text: str,
    fill: tuple[int, int, int],
    font: object,
    is_pixel: bool = False,
) -> None:
    """使用缓存光栅掩码绘制单行文本；pixel 风格走 1-bit 无抗锯齿硬像素光栅。"""
    if not text:
        return

    mode = "1" if is_pixel else "L"
    mask_image, offset_x, offset_y = _rasterize_text_cached(font, text, mode)
    if mask_image is not None:
        draw.bitmap((int(xy[0]) + offset_x, int(xy[1]) + offset_y), mask_image, fill=fill)  # type: ignore[attr-defined]
        return

    draw.text((int(xy[0]), int(xy[1])), text, fill=fill, font=font)  # type: ignore[attr-defined]


def draw_right_aligned(
    draw: object,
    right_x: int,
    top_y: int,
    text: str,
    fill: tuple[int, int, int],
    font: object,
    is_pixel: bool = False,
) -> None:
    """按精确像素宽度右对齐绘制单行文本。"""
    text_w = measure_width(draw, text, font)
    draw_text(draw, (max(0, right_x - text_w), top_y), text, fill=fill, font=font, is_pixel=is_pixel)


def measure_ink_size(
    draw: object,
    text: str,
    font: object,
    is_pixel: bool = False,
) -> tuple[int, int]:
    """测量单行文本实际着色像素的紧凑宽高（剔除字体右侧留白与透明边）。"""
    if not text:
        return 0, 0

    mode = "1" if is_pixel else "L"
    mask_image, _, _ = _rasterize_text_cached(font, text, mode)
    if mask_image is not None:
        ink_bbox = mask_image.getbbox()
        if ink_bbox is not None:
            return int(ink_bbox[2] - ink_bbox[0]), int(ink_bbox[3] - ink_bbox[1])
        return 0, 0

    text_w = measure_width(draw, text, font)
    getbbox = getattr(font, "getbbox", None)
    if callable(getbbox):
        bbox = getbbox(text)
        return text_w, max(1, int(bbox[3] - bbox[1]))
    return text_w, 10


def draw_centered_text(
    draw: object,
    box: tuple[int, int, int, int],
    text: str,
    fill: tuple[int, int, int],
    font: object,
    is_pixel: bool = False,
) -> None:
    """在指定闭区间矩形盒内按实际墨迹包围盒精确水平与垂直居中绘制单行文本。"""
    if not text:
        return

    x0, y0, x1, y1 = box
    box_w = x1 - x0 + 1
    box_h = y1 - y0 + 1
    mode = "1" if is_pixel else "L"
    mask_image, _, _ = _rasterize_text_cached(font, text, mode)
    if mask_image is not None:
        ink_bbox = mask_image.getbbox()
        if ink_bbox is None:
            return
        ink_x0, ink_y0, ink_x1, ink_y1 = ink_bbox
        ink_w = ink_x1 - ink_x0
        ink_h = ink_y1 - ink_y0
        target_x = x0 + (box_w - ink_w) // 2
        target_y = y0 + (box_h - ink_h) // 2
        draw.bitmap((target_x - ink_x0, target_y - ink_y0), mask_image, fill=fill)  # type: ignore[attr-defined]
        return

    text_w = measure_width(draw, text, font)
    getbbox = getattr(font, "getbbox", None)
    if callable(getbbox):
        bbox = getbbox(text)
        text_h = max(1, int(bbox[3] - bbox[1]))
        left_offset = int(bbox[0])
        top_offset = int(bbox[1])
    else:
        text_h = 10
        left_offset = 0
        top_offset = 0

    pos_x = x0 + (box_w - text_w) // 2 - left_offset
    pos_y = y0 + (box_h - text_h) // 2 - top_offset
    draw_text(draw, (pos_x, pos_y), text, fill=fill, font=font, is_pixel=is_pixel)


def draw_pill(
    draw: object,
    box: tuple[int, int, int, int],
    fill: tuple[int, int, int] | None = None,
    outline: tuple[int, int, int] | None = None,
    is_pixel: bool = False,
    radius: int = 3,
) -> None:
    """绘制标签胶囊或选中背景块：pixel 风格采用纯直角硬像素边框，terminal 风格采用微圆角。"""
    if is_pixel or radius <= 0:
        draw.rectangle(box, fill=fill, outline=outline)  # type: ignore[attr-defined]
        return

    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline)  # type: ignore[attr-defined]


def draw_dotted_hline(
    draw: object,
    x0: int,
    x1: int,
    y: int,
    fill: tuple[int, int, int],
    step: int = 4,
) -> None:
    """绘制 1px 高度的像素点阵横向虚线（每步 2px 实点，低 PPI 屏零发虚）。"""
    safe_step = max(2, step)
    for px in range(int(x0), int(x1) + 1, safe_step):
        draw.point((px, y), fill=fill)  # type: ignore[attr-defined]
        if px + 1 <= x1:
            draw.point((px + 1, y), fill=fill)  # type: ignore[attr-defined]


def draw_dotted_vline(
    draw: object,
    x: int,
    y0: int,
    y1: int,
    fill: tuple[int, int, int],
    step: int = 4,
) -> None:
    """绘制 1px 宽度的像素点阵纵向虚线。"""
    safe_step = max(2, step)
    for py in range(int(y0), int(y1) + 1, safe_step):
        draw.point((x, py), fill=fill)  # type: ignore[attr-defined]
        if py + 1 <= y1:
            draw.point((x, py + 1), fill=fill)  # type: ignore[attr-defined]
