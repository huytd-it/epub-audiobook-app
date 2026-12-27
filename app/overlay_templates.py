"""Mẫu lớp chữ cho thumbnail từng tập và bìa podcast.

Mẫu nằm trong bảng ``overlay_template``: trang /overlay-templates sửa trực tiếp, tab
Thumbnail của sách chỉ chép các lớp ra dùng, nên sửa hay xóa mẫu không đụng tới sách
đã áp. Mẫu gốc nằm ở ``app/assets/overlay_templates.json``; dòng trong bảng để trống
``layers_json`` cho tới khi người dùng sửa, nên cập nhật file là mẫu gốc đổi theo. Mẫu gốc
bị xóa chỉ được đánh dấu ``deleted`` để không tự quay lại và khôi phục được.

Một lớp có cùng các trường với ``overlay_config.overlays`` (xem image_overlay), khoá nào
bỏ trống thì lấy mặc định. Font bundle lưu bằng tên file để mẫu chạy được trên máy khác.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from app import font_catalog, image_overlay

if TYPE_CHECKING:
    from PIL import Image

SCHEMA = """
CREATE TABLE IF NOT EXISTS overlay_template (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    builtin_key         TEXT UNIQUE,
    name                TEXT NOT NULL,
    tone                TEXT NOT NULL DEFAULT '',
    layers_json         TEXT,
    podcast_layers_json TEXT,
    deleted             INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
"""

_SEED_FILE = Path(__file__).parent / "assets" / "overlay_templates.json"
MAX_LAYERS = 12
THUMBNAIL_SIZE = (1280, 720)
PODCAST_SIZE = 720

# Giá trị mẫu để xem trước khi chưa gắn với sách nào.
SAMPLE_VALUES = {
    "episode": "001", "patch_index": "0", "patch_name": "Mở đầu",
    "chapter": "1-10", "chapter_start": "1", "chapter_end": "10",
}
SAMPLE_TITLE = "Kiếm Đạo Độc Tôn"

_LAYER_DEFAULTS = {key: value for key, value in image_overlay.DEFAULT_OVERLAY_CONFIG.items()
                   if key not in image_overlay._BOOK_LEVEL_KEYS}
_NESTED_KEYS = {
    "shadow": set(_LAYER_DEFAULTS["shadow"]),
    "glow": {"blur", "color", "color2"},
    "box": set(_LAYER_DEFAULTS["box"]) | {"border", "inner", "gradient"},
}
_CHOICES = {
    "position": ("top", "center", "bottom"),
    "alignment": ("left", "center", "right"),
    "text_transform": ("none", "uppercase", "lowercase", "titlecase"),
}
_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


class TemplateError(ValueError):
    """Mẫu không hợp lệ; nội dung lỗi hiện thẳng cho người dùng."""


# --- Lớp chữ ---------------------------------------------------------------

def _font_index() -> dict[str, str]:
    """Tra font theo đường dẫn hoặc theo tên file."""
    paths = [font["path"] for font in image_overlay.list_overlay_fonts()]
    return {Path(path).name.lower(): path for path in reversed(paths)} | {path.lower(): path for path in paths}


def _portable_font(path: str) -> str:
    return Path(path).name if path and Path(path).parent == font_catalog.BUNDLED_FONT_DIR else path


def normalize_layers(raw: list, fonts: dict[str, str] | None = None) -> list[dict]:
    """Điền mặc định và giới hạn giá trị. Bỏ ``shadow``/``box`` nghĩa là không có;
    font không còn trên máy thì về font mặc định."""
    fonts = _font_index() if fonts is None else fonts
    layers = []
    for layer in [item for item in raw if isinstance(item, dict)][:MAX_LAYERS]:
        font = fonts.get(str(layer.get("font_path") or "").lower(), "")
        box = {"enabled": True, **layer["box"]} if isinstance(layer.get("box"), dict) else {"enabled": False}
        layers.append(image_overlay.clean_overlay_layer(
            {"shadow": {"enabled": False, "offset": 0}, **layer, "box": box, "font_path": font}, {font}))
    return layers


def _color_problems(value, where: str) -> list[str]:
    """Mọi khoá màu trong lớp phải là #RRGGBB, vì màu sai làm hỏng lúc vẽ ảnh."""
    problems = []
    for key, item in value.items():
        if isinstance(item, dict):
            problems += _color_problems(item, f"{where}.{key}")
        elif key in ("stops", "gradient_stops"):
            colors = item if isinstance(item, list) else [item]
            problems += [f"{where}.{key}: màu {color!r} phải có dạng #RRGGBB" for color in colors
                         if not _HEX_COLOR.fullmatch(str(color))]
        elif "color" in key and item not in (None, "") and not _HEX_COLOR.fullmatch(str(item)):
            problems.append(f"{where}.{key}: màu {item!r} phải có dạng #RRGGBB")
    return problems


def _range_problems(raw: dict, clean: dict, where: str) -> list[str]:
    problems = []
    for key, value in raw.items():
        limit = clean.get(key)
        if isinstance(value, dict) and isinstance(limit, dict):
            problems += _range_problems(value, limit, f"{where}.{key}")
        elif isinstance(value, (int, float)) and not isinstance(value, bool) and limit is not None and value != limit:
            problems.append(f"{where}.{key}: {value} không hợp lệ, giá trị gần nhất là {limit}")
    return problems


def clean_layers(raw, label: str = "Lớp", fonts: dict[str, str] | None = None) -> list[dict]:
    """Như ``normalize_layers`` nhưng báo lỗi thay vì âm thầm sửa. Raise ``TemplateError``."""
    if not isinstance(raw, list) or not raw:
        raise TemplateError(f"{label}: cần ít nhất một lớp chữ")
    if len(raw) > MAX_LAYERS:
        raise TemplateError(f"{label}: tối đa {MAX_LAYERS} lớp")
    fonts = _font_index() if fonts is None else fonts
    problems: list[str] = []
    for index, layer in enumerate(raw, 1):
        where = f"{label} {index}"
        if not isinstance(layer, dict):
            raise TemplateError(f"{where}: phải là một object")
        if not str(layer.get("text") or "").strip():
            problems.append(f"{where}: chưa có nội dung")
        problems += [f"{where}: không có trường {key!r}" for key in layer if key not in _LAYER_DEFAULTS]
        for name, allowed in _NESTED_KEYS.items():
            if isinstance(layer.get(name), dict):
                problems += [f"{where}.{name}: không có trường {key!r}" for key in layer[name] if key not in allowed]
        problems += [f"{where}.{key}: phải là một trong {', '.join(allowed)}"
                     for key, allowed in _CHOICES.items() if key in layer and layer[key] not in allowed]
        font = str(layer.get("font_path") or "")
        if font and font.lower() not in fonts:
            problems.append(f"{where}.font_path: không có font {font!r}")
        problems += _color_problems(layer, where)
    if not problems:
        layers = normalize_layers(raw, fonts)
        for index, (layer, clean) in enumerate(zip(raw, layers), 1):
            problems += _range_problems(layer, clean, f"{label} {index}")
    if problems:
        raise TemplateError("; ".join(problems))
    return layers


def podcast_layers_from(layers: list[dict]) -> list[dict]:
    """Bìa podcast suy từ thumbnail: nhãn "Sách nói" theo kiểu lớp số tập, rồi tên sách.

    Bìa đại diện cả sách nên không có số tập, số chương. Khung vuông hẹp hơn 16:9 nên tựa
    đề xuống nhiều dòng: thu chữ lại và chừa đủ lề hai bên khung nền.
    """
    label = next((layer for layer in layers if "{episode}" in layer["text"]), None)
    title = next((layer for layer in layers if "{book_title}" in layer["text"]), None)
    if title is None:
        title = {**next((layer for layer in layers if layer is not label), layers[-1]), "text": "{book_title}"}
    box = title["box"]
    sides = 2 * (title["margin"] + (box["padding_x"] if box["enabled"] else 0))
    centered = {"offset_x": 0, "offset_y": 0}
    return [
        *([{**label, **centered, "text": "Sách nói"}] if label else []),
        {**title, **centered,
         "font_size": max(12, int(title["font_size"] * 0.84 + 0.5)),
         "max_width": max(20, int(100 - sides / image_overlay.REFERENCE_SHORT_SIDE * 100))},
    ]


def fill_sample(text: str, book_title: str = SAMPLE_TITLE) -> str:
    for key, value in {**SAMPLE_VALUES, "book_title": book_title}.items():
        text = text.replace("{" + key + "}", value)
    return text


def render_sample(layers: list[dict], *, square: bool = False, background: str | Path | None = None,
                  book_title: str = SAMPLE_TITLE) -> tuple["Image.Image", list[tuple[int, int, int, int]]]:
    """Vẽ mẫu lên ảnh nền bằng đúng bộ vẽ thumbnail. Trả ảnh và khung (x, y, w, h) từng lớp."""
    from PIL import Image, ImageOps

    from app.config import settings

    with Image.open(str(background or settings.default_background_image)) as source:
        image = ImageOps.fit(source.convert("RGB"), (PODCAST_SIZE, PODCAST_SIZE) if square else THUMBNAIL_SIZE)
    rects = []
    for layer in layers:
        lines = image_overlay.build_overlay_lines(image, fill_sample(layer["text"], book_title), layer)
        image, rect = image_overlay.render_overlay_with_rect(image, lines, layer)
        rects.append(rect)
    return image, rects


# --- Lưu trữ ---------------------------------------------------------------

@lru_cache(maxsize=1)
def _seeds() -> dict[str, dict]:
    return {seed["key"]: seed for seed in json.loads(_SEED_FILE.read_text(encoding="utf-8"))}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dump(layers: list[dict] | None) -> str | None:
    if layers is None:
        return None
    return json.dumps([{**layer, "font_path": _portable_font(layer.get("font_path") or "")} for layer in layers],
                      ensure_ascii=False)


def init_schema(conn: sqlite3.Connection) -> None:
    """Tạo bảng và thêm các mẫu gốc chưa có trong bảng."""
    conn.executescript(SCHEMA)
    known = {row[0] for row in conn.execute("SELECT builtin_key FROM overlay_template")}
    fresh = [seed for key, seed in _seeds().items() if key not in known]
    if fresh:
        now = _now()
        conn.executemany(
            "INSERT OR IGNORE INTO overlay_template (builtin_key, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
            [(seed["key"], seed["name"], now, now) for seed in fresh])
        conn.commit()


def _template(row: sqlite3.Row, fonts: dict[str, str]) -> dict:
    seed = _seeds().get(row["builtin_key"] or "")
    if row["layers_json"] is None:
        # Mẫu gốc chưa sửa; seed rỗng khi bản app này không còn mẫu đó.
        source = seed or {"name": row["name"], "tone": "", "layers": [{"text": "{book_title}"}]}
        podcast = source.get("podcast_layers")
    else:
        source = {"name": row["name"], "tone": row["tone"], "layers": json.loads(row["layers_json"])}
        podcast = json.loads(row["podcast_layers_json"]) if row["podcast_layers_json"] else None
    layers = normalize_layers(source["layers"], fonts)
    return {
        "id": row["id"],
        "name": source["name"],
        "tone": source["tone"],
        "builtin": seed is not None,
        "modified": seed is not None and row["layers_json"] is not None,
        "layers": layers,
        "podcast_layers": podcast_layers_from(layers) if podcast is None else normalize_layers(podcast, fonts),
        # False: bìa podcast tự suy từ các lớp thumbnail.
        "podcast_custom": podcast is not None,
        "updated_at": row["updated_at"],
    }


def list_templates(conn: sqlite3.Connection) -> list[dict]:
    """Mẫu tự tạo mới nhất đứng đầu, sau đó tới mẫu gốc theo thứ tự có sẵn."""
    fonts = _font_index()
    rows = conn.execute("SELECT * FROM overlay_template WHERE NOT deleted "
                        "ORDER BY builtin_key IS NOT NULL, builtin_key, id DESC")
    return [_template(row, fonts) for row in rows.fetchall()]


def get_template(conn: sqlite3.Connection, template_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM overlay_template WHERE id = ? AND NOT deleted", (template_id,)).fetchone()
    return _template(row, _font_index()) if row else None


def missing_builtin(conn: sqlite3.Connection) -> int:
    """Số mẫu gốc đã bị xóa."""
    return conn.execute("SELECT COUNT(*) FROM overlay_template WHERE deleted").fetchone()[0]


def save_template(conn: sqlite3.Connection, *, name: str, layers: list, tone: str = "",
                  podcast_layers: list | None = None, template_id: int | None = None) -> dict:
    """Tạo mẫu, hoặc thay toàn bộ nội dung mẫu ``template_id``. Raise ``TemplateError``."""
    name, tone = " ".join(str(name or "").split())[:80], " ".join(str(tone or "").split())[:200]
    if not name:
        raise TemplateError("Chưa đặt tên mẫu")
    for other in list_templates(conn):
        if other["id"] != template_id and other["name"].casefold() == name.casefold():
            raise TemplateError(f'Đã có mẫu tên "{other["name"]}" (id {other["id"]})')
    fonts = _font_index()
    values = (name, tone, _dump(clean_layers(layers, "Lớp", fonts)),
              _dump(None if podcast_layers is None else clean_layers(podcast_layers, "Lớp bìa podcast", fonts)), _now())
    if template_id is None:
        template_id = conn.execute(
            "INSERT INTO overlay_template (name, tone, layers_json, podcast_layers_json, updated_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)", (*values, values[-1])).lastrowid
    elif not conn.execute(
            "UPDATE overlay_template SET name = ?, tone = ?, layers_json = ?, podcast_layers_json = ?, updated_at = ? "
            "WHERE id = ? AND NOT deleted", (*values, template_id)).rowcount:
        raise LookupError(template_id)
    conn.commit()
    return get_template(conn, template_id)


def delete_template(conn: sqlite3.Connection, template_id: int) -> bool:
    """Xóa mẫu tự tạo; mẫu gốc thì ẩn đi và bỏ phần đã sửa."""
    deleted = conn.execute("DELETE FROM overlay_template WHERE id = ? AND builtin_key IS NULL", (template_id,)).rowcount
    hidden = conn.execute(
        "UPDATE overlay_template SET deleted = 1, layers_json = NULL, podcast_layers_json = NULL, updated_at = ? "
        "WHERE id = ? AND NOT deleted", (_now(), template_id)).rowcount
    conn.commit()
    return bool(deleted or hidden)


def reset_template(conn: sqlite3.Connection, template_id: int) -> dict:
    """Đưa một mẫu gốc đã sửa về nội dung ban đầu."""
    row = conn.execute("SELECT builtin_key FROM overlay_template WHERE id = ? AND NOT deleted", (template_id,)).fetchone()
    if row is None:
        raise LookupError(template_id)
    if row["builtin_key"] not in _seeds():
        raise TemplateError("Mẫu này không phải mẫu gốc")
    conn.execute(
        "UPDATE overlay_template SET layers_json = NULL, podcast_layers_json = NULL, updated_at = ? WHERE id = ?",
        (_now(), template_id))
    conn.commit()
    return get_template(conn, template_id)


def restore_builtin(conn: sqlite3.Connection) -> int:
    """Hiện lại các mẫu gốc đã xóa, giữ nguyên mẫu gốc đang có."""
    restored = conn.execute("UPDATE overlay_template SET deleted = 0 WHERE deleted").rowcount
    conn.commit()
    return restored