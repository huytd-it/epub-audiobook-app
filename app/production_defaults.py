"""Global production defaults and per-book inherit/custom resolution.

Global settings live in the single-row ``automation_settings`` table (id=1) and
group the same four blocks a book has: ``audio``, ``normalization``, ``video``
and ``youtube``.

A book inherits each group from the global defaults, or carries its own settings
(custom). The mode is stored in ``book.automation_config["inherit"]`` — a dict of
group -> bool, where True means inherit. The key is consulted first; books
written before this feature have no ``inherit`` key, and the fallback is
conservative so their behavior never changes:

* a stored per-group section (``{"video": {...}}``) marks that group custom;
* any stored section at all marks every group custom (a legacy book);
* non-default book columns (tts_*, normalize_*, video_*) mark the matching
  group custom, since legacy saves wrote only columns;
* a book with nothing stored (a fresh upload) inherits the global defaults.

Global changes therefore apply live to inherited books: every resolution reads
the ``automation_settings`` row at call time, so the next render/metadata run
picks the new values. Jobs already enqueued keep their frozen snapshots.
"""
from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path

from app import audio_merge
from app.audio_finish import DEFAULT_FINISH, validate_finish
from app.config import settings
from app.normalization import NormalizationOptions

GROUPS = ("audio", "normalization", "video", "youtube", "branding", "intro", "kaggle")

DEFAULT_INTRO_CONFIG = {
    "channel_name": "",
    "intro_enabled": True,
    "intro_template": "Chào mừng đến với kênh {channel_name}, mời bạn nghe {book_title} - từ chương {chapter_start} tới chương {chapter_end}",
    "cta_enabled": True,
    "cta_template": "Nếu yêu thích {book_title}, hãy đăng ký kênh {channel_name} để không bỏ lỡ chương tiếp theo",
    "cta_max_per_patch": 1,
}
_LEGACY_INTRO_TEMPLATE = "Chào mừng đến với kênh {channel_name}, mời bạn nghe {book_title} - {chapter_title}"

# Global audio defaults: the production default engine is settings.tts_engine, the
# same value the save route and the bulk queue treat as the canonical default.
DEFAULT_AUDIO_CONFIG = {
    "model_id": settings.tts_engine,
    "voice_id": "",
    # Giọng thứ hai, chỉ dùng cho các chunk hội thoại. Trống = đọc toàn bộ bằng
    # voice_id như trước (xem app/chunker.py, kind="dialogue").
    "dialogue_voice_id": "",
    "max_chars": settings.tts_max_chars,
    "with_effects": False,
    "tts_options": {},
    # Silence stitched between chunks when a patch is merged. The chapter value
    # is the beat between two chapters inside one patch - long enough to read as
    # a break, and where the chapter-end music fades out (app/music_bed.py).
    "chunk_pause_ms": audio_merge.DEFAULT_CHUNK_PAUSE_MS,
    "chapter_pause_ms": audio_merge.DEFAULT_CHAPTER_PAUSE_MS,
    # Nền ồn liên tục + nhịp nghỉ tự nhiên, áp lúc ghép patch (app/audio_finish.py).
    **DEFAULT_FINISH,
}

MIN_PAUSE_MS = 0
MAX_PAUSE_MS = 30000

# Export Colab / Kaggle (managed Kaggle CLI batches). These settings drive the
# ExportPanel form on the book page and the kaggle_tts export route.
DEFAULT_KAGGLE_CONFIG = {
    "model_id": "omnivoice",
    "voice_id": "",
    "max_chars": 1200,
    "with_effects": False,
    "auto_create_video": True,
    "auto_upload_youtube": False,
    # 0 = let the backend pick an idle Kaggle account.
    "kaggle_account_id": 0,
}

# The CUSTOM audio fallback at book level (a custom book with NULL tts columns)
# stays "edge-tts" — the value GET /books/{id}/audio-settings always exposed.
CUSTOM_AUDIO_FALLBACK_MODEL = "edge-tts"

DEFAULT_NORMALIZATION_CONFIG = {
    "numbers": True,
    "junk": True,
    "spellcheck": True,
    "dictionary": False,
    "transliteration": False,
}

# Branding defaults for text watermark and logo overlay on thumbnails, podcast
# covers, and generated videos.
DEFAULT_BRANDING_CONFIG = {
    "watermark": {
        "enabled": False,
        "text": "",
        "position": "bottom-right",  # top-left | top-right | bottom-left | bottom-right | center
        "font_size": 28,
        "text_color": "#FFFFFF",
        "opacity": 80,       # 0-100
        "margin": 16,
        "shadow_enabled": True,
        "shadow_color": "#000000",
        # Video only: static | scroll (left -> right, looping) | random (jumps
        # to a new spot every motion_seconds). Thumbnails always stay static.
        "motion": "static",
        "motion_seconds": 20,  # one scroll pass / one random hop, 3-600
    },
    "logo": {
        "enabled": False,
        "path": "",
        "position": "bottom-right",  # top-left | top-right | bottom-left | bottom-right | center
        "size": 80,          # max width/height in px
        "opacity": 80,       # 0-100
        "margin": 16,
    },
    # Full-canvas decorative frame (transparent PNG) picked from the background
    # library; stretched to the output size and drawn beneath watermark/logo.
    "frame": {
        "enabled": False,
        "path": "",
        "opacity": 100,      # 0-100
    },
    # Per-target overrides for whether branding is applied. When a target
    # inherits branding, it inherits from global defaults; this lets a user
    # disable branding on podcast covers while keeping it on thumbnails.
    "targets": {
        "thumbnail": True,
        "podcast": True,
        "video": True,
    },
}

_BRANDING_POSITIONS = {"top-left", "top-right", "bottom-left", "bottom-right", "center"}
_WATERMARK_MOTIONS = {"static", "scroll", "random"}

_TABLE = "automation_settings"
_SINGLE_ROW = "automation_settings WHERE id = 1"


def _json_object(value, default):
    try:
        parsed = json.loads(value or "{}") if isinstance(value, str) else value
    except (TypeError, ValueError, json.JSONDecodeError):
        return copy.deepcopy(default)
    return copy.deepcopy(parsed) if isinstance(parsed, dict) else copy.deepcopy(default)


def _flag(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "on", "yes", "y"}:
            return True
        if lowered in {"0", "false", "off", "no", "n"}:
            return False
    return default


def validate_pause_ms(value, default: int) -> int:
    """Clamp a pause setting, falling back to the default for anything unusable.

    A bad pause must never fail a save: the worst case is a silence of the wrong
    length, and refusing the whole audio config over it would block the fields
    next to it."""
    if value is None or value == "":
        return default
    try:
        parsed = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(MIN_PAUSE_MS, min(MAX_PAUSE_MS, parsed))


def validate_audio_config(config) -> dict:
    if not isinstance(config, dict):
        raise ValueError("audio config must be an object")
    model_id = str(config.get("model_id") or settings.tts_engine).strip()
    voice_id = str(config.get("voice_id") or "").strip()
    dialogue_voice_id = str(config.get("dialogue_voice_id") or "").strip()
    raw_max = config.get("max_chars", settings.tts_max_chars)
    try:
        max_chars = max(0, int(raw_max))
    except (TypeError, ValueError) as exc:
        raise ValueError("max_chars must be a non-negative integer") from exc
    from app.tts_engine import normalize_tts_options, resolve_engine_id
    try:
        model_id = resolve_engine_id(model_id)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc
    return {
        "model_id": model_id,
        "voice_id": voice_id,
        "dialogue_voice_id": dialogue_voice_id,
        "max_chars": max_chars,
        "with_effects": _flag(config.get("with_effects", False), False),
        "tts_options": normalize_tts_options(model_id, config.get("tts_options")),
        "chunk_pause_ms": validate_pause_ms(config.get("chunk_pause_ms"), audio_merge.DEFAULT_CHUNK_PAUSE_MS),
        "chapter_pause_ms": validate_pause_ms(config.get("chapter_pause_ms"), audio_merge.DEFAULT_CHAPTER_PAUSE_MS),
        **validate_finish(config),
    }


def validate_kaggle_config(config) -> dict:
    """Validate the Export Colab / Kaggle block (group ``kaggle``)."""
    if not isinstance(config, dict):
        raise ValueError("kaggle config must be an object")
    model_id = str(config.get("model_id") or DEFAULT_KAGGLE_CONFIG["model_id"]).strip()
    from app.tts_engine import resolve_engine_id
    try:
        model_id = resolve_engine_id(model_id)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc
    voice_id = str(config.get("voice_id") or "").strip()
    try:
        max_chars = max(0, int(config.get("max_chars", DEFAULT_KAGGLE_CONFIG["max_chars"])))
    except (TypeError, ValueError) as exc:
        raise ValueError("max_chars must be a non-negative integer") from exc
    auto_upload_youtube = _flag(config.get("auto_upload_youtube", False), False)
    auto_create_video = _flag(config.get("auto_create_video", True), True) or auto_upload_youtube
    try:
        account_id = max(0, int(config.get("kaggle_account_id") or 0))
    except (TypeError, ValueError):
        account_id = 0
    return {
        "model_id": model_id,
        "voice_id": voice_id,
        "max_chars": max_chars,
        "with_effects": _flag(config.get("with_effects", False), False),
        "auto_create_video": auto_create_video,
        "auto_upload_youtube": auto_upload_youtube,
        "kaggle_account_id": account_id,
    }


def validate_normalization_config(config) -> dict:
    if not isinstance(config, dict):
        raise ValueError("normalization config must be an object")
    return {
        "numbers": _flag(config.get("numbers", True), True),
        "junk": _flag(config.get("junk", True), True),
        "spellcheck": _flag(config.get("spellcheck", True), True),
        "dictionary": _flag(config.get("dictionary", False), False),
        "transliteration": _flag(config.get("transliteration", False), False),
        "abbreviations": _flag(config.get("abbreviations", True), True),
        "breaks": _flag(config.get("breaks", True), True),
    }


def validate_video_config(config) -> dict:
    from app.video_config import validate_video_config as _validate

    return _validate(config)


def validate_youtube_config(config) -> dict:
    from app.youtube_metadata import validate_book_youtube_config as _validate

    return _validate(config)


def validate_branding_config(config) -> dict:
    """Validate and clamp the branding configuration block."""
    if not isinstance(config, dict):
        return copy.deepcopy(DEFAULT_BRANDING_CONFIG)

    def _clamped_int(value, default: int, lo: int, hi: int) -> int:
        try:
            v = int(value)
        except (TypeError, ValueError):
            v = default
        return max(lo, min(hi, v))

    watermark_raw = config.get("watermark") if isinstance(config.get("watermark"), dict) else {}
    watermark = {
        "enabled": _flag(watermark_raw.get("enabled", False), False),
        "text": str(watermark_raw.get("text") or "")[:200],
        "position": watermark_raw.get("position") if watermark_raw.get("position") in _BRANDING_POSITIONS else "bottom-right",
        "font_size": _clamped_int(watermark_raw.get("font_size"), 28, 12, 120),
        "text_color": str(watermark_raw.get("text_color") or "#FFFFFF"),
        "opacity": _clamped_int(watermark_raw.get("opacity"), 80, 0, 100),
        "margin": _clamped_int(watermark_raw.get("margin"), 16, 0, 200),
        "shadow_enabled": _flag(watermark_raw.get("shadow_enabled", True), True),
        "shadow_color": str(watermark_raw.get("shadow_color") or "#000000"),
        "motion": watermark_raw.get("motion") if watermark_raw.get("motion") in _WATERMARK_MOTIONS else "static",
        "motion_seconds": _clamped_int(watermark_raw.get("motion_seconds"), 20, 3, 600),
    }

    logo_raw = config.get("logo") if isinstance(config.get("logo"), dict) else {}
    logo = {
        "enabled": _flag(logo_raw.get("enabled", False), False),
        "path": str(logo_raw.get("path") or "")[:500],
        "position": logo_raw.get("position") if logo_raw.get("position") in _BRANDING_POSITIONS else "bottom-right",
        "size": _clamped_int(logo_raw.get("size"), 80, 16, 500),
        "opacity": _clamped_int(logo_raw.get("opacity"), 80, 0, 100),
        "margin": _clamped_int(logo_raw.get("margin"), 16, 0, 200),
    }

    frame_raw = config.get("frame") if isinstance(config.get("frame"), dict) else {}
    frame = {
        "enabled": _flag(frame_raw.get("enabled", False), False),
        "path": str(frame_raw.get("path") or "")[:500],
        "opacity": _clamped_int(frame_raw.get("opacity"), 100, 0, 100),
    }

    targets_raw = config.get("targets") if isinstance(config.get("targets"), dict) else {}
    targets = {
        "thumbnail": _flag(targets_raw.get("thumbnail", True), True),
        "podcast": _flag(targets_raw.get("podcast", True), True),
        "video": _flag(targets_raw.get("video", True), True),
    }

    return {"watermark": watermark, "logo": logo, "frame": frame, "targets": targets}


def validate_intro_config(config) -> dict:
    """Validate the dynamic intro / CTA block (group ``intro``)."""
    if not isinstance(config, dict):
        return copy.deepcopy(DEFAULT_INTRO_CONFIG)
    from app.intro_templates import ALLOWED_VARIABLES, MAX_TEMPLATE_LENGTH, MAX_CHANNEL_NAME_LENGTH, _VARIABLE_RE

    channel_name = str(config.get("channel_name") or "")[:MAX_CHANNEL_NAME_LENGTH]
    intro_template = str(config.get("intro_template") or "")[:MAX_TEMPLATE_LENGTH]
    cta_template = str(config.get("cta_template") or "")[:MAX_TEMPLATE_LENGTH]
    # Whitelist: reject unsupported placeholders
    for tpl in (intro_template, cta_template):
        unsupported = {n for n in _VARIABLE_RE.findall(tpl) if n not in ALLOWED_VARIABLES}
        if unsupported:
            raise ValueError("intro template chứa biến không hỗ trợ: " + ", ".join(sorted(unsupported)))
    try:
        cta_max = int(config.get("cta_max_per_patch", DEFAULT_INTRO_CONFIG["cta_max_per_patch"]))
    except (TypeError, ValueError):
        cta_max = DEFAULT_INTRO_CONFIG["cta_max_per_patch"]
    cta_max = max(0, min(5, cta_max))
    return {
        "channel_name": channel_name,
        "intro_enabled": _flag(config.get("intro_enabled", True), True),
        "intro_template": intro_template,
        "cta_enabled": _flag(config.get("cta_enabled", True), True),
        "cta_template": cta_template,
        "cta_max_per_patch": cta_max,
    }


def _group_validator(group: str):
    if group == "audio":
        return validate_audio_config
    if group == "normalization":
        return validate_normalization_config
    if group == "video":
        return validate_video_config
    if group == "branding":
        return validate_branding_config
    if group == "intro":
        return validate_intro_config
    if group == "kaggle":
        return validate_kaggle_config
    return validate_youtube_config


# ---------------------------------------------------------------------------
# Global production settings
# ---------------------------------------------------------------------------


def get_global_production_defaults(conn: sqlite3.Connection) -> dict:
    """Validated global defaults: stored values merged over the hardcoded ones."""
    row = conn.execute(f"SELECT config_json, updated_at FROM {_SINGLE_ROW}").fetchone()
    raw = _json_object(row["config_json"] if row else None, {})
    result = {}
    for group in GROUPS:
        try:
            result[group] = _group_validator(group)(raw.get(group, {}))
        except ValueError:
            # A corrupted stored block must never take the app down; fall back to
            # the hardcoded defaults for that group.
            result[group] = _group_validator(group)({})
    result["schema_version"] = 1
    result["updated_at"] = row["updated_at"] if row else None
    return result


def _merge_group_deltas(conn: sqlite3.Connection, deltas: dict) -> dict:
    """Merge the provided groups over what is already stored and return the full,
    validated config. ``deltas`` may carry any subset of the four groups."""
    row = conn.execute(f"SELECT config_json FROM {_SINGLE_ROW}").fetchone()
    raw = _json_object(row["config_json"] if row else None, {})
    merged = {}
    for group in GROUPS:
        candidate = deltas.get(group)
        merged[group] = _group_validator(group)(
            candidate if candidate is not None else raw.get(group, {})
        )
    return merged


def save_global_production_defaults(conn: sqlite3.Connection, deltas: dict) -> dict:
    """Persist global defaults (partial update: only the groups present in
    ``deltas`` are written, the rest keep their stored values) and return the
    full validated config. Only groups are accepted; anything else is ignored."""
    from datetime import datetime, timezone

    clean = {}
    for group in GROUPS:
        if group in deltas:
            clean[group] = _group_validator(group)(deltas[group])
    if not clean:
        raise ValueError("no valid production setting group provided")
    stored = _merge_group_deltas(conn, clean)
    now = datetime.now(timezone.utc).isoformat()
    payload = {group: stored[group] for group in GROUPS}
    conn.execute(
        f"""INSERT INTO {_TABLE}
               (id, schema_version, config_json, created_at, updated_at)
            VALUES (1, 1, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
               schema_version=excluded.schema_version,
               config_json=excluded.config_json,
               updated_at=excluded.updated_at""",
        (json.dumps(payload), now, now),
    )
    conn.commit()
    stored["schema_version"] = 1
    stored["updated_at"] = now
    return stored


# ---------------------------------------------------------------------------
# Per-book mode
# ---------------------------------------------------------------------------


def parse_book_config(book) -> dict:
    """The book's automation_config as a dict, whatever its stored shape."""
    if isinstance(book, dict):
        value = book.get("automation_config")
    else:
        value = getattr(book, "automation_config", None)
    return _json_object(value, {})


def _has_stored_section(config: dict) -> bool:
    return any(
        key != "inherit" and isinstance(config[key], (dict, list)) and config[key]
        for key in config
    )


def _columns_suggest_custom(book, group: str) -> bool:
    """Legacy books customized only through columns (tts_*, normalize_*,
    video_*) must stay custom. Fresh books keep the column defaults, so this
    never fires for them."""
    if group == "audio":
        return bool(
            getattr(book, "tts_model", None)
            or getattr(book, "tts_voice_id", None)
            or getattr(book, "tts_max_chars", None)
            or getattr(book, "tts_with_effects", 0)
        )
    if group == "normalization":
        return not (
            bool(getattr(book, "normalize_numbers_enabled", 1))
            and bool(getattr(book, "normalize_junk_enabled", 1))
            and bool(getattr(book, "normalize_spellcheck_enabled", 1))
            and not bool(getattr(book, "normalize_dictionary_enabled", 0))
            and not bool(getattr(book, "normalize_transliteration_enabled", 0))
            and bool(getattr(book, "normalize_abbreviations_enabled", 1))
            and bool(getattr(book, "normalize_breaks_enabled", 1))
        )
    if group == "video":
        return not (
            (getattr(book, "video_resolution", "1920x1080") or "1920x1080") == "1920x1080"
            and int(getattr(book, "video_fps", 30) or 30) == 30
            and (getattr(book, "default_image_animation", "none") or "none") == "none"
        )
    if group == "kaggle":
        # Legacy export settings saved straight into the book columns stay custom.
        return bool(
            getattr(book, "export_tts_model", None) is not None
            or getattr(book, "export_tts_voice_id", None) is not None
            or getattr(book, "export_tts_max_chars", None) is not None
            or getattr(book, "export_tts_with_effects", 0)
        )
    return False


def get_group_mode(config: dict | None, group: str, book=None) -> str:
    """'inherit' or 'custom' for one group of one book.

    ``config`` is the parsed book automation_config; ``book`` (optional) adds
    the column-based legacy heuristic. The ``inherit`` key is authoritative:
    groups not listed inside it are treated as inherit. Without an explicit
    ``inherit`` key the legacy heuristics decide, and a book with nothing
    stored inherits.
    """
    config = config or {}
    inherit = config.get("inherit")
    if isinstance(inherit, dict):
        if group in inherit:
            return "inherit" if inherit[group] else "custom"
        return "inherit"
    if isinstance(inherit, bool):
        return "inherit" if inherit else "custom"
    if isinstance(config.get(group), (dict, list)) and config[group]:
        return "custom"
    if _has_stored_section(config):
        return "custom"
    if book is not None and _columns_suggest_custom(book, group):
        return "custom"
    return "inherit"


def get_group_modes(config: dict | None, book=None) -> dict:
    return {group: get_group_mode(config, group, book=book) for group in GROUPS}


def set_group_mode(raw: dict, group: str, mode: str) -> dict:
    """Record the mode inside automation_config under the ``inherit`` key."""
    inherit = raw.setdefault("inherit", {})
    if not isinstance(inherit, dict):
        inherit = raw["inherit"] = {}
    inherit[group] = mode == "inherit"
    return raw


def save_book_branding_config(conn: sqlite3.Connection, book_id: int, branding: dict) -> dict:
    """Persist branding into automation_config['branding'] and set mode to custom.

    Returns the validated branding config that was stored.  Runs inside the
    caller's transaction so the branding write and the mode flag are atomic.
    """
    validated = validate_branding_config(branding)
    row = conn.execute("SELECT automation_config FROM book WHERE id = ?", (book_id,)).fetchone()
    if row is None:
        raise ValueError("book not found")
    raw = _json_object(row["automation_config"], {})
    raw["branding"] = validated
    set_group_mode(raw, "branding", "custom")
    conn.execute(
        "UPDATE book SET automation_config = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (json.dumps(raw), book_id),
    )
    return validated


def _valid_kaggle_account_id(conn: sqlite3.Connection, value) -> int:
    try:
        account_id = int(value or 0)
    except (TypeError, ValueError):
        return 0
    if account_id <= 0:
        return 0
    try:
        row = conn.execute("SELECT status FROM kaggle_account WHERE id = ?", (account_id,)).fetchone()
    except sqlite3.Error:
        return 0
    if row is None or row["status"] == "disabled":
        return 0
    return account_id


def save_book_kaggle_config(conn: sqlite3.Connection, book_id: int, config: dict) -> dict:
    """Persist per-book Export Colab / Kaggle settings and pin the group custom."""
    from app import repository

    validated = validate_kaggle_config(config)
    book = repository.get_book(conn, book_id)
    if book is None:
        raise ValueError("book not found")
    raw = _json_object(getattr(book, "automation_config", None), {})
    if not isinstance(raw.get("inherit"), (dict, bool)):
        # Materialise the legacy modes before adding the authoritative inherit
        # map so pinning kaggle custom does not silently flip other groups
        # (e.g. legacy audio columns) back to inherit.
        legacy_modes = {group: get_group_mode(raw, group, book=book) for group in GROUPS}
        raw["inherit"] = {group: legacy_modes[group] == "inherit" for group in GROUPS}
    raw["kaggle"] = validated
    set_group_mode(raw, "kaggle", "custom")
    conn.execute(
        """UPDATE book
              SET export_tts_model=?, export_tts_voice_id=?, export_tts_max_chars=?,
                  export_tts_with_effects=?, automation_config=?, updated_at=CURRENT_TIMESTAMP
            WHERE id=?""",
        (validated["model_id"], validated["voice_id"] or None, validated["max_chars"],
         int(validated["with_effects"]), json.dumps(raw), book_id),
    )
    return validated


def save_book_audio_section(conn: sqlite3.Connection, book_id: int, **values) -> dict:
    """Merge ``values`` into the book's automation_config["audio"] section.

    Only the audio settings that have no book column of their own live here (the
    merge pauses). Returns the stored section. The caller commits - this runs
    inside the same transaction as the column update it accompanies."""
    row = conn.execute("SELECT automation_config FROM book WHERE id = ?", (book_id,)).fetchone()
    if row is None:
        return {}
    raw = _json_object(row["automation_config"], {})
    section = raw.get("audio")
    section = dict(section) if isinstance(section, dict) else {}
    section.update({key: value for key, value in values.items() if value is not None})
    raw["audio"] = section
    conn.execute(
        "UPDATE book SET automation_config = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (json.dumps(raw), book_id),
    )
    return section


def set_book_group_mode_db(conn: sqlite3.Connection, book_id: int, group: str, mode: str) -> None:
    """Persist one group's mode on a book (used by legacy save routes so a save
    always means 'this book customizes the group')."""
    if group not in GROUPS or mode not in ("inherit", "custom"):
        raise ValueError("invalid group or mode")
    row = conn.execute("SELECT automation_config FROM book WHERE id = ?", (book_id,)).fetchone()
    if row is None:
        return
    raw = _json_object(row["automation_config"], {})
    set_group_mode(raw, group, mode)
    conn.execute(
        "UPDATE book SET automation_config = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (json.dumps(raw), book_id),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Effective configs
# ---------------------------------------------------------------------------


def _global_group(conn: sqlite3.Connection, group: str) -> dict:
    return get_global_production_defaults(conn)[group]


def get_effective_video_config(conn: sqlite3.Connection, book) -> dict:
    """hardcoded defaults -> global defaults -> book custom.

    Inherited books render with the global video block (including resolution /
    fps / animation), so global changes apply live. Custom books keep their
    stored section and columns."""
    config = parse_book_config(book)
    if get_group_mode(config, "video", book=book) == "inherit":
        return _global_group(conn, "video")
    from app.video_config import get_book_video_config

    return get_book_video_config(conn, book)


def get_effective_youtube_config(conn: sqlite3.Connection, book) -> dict:
    config = parse_book_config(book)
    if get_group_mode(config, "youtube", book=book) == "inherit":
        return _global_group(conn, "youtube")
    from app.youtube_metadata import get_book_youtube_config, description_extra_is_default

    cfg = get_book_youtube_config(conn, getattr(book, "id", None))
    # Nội dung mở rộng (tránh bản quyền) mặc định để trống thì lấy từ Cấu hình
    # chung và bắt buộc bật, kể cả khi khối chung từng bị lưu ở trạng thái tắt.
    global_cfg = _global_group(conn, "youtube")
    if description_extra_is_default(cfg.get("description_extra")):
        extra = dict(global_cfg.get("description_extra") or cfg.get("description_extra") or {})
        extra["enabled"] = True
        cfg = {**cfg, "description_extra": extra}
    return cfg


def get_effective_audio_config(conn: sqlite3.Connection, book) -> dict:
    config = parse_book_config(book)
    if get_group_mode(config, "audio", book=book) == "inherit":
        return _global_group(conn, "audio")
    # The four legacy fields live in book columns; pauses and model-specific
    # controls arrived later in automation_config["audio"] to avoid a migration.
    # A book saved before they existed falls back to the defaults.
    stored = config.get("audio") if isinstance(config.get("audio"), dict) else {}
    model_id = getattr(book, "tts_model", None) or CUSTOM_AUDIO_FALLBACK_MODEL
    from app.tts_engine import normalize_tts_options
    return {
        "model_id": model_id,
        "voice_id": getattr(book, "tts_voice_id", None) or "",
        # Không có cột riêng: giọng hội thoại nằm trong automation_config["audio"]
        # để không phải migration (giống chunk_pause_ms/chapter_pause_ms).
        "dialogue_voice_id": str(stored.get("dialogue_voice_id") or ""),
        "max_chars": getattr(book, "tts_max_chars", None) or settings.tts_max_chars,
        "with_effects": bool(getattr(book, "tts_with_effects", 0)),
        "tts_options": normalize_tts_options(model_id, stored.get("tts_options")),
        "chunk_pause_ms": validate_pause_ms(stored.get("chunk_pause_ms"), audio_merge.DEFAULT_CHUNK_PAUSE_MS),
        "chapter_pause_ms": validate_pause_ms(stored.get("chapter_pause_ms"), audio_merge.DEFAULT_CHAPTER_PAUSE_MS),
        **validate_finish(stored),
    }


def get_effective_kaggle_config(conn: sqlite3.Connection, book) -> dict:
    """Resolved Export Colab / Kaggle config: global defaults -> per-book override."""
    config = parse_book_config(book)
    if get_group_mode(config, "kaggle", book=book) == "inherit":
        result = _global_group(conn, "kaggle")
    else:
        stored = config.get("kaggle") if isinstance(config.get("kaggle"), dict) else {}
        max_chars_raw = getattr(book, "export_tts_max_chars", None)
        candidate = {
            **DEFAULT_KAGGLE_CONFIG,
            **stored,
            "model_id": getattr(book, "export_tts_model", None) or DEFAULT_KAGGLE_CONFIG["model_id"],
            "voice_id": getattr(book, "export_tts_voice_id", None) or "",
            "max_chars": max_chars_raw if max_chars_raw is not None else DEFAULT_KAGGLE_CONFIG["max_chars"],
            "with_effects": bool(getattr(book, "export_tts_with_effects", 0)),
        }
        try:
            result = validate_kaggle_config(candidate)
        except ValueError:
            result = copy.deepcopy(DEFAULT_KAGGLE_CONFIG)
    result = dict(result)
    result["kaggle_account_id"] = _valid_kaggle_account_id(conn, result.get("kaggle_account_id"))
    return result


def get_effective_normalization_config(conn: sqlite3.Connection, book) -> dict:
    config = parse_book_config(book)
    if get_group_mode(config, "normalization", book=book) == "inherit":
        return _global_group(conn, "normalization")
    return {
        "numbers": bool(getattr(book, "normalize_numbers_enabled", 1)),
        "junk": bool(getattr(book, "normalize_junk_enabled", 1)),
        "spellcheck": bool(getattr(book, "normalize_spellcheck_enabled", 1)),
        "dictionary": bool(getattr(book, "normalize_dictionary_enabled", 0)),
        "transliteration": bool(getattr(book, "normalize_transliteration_enabled", 0)),
        "abbreviations": bool(getattr(book, "normalize_abbreviations_enabled", 1)),
        "breaks": bool(getattr(book, "normalize_breaks_enabled", 1)),
    }


def get_effective_normalization_options(conn: sqlite3.Connection, book) -> NormalizationOptions:
    return NormalizationOptions(**get_effective_normalization_config(conn, book))


def get_effective_intro_config(conn: sqlite3.Connection, book) -> dict:
    """Resolved intro/CTA config: global defaults -> per-book override."""
    config = parse_book_config(book)
    if get_group_mode(config, "intro", book=book) == "inherit":
        return _global_group(conn, "intro")
    stored = config.get("intro") if isinstance(config.get("intro"), dict) else {}
    return validate_intro_config(stored)


def save_book_intro_config(conn: sqlite3.Connection, book_id: int, intro: dict) -> dict:
    """Persist intro config into automation_config['intro'] and set mode to custom."""
    validated = validate_intro_config(intro)
    row = conn.execute("SELECT automation_config FROM book WHERE id = ?", (book_id,)).fetchone()
    if row is None:
        raise ValueError("book not found")
    raw = _json_object(row["automation_config"], {})
    raw["intro"] = validated
    set_group_mode(raw, "intro", "custom")
    conn.execute(
        "UPDATE book SET automation_config = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (json.dumps(raw), book_id),
    )
    return validated


def get_effective_branding_config(conn: sqlite3.Connection, book) -> dict:
    """Resolved branding config: global defaults -> per-book override.

    Branding lives entirely in automation_config JSON (no book columns), so
    resolution is straightforward: check the inherit flag, return global or
    stored block."""
    config = parse_book_config(book)
    if get_group_mode(config, "branding", book=book) == "inherit":
        return _global_group(conn, "branding")
    stored = config.get("branding") if isinstance(config.get("branding"), dict) else {}
    return validate_branding_config(stored)


def intro_warnings_for_config(intro_cfg: dict) -> list[str]:
    """Blocking warnings when an enabled template references an empty variable."""
    from app.intro_templates import _VARIABLE_RE, ALLOWED_VARIABLES

    warnings: list[str] = []
    channel_name = str(intro_cfg.get("channel_name") or "")
    for enabled_key, tpl_key in (("intro_enabled", "intro_template"), ("cta_enabled", "cta_template")):
        if not intro_cfg.get(enabled_key):
            continue
        tpl = str(intro_cfg.get(tpl_key) or "")
        for var in _VARIABLE_RE.findall(tpl):
            if var not in ALLOWED_VARIABLES:
                continue
            if var == "channel_name" and not channel_name.strip():
                warnings.append(f"{tpl_key} tham chiếu {{channel_name}} nhưng channel_name đang trống")
            if var == "author":
                # author emptiness is checked per-book at preview/save time; note it here when
                # the book is known, otherwise caller should re-check with real author.
                pass
        # Also surface generic empty-var warnings for the configured channel_name
        from app.intro_templates import collect_warnings
        vars_for_check = {"channel_name": channel_name, "book_title": "x", "chapter_title": "x", "chapter_start": "1", "chapter_end": "10", "author": "x"}
        # Only report the missing-channel_name part here to avoid noise from placeholder titles
        ch_warnings = [w for w in collect_warnings(tpl, vars_for_check) if "channel_name" in w]
        for w in ch_warnings:
            if w not in warnings:
                warnings.append(w)
    return warnings


def resolve_voice_clip(video_config: dict | None, key: str) -> str | None:
    """Đường dẫn clip intro/outro đang cấu hình, None nếu chưa chọn hoặc thiếu file."""
    name = (video_config or {}).get(key)
    if not name:
        return None
    path = Path(settings.data_root) / "voices" / str(name)
    return str(path) if path.is_file() else None


def resolve_effective_youtube_metadata(conn: sqlite3.Connection, book, patch, override,
                                       context: dict | None = None) -> dict:
    """resolve_patch_youtube_metadata with the effective youtube config.

    The pure resolver has no connection; this helper is the conn-coupled entry
    point so every call site with a connection (preflight, snapshots, previews,
    uploads) resolves against the effective config.

    Phase 1 intro phasing: video no longer prepends a static intro clip, so
    intro_seconds is always 0. Kept for compatibility until Phase 2 removes it."""
    from app.youtube_metadata import resolve_patch_youtube_metadata

    context = {**(context if isinstance(context, dict) else {}), "intro_seconds": 0.0}
    return resolve_patch_youtube_metadata(
        book, patch, override, context,
        config=get_effective_youtube_config(conn, book),
    )


# ---------------------------------------------------------------------------
# Bulk apply (many books at once)
# ---------------------------------------------------------------------------

# Những khóa YouTube gắn với kênh của từng sách (playlist thuộc về một kênh, auto
# upload bắt buộc playlist hợp lệ) - áp hàng loạt dễ trỏ sai kênh nên bị bỏ qua.
BULK_YOUTUBE_SKIPPED_KEYS = ("playlist", "auto_upload")


def _effective_group(conn: sqlite3.Connection, book, group: str) -> dict:
    if group == "audio":
        return get_effective_audio_config(conn, book)
    if group == "normalization":
        return get_effective_normalization_config(conn, book)
    if group == "video":
        return get_effective_video_config(conn, book)
    if group == "branding":
        return get_effective_branding_config(conn, book)
    if group == "intro":
        return get_effective_intro_config(conn, book)
    if group == "kaggle":
        return get_effective_kaggle_config(conn, book)
    return get_effective_youtube_config(conn, book)


def _apply_values_to_book(conn: sqlite3.Connection, book, group: str, values: dict) -> None:
    """Merge ``values`` over the book's effective ``group`` config and store the
    result as that book's custom config. Effective (not stored) is the base so a
    book that inherited keeps every other field exactly as it rendered before."""
    base = copy.deepcopy(_effective_group(conn, book, group))
    if group == "video":
        from app.video_config import save_book_video_config
        save_book_video_config(conn, book.id, {**base, **values})
        return
    if group == "audio":
        audio = validate_audio_config({**base, **values})
        conn.execute(
            "UPDATE book SET tts_model=?, tts_voice_id=?, tts_max_chars=?, tts_with_effects=?, "
            "updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (audio["model_id"], audio["voice_id"] or None, audio["max_chars"] or None,
             int(audio["with_effects"]), book.id),
        )
        save_book_audio_section(conn, book.id, chunk_pause_ms=audio["chunk_pause_ms"],
                                chapter_pause_ms=audio["chapter_pause_ms"],
                                tts_options=audio["tts_options"],
                                dialogue_voice_id=audio["dialogue_voice_id"],
                                **validate_finish(audio))
        conn.commit()
        set_book_group_mode_db(conn, book.id, "audio", "custom")
        return
    if group == "normalization":
        from app import repository
        normalization = validate_normalization_config({**base, **values})
        repository.update_book_normalization(conn, book.id, **normalization)
        set_book_group_mode_db(conn, book.id, "normalization", "custom")
        return
    if group == "youtube":
        from app.youtube_metadata import save_book_youtube_config
        clean = {k: v for k, v in values.items() if k not in BULK_YOUTUBE_SKIPPED_KEYS}
        save_book_youtube_config(conn, book.id, {**base, **clean})
        return
    if group == "intro":
        save_book_intro_config(conn, book.id, {**base, **values})
        conn.commit()
        return
    if group == "kaggle":
        save_book_kaggle_config(conn, book.id, {**base, **values})
        conn.commit()
        return
    save_book_branding_config(conn, book.id, {**base, **values})
    conn.commit()


def bulk_apply_group(conn: sqlite3.Connection, group: str, book_ids: list[int], mode: str,
                     values: dict | None = None) -> dict:
    """Apply one group to many books.

    ``mode="inherit"`` points every book back at the global defaults.
    ``mode="values"`` merges ``values`` (a subset of the group's keys) over each
    book's effective config and stores it as custom - fields not listed keep the
    book's own value, so e.g. pushing a subtitle style never touches backgrounds.

    Books are handled one by one; a book that fails validation is reported and
    skipped instead of aborting the rest.
    """
    from app import repository

    if group not in GROUPS:
        raise ValueError("invalid group")
    if mode not in ("inherit", "values"):
        raise ValueError("invalid mode")
    values = values or {}
    if mode == "values":
        if not isinstance(values, dict) or not values:
            raise ValueError("no values to apply")
        # Validate the payload once against the global block so a bad field is
        # a single 400 instead of the same error repeated for every book.
        _group_validator(group)({**_global_group(conn, group), **values})
    updated: list[int] = []
    failed: list[dict] = []
    for book_id in dict.fromkeys(int(value) for value in book_ids):
        book = repository.get_book(conn, book_id)
        if book is None:
            failed.append({"book_id": book_id, "error": "book not found"})
            continue
        try:
            if mode == "inherit":
                set_book_group_mode_db(conn, book_id, group, "inherit")
            else:
                _apply_values_to_book(conn, book, group, values)
            updated.append(book_id)
        except ValueError as exc:
            conn.rollback()
            failed.append({"book_id": book_id, "title": book.title, "error": str(exc)})
    return {"group": group, "mode": mode, "updated": updated, "failed": failed}
