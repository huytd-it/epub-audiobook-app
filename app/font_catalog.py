"""Danh mục font đi kèm dự án (frontend/public/fonts).

Font Google tải bằng scripts/fetch_google_fonts.py nằm ở đây cạnh các font
bundle sẵn. Cùng một thư mục phục vụ ba nơi:
- text overlay / thumbnail (PIL) chọn font theo đường dẫn file,
- phụ đề (libass) tìm font theo tên family, thư mục này là ``fontsdir`` của
  filter 'subtitles' (font Windows vẫn được tìm qua DirectWrite),
- giao diện tải font qua /fonts/<file> để xem trước đúng mặt chữ.
"""
from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

BUNDLED_FONT_DIR = Path(__file__).resolve().parent.parent / "frontend" / "public" / "fonts"
FONT_PATTERNS = ("*.ttf", "*.otf")

# Tên style trong name table -> font-weight CSS; style lạ coi như 400.
_STYLE_WEIGHTS = {
    "thin": 100, "extralight": 200, "light": 300, "regular": 400, "medium": 500,
    "semibold": 600, "bold": 700, "extrabold": 800, "black": 900,
}


def _style_weight(family: str, style: str) -> int:
    """Google đặt một số weight thành family riêng ('Be Vietnam Pro Black' /
    'Regular'); đọc cả hậu tố của family để vẫn ra đúng độ đậm."""
    key = style.replace(" ", "").replace("Italic", "").lower() or "regular"
    weight = _STYLE_WEIGHTS.get(key, 400)
    if weight == 400:
        tail = family.rsplit(" ", 1)[-1].lower()
        weight = _STYLE_WEIGHTS.get(tail, 400)
    return weight


def _dir_stamp() -> tuple:
    try:
        return tuple(sorted((p.name, p.stat().st_mtime_ns)
                            for pattern in FONT_PATTERNS for p in BUNDLED_FONT_DIR.glob(pattern)))
    except OSError:
        return ()


@lru_cache(maxsize=4)
def _scan(stamp: tuple) -> tuple[dict, ...]:
    from PIL import ImageFont

    fonts = []
    for name, _ in stamp:
        path = BUNDLED_FONT_DIR / name
        try:
            family, style = ImageFont.truetype(str(path), 24).getname()
        except OSError:
            logger.warning("font_catalog: không đọc được font %s", path)
            continue
        family, style = family or path.stem, style or "Regular"
        label = family if style == "Regular" else f"{family} {style}"
        fonts.append({
            "file": name,
            "path": str(path),
            "family": family,
            "style": style,
            "weight": _style_weight(family, style),
            "name": label,
            "url": f"/fonts/{name}",
        })
    return tuple(sorted(fonts, key=lambda f: (f["family"].lower(), f["weight"])))


def bundled_fonts() -> list[dict]:
    """Mọi font bundle đọc được, sắp theo family rồi độ đậm."""
    return [dict(font) for font in _scan(_dir_stamp())]


def bundled_families() -> list[str]:
    """Tên family (libass tìm theo tên này) của font bundle, không trùng."""
    return list(dict.fromkeys(font["family"] for font in bundled_fonts()))


def bundled_font_file(filename: str) -> Path | None:
    """File font bundle theo tên, chặn mọi đường dẫn thoát khỏi thư mục."""
    candidate = (BUNDLED_FONT_DIR / filename).resolve()
    if candidate.parent != BUNDLED_FONT_DIR or candidate.suffix.lower() not in {".ttf", ".otf"}:
        return None
    return candidate if candidate.is_file() else None