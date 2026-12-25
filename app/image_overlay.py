"""Pillow-based text overlay renderer for patch background images.

Renders the overlay text (book title + patch name) onto a background image
and saves it as PNG. The resulting image is used as-is for video generation
(no drawtext in FFmpeg).

Config is a per-book dict (book.overlay_config, JSON) controlling position,
alignment, font, text color, background box, and shadow.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from app.config import settings
from app.models import Book, Patch

logger = logging.getLogger(__name__)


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
    "box": {
        "enabled": True,
        "color": "#FACC15",
        "opacity": 96,        # 0–100
        "padding_x": 38,
        "padding_y": 20,
        "radius": 10,         # rounded corners in px
    },

    "margin": 40,             # distance from image edge
    "offset_x": 0,            # px nudge applied after anchoring (drag-to-position)
    "offset_y": 0,
    "overlays": [],
    # Ảnh bìa podcast YouTube: cùng thumbnail, chỉ cắt vuông 1:1 (xem
    # DEFAULT_PODCAST_COVER). Sống ở cấp cao nhất chứ không thuộc layer nào.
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
    """Clamp the podcast-cover section of an overlay config."""

    raw = (cfg or {}).get("podcast_cover")
    raw = raw if isinstance(raw, dict) else {}

    def _clamped(key: str, lo: int, hi: int) -> int:
        try:
            value = int(raw.get(key, DEFAULT_PODCAST_COVER[key]))
        except (TypeError, ValueError):
            value = int(DEFAULT_PODCAST_COVER[key])
        return max(lo, min(hi, value))

    return {
        "enabled": bool(raw.get("enabled", DEFAULT_PODCAST_COVER["enabled"])),
        "focus_x": _clamped("focus_x", 0, 100),
        "focus_y": _clamped("focus_y", 0, 100),
        "size": _clamped("size", PODCAST_COVER_MIN_SIZE, PODCAST_COVER_MAX_SIZE),
    }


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
        if key in seen or not path.is_file() or not _try_load_font(str(path), 32):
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
                      stroke_width: int = 0, stroke_fill=None):
    if shadow_cfg.get("enabled", True):
        color = _hex_to_rgb(shadow_cfg.get("color", "#000000"))
        offset = int(shadow_cfg.get("offset", 3))
        for dx in range(-offset, offset + 1):
            for dy in range(-offset, offset + 1):
                if dx != 0 or dy != 0:
                    draw.text((xy[0] + dx, xy[1] + dy), text, font=font, fill=color,
                              stroke_width=stroke_width, stroke_fill=stroke_fill)
    draw.text(xy, text, font=font, fill=fill, stroke_width=stroke_width, stroke_fill=stroke_fill)


def _draw_text_block(img, draw, lines: list[str], cfg: dict, text_color) -> tuple[int, int, int, int]:
    """Draw the text block and return its rect (x, y, w, h) in image pixels."""
    width, height = img.size
    font_size = int(cfg.get("font_size", 52))
    font = _load_font(cfg.get("font_path") or settings.default_font_path or None, font_size)

    margin = int(cfg.get("margin", 40))
    line_spacing = int(cfg.get("line_spacing", 8))
    max_w, block_h = _measure_lines(draw, lines, font, line_spacing)

    box_cfg = cfg.get("box", {})
    pad_x = int(box_cfg.get("padding_x", 24)) if box_cfg.get("enabled") else 0
    pad_y = int(box_cfg.get("padding_y", 12)) if box_cfg.get("enabled") else 0
    box_w = max_w + pad_x * 2
    box_h = block_h + pad_y * 2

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

    x0 += int(cfg.get("offset_x", 0) or 0)
    y0 += int(cfg.get("offset_y", 0) or 0)
    # Keep the block inside the image so a stale drag offset can't push it off-frame.
    x0 = max(0, min(width - box_w, x0))
    y0 = max(0, min(height - box_h, y0))

    if box_cfg.get("enabled"):
        from PIL import Image, ImageDraw
        box_color = _hex_to_rgb(box_cfg.get("color", "#000000"))
        opacity = max(0, min(100, int(box_cfg.get("opacity", 60)))) / 100.0
        radius = int(box_cfg.get("radius", 0))
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ldraw = ImageDraw.Draw(layer)
        if radius > 0:
            ldraw.rounded_rectangle(
                (x0, y0, x0 + box_w, y0 + box_h),
                radius=radius,
                fill=(*box_color, int(255 * opacity)),
            )
        else:
            ldraw.rectangle(
                (x0, y0, x0 + box_w, y0 + box_h),
                fill=(*box_color, int(255 * opacity)),
            )
        img.paste(layer, (0, 0), layer)
        draw = ImageDraw.Draw(img)

    try:
        line_height = draw.textbbox((0, 0), "Ag", font=font)[3] + line_spacing
    except AttributeError:
        line_height = font_size + 8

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
        stroke_width = int(cfg.get("stroke_width", 0))
        stroke_color = _hex_to_rgb(cfg.get("stroke_color", "#000000"))
        _draw_with_shadow(draw, (lx, y), line, font, text_color, cfg.get("shadow", {}),
                          stroke_width, stroke_color)
        y += line_height

    return int(x0), int(y0), int(box_w), int(box_h)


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
    cfg["box"] = {
        "enabled": values.get("box_enabled") in ("on", "1", "true", True),
        "color": values.get("box_color") or "#000000",
        "opacity": _int("box_opacity", 60, 0, 100),
        "padding_x": _int("box_padding_x", 24, 0, 200),
        "padding_y": _int("box_padding_y", 12, 0, 200),
        "radius": _int("box_radius", 12, 0, 200),
    }
    overlays_json = values.get("overlays_json")
    if overlays_json:
        try:
            raw_overlays = json.loads(overlays_json)
        except (TypeError, ValueError):
            raw_overlays = []
        allowed_fonts = {item["path"] for item in list_overlay_fonts()}
        overlays = []
        for raw in raw_overlays[:12] if isinstance(raw_overlays, list) else []:
            if not isinstance(raw, dict):
                continue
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
            }
            item = overlay_cfg_from_values(layer_values)
            item["text"] = str(raw.get("text") or "")[:500]
            font_path = str(raw.get("font_path") or "")
            item["font_path"] = font_path if font_path in allowed_fonts else ""
            for key in _BOOK_LEVEL_KEYS:
                item.pop(key, None)
            overlays.append(item)
        cfg["overlays"] = overlays
    cfg["podcast_cover"] = parse_podcast_cover({"podcast_cover": {
        "enabled": values.get("podcast_cover_enabled") in ("on", "1", "true", True),
        "focus_x": values.get("podcast_focus_x", DEFAULT_PODCAST_COVER["focus_x"]),
        "focus_y": values.get("podcast_focus_y", DEFAULT_PODCAST_COVER["focus_y"]),
        "size": values.get("podcast_cover_size", DEFAULT_PODCAST_COVER["size"]),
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
        "chapter": f"{ch_start}-{ch_end}",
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
    font_size = int(cfg.get("font_size", 52))
    font = _load_font(cfg.get("font_path") or settings.default_font_path or None, font_size)
    transform = cfg.get("text_transform", "none")
    if transform == "uppercase":
        text = text.upper()
    elif transform == "lowercase":
        text = text.lower()
    elif transform == "titlecase":
        text = text.title()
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
    watermark = branding.get("watermark") or {}
    logo = branding.get("logo") or {}

    # --- frame (beneath watermark/logo) ---
    frame_img = _load_frame(branding.get("frame"), img.size)
    if frame_img is not None:
        img = Image.alpha_composite(img, frame_img)

    # --- text watermark ---
    if watermark.get("enabled") and watermark.get("text"):
        wm_text = str(watermark["text"])[:200]
        font_size = int(watermark.get("font_size", 28))
        font_path_cfg = watermark.get("font_path") or None
        font = _load_font(font_path_cfg, font_size)
        opacity = max(0, min(100, int(watermark.get("opacity", 80)))) / 100.0
        color = _hex_to_rgb(watermark.get("text_color", "#FFFFFF"))
        margin = int(watermark.get("margin", 16))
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
            for dx in range(-2, 3):
                for dy in range(-2, 3):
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
                max_size = int(logo.get("size", 80))
                # Resize logo keeping aspect ratio
                ratio = min(max_size / logo_img.width, max_size / logo_img.height)
                if ratio < 1.0:
                    new_w = max(1, int(logo_img.width * ratio))
                    new_h = max(1, int(logo_img.height * ratio))
                    logo_img = logo_img.resize((new_w, new_h), Image.LANCZOS)

                opacity = max(0, min(100, int(logo.get("opacity", 80)))) / 100.0
                # Apply opacity
                if opacity < 1.0:
                    alpha = logo_img.split()[3]
                    alpha = alpha.point(lambda p: int(p * opacity))
                    logo_img.putalpha(alpha)

                margin = int(logo.get("margin", 16))
                position = logo.get("position", "bottom-right")
                x, y = _position_to_xy(position, img.size[0], img.size[1],
                                        logo_img.width, logo_img.height, margin)
                layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
                layer.paste(logo_img, (x, y))
                img = Image.alpha_composite(img, layer)

    if img.mode != "RGB":
        img = img.convert("RGB")
    return img


def compose_patch_overlay(
    book: Book, patch: Patch, cfg: dict, background_path: str | None = None,
    branding: dict | None = None,
) -> "Image.Image":
    """Background + every text layer + branding, rendered in memory.

    Shared by the PNG thumbnail and the square podcast cover so both always
    show the exact same artwork.  ``branding`` is the resolved branding config;
    when provided and enabled, watermark/logo are applied after text layers.
    """
    bg = _resolve_background(book, background_path, patch)
    if bg is None:
        raise ValueError(f"no background image available for book {book.id}")

    from PIL import Image
    img = Image.open(str(bg)).convert("RGB")
    for overlay in cfg.get("overlays") or [cfg]:
        text = expand_overlay_text(overlay.get("text", ""), book, patch)
        lines = build_overlay_lines(img, text, overlay)
        img, _ = render_overlay_with_rect(img, lines, overlay)
    if branding:
        img = apply_branding(img, branding, target="thumbnail")
    return img


def render_patch_overlay(
    book: Book, patch: Patch, cfg: dict | None = None, out_path: str | None = None,
    background_path: str | None = None, branding: dict | None = None,
) -> None:
    """Render background + overlay text onto a PNG file."""
    cfg = cfg or parse_overlay_config(book.overlay_config)
    img = compose_patch_overlay(book, patch, cfg, background_path, branding=branding)
    if out_path is None:
        out_path = str(get_patch_overlay_path(book.id, patch.patch_index))

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(out), "PNG")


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


def render_podcast_cover(
    book: Book, patch: Patch, cfg: dict | None = None, out_path: str | None = None,
    background_path: str | None = None, branding: dict | None = None,
) -> str:
    """Render the square (1:1) podcast cover PNG. Returns the written path.

    Branding is applied *after* the square crop so the watermark/logo sit
    correctly inside the 1:1 frame regardless of the source aspect ratio.
    """
    cfg = cfg or parse_overlay_config(book.overlay_config)
    podcast = parse_podcast_cover(cfg)
    img = compose_patch_overlay(book, patch, cfg, background_path)
    cover = crop_square(img, podcast["focus_x"], podcast["focus_y"], podcast["size"])
    if branding:
        cover = apply_branding(cover, branding, target="podcast")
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
    frame_img = _load_frame(branding.get("frame"), (width, height))
    if not wm_enabled and not logo_enabled and frame_img is None:
        return None

    from PIL import Image, ImageDraw
    img = frame_img or Image.new("RGBA", (width, height), (0, 0, 0, 0))

    if wm_enabled:
        wm_text = str(watermark["text"])[:200]
        font_size = int(watermark.get("font_size", 28))
        font_path_cfg = watermark.get("font_path") or None
        font = _load_font(font_path_cfg, font_size)
        opacity = max(0, min(100, int(watermark.get("opacity", 80)))) / 100.0
        color = _hex_to_rgb(watermark.get("text_color", "#FFFFFF"))
        margin = int(watermark.get("margin", 16))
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
            for dx in range(-2, 3):
                for dy in range(-2, 3):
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
            max_size = int(logo.get("size", 80))
            ratio = min(max_size / logo_img.width, max_size / logo_img.height)
            if ratio < 1.0:
                new_w = max(1, int(logo_img.width * ratio))
                new_h = max(1, int(logo_img.height * ratio))
                logo_img = logo_img.resize((new_w, new_h), Image.LANCZOS)
            logo_opacity = max(0, min(100, int(logo.get("opacity", 80)))) / 100.0
            if logo_opacity < 1.0:
                alpha = logo_img.split()[3]
                alpha = alpha.point(lambda p: int(p * logo_opacity))
                logo_img.putalpha(alpha)
            l_margin = int(logo.get("margin", 16))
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


def render_watermark_sprite(watermark: dict) -> "Image.Image | None":
    """The watermark text alone on a tight transparent canvas (shadow included),
    for FFmpeg to move across the frame. None when there is no text."""
    if not (watermark.get("enabled") and watermark.get("text")):
        return None
    from PIL import Image, ImageDraw

    wm_text = str(watermark["text"])[:200]
    font_size = int(watermark.get("font_size", 28))
    font = _load_font(watermark.get("font_path") or None, font_size)
    opacity = max(0, min(100, int(watermark.get("opacity", 80)))) / 100.0
    color = _hex_to_rgb(watermark.get("text_color", "#FFFFFF"))
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    try:
        left, top, right, bottom = probe.textbbox((0, 0), wm_text, font=font)
    except AttributeError:
        left, top, right, bottom = 0, 0, int(probe.textlength(wm_text, font=font)), font_size
    pad = 2  # room for the shadow offsets
    img = Image.new("RGBA", (right - left + 2 * pad, bottom - top + 2 * pad), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    x, y = pad - left, pad - top
    if watermark.get("shadow_enabled"):
        shadow_color = _hex_to_rgb(watermark.get("shadow_color", "#000000"))
        for dx in range(-2, 3):
            for dy in range(-2, 3):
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
    unit = min(width, height) / 1080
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

    watermark = (branding or {}).get("watermark") or {}
    motion = _watermark_motion(watermark)
    sprite = render_watermark_sprite(watermark) if branding and motion != "static" else None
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
        margin = int(watermark.get("margin", 16))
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
                   background_path: str | None = None) -> bool:
    """True khi thumbnail chưa tồn tại hoặc nền đang dùng mới hơn thumbnail.

    ``background_path`` là file nền call sites truyền vào (ưu tiên tuyệt đối);
    không truyền thì xét đúng thứ tự resolve của ``compose_patch_overlay``:
    ảnh riêng của patch, rồi nền chung của sách, rồi ảnh mặc định. Trước đây
    hàm bỏ qua ``patch.image_path``, khiến bước so mtime kiểm tra sai file.
    """
    if not out_path.exists():
        return True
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
) -> str | None:
    """Build overlay config from legacy font_path arg and render if stale.

    ``branding`` is the resolved branding config; when provided and enabled,
    watermark/logo are applied after text layers in the resulting PNG.
    ``extra_overlays`` appends caller-supplied text layers (e.g. narrator
    credit) and forces a re-render, since their content can change while the
    background file does not.
    """
    cfg = parse_overlay_config(book.overlay_config)
    if font_path:
        for overlay in cfg.get("overlays") or [cfg]:
            if not overlay.get("font_path"):
                overlay["font_path"] = font_path
    if extra_overlays:
        cfg["overlays"] = [*(cfg.get("overlays") or []), *extra_overlays]
        force = True
    if _resolve_background(book, background_path, patch) is None:
        return None
    output = Path(out_path) if out_path else get_patch_overlay_path(book.id, patch.patch_index)
    if force or needs_rerender(book, patch, output, background_path):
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
    import hashlib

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
        return ensure_patch_overlay(book, patch, font_path, branding=branding, force=force)
    output = get_patch_vault_thumbnail_path(book.id, patch.patch_index, source)
    return ensure_patch_overlay(
        book, patch, font_path, background_path=str(source), out_path=str(output),
        force=force, branding=branding,
    )
