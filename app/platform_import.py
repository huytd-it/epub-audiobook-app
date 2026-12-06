"""Đồng bộ truyện và chương từ novel-platform vào thư viện audiobook.

Hai chiều dữ liệu của một truyện:

- ``book.platform_uid`` / ``book.platform_slug`` nối sách local với sách bên
  core-api (khóa liên kết là uid bền vững, không phải id tự tăng).
- ``chapter.platform_uid`` / ``chapter.platform_hash`` lưu uid chương và hash
  nội dung của lần đồng bộ gần nhất. Hash này là thứ phát hiện "chương đã đổi
  sau khi TTS" để đánh dấu patch cần TTS lại (không bao giờ tự render lại).

Đồng bộ chỉ GHI THÊM/CẬP NHẬT: chương local không còn trên platform được giữ
nguyên (kèm audio), patch và audio không bao giờ bị xoá ở đây.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import requests

from app import platform_client, repository
from app.config import settings
from app.epub_parser import ParsedChapter
from app.text_analysis import text_hash
from app.validation import detect_chapter_number

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _local_index(platform_index: int) -> int:
    """Chỉ số chương trong audiobook là 0-based; ``/internal`` dùng 1-based."""
    return max(0, int(platform_index) - 1)


def _cover_bytes(url: str) -> tuple[bytes, str] | None:
    """Tải ảnh bìa của platform (best-effort) để AI/thumbnail có ảnh thật."""
    if not url:
        return None
    try:
        resp = requests.get(url, timeout=30)
        resp.raise_for_status()
    except requests.exceptions.RequestException:
        logger.warning("không tải được ảnh bìa %s", url, exc_info=True)
        return None
    suffix = Path(url.split("?")[0]).suffix.lower()
    return resp.content, suffix if suffix in {".jpg", ".png", ".webp"} else ".jpg"


def _book_meta(slug: str) -> dict:
    meta = platform_client.get_public_book(slug)
    if meta is None:
        raise ValueError(f"Không thấy sách {slug!r} trên web đọc (chưa xuất bản?).")
    return meta


def _genres(meta: dict) -> str:
    genre = meta.get("genre") or meta.get("genres") or []
    if isinstance(genre, str):
        genre = [genre]
    return ", ".join(str(g).strip() for g in genre if str(g).strip())[:1000]


def mark_patches_stale(
    conn: sqlite3.Connection,
    book_id: int,
    changed: dict[int, str],
) -> list[dict]:
    """Đánh dấu patch cần TTS lại khi chương nguồn đã đổi so với snapshot lúc TTS.

    ``changed``: ``{chapter_index (0-based): content_hash mới}``. Chỉ patch ĐÃ
    từng TTS (có ``source_snapshot_json``) mới xét được: không có snapshot nghĩa
    là chưa có audio để lệch. Không đổi ``status`` của patch — người dùng quyết
    định render lại, đúng triết lý "đánh dấu, không tự render".
    """
    if not changed:
        return []
    stale: list[dict] = []
    rows = conn.execute(
        """SELECT id, patch_index, chapter_start, chapter_end, status, source_snapshot_json
             FROM patch WHERE book_id = ? ORDER BY patch_index""",
        (book_id,),
    ).fetchall()
    now = _now()
    for row in rows:
        try:
            snapshot = json.loads(row["source_snapshot_json"] or "{}")
        except json.JSONDecodeError:
            snapshot = {}
        if not isinstance(snapshot, dict) or not snapshot:
            continue
        hits = []
        for index in range(row["chapter_start"], row["chapter_end"] + 1):
            new_hash = changed.get(index)
            if new_hash is None:
                continue
            old_hash = snapshot.get(str(index))
            if not old_hash or old_hash != new_hash:
                hits.append(index)
        if not hits:
            continue
        reason = (
            f"{len(hits)} chương đã đổi nội dung sau khi TTS: "
            + ", ".join(str(i + 1) for i in hits[:10])
            + ("…" if len(hits) > 10 else "")
        )
        conn.execute(
            "UPDATE patch SET source_stale_at = ?, source_stale_reason = ? WHERE id = ?",
            (now, reason, row["id"]),
        )
        stale.append({"patch_id": row["id"], "patch_index": row["patch_index"], "reason": reason})
    if stale:
        conn.commit()
    return stale


def _write_platform_chapters(
    conn: sqlite3.Connection,
    book_id: int,
    chapters: list[dict],
) -> tuple[int, dict[int, str], int]:
    """Upsert chương theo ``chapter_index`` 0-based.

    Trả ``(số chương mới, {index: hash mới} của chương đã đổi nội dung, số không
    đổi)``. Chỉ chương có ``content`` mới ghi được (endpoint with_content=true).
    """
    existing = {
        row["chapter_index"]: row
        for row in conn.execute(
            "SELECT chapter_index, platform_uid, platform_hash FROM chapter WHERE book_id = ?",
            (book_id,),
        )
    }
    inserted = 0
    unchanged = 0
    changed: dict[int, str] = {}
    for item in chapters:
        content = item.get("content")
        if content is None:
            continue
        index = _local_index(item["index"])
        title = str(item.get("title") or "").strip() or f"Chương {item['index']}"
        uid = str(item.get("chapter_uid") or "")
        digest = str(item.get("content_hash") or "") or None
        row = existing.get(index)
        if row is None:
            conn.execute(
                """INSERT INTO chapter
                       (book_id, chapter_index, title, text, char_count, chapter_no, text_hash,
                        platform_uid, platform_hash)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (book_id, index, title, content, len(content),
                 detect_chapter_number(title), text_hash(content), uid, digest),
            )
            inserted += 1
            changed[index] = digest or ""
            continue
        if row["platform_hash"] != digest:
            conn.execute(
                """UPDATE chapter
                      SET title = ?, text = ?, char_count = ?, chapter_no = ?, text_hash = ?,
                          platform_uid = ?, platform_hash = ?
                    WHERE book_id = ? AND chapter_index = ?""",
                (title, content, len(content), detect_chapter_number(title), text_hash(content),
                 uid, digest, book_id, index),
            )
            changed[index] = digest or ""
        elif row["platform_uid"] != uid:
            conn.execute(
                "UPDATE chapter SET platform_uid = ? WHERE book_id = ? AND chapter_index = ?",
                (uid, book_id, index),
            )
        else:
            unchanged += 1
    conn.commit()
    return inserted, changed, unchanged


def sync_book(
    conn: sqlite3.Connection,
    *,
    uid: str,
    slug: str = "",
    patch_size: int = 10,
    build_patches: bool = False,
    dry_run: bool = False,
) -> dict:
    """Nhập hoặc đồng bộ một truyện từ novel-platform.

    ``uid`` là ``books.id`` bên platform (= ``ebooks.uid`` của novel2epub).
    ``slug`` cần cho lần nhập đầu; các lần sau lấy từ ``book.platform_slug``.
    ``build_patches``: chia patch mặc định cho sách MỚI (khi chưa có patch nào).
    ``dry_run``: đọc và so nhưng không ghi gì.
    """
    uid = (uid or "").strip()
    if not uid:
        raise ValueError("Thiếu uid của sách trên platform.")
    local = conn.execute("SELECT * FROM book WHERE platform_uid = ?", (uid,)).fetchone()
    slug = (slug or "").strip() or (local["platform_slug"] if local else "")
    if not slug:
        raise ValueError("Cần slug của sách trên web đọc cho lần nhập đầu.")

    meta = _book_meta(slug)
    chapters = platform_client.fetch_chapters(uid, with_content=True)
    if not chapters:
        raise ValueError(f"Sách {slug!r} chưa có chương nào được xuất bản trên platform.")

    summary: dict = {
        "uid": uid, "slug": slug, "book_id": local["id"] if local else None,
        "created": False, "chapters": {"inserted": 0, "updated": 0, "unchanged": 0},
        "stale_patches": [], "dry_run": dry_run, "warnings": [],
    }

    if local is None:
        if dry_run:
            summary["created"] = True
            summary["chapters"]["inserted"] = len(chapters)
            return summary
        parsed = [
            ParsedChapter(title=str(c.get("title") or "").strip() or f"Chương {c['index']}",
                          text=str(c.get("content") or ""))
            for c in chapters if c.get("content") is not None
        ]
        book = repository.create_book(
            conn,
            title=str(meta.get("title") or slug).strip(),
            original_filename="",
            epub_path="",
            patch_size=max(1, int(patch_size)),
            chapters=parsed,
            background_image_path=None,
            author=str(meta.get("author") or "")[:200],
            description=str(meta.get("description") or "")[:2000],
            language="vi",
            publisher="",
            subjects=_genres(meta),
        )
        conn.execute(
            "UPDATE book SET platform_uid = ?, platform_slug = ? WHERE id = ?",
            (uid, slug, book.id),
        )
        for item in chapters:
            if item.get("content") is None:
                continue
            conn.execute(
                "UPDATE chapter SET platform_uid = ?, platform_hash = ? WHERE book_id = ? AND chapter_index = ?",
                (str(item.get("chapter_uid") or ""), item.get("content_hash"), book.id,
                 _local_index(item["index"])),
            )
        cover = _cover_bytes(str(meta.get("cover_url") or ""))
        if cover:
            try:
                repository.save_book_cover(conn, book.id, cover[0], cover[1])
            except OSError:
                logger.warning("lưu ảnh bìa platform thất bại", exc_info=True)
        conn.commit()
        if build_patches:
            has_patch = conn.execute("SELECT 1 FROM patch WHERE book_id = ? LIMIT 1", (book.id,)).fetchone()
            if not has_patch:
                count = conn.execute(
                    "SELECT COUNT(*) AS c FROM chapter WHERE book_id = ? AND is_excluded = 0", (book.id,)
                ).fetchone()["c"]
                ranges = [
                    (start, min(start + max(1, int(patch_size)) - 1, count - 1))
                    for start in range(0, count, max(1, int(patch_size)))
                ]
                if ranges:
                    repository.rebuild_patches(conn, book.id, ranges)
        summary.update(created=True, book_id=book.id)
        summary["chapters"]["inserted"] = len(parsed)
        return summary

    book_id = local["id"]
    inserted, changed, unchanged = _write_platform_chapters(conn, book_id, chapters) if not dry_run else (0, {}, 0)
    if not dry_run:
        repository.update_book_metadata(
            conn,
            book_id,
            title=str(meta.get("title") or local["title"]).strip(),
            author=str(meta.get("author") or local["author"]),
            description=str(meta.get("description") or local["description"])[:2000],
            subjects=_genres(meta) or local["subjects"],
        )
        conn.execute(
            "UPDATE book SET platform_slug = ?, updated_at = ? WHERE id = ?",
            (slug, _now(), book_id),
        )
        conn.commit()
        summary["stale_patches"] = mark_patches_stale(conn, book_id, changed)
    summary["chapters"] = {"inserted": inserted, "updated": len(changed), "unchanged": unchanged}
    return summary


def platform_status(conn: sqlite3.Connection, book_id: int) -> dict:
    """Trạng thái nối platform của một sách: uid, patch cần TTS lại, đẩy dở."""
    book = repository.get_book(conn, book_id)
    if book is None:
        raise LookupError("book not found")
    stale = conn.execute(
        """SELECT id, patch_index, chapter_start, chapter_end, status, source_stale_at, source_stale_reason
             FROM patch WHERE book_id = ? AND source_stale_at IS NOT NULL ORDER BY patch_index""",
        (book_id,),
    ).fetchall()
    pushes = conn.execute(
        """SELECT yu.id, yu.youtube_video_id, yu.platform_status, yu.platform_error, yu.platform_pushed_at
             FROM youtube_uploads yu JOIN patch_pipeline pp ON pp.youtube_upload_id = yu.id
             JOIN patch p ON p.id = pp.patch_id
            WHERE p.book_id = ? ORDER BY yu.id DESC LIMIT 50""",
        (book_id,),
    ).fetchall()
    return {
        "configured": platform_client.configured(),
        "platform_url": settings.platform_url,
        "platform_uid": book.platform_uid,
        "platform_slug": book.platform_slug,
        "stale_patches": [dict(row) for row in stale],
        "pushes": [dict(row) for row in pushes],
    }