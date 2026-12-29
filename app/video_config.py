"""Validation and persistence helpers for shared book video configuration."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from app import repository

VIDEO_DEFAULTS = {
    "background_type": "media",
    "backgrounds": [],
    # Sub folders of the media library; every image/video inside is used.
    "background_folders": [],
    "background_mode": "sequential",
    "gameplay": {
        "selection_mode": "single",
        "game_id": "snake_arena",
        "game_ids": ["snake_arena", "brick_stack"],
        "preset": "calm",
    },
    "image_duration_seconds": 15,
    # Background music placement: the track plays under the last N seconds of
    # every chapter instead of looping under the voice for the whole patch.
    # See app/music_bed.py.
    "music_chapter_end_seconds": 15,
    "music_random_start": False,
    "music_fade_enabled": True,
    "codec": "libx264",
    "audio_bitrate": "320k",
    # CRF 20 is visually transparent for 1080p audiobook artwork/gameplay while
    # avoiding the very large files produced by near-lossless CRF 18.
    "quality": 20,
    "concurrency": 3,
    "crossfade_enabled": False,
    "crossfade_seconds": 1,
    "ken_burns_enabled": False,
    "progress_bar_enabled": False,
    "waveform_enabled": False,
    "waveform_style": "line",
    "waveform_color": "#ffffff",
    "waveform_position": "bottom",
    "waveform_height": 120,
    "waveform_opacity": 0.85,
    "waveform_layout": "horizontal",
    "waveform_background_color": "#050816",
    "waveform_background_opacity": 0.55,
    "resolution": "1920x1080",
    "fps": 30,
    "image_animation": "none",
    "fit_mode": "auto",
    "subtitle_enabled": False,
    "subtitle_font_size": 60,
    "subtitle_font_family": "Segoe UI",
    "subtitle_color": "#ffffff",
    "subtitle_position": "bottom",
    "subtitle_background_enabled": True,
    "subtitle_background_color": "#000000",
    "subtitle_background_opacity": 0.6,
    # Khoảng đệm (đơn vị PlayRes 1920x1080) giữa chữ và mép khung nền.
    "subtitle_background_padding": 16,
    # Tự động thêm text overlay tên giọng đọc + TTS model dưới mỗi khung hình.
    "narrator_credit_enabled": False,
    # Ảnh gốc của sách/patch (chưa vẽ chữ, logo) làm nền tĩnh, ảnh/video nền đặt lên trên như một tấm
    # card nghiêng. Góc nghiêng + chiều rộng ngẫu nhiên theo từng patch (cố định
    # suốt một video), chiều rộng nằm trong khoảng min-max (% chiều rộng khung).
    # Có thể tắt độ nghiêng và chỉnh vị trí tâm card (% khung hình, 50 = giữa).
    "background_card_enabled": True,
    "background_card_width_min": 70,
    "background_card_width_max": 80,
    "background_card_tilt_enabled": True,
    "background_card_x": 50,
    "background_card_y": 50,
    # Các lớp chữ đè lên toàn bộ video (xem VIDEO_TEXT_OVERLAY_DEFAULTS).
    "video_text_overlays": [],
}

BACKGROUND_CARD_WIDTH_RANGE = (30, 100)

VIDEO_TEXT_OVERLAY_MAX = 6
# Một lớp chữ trên video. x/y là vị trí (%) của điểm neo trong khung hình; điểm
# neo là tâm chữ theo chiều dọc và mép trái/giữa/phải theo align. Text hỗ trợ
# placeholder giống thumbnail: {book_title} {patch_name} {episode} {chapter}...
VIDEO_TEXT_OVERLAY_DEFAULTS = {
    "enabled": True,
    "text": "{book_title}",
    "font_path": "",
    "font_size": 48,
    "color": "#ffffff",
    "opacity": 100,
    "x": 50,
    "y": 8,
    "align": "center",
    "max_width": 80,
    "stroke_width": 2,
    "stroke_color": "#000000",
    "box_enabled": False,
    "box_color": "#000000",
    "box_opacity": 50,
    "box_padding": 16,
}
_TEXT_ALIGNS = {"left", "center", "right"}
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _number_in(value, low: float, high: float, field: str, *, integer: bool = True):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{field} must be {low:g}-{high:g}")
    return int(round(value)) if integer else float(value)


def validate_text_overlays(value) -> list[dict]:
    """Chuẩn hoá danh sách lớp chữ video: bổ sung mặc định, chặn giá trị lạ."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("video_text_overlays must be a list")
    if len(value) > VIDEO_TEXT_OVERLAY_MAX:
        raise ValueError(f"at most {VIDEO_TEXT_OVERLAY_MAX} video text overlays")
    layers = []
    for raw in value:
        if not isinstance(raw, dict):
            raise ValueError("video text overlay must be an object")
        layer = {**VIDEO_TEXT_OVERLAY_DEFAULTS,
                 **{k: v for k, v in raw.items() if k in VIDEO_TEXT_OVERLAY_DEFAULTS}}
        if not isinstance(layer["enabled"], bool) or not isinstance(layer["box_enabled"], bool):
            raise ValueError("video text overlay flags must be boolean")
        if not isinstance(layer["text"], str) or len(layer["text"]) > 300:
            raise ValueError("video text overlay text must be at most 300 characters")
        if not isinstance(layer["font_path"], str) or len(layer["font_path"]) > 500:
            raise ValueError("invalid video text overlay font")
        layer["font_size"] = _number_in(layer["font_size"], 12, 240, "font_size")
        layer["opacity"] = _number_in(layer["opacity"], 0, 100, "opacity")
        layer["x"] = _number_in(layer["x"], 0, 100, "x", integer=False)
        layer["y"] = _number_in(layer["y"], 0, 100, "y", integer=False)
        layer["max_width"] = _number_in(layer["max_width"], 10, 100, "max_width")
        layer["stroke_width"] = _number_in(layer["stroke_width"], 0, 12, "stroke_width")
        layer["box_opacity"] = _number_in(layer["box_opacity"], 0, 100, "box_opacity")
        layer["box_padding"] = _number_in(layer["box_padding"], 0, 80, "box_padding")
        if layer["align"] not in _TEXT_ALIGNS:
            raise ValueError("invalid video text overlay align")
        for field in ("color", "stroke_color", "box_color"):
            if not isinstance(layer[field], str) or not _HEX_RE.match(layer[field]):
                raise ValueError(f"invalid video text overlay {field}")
        layers.append(layer)
    return layers

_LEGACY_MUSIC_KEYS = ("music_gap_only", "music_gap_min_ms", "music_gap_fade_ms")
_RESOLUTIONS = {"1920x1080", "1280x720", "854x480", "1080x1920", "1080x1080"}
VALID_FPS = {24, 30, 60}
_CODECS = {"libx264", "h264_nvenc"}
_BITRATES = {"128k", "192k", "256k", "320k"}
_ANIMATIONS = {"none", "static", "zoom-in", "zoom-out", "pan-left", "pan-right"}
# How a background that does not match the frame aspect is fitted. "auto" picks
# "blur" for portrait/square frames and "contain" for landscape ones, so a book
# switched to 9:16 stops rendering two thirds black without any extra setting.
_FIT_MODES = {"auto", "contain", "cover", "blur"}
_WAVEFORM_STYLES = {"line", "cline", "p2p", "point"}
_SUBTITLE_POSITIONS = {"top", "center", "bottom"}
# Tên font đi thẳng vào force_style của filter 'subtitles' (libass tìm theo tên
# qua DirectWrite), nên chỉ nhận ký tự an toàn: ',', ':' hay dấu nháy sẽ phá cú
# pháp filtergraph. Danh sách gợi ý nằm ở frontend; font lạ libass tự fallback.
_FONT_FAMILY_RE = re.compile(r"^[A-Za-z0-9 _-]{1,64}$")
SUBTITLE_PADDING_RANGE = (0, 80)


def validate_subtitle_style(result: dict) -> None:
    """Kiểm tra các trường kiểu phụ đề dùng chung cho video sách."""
    if result["subtitle_position"] not in _SUBTITLE_POSITIONS:
        raise ValueError("invalid subtitle position")
    if not isinstance(result["subtitle_font_size"], int) or not 20 <= result["subtitle_font_size"] <= 96:
        raise ValueError("subtitle font size must be 20-96")
    family = result.get("subtitle_font_family")
    if not isinstance(family, str) or not _FONT_FAMILY_RE.match(family.strip()):
        raise ValueError("invalid subtitle font family")
    result["subtitle_font_family"] = family.strip()
    padding = result.get("subtitle_background_padding")
    low, high = SUBTITLE_PADDING_RANGE
    if isinstance(padding, bool) or not isinstance(padding, (int, float)) or not low <= padding <= high:
        raise ValueError(f"subtitle background padding must be {low}-{high}")
    result["subtitle_background_padding"] = int(padding)


def _json_object(value) -> dict:
    if isinstance(value, dict):
        return copy.deepcopy(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return copy.deepcopy(parsed) if isinstance(parsed, dict) else {}
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}
    return {}


def validate_video_config(config: dict | None) -> dict:
    config = _json_object(config)
    result = {**copy.deepcopy(VIDEO_DEFAULTS), **config}
    if result["background_type"] not in {"media", "gameplay"}:
        raise ValueError("invalid background type")
    gameplay = result.get("gameplay")
    if not isinstance(gameplay, dict):
        raise ValueError("gameplay config must be an object")
    defaults = VIDEO_DEFAULTS["gameplay"]
    gameplay = {**defaults, **gameplay}
    if gameplay["selection_mode"] not in {"single", "rotation"}:
        raise ValueError("invalid gameplay selection mode")
    from app.gameplay_registry import get_game, migrate_game_id
    if gameplay["selection_mode"] == "single":
        gameplay["game_id"] = migrate_game_id(str(gameplay.get("game_id") or ""))
        get_game(gameplay["game_id"])
    else:
        values = gameplay.get("game_ids")
        if not isinstance(values, list) or not values or not all(isinstance(value, str) for value in values):
            raise ValueError("gameplay rotation requires game ids")
        gameplay["game_ids"] = list(dict.fromkeys(migrate_game_id(str(value)) for value in values))
        for game_id in gameplay["game_ids"]:
            get_game(game_id)
    if gameplay.get("preset") != "calm":
        raise ValueError("invalid gameplay preset")
    result["gameplay"] = gameplay
    if not isinstance(result["backgrounds"], list) or not all(isinstance(p, str) and p.strip() for p in result["backgrounds"]):
        raise ValueError("backgrounds must be a list of paths")
    result["backgrounds"] = list(dict.fromkeys(p.strip() for p in result["backgrounds"]))
    folders = result["background_folders"]
    if not isinstance(folders, list) or not all(
        isinstance(name, str) and name.strip() and name == Path(name).name for name in folders
    ):
        raise ValueError("background folders must be a list of folder names")
    result["background_folders"] = list(dict.fromkeys(folders))
    if result["background_mode"] not in {"sequential", "random"}:
        raise ValueError("invalid background mode")
    if not isinstance(result["image_duration_seconds"], (int, float)) or not 1 <= result["image_duration_seconds"] <= 600:
        raise ValueError("image duration must be 1-600 seconds")
    if result["codec"] not in _CODECS:
        raise ValueError("invalid codec")
    if result["resolution"] not in _RESOLUTIONS:
        raise ValueError("invalid resolution")
    if result["fps"] not in VALID_FPS:
        raise ValueError("invalid fps")
    if result["image_animation"] not in _ANIMATIONS:
        raise ValueError("invalid animation")
    if result["fit_mode"] not in _FIT_MODES:
        raise ValueError("invalid fit mode")
    if result["audio_bitrate"] not in _BITRATES:
        raise ValueError("invalid audio bitrate")
    # The silence-gap mode was replaced by chapter-end placement; drop its keys
    # so stored configs stop carrying them.
    for legacy in _LEGACY_MUSIC_KEYS:
        result.pop(legacy, None)
    seconds = result["music_chapter_end_seconds"]
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 1 <= seconds <= 300:
        raise ValueError("music_chapter_end_seconds must be 1-300 seconds")
    result["music_chapter_end_seconds"] = int(seconds)
    if not isinstance(result["music_random_start"], bool) or not isinstance(result["music_fade_enabled"], bool):
        raise ValueError("music flags must be boolean")
    if not isinstance(result["quality"], int) or not 18 <= result["quality"] <= 28:
        raise ValueError("quality must be 18-28")
    if not isinstance(result["concurrency"], int) or result["concurrency"] not in {1, 2, 3, 4, 6, 8}:
        raise ValueError("invalid concurrency")
    result.pop("bg_video_variation_enabled", None)
    if not isinstance(result["crossfade_enabled"], bool) or not isinstance(result["ken_burns_enabled"], bool) or not isinstance(result["progress_bar_enabled"], bool) or not isinstance(result["waveform_enabled"], bool) or not isinstance(result["subtitle_enabled"], bool) or not isinstance(result["narrator_credit_enabled"], bool) or not isinstance(result["subtitle_background_enabled"], bool):
        raise ValueError("enhancement flags must be boolean")
    if not isinstance(result["crossfade_seconds"], (int, float)) or not 0 <= result["crossfade_seconds"] <= 3:
        raise ValueError("crossfade must be 0-3 seconds")
    for field in ("intro_voice", "outro_voice"):
        result.pop(field, None)
    if result["waveform_style"] not in _WAVEFORM_STYLES:
        raise ValueError("invalid waveform style")
    if result["waveform_position"] not in {"top", "center", "bottom"}:
        raise ValueError("invalid waveform position")
    if result["waveform_layout"] not in {"horizontal", "vertical", "circular"}:
        raise ValueError("invalid waveform layout")
    validate_subtitle_style(result)
    if not isinstance(result["subtitle_background_opacity"], (int, float)) or not 0 <= result["subtitle_background_opacity"] <= 1:
        raise ValueError("subtitle background opacity must be 0-1")
    for field in ("waveform_color", "waveform_background_color", "subtitle_color", "subtitle_background_color"):
        color = result[field]
        if not isinstance(color, str) or len(color) != 7 or not color.startswith("#"):
            raise ValueError(f"invalid {field}")
        try:
            int(color[1:], 16)
        except ValueError as exc:
            raise ValueError(f"invalid {field}") from exc
    if not isinstance(result["waveform_height"], int) or not 40 <= result["waveform_height"] <= 400:
        raise ValueError("waveform height must be 40-400")
    if not isinstance(result["waveform_opacity"], (int, float)) or not 0.1 <= result["waveform_opacity"] <= 1:
        raise ValueError("waveform opacity must be 0.1-1")
    if not isinstance(result["waveform_background_opacity"], (int, float)) or not 0 <= result["waveform_background_opacity"] <= 1:
        raise ValueError("waveform background opacity must be 0-1")
    if not isinstance(result["background_card_enabled"], bool):
        raise ValueError("background_card_enabled must be boolean")
    low, high = BACKGROUND_CARD_WIDTH_RANGE
    card_min = _number_in(result["background_card_width_min"], low, high, "background_card_width_min")
    card_max = _number_in(result["background_card_width_max"], low, high, "background_card_width_max")
    if card_min > card_max:
        raise ValueError("background card min width must not exceed max width")
    result["background_card_width_min"], result["background_card_width_max"] = card_min, card_max
    if not isinstance(result["background_card_tilt_enabled"], bool):
        raise ValueError("background_card_tilt_enabled must be boolean")
    result["background_card_x"] = _number_in(result["background_card_x"], 0, 100, "background_card_x")
    result["background_card_y"] = _number_in(result["background_card_y"], 0, 100, "background_card_y")
    result["video_text_overlays"] = validate_text_overlays(result["video_text_overlays"])
    return result


def get_book_video_config(conn, book) -> dict:
    raw = _json_object(book.automation_config)
    video = validate_video_config(raw.get("video", {}))
    # Fill from book table columns as they are the source of truth
    video["resolution"] = book.video_resolution if book.video_resolution in _RESOLUTIONS else "1920x1080"
    video["fps"] = book.video_fps if book.video_fps in VALID_FPS else 30
    video["image_animation"] = book.default_image_animation if book.default_image_animation in _ANIMATIONS else "none"
    return video


def save_book_video_config(conn, book_id: int, config: dict) -> dict:
    video = validate_video_config(config)
    row = conn.execute("SELECT video_resolution, video_fps, default_image_animation FROM book WHERE id = ?", (book_id,)).fetchone()
    video["resolution"] = config.get("resolution") or (row[0] if row else "1920x1080")
    video["fps"] = config.get("fps") or (row[1] if row else 30)
    video["image_animation"] = config.get("image_animation") or (row[2] if row else "none")
    row = conn.execute("SELECT automation_config FROM book WHERE id = ?", (book_id,)).fetchone()
    raw = _json_object(row[0] if row else None)
    stored = {key: value for key, value in video.items() if key not in {"resolution", "fps", "image_animation"}}
    raw["video"] = stored
    conn.execute(
        """UPDATE book SET automation_config = ?, video_resolution = ?, video_fps = ?,
           default_image_animation = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
        (json.dumps(raw), video["resolution"], video["fps"], video["image_animation"], book_id),
    )
    conn.commit()
    from app.production_defaults import set_book_group_mode_db
    set_book_group_mode_db(conn, book_id, "video", "custom")
    return video


def validate_media_path(path: str, allowed_dir: str | Path) -> str:
    candidate = Path(path).resolve()
    root = Path(allowed_dir).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError("media path is outside the allowed library")
    if not candidate.is_file():
        raise ValueError("media file not found")
    return str(candidate)
