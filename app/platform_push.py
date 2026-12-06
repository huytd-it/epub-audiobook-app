"""Đẩy link video YouTube + mốc giây từng chương sang novel-platform.

Chạy sau khi upload YouTube xong (thumbnail + playlist đã xong): web đọc nhận
`PUT /internal/videos/youtube/{video_id}` để hiện nút Nghe và seek đúng chương,
và `PUT /internal/books/{uid}/playlist` cho playlist của sách.

Nguyên tắc:

- KHÔNG BAO GIỜ làm hỏng luồng YouTube: mọi lỗi mạng/platform được ghi vào
  `youtube_uploads.platform_status/platform_error` rồi thôi, không raise.
- Idempotent: platform upsert theo `(provider, external_id)` và thay toàn bộ
  mốc chương của video đó, nên đẩy lại an toàn.
- `start_s` tính trên timeline của WAV cộng độ dài intro (nếu video có chèn
  intro trước phần đọc), vì mốc chương phải khớp đúng video trên YouTube.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app import platform_client

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _duration(path: str | None) -> float:
    """Độ dài file audio (giây) — 0 khi không đọc được."""
    if not path or not Path(path).is_file():
        return 0.0
    try:
        import soundfile as sf

        info = sf.info(str(path))
        return float(info.frames) / float(info.samplerate or 1)
    except (OSError, ValueError, RuntimeError):
        logger.warning("không đọc được độ dài audio %s", path, exc_info=True)
        return 0.0


def _intro_offset(conn: sqlite3.Connection, patch_id: int) -> float:
    """Độ dài intro chèn trước phần đọc trong video (0 khi không có)."""
    row = conn.execute(
        "SELECT config_snapshot FROM patch_pipeline WHERE patch_id = ?", (patch_id,)
    ).fetchone()
    if not row or not row["config_snapshot"]:
        return 0.0
    try:
        snapshot = json.loads(row["config_snapshot"])
    except json.JSONDecodeError:
        return 0.0
    intro = str((snapshot.get("render_config") or {}).get("intro_audio") or "")
    return _duration(intro)


def _chapter_entries(
    conn: sqlite3.Connection,
    patch,
    timeline: dict,
    offset: float,
) -> list[dict]:
    """Mốc giây từng chương cho `/internal/videos`, theo timeline của WAV.

    Timeline đã mang `chapter_index` (0-based, khớp bảng `chapter`). `end_s` của
    chương là `start_s` của chương kế trong CÙNG patch; chương cuối để trống
    (server coi là hết video).
    """
    rows = {
        row["chapter_index"]: row
        for row in conn.execute(
            """SELECT chapter_index, platform_uid, platform_hash FROM chapter
                WHERE book_id = ? AND chapter_index BETWEEN ? AND ?""",
            (patch["book_id"], patch["chapter_start"], patch["chapter_end"]),
        )
    }
    try:
        snapshot = json.loads(patch["source_snapshot_json"] or "{}")
    except json.JSONDecodeError:
        snapshot = {}
    marks = [m for m in (timeline.get("chapters") or []) if isinstance(m, dict)]
    entries: list[dict] = []
    for position, mark in enumerate(marks):
        index = int(mark.get("chapter_index", -1))
        row = rows.get(index)
        if row is None or not (row["platform_uid"] or ""):
            continue
        start = offset + float(mark.get("start_seconds") or 0.0)
        end = None
        if position + 1 < len(marks):
            end = offset + float(marks[position + 1].get("start_seconds") or 0.0)
        entries.append(
            {
                "chapter_uid": row["platform_uid"],
                "start_s": round(max(0.0, start), 3),
                "end_s": round(end, 3) if end is not None and end > start else None,
                # Hash của bản văn mà audio được làm từ đó (snapshot lúc TTS),
                # để app đọc biết patch này đã cũ chưa.
                "source_hash": snapshot.get(str(index)) or row["platform_hash"] or None,
            }
        )
    return entries


def _playlist_id(conn: sqlite3.Connection, upload, book_id: int) -> str:
    if upload["playlist_id"]:
        return str(upload["playlist_id"])
    row = conn.execute(
        "SELECT playlist_id FROM youtube_playlist_map WHERE book_id = ? ORDER BY id LIMIT 1",
        (book_id,),
    ).fetchone()
    return str(row["playlist_id"]) if row and row["playlist_id"] else ""


def push_upload(conn: sqlite3.Connection, upload_id: int, *, force: bool = False) -> dict:
    """Đẩy video + playlist của một upload lên platform; không bao giờ raise.

    Trả ``{"status": "done"|"skipped"|"failed", "reason"/"error": ...}``.
    """
    row = conn.execute("SELECT * FROM youtube_uploads WHERE id = ?", (upload_id,)).fetchone()
    if row is None:
        return {"status": "skipped", "reason": f"upload {upload_id} không tồn tại"}
    if not force and row["platform_status"] == "done" and row["platform_pushed_at"]:
        return {"status": "done", "reason": "đã đẩy trước đó"}
    video_id = str(row["youtube_video_id"] or "")
    if not video_id:
        return {"status": "skipped", "reason": "chưa có video YouTube"}
    if not platform_client.configured():
        return {"status": "skipped", "reason": "chưa cấu hình novel-platform"}

    patch_row = conn.execute(
        """SELECT p.* FROM patch p JOIN patch_pipeline pp ON pp.patch_id = p.id
            WHERE pp.youtube_upload_id = ?""",
        (upload_id,),
    ).fetchone()
    if patch_row is None:
        return {"status": "skipped", "reason": "không tìm thấy patch của upload này"}
    patch = dict(patch_row)
    book = conn.execute("SELECT * FROM book WHERE id = ?", (patch["book_id"],)).fetchone()
    if book is None or not (book["platform_uid"] or ""):
        return {"status": "skipped", "reason": "sách chưa nối với novel-platform"}

    try:
        from app.youtube_metadata import load_timeline

        timeline = load_timeline(patch["audio_path"]) if patch["audio_path"] else None
        if not timeline:
            raise ValueError("patch chưa có timeline WAV hợp lệ để lấy mốc chương")
        entries = _chapter_entries(conn, patch, timeline, _intro_offset(conn, patch["id"]))
        if not entries:
            raise ValueError("không có chương nào đã liên kết platform trong patch này")

        payload = {
            "book_uid": book["platform_uid"],
            "episode": int(patch["patch_index"]) + 1,
            "title": str(row["title"] or "")[:500] or None,
            "privacy": str(row["privacy_status"] or "private"),
            "chapters": entries,
        }
        platform_client.put_video("youtube", video_id, payload)
        playlist_id = _playlist_id(conn, row, book["id"])
        if playlist_id:
            platform_client.put_playlist(book["platform_uid"], playlist_id)
    except Exception as exc:  # noqa: BLE001 - không được làm hỏng luồng upload YouTube
        logger.warning("đẩy platform cho upload %s thất bại", upload_id, exc_info=True)
        conn.execute(
            "UPDATE youtube_uploads SET platform_status='failed', platform_error=? WHERE id=?",
            (str(exc)[:500], upload_id),
        )
        conn.commit()
        return {"status": "failed", "error": str(exc)[:500]}

    conn.execute(
        "UPDATE youtube_uploads SET platform_status='done', platform_error=NULL, platform_pushed_at=? WHERE id=?",
        (_now(), upload_id),
    )
    conn.commit()
    return {
        "status": "done",
        "video_id": video_id,
        "episode": int(patch["patch_index"]) + 1,
        "chapters": len(entries),
    }