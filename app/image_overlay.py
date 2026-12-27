"""Pillow-based text overlay renderer for patch background images.

Renders the overlay text (book title + patch name) onto a background image
and saves it as PNG. The resulting image is used as-is for video generation
(no drawtext in FFmpeg).

Config is a per-book dict (book.overlay_config, JSON) controlling position,
alignment, font, text color, background box, and shadow.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import time
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config import settings
from app.models import Book, Patch

logger = logging.getLogger(__name__)

# Mọi kích thước overlay (font, margin, padding, stroke, logo...) được lưu theo
# khung tham chiếu cạnh ngắn 1080px (1920x1080 hoặc 1080p dọc), giống lớp chữ
# video trong render_video_text_overlays. Khi vẽ lên ảnh/video có độ phân giải
# khác, nhân theo tỷ lệ cạnh ngắn để text/logo giữ nguyên tỷ lệ hiển thị.
REFERENCE_SHORT_SIDE = 1080


def overlay_scale(size: tuple[int, int]) -> float:
    """Tỷ lệ co giãn overlay theo cạnh ngắn của ảnh/khung hình."""
    try:
        width, height = int(size[0]), int(size[1])
    except (TypeError, ValueError, IndexError):
        return 1.0
    short = min(width, height)
    return short / REFERENCE_SHORT_SIDE if short > 0 else 1.0


def _scaled_int(value, scale: float, *, minimum: int | None = 0) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = 0.0
    result = int(round(number * scale))
    if minimum is not None:
        result = max(minimum, result)
    return result


def resolve_media_path(virtual_path: str) -> str:
    """Resolve a virtual relative path (from MediaBrowser) to an actual filesystem path.

    MediaBrowser returns paths like '_Nền/image.png' relative to
    whitelisted roots.  Pillow and other consumers need absolute paths.  This
    function tries each whitelisted root in order and returns the first match.

    If the path is already absolute and exists, it is returned as-is.
    """
    if not virtual_path:
        return virtual_path
    p = Path(virtual_path)
    if p.is_absolute() and p.is_file():
        return str(p)
    # Try whitelisted roots matching the MediaBrowser's root keys
    data_root = Path(settings.data_root)
    app_root = Path(__file__).resolve().parent.parent
    roots_map = {
        "_Nền": data_root / "backgrounds",
        "_Nhạc": data_root / "music",
        "_Giọng": data_root / "voices",
        "_Tải lên": data_root / "uploads",
        "_Hiệu ứng": data_root / "effects",
        "_Logo": data_root / "uploads",  # logos are in uploads
        "_Sách": data_root / "books",
        "assets": app_root / "assets",
        # Legacy fallback names
        "backgrounds": data_root / "backgrounds",
        "uploads": data_root / "uploads",
        "voices": data_root / "voices",
        "effects": data_root / "effects",
        "music": data_root / "music",
    }
    parts = virtual_path.strip("/").split("/", 1)
    root_name = parts[0] if parts else ""
    sub = parts[1] if len(parts) > 1 else ""
    root_dir = roots_map.get(root_name)
    if root_dir:
        target = (root_dir / sub).resolve() if sub else root_dir.resolve()
        if target.is_file():
            return str(target)
    # Fallback: try each root directly
    for root_dir in roots_map.values():
        target = (root_dir / virtual_path).resolve()
        if target.is_file():
            return str(target)
    logger.warning("image_overlay: cannot resolve virtual path %r", virtual_path)
    return virtual_path


# Default config — also used when book.overlay_config is missing/empty.
# Layer 1 mặc định: "Tập {episode}" · Position Top · Alignment Left ·
# font Cambria · style "Vàng nổi bật" (chữ đen trên nền vàng).
DEFAULT_OVERLAY_CONFIG: dict[str, Any] = {
    "text": "Tập {episode}",
    "position": "top",        # top | center | bottom
    "alignment": "left",      # left | center | right
    "font_size": 86,
    "font_path": "",          # empty = use fallback chain (ưu tiên Cambria lúc runtime)
    "text_color": "#111111",
    "text_transform": "none",
    "line_spacing": 8,
    "max_width": 90,          # percentage of image width
    "stroke_width": 0,
    "stroke_color": "#000000",
    "shadow": {
        "enabled": False,
        "color": "#000000",
        "offset": 0,
    },
    "glow": {"blur": 0, "color": "#FF8A3D"},
    "vertical": False,
    "max_height": 72,
    "box": {
        "enabled": True,
        "color": "#FACC15",
        "opacity": 96,        # 0–100
        "padding_x": 38,
        "padding_y": 20,
        "radius": 10,         # rounded corners in px
        "border_width": 0,
        "border_color": "#000000",
        "inner_width": 0,
        "inner_color": "#000000",
        "inner_gap": 0,
        "gradient_stops": [],
    },

    "margin": 40,             # distance from image edge
    "offset_x": 0,            # px nudge applied after anchoring (drag-to-position)
    "offset_y": 0,
    "overlays": [],
    # Ảnh bìa podcast YouTube, vuông 1:1 (xem parse_podcast_cover). Sống ở cấp
    # cao nhất chứ không thuộc layer nào.
    "podcast_cover": {
        "enabled": False,
        "focus_x": 50,        # tâm khung cắt theo chiều ngang, 0-100 (%)
        "focus_y": 50,        # tâm khung cắt theo chiều dọc, 0-100 (%)
        "size": 1280,         # cạnh ảnh vuông xuất ra (px)
    },
}

# Khoá cấu hình chỉ có ở cấp sách, không nhân bản xuống từng text layer.
# "ai_background_style": phong cách ảnh nền AI đã khóa cho cả sách (Phase 2
# thumbnail chống lặp) — xem app/background_gen.STYLES.
_BOOK_LEVEL_KEYS = ("overlays", "podcast_cover", "ai_background_style")

DEFAULT_PODCAST_COVER: dict[str, Any] = DEFAULT_OVERLAY_CONFIG["podcast_cover"]

# Chỗ trống dùng được trong chữ của layer (xem expand_overlay_text).
OVERLAY_PLACEHOLDERS = [
    {"key": "book_title", "label": "Book Title"},
    {"key": "patch_name", "label": "Patch Name"},
    {"key": "patch_index", "label": "Patch Index"},
    {"key": "episode", "label": "Episode"},
    {"key": "chapter", "label": "Chapter Range"},
    {"key": "chapter_start", "label": "Start Chapter"},
    {"key": "chapter_end", "label": "End Chapter"},
]

# YouTube nhận ảnh bìa playlist tối đa 2MB; cạnh nhỏ nhất còn đọc được là 400px.
PODCAST_COVER_MIN_SIZE = 400
PODCAST_COVER_MAX_SIZE = 2048


def get_default_overlay_config() -> dict[str, Any]:
    from copy import deepcopy
    cfg = deepcopy(DEFAULT_OVERLAY_CONFIG)
    # Ưu tiên font Cambria nếu máy có — đúng default "Layer 1 dùng Cambria".
    for candidate in _FONT_PATHS:
        if Path(candidate).name.lower() == "cambria.ttc" and Path(candidate).is_file():
            cfg["font_path"] = str(Path(candidate))
            break
    return cfg


def parse_overlay_config(raw: str | None) -> dict[str, Any]:
    """Parse a book's overlay_config JSON, falling back to defaults on error."""
    if not raw:
        return get_default_overlay_config()
    try:
        cfg = json.loads(raw)
    except (TypeError, ValueError) as exc:
        logger.warning("image_overlay: invalid overlay_config JSON: %s — using defaults", exc)
        return get_default_overlay_config()
    merged = get_default_overlay_config()
    for key, val in cfg.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key].update(val)
        else:
            merged[key] = val
    if not merged.get("overlays"):
        merged["overlays"] = [
            {key: value for key, value in merged.items() if key not in _BOOK_LEVEL_KEYS}
        ]
    merged["podcast_cover"] = parse_podcast_cover(merged)
    style = merged.get("ai_background_style")
    if not isinstance(style, str) or not style:
        merged.pop("ai_background_style", None)
    else:
        merged["ai_background_style"] = style
    return merged


def parse_podcast_cover(cfg: dict[str, Any] | None) -> dict[str, Any]:
    """Clamp the podcast-cover section of an overlay config.

    Có khoá ``overlays`` nghĩa là ảnh bìa có lớp chữ riêng (list rỗng = không chữ);
    không có thì bìa cắt thẳng từ thumbnail 16:9 như trước.
    """

    raw = (cfg or {}).get("podcast_cover")
    raw = raw if isinstance(raw, dict) else {}

    def _clamped(key: str, lo: int, hi: int) -> int:
        try:
            value = int(raw.get(key, DEFAULT_PODCAST_COVER[key]))
        except (TypeError, ValueError):
            value = int(DEFAULT_PODCAST_COVER[key])
        return max(lo, min(hi, value))

    cover = {
        "enabled": bool(raw.get("enabled", DEFAULT_PODCAST_COVER["enabled"])),
        "focus_x": _clamped("focus_x", 0, 100),
        "focus_y": _clamped("focus_y", 0, 100),
        "size": _clamped("size", PODCAST_COVER_MIN_SIZE, PODCAST_COVER_MAX_SIZE),
    }
    if isinstance(raw.get("overlays"), list):
        cover["overlays"] = [layer for layer in raw["overlays"] if isinstance(layer, dict)]
    return cover


@lru_cache(maxsize=512)
def _font_file_usable(path: str, mtime_ns: int) -> bool:
    """Font mở được và đủ dấu tiếng Việt. Kiểm tra từng ký tự khá chậm (~25ms/font)
    nên nhớ kết quả theo file; đổi file thì mtime đổi và được kiểm tra lại."""
    return _try_load_font(path, 32) is not None


def list_overlay_fonts() -> list[dict[str, str]]:
    """Return local fonts that load correctly and include Vietnamese glyphs."""
    seen: set[str] = set()
    fonts: list[dict[str, str]] = []
    from app import font_catalog

    catalog = font_catalog.bundled_fonts()
    # Font Google bundle: nhãn "Family Style" đọc từ name table thay vì tên file.
    labels = {font["file"].lower(): font["name"] for font in catalog}
    bundled = [Path(font["path"]) for font in catalog]
    candidates = (
        ([Path(settings.default_font_path)] if settings.default_font_path else [])
        + bundled
        + [Path(raw) for raw in _FONT_PATHS]
    )
    for path in candidates:
        try:
            key = str(path.resolve()).lower()
        except OSError:
            key = str(path).lower()
        if key in seen or not path.is_file() or not _font_file_usable(str(path), path.stat().st_mtime_ns):
            continue
        seen.add(key)
        name = _FONT_DISPLAY_NAMES.get(path.name.lower()) or labels.get(path.name.lower(), path.stem)
        fonts.append({"name": name, "path": str(path)})
    return fonts



def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    from PIL import ImageColor
    return ImageColor.getrgb(hex_color or "#FFFFFF")[:3]


def get_patch_overlay_path(book_id: int, patch_index: int) -> Path:
    """Stable thumbnail path: ``<book_id>_<episode 3 digits>.png``."""
    episode_number = patch_index + 1
    return (
        Path(settings.data_root)
        / "books"
        / str(book_id)
        / "patch_overlays"
        / f"{book_id}_{episode_number:03d}.png"
    )


def _resolve_background(
    book: Book, background_path: str | None = None, patch: Patch | None = None
) -> Path | None:
    """Thứ tự ưu tiên nền: đường dẫn tường minh > ảnh riêng của patch >
    nền chung của sách > ảnh mặc định toàn cục.

    ``patch`` chỉ truyền khi ngữ cảnh có patch cụ thể (compose/ensure);
    các chỗ không có patch (kiểm tra tồn tại nền chung) giữ nguyên hành vi cũ.
    """
    if background_path and Path(background_path).exists():
        return Path(background_path)
    if patch is not None and getattr(patch, "image_path", None) and Path(patch.image_path).exists():
        return Path(patch.image_path)
    if book.background_image_path and Path(book.background_image_path).exists():
        return Path(book.background_image_path)
    default = Path(settings.default_background_image)
    if default.exists():
        return default
    return None


def clean_backdrop(book: Book, patch: Patch | None = None) -> str | None:
    """Ảnh nền gốc (chưa vẽ chữ, logo, khung) làm nền tĩnh cho chế độ card.

    Cùng thứ tự ưu tiên với ``_resolve_background``, nhưng bỏ qua file video vì
    nền card phải là ảnh tĩnh. None khi không có ảnh nào dùng được."""
    from app.video_gen import is_video_background

    for path in (getattr(patch, "image_path", None), book.background_image_path,
                 settings.default_background_image):
        if path and not is_video_background(path) and Path(path).is_file():
            return str(path)
    return None


def card_backdrop(book: Book, patch: Patch, video_config: dict | None) -> str | None:
    """Nền card khi render trực tiếp từ cấu hình: ảnh gốc sạch.

    Chỉ khi người dùng bật dòng credit giọng đọc thì dòng đó mới được vẽ thêm, ra
    file riêng để không ghi đè thumbnail của tập."""
    source = clean_backdrop(book, patch)
    credit = narrator_credit_overlays(book, video_config, patch) if source else []
    if not credit:
        return source
    out = Path(settings.data_root) / "books" / str(book.id) / ".branding" / f"backdrop_{patch.id}.png"
    render_patch_overlay(book, patch, {"overlays": credit}, str(out), source)
    return str(out)


_VIETNAMESE_TEST = "âêôưỢĐáàảãạéèẻẽẹíìỉĩịóòỏõọúùủũụýỳỷỹỵ"

_FONT_DISPLAY_NAMES: dict[str, str] = {
    "pacifico-regular.ttf": "Pacifico — Viết tay",
    "segoeui.ttf": "Segoe UI — Hiện đại",
    "arial.ttf": "Arial — Cổ điển",
    "times.ttf": "Times New Roman — Sách",
    "tahoma.ttf": "Tahoma — Gọn",
    "calibri.ttf": "Calibri — Mềm mại",
    "cambria.ttc": "Cambria — Serif tiêu đề",
    "candara.ttf": "Candara — Thanh lịch",
    "corbel.ttf": "Corbel — Humanist",
    "verdana.ttf": "Verdana — Rõ nét",
}

_FONT_PATHS: list[str] = [
    "C:/Windows/Fonts/SEGOEUI.TTF",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/ARIAL.TTF",
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/TIMES.TTF",
    "C:/Windows/Fonts/times.ttf",
    "C:/Windows/Fonts/TAHOMA.TTF",
    "C:/Windows/Fonts/tahoma.ttf",
    "C:/Windows/Fonts/calibri.ttf",
    "C:/Windows/Fonts/cambria.ttc",
    "C:/Windows/Fonts/candara.ttf",
    "C:/Windows/Fonts/corbel.ttf",
    "C:/Windows/Fonts/verdana.ttf",
    str(Path(__file__).parent.parent / "frontend" / "public" / "fonts" / "NotoSansVietnamese.ttf"),
    str(Path(__file__).parent.parent / "frontend" / "public" / "fonts" / "NotoSansVietnamese-Regular.ttf"),
]


def _validate_vietnamese(font, test_chars: str = _VIETNAMESE_TEST) -> bool:
    from PIL import Image, ImageDraw
    try:
        img_ref = Image.new("RGB", (80, 80))
        draw_ref = ImageDraw.Draw(img_ref)
        draw_ref.text((0, 0), "\uFFFD", font=font, fill=(255, 255, 255))
        tofu_pixels = set(img_ref.getdata())
        for ch in test_chars:
            img = Image.new("RGB", (80, 80))
            draw = ImageDraw.Draw(img)
            draw.text((0, 0), ch, font=font, fill=(255, 255, 255))
            if set(img.getdata()) == tofu_pixels:
                return False
        return True
    except Exception:
        return False


def _try_load_font(path: str, size: int):
    from PIL import ImageFont
    try:
        font = ImageFont.truetype(path, size)
        if _validate_vietnamese(font):
            return font
        logger.warning("image_overlay: font at %s loaded but missing Vietnamese glyphs", path)
    except Exception as exc:
        logger.debug("image_overlay: cannot load font %s: %s", path, exc)
    return None


def _load_font(font_path: str | None, size: int):
    from PIL import ImageFont
    candidates: list[str] = []
    if font_path:
        candidates.append(font_path)
    candidates.extend(_FONT_PATHS)
    for fp in candidates:
        if not fp or not Path(fp).exists():
            continue
        font = _try_load_font(fp, size)
        if font:
            return font
    logger.error("image_overlay: no usable font found — Vietnamese characters may render as boxes")
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _wrap_lines(draw, text: str, font, max_width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        test = f"{current} {word}".strip()
        try:
            tw = draw.textlength(test, font=font)
        except AttributeError:
            tw = draw.textbbox((0, 0), test, font=font)[2]
        if tw <= max_width:
            current = test
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [text]


def _measure_lines(draw, lines: list[str], font, line_spacing: int = 8) -> tuple[int, int]:
    """Return (max_line_width, total_height) for the given lines."""
    max_w = 0
    for line in lines:
        try:
            w = draw.textlength(line, font=font)
        except AttributeError:
            w = draw.textbbox((0, 0), line, font=font)[2]
        if w > max_w:
            max_w = w
    try:
        line_height = draw.textbbox((0, 0), "Ag", font=font)[3] + line_spacing
    except AttributeError:
        line_height = 60
    return int(max_w), len(lines) * line_height


def _draw_with_shadow(draw, xy: tuple[float, float], text: str, font, fill, shadow_cfg: dict,
                      stroke_width: int = 0, stroke_fill=None, scale: float = 1.0):
    if shadow_cfg.get("enabled", True):
        color = _hex_to_rgb(shadow_cfg.get("color", "#000000"))
        offset = _scaled_int(shadow_cfg.get("offset", 3), scale)
        for dx in range(-offset, offset + 1):
            for dy in range(-offset, offset + 1):
                if dx != 0 or dy != 0:
                    draw.text((xy[0] + dx, xy[1] + dy), text, font=font, fill=color,
                              stroke_width=stroke_width, stroke_fill=stroke_fill)
    draw.text(xy, text, font=font, fill=fill, stroke_width=stroke_width, stroke_fill=stroke_fill)


def _vertical_text_limit(height: int, cfg: dict) -> int:
    """Chiều dài tối đa (px) của một dòng chữ dọc: max_height % chiều cao ảnh."""
    try:
        pct = float(cfg.get("max_height") or 72)
    except (TypeError, ValueError):
        pct = 72.0
    return max(1, int(height * pct / 100))


def _draw_text_block(img, draw, lines: list[str], cfg: dict, text_color) -> tuple[int, int, int, int]:
    """Draw the text block and return its rect (x, y, w, h) in image pixels."""
    from PIL import Image, ImageDraw, ImageFilter

    width, height = img.size
    vertical = bool(cfg.get("vertical"))
    scale = overlay_scale(img.size)
    font_size = _scaled_int(cfg.get("font_size", 52), scale, minimum=1)
    font = _load_font(cfg.get("font_path") or settings.default_font_path or None, font_size)

    margin = _scaled_int(cfg.get("margin", 40), scale)
    line_spacing = _scaled_int(cfg.get("line_spacing", 8), scale)
    max_w, block_h = _measure_lines(draw, lines, font, line_spacing)
    if vertical:
        # build_overlay_lines đã xuống dòng theo max_height; chỉ còn một từ quá dài là
        # có thể tràn, khi đó thu nhỏ chữ.
        limit = _vertical_text_limit(height, cfg)
        while max_w > limit and font_size > 12:
            font_size = max(12, int(font_size * 0.9))
            font = _load_font(cfg.get("font_path") or settings.default_font_path or None, font_size)
            max_w, block_h = _measure_lines(draw, lines, font, line_spacing)

    box_cfg = cfg.get("box", {}) if isinstance(cfg.get("box"), dict) else {}
    pad_x = _scaled_int(box_cfg.get("padding_x", 24), scale) if box_cfg.get("enabled") else 0
    pad_y = _scaled_int(box_cfg.get("padding_y", 12), scale) if box_cfg.get("enabled") else 0
    box_w = (block_h if vertical else max_w) + pad_x * 2
    box_h = (max_w if vertical else block_h) + pad_y * 2

    position = cfg.get("position", "top")
    alignment = cfg.get("alignment", "center")

    if position == "top":
        y0 = margin
    elif position == "bottom":
        y0 = height - margin - box_h
    else:  # center
        y0 = (height - box_h) // 2

    if alignment == "left":
        x0 = margin
    elif alignment == "right":
        x0 = width - margin - box_w
    else:  # center
        x0 = (width - box_w) // 2

    x0 += _scaled_int(cfg.get("offset_x", 0) or 0, scale, minimum=None)
    y0 += _scaled_int(cfg.get("offset_y", 0) or 0, scale, minimum=None)
    # Keep the block inside the image so a stale drag offset can't push it off-frame.
    x0 = max(0, min(width - box_w, x0))
    y0 = max(0, min(height - box_h, y0))

    if box_cfg.get("enabled"):
        box_color = _hex_to_rgb(box_cfg.get("color", "#000000"))
        opacity = max(0, min(100, int(box_cfg.get("opacity", 60)))) / 100.0
        alpha = int(255 * opacity)
        radius = _scaled_int(box_cfg.get("radius", 0), scale)
        border = box_cfg.get("border") if isinstance(box_cfg.get("border"), dict) else {}
        inner = box_cfg.get("inner") if isinstance(box_cfg.get("inner"), dict) else {}
        border_w = _scaled_int(border.get("width", box_cfg.get("border_width", 0)) or 0, scale)
        inner_w = _scaled_int(inner.get("width", box_cfg.get("inner_width", 0)) or 0, scale)
        inner_gap = _scaled_int(inner.get("gap", box_cfg.get("inner_gap", 0)) or 0, scale)
        gradient = box_cfg.get("gradient") if isinstance(box_cfg.get("gradient"), dict) else {}
        stops = [s for s in (gradient.get("stops") or box_cfg.get("gradient_stops") or []) if isinstance(s, str) and s]
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ldraw = ImageDraw.Draw(layer)
        def _rect(rect, fill=None, outline=None, wdt=1):
            if radius > 0:
                ldraw.rounded_rectangle(rect, radius=radius, fill=fill, outline=outline, width=wdt)
            else:
                ldraw.rectangle(rect, fill=fill, outline=outline, width=wdt)
        rect = (x0, y0, x0 + box_w, y0 + box_h)
        if len(stops) >= 2:
            grad = Image.new("RGBA", (max(1, box_w), max(1, box_h)), (0, 0, 0, 0))
            gdraw = ImageDraw.Draw(grad)
            cols = [_hex_to_rgb(s) for s in stops]
            for cx in range(max(1, box_w)):
                t = cx / max(1, box_w - 1) if box_w > 1 else 0.0
                seg = min(len(cols) - 2, int(t * (len(cols) - 1)))
                lt = t * (len(cols) - 1) - seg
                c = tuple(int(cols[seg][k] + (cols[seg + 1][k] - cols[seg][k]) * lt) for k in range(3))
                gdraw.line([(cx, 0), (cx, box_h)], fill=(*c, alpha))
            mask = Image.new("L", grad.size, 0)
            mdraw = ImageDraw.Draw(mask)
            if radius > 0:
                mdraw.rounded_rectangle((0, 0, box_w, box_h), radius=radius, fill=255)
            else:
                mdraw.rectangle((0, 0, box_w, box_h), fill=255)
            layer.paste(grad, (x0, y0), mask)
        else:
            _rect(rect, fill=(*box_color, alpha))
        if border_w > 0:
            _rect(rect, outline=(*_hex_to_rgb(border.get("color") or box_cfg.get("border_color") or "#000000"), alpha), wdt=border_w)
        if inner_w > 0 and box_w > 2 * (border_w + inner_gap + inner_w) and box_h > 2 * (border_w + inner_gap + inner_w):
            inset = border_w + inner_gap + inner_w // 2
            _rect((x0 + inset, y0 + inset, x0 + box_w - inset, y0 + box_h - inset),
                  outline=(*_hex_to_rgb(inner.get("color") or box_cfg.get("inner_color") or "#000000"), alpha), wdt=inner_w)
        img.paste(layer, (0, 0), layer)
        draw = ImageDraw.Draw(img)

    try:
        line_height = draw.textbbox((0, 0), "Ag", font=font)[3] + line_spacing
    except AttributeError:
        line_height = font_size + line_spacing

    def _draw_line(lx, ly, text):
        stroke_width = _scaled_int(cfg.get("stroke_width", 0), scale)
        stroke_color = _hex_to_rgb(cfg.get("stroke_color", "#000000"))
        glow = cfg.get("glow") if isinstance(cfg.get("glow"), dict) else {}
        blur = _scaled_int(glow.get("blur", 0) or 0, scale)
        if blur > 0:
            gl = Image.new("RGBA", img.size, (0, 0, 0, 0))
            gd = ImageDraw.Draw(gl)
            gc = _hex_to_rgb(glow.get("color") or "#FF8A3D")
            gd.text((lx, ly), text, font=font, fill=(*gc, 200), stroke_width=stroke_width, stroke_fill=(*gc, 200))
            gc2 = glow.get("color2")
            if gc2:
                gd2 = ImageDraw.Draw(gl)
                gd2.text((lx, ly + max(1, blur // 10)), text, font=font,
                         fill=(*_hex_to_rgb(gc2), 140), stroke_width=stroke_width,
                         stroke_fill=(*_hex_to_rgb(gc2), 140))
            gl = gl.filter(ImageFilter.GaussianBlur(radius=blur))
            img.paste(gl, (0, 0), gl)
            _draw_with_shadow(draw, (lx, ly), text, font, text_color, cfg.get("shadow", {}),
                              stroke_width, stroke_color, scale=scale)
            return
        _draw_with_shadow(draw, (lx, ly), text, font, text_color, cfg.get("shadow", {}),
                          stroke_width, stroke_color, scale=scale)

    if vertical:
        # Vẽ ngang trên khung tạm rồi xoay 90° theo chiều kim đồng hồ: chữ đọc từ trên
        # xuống. ``bleed`` chừa chỗ cho viền và bóng tràn ra ngoài khối chữ.
        stroke_width = _scaled_int(cfg.get("stroke_width", 0), scale)
        shadow_cfg = cfg.get("shadow") if isinstance(cfg.get("shadow"), dict) else {}
        bleed = stroke_width + _scaled_int(shadow_cfg.get("offset", 0) or 0, scale) + 1
        tmp = Image.new("RGBA", (max_w + 2 * bleed, block_h + 2 * bleed), (0, 0, 0, 0))
        tdraw = ImageDraw.Draw(tmp)
        vy = bleed
        for line in lines:
            _draw_with_shadow(tdraw, (bleed, vy), line, font, text_color, shadow_cfg,
                              stroke_width, _hex_to_rgb(cfg.get("stroke_color", "#000000")), scale=scale)
            vy += line_height
        rotated = tmp.rotate(-90, expand=True)
        img.paste(rotated, (x0 + pad_x - bleed, y0 + pad_y - bleed), rotated)
    else:
        y = y0 + pad_y
        for line in lines:
            try:
                lw = draw.textlength(line, font=font)
            except AttributeError:
                lw = draw.textbbox((0, 0), line, font=font)[2]
            if alignment == "left":
                lx = x0 + pad_x
            elif alignment == "right":
                lx = x0 + box_w - pad_x - lw
            else:
                lx = x0 + (box_w - lw) / 2
            _draw_line(lx, y, line)
            y += line_height

    return int(x0), int(y0), int(box_w), int(box_h)



def _layers_from_json(raw_json) -> list[dict]:
    """Danh sách layer (JSON từ giao diện) đã kiểm tra và giới hạn giá trị."""
    try:
        raw_overlays = json.loads(raw_json)
    except (TypeError, ValueError):
        raw_overlays = []
    allowed_fonts = {item["path"] for item in list_overlay_fonts()}
    return [clean_overlay_layer(raw, allowed_fonts)
            for raw in (raw_overlays[:12] if isinstance(raw_overlays, list) else [])
            if isinstance(raw, dict)]


def clean_overlay_layer(raw: dict, allowed_fonts) -> dict:
    """Một layer đã điền mặc định và giới hạn giá trị; font ngoài ``allowed_fonts`` bị bỏ."""
    shadow = raw.get("shadow") if isinstance(raw.get("shadow"), dict) else {}
    box = raw.get("box") if isinstance(raw.get("box"), dict) else {}
    layer_values = {
        **raw,
        "shadow_enabled": shadow.get("enabled", True),
        "shadow_color": shadow.get("color", "#000000"),
        "shadow_offset": shadow.get("offset", 3),
        "box_enabled": box.get("enabled", False),
        "box_color": box.get("color", "#000000"),
        "box_opacity": box.get("opacity", 60),
        "box_padding_x": box.get("padding_x", 24),
        "box_padding_y": box.get("padding_y", 12),
        "box_radius": box.get("radius", 12),
        "box_border_width": (box.get("border") or {}).get("width", 0) if isinstance(box.get("border"), dict) else box.get("border_width", 0),
        "box_border_color": (box.get("border") or {}).get("color", "#000000") if isinstance(box.get("border"), dict) else box.get("border_color", "#000000"),
        "box_inner_width": (box.get("inner") or {}).get("width", 0) if isinstance(box.get("inner"), dict) else box.get("inner_width", 0),
        "box_inner_color": (box.get("inner") or {}).get("color", "#000000") if isinstance(box.get("inner"), dict) else box.get("inner_color", "#000000"),
        "box_inner_gap": (box.get("inner") or {}).get("gap", 0) if isinstance(box.get("inner"), dict) else box.get("inner_gap", 0),
        "glow_blur": (raw.get("glow") or {}).get("blur", 0) if isinstance(raw.get("glow"), dict) else raw.get("glow_blur", 0),
    }
    item = overlay_cfg_from_values(layer_values)
    item["text"] = str(raw.get("text") or "")[:500]
    font_path = str(raw.get("font_path") or "")
    item["font_path"] = font_path if font_path in allowed_fonts else ""
    for key in _BOOK_LEVEL_KEYS:
        item.pop(key, None)
    return item


def overlay_cfg_from_values(values) -> dict:
    """Build a clamped overlay config from HTML form fields or query params.

    Checkbox fields arrive as "on" when checked and are absent when unchecked,
    so a missing checkbox means disabled. Shared by every studio-style live
    preview + save endpoint (book detail, video creator) so they all interpret
    the same field names identically.
    """

    def _int(name: str, default: int, lo: int, hi: int) -> int:
        try:
            val = int(values.get(name, default))
        except (TypeError, ValueError):
            val = default
        return max(lo, min(hi, val))

    cfg = get_default_overlay_config()
    position = values.get("position") or "top"
    alignment = values.get("alignment") or "center"
    cfg["position"] = position if position in ("top", "center", "bottom") else "top"
    cfg["alignment"] = alignment if alignment in ("left", "center", "right") else "center"
    cfg["font_size"] = _int("font_size", 100, 12, 200)
    cfg["text"] = str(values.get("text") or "").strip()[:500]
    cfg["text_color"] = values.get("text_color") or "#FFFFFF"
    transform = values.get("text_transform") or "none"
    cfg["text_transform"] = transform if transform in ("none", "uppercase", "lowercase", "titlecase") else "none"
    cfg["line_spacing"] = _int("line_spacing", 8, 0, 100)
    cfg["max_width"] = _int("max_width", 90, 20, 100)
    cfg["stroke_width"] = _int("stroke_width", 0, 0, 20)
    cfg["stroke_color"] = values.get("stroke_color") or "#000000"
    cfg["margin"] = _int("margin", 40, 0, 200)
    cfg["offset_x"] = _int("offset_x", 0, -4000, 4000)
    cfg["offset_y"] = _int("offset_y", 0, -4000, 4000)
    cfg["shadow"] = {
        "enabled": values.get("shadow_enabled") in ("on", "1", "true", True),
        "color": values.get("shadow_color") or "#000000",
        "offset": _int("shadow_offset", 3, 0, 20),
    }
    _glow_raw = values.get("glow") if isinstance(values.get("glow"), dict) else {}
    cfg["glow"] = {
        "blur": _int("glow_blur", int(_glow_raw.get("blur", 0) or 0), 0, 80),
        "color": _glow_raw.get("color") or values.get("glow_color") or "#FF8A3D",
        "color2": _glow_raw.get("color2") or values.get("glow_color2") or None,
    }
    cfg["vertical"] = values.get("vertical") in ("on", "1", "true", True)
    cfg["max_height"] = _int("max_height", 72, 20, 100)
    _box_raw = values.get("box") if isinstance(values.get("box"), dict) else {}
    _border_raw = _box_raw.get("border") if isinstance(_box_raw.get("border"), dict) else {}
    _inner_raw = _box_raw.get("inner") if isinstance(_box_raw.get("inner"), dict) else {}
    _grad_raw = _box_raw.get("gradient") if isinstance(_box_raw.get("gradient"), dict) else {}
    # ``gradient_stops`` là dạng phẳng của cấu hình đã lưu, được gửi lại khi lưu lần nữa.
    _stops = [s for s in (_grad_raw.get("stops") or _box_raw.get("gradient_stops") or [])
              if isinstance(s, str) and s][:5]
    cfg["box"] = {
        "enabled": values.get("box_enabled") in ("on", "1", "true", True),
        "color": values.get("box_color") or "#000000",
        "opacity": _int("box_opacity", 60, 0, 100),
        "padding_x": _int("box_padding_x", 24, 0, 200),
        "padding_y": _int("box_padding_y", 12, 0, 200),
        "radius": _int("box_radius", 12, 0, 200),
        "border_width": _int("box_border_width", int(_border_raw.get("width", 0) or 0), 0, 40),
        "border_color": _border_raw.get("color") or values.get("box_border_color") or "#000000",
        "inner_width": _int("box_inner_width", int(_inner_raw.get("width", 0) or 0), 0, 40),
        "inner_color": _inner_raw.get("color") or values.get("box_inner_color") or "#000000",
        "inner_gap": _int("box_inner_gap", int(_inner_raw.get("gap", 0) or 0), 0, 200),
        "gradient_stops": _stops,
    }
    if values.get("overlays_json"):
        cfg["overlays"] = _layers_from_json(values.get("overlays_json"))
    # "null" = bìa podcast cắt từ thumbnail; một list = lớp phủ riêng của bìa.
    podcast_layers = values.get("podcast_overlays_json")
    cfg["podcast_cover"] = parse_podcast_cover({"podcast_cover": {
        "enabled": values.get("podcast_cover_enabled") in ("on", "1", "true", True),
        "focus_x": values.get("podcast_focus_x", DEFAULT_PODCAST_COVER["focus_x"]),
        "focus_y": values.get("podcast_focus_y", DEFAULT_PODCAST_COVER["focus_y"]),
        "size": values.get("podcast_cover_size", DEFAULT_PODCAST_COVER["size"]),
        "overlays": _layers_from_json(podcast_layers) if podcast_layers and podcast_layers != "null" else None,
    }})
    return cfg


def expand_overlay_text(template: str, book: Book, patch: Patch) -> str:
    patch_name = patch.name or str(patch.patch_index)
    from app.youtube_metadata import resolve_patch_chapter_range
    ch_start, ch_end, _ = resolve_patch_chapter_range(patch)
    values = {
        "book_title": book.title,
        "patch_name": patch_name,
        "patch_index": patch.patch_index,
        "episode": f"{patch.patch_index + 1:03d}",
        "chapter": str(ch_start) if ch_start == ch_end else f"{ch_start}-{ch_end}",
        "chapter_start": ch_start,
        "chapter_end": ch_end,
    }
    text = template or "{book_title} - {patch_name}"
    for key, value in values.items():
        text = text.replace("{" + key + "}", str(value))
    return text


def resolve_narrator_credit(book: Book, patch: Patch | None = None) -> str:
    """Dòng credit giọng đọc: ``Giọng đọc: <voice> · <model>``.

    Giọng riêng của patch (nếu có) thắng cấu hình audio của sách — đúng combo đã
    tổng hợp patch đó. Không bao giờ raise.
    Chỉ dùng model sách đã lưu (book.tts_model); sách chưa lưu audio thì trả ""
    chứ không đoán engine mặc định toàn cục. Trả về "" khi không có gì để hiện."""
    try:
        from app.tts_engine import list_tts_models, parse_preset_voice
    except Exception:
        return ""
    engine_id = str(getattr(book, "tts_model", None) or "").strip()
    voice_id = str(getattr(book, "tts_voice_id", None) or "").strip()
    if patch is not None:
        if getattr(patch, "tts_model", None):
            engine_id = str(patch.tts_model).strip()
        if getattr(patch, "tts_voice_id", None) is not None:
            voice_id = str(patch.tts_voice_id).strip()
    model_label = ""
    voice_label = ""
    try:
        catalog = {model["id"]: model for model in list_tts_models()}
    except Exception:
        catalog = {}
    if engine_id and engine_id in catalog:
        model_label = str(catalog[engine_id].get("name") or engine_id)
    elif engine_id:
        model_label = engine_id
    if voice_id:
        parsed = None
        try:
            parsed = parse_preset_voice(voice_id)
        except ValueError:
            parsed = None
        if parsed:
            preset_engine, preset_voice = parsed
            voices = catalog.get(preset_engine, {}).get("voices") or []
            match = next((v for v in voices if str(v.get("id")) == preset_voice), None)
            voice_label = str((match or {}).get("label") or preset_voice)
        elif "/" not in voice_id and "\\" not in voice_id and voice_id != "..":
            voice_label = _library_voice_label(voice_id) or voice_id
        else:
            voice_label = voice_id
    if voice_label and model_label:
        return f"Giọng đọc: {voice_label} · {model_label}"
    if voice_label:
        return f"Giọng đọc: {voice_label}"
    if model_label:
        return f"TTS: {model_label}"
    return ""


def _library_voice_label(filename: str) -> str | None:
    """Mô tả đã lưu của clip trong thư viện voices (None khi chưa phân loại)."""
    import sqlite3

    try:
        conn = sqlite3.connect(f"file:{settings.db_path}?mode=ro", uri=True)
        try:
            row = conn.execute(
                "SELECT description FROM voice_meta WHERE filename = ?", (filename,)
            ).fetchone()
        finally:
            conn.close()
    except Exception:
        return None
    if row and row[0]:
        return str(row[0]).strip()
    return Path(filename).stem.replace("_", " ") or None


def narrator_credit_layer(credit: str) -> dict:
    """Một text layer credit (dưới, giữa, chữ nhỏ) để nối vào overlays của video."""
    layer = get_default_overlay_config()
    layer.update({
        "text": credit,
        "position": "bottom",
        "alignment": "center",
        "font_size": 40,
        "margin": 24,
        "text_color": "#FFFFFF",
    })
    for key in _BOOK_LEVEL_KEYS:
        layer.pop(key, None)
    return layer


def narrator_credit_overlays(book: Book, video_config: dict | None,
                             patch: Patch | None = None) -> list[dict]:
    """Extra overlays cho video khi bật ``narrator_credit_enabled``.

    Trả về [] khi tắt hoặc khi không tra được credit — các đường render khác
    giữ nguyên hành vi cũ."""
    if not isinstance(video_config, dict) or not video_config.get("narrator_credit_enabled"):
        return []
    credit = resolve_narrator_credit(book, patch)
    return [narrator_credit_layer(credit)] if credit else []


def build_overlay_lines(image: "Image.Image", text: str, cfg: dict) -> list[str]:
    """Wrap overlay text against the image width, same as render_patch_overlay."""
    from PIL import ImageDraw
    draw = ImageDraw.Draw(image)
    scale = overlay_scale(image.size)
    font_size = _scaled_int(cfg.get("font_size", 52), scale, minimum=1)
    font = _load_font(cfg.get("font_path") or settings.default_font_path or None, font_size)
    transform = cfg.get("text_transform", "none")
    if transform == "uppercase":
        text = text.upper()
    elif transform == "lowercase":
        text = text.lower()
    elif transform == "titlecase":
        text = text.title()
    if cfg.get("vertical"):
        max_width = _vertical_text_limit(image.size[1], cfg)
    else:
        max_width = image.size[0] * int(cfg.get("max_width", 90)) // 100
    return [line for paragraph in text.splitlines() or [""] for line in _wrap_lines(draw, paragraph, font, max_width)]


def render_overlay_with_rect(
    image: "Image.Image",
    lines: list[str],
    cfg: dict,
) -> tuple["Image.Image", tuple[int, int, int, int]]:
    """Render an overlay onto an in-memory PIL image.

    Returns (mutated image, text-block rect) — the rect is what the studio
    preview uses as its drag handle.
    """
    from PIL import ImageDraw
    if image.mode != "RGB":
        image = image.convert("RGB")
    draw = ImageDraw.Draw(image)
    text_color = _hex_to_rgb(cfg.get("text_color", "#FFFFFF"))
    rect = _draw_text_block(image, draw, lines, cfg, text_color)
    return image, rect

def render_overlay(
    image: "Image.Image",
    lines: list[str],
    cfg: dict,
) -> "Image.Image":
    """Render an overlay onto an in-memory PIL image. Returns the mutated image.

    Public for the live preview endpoint.
    """
    image, _ = render_overlay_with_rect(image, lines, cfg)
    return image


def _position_to_xy(position: str, img_w: int, img_h: int, elem_w: int, elem_h: int,
                     margin: int) -> tuple[int, int]:
    """Map a named position + margin to (x, y) pixel coordinates."""
    positions = {
        "top-left": (margin, margin),
        "top-right": (img_w - elem_w - margin, margin),
        "bottom-left": (margin, img_h - elem_h - margin),
        "bottom-right": (img_w - elem_w - margin, img_h - elem_h - margin),
        "center": ((img_w - elem_w) // 2, (img_h - elem_h) // 2),
    }
    return positions.get(position, positions["bottom-right"])


def apply_branding(image: "Image.Image", branding: dict, *, target: str = "thumbnail") -> "Image.Image":
    """Apply text watermark and logo overlay to an image.

    ``branding`` is the validated branding config (watermark + logo + targets).
    ``target`` is one of 'thumbnail', 'podcast', 'video' — checked against
    branding.targets to decide whether branding applies at all.

    Returns a new RGB Image; the original is not mutated.
    """
    from PIL import Image, ImageDraw

    targets = branding.get("targets") or {}
    if not targets.get(target, True):
        return image

    img = image.convert("RGBA")
    scale = overlay_scale(img.size)
    watermark = branding.get("watermark") or {}
    logo = branding.get("logo") or {}

    # --- frame (beneath watermark/logo) ---
    frame_img = _load_frame(branding.get("frame"), img.size)
    if frame_img is not None:
        img = Image.alpha_composite(img, frame_img)

    # --- text watermark ---
    if watermark.get("enabled") and watermark.get("text"):
        wm_text = str(watermark["text"])[:200]
        font_size = _scaled_int(watermark.get("font_size", 28), scale, minimum=1)
        font_path_cfg = watermark.get("font_path") or None
        font = _load_font(font_path_cfg, font_size)
        opacity = max(0, min(100, int(watermark.get("opacity", 80)))) / 100.0
        color = _hex_to_rgb(watermark.get("text_color", "#FFFFFF"))
        margin = _scaled_int(watermark.get("margin", 16), scale)
        position = watermark.get("position", "bottom-right")

        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        try:
            bbox = draw.textbbox((0, 0), wm_text, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        except AttributeError:
            tw, th = draw.textlength(wm_text, font=font), font_size

        x, y = _position_to_xy(position, img.size[0], img.size[1], tw, th, margin)
        fill = (*color, int(255 * opacity))

        if watermark.get("shadow_enabled"):
            shadow_color = _hex_to_rgb(watermark.get("shadow_color", "#000000"))
            shadow_px = _scaled_int(2, scale, minimum=1)
            for dx in range(-shadow_px, shadow_px + 1):
                for dy in range(-shadow_px, shadow_px + 1):
                    if dx or dy:
                        draw.text((x + dx, y + dy), wm_text, font=font,
                                  fill=(*shadow_color, int(255 * opacity * 0.5)))
        draw.text((x, y), wm_text, font=font, fill=fill)
        img = Image.alpha_composite(img, layer)

    # --- logo ---
    logo_path = logo.get("path") or ""
    if logo.get("enabled") and logo_path:
        resolved = resolve_media_path(logo_path)
        if Path(resolved).is_file():
            try:
                logo_img = Image.open(resolved).convert("RGBA")
            except Exception:
                logger.warning("image_overlay: cannot load logo %s", logo.get("path"))
            else:
                max_size = _scaled_int(logo.get("size", 80), scale, minimum=1)
                # Luôn resize (cả phóng to) để logo giữ cùng tỷ lệ trên mọi độ phân giải.
                ratio = min(max_size / logo_img.width, max_size / logo_img.height)
                new_w = max(1, int(round(logo_img.width * ratio)))
                new_h = max(1, int(round(logo_img.height * ratio)))
                if (new_w, new_h) != logo_img.size:
                    logo_img = logo_img.resize((new_w, new_h), Image.LANCZOS)

                opacity = max(0, min(100, int(logo.get("opacity", 80)))) / 100.0
                # Apply opacity
                if opacity < 1.0:
                    alpha = logo_img.split()[3]
                    alpha = alpha.point(lambda p: int(p * opacity))
                    logo_img.putalpha(alpha)

                margin = _scaled_int(logo.get("margin", 16), scale)
                position = logo.get("position", "bottom-right")
                x, y = _position_to_xy(position, img.size[0], img.size[1],
                                        logo_img.width, logo_img.height, margin)
                layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
                layer.paste(logo_img, (x, y))
                img = Image.alpha_composite(img, layer)

    if img.mode != "RGB":
        img = img.convert("RGB")
    return img


def _draw_text_layers(img: "Image.Image", layers: list[dict], book: Book, patch: Patch) -> "Image.Image":
    for overlay in layers:
        text = expand_overlay_text(overlay.get("text", ""), book, patch)
        img, _ = render_overlay_with_rect(img, build_overlay_lines(img, text, overlay), overlay)
    return img


def compose_patch_overlay(
    book: Book, patch: Patch, cfg: dict, background_path: str | None = None,
    branding: dict | None = None,
) -> "Image.Image":
    """Background + every text layer + branding, rendered in memory.

    ``branding`` is the resolved branding config; when provided and enabled,
    watermark/logo are applied after text layers.
    """
    bg = _resolve_background(book, background_path, patch)
    if bg is None:
        raise ValueError(f"no background image available for book {book.id}")

    from PIL import Image
    img = Image.open(str(bg)).convert("RGB")
    img = _draw_text_layers(img, cfg.get("overlays") or [cfg], book, patch)
    if branding:
        img = apply_branding(img, branding, target="thumbnail")
    return img


# Tăng khi đổi cách vẽ để mọi thumbnail đã lưu được vẽ lại ở lần xem kế tiếp.
_OVERLAY_RENDER_VERSION = 1
_SIGNATURE_KEY = "overlay_signature"


def _digest(value) -> str:
    return hashlib.sha1(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
                        .encode("utf-8")).hexdigest()[:16]


def _file_stamp(path: str | Path | None) -> list | None:
    if not path:
        return None
    try:
        stat = Path(path).stat()
    except OSError:
        return [str(path), None]
    return [str(path), stat.st_mtime_ns, stat.st_size]


def overlay_signature(book: Book, patch: Patch, cfg: dict, background_path: str | None = None,
                      branding: dict | None = None) -> str:
    """Dấu của mọi thứ quyết định hình thumbnail: ảnh nền, chữ đã điền, kiểu chữ, branding."""
    branding = branding or {}
    layers = [{**layer, "text": expand_overlay_text(layer.get("text", ""), book, patch)}
              for layer in cfg.get("overlays") or [cfg]]
    assets = [_file_stamp(resolve_media_path(part["path"]))
              for part in (branding.get("logo") or {}, branding.get("frame") or {}) if part.get("path")]
    return _digest([_OVERLAY_RENDER_VERSION, _file_stamp(_resolve_background(book, background_path, patch)),
                    layers, branding, assets])


def thumbnail_version(book: Book, patch: Patch, branding: dict | None = None) -> str:
    """Dấu gọn đưa vào URL thumbnail trên giao diện. Chỉ dùng dữ liệu trong DB (không
    đọc đĩa) nên tính được cho cả danh sách dài."""
    return _digest([_OVERLAY_RENDER_VERSION, book.title, book.background_image_path, book.overlay_config,
                    patch.name, patch.patch_index, patch.chapter_start, patch.chapter_end,
                    patch.chapter_no_start, patch.chapter_no_end, patch.image_path,
                    patch.thumbnail_image_path, bool(patch.audio_path), branding or {}])


def _stored_signature(path: Path) -> str | None:
    from PIL import Image

    try:
        with Image.open(path) as img:
            return img.info.get(_SIGNATURE_KEY)
    except (OSError, ValueError, SyntaxError):
        return None


def _save_png(img: "Image.Image", out: Path, signature: str) -> None:
    """Ghi PNG qua file tạm để không ai đọc phải ảnh đang ghi dở."""
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text(_SIGNATURE_KEY, signature)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.stem}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        img.save(str(tmp), "PNG", pnginfo=info)
        for _ in range(5):
            try:
                os.replace(tmp, out)
                return
            except PermissionError:
                time.sleep(0.05)  # Windows không cho thay file đang được gửi đi
        shutil.copyfile(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)


def render_patch_overlay(
    book: Book, patch: Patch, cfg: dict | None = None, out_path: str | None = None,
    background_path: str | None = None, branding: dict | None = None,
) -> None:
    """Render background + overlay text onto a PNG file."""
    cfg = cfg or parse_overlay_config(book.overlay_config)
    # Lấy dấu trước khi vẽ: nền bị thay giữa chừng thì lần xem sau vẫn vẽ lại.
    signature = overlay_signature(book, patch, cfg, background_path, branding)
    img = compose_patch_overlay(book, patch, cfg, background_path, branding=branding)
    if out_path is None:
        out_path = str(get_patch_overlay_path(book.id, patch.patch_index))
    _save_png(img, Path(out_path), signature)


def pick_cover_patch(patches):
    """The patch whose text the book-level artwork is rendered with.

    Prefers the first patch that already has audio (it is the one most likely
    published), then the first patch, and finally a stand-in so a freshly
    imported book can still preview a cover.
    """
    from types import SimpleNamespace
    return next((patch for patch in patches if patch.audio_path), None) or (
        patches[0] if patches else SimpleNamespace(
            name="Patch 1", patch_index=0, chapter_start=0, chapter_end=0,
        )
    )


def get_podcast_cover_path(book_id: int) -> Path:
    """Stable podcast cover path: one square image per book."""
    return Path(settings.data_root) / "books" / str(book_id) / "podcast_cover.png"


def crop_square(image: "Image.Image", focus_x: int = 50, focus_y: int = 50, size: int = 1280) -> "Image.Image":
    """Cut the largest centred-on-focus square out of an image and resize it.

    focus_x/focus_y are percentages of the image: 50/50 keeps the middle, 0
    hugs the left/top edge, 100 the right/bottom. Only the axis longer than the
    square actually moves — the other one has no slack to slide along.
    """
    from PIL import Image
    width, height = image.size
    side = min(width, height)
    left = int(round((width - side) * max(0, min(100, focus_x)) / 100))
    top = int(round((height - side) * max(0, min(100, focus_y)) / 100))
    square = image.crop((left, top, left + side, top + side))
    size = max(PODCAST_COVER_MIN_SIZE, min(PODCAST_COVER_MAX_SIZE, int(size)))
    if square.size != (size, size):
        square = square.resize((size, size), Image.LANCZOS)
    return square


def compose_podcast_cover(
    book: Book, patch: Patch, cfg: dict, background_path: str | None = None,
    branding: dict | None = None,
) -> "Image.Image":
    """Ảnh bìa podcast vuông, vẽ trong bộ nhớ.

    Có lớp phủ riêng thì cắt nền của sách trước rồi mới vẽ chữ, nên chữ luôn nằm
    trọn trong khung vuông. Không có thì cắt từ thumbnail 16:9 đã vẽ chữ. Branding
    luôn vẽ sau khi cắt để watermark/logo nằm đúng trong khung.
    """
    podcast = parse_podcast_cover(cfg)
    crop = (podcast["focus_x"], podcast["focus_y"], podcast["size"])
    if "overlays" in podcast:
        # Bìa đại diện cho cả sách nên không lấy ảnh nền riêng của tập.
        bg = _resolve_background(book, background_path)
        if bg is None:
            raise ValueError(f"no background image available for book {book.id}")
        from PIL import Image
        cover = crop_square(Image.open(str(bg)).convert("RGB"), *crop)
        cover = _draw_text_layers(cover, podcast["overlays"], book, patch)
    else:
        cover = crop_square(compose_patch_overlay(book, patch, cfg, background_path), *crop)
    if branding:
        cover = apply_branding(cover, branding, target="podcast")
    return cover


def render_podcast_cover(
    book: Book, patch: Patch, cfg: dict | None = None, out_path: str | None = None,
    background_path: str | None = None, branding: dict | None = None,
) -> str:
    """Render the square (1:1) podcast cover PNG. Returns the written path."""
    cfg = cfg or parse_overlay_config(book.overlay_config)
    cover = compose_podcast_cover(book, patch, cfg, background_path, branding)
    out = Path(out_path or get_podcast_cover_path(book.id))
    out.parent.mkdir(parents=True, exist_ok=True)
    cover.save(str(out), "PNG")
    return str(out)


def _load_frame(frame: dict | None, size: tuple[int, int]) -> "Image.Image | None":
    """The configured frame stretched to ``size`` as RGBA, or None if unusable."""
    frame = frame or {}
    if not frame.get("enabled") or not frame.get("path"):
        return None
    resolved = resolve_media_path(frame["path"])
    if not Path(resolved).is_file():
        return None
    from PIL import Image
    try:
        frame_img = Image.open(resolved).convert("RGBA")
    except Exception:
        logger.warning("image_overlay: cannot load frame %s", frame.get("path"))
        return None
    if frame_img.size != size:
        frame_img = frame_img.resize(size, Image.LANCZOS)
    opacity = max(0, min(100, int(frame.get("opacity", 100)))) / 100.0
    if opacity < 1.0:
        frame_img.putalpha(frame_img.split()[3].point(lambda p: int(p * opacity)))
    return frame_img


def render_branding_overlay(resolution: tuple[int, int], branding: dict,
                            target: str = "video") -> "Image.Image | None":
    """Render a transparent RGBA image with watermark + logo at video resolution.

    Returns a transparent PNG image sized exactly to ``resolution``, or None
    when branding is disabled for the given target or when there is nothing to
    draw.  The caller passes the returned path to an FFmpeg overlay filter so
    branding appears once on the final video without touching source images.
    """
    targets = branding.get("targets") or {}
    if not targets.get(target, True):
        return None

    watermark = branding.get("watermark") or {}
    logo = branding.get("logo") or {}
    # A moving watermark is a separate sprite animated by FFmpeg (see
    # render_watermark_sprite); baking it here too would leave a static copy.
    wm_enabled = (watermark.get("enabled") and watermark.get("text")
                  and not (target == "video" and _watermark_motion(watermark) != "static"))
    # Logo paths are media-library virtual paths, like apply_branding resolves.
    logo_file = resolve_media_path(logo.get("path") or "") if logo.get("path") else ""
    logo_enabled = logo.get("enabled") and logo_file and Path(logo_file).is_file()
    width, height = resolution
    scale = overlay_scale(resolution)
    frame_img = _load_frame(branding.get("frame"), (width, height))
    if not wm_enabled and not logo_enabled and frame_img is None:
        return None

    from PIL import Image, ImageDraw
    img = frame_img or Image.new("RGBA", (width, height), (0, 0, 0, 0))

    if wm_enabled:
        wm_text = str(watermark["text"])[:200]
        font_size = _scaled_int(watermark.get("font_size", 28), scale, minimum=1)
        font_path_cfg = watermark.get("font_path") or None
        font = _load_font(font_path_cfg, font_size)
        opacity = max(0, min(100, int(watermark.get("opacity", 80)))) / 100.0
        color = _hex_to_rgb(watermark.get("text_color", "#FFFFFF"))
        margin = _scaled_int(watermark.get("margin", 16), scale)
        position = watermark.get("position", "bottom-right")

        draw = ImageDraw.Draw(img)
        try:
            bbox = draw.textbbox((0, 0), wm_text, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        except AttributeError:
            tw, th = draw.textlength(wm_text, font=font), font_size

        x, y = _position_to_xy(position, width, height, tw, th, margin)
        fill = (*color, int(255 * opacity))
        if watermark.get("shadow_enabled"):
            shadow_color = _hex_to_rgb(watermark.get("shadow_color", "#000000"))
            shadow_px = _scaled_int(2, scale, minimum=1)
            for dx in range(-shadow_px, shadow_px + 1):
                for dy in range(-shadow_px, shadow_px + 1):
                    if dx or dy:
                        draw.text((x + dx, y + dy), wm_text, font=font,
                                  fill=(*shadow_color, int(255 * opacity * 0.5)))
        draw.text((x, y), wm_text, font=font, fill=fill)

    if logo_enabled:
        try:
            logo_img = Image.open(logo_file).convert("RGBA")
        except Exception:
            logger.warning("image_overlay: cannot load logo %s", logo.get("path"))
        else:
            max_size = _scaled_int(logo.get("size", 80), scale, minimum=1)
            ratio = min(max_size / logo_img.width, max_size / logo_img.height)
            new_w = max(1, int(round(logo_img.width * ratio)))
            new_h = max(1, int(round(logo_img.height * ratio)))
            if (new_w, new_h) != logo_img.size:
                logo_img = logo_img.resize((new_w, new_h), Image.LANCZOS)
            logo_opacity = max(0, min(100, int(logo.get("opacity", 80)))) / 100.0
            if logo_opacity < 1.0:
                alpha = logo_img.split()[3]
                alpha = alpha.point(lambda p: int(p * logo_opacity))
                logo_img.putalpha(alpha)
            l_margin = _scaled_int(logo.get("margin", 16), scale)
            l_position = logo.get("position", "bottom-right")
            lx, ly = _position_to_xy(l_position, width, height,
                                     logo_img.width, logo_img.height, l_margin)
            layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            layer.paste(logo_img, (lx, ly))
            img = Image.alpha_composite(img, layer)

    return img


def _watermark_motion(watermark: dict) -> str:
    motion = watermark.get("motion") or "static"
    return motion if motion in ("scroll", "random") else "static"


def render_watermark_sprite(watermark: dict,
                            resolution: tuple[int, int] | None = None) -> "Image.Image | None":
    """The watermark text alone on a tight transparent canvas (shadow included),
    for FFmpeg to move across the frame. None when there is no text.

    Resolution co gian co chu/shadow theo canh ngan khung video de watermark
    dong giu dung ty le nhu watermark tinh va lop chu video.
    """
    if not (watermark.get("enabled") and watermark.get("text")):
        return None
    from PIL import Image, ImageDraw

    scale = overlay_scale(resolution) if resolution is not None else 1.0
    wm_text = str(watermark["text"])[:200]
    font_size = _scaled_int(watermark.get("font_size", 28), scale, minimum=1)
    font = _load_font(watermark.get("font_path") or None, font_size)
    opacity = max(0, min(100, int(watermark.get("opacity", 80)))) / 100.0
    color = _hex_to_rgb(watermark.get("text_color", "#FFFFFF"))
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    try:
        left, top, right, bottom = probe.textbbox((0, 0), wm_text, font=font)
    except AttributeError:
        left, top, right, bottom = 0, 0, int(probe.textlength(wm_text, font=font)), font_size
    shadow_px = _scaled_int(2, scale, minimum=1)
    pad = max(1, _scaled_int(2, scale, minimum=1))  # room for the shadow offsets
    img = Image.new("RGBA", (right - left + 2 * pad, bottom - top + 2 * pad), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    x, y = pad - left, pad - top
    if watermark.get("shadow_enabled"):
        shadow_color = _hex_to_rgb(watermark.get("shadow_color", "#000000"))
        for dx in range(-shadow_px, shadow_px + 1):
            for dy in range(-shadow_px, shadow_px + 1):
                if dx or dy:
                    draw.text((x + dx, y + dy), wm_text, font=font,
                              fill=(*shadow_color, int(255 * opacity * 0.5)))
    draw.text((x, y), wm_text, font=font, fill=(*color, int(255 * opacity)))
    return img


def branding_motion_path(overlay_path: str) -> Path:
    """Sidecar describing the moving watermark that goes with a video branding PNG."""
    return Path(overlay_path).with_suffix(".motion.json")


def load_branding_motion(overlay_path: str) -> dict | None:
    """The moving-watermark sidecar written by save_video_branding, or None."""
    sidecar = branding_motion_path(overlay_path)
    try:
        motion = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(motion, dict) or not Path(str(motion.get("sprite") or "")).is_file():
        return None
    return motion


def _expand_video_text(template: str, book: Book | None, patch: Patch | None) -> str:
    """Placeholder giống thumbnail; video toàn sách (không có patch) chỉ còn
    {book_title}, placeholder theo patch bị bỏ trống thay vì in nguyên ngoặc."""
    if book is not None and patch is not None:
        return expand_overlay_text(template, book, patch)
    text = template.replace("{book_title}", getattr(book, "title", "") or "")
    return re.sub(r"\{(patch_name|patch_index|episode|chapter|chapter_start|chapter_end)\}", "", text)


def render_video_text_overlays(resolution: tuple[int, int], layers: list[dict] | None,
                               book: Book | None = None, patch: Patch | None = None,
                               ) -> "Image.Image | None":
    """Vẽ các lớp chữ video (video_config['video_text_overlays']) lên ảnh RGBA
    trong suốt đúng kích thước khung hình; None khi không có lớp nào để vẽ.

    Cỡ chữ, viền, padding cấu hình theo khung 1080p và co giãn theo cạnh ngắn
    của khung, nên cùng cấu hình trông như nhau ở 720p, 1080p hay 9:16."""
    active = [layer for layer in layers or [] if layer.get("enabled", True)]
    if not active:
        return None
    from PIL import Image, ImageDraw

    width, height = resolution
    unit = overlay_scale(resolution)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    drew = False
    for layer in active:
        text = _expand_video_text(str(layer.get("text") or ""), book, patch).strip()
        if not text:
            continue
        font_size = max(8, round(int(layer.get("font_size", 48)) * unit))
        font = _load_font(layer.get("font_path") or None, font_size)
        stroke = round(int(layer.get("stroke_width", 0)) * unit)
        pad = round(int(layer.get("box_padding", 16)) * unit) if layer.get("box_enabled") else 0
        max_w = max(1, width * int(layer.get("max_width", 80)) / 100 - 2 * pad - 2 * stroke)

        layer_img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer_img)
        lines = [wrapped for paragraph in text.split("\n")
                 for wrapped in _wrap_lines(draw, paragraph, font, int(max_w))]
        spacing = round(font_size * 0.25)
        widths = [draw.textlength(line, font=font) for line in lines]
        ascent, descent = font.getmetrics()
        line_h = ascent + descent
        block_w = max(widths) + 2 * stroke
        block_h = line_h * len(lines) + spacing * (len(lines) - 1) + 2 * stroke

        align = layer.get("align", "center")
        ax, ay = width * float(layer.get("x", 50)) / 100, height * float(layer.get("y", 50)) / 100
        left = {"left": ax, "right": ax - block_w}.get(align, ax - block_w / 2)
        top = ay - block_h / 2
        # Giữ cả khối (kể cả khung nền) trong khung hình.
        left = min(max(left, pad), width - pad - block_w)
        top = min(max(top, pad), height - pad - block_h)

        if layer.get("box_enabled"):
            box = (*_hex_to_rgb(layer.get("box_color", "#000000")),
                   round(255 * int(layer.get("box_opacity", 50)) / 100))
            draw.rounded_rectangle(
                (left - pad, top - pad, left + block_w + pad, top + block_h + pad),
                radius=round(pad * 0.6), fill=box)
        color = _hex_to_rgb(layer.get("color", "#FFFFFF"))
        stroke_color = _hex_to_rgb(layer.get("stroke_color", "#000000"))
        y = top + stroke
        for line, line_w in zip(lines, widths):
            x = {"left": left + stroke, "right": left + block_w - stroke - line_w}.get(
                align, left + (block_w - line_w) / 2)
            draw.text((x, y), line, font=font, fill=(*color, 255),
                      stroke_width=stroke, stroke_fill=(*stroke_color, 255))
            y += line_h + spacing

        opacity = max(0, min(100, int(layer.get("opacity", 100)))) / 100
        if opacity < 1:
            alpha = layer_img.getchannel("A").point(lambda p: round(p * opacity))
            layer_img.putalpha(alpha)
        canvas = Image.alpha_composite(canvas, layer_img)
        drew = True
    return canvas if drew else None


def save_video_branding(resolution: tuple[int, int], branding: dict | None,
                        out_path: str | Path, *, text_overlays: list[dict] | None = None,
                        book: Book | None = None, patch: Patch | None = None) -> str | None:
    """Write the video branding layers next to ``out_path`` and return its path.

    ``out_path`` gets the static layer (video text overlays, then frame + logo +
    a static watermark on top). A
    moving watermark is written as its own sprite plus a ``.motion.json``
    sidecar that video_gen animates over the whole video. Stale sidecars from
    an earlier render are removed. None when there is nothing to draw.
    """
    out = Path(out_path)
    sidecar = branding_motion_path(str(out))
    sprite_path = out.with_suffix(".watermark.png")
    sidecar.unlink(missing_ok=True)
    sprite_path.unlink(missing_ok=True)
    text_layer = render_video_text_overlays(resolution, text_overlays, book, patch)
    if not branding or not (branding.get("targets") or {}).get("video", True):
        branding = None

    resolution_scale = overlay_scale(resolution)
    watermark = (branding or {}).get("watermark") or {}
    motion = _watermark_motion(watermark)
    sprite = (render_watermark_sprite(watermark, resolution)
              if branding and motion != "static" else None)
    static = render_branding_overlay(resolution, branding, target="video") if branding else None
    if text_layer is not None:
        from PIL import Image
        static = Image.alpha_composite(text_layer, static) if static is not None else text_layer
    if static is None and sprite is None:
        return None

    from PIL import Image
    width, height = resolution
    out.parent.mkdir(parents=True, exist_ok=True)
    (static or Image.new("RGBA", (width, height), (0, 0, 0, 0))).save(str(out), "PNG")
    if sprite is not None:
        sprite.save(str(sprite_path), "PNG")
        margin = _scaled_int(watermark.get("margin", 16), resolution_scale)
        position = watermark.get("position", "bottom-right")
        # A scroll keeps the configured row; "center" scrolls across the middle.
        _, row = _position_to_xy(position, width, height, sprite.width, sprite.height, margin)
        sidecar.write_text(json.dumps({
            "sprite": str(sprite_path),
            "mode": motion,
            "seconds": max(3, int(watermark.get("motion_seconds", 20))),
            "y": row,
            "margin": margin,
        }), encoding="utf-8")
    return str(out)


def ensure_podcast_cover(book: Book, patch: Patch, *, force: bool = False,
                         branding: dict | None = None) -> str | None:
    """Render the podcast cover if missing/stale. Returns the path, or None.

    ``branding`` is the resolved branding config; when provided and enabled,
    watermark/logo are applied after the square crop.
    """
    out = get_podcast_cover_path(book.id)
    if not force and out.exists() and not needs_rerender(book, patch, out):
        return str(out)
    if _resolve_background(book) is None:
        return None
    try:
        return render_podcast_cover(book, patch, branding=branding)
    except Exception as exc:
        logger.error("image_overlay: failed to render podcast cover for book %s: %s", book.id, exc)
        return None


def needs_rerender(book: Book, patch: Patch, out_path: Path,
                   background_path: str | None = None, signature: str | None = None) -> bool:
    """True khi thumbnail chưa tồn tại hoặc nền đang dùng mới hơn thumbnail.

    ``background_path`` là file nền call sites truyền vào (ưu tiên tuyệt đối);
    không truyền thì xét đúng thứ tự resolve của ``compose_patch_overlay``:
    ảnh riêng của patch, rồi nền chung của sách, rồi ảnh mặc định. Trước đây
    hàm bỏ qua ``patch.image_path``, khiến bước so mtime kiểm tra sai file.

    Có ``signature`` thì so dấu ghi trong PNG thay cho mtime: mtime không thấy được
    việc đổi sang ảnh nền cũ hơn, đổi tên sách/tập hay đổi chữ.
    """
    if not out_path.exists():
        return True
    if signature is not None:
        return _stored_signature(out_path) != signature
    bg = _resolve_background(book, background_path, patch)
    if bg is None:
        return False
    try:
        return bg.stat().st_mtime > out_path.stat().st_mtime
    except OSError:
        return True


def ensure_patch_overlay(
    book: Book, patch: Patch, font_path: str | None = None, *,
    background_path: str | None = None, out_path: str | None = None, force: bool = False,
    branding: dict | None = None, extra_overlays: list[dict] | None = None,
    verify: bool = False,
) -> str | None:
    """Build overlay config from legacy font_path arg and render if stale.

    ``branding`` is the resolved branding config; when provided and enabled,
    watermark/logo are applied after text layers in the resulting PNG.
    ``extra_overlays`` appends caller-supplied text layers (e.g. narrator
    credit) and forces a re-render, since their content can change while the
    background file does not.
    ``verify`` compares the full content signature instead of the background's
    mtime; use it wherever the PNG is shown or published as the thumbnail.

    The shared thumbnail file only ever holds the patch's own artwork: a render
    with another background or extra layers goes to a separate file.
    """
    cfg = parse_overlay_config(book.overlay_config)
    if font_path:
        for overlay in cfg.get("overlays") or [cfg]:
            if not overlay.get("font_path"):
                overlay["font_path"] = font_path
    if extra_overlays:
        cfg["overlays"] = [*(cfg.get("overlays") or []), *extra_overlays]
        force = True
    background = _resolve_background(book, background_path, patch)
    if background is None:
        return None
    if out_path:
        output = Path(out_path)
    elif extra_overlays or background != _resolve_background(book, None, patch):
        output = (Path(settings.data_root) / "books" / str(book.id) / ".branding"
                  / f"still_{patch.id}_{_digest(str(background))[:8]}.png")
    else:
        output = get_patch_overlay_path(book.id, patch.patch_index)
    signature = None
    if verify and not force:
        try:
            signature = overlay_signature(book, patch, cfg, background_path, branding)
        except Exception as exc:  # noqa: BLE001 - còn cách so mtime để dùng tiếp
            logger.warning("image_overlay: no signature for patch %s: %s", patch.id, exc)
    if force or needs_rerender(book, patch, output, background_path, signature):
        try:
            render_patch_overlay(book, patch, cfg, str(output), background_path, branding=branding)
        except Exception as exc:
            logger.error("image_overlay: failed to render overlay for patch %s: %s", patch.id, exc)
            return None
    return str(output)


# --------------------------------------------------------- thumbnail từ MediaVault
#
# Ảnh lấy từ MediaVault (patch.thumbnail_image_path) CHỈ dùng cho thumbnail YouTube.
# Nó được vẽ ra một file riêng, không đụng tới file overlay chung mà bước dựng video
# dùng làm ảnh nền; tập 1 (patch_index 0) luôn giữ thumbnail chính của sách.

def vault_thumbnail_source(patch: Patch) -> Path | None:
    """Ảnh nền thumbnail lấy từ Vault của patch, nếu có và dùng được."""
    path = getattr(patch, "thumbnail_image_path", None)
    if not path or int(getattr(patch, "patch_index", 0) or 0) <= 0:
        return None
    source = Path(path)
    return source if source.is_file() else None


def vault_thumbnail_dir(book_id: int) -> Path:
    return Path(settings.data_root) / "books" / str(book_id) / "thumbnails"


def is_vault_thumbnail(path: str | Path | None) -> bool:
    """File thumbnail vẽ từ ảnh Vault (không được dùng làm hình trong video)."""
    if not path:
        return False
    file = Path(path)
    return file.parent.name == "thumbnails" and file.name.startswith("vault_")


def get_patch_vault_thumbnail_path(book_id: int, patch_index: int, source: Path) -> Path:
    """Tên file mang dấu của ảnh nguồn: đổi ảnh là ra file mới, không cần so mtime."""
    try:
        stamp = source.stat().st_mtime_ns
    except OSError:
        stamp = 0
    digest = hashlib.sha1(f"{source}|{stamp}".encode("utf-8")).hexdigest()[:10]
    return vault_thumbnail_dir(book_id) / f"vault_{patch_index + 1:04d}_{digest}.png"


def remove_stale_vault_thumbnails(book_id: int, patch_index: int, keep: str | None = None) -> int:
    """Xoá các bản thumbnail Vault cũ của một tập (giữ ``keep``)."""
    removed = 0
    folder = vault_thumbnail_dir(book_id)
    if not folder.is_dir():
        return 0
    keep_path = Path(keep).resolve() if keep else None
    for file in folder.glob(f"vault_{patch_index + 1:04d}_*.png"):
        if keep_path is not None and file.resolve() == keep_path:
            continue
        try:
            file.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def ensure_patch_thumbnail(
    book: Book, patch: Patch, font_path: str | None = None, *,
    branding: dict | None = None, force: bool = False,
) -> str | None:
    """Thumbnail YouTube của một tập: ảnh Vault nếu có, nếu không thì overlay chung."""
    source = vault_thumbnail_source(patch)
    if source is None:
        return ensure_patch_overlay(book, patch, font_path, branding=branding, force=force, verify=True)
    output = get_patch_vault_thumbnail_path(book.id, patch.patch_index, source)
    return ensure_patch_overlay(
        book, patch, font_path, background_path=str(source), out_path=str(output),
        force=force, branding=branding, verify=True,
    )
