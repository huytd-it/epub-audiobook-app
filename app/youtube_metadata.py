"""YouTube metadata configuration, validation, and resolution."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
import string

import soundfile as sf

from app.audio_info import WAV_FRAME_CAP, audio_info

DEFAULT_TITLE_TEMPLATE = "{book_title} - PHẦN {episode_number} | {genre_tags}"
# Older builds shipped (and saved into book configs) the chapter-heavy default;
# treat them as the current default so saved books pick up the new title.
_LEGACY_TITLE_TEMPLATES = {
    "{book_title} - Tập {episode_number} - Chương {chapter_start}-{chapter_end}: {patch_name} | {genre_tags}",
    "{book_title} - Tap {episode_number} - Chuong {chapter_start}-{chapter_end}: {patch_name} | {genre_tags}",
}
ALLOWED_FIELDS = {"book_title", "episode_number", "chapter_start", "chapter_end", "patch_name", "genre_tags"}
YOUTUBE_TITLE_LIMIT = 100
YOUTUBE_DESCRIPTION_LIMIT = 5000
CHAPTER_SECTION_HEADING = "📖 Nội dung:"
# Độ dài tối đa của đoạn trích chương đầu mở màn description của mỗi video.
CHAPTER_EXCERPT_CHARS = 500
OVERRIDE_FIELDS = {"title", "description", "genre_tags", "tags", "privacy_status", "playlist"}

# --- Playlist link -------------------------------------------------------------
# Every upload that lands in a playlist advertises that playlist in its own
# description: the link is the only way a listener can follow the whole book
# from the video page, so it ships even when the author wrote the description
# themselves.
PLAYLIST_URL_PREFIX = "https://www.youtube.com/playlist?list="
PLAYLIST_LINK_LABEL = "▶ Nghe trọn bộ (playlist):"
PLAYLIST_FOLLOW_LINE = "🔔 Mở playlist và bấm Lưu/Theo dõi để nhận tập mới."

# --- Extended description ("nội dung mở rộng") ---------------------------------
# A boilerplate block appended after the description (and the timeline, when it is
# shown). It exists so every upload carries the same copyright / AI / fiction
# notices. The wording lives in ``template``; the values that change per ebook are
# the placeholders below, filled from the sibling keys. A line whose placeholder
# resolves to an empty string is dropped, so a half-filled notice never ships.
EXTRA_PLACEHOLDERS = ("contact_email", "story_title", "story_source_name", "story_source_url", "fair_use_url")

DEFAULT_DESCRIPTION_EXTRA_TEMPLATE = """✧ For any copyright-related issues regarding images or videos, please contact me via email: {contact_email}
⚠ This story is created by the author with the support of AI. It uses an AI-generated voice and edited illustrative images solely for content delivery purposes.
⚠ Nội dung câu chuyện trong video hoàn toàn hư cấu, chỉ mang tính giải trí, không dựa trên bất kỳ sự kiện hay nhân vật có thật; bất kỳ sự trùng hợp nào với thực tế chỉ là ngẫu nhiên.
⚠ Nội dung không phù hợp với trẻ em dưới 13 tuổi nếu không có sự hướng dẫn của người lớn.
⚠ Đây là video game do tôi tự chơi và quay, thêm vào đó là các hình ảnh được tôi tạo ra và được lồng ghép với âm thanh kể truyện, nhằm tạo ra một trải nghiệm giải trí vui vẻ, giúp người nghe thư giãn.
Gameplay nền có tốc độ chậm, nhẹ nhàng, giúp não bớt phân tán để mọi người có thể nghe ở trạng thái nửa tập trung - nửa thư giãn.
Story source: {story_source_name} ({story_source_url})
Tên Truyện: {story_title}
I do not own all the materials used in this video and comply with copyright law and the Fair Use doctrine. ({fair_use_url})"""

DEFAULT_DESCRIPTION_EXTRA = {
    # Bật sẵn: khối thông báo bản quyền/AI là bắt buộc trên mọi video. Một khối
    # còn trống được tự điền từ Cấu hình chung và luôn ở trạng thái bật; chỉ khối
    # đã có nội dung riêng mới được phép tắt.
    "enabled": True,
    "contact_email": "",
    "story_title": "",
    "story_source_name": "",
    "story_source_url": "",
    "fair_use_url": "https://www.youtube.com/howyoutubeworks/policies/copyright/",
    "template": DEFAULT_DESCRIPTION_EXTRA_TEMPLATE,
}


def _description_extra_is_blank(extra: dict) -> bool:
    """True when the block carries no per-book content of its own.

    A placeholder that still holds its built-in default (``fair_use_url`` ships
    with the YouTube policy URL) does not count as author content.
    """
    for key in EXTRA_PLACEHOLDERS:
        value = str(extra.get(key) or "").strip()
        default = str(DEFAULT_DESCRIPTION_EXTRA.get(key) or "").strip()
        if value and value != default:
            return False
    return str(extra.get("template") or "").strip() == str(
        DEFAULT_DESCRIPTION_EXTRA.get("template") or ""
    ).strip()


def description_extra_is_default(extra) -> bool:
    """True when the extended block is still blank.

    Used to decide whether a book's own (empty) block should be filled in from
    the general configuration instead of staying blank. The ``enabled`` flag is
    deliberately ignored: a blank block is auto-filled and forced active, so an
    old book that saved it disabled must still inherit the notice.
    """
    try:
        normalized = validate_description_extra(extra)
    except (ValueError, TypeError):
        return True
    return _description_extra_is_blank(normalized)

# Podcast: playlist của sách được YouTube đánh dấu là podcast; ảnh bìa 1:1 lấy
# từ chính thumbnail (app.image_overlay.render_podcast_cover).
DEFAULT_PODCAST_CONFIG = {"enabled": False, "upload_cover": True}

DEFAULT_BOOK_YOUTUBE_CONFIG = {"auto_upload": False, "title_template": DEFAULT_TITLE_TEMPLATE, "description": "", "genre_tags": "", "privacy_status": "private", "chapters_enabled": True, "description_extra": DEFAULT_DESCRIPTION_EXTRA, "playlist": {"mode": "none", "playlist_id": "", "title_template": "{book_title}", "description_template": ""}, "podcast": dict(DEFAULT_PODCAST_CONFIG), "auto_ai_labels": False, "playlist_sort_mode": "manual", "auto_sort_episode": False}

# Cấu hình cũ lưu cờ timeline_enabled (description kèm mốc thời gian). Khối chương
# giờ là danh sách tên chương, nên chapters_enabled kế thừa giá trị cờ cũ.
_LEGACY_CHAPTERS_FLAG = "timeline_enabled"


def load_timeline(audio_path) -> dict | None:
    """Load a version-1 timeline whose exact frame metadata matches its WAV."""
    # audio_path có thể là đường dẫn cũ tương đối/cũ tuyệt đối — thử resolver nếu đọc trực tiếp thất bại
    try:
        info = audio_info(audio_path)
        timeline = json.loads(Path(audio_path).with_suffix(".timeline.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError, sf.SoundFileError):
        # Thử resolve qua patch (nếu caller đã truyền qua patch): fallback đọc file thật
        # Không có patch ở đây nên chỉ thử kiểm tra candidate path tương đối -> tuyệt đối
        try:
            from app.config import settings as _settings

            raw = str(audio_path or "")
            if raw and not Path(raw).is_absolute():
                alt = Path(_settings.data_root).parent / raw
                info = audio_info(alt)
                timeline = json.loads(Path(str(alt)).with_suffix(".timeline.json").read_text(encoding="utf-8"))
            else:
                return None
        except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError, sf.SoundFileError):
            return None
    return validate_timeline(repair_capped_timeline(timeline, info.frames), info.samplerate, info.frames)


def repair_capped_timeline(timeline, frames: int):
    """Timeline ghi cạnh một WAV > 4 GiB trước khi có app.audio_info mang
    total_frames = 2**31-1 (số frame sf.info kẹp lại). Các mốc chương vẫn đúng vì
    tính từ số frame từng chunk, nên chỉ thay tổng bằng số frame thật của WAV."""
    if (isinstance(timeline, dict) and timeline.get("total_frames") == WAV_FRAME_CAP
            and frames > WAV_FRAME_CAP):
        return {**timeline, "total_frames": frames}
    return timeline


def validate_timeline(timeline, samplerate: int, frames: int) -> dict | None:
    """The timeline itself, or None unless it describes exactly this audio.

    Split out of load_timeline so a timeline that arrives on its own - uploaded
    straight from a batch's result/ folder - is held to the same rule as one read
    from disk beside its WAV."""
    try:
        if not isinstance(timeline, dict) or timeline.get("version") != 1:
            return None
        rate, total = timeline["sample_rate"], timeline["total_frames"]
        if isinstance(rate, bool) or not isinstance(rate, int) or rate <= 0 or rate != samplerate:
            return None
        if isinstance(total, bool) or not isinstance(total, int) or total < 0 or total != frames:
            return None
        chapters = timeline["chapters"]
        if not isinstance(chapters, list) or not chapters:
            return None
        starts = []
        for index, chapter in enumerate(chapters):
            if set(chapter) != {"chapter_index", "title", "start_frame", "start_seconds"}:
                return None
            chapter_index = chapter["chapter_index"]
            start, seconds, title = chapter["start_frame"], chapter["start_seconds"], chapter["title"]
            if (isinstance(chapter_index, bool) or not isinstance(chapter_index, int) or
                    (index and chapter_index <= chapters[index - 1]["chapter_index"])):
                return None
            if (isinstance(start, bool) or not isinstance(start, int) or not 0 <= start <= total or
                    isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or
                    not math.isclose(seconds, start / rate, rel_tol=0, abs_tol=1e-9) or
                    not isinstance(title, str) or not title.strip()):
                return None
            starts.append(start)
        # Chương đầu được phép bắt đầu sau frame 0: intro động TTS chèn vào đầu WAV
        # không có mục riêng trong timeline. Chỉ thứ tự tăng dần là bắt buộc.
        if any(b <= a for a, b in zip(starts, starts[1:])):
            return None
        return timeline
    except (TypeError, ValueError, KeyError):
        return None


_CHAPTER_HEADING_RE = re.compile(
    r"^\s*(?:chương|chuong|chapter|hồi|hoi|quyển|quyen|phần|phan)\s*0*(\d+)\s*[:.\-–—]*\s*",
    re.IGNORECASE,
)


def detect_chapter_number(title) -> int | None:
    """Real chapter number parsed from a heading like "Chương 12: Tên"."""
    match = _CHAPTER_HEADING_RE.match(title or "")
    return int(match.group(1)) if match else None


def strip_chapter_heading(title) -> str:
    """Chapter name with the "Chương N" prefix removed ("Chương 1: Mưa" -> "Mưa")."""
    title = (title or "").strip()
    match = _CHAPTER_HEADING_RE.match(title)
    return title[match.end():].strip() if match else title


def resolve_patch_chapter_range(patch) -> tuple[int, int, str]:
    """Detect the real chapter numbers a patch covers, plus its clean name.

    ``patch.chapter_start``/``chapter_end`` are 0-based DB indexes that count
    front matter (cover, "Mục lục", ...), so showing them verbatim mislabels
    the video. The audio's timeline sidecar lists the chapter titles actually
    spoken, so numbers parsed from those titles win; without a timeline the
    number in the patch's first-chapter title anchors the range. Raw indexes
    remain the last resort for books whose headings carry no numbers.
    """
    name = strip_chapter_heading(getattr(patch, "name", "") or "")
    raw_audio = getattr(patch, "audio_path", None)
    audio_path = None
    if raw_audio:
        # Ưu tiên resolver nếu có file thật ở layout mới/cũ
        try:
            from app.repository import resolve_patch_audio as _resolve

            resolved = _resolve(patch)
            audio_path = str(resolved) if resolved is not None else raw_audio
        except Exception:
            audio_path = raw_audio
    timeline = load_timeline(audio_path) if audio_path else None
    if timeline:
        numbers = [n for n in (detect_chapter_number(ch["title"]) for ch in timeline["chapters"]) if n is not None]
        if numbers:
            return numbers[0], numbers[-1], name
    semantic_start = getattr(patch, "chapter_no_start", None)
    semantic_end = getattr(patch, "chapter_no_end", None)
    if semantic_start is not None:
        return int(semantic_start), int(semantic_end if semantic_end is not None else semantic_start), name
    start = detect_chapter_number(getattr(patch, "name", ""))
    if start is not None:
        return start, start + max(patch.chapter_end - patch.chapter_start, 0), name
    # Fallback: 0-based DB indexes → 1-based display numbers so user-facing
    # templates never expose zero.
    return patch.chapter_start + 1, patch.chapter_end + 1, name


def format_chapter_range(start: int, end: int) -> str:
    return f"Chương {start}" if start == end else f"Chương {start}-{end}"


def split_tags(value: str) -> list[str]:
    return list(dict.fromkeys(part.strip() for part in value.split(",") if part.strip()))


def _template_without_empty_optional_parts(template: str, patch_name: str, genre_text: str) -> str:
    if not patch_name:
        template = template.replace(": {patch_name}", "").replace("{patch_name}: ", "")
    if not genre_text:
        template = template.replace(" | {genre_tags}", "").replace("{genre_tags} | ", "")
    return template


def _validate_title_template(template: str) -> None:
    base = template
    if base.endswith(" | {genre_tags}"):
        base = base[:-len(" | {genre_tags}")]
    if base.endswith(": {patch_name}"):
        base = base[:-len(": {patch_name}")]
    if "{patch_name}" in base or "{genre_tags}" in base or base.rstrip()[-1:] in "-:|/":
        raise ValueError("optional title fields must be trailing suffixes")


def _validate_template(template: str, label: str) -> None:
    try:
        for _, name, _, _ in string.Formatter().parse(template):
            if name and name not in ALLOWED_FIELDS:
                raise ValueError(f"unknown {label} field: {name}")
    except (ValueError, TypeError) as exc:
        raise ValueError(f"invalid {label} template") from exc


def _json_object(value, default):
    try:
        parsed = json.loads(value or "{}") if isinstance(value, str) else value
    except (TypeError, ValueError, json.JSONDecodeError):
        return default.copy()
    return parsed.copy() if isinstance(parsed, dict) else default.copy()


def validate_description_extra(extra) -> dict:
    """Normalize the extended description block (see DEFAULT_DESCRIPTION_EXTRA)."""
    if extra is None:
        extra = {}
    if not isinstance(extra, dict):
        raise ValueError("description_extra must be an object")
    result = {**DEFAULT_DESCRIPTION_EXTRA, **extra}
    if not isinstance(result["enabled"], bool):
        raise ValueError("description_extra.enabled must be a boolean")
    for key in (*EXTRA_PLACEHOLDERS, "template"):
        if not isinstance(result[key], str):
            raise ValueError(f"description_extra.{key} must be a string")
        result[key] = result[key].strip() if key != "template" else result[key]
    if len(result["template"]) > YOUTUBE_DESCRIPTION_LIMIT:
        raise ValueError("description_extra template exceeds 5000 characters")
    # Khối trống bắt buộc bật: nó sẽ được tự điền từ Cấu hình chung và phải
    # xuất hiện trên mọi video để tránh rủi ro bản quyền.
    if _description_extra_is_blank(result):
        result["enabled"] = True
    return {key: result[key] for key in DEFAULT_DESCRIPTION_EXTRA}


def render_description_extra(extra) -> str:
    """The extended block with its placeholders filled in.

    Placeholders are substituted literally (never through ``str.format``) so the
    author's own braces cannot raise. A line that needs a value the author left
    blank is dropped rather than shipped with an empty tail.
    """
    extra = validate_description_extra(extra)
    if not extra["enabled"]:
        return ""
    lines = []
    for line in extra["template"].splitlines():
        used = [key for key in EXTRA_PLACEHOLDERS if "{" + key + "}" in line]
        if used and not all(extra[key] for key in used):
            continue
        for key in used:
            line = line.replace("{" + key + "}", extra[key])
        lines.append(line)
    return "\n".join(lines).strip()


def validate_book_youtube_config(config: dict) -> dict:
    if not isinstance(config, dict):
        raise ValueError("config must be an object")
    config = dict(config)
    # Sách lưu trước khi khối chương đổi tên: cờ timeline_enabled cũ quyết định
    # việc hiện danh sách chương, nên chuyển nó sang chapters_enabled.
    if "chapters_enabled" not in config and _LEGACY_CHAPTERS_FLAG in config:
        config["chapters_enabled"] = config.pop(_LEGACY_CHAPTERS_FLAG)
    config.pop(_LEGACY_CHAPTERS_FLAG, None)
    result = {**DEFAULT_BOOK_YOUTUBE_CONFIG, **config}
    if result.get("title_template") in _LEGACY_TITLE_TEMPLATES:
        result["title_template"] = DEFAULT_TITLE_TEMPLATE
    if not isinstance(result["auto_upload"], bool):
        raise ValueError("auto_upload must be a boolean")
    if not isinstance(result["title_template"], str):
        raise ValueError("title template must be a string")
    _validate_template(result["title_template"], "title")
    _validate_template(result["description"], "description")
    template = result["title_template"]
    _validate_title_template(template)
    if not isinstance(result["description"], str) or not isinstance(result["genre_tags"], str):
        raise ValueError("description and genre_tags must be strings")
    if result["privacy_status"] not in {"private", "unlisted", "public"}:
        raise ValueError("invalid privacy status")
    if not isinstance(result["chapters_enabled"], bool):
        raise ValueError("chapters_enabled must be a boolean")
    result["description_extra"] = validate_description_extra(result["description_extra"])
    if not isinstance(result["playlist"], dict):
        raise ValueError("playlist must be an object")
    playlist = {**DEFAULT_BOOK_YOUTUBE_CONFIG["playlist"], **result["playlist"]}
    if playlist["mode"] == "create":
        playlist = {**DEFAULT_BOOK_YOUTUBE_CONFIG["playlist"], "mode": "none"}
    if playlist["mode"] not in {"none", "existing"} or not isinstance(playlist["playlist_id"], str):
        raise ValueError("invalid playlist")
    if playlist["mode"] == "existing" and not playlist["playlist_id"]:
        raise ValueError("existing playlist id is required")
    if len(result["description"]) > 5000:
        raise ValueError("description exceeds 5000 characters")
    result["playlist"] = playlist
    # Podcast cần một playlist để đánh dấu, nhưng đó là ràng buộc lúc đẩy lên
    # YouTube (route /podcast/apply) chứ không phải lúc lưu: patch override có
    # thể tạm bỏ playlist mà không được phép làm hỏng metadata của cả sách.
    result["podcast"] = validate_podcast_config(result.get("podcast"))
    if not isinstance(result.get("auto_ai_labels"), bool):
        raise ValueError("auto_ai_labels must be a boolean")
    if result.get("playlist_sort_mode") not in {"manual", "natural", "episode"}:
        raise ValueError("playlist_sort_mode must be 'manual', 'natural' or 'episode'")
    if not isinstance(result.get("auto_sort_episode"), bool):
        raise ValueError("auto_sort_episode must be a boolean")
    return result


def validate_podcast_config(config) -> dict:
    """Normalize the podcast section; anything unset falls back to the default."""
    if config is None:
        return dict(DEFAULT_PODCAST_CONFIG)
    if not isinstance(config, dict):
        raise ValueError("podcast must be an object")
    result = {**DEFAULT_PODCAST_CONFIG, **config}
    for key in ("enabled", "upload_cover"):
        if not isinstance(result[key], bool):
            raise ValueError(f"podcast.{key} must be a boolean")
    return {key: result[key] for key in DEFAULT_PODCAST_CONFIG}


def _clean_title(title: str) -> str:
    title = re.sub(r"\s*(?:\||:)\s*(?=-|$)", "", title)
    title = re.sub(r"\s*-\s*(?=-|$)", "", title)
    return re.sub(r"\s+", " ", title).strip(" -:|")


def _fit_title(title: str, genre_text: str, limit: int = YOUTUBE_TITLE_LIMIT) -> str:
    """Shrink an auto-generated title to YouTube's cap, dropping the least
    useful part first.

    A Vietnamese book title plus a chapter name routinely runs past 100
    characters, so composing without a length budget made the whole patch
    unpublishable. The genre suffix is shortened first - trailing genres are
    dropped one by one (the full list is still in `tags`), keeping as many as
    fit - and only when not even one genre fits is the remaining text cut short.
    """
    if len(title) <= limit:
        return title
    suffix = f" | {genre_text}"
    if genre_text and title.endswith(suffix):
        title = title[: -len(suffix)]
        genres = split_tags(genre_text)
        while genres:
            candidate = f"{title} | {', '.join(genres)}"
            if len(candidate) <= limit:
                return candidate
            genres.pop()
        if len(title) <= limit:
            return title
    return title[: limit - 1].rstrip(" -:|") + "…"


def _validate_override(override: dict) -> dict:
    if not isinstance(override, dict) or any(k not in OVERRIDE_FIELDS for k in override):
        raise ValueError("invalid override field")
    for key in ("title", "description", "genre_tags"):
        if key in override and not isinstance(override[key], str):
            raise ValueError(f"{key} must be a string")
    if "tags" in override and (not isinstance(override["tags"], (str, list)) or (isinstance(override["tags"], list) and not all(isinstance(v, str) for v in override["tags"]))):
        raise ValueError("tags must be a string or list of strings")
    if "privacy_status" in override and override["privacy_status"] not in {"private", "unlisted", "public"}:
        raise ValueError("invalid privacy status")
    if "playlist" in override:
        playlist = override["playlist"]
        if not isinstance(playlist, dict) or playlist.get("mode", "none") not in {"none", "existing"} or not isinstance(playlist.get("playlist_id", ""), str):
            raise ValueError("invalid playlist")
    return override


_HASHTAG_SPLIT_RE = re.compile(r"\W+")


def _hashtag(text: str) -> str:
    words = [word for word in _HASHTAG_SPLIT_RE.split(text or "") if word]
    return "#" + "".join(word[0].upper() + word[1:] for word in words) if words else ""


def _hashtags(book_title: str, genre_text: str) -> str:
    """Hashtags from the book's series name and its genres.

    Everything after the first " - " in a book title is edition noise
    ("... - Tập 1 - Long Phi"), so only the series name becomes a tag.
    """
    sources = [(book_title or "").split(" - ")[0], *split_tags(genre_text), "audiobook"]
    tags: list[str] = []
    for source in sources:
        tag = _hashtag(source)
        if tag and tag not in tags:
            tags.append(tag)
    return " ".join(tags[:8])


def _chapter_lines(chapter_titles) -> list[str]:
    """Tên chương cho khối "Nội dung" của description, khử trùng lặp."""
    if not isinstance(chapter_titles, (list, tuple)):
        return []
    titles = [title.strip() for title in chapter_titles if isinstance(title, str) and title.strip()]
    return list(dict.fromkeys(titles))


# Dòng "mm:ss Tên chương" của khối timeline cũ (YouTube chapter marker).
_TIMESTAMP_LINE_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?\s+\S")
_TIMESTAMP_PREFIX_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?\s+")


def _description_blocks(text: str) -> list[list[str]]:
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in (text or "").splitlines():
        if line.strip():
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


def _chapter_block_lines(description: str) -> list[str] | None:
    """Các dòng thân của khối chương đang có trong description, None nếu không có.

    Nhận cả khối hiện tại ("📖 Nội dung:") lẫn khối timeline cũ ("mm:ss Tên
    chương") để video đã đăng trước đây vẫn chuyển được sang danh sách tên chương.
    """
    blocks = _description_blocks(description)
    for block in blocks:
        if block[0].strip() == CHAPTER_SECTION_HEADING:
            return block[1:]
    return next((block for block in blocks if _is_timestamp_block(block)), None)


def _is_timestamp_block(block: list[str]) -> bool:
    """Khối toàn dòng "mm:ss Tên chương" — dấu vết timeline của bản cũ."""
    return len(block) >= 2 and all(_TIMESTAMP_LINE_RE.match(line.strip()) for line in block)


def chapter_titles_from_description(description: str) -> list[str]:
    """Tên chương đang hiển thị trong description (bỏ tiền tố mốc thời gian cũ)."""
    body = _chapter_block_lines(description)
    if body is None:
        return []
    return _chapter_lines([_TIMESTAMP_PREFIX_RE.sub("", line.strip()) for line in body if line.strip() != "…"])


def _without_chapter_block(description: str) -> str:
    """Bỏ khối chương cũ khỏi description do tác giả viết.

    Khối do bản cũ sinh ra có tiêu đề "📖 Nội dung:"; bản cũ hơn nữa nối thẳng
    danh sách mốc thời gian "mm:ss Tên chương" vào cuối. Cả hai đều bị gỡ để khối
    chương mới (tên chương, hoặc không có gì khi tắt cờ) thay chỗ. Danh sách mốc
    thời gian do tác giả tự đặt giữa bài thì để nguyên.
    """
    blocks = _description_blocks(description)
    kept = [
        block for index, block in enumerate(blocks)
        if block[0].strip() != CHAPTER_SECTION_HEADING
        and not (index == len(blocks) - 1 and _is_timestamp_block(block))
    ]
    return "\n\n".join("\n".join(block) for block in kept).strip()


def apply_chapter_block(description: str, chapter_titles, show: bool) -> str:
    """Đặt lại khối danh sách chương của một description đã có.

    ``show`` True: khối cũ (timeline hoặc danh sách) được thay bằng danh sách tên
    chương — dùng ``chapter_titles`` khi có, không thì tái dùng tên đang hiển thị.
    ``show`` False: gỡ hẳn khối chương. Phần mô tả còn lại giữ nguyên.
    """
    text = _without_chapter_block(description or "")
    if not show:
        return text
    titles = _chapter_lines(chapter_titles) if chapter_titles else []
    if not titles:
        # Tái dùng nguyên dòng đang hiển thị, kể cả mốc thời gian, để không mất
        # chapter marker của video đã đăng.
        body = _chapter_block_lines(description or "") or []
        titles = _chapter_lines([line for line in body if line.strip() != "…"])
    if not titles:
        return text
    block = "\n".join([CHAPTER_SECTION_HEADING, *titles])
    return f"{text}\n\n{block}" if text else block


def playlist_url(playlist_id) -> str:
    """Watch-page URL of a playlist, or "" when there is no playlist to link."""
    playlist_id = (playlist_id or "").strip() if isinstance(playlist_id, str) else ""
    return f"{PLAYLIST_URL_PREFIX}{playlist_id}" if playlist_id else ""


def _playlist_lines(playlist) -> list[str]:
    """The "follow the whole book" block, empty unless a playlist is configured."""
    if not isinstance(playlist, dict) or playlist.get("mode") != "existing":
        return []
    url = playlist_url(playlist.get("playlist_id"))
    return [f"{PLAYLIST_LINK_LABEL} {url}", PLAYLIST_FOLLOW_LINE] if url else []


def _music_lines(music) -> list[str]:
    if not isinstance(music, dict) or not (music.get("name") or "").strip():
        return []
    lines = [f"🎵 Nhạc nền: {music['name'].strip()}"]
    lines += [text.strip() for text in (music.get("description"), music.get("license")) if (text or "").strip()]
    return lines


def _scene_music_lines(tracks) -> list[str]:
    """Ghi nguồn nhạc nền theo cảnh. Dòng đầu của ``license`` là tên bản nhạc và tác giả,
    phần sau là giấy phép; các bản cùng giấy phép dùng chung một lần ghi, vì một tập có
    thể dùng cả chục bản mà mô tả YouTube chỉ có 5000 ký tự."""
    groups: dict[str, list[str]] = {}
    for track in tracks or []:
        first, _, terms = (track.get("license") or "").strip().partition("\n")
        names = groups.setdefault(terms.strip(), [])
        if (first or track.get("name") or "") not in names:
            names.append(first or track.get("name") or "")
    if not groups:
        return []
    lines = ["🎵 Nhạc nền theo cảnh:"]
    for terms, names in groups.items():
        lines += [name for name in names if name]
        lines += terms.splitlines()
    return lines


def _fit_description(blocks: list[list[str]], limit: int = YOUTUBE_DESCRIPTION_LIMIT) -> str:
    """Join the description blocks, shortening the chapter list until it fits.

    The chapter list is the only unbounded section - a book split into few, long
    patches can carry hundreds of chapters - so it is what gets cut, never the
    music credits, which exist to satisfy the track's licence.
    """
    blocks = [list(block) for block in blocks if block]

    def render() -> str:
        return "\n\n".join("\n".join(block) for block in blocks)

    if len(render()) <= limit:
        return render()
    chapters = next((block for block in blocks if block[0] == CHAPTER_SECTION_HEADING), None)
    if chapters is not None:
        chapters.append("…")
        while len(render()) > limit and len(chapters) > 2:
            del chapters[-2]
    text = render()
    return text if len(text) <= limit else text[:limit].rstrip()


def _chapter_excerpt(chapter, limit: int = CHAPTER_EXCERPT_CHARS) -> str:
    """Đoạn mở đầu của chương trên một dòng, luôn ngắt ở cuối câu.

    Bỏ dấu ngoặc nhọn vì YouTube từ chối description chứa chúng, và bỏ tiêu đề
    chương nếu phần thân lặp lại nó. Đoạn trích ưu tiên dừng đúng dấu chấm/câu
    hỏi/chấm than rơi gần cuối giới hạn; chỉ khi cả đoạn văn không có dấu ngắt
    câu nào mới lùi về ranh giới từ.
    """
    if not isinstance(chapter, dict):
        return ""
    text = chapter.get("text") or ""
    title = (chapter.get("title") or "").strip()
    text = text.lstrip()
    if title and text.startswith(title):
        text = text[len(title):]
    text = " ".join(re.sub(r"[<>]", "", text).split()).lstrip(" :.-–—")
    if len(text) <= limit:
        return text
    marks = ".!?…"
    head = text[:limit]
    sentence_end = max(head.rfind(mark) for mark in marks)
    if sentence_end > 0:
        return head[:sentence_end + 1]
    # Không có dấu ngắt câu trong phần đầu: nới tới dấu kế tiếp (tối đa gấp đôi
    # giới hạn) để đoạn trích không dừng giữa câu.
    tail = text[limit:limit * 2]
    next_ends = [tail.find(mark) for mark in marks]
    next_ends = [index for index in next_ends if index >= 0]
    if next_ends:
        return text[:limit + min(next_ends) + 1]
    return head.rsplit(" ", 1)[0].rstrip(" ,;:") + "…"


def render_playlist_description(book_title: str, config: dict) -> str:
    """Ô "Mô tả" của sách, dựng cho playlist; rỗng nếu nó phụ thuộc vào từng tập.

    Playlist thuộc cả cuốn sách nên chỉ nhận placeholder cấp sách: một mô tả chứa
    {episode_number} sẽ khác nhau ở mỗi tập và bị nối thêm vào playlist mỗi lần đăng.
    """
    template = config.get("description") or ""
    genre_text = ", ".join(split_tags(config.get("genre_tags") or ""))
    try:
        return template.format(book_title=book_title, genre_tags=genre_text).strip()
    except (KeyError, ValueError, IndexError):
        return ""


def _default_description(values: dict, chapter_titles, music, extra: str = "", playlist_lines=(), excerpt: str = "", chapters_shown: bool = True, scene_music=()) -> str:
    """Fallback description so videos never upload with an empty one."""
    line = f"Tập {values['episode_number']} - {format_chapter_range(values['chapter_start'], values['chapter_end'])}"
    if values["patch_name"]:
        line += f": {values['patch_name']}"
    header = [values["book_title"], line]
    if values["genre_tags"]:
        header.append(f"Thể loại: {values['genre_tags']}")
    chapters = _chapter_lines(chapter_titles) if chapters_shown else []
    return _fit_description([
        [excerpt] if excerpt else [],
        header,
        list(playlist_lines),
        [CHAPTER_SECTION_HEADING, *chapters] if chapters else [],
        _music_lines(music),
        _scene_music_lines(scene_music),
        extra.split("\n") if extra else [],
        [_hashtags(values["book_title"], values["genre_tags"])],
    ])


def audio_duration_seconds(path) -> float:
    """Độ dài file audio theo giây, 0.0 nếu không đọc được."""
    try:
        return audio_info(path).duration
    except (OSError, TypeError, ValueError, RuntimeError, sf.SoundFileError):
        return 0.0


def _timeline_chapter_titles(patch) -> list[str]:
    """Tên các chương trong timeline của *WAV*, dùng khi context không có chapter_titles."""
    audio_path = getattr(patch, "audio_path", None)
    if not audio_path:
        return []
    try:
        timeline = load_timeline(audio_path)
    except (OSError, TypeError, ValueError, UnicodeDecodeError, KeyError, json.JSONDecodeError, sf.SoundFileError):
        return []
    if not timeline:
        return []
    return [chapter["title"] for chapter in timeline["chapters"]]


INTRO_CHAPTER_TITLE = "Giới thiệu"
# YouTube chỉ tạo chapter khi mốc đầu là 00:00, có ít nhất 3 mốc và mỗi đoạn dài ≥ 10 giây.
_MIN_CHAPTER_SECONDS = 10
_MIN_CHAPTER_MARKERS = 3


def _format_timestamp(seconds: int) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def timeline_chapter_lines(patch) -> list[str]:
    """Các dòng "mm:ss Tên chương" từ timeline của WAV, [] khi không dựng được.

    Đoạn trước chương đầu (intro TTS) thành mốc "00:00 Giới thiệu" nếu đủ dài để
    YouTube nhận làm chapter; ngắn hơn thì chương đầu được kéo về 00:00. Timeline
    không đạt điều kiện chapter của YouTube thì trả [] để nơi gọi dùng tên chương.
    """
    audio_path = getattr(patch, "audio_path", None)
    if not audio_path:
        return []
    try:
        timeline = load_timeline(audio_path)
    except (OSError, TypeError, ValueError, UnicodeDecodeError, KeyError, json.JSONDecodeError, sf.SoundFileError):
        return []
    if not timeline:
        return []
    rate = timeline["sample_rate"]
    marks = [(chapter["start_frame"] // rate, chapter["title"].strip()) for chapter in timeline["chapters"]]
    if marks[0][0] >= _MIN_CHAPTER_SECONDS:
        marks.insert(0, (0, INTRO_CHAPTER_TITLE))
    else:
        marks[0] = (0, marks[0][1])
    total = timeline["total_frames"] // rate
    starts = [start for start, _ in marks]
    if (len(marks) < _MIN_CHAPTER_MARKERS
            or any(b - a < _MIN_CHAPTER_SECONDS for a, b in zip(starts, starts[1:]))
            or total - starts[-1] < _MIN_CHAPTER_SECONDS):
        return []
    return [f"{_format_timestamp(start)} {title}" for start, title in marks]


def patch_chapter_lines(patch, chapter_titles) -> list[str]:
    """Dòng cho khối chương: có mốc thời gian khi timeline hợp lệ, không thì tên chương."""
    return timeline_chapter_lines(patch) or _chapter_lines(list(chapter_titles or []))


def _chapters_block(chapter_titles) -> str:
    """Khối "📖 Nội dung:" liệt kê tên chương, hoặc "" khi không có tên nào."""
    chapters = _chapter_lines(chapter_titles)
    return "\n".join([CHAPTER_SECTION_HEADING, *chapters]) if chapters else ""


def resolve_patch_youtube_metadata(book, patch, override: dict | None, context: dict | None = None, config: dict | None = None) -> dict:
    raw = _json_object(book.automation_config, {})
    config = validate_book_youtube_config(config if config is not None else raw.get("youtube", {}))
    override = _validate_override({k: v for k, v in _json_object(override, {}).items() if k in OVERRIDE_FIELDS})
    genre_value = override.get("genre_tags") or override.get("tags") or config["genre_tags"]
    if isinstance(genre_value, list):
        genre_value = ",".join(genre_value)
    if not isinstance(genre_value, str):
        raise ValueError("genre_tags override must be a string")
    genre_text = ", ".join(split_tags(genre_value))
    chapter_start, chapter_end, patch_name = resolve_patch_chapter_range(patch)
    values = {"book_title": book.title, "episode_number": patch.patch_index + 1, "chapter_start": chapter_start, "chapter_end": chapter_end, "patch_name": patch_name, "genre_tags": genre_text}
    try:
        template = config["title_template"]
        if not values["patch_name"]:
            template = template.replace(": {patch_name}", "")
        if not genre_text:
            template = template.replace(" | {genre_tags}", "")
        title = _clean_title(template.format(**values))
    except (KeyError, ValueError, IndexError) as exc:
        raise ValueError("invalid title template") from exc
    explicit_title = bool(override.get("title"))
    title = override.get("title") or title
    title = _clean_title(title) if not explicit_title else title.strip()
    if genre_text and not explicit_title:
        suffix = f" | {genre_text}"
        if not title.endswith(suffix):
            title = title.rstrip(" |:") + suffix
    description_template = override.get("description") or config["description"]
    try:
        description = description_template.format(**values)
    except (KeyError, ValueError, IndexError) as exc:
        raise ValueError("invalid description template") from exc
    context = context if isinstance(context, dict) else {}
    chapter_titles = list(context.get("chapter_titles") or []) or _timeline_chapter_titles(patch)
    if config["chapters_enabled"]:
        # Có timeline hợp lệ thì mỗi dòng mang mốc thời gian (YouTube chapter marker).
        chapter_titles = patch_chapter_lines(patch, chapter_titles)
    if not chapter_titles and config["chapters_enabled"]:
        # Video không còn patch/timeline nhưng description đang có danh sách chương:
        # giữ nguyên tên chương đó thay vì xoá khối khi dựng lại mô tả.
        chapter_titles = chapter_titles_from_description(description)
    chapters_block = _chapters_block(chapter_titles) if config["chapters_enabled"] else ""
    extra = render_description_extra(config["description_extra"])
    playlist = {**config["playlist"], **(override.get("playlist") or {})}
    playlist = validate_book_youtube_config({**config, "playlist": playlist})["playlist"]
    playlist_block = _playlist_lines(playlist)
    # Mô tả của sách giờ thuộc về playlist; video mở bằng đoạn trích chương đầu của
    # patch. Mô tả viết riêng cho patch vẫn thắng, và sách vẫn là phương án dự phòng
    # khi patch không có chữ để trích.
    excerpt = _chapter_excerpt(context.get("first_chapter"))
    if excerpt and not override.get("description"):
        description = ""
    if description.strip():
        # An author-written description keeps its own opening. A chapter block left by
        # an older build (timeline markers or an old name list) is dropped and rebuilt
        # below from the current setting, so the block always comes at the same place.
        description = _without_chapter_block(description)
    if not description.strip():
        # The generated description already places the chapter list inside itself,
        # so only an author-written description gets the block appended.
        description = _default_description(
            values, chapter_titles, context.get("music"), extra, playlist_block, excerpt,
            chapters_shown=config["chapters_enabled"], scene_music=context.get("scene_music"))
    else:
        # Giấy phép nhạc bắt buộc ghi nguồn, nên phần này được chỗ trước các khối tuỳ chọn.
        credit = "\n".join(_scene_music_lines(context.get("scene_music")))
        if credit and credit not in description:
            description = f"{description[:YOUTUBE_DESCRIPTION_LIMIT - len(credit) - 2].rstrip()}\n\n{credit}"
        # The playlist link sits above the chapter list, and the extended block last.
        if playlist_block and playlist_url(playlist["playlist_id"]) not in description:
            candidate = f"{description.rstrip()}\n\n" + "\n".join(playlist_block) if description else "\n".join(playlist_block)
            if len(candidate) <= YOUTUBE_DESCRIPTION_LIMIT:
                description = candidate
        if chapters_block:
            candidate = f"{description}\n\n{chapters_block}" if description else chapters_block
            if len(candidate) <= YOUTUBE_DESCRIPTION_LIMIT:
                description = candidate
        if extra and not description.rstrip().endswith(extra):
            candidate = f"{description.rstrip()}\n\n{extra}" if description.strip() else extra
            if len(candidate) <= YOUTUBE_DESCRIPTION_LIMIT:
                description = candidate
    if not explicit_title:
        title = _fit_title(title, genre_text)
    privacy = override.get("privacy_status") or config["privacy_status"]
    if not isinstance(title, str) or not title or len(title) > YOUTUBE_TITLE_LIMIT:
        raise ValueError("title must be 1-100 characters")
    if not isinstance(description, str) or len(description) > 5000:
        raise ValueError("description exceeds 5000 characters")
    if privacy not in {"private", "unlisted", "public"}:
        raise ValueError("invalid privacy status")
    tags = split_tags(genre_value)
    # Tự động gắn nhãn AI nếu cấu hình bật — sinh nhãn từ tiêu đề + mô tả rồi gộp
    # vào tags (khử trùng lặp, giữ thứ tự).
    if config.get("auto_ai_labels"):
        try:
            from app.youtube import generate_ai_labels
            ai_labels = generate_ai_labels(title, description)
            tags = list(dict.fromkeys(tags + ai_labels))
        except Exception:
            pass
    return {"title": title, "description": description, "playlist_description": render_playlist_description(book.title, config),
            "tags": tags, "privacy_status": privacy, "youtube": playlist}


def get_book_youtube_config(conn, book_id: int) -> dict:
    row = conn.execute("SELECT automation_config FROM book WHERE id = ?", (book_id,)).fetchone()
    cfg = validate_book_youtube_config(_json_object((row[0] if row else None), {}).get("youtube", {}))
    # Nội dung mở rộng mặc định để trống thì lấy từ Cấu hình chung (nếu có) và
    # bắt buộc bật — khối này sinh ra để tránh rủi ro bản quyền.
    try:
        from app.production_defaults import _global_group
        if description_extra_is_default(cfg.get("description_extra")):
            global_cfg = _global_group(conn, "youtube")
            extra = dict(global_cfg.get("description_extra") or cfg.get("description_extra") or {})
            extra["enabled"] = True
            cfg = {**cfg, "description_extra": extra}
    except Exception:
        pass
    return cfg


def save_book_youtube_config(conn, book_id: int, config: dict) -> None:
    validated = validate_book_youtube_config(config)
    row = conn.execute("SELECT automation_config FROM book WHERE id = ?", (book_id,)).fetchone()
    raw = _json_object(row[0] if row else None, {})
    raw["youtube"] = validated
    conn.execute("UPDATE book SET automation_config = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (json.dumps(raw), book_id))
    conn.commit()
    from app.production_defaults import set_book_group_mode_db
    set_book_group_mode_db(conn, book_id, "youtube", "custom")


def get_patch_youtube_override(conn, patch_id: int) -> dict:
    row = conn.execute("SELECT youtube_override FROM patch WHERE id = ?", (patch_id,)).fetchone()
    return _json_object(row[0] if row else None, {})


def save_patch_youtube_override(conn, patch_id: int, override: dict) -> None:
    _validate_override(override)
    normalized = {key: value for key, value in override.items() if value != ""}
    conn.execute("UPDATE patch SET youtube_override = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (json.dumps(normalized), patch_id))
    conn.commit()
