"""Dò tên video YouTube và gắn lại URL video với patch tương ứng.

Nguồn ứng viên gồm:
- `youtube_uploads` đã upload xong (`status='done'`, có `youtube_video_id`).
- Bảng `videos` cũ (có `youtube_video_id`), kể cả video chưa có dòng
  `youtube_uploads`. Khi áp dụng, một dòng `youtube_uploads` hoàn tất sẽ được
  tạo để `patch_pipeline` trỏ tới và UI hiển thị được link YouTube.
- Video trong playlist YouTube của sách mà app chưa biết (đăng tay, đăng từ máy
  khác...). Playlist do ``load_book_playlist`` đọc trước, ngoài db_lock.

Cách dò tên video:
- Chuẩn hoá tên sách (bỏ dấu tiếng Việt, không phân biệt hoa thường, bỏ dấu
  câu) và so khớp chính xác; nếu không có thì so khớp token (ít nhất 2 từ và
  >= 60% token của tên sách).
- Số đầu tiên trong tiêu đề (không tính số nằm trong tên sách) là số patch:
  `patch_index = n - 1`. Các số phía sau, kể cả `Chương a-b`, bị bỏ qua.
- Riêng khi số đầu tiên được viết là `Chương a` / `Chương a-b` thì đó là số
  chương: chọn patch có `chapter_no_start/chapter_no_end` bao trọn khoảng đó,
  nếu nhiều patch chồng nhau thì chọn khoảng hẹp nhất.
- Video cũ có `patch_id` thuộc sách thì dùng liên kết trực tiếp; nếu không có
  thì dò theo tên video.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from app import repository
from app.youtube_metadata import resolve_patch_chapter_range

logger = logging.getLogger(__name__)

_CHAPTER_RE = re.compile(
    r"\b(?:chuong|chapter)\s*(\d+)(?:\s*(?:-|–|—|~|den|toi)\s*(\d+))?\b",
    re.IGNORECASE,
)
_VALID_PRIVACY = {"private", "unlisted", "public"}
# Tiêu đề YouTube trả về cho video đã xoá / bị ẩn trong playlist.
_UNAVAILABLE_TITLES = {"Deleted video", "Private video"}
_ACTIVE_UPLOAD_STATUSES = {"claiming", "queued", "pending", "uploading"}
# Các stage pipeline chưa kết thúc (hoặc đang lỗi chờ xử lý): không ghi đè
# mapping khi pipeline đang dở. Chỉ 'published' / 'cancelled' mới được remap.
_BUSY_STAGES = {"thumbnail", "video", "upload", "thumbnail_setting", "playlist", "auth_required"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fold(text) -> str:
    """Bỏ dấu tiếng Việt + lowercase, giữ dấu câu để regex khoảng chương còn gạch nối."""
    value = str(text or "").replace("đ", "d").replace("Đ", "D")
    value = unicodedata.normalize("NFD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return value.casefold()


def _norm(text) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", _fold(text))).strip()


def _load_books(conn: sqlite3.Connection) -> list[dict]:
    books = []
    for row in conn.execute("SELECT id, title FROM book ORDER BY id"):
        norm = _norm(row["title"])
        books.append({
            "id": int(row["id"]),
            "title": row["title"] or "",
            "norm": norm,
            "compact": norm.replace(" ", ""),
            "tokens": set(norm.split()),
        })
    return books


def _detect_book(books: list[dict], title: str) -> tuple[dict | None, str]:
    """Tìm sách khớp với tiêu đề video. Trả về (book, cách khớp)."""
    nt = _norm(title)
    if not nt:
        return None, "empty"
    compact_title = nt.replace(" ", "")
    exact = [
        book for book in books
        if book["norm"] and (book["norm"] in nt or (book["compact"] and book["compact"] in compact_title))
    ]
    if exact:
        return max(exact, key=lambda book: (len(book["norm"]), -book["id"])), "exact"
    tokens = set(nt.split())
    ranked: list[tuple[float, int, dict]] = []
    for book in books:
        book_tokens = book["tokens"]
        if not book_tokens:
            continue
        hits = len(book_tokens & tokens)
        if hits < 2:
            continue
        ratio = hits / len(book_tokens)
        if ratio >= 0.6:
            ranked.append((ratio, hits, book))
    if not ranked:
        return None, "no_match"
    ranked.sort(key=lambda item: (item[0], item[1], len(item[2]["norm"]), -item[2]["id"]), reverse=True)
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0] and ranked[0][1] == ranked[1][1]:
        return None, "ambiguous"
    return ranked[0][2], "tokens"


def _parse_title_number(title: str, book_title: str = "") -> tuple[str, int, int] | None:
    """Số đầu tiên trong tiêu đề, bỏ qua số thuộc tên sách.

    Trả về ``("episode", n, n)``, hoặc ``("chapter", a, b)`` khi số đó được viết là
    "Chương a" / "Chương a-b"; None khi tiêu đề không có số.
    """
    text = _fold(title)
    name = _fold(book_title).strip()
    if name:
        text = text.replace(name, " ", 1)
    number = re.search(r"\d+", text)
    if not number:
        return None
    chapter = _CHAPTER_RE.search(text)
    if chapter and chapter.start(1) == number.start():
        start = int(chapter.group(1))
        end = int(chapter.group(2) or start)
        return "chapter", min(start, end), max(start, end)
    value = int(number.group())
    return "episode", value, value


def _patch_range(patch: dict) -> tuple[int, int] | None:
    start = patch.get("chapter_no_start")
    end = patch.get("chapter_no_end")
    if start is None or end is None:
        match = _CHAPTER_RE.search(_fold(patch.get("name") or ""))
        if not match:
            return None
        start = int(match.group(1))
        end = int(match.group(2) or start)
    try:
        start, end = int(start), int(end)
    except (TypeError, ValueError):
        return None
    if end < start:
        start, end = end, start
    return start, end


def _match_chapter(
    patch_ranges: list[tuple[dict, int, int]], start: int, end: int,
) -> tuple[dict | None, str]:
    contained = [
        (pe - ps, ps, patch)
        for patch, ps, pe in patch_ranges
        if ps <= start and end <= pe
    ]
    if contained:
        contained.sort(key=lambda item: (item[0], item[1], item[2]["patch_index"]))
        if len(contained) == 1 or contained[0][0] < contained[1][0]:
            return contained[0][2], "chapter"
        return None, "chapter_ambiguous"
    overlapping = [
        (pe - ps, ps, patch)
        for patch, ps, pe in patch_ranges
        if not (pe < start or ps > end)
    ]
    if len(overlapping) == 1:
        return overlapping[0][2], "chapter"
    if len(overlapping) > 1:
        return None, "chapter_ambiguous"
    return None, "chapter_out_of_range"


def _detect_patch(
    patches_by_index: dict[int, dict],
    patch_ranges: list[tuple[dict, int, int]],
    title: str,
    book_title: str = "",
) -> tuple[dict | None, str]:
    if not patches_by_index:
        return None, "book_has_no_patches"
    found = _parse_title_number(title, book_title)
    if found is None:
        return None, "no_episode_or_chapter"
    kind, start, end = found
    if kind == "chapter":
        return _match_chapter(patch_ranges, start, end)
    patch = patches_by_index.get(start - 1)
    return (patch, "episode") if patch is not None else (None, "episode_missing")


def _timestamp(value) -> float:
    if value is None:
        return 0.0
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _parse_tags(value) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    return [part.strip() for part in text.split(",") if part.strip()]


def _pipeline_is_active(conn: sqlite3.Connection, patch_id: int, row: dict) -> bool:
    if not row:
        return False
    if row.get("youtube_upload_id") and (row.get("upload_status") or "") in _ACTIVE_UPLOAD_STATUSES:
        return True
    if (row.get("stage") or "") in _BUSY_STAGES:
        return True
    live_job = conn.execute(
        """SELECT 1 FROM job
            WHERE status IN ('pending', 'running', 'cancelling')
              AND (patch_id=? OR (job_type='patch_video' AND json_extract(payload_json, '$.patch_id')=?))
            LIMIT 1""",
        (patch_id, patch_id),
    ).fetchone()
    return live_job is not None


def _snapshot_for(
    conn: sqlite3.Connection, book, patch, *, upload: dict | None = None,
    legacy: dict | None = None,
) -> dict:
    if upload:
        raw = upload.get("metadata_snapshot")
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict) and parsed:
                return parsed
    try:
        from app.production_defaults import get_effective_youtube_config
        from app.youtube_metadata import (
            get_patch_youtube_override,
            resolve_patch_youtube_metadata,
        )

        config = dict(get_effective_youtube_config(conn, book))
        # Nhãn AI gọi model mạng cho từng patch; remap chỉ cần snapshot, không
        # được bật sinh nhãn tự động (có thể chậm/không có mạng).
        config["auto_ai_labels"] = False
        context = {**repository.build_patch_metadata_context(conn, book, patch), "intro_seconds": 0.0}
        metadata = resolve_patch_youtube_metadata(
            book, patch, get_patch_youtube_override(conn, patch.id), context, config=config,
        )
        metadata["automation"] = {"youtube": metadata.pop("youtube")}
        chapter_start, chapter_end, patch_name = resolve_patch_chapter_range(patch)
        metadata["playlist_template_values"] = {
            "book_title": book.title,
            "episode_number": patch.patch_index + 1,
            "chapter_start": chapter_start,
            "chapter_end": chapter_end,
            "patch_name": patch_name,
            "genre_tags": ",".join(metadata.get("tags", [])),
        }
        return metadata
    except Exception:  # noqa: BLE001 - snapshot chỉ để lưu vết, không được chặn remap
        logger.warning("không dựng được metadata snapshot cho patch %s", getattr(patch, "id", None), exc_info=True)
    source = upload or legacy or {}
    title = (source.get("title") or "").strip() or f"{book.title} - PHẦN {patch.patch_index + 1}"
    tags = _parse_tags(source.get("tags"))
    privacy = source.get("privacy_status") or source.get("privacy") or "private"
    if privacy not in _VALID_PRIVACY:
        privacy = "private"
    chapter_start = getattr(patch, "chapter_no_start", None)
    chapter_end = getattr(patch, "chapter_no_end", None)
    return {
        "title": title,
        "description": source.get("description") or "",
        "playlist_description": "",
        "tags": tags,
        "privacy_status": privacy,
        "automation": {"youtube": {
            "mode": "none", "playlist_id": "", "title_template": "{book_title}",
            "description_template": "",
        }},
        "playlist_template_values": {
            "book_title": book.title,
            "episode_number": patch.patch_index + 1,
            "chapter_start": chapter_start if chapter_start is not None else patch.chapter_start,
            "chapter_end": chapter_end if chapter_end is not None else patch.chapter_end,
            "patch_name": patch.name or "",
            "genre_tags": ",".join(tags),
        },
    }


def _default_youtube_account_id(conn: sqlite3.Connection) -> int | None:
    row = conn.execute(
        "SELECT id FROM social_account WHERE platform='youtube' ORDER BY is_default DESC, id LIMIT 1"
    ).fetchone()
    return int(row["id"]) if row else None


_PLAYLIST_CACHE_SECONDS = 600
_playlist_cache: dict[tuple[int | None, str], tuple[float, list[dict]]] = {}


def _book_playlists(conn: sqlite3.Connection, book) -> dict[str, bool]:
    """{playlist_id: chỉ dành cho sách này}. Playlist dùng chung nhiều sách thì tiêu
    đề phải có tên sách mới được nhận; playlist riêng thì không cần."""
    from app.production_defaults import get_effective_youtube_config, get_group_mode, parse_book_config

    config = get_effective_youtube_config(conn, book)
    configured = str((config.get("playlist") or {}).get("playlist_id") or "").strip()
    inherited = get_group_mode(parse_book_config(book), "youtube", book=book) == "inherit"
    ids = [configured] if configured else []
    ids += [str(row["playlist_id"]).strip() for row in conn.execute(
        "SELECT playlist_id FROM youtube_playlist_map WHERE book_id=? ORDER BY id", (book.id,))]
    result: dict[str, bool] = {}
    for playlist_id in dict.fromkeys(i for i in ids if i):
        shared = conn.execute(
            """SELECT 1 FROM book b WHERE b.id<>? AND (instr(coalesce(b.automation_config, ''), ?) > 0
                  OR EXISTS (SELECT 1 FROM youtube_playlist_map m WHERE m.book_id=b.id AND m.playlist_id=?))
                LIMIT 1""",
            (book.id, f'"{playlist_id}"', playlist_id),
        ).fetchone()
        result[playlist_id] = shared is None and not (inherited and playlist_id == configured)
    return result


def load_book_playlist(conn: sqlite3.Connection, book_id: int, *, refresh: bool = True) -> dict:
    """Đọc video trong (các) playlist của sách từ YouTube, 1 quota mỗi 50 video.

    Gọi mạng nên phải chạy ngoài db_lock. Không bao giờ raise vì lỗi YouTube: remap vẫn
    chạy được với dữ liệu trong DB, ``status``/``error`` cho người dùng biết là thiếu.
    ``refresh=False`` dùng lại kết quả vừa đọc (bấm áp dụng ngay sau khi xem trước)."""
    from app import youtube

    result: dict = {"status": "none", "error": None, "items": [], "account_id": None}
    book = repository.get_book(conn, book_id)
    playlists = _book_playlists(conn, book) if book is not None else {}
    if not playlists:
        return result
    errors: list[Exception] = []
    seen: set[str] = set()
    with youtube.use_book_account(conn, book_id):
        account_id = youtube.active_account_id()
        for playlist_id, dedicated in playlists.items():
            key = (account_id, playlist_id)
            cached = _playlist_cache.get(key)
            if refresh or cached is None or time.monotonic() - cached[0] > _PLAYLIST_CACHE_SECONDS:
                try:
                    rows = youtube.get_all_playlist_items(conn, playlist_id, part="snippet,contentDetails,status")
                except Exception as exc:  # noqa: BLE001 - quota/mất kết nối: vẫn mapping bằng DB
                    logger.warning("không đọc được playlist %s của sách %s: %s", playlist_id, book_id, exc)
                    errors.append(exc)
                    continue
                cached = _playlist_cache[key] = (time.monotonic(), rows)
            for row in cached[1]:
                video_id = str(row.get("video_id") or "").strip()
                if video_id and video_id not in seen:
                    seen.add(video_id)
                    result["items"].append({**row, "video_id": video_id, "dedicated": dedicated})
    result["account_id"] = account_id
    result["status"] = "error" if errors else "ok"
    if errors:
        text = str(errors[0])
        if "quota" in text.lower():
            text = "YouTube đã hết quota hôm nay"
        elif "not connected" in text.lower():
            text = "chưa kết nối kênh YouTube"
        result["error"] = text[:300]
    return result


def _playlist_title_owner(books: list[dict], book_id: int, title: str, dedicated: bool) -> bool | None:
    """Video trong playlist có thuộc sách không: True/False, None = không rõ."""
    nt = _norm(title)
    own = next((b for b in books if b["id"] == book_id), None)
    if own and own["norm"] and (own["norm"] in nt or own["compact"] in nt.replace(" ", "")):
        return True
    detected, how = _detect_book(books, title)
    if detected is not None and detected["id"] == book_id:
        return True
    if detected is not None and (how == "exact" or not dedicated):
        return False
    return True if dedicated else None


def _playlist_as_legacy(item: dict, legacy: dict | None) -> dict:
    """Video playlist dưới dạng dòng bảng ``videos`` để dùng chung đường ghi của video cũ."""
    published = str(item.get("published_at") or "").replace("Z", "+00:00") or None
    return {
        "id": (legacy or {}).get("id"),
        "file_path": (legacy or {}).get("file_path") or "",
        "tags": (legacy or {}).get("tags"),
        "title": str(item.get("title") or "").strip(),
        "description": str(item.get("description") or ""),
        "privacy": item.get("privacy"),
        "created_at": published,
        "updated_at": published,
        "playlist_id": item.get("playlist_id") or None,
        "from_playlist": True,
    }


def _public_item(item: dict) -> dict:
    return {key: value for key, value in item.items() if not key.startswith("_")}


def _build_plan(conn: sqlite3.Connection, book, book_id: int, *, playlist: dict | None = None,
                prefer_playlist: bool = False) -> dict:
    patch_rows = [dict(row) for row in conn.execute(
        "SELECT * FROM patch WHERE book_id=? ORDER BY patch_index", (book_id,)
    )]
    patches_by_id = {int(row["id"]): row for row in patch_rows}
    patches_by_index = {int(row["patch_index"]): row for row in patch_rows}
    patch_ranges: list[tuple[dict, int, int]] = []
    for row in patch_rows:
        chapter_range = _patch_range(row)
        if chapter_range:
            patch_ranges.append((row, chapter_range[0], chapter_range[1]))

    books = _load_books(conn)
    existing_pipelines: dict[int, dict] = {}
    for row in conn.execute(
        """SELECT pp.*, yu.youtube_video_id AS current_youtube_video_id
             FROM patch_pipeline pp
             JOIN patch p ON p.id = pp.patch_id
             LEFT JOIN youtube_uploads yu ON yu.id = pp.youtube_upload_id
            WHERE p.book_id=?""",
        (book_id,),
    ):
        item = dict(row)
        # Cột alias đè lên cột thật cùng tên nếu có; giữ nguyên giá trị hiện tại.
        item["current_youtube_video_id"] = row["current_youtube_video_id"]
        existing_pipelines[int(item["patch_id"])] = item

    pipeline_owner: dict[int, int] = {}
    for row in conn.execute(
        "SELECT patch_id, youtube_upload_id FROM patch_pipeline WHERE youtube_upload_id IS NOT NULL"
    ):
        pipeline_owner[int(row["youtube_upload_id"])] = int(row["patch_id"])

    legacy_by_yt: dict[str, list[dict]] = defaultdict(list)
    for row in conn.execute(
        """SELECT id, title, youtube_video_id, patch_id, book_id, file_path,
                  description, tags, privacy, upload_status, created_at, updated_at
             FROM videos
            WHERE youtube_video_id IS NOT NULL AND trim(youtube_video_id) <> ''"""
    ):
        item = dict(row)
        legacy_by_yt[str(item["youtube_video_id"]).strip()].append(item)

    candidates_by_patch: dict[int, list[dict]] = defaultdict(list)
    unresolved: list[dict] = []
    upload_by_yt: dict[str, dict] = {}
    claimed_by_other_book: set[str] = set()
    upload_yt_patches: dict[str, set[int]] = defaultdict(set)

    def _add_unresolved(source: str, *, upload_id=None, video_id=None, title="",
                        youtube_video_id="", reason="") -> None:
        unresolved.append({
            "source": source,
            "upload_id": upload_id,
            "video_id": video_id,
            "title": title or "",
            "youtube_video_id": youtube_video_id or "",
            "reason": reason,
        })

    # 1) Upload lịch sử (youtube_uploads).
    for raw in conn.execute(
        "SELECT * FROM youtube_uploads WHERE status='done' AND youtube_video_id IS NOT NULL ORDER BY id"
    ):
        upload = dict(raw)
        yt_id = str(upload["youtube_video_id"] or "").strip()
        if not yt_id:
            continue
        upload_by_yt[yt_id] = upload
        title = str(upload.get("title") or "").strip()
        detected_book, _ = _detect_book(books, title) if title else (None, "empty")
        patch = None
        match = None
        if detected_book is not None:
            if int(detected_book["id"]) != book_id:
                claimed_by_other_book.add(yt_id)
                continue
            patch, match = _detect_patch(patches_by_index, patch_ranges, title, book.title)
            if patch is None:
                source_patch = patches_by_id.get(upload.get("render_source_id")) if upload.get("render_source_id") else None
                if source_patch is not None:
                    patch, match = source_patch, "source"
                else:
                    _add_unresolved(
                        "upload", upload_id=upload["id"], title=title,
                        youtube_video_id=yt_id, reason=match,
                    )
                    continue
        else:
            source_patch = patches_by_id.get(upload.get("render_source_id")) if upload.get("render_source_id") else None
            if source_patch is None:
                # Không khớp sách nào và không trỏ patch của sách này: bỏ qua.
                continue
            patch, match = source_patch, "source"

        patch_id = int(patch["id"])
        owner_patch_id = pipeline_owner.get(int(upload["id"]))
        if owner_patch_id is not None and owner_patch_id != patch_id:
            _add_unresolved(
                "upload", upload_id=upload["id"], title=title,
                youtube_video_id=yt_id, reason="already_linked_other_patch",
            )
            continue
        legacy_rows = legacy_by_yt.get(yt_id) or []
        legacy = legacy_rows[0] if legacy_rows else None
        video_id = upload.get("video_id") or (legacy["id"] if legacy else None)
        video_path = upload.get("video_path") or (legacy["file_path"] if legacy else None)
        candidate = {
            "patch_id": patch_id,
            "patch": patch,
            "youtube_video_id": yt_id,
            "title": title,
            "source": "upload",
            "source_id": upload["id"],
            "match": match,
            "upload": upload,
            "upload_id": int(upload["id"]),
            "legacy": legacy,
            "video_id": video_id,
            "video_path": video_path,
            "uploaded_at": upload.get("uploaded_at") or upload.get("created_at"),
        }
        candidates_by_patch[patch_id].append(candidate)
        upload_yt_patches[yt_id].add(patch_id)

    # 2) Video cũ (bảng videos) — dùng liên kết patch_id trực tiếp nếu có, sau đó
    # mới dò tên. Nếu YouTube ID đã có dòng youtube_uploads done nhưng tên video
    # không tự khớp patch này thì tái sử dụng dòng upload đó thay vì tạo bản trùng.
    for yt_id, rows in legacy_by_yt.items():
        for legacy in rows:
            patch = None
            match = None
            title = str(legacy.get("title") or "").strip()
            if legacy.get("patch_id") is not None and int(legacy["patch_id"]) in patches_by_id:
                patch = patches_by_id[int(legacy["patch_id"])]
                match = "legacy_link"
            else:
                if not title:
                    if legacy.get("book_id") is not None and int(legacy["book_id"]) == book_id:
                        _add_unresolved(
                            "legacy", video_id=legacy["id"], title="",
                            youtube_video_id=yt_id, reason="missing_title",
                        )
                    continue
                detected_book, _ = _detect_book(books, title)
                if detected_book is not None:
                    if int(detected_book["id"]) != book_id:
                        continue
                    patch, match = _detect_patch(patches_by_index, patch_ranges, title, book.title)
                    if patch is None:
                        _add_unresolved(
                            "legacy", video_id=legacy["id"], title=title,
                            youtube_video_id=yt_id, reason=match,
                        )
                        continue
                elif legacy.get("book_id") is not None and int(legacy["book_id"]) == book_id:
                    patch, match = _detect_patch(patches_by_index, patch_ranges, title, book.title)
                    if patch is None:
                        _add_unresolved(
                            "legacy", video_id=legacy["id"], title=title,
                            youtube_video_id=yt_id, reason=match,
                        )
                        continue
                else:
                    continue
            patch_id = int(patch["id"])
            if patch_id not in patches_by_id:
                continue
            if patch_id in upload_yt_patches.get(yt_id, set()):
                # Upload hiện có đã khớp đúng patch này — không nhân đôi ứng viên.
                continue
            existing_upload = upload_by_yt.get(yt_id)
            if existing_upload is not None:
                owner_patch_id = pipeline_owner.get(int(existing_upload["id"]))
                if owner_patch_id is not None and owner_patch_id != patch_id:
                    _add_unresolved(
                        "legacy", video_id=legacy["id"], title=title,
                        youtube_video_id=yt_id, reason="already_linked_other_patch",
                    )
                    continue
                if yt_id in claimed_by_other_book:
                    _add_unresolved(
                        "legacy", video_id=legacy["id"], title=title,
                        youtube_video_id=yt_id, reason="youtube_id_other_book",
                    )
                    continue
            candidate = {
                "patch_id": patch_id,
                "patch": patch,
                "youtube_video_id": yt_id,
                "title": title or str((existing_upload or {}).get("title") or ""),
                "source": "legacy",
                "source_id": legacy["id"],
                "match": match,
                "upload": existing_upload,
                "upload_id": int(existing_upload["id"]) if existing_upload else None,
                "legacy": legacy,
                "video_id": (existing_upload.get("video_id") if existing_upload else None) or legacy["id"],
                "video_path": (
                    (existing_upload.get("video_path") if existing_upload else None)
                    or legacy.get("file_path")
                ),
                "uploaded_at": (
                    (existing_upload.get("uploaded_at") or existing_upload.get("created_at"))
                    if existing_upload
                    else (legacy.get("updated_at") or legacy.get("created_at"))
                ),
            }
            candidates_by_patch[patch_id].append(candidate)

    # 2b) Video trong playlist của sách mà hai nguồn trên chưa khớp được.
    playlist_items = (playlist or {}).get("items") or []
    playlist_yt = {item["video_id"] for item in playlist_items}
    matched_yt = {c["youtube_video_id"] for rows in candidates_by_patch.values() for c in rows}
    for item in playlist_items:
        yt_id = item["video_id"]
        title = str(item.get("title") or "").strip()
        if yt_id in matched_yt or title in _UNAVAILABLE_TITLES:
            continue
        existing_upload = upload_by_yt.get(yt_id)
        owner = pipeline_owner.get(int(existing_upload["id"])) if existing_upload else None
        # Bản ghi trong DB không khớp được thì xét lại bằng tiêu đề thật trên YouTube.
        unresolved[:] = [u for u in unresolved if u["youtube_video_id"] != yt_id]
        owned = _playlist_title_owner(books, book_id, title, bool(item.get("dedicated")))
        patch = None
        if owned is False:
            if not item.get("dedicated"):
                continue  # playlist chung: video của sách khác là bình thường
            match = "title_other_book"
        elif owned is None:
            match = "no_book_in_title"
        elif yt_id in claimed_by_other_book:
            match = "youtube_id_other_book"
        else:
            patch, match = _detect_patch(patches_by_index, patch_ranges, title, book.title)
            if patch is not None and owner is not None and owner != int(patch["id"]):
                patch, match = None, "already_linked_other_patch"
        if patch is None:
            _add_unresolved("playlist", title=title, youtube_video_id=yt_id, reason=match,
                            upload_id=existing_upload["id"] if existing_upload else None)
            continue
        legacy = _playlist_as_legacy(item, (legacy_by_yt.get(yt_id) or [None])[0])
        candidates_by_patch[int(patch["id"])].append({
            "patch_id": int(patch["id"]),
            "patch": patch,
            "youtube_video_id": yt_id,
            "title": title,
            "source": "playlist",
            "source_id": existing_upload["id"] if existing_upload else legacy["id"],
            "match": match,
            "upload": existing_upload,
            "upload_id": int(existing_upload["id"]) if existing_upload else None,
            "legacy": legacy,
            "video_id": (existing_upload or {}).get("video_id") or legacy["id"],
            "video_path": (existing_upload or {}).get("video_path") or legacy["file_path"],
            "uploaded_at": legacy["updated_at"],
        })

    # Dòng cũ trống tiêu đề không còn là lỗi khi chính video đó đã khớp qua nguồn khác.
    matched_yt = {c["youtube_video_id"] for rows in candidates_by_patch.values() for c in rows}
    unresolved[:] = [u for u in unresolved
                     if u["reason"] != "missing_title" or u["youtube_video_id"] not in matched_yt]

    # 3) Một YouTube ID không được gắn cho 2 patch khác nhau.
    yt_to_patches: dict[str, set[int]] = defaultdict(set)
    for patch_id, candidates in candidates_by_patch.items():
        for candidate in candidates:
            yt_to_patches[candidate["youtube_video_id"]].add(patch_id)
    conflicting_yt = {yt for yt, patch_ids in yt_to_patches.items() if len(patch_ids) > 1}
    if conflicting_yt:
        for patch_id in list(candidates_by_patch):
            kept = []
            for candidate in candidates_by_patch[patch_id]:
                if candidate["youtube_video_id"] in conflicting_yt:
                    _add_unresolved(
                        candidate["source"],
                        upload_id=candidate.get("upload_id"),
                        video_id=candidate.get("video_id"),
                        title=candidate["title"],
                        youtube_video_id=candidate["youtube_video_id"],
                        reason="conflicting_patches",
                    )
                    continue
                kept.append(candidate)
            candidates_by_patch[patch_id] = kept

    items: list[dict] = []
    duplicates: list[dict] = []
    for patch_id in sorted(
        candidates_by_patch,
        key=lambda pid: (int(patches_by_id[pid]["patch_index"]), pid),
    ):
        candidates = candidates_by_patch[patch_id]
        if not candidates:
            continue
        patch = patches_by_id[patch_id]
        existing = existing_pipelines.get(patch_id)
        existing_upload_id = int(existing["youtube_upload_id"]) if existing and existing.get("youtube_upload_id") else None
        existing_yt = str(existing.get("current_youtube_video_id") or "") if existing else ""

        def _rank(candidate: dict):
            linked = bool(
                (existing_upload_id is not None and candidate.get("upload_id") == existing_upload_id)
                or (existing_yt and candidate["youtube_video_id"] == existing_yt)
            )
            in_playlist = candidate["youtube_video_id"] in playlist_yt
            return (
                1 if prefer_playlist and in_playlist else 0,
                1 if linked else 0,
                1 if in_playlist else 0,
                _timestamp(candidate.get("uploaded_at")),
                1 if candidate["source"] == "upload" else 0,
                candidate.get("upload_id") or candidate.get("video_id") or 0,
            )

        ordered = sorted(candidates, key=_rank, reverse=True)
        winner = ordered[0]
        for loser in ordered[1:]:
            duplicates.append({
                "patch_id": patch_id,
                "patch_index": int(patch["patch_index"]),
                "youtube_video_id": loser["youtube_video_id"],
                "title": loser["title"],
                "source": loser["source"],
                "source_id": loser["source_id"],
                "kept_youtube_video_id": winner["youtube_video_id"],
                "reason": "duplicate_patch_slot",
                "playlist_conflict": loser["youtube_video_id"] in playlist_yt
                and winner["youtube_video_id"] not in playlist_yt,
            })

        same_as_current = bool(
            existing
            and (
                (existing_upload_id is not None and winner.get("upload_id") == existing_upload_id)
                or (existing_yt and winner["youtube_video_id"] == existing_yt)
            )
        )
        if same_as_current and (existing.get("stage") or "") == "published":
            status, reason = "unchanged", None
        elif existing and _pipeline_is_active(conn, patch_id, existing):
            status, reason = "skip", "pipeline_active"
        elif same_as_current:
            status, reason = "update", "sync_published_stage"
        elif existing:
            status, reason = "update", None
        else:
            status, reason = "create", None

        item = {
            "patch_id": patch_id,
            "patch_index": int(patch["patch_index"]),
            "name": patch.get("name") or "",
            "chapter_no_start": patch.get("chapter_no_start"),
            "chapter_no_end": patch.get("chapter_no_end"),
            "title": winner["title"],
            "youtube_video_id": winner["youtube_video_id"],
            "youtube_url": f"https://www.youtube.com/watch?v={winner['youtube_video_id']}",
            "source": winner["source"],
            "source_id": winner["source_id"],
            "upload_id": winner.get("upload_id"),
            "video_id": winner.get("video_id"),
            "match": winner["match"],
            "status": status,
            "reason": reason,
            "will_create_upload": winner.get("upload") is None,
            "previous_youtube_video_id": existing_yt or None,
            "_patch": patch,
            "_upload": winner.get("upload"),
            "_legacy": winner.get("legacy"),
            "_pipeline": existing,
        }
        items.append(item)

    return {
        "book_id": book_id,
        "items": items,
        "duplicates": duplicates,
        "unresolved": unresolved,
    }


def _existing_thumbnail_path(book, patch_obj, pipeline_row: dict | None) -> str | None:
    """Thumbnail đã render sẵn trên đĩa để pipeline trỏ tới (nếu có).

    Remap có thể chạy sau khi thumbnail Vault/overlay đã được vẽ nhưng pipeline
    chưa từng có dòng. Nhặt lại đường dẫn để VaultThumbsPanel biết thumbnail nào
    cần đẩy lên YouTube thay vì coi như chưa có.
    """
    pushed = getattr(patch_obj, "thumbnail_pushed_path", None)
    if pushed:
        return str(pushed)
    existing = (pipeline_row or {}).get("thumbnail_path")
    if existing:
        return str(existing)
    try:
        from app.image_overlay import (
            get_patch_overlay_path,
            get_patch_vault_thumbnail_path,
            vault_thumbnail_source,
        )

        source = vault_thumbnail_source(patch_obj)
        if source is not None:
            vault_path = get_patch_vault_thumbnail_path(
                int(book.id), int(patch_obj.patch_index), source
            )
            if vault_path.is_file():
                return str(vault_path)
        overlay_path = get_patch_overlay_path(int(book.id), int(patch_obj.patch_index))
        if overlay_path.is_file():
            return str(overlay_path)
    except Exception:  # noqa: BLE001 - metadata phụ, không được chặn remap
        logger.warning(
            "không tìm được thumbnail hiện có cho patch %s",
            getattr(patch_obj, "id", None),
            exc_info=True,
        )
    return None


def _apply_plan(conn: sqlite3.Connection, book, plan: dict, *, playlist_account_id: int | None = None) -> None:
    now = _now()
    items = plan["items"]
    default_account_id = _default_youtube_account_id(conn)
    try:
        for item in items:
            patch_obj = repository.get_patch(conn, int(item["patch_id"]))
            if patch_obj is None:
                continue
            existing_pipeline = item["_pipeline"]
            if item["status"] == "unchanged":
                # Pipeline đã published nhưng thiếu thumbnail_path (remap trước
                # đây tạo dòng khi thumbnail đã có sẵn): bổ sung để button cập
                # nhật thumbnail lên YouTube hoạt động.
                if existing_pipeline and not existing_pipeline.get("thumbnail_path"):
                    thumb_path = _existing_thumbnail_path(book, patch_obj, existing_pipeline)
                    if thumb_path:
                        conn.execute(
                            "UPDATE patch_pipeline SET thumbnail_path=?, updated_at=? "
                            "WHERE patch_id=? AND (thumbnail_path IS NULL OR thumbnail_path='')",
                            (thumb_path, now, item["patch_id"]),
                        )
                continue
            if item["status"] not in {"create", "update"}:
                continue
            patch = item["_patch"]
            upload_row = item["_upload"]
            legacy_row = item["_legacy"]
            snapshot = _snapshot_for(
                conn, book, patch_obj,
                upload=upload_row, legacy=legacy_row,
            )
            if upload_row is not None:
                snapshot_text = json.dumps(snapshot, ensure_ascii=False)
                upload_id = int(upload_row["id"])
                conn.execute(
                    """UPDATE youtube_uploads
                          SET render_source_type='patch', render_source_id=?
                        WHERE id=?
                          AND (render_source_type <> 'patch' OR render_source_id IS NULL OR render_source_id <> ?)""",
                    (item["patch_id"], upload_id, item["patch_id"]),
                )
                if not str(upload_row.get("metadata_snapshot") or "").strip():
                    conn.execute(
                        "UPDATE youtube_uploads SET metadata_snapshot=? WHERE id=?",
                        (snapshot_text, upload_id),
                    )
                if not upload_row.get("video_id") and legacy_row and legacy_row.get("id"):
                    conn.execute(
                        "UPDATE youtube_uploads SET video_id=? WHERE id=? AND video_id IS NULL",
                        (legacy_row["id"], upload_id),
                    )
            else:
                legacy = legacy_row or {}
                title = str(legacy.get("title") or "").strip() or str(snapshot.get("title") or "").strip()
                if not title:
                    title = f"{book.title} - PHẦN {patch_obj.patch_index + 1}"
                # Mô tả từ playlist là mô tả thật trên YouTube, kể cả khi trống.
                description = str(legacy.get("description") or "").strip()
                if not description and not legacy.get("from_playlist"):
                    description = str(snapshot.get("description") or "")
                account_id = (playlist_account_id if legacy.get("from_playlist") else None) or default_account_id
                tags_list = _parse_tags(legacy.get("tags")) or _parse_tags(snapshot.get("tags"))
                privacy = legacy.get("privacy")
                if privacy not in _VALID_PRIVACY:
                    privacy = snapshot.get("privacy_status") if snapshot.get("privacy_status") in _VALID_PRIVACY else "private"
                snapshot["title"] = title
                snapshot["description"] = description
                snapshot["tags"] = tags_list
                snapshot["privacy_status"] = privacy
                snapshot_text = json.dumps(snapshot, ensure_ascii=False)
                uploaded_at = legacy.get("updated_at") or legacy.get("created_at") or now
                created_at = legacy.get("created_at") or uploaded_at
                cur = conn.execute(
                    """INSERT INTO youtube_uploads
                           (video_path, youtube_video_id, title, description, tags,
                            privacy_status, status, uploaded_at, created_at, video_id,
                            thumbnail_status, playlist_status, metadata_snapshot,
                            validation_status, validated_at, render_source_type,
                            render_source_id, account_id, playlist_id)
                       VALUES (?, ?, ?, ?, ?, ?, 'done', ?, ?, ?, 'done', 'done', ?,
                               'valid', ?, 'patch', ?, ?, ?)""",
                    (
                        legacy.get("file_path") or "", item["youtube_video_id"], title,
                        description, json.dumps(tags_list, ensure_ascii=False), privacy,
                        uploaded_at, created_at, legacy.get("id"), snapshot_text,
                        uploaded_at, item["patch_id"], account_id, legacy.get("playlist_id"),
                    ),
                )
                upload_id = int(cur.lastrowid)
                upload_row = dict(conn.execute("SELECT * FROM youtube_uploads WHERE id=?", (upload_id,)).fetchone())
                item["upload_id"] = upload_id
                item["video_id"] = upload_row.get("video_id")
                item["created_upload"] = True

            video_path = (
                (upload_row or {}).get("video_path")
                or (legacy_row or {}).get("file_path")
                or (existing_pipeline or {}).get("video_path")
            )
            video_id = (
                (upload_row or {}).get("video_id")
                or (legacy_row or {}).get("id")
                or (existing_pipeline or {}).get("video_id")
            )
            thumbnail_status = (upload_row or {}).get("thumbnail_status") or "done"
            playlist_status = (upload_row or {}).get("playlist_status") or "done"
            snapshot_text = json.dumps(snapshot, ensure_ascii=False)
            thumbnail_path = _existing_thumbnail_path(book, patch_obj, existing_pipeline)
            if existing_pipeline:
                conn.execute(
                    """UPDATE patch_pipeline
                          SET stage='published', thumbnail_status=?, video_status='done',
                              upload_status='done', playlist_status=?,
                              video_path=?, video_id=?, youtube_upload_id=?,
                              thumbnail_path=?, config_snapshot=?, last_error=NULL,
                              next_retry_at=NULL, updated_at=?
                        WHERE patch_id=?""",
                    (
                        thumbnail_status, playlist_status, video_path, video_id, upload_id,
                        thumbnail_path, snapshot_text, now, item["patch_id"],
                    ),
                )
            else:
                media = {
                    "patch_id": item["patch_id"],
                    "audio_path": patch_obj.audio_path,
                    "source_image": patch_obj.image_path,
                    "thumbnail_path": thumbnail_path,
                    "render_config": {},
                }
                conn.execute(
                    """INSERT INTO patch_pipeline
                           (patch_id, stage, thumbnail_status, video_status, upload_status,
                            playlist_status, video_path, video_id, youtube_upload_id,
                            thumbnail_path, config_snapshot, media_snapshot, created_at,
                            updated_at)
                       VALUES (?, 'published', ?, 'done', 'done', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        item["patch_id"], thumbnail_status, playlist_status, video_path,
                        video_id, upload_id, thumbnail_path, snapshot_text,
                        json.dumps(media, ensure_ascii=False), now, now,
                    ),
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def remap_book_youtube_videos(
    conn: sqlite3.Connection, book_id: int, *, dry_run: bool = False,
    playlist: dict | None = None, prefer_playlist: bool = False,
) -> dict:
    """Dò và (nếu không dry_run) ghi lại mapping YouTube -> patch cho một sách.

    ``playlist`` là kết quả ``load_book_playlist``. ``prefer_playlist``: tập đang gắn
    một video không nằm trong playlist thì đổi sang video của playlist."""
    book = repository.get_book(conn, book_id)
    if book is None:
        raise ValueError(f"book {book_id} not found")
    playlist = playlist or {"status": "none", "error": None, "items": [], "account_id": None}
    plan = _build_plan(conn, book, book_id, playlist=playlist, prefer_playlist=prefer_playlist)
    if not dry_run:
        _apply_plan(conn, book, plan, playlist_account_id=playlist["account_id"])
    items = [_public_item(item) for item in plan["items"]]
    counts = {
        status: sum(1 for item in items if item["status"] == status)
        for status in ("create", "update", "unchanged", "skip")
    }
    counts["applied"] = 0 if dry_run else counts["create"] + counts["update"]
    counts["failed"] = 0
    counts["matched"] = len(items)
    counts["duplicate"] = len(plan["duplicates"])
    counts["unresolved"] = len(plan["unresolved"])
    counts["playlist_conflict"] = len({d["patch_id"] for d in plan["duplicates"] if d["playlist_conflict"]})
    return {
        "book_id": book_id,
        "dry_run": bool(dry_run),
        "playlist": {"status": playlist["status"], "error": playlist["error"], "total": len(playlist["items"])},
        "counts": counts,
        "items": items,
        "duplicates": plan["duplicates"],
        "unresolved": plan["unresolved"],
    }
