from __future__ import annotations

import io
from dataclasses import asdict
from pathlib import Path

import numpy as np
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from app import google_drive, kaggle_accounts, repository, voice_taxonomy
from app.config import settings
from app.deps import locked_conn
from app.jobqueue import store
from app.routes.queue import _job_dict, _pools

router = APIRouter(prefix="/api/ui", tags=["ui"])


PREVIEW_TEXT = (
    "Xin chào, đây là giọng nói mẫu. "
    "Trời vừa hửng sáng, gió mát rượi từ mặt sông thổi vào."
)


class VoicePreviewRequest(BaseModel):
    model_id: str
    voice_id: str = ""
    tts_options: dict = {}


@router.post("/voice-preview")
def voice_preview(body: VoicePreviewRequest):
    """Synthesize a short sample in-memory and return WAV bytes.

    No persistent file is written. The endpoint uses the same engine catalog
    as the full audiobook pipeline so the preview sounds identical to the
    final output for the selected model/voice combination.
    """
    from app.tts_engine import create_tts_engine, resolve_engine_id

    try:
        engine_id = resolve_engine_id(body.model_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    try:
        engine = create_tts_engine(
            engine_id,
            voice=body.voice_id or None,
            **body.tts_options,
        )
        audio = np.asarray(
            engine.synthesize_chunk(PREVIEW_TEXT),
            dtype=np.float32,
        ).reshape(-1)
        sample_rate = engine.sample_rate
    except Exception as exc:
        raise HTTPException(500, f"Lỗi synthesis: {exc}") from exc

    import soundfile as sf

    buf = io.BytesIO()
    sf.write(buf, audio, sample_rate, format="WAV")
    return Response(
        content=buf.getvalue(),
        media_type="audio/wav",
        headers={"Content-Disposition": "inline; filename=voice-preview.wav"},
    )


def _book_summary(conn, book) -> dict:
    patches = repository.list_patches(conn, book.id)
    return {
        **asdict(book),
        # Newest touch on the book or any of its patches - what "being worked
        # on" means for the library's in-progress sort.
        # Rows mix ISO (with "T") and SQLite CURRENT_TIMESTAMP (with " ")
        # stamps, so compare on a normalised key.
        "last_activity_at": max(
            [book.updated_at or book.created_at or ""] + [p.updated_at or "" for p in patches],
            key=lambda stamp: stamp.replace(" ", "T"),
        ),
        "patches": {
            "total": len(patches),
            "done": sum(p.status == "done" for p in patches),
            "active": sum(p.status in {"pending", "processing"} for p in patches),
            "failed": sum(p.status == "failed" for p in patches),
        },
    }


@router.get("/bootstrap")
def bootstrap(request: Request):
    with locked_conn(request) as conn:
        stats = repository.get_queue_stats(conn)
        stats["jobs"] = store.counts(conn)
        books, total, _ = repository.list_books(conn, page=1, per_page=6)
        recent_jobs = [_job_dict(job) for job in store.list_jobs(conn, limit=8)]
        summaries = [_book_summary(conn, book) for book in books]
    return {
        "books": summaries,
        "book_count": total,
        "queue": stats,
        "jobs": recent_jobs,
        "pools": _pools(getattr(request.app.state, "job_queue", None)),
    }


@router.get("/books")
def books(request: Request, page: int = 1, per_page: int = 24):
    page = max(1, page)
    per_page = min(100, max(1, per_page))
    with locked_conn(request) as conn:
        rows, total, total_pages = repository.list_books(conn, page=page, per_page=per_page)
        items = [_book_summary(conn, book) for book in rows]
    return {"items": items, "page": page, "total": total, "total_pages": total_pages}


@router.get("/books/{book_id}")
def book(request: Request, book_id: int):
    from app.image_overlay import thumbnail_version
    from app.production_defaults import get_effective_branding_config
    from app.tts_engine import list_tts_models

    with locked_conn(request) as conn:
        row = repository.get_book(conn, book_id)
        if row is None:
            raise HTTPException(404, "Không tìm thấy sách")
        branding = get_effective_branding_config(conn, row)
        lock_reasons = repository.patch_lock_reasons(conn, book_id)
        changed_map = repository.patch_content_changed_map(conn, book_id)
        patches = []
        for item in repository.list_patches(conn, book_id):
            entry = asdict(item)
            entry["thumbnail_version"] = thumbnail_version(row, item, branding)
            entry["locked"] = item.id in lock_reasons
            entry["lock_reason"] = lock_reasons.get(item.id)
            entry["content_changed"] = item.id in changed_map
            entry["content_change_reason"] = changed_map.get(item.id)
            patches.append(entry)
        chapters = [asdict(item) for item in repository.list_chapters(conn, book_id)]
        rules = [asdict(item) for item in repository.list_replace_rules(conn, book_id)]
        last_error = repository.get_last_error_for_book(conn, book_id)
    return {"book": asdict(row), "patches": patches, "chapters": chapters,
            "rules": rules, "last_error": last_error,
            "tts_models": list_tts_models()}


@router.get("/tts-models")
def tts_models():
    """The TTS catalog on its own, for screens with no book in scope (the
    production defaults page)."""
    from app.tts_engine import list_tts_models

    return {"tts_models": list_tts_models()}


@router.get("/media")
def media(request: Request):
    backgrounds = Path(settings.data_root, "backgrounds")
    voices = Path(settings.data_root, "voices")
    backgrounds.mkdir(parents=True, exist_ok=True)
    voices.mkdir(parents=True, exist_ok=True)
    with locked_conn(request) as conn:
        music = [asdict(item) for item in repository.list_music(conn)]
        voice_items = []
        for path in sorted(voices.iterdir()):
            if path.is_file() and path.suffix.lower() in {".wav", ".mp3", ".m4a", ".ogg"}:
                meta = repository.get_voice_meta(conn, path.name)
                voice_items.append({
                    "name": path.name,
                    "size": path.stat().st_size,
                    "description": meta["description"] if meta else "",
                    "gender": meta["gender"] if meta else "",
                    "genre": voice_taxonomy.split_genres(meta["genre"] if meta else ""),
                })
    photos = [{"name": path.name, "size": path.stat().st_size,
               "is_video": path.suffix.lower() in {".mp4", ".webm", ".mov"}}
              for path in sorted(backgrounds.iterdir()) if path.is_file()]
    return {"music": music, "photos": photos, "voices": voice_items}


_RCLONE_CLIENT_ID_KEY = "rclone.drive_client_id"
_RCLONE_CLIENT_SECRET_KEY = "rclone.drive_client_secret"


@router.get("/drive")
def drive(request: Request):
    with locked_conn(request) as conn:
        targets = repository.list_drive_sync_targets(conn)
        exports = repository.list_all_patch_exports(conn, limit=30)
        accounts = google_drive.list_accounts(conn)
        clients = google_drive.list_clients(conn)
        rclone_client_id = repository.get_app_state(conn, _RCLONE_CLIENT_ID_KEY) or ""
        rclone_client_secret = repository.get_app_state(conn, _RCLONE_CLIENT_SECRET_KEY) or ""
    return {
        "targets": targets,
        "exports": exports,
        "accounts": accounts,
        "clients": clients,
        "rclone_client_id": rclone_client_id,
        "rclone_client_secret": rclone_client_secret,
    }


@router.get("/kaggle")
def kaggle(request: Request):
    with locked_conn(request) as conn:
        accounts = kaggle_accounts.list_accounts(conn)
        for account in accounts:
            account["remaining_quota_hours"] = round(
                kaggle_accounts.remaining_quota_seconds(conn, account["id"]) / 3600, 1
            )
    return {"accounts": accounts}


@router.get("/books/{book_id}/exports")
def book_exports(request: Request, book_id: int):
    with locked_conn(request) as conn:
        if repository.get_book(conn, book_id) is None:
            raise HTTPException(404, "Không tìm thấy sách")
        patches = repository.list_patches(conn, book_id)
        exports = []
        for patch in patches:
            for exp in repository.list_patch_exports(conn, patch.id):
                exports.append(asdict(exp))
        sync_targets = repository.list_drive_sync_targets(conn)
        accounts = google_drive.list_accounts(conn)
        kaggle_accounts_list = kaggle_accounts.list_accounts(conn)
        for account in kaggle_accounts_list:
            account["remaining_quota_hours"] = round(
                kaggle_accounts.remaining_quota_seconds(conn, account["id"]) / 3600, 1
            )
    return {
        "exports": exports, "sync_targets": sync_targets, "accounts": accounts,
        "kaggle_accounts": kaggle_accounts_list,
    }


@router.get("/patches")
def patch_overview(request: Request, group: str = "unfinished", book_id: int | None = None,
                   q: str | None = None, page: int = 1, per_page: int = 50):
    """Patch của mọi sách cho trang Quản lý Patch, phân nhóm theo bước còn thiếu."""
    from app.patch_overview import list_patch_overview

    with locked_conn(request) as conn:
        try:
            return list_patch_overview(conn, group=group, book_id=book_id, q=q,
                                       page=page, per_page=per_page)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc


class ContinuePatchesRequest(BaseModel):
    patch_ids: list[int]


@router.post("/patches/continue")
def continue_patches(request: Request, body: ContinuePatchesRequest):
    """Đẩy tiếp các patch được chọn đúng bước còn thiếu: chưa có audio -> TTS (resume
    chunk sẵn có, cấu hình của sách); đã có audio -> video/upload theo automation sách."""
    from app.patch_overview import (continue_publish_targets, enqueue_tts_targets,
                                    split_continue_targets)
    from app.routes.patches import _off_lock

    if not body.patch_ids:
        raise HTTPException(400, "chưa chọn patch nào")
    with locked_conn(request) as conn:
        targets = split_continue_targets(conn, body.patch_ids)
        tts = enqueue_tts_targets(conn, targets["tts"])
    # Publish stage render thumbnail bằng PIL — chạy trên connection riêng, không giữ db_lock.
    publish = (_off_lock(request, lambda conn: continue_publish_targets(conn, targets["publish"]))
               if targets["publish"] else
               {"enqueued_render": 0, "enqueued_upload": 0, "already_live": 0, "skipped": []})
    return {
        "tts_queued": tts["queued"],
        "enqueued_render": publish["enqueued_render"],
        "enqueued_upload": publish["enqueued_upload"],
        "already_live": publish["already_live"],
        "skipped": targets["skipped"] + tts["skipped"] + publish["skipped"],
    }
