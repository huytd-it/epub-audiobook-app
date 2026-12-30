from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import sys
import shutil
import subprocess
import tempfile
import time
import uuid
import zipfile
import sqlite3
import soundfile as sf
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from app import audio_merge, chunk_import, drive_export, google_drive, image_overlay, patch_import, repository, video_gen, video_repository, youtube
from app import db as app_db
from app.audio_info import audio_info
from app.chunker import split_into_tts_chunks
from app.config import settings
from app.deps import locked_conn
from app.http_cache import revalidated_file
from app.jobqueue import store
from app.patch_publishing import (confirm_patch_republish, discard_stale_patch_video,
                                  enqueue_patch_publish, enqueue_patch_video,
                                  evaluate_patch_preflight, fetch_thumbnail_inputs,
                                  on_patch_audio_ready, resolve_automation_policy,
                                  run_patch_publish_stage, seed_patch_video,
                                  warm_patch_thumbnail)
from app.youtube_metadata import audio_duration_seconds, get_book_youtube_config, get_patch_youtube_override, resolve_patch_youtube_metadata, save_patch_youtube_override, validate_book_youtube_config, validate_timeline
from app.production_defaults import get_effective_branding_config, get_effective_video_config
from app.video_integrity import validate_video
from app.video_publish import publish_validated_video

logger = logging.getLogger(__name__)

router = APIRouter()

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_VIDEO_EXTENSIONS = {".mp4"}
# A patch background may be a still image or a looping video clip.
ALLOWED_BACKGROUND_EXTENSIONS = ALLOWED_IMAGE_EXTENSIONS | video_gen.VIDEO_BACKGROUND_EXTENSIONS


def _off_lock(request: Request, work):
    """Run `work(conn)` on a connection of its own, leaving the shared one free.

    Publish work renders images with PIL, renders video with ffmpeg, and calls the YouTube
    API (thumbnail upload, paginated playlist lookups). Doing that on the shared connection
    means holding db_lock for minutes, which blocks every other request in the process -
    including the status poll these features depend on.
    """
    shared = request.app.state.conn
    with request.app.state.db_lock:
        database = shared.execute("PRAGMA database_list").fetchone()[2]
    if not database or database == ":memory:":
        # An in-memory database exists only on the shared connection, so there is nothing
        # else to open; tests take this path.
        with request.app.state.db_lock:
            return work(shared)
    own_conn = app_db.connect(database)
    try:
        return work(own_conn)
    finally:
        own_conn.close()


def _advance_and_enqueue(conn, patch_id: int, *, book_id: int | None = None, force_new: bool = False) -> dict:
    """Advance one patch's publish pipeline and queue the upload it created.

    enqueue_patch_publish only seeds/resets the patch_pipeline row - it clears
    youtube_upload_id - so there is nothing to enqueue until run_patch_publish_stage has
    advanced the row far enough to insert the youtube_uploads row. Skipping that step
    parks the patch at stage='upload' forever: the polling UploadWorker that used to
    drive these rows is gone, so the queue job is now the only thing that uploads.
    """
    if force_new:
        enqueue_patch_publish(conn, patch_id, force_new=True)
    pipeline = run_patch_publish_stage(conn, patch_id)
    upload_id = pipeline.get("youtube_upload_id")
    if upload_id:
        store.enqueue(
            conn, "youtube_upload", payload={"upload_id": upload_id}, book_id=book_id,
            dedupe_key=f"youtube_upload:upload={upload_id}",
        )
    return pipeline


def _run_publish_stage(request: Request, patch_id: int, *, book_id: int | None = None, force_new: bool = False) -> dict:
    """Advance one patch's publish pipeline without holding the shared db_lock."""
    return _off_lock(
        request,
        lambda conn: _advance_and_enqueue(conn, patch_id, book_id=book_id, force_new=force_new),
    )


def _warm_thumbnail(request: Request, patch_id: int) -> None:
    """Pre-render the patch thumbnail before a locked block calls on_patch_audio_ready,
    so the PIL render happens off the shared db_lock (see app.patch_publishing)."""
    with locked_conn(request) as conn:
        inputs = fetch_thumbnail_inputs(conn, patch_id)
    warm_patch_thumbnail(inputs)


def _build_or_400(build, *args, **kwargs):
    """Run one of the drive_export.build_* functions, turning its ValueError
    (no text, missing voice reference clip, ...) into a 400 instead of a 500."""
    try:
        return build(*args, **kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/books/{book_id}/patches/{patch_id}/delete")
def delete_patch(request: Request, book_id: int, patch_id: int):
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        repository.delete_patch(conn, patch_id)
    return RedirectResponse(url=f"/books/{book_id}/patches/build", status_code=303)


@router.post("/books/{book_id}/patches/{patch_id}/regenerate")
def regenerate_patch(request: Request, book_id: int, patch_id: int):
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        repository.reset_patch(conn, patch_id)
    return RedirectResponse(url=f"/books/{book_id}", status_code=303)


@router.post("/books/{book_id}/patches/{patch_id}/image")
async def upload_patch_image(
    request: Request, book_id: int, patch_id: int,
    image: UploadFile = File(...),
):
    ext = Path(image.filename or "").suffix.lower()
    if ext not in ALLOWED_BACKGROUND_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Unsupported background format: {ext}")

    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")

    img_dir = Path(settings.data_root) / "uploads" / str(book_id) / "patches" / str(patch_id)
    img_dir.mkdir(parents=True, exist_ok=True)

    if patch.image_path:
        Path(patch.image_path).unlink(missing_ok=True)

    filename = f"img_{uuid.uuid4().hex[:8]}{ext}"
    dest = img_dir / filename

    # Writing the upload off the lock and off the event loop, same as the MP4 path below.
    def _save() -> None:
        with open(dest, "wb") as f:
            shutil.copyfileobj(image.file, f)

    await asyncio.to_thread(_save)

    with locked_conn(request) as conn:
        repository.save_patch_image(conn, patch_id, str(dest))

    return RedirectResponse(url=f"/books/{book_id}/patches/build", status_code=303)


@router.post("/books/{book_id}/patches/{patch_id}/video")
async def upload_patch_video(
    request: Request, book_id: int, patch_id: int,
    video: UploadFile = File(...),
):
    ext = Path(video.filename or "").suffix.lower()
    if ext not in ALLOWED_VIDEO_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Unsupported video format: {ext}")

    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")

    video_path = repository.get_patch_video_path(book_id, patch.patch_index)
    video_path.parent.mkdir(parents=True, exist_ok=True)
    # legacy cleanup: remove old location if exists
    legacy = repository._legacy_patch_video_path(book_id, patch_id)
    if legacy.exists() and legacy != video_path:
        try:
            legacy.unlink()
        except OSError:
            pass
    with open(video_path, "wb") as dest:
        shutil.copyfileobj(video.file, dest)

    with locked_conn(request) as conn:
        book = repository.get_book(conn, book_id)
        record = video_repository.upsert_patch_video(
            conn, book_id=book_id, patch_id=patch_id,
            file_path=str(video_path), resolution=(book.video_resolution if book else None) or "1920x1080",
            filename=video_path.name,
            original_name=video.filename or video_path.name,
            title=f"Patch {patch.patch_index + 1}",
            batch_id=f"patch:{book_id}",
            background_path=patch.image_path,
        )
        # Badge "Video" ở bảng Patches đọc patch_pipeline.video_status, nên video nhập
        # từ ngoài (Colab/Kaggle) cũng phải seed pipeline ngay, đừng đợi tới lúc upload.
        try:
            seed_patch_video(conn, patch_id, record["id"], str(video_path))
        except Exception:
            logger.warning("không seed được patch_pipeline cho patch %s", patch_id, exc_info=True)

    return RedirectResponse(url=f"/books/{book_id}/patches/build", status_code=303)


@router.post("/books/{book_id}/patches/{patch_id}/image/delete")
def delete_patch_image(request: Request, book_id: int, patch_id: int):
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        if patch.image_path:
            Path(patch.image_path).unlink(missing_ok=True)
        repository.clear_patch_image(conn, patch_id)
    return RedirectResponse(url=f"/books/{book_id}/patches/build", status_code=303)


@router.post("/books/{book_id}/patches/{patch_id}/image-type")
def update_image_type(
    request: Request, book_id: int, patch_id: int,
    image_type: str = Form(...),
):
    valid = {"static", "zoom-in", "zoom-out", "pan-left", "pan-right"}
    if image_type not in valid:
        raise HTTPException(status_code=400, detail=f"Invalid image_type: {image_type}")
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        repository.update_patch_image_type(conn, patch_id, image_type)
    return RedirectResponse(url=f"/books/{book_id}/patches/build", status_code=303)


@router.get("/books/{book_id}/patches/{patch_id}/image")
def get_patch_image(request: Request, book_id: int, patch_id: int):
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        book = repository.get_book(conn, book_id)
        if patch.image_path and Path(patch.image_path).exists():
            return revalidated_file(request, patch.image_path)
        if book and book.background_image_path and Path(book.background_image_path).exists():
            return revalidated_file(request, book.background_image_path)
        default = settings.default_background_image
        if Path(default).exists():
            return revalidated_file(request, default)
    raise HTTPException(status_code=404, detail="no image available")


def _patch_video_path(book_id: int, patch_id: int) -> Path:
    """Legacy helper kept for backward compatibility — delegates to repository helper via patch_index lookup.
    New code should use repository.get_patch_video_path(book_id, patch_index) directly."""
    # Fallback when patch_index unknown: legacy location
    return Path(settings.data_root) / "books" / str(book_id) / "patch_videos" / f"{patch_id}.mp4"


def _patch_video_path_for_patch(patch) -> Path:
    return repository.get_patch_video_path(patch.book_id, patch.patch_index)


def _resolve_patch_video_path(patch) -> Path | None:
    """Resolver chỉ-đọc: ưu tiên layout mới, fallback legacy."""
    return repository.resolve_patch_video(patch)


def _patch_video_title(book, patch) -> str:
    label = patch.name or f"Patch {patch.patch_index + 1}"
    return f"{book.title} - {label}" if book and book.title else label


def _register_patch_video(conn, book, patch, video_path: Path) -> int:
    """Insert (or refresh) a `videos` row for a patch's MP4 so it shows in the
    Video Library and can be handed to the YouTube upload worker. Returns id."""
    record = video_repository.upsert_patch_video(
        conn,
        book_id=book.id,
        patch_id=patch.id,
        file_path=str(video_path),
        resolution=book.video_resolution or "1920x1080",
        filename=video_path.name,
        original_name=f"{_patch_video_title(book, patch)}.mp4",
        title=_patch_video_title(book, patch),
        batch_id=f"patch:{book.id}",
        background_path=patch.image_path,
    )
    return record["id"]


def _wants_json(request: Request, ajax: int) -> bool:
    return bool(ajax) or "application/json" in (request.headers.get("accept") or "")


# _safe_batch_path / _resolve_batch_result / _build_import_timeline /
# _timeline_metadata / _install_imported_wav moved to app.patch_import so the Kaggle
# job handler can reuse them without importing this FastAPI route module.


@router.post("/books/{book_id}/patches/{patch_id}/generate-video")
async def generate_patch_video(
    request: Request, book_id: int, patch_id: int,
    upload_youtube: bool = Form(default=False),
    requeue: bool = Form(default=False),
    privacy: str = Form(default=""),
    ajax: int = Query(default=0),
):
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        if patch.status != "done" or not patch.audio_path:
            raise HTTPException(status_code=400, detail="Patch audio not ready")
        book = repository.get_book(conn, book_id)
        if book is None:
            raise HTTPException(status_code=404, detail="book not found")
        video_config = get_effective_video_config(conn, book)
        dedupe_key = f"patch_video:patch={patch_id}"
        existing_job = store.find_live_by_dedupe(conn, dedupe_key)
        if existing_job is not None:
            job_id = existing_job.id
            deduplicated = True
        else:
            pipeline = conn.execute(
                "SELECT stage,upload_status,youtube_upload_id FROM patch_pipeline WHERE patch_id=?",
                (patch_id,),
            ).fetchone()
            upload_active = bool(
                pipeline
                and (
                    (pipeline["youtube_upload_id"] and pipeline["upload_status"] in {"claiming", "queued", "pending", "uploading"})
                    or pipeline["stage"] in {"thumbnail_setting", "playlist"}
                )
            )
            if requeue and upload_active:
                raise HTTPException(
                    status_code=409,
                    detail="Patch đang upload YouTube; hãy chờ upload hoàn tất trước khi dựng lại video",
                )
            if requeue and pipeline:
                # Đây là retry do người dùng chủ động: mở một chu kỳ render mới nhưng giữ
                # file/video YouTube hiện tại tới khi bản mới render thành công.
                conn.execute(
                    """UPDATE patch_pipeline SET
                           stage=CASE WHEN stage='published' THEN stage ELSE 'video' END,
                           video_status='pending', render_attempts=0,
                           validation_report_json=NULL, last_error=NULL,
                           preflight_status='pending', preflight_error_code=NULL,
                           preflight_error=NULL, updated_at=?
                         WHERE patch_id=?""",
                    (datetime.now(timezone.utc).isoformat(), patch_id),
                )
                conn.commit()

        if existing_job is None and video_config.get("background_type") == "gameplay":
            from app.patch_publishing import enqueue_patch_video
            result = enqueue_patch_video(
                conn, patch_id,
                request_policy={"auto_create_video": True, "auto_upload_youtube": upload_youtube},
                privacy=privacy or None,
            )
            if result.get("state") != "queued":
                raise HTTPException(status_code=400, detail=result.get("error") or "Could not enqueue patch video")
            job_id = result["job_id"]
            deduplicated = bool(result.get("deduplicated"))
        elif existing_job is None:
            fallback_bg = video_gen.resolve_patch_image(patch, book, settings.default_background_image)
            raw_bg = video_gen.resolve_configured_patch_image(patch, video_config, fallback_bg or "")
            if not raw_bg:
                raise HTTPException(status_code=400, detail="No background image available")
            job_id = store.enqueue(
                conn, "patch_video",
                payload={"patch_id": patch_id, "upload_youtube": upload_youtube, "privacy": privacy},
                book_id=book_id, dedupe_key=dedupe_key,
            )
            deduplicated = False
    if job_id is None:
        raise HTTPException(status_code=500, detail="Could not enqueue patch video")
    if _wants_json(request, ajax):
        return JSONResponse({
            "status": "queued", "job_id": job_id,
            "deduplicated": deduplicated,
        }, status_code=202)
    return RedirectResponse(url=f"/books/{book_id}/patches/build", status_code=303)


@router.post("/books/{book_id}/patches/{patch_id}/audio/delete")
def delete_patch_audio(
    request: Request, book_id: int, patch_id: int,
    ajax: int = Query(default=0),
):
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        
        if patch.audio_path:
            repository.delete_patch_audio_files(patch.audio_path)
            conn.execute("UPDATE patch SET audio_path=NULL, status='pending' WHERE id=?", (patch_id,))
            
            # Reset pipeline as audio is gone
            conn.execute(
                """UPDATE patch_pipeline SET stage='thumbnail', thumbnail_status='pending', 
                   video_status='pending', upload_status='pending', youtube_upload_id=NULL, 
                   updated_at=? WHERE patch_id=?""",
                (datetime.now(timezone.utc).isoformat(), patch_id)
            )
            conn.commit()

    if _wants_json(request, ajax):
        return JSONResponse({"status": "deleted"})
    return RedirectResponse(url=f"/books/{book_id}/patches/build", status_code=303)


@router.post("/books/{book_id}/patches/{patch_id}/video/delete")
def delete_patch_video(
    request: Request, book_id: int, patch_id: int,
    ajax: int = Query(default=0),
):
    """Remove a patch's rendered MP4: the file, its Video Library row, and the
    publish pipeline's pointer at it. An upload that already reached YouTube is
    left alone - only the local artefact goes away, so the row keeps its
    history and the pipeline isn't rewound past the upload."""
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")

    video_path = _patch_video_path_for_patch(patch)
    legacy_path = repository._legacy_patch_video_path(book_id, patch_id)
    with locked_conn(request) as conn:
        for p in (video_path, legacy_path):
            row = conn.execute("SELECT id FROM videos WHERE file_path = ?", (str(p),)).fetchone()
            if row:
                video_repository.delete_video(conn, row["id"])
            # also handle row that still points at legacy while we delete new, etc.
            p.unlink(missing_ok=True)
        # fallback: any video row for this patch_id regardless of path
        row2 = conn.execute("SELECT id, file_path FROM videos WHERE patch_id = ?", (patch_id,)).fetchone()
        if row2:
            video_repository.delete_video(conn, row2["id"])

        pipeline = conn.execute(
            "SELECT upload_status FROM patch_pipeline WHERE patch_id = ?", (patch_id,)
        ).fetchone()
        if pipeline:
            if pipeline["upload_status"] == "done":
                # Giữ stage/upload_status (lịch sử YouTube), nhưng file local đã
                # bị xóa nên video_status không thể tiếp tục là 'done' — nếu không
                # UI vẫn coi patch là có video (nút xem video trỏ tới file đã xóa).
                conn.execute(
                    "UPDATE patch_pipeline SET video_status = 'pending', "
                    "video_id = NULL, video_path = NULL, "
                    "updated_at = ? WHERE patch_id = ?",
                    (datetime.now(timezone.utc).isoformat(), patch_id),
                )
            else:
                conn.execute(
                    "UPDATE patch_pipeline SET stage = 'video', video_status = 'pending', "
                    "video_id = NULL, video_path = NULL, updated_at = ? WHERE patch_id = ?",
                    (datetime.now(timezone.utc).isoformat(), patch_id),
                )
            conn.commit()

    if _wants_json(request, ajax):
        return JSONResponse({"status": "deleted"})
    return RedirectResponse(url=f"/books/{book_id}/patches/build", status_code=303)


@router.post("/books/{book_id}/patches/{patch_id}/youtube/delete")
def delete_patch_youtube(
    request: Request, book_id: int, patch_id: int,
    ajax: int = Query(default=0),
):
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        
        row = conn.execute("SELECT youtube_upload_id FROM patch_pipeline WHERE patch_id = ?", (patch_id,)).fetchone()
        if row and row["youtube_upload_id"]:
            conn.execute(
                """UPDATE patch_pipeline SET youtube_upload_id=NULL, upload_status='pending', 
                   playlist_status='pending', stage='upload', updated_at=? 
                   WHERE patch_id=?""",
                (datetime.now(timezone.utc).isoformat(), patch_id)
            )
            conn.commit()

    if _wants_json(request, ajax):
        return JSONResponse({"status": "deleted"})
    return RedirectResponse(url=f"/books/{book_id}/patches/build", status_code=303)


@router.post("/books/{book_id}/patches/{patch_id}/youtube-upload")
def upload_patch_video_to_youtube(
    request: Request, book_id: int, patch_id: int,
    privacy: str = Form(default=""),
    force_new: bool = Form(default=False),
):
    """Push a patch's already-generated MP4 (server-rendered or uploaded from
    Colab/Kaggle) to YouTube via the upload worker. Returns JSON."""
    with locked_conn(request) as conn:
        _pre_patch = repository.get_patch(conn, patch_id)
        if _pre_patch is None or _pre_patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        video_path = _patch_video_path_for_patch(_pre_patch)
        # fallback legacy for videos chưa migrate
        if not video_path.exists():
            legacy = repository._legacy_patch_video_path(book_id, patch_id)
            if legacy.exists():
                video_path = legacy
        if not video_path.exists():
            raise HTTPException(status_code=400, detail="Chưa có video cho patch này")
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        book = repository.get_book(conn, book_id)
        if book is None:
            raise HTTPException(status_code=404, detail="book not found")
        existing = conn.execute("SELECT * FROM patch_pipeline WHERE patch_id=?", (patch_id,)).fetchone()
        if existing and not force_new:
            if existing["stage"] == "published":
                return JSONResponse({"status": "skipped", "reason": "already_published",
                    "detail": "Video đã được publish; video YouTube cũ sẽ không bị thay thế.",
                    "can_force_new": True, "pipeline": dict(existing)})
            if existing["upload_status"] in {"claiming", "queued", "pending", "uploading"} and existing["youtube_upload_id"]:
                return JSONResponse({"status": "skipped", "reason": "upload_in_progress",
                    "detail": "Video đang được xếp hàng hoặc upload lên YouTube.",
                    "can_force_new": False, "pipeline": dict(existing)})
        if force_new and existing and existing["upload_status"] in {"claiming", "queued", "pending", "uploading"} and existing["stage"] != "published":
            raise HTTPException(status_code=409, detail="YouTube upload is already active")
        video_db_id = _register_patch_video(conn, book, patch, video_path)

    with locked_conn(request) as conn:
        if force_new:
            enqueue_patch_publish(conn, patch_id, force_new=True)
        seed_patch_video(conn, patch_id, video_db_id, str(video_path))
    status = _run_publish_stage(request, patch_id, book_id=book_id)
    return JSONResponse({"status": "queued", "reason": None, "can_force_new": False, "pipeline": status})


@router.get("/books/{book_id}/patches/{patch_id}/overlay-image")
def get_patch_overlay_image(request: Request, book_id: int, patch_id: int):
    """Render (idempotent, cached) and serve the per-patch overlay PNG
    (background + "Book - Patch" text). Powers the row thumbnail, the lightbox
    preview, download, and the batch "generate images" action."""
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        book = repository.get_book(conn, book_id)
        if book is None:
            raise HTTPException(status_code=404, detail="book not found")
        branding = get_effective_branding_config(conn, book)
    force = request.query_params.get("force") in {"1", "true"}
    if image_overlay.vault_thumbnail_source(patch) is not None:
        # Thumbnail thật của tập là ảnh lấy từ MediaVault.
        overlay = image_overlay.ensure_patch_thumbnail(
            book, patch, settings.default_font_path or None, force=force, branding=branding)
    else:
        overlay = image_overlay.ensure_patch_overlay(
            book, patch, settings.default_font_path or None,
            background_path=patch.image_path or None,
            force=force,
            branding=branding,
            verify=True,
        )
    if overlay and Path(overlay).exists():
        return revalidated_file(request, overlay, "image/png")
    # Fall back to the raw patch/book background so the row still shows something.
    fallback = video_gen.resolve_patch_image(patch, book, settings.default_background_image)
    if fallback and Path(fallback).exists():
        return revalidated_file(request, fallback)
    raise HTTPException(status_code=404, detail="Chưa có ảnh nền để tạo overlay")


@router.get("/books/{book_id}/patches/{patch_id}/video")
def get_patch_video(request: Request, book_id: int, patch_id: int):
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        video_path = _patch_video_path_for_patch(patch)
        if not video_path.exists():
            # fallback legacy
            legacy = repository._legacy_patch_video_path(book_id, patch_id)
            if legacy.exists():
                video_path = legacy
        if not video_path.exists():
            raise HTTPException(status_code=404, detail="Video not generated yet")
        return FileResponse(str(video_path), media_type="video/mp4")


# ---------------------------------------------------------------------------
# Chunk manager: per-chunk view, max_chars override, resume-from-chunk,
# Google Drive export/import for Colab/Kaggle synthesis.
# ---------------------------------------------------------------------------




@router.post("/books/{book_id}/patches/{patch_id}/max_chars")
def update_patch_max_chars(
    request: Request, book_id: int, patch_id: int,
    max_chars: str = Form(default=""),
):
    value: int | None = None
    if max_chars.strip():
        try:
            value = int(max_chars)
        except ValueError:
            raise HTTPException(status_code=400, detail="max_chars must be an integer")
        if value < 1:
            raise HTTPException(status_code=400, detail="max_chars must be >= 1")
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        ok = repository.set_patch_max_chars(conn, patch_id, value)
    if not ok:
        raise HTTPException(status_code=400, detail="max_chars can only be changed while the patch is pending")
    return RedirectResponse(url=f"/books/{book_id}/patches/{patch_id}/chunks", status_code=303)


@router.post("/books/{book_id}/patches/{patch_id}/resume_from_chunk")
def resume_patch_from_chunk(
    request: Request, book_id: int, patch_id: int,
    from_index: int = Form(...),
):
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        ok = repository.resume_patch_from_chunk(conn, patch_id, from_index)
    if not ok:
        raise HTTPException(status_code=400, detail="patch must be 'failed' to resume from a chunk")
    return RedirectResponse(url=f"/books/{book_id}/patches/{patch_id}/chunks", status_code=303)


def _load_batch_patches(conn, book_id: int, patch_ids: list[int]):
    """Validate a multi-patch export selection and return (book, patches sorted by
    patch_index). Raises HTTPException on empty/unknown/processing selections."""
    if not patch_ids:
        raise HTTPException(status_code=400, detail="no patches selected")
    book = repository.get_book(conn, book_id)
    if book is None:
        raise HTTPException(status_code=404, detail="book not found")
    patches = []
    for patch_id in dict.fromkeys(patch_ids):  # dedupe, keep order
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail=f"patch {patch_id} not found")
        if patch.status == "processing":
            raise HTTPException(
                status_code=400,
                detail=f"cannot export patch {patch.name or patch.patch_index} while it is processing",
            )
        patches.append(patch)
    return book, sorted(patches, key=lambda p: p.patch_index)


def _save_export_audio_settings(
    conn, book_id: int, *, model_id: str, voice_id: str, max_chars: int, with_effects: int
) -> None:
    conn.execute(
        """UPDATE book
              SET export_tts_model=?, export_tts_voice_id=?, export_tts_max_chars=?,
                  export_tts_with_effects=?, updated_at=CURRENT_TIMESTAMP
            WHERE id=?""",
        (model_id, voice_id or None, max_chars or None, int(bool(with_effects)), book_id),
    )


@router.post("/books/{book_id}/patches/export-batch/download")
def download_batch_export(
    request: Request, book_id: int, patch_ids: list[int] = Form(...),
    model_id: str = Form("voxcpm2"), voice_id: str = Form(""), max_chars: int = Form(0),
    with_effects: int = Form(0),
):
    with locked_conn(request) as conn:
        book, patches = _load_batch_patches(conn, book_id, patch_ids)
        # Compute the timestamped batch name once and bake it into the notebook so
        # its fallback matches the zip filename.
        folder_name = drive_export.folder_name_for_batch(book.title, patches)
        zip_path = _build_or_400(
            drive_export.build_batch_export_zip,
            conn, patches, drive_folder_name=folder_name, hf_token=settings.hf_token,
            model_id=model_id, voice_id=voice_id or None, max_chars=max_chars,
            with_effects=bool(with_effects),
        )
        _save_export_audio_settings(
            conn, book_id, model_id=model_id, voice_id=voice_id,
            max_chars=max_chars, with_effects=with_effects,
        )
        conn.commit()
    return FileResponse(
        str(zip_path),
        media_type="application/zip",
        filename=f"{folder_name}.zip",
    )


@router.post("/books/{book_id}/patches/export-batch")
def export_batch_to_drive(
    request: Request, book_id: int, patch_ids: list[int] = Form(...), sync_target_id: int = Form(...),
    model_id: str = Form("voxcpm2"), voice_id: str = Form(""), max_chars: int = Form(0),
    with_effects: int = Form(0),
):
    with locked_conn(request) as conn:
        book, patches = _load_batch_patches(conn, book_id, patch_ids)
        target = repository.get_drive_sync_target(conn, sync_target_id)
        if target is None:
            raise HTTPException(status_code=400, detail="Sync target not found")

        folder_name = drive_export.folder_name_for_batch(book.title, patches)
        package_dir, batch_manifest = _build_or_400(
            drive_export.build_batch_export_package,
            conn, patches, drive_folder_name=folder_name, hf_token=settings.hf_token,
            model_id=model_id, voice_id=voice_id or None, max_chars=max_chars,
            with_effects=bool(with_effects),
        )
        try:
            batch_folder = drive_export.publish_package(package_dir, target["folder_path"], folder_name)
            for entry in batch_manifest["patches"]:
                patch_folder = batch_folder / entry["folder"]
                repository.create_patch_export(
                    conn, entry["patch_id"], str(patch_folder), str(patch_folder), entry["chunk_count"],
                    sync_target_id=target["id"], local_folder_path=str(patch_folder), commit=False,
                )
            _save_export_audio_settings(
                conn, book_id, model_id=model_id, voice_id=voice_id,
                max_chars=max_chars, with_effects=with_effects,
            )
            conn.commit()
        except Exception as exc:
            logger.exception("batch export to Google Drive failed for book %s", book_id)
            conn.rollback()
            raise HTTPException(status_code=500, detail=f"Drive Desktop export failed: {exc}")
        finally:
            shutil.rmtree(package_dir, ignore_errors=True)

    return RedirectResponse(url=f"/books/{book_id}", status_code=303)


@router.post("/books/{book_id}/patches/export-batch-api")
def export_batch_to_drive_api(
    request: Request, book_id: int, patch_ids: list[int] = Form(...), account_id: int = Form(...),
    model_id: str = Form("voxcpm2"), voice_id: str = Form(""), max_chars: int = Form(0),
    with_effects: int = Form(0),
):
    """Upload the batch package to Google Drive via the Drive API (drive.file scope) so
    the Kaggle notebook can use it. This is the API counterpart of export_batch_to_drive,
    which copies into a local Google Drive Desktop folder - files that arrive on Drive
    that way (or via rclone / manual upload) are invisible to the drive.file scope the
    Kaggle GDRIVE_CREDS secret uses, so Kaggle could never find them. Uploading through
    the app's own API makes the batch (and every result the notebook pushes back) visible
    to those same credentials.

    The account chosen here MUST be the one whose "Copy Kaggle credentials" JSON is stored
    in the Kaggle GDRIVE_CREDS secret: drive.file only reveals files created by that exact
    account."""
    with locked_conn(request) as conn:
        book, patches = _load_batch_patches(conn, book_id, patch_ids)
        if google_drive.get_account(conn, account_id) is None:
            raise HTTPException(status_code=400, detail="Google Drive account not found")

        folder_name = drive_export.folder_name_for_batch(book.title, patches)
        # The notebook runs on Kaggle with THIS account's credentials baked in, so there
        # is no GDRIVE_CREDS secret to set up by hand. It has to be the same account that
        # receives the upload below - drive.file lets it see nothing else anyway.
        package_dir, batch_manifest = _build_or_400(
            drive_export.build_batch_export_package,
            conn, patches, drive_folder_name=folder_name, hf_token=settings.hf_token,
            gdrive_creds=google_drive.kaggle_credentials(conn, account_id),
            model_id=model_id, voice_id=voice_id or None, max_chars=max_chars,
            with_effects=bool(with_effects),
        )
        try:
            service = google_drive.get_drive_service(conn, account_id)
            root_id = google_drive.get_or_create_root_folder(service)
            batch_folder = google_drive.create_folder(service, folder_name, parent_id=root_id)
            folder_map = google_drive.upload_directory(service, batch_folder["id"], str(package_dir))
            for entry in batch_manifest["patches"]:
                sub = folder_map.get(entry["folder"], batch_folder)
                repository.create_patch_export(
                    conn, entry["patch_id"], sub["id"], sub["link"], entry["chunk_count"],
                    drive_account_id=account_id, commit=False,
                )
            _save_export_audio_settings(
                conn, book_id, model_id=model_id, voice_id=voice_id,
                max_chars=max_chars, with_effects=with_effects,
            )
            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        except Exception as exc:
            logger.exception("batch export to Google Drive API failed for book %s", book_id)
            conn.rollback()
            raise HTTPException(status_code=500, detail=f"Drive API export failed: {exc}")
        finally:
            shutil.rmtree(package_dir, ignore_errors=True)

    return RedirectResponse(url=f"/books/{book_id}", status_code=303)


@router.post("/books/{book_id}/patches/export-batch-kaggle")
def export_batch_to_kaggle(
    request: Request, book_id: int, patch_ids: list[int] = Form(...),
    model_id: str = Form("voxcpm2"), voice_id: str = Form(""), max_chars: int = Form(0),
    with_effects: int = Form(0),
    auto_create_video: int | None = Form(None),
    auto_upload_youtube: int | None = Form(None),
    automation_mode: str = Form("per_patch"),
    kaggle_account_id: str = Form(""),
):
    """Enqueue a kaggle_tts job: the Kaggle kernel reads and writes the batch through
    Google Drive API, and the worker imports only the Drive ``result`` folder. One
    live job per book at a time (dedupe_key), same reasoning as the other export
    routes' dedupe keys.

    ``kaggle_account_id`` (tuỳ chọn): chạy đúng tài khoản Kaggle này thay vì tự chọn
    tài khoản rảnh. Bận/hết quota thì job chờ chính tài khoản đó, không đổi sang cái
    khác. Batch đã có notebook trên một tài khoản thì vẫn tiếp tục trên tài khoản đó.

    Automation mirrors the "Tạo âm thanh" dialog (/tts/generate): auto_create_video /
    auto_upload_youtube (absent = legacy behavior, only the old publish hook runs)
    chain video + YouTube after TTS. Luôn ``per_patch`` — mỗi patch xong audio sẽ
    chuỗi ngay sang video/YouTube; tham số ``automation_mode`` chỉ giữ lại để tương
    thích ngược và luôn được chuẩn hoá về ``per_patch``."""
    if automation_mode not in ("per_patch", "after_all"):
        raise HTTPException(400, f"automation_mode phải là per_patch hoặc after_all, got {automation_mode!r}")
    # Chuẩn hoá: UI mới luôn per_patch; after_all chỉ để tương thích payload cũ.
    automation_mode = "per_patch"
    chosen_account: int | None = None
    if kaggle_account_id.strip():
        try:
            chosen_account = int(kaggle_account_id)
        except ValueError:
            raise HTTPException(400, "kaggle_account_id không hợp lệ")
    with locked_conn(request) as conn:
        if chosen_account is not None:
            from app import kaggle_accounts
            account = kaggle_accounts.get_account(conn, chosen_account)
            if account is None:
                raise HTTPException(400, "Không tìm thấy tài khoản Kaggle đã chọn")
            if account["status"] == "disabled":
                raise HTTPException(400, f"Tài khoản Kaggle {account['username']} đang tắt")
        book, patches = _load_batch_patches(conn, book_id, patch_ids)
        dedupe_key = f"kaggle_tts:book={book_id}"
        existing = store.find_live_by_dedupe(conn, dedupe_key)
        if existing is not None:
            return JSONResponse({"job_id": existing.id})
        payload = {
            "book_id": book_id,
            "patch_ids": [p.id for p in patches],
            "model_id": model_id,
            "voice_id": voice_id or None,
            "max_chars": max_chars,
            "with_effects": bool(with_effects),
        }
        if auto_create_video is not None:
            payload["auto_create_video"] = bool(auto_create_video)
        if auto_upload_youtube is not None:
            payload["auto_upload_youtube"] = bool(auto_upload_youtube)
            if auto_upload_youtube:
                # Upload cần video làm tiền đề — giống BatchRunDialog của nút audio.
                payload["auto_create_video"] = True
        if "auto_create_video" in payload or "auto_upload_youtube" in payload:
            payload["automation_mode"] = automation_mode
        if chosen_account is not None:
            payload["kaggle_account_id"] = chosen_account
        from types import SimpleNamespace
        from app import kaggle_packages
        package = kaggle_packages.register(
            conn, SimpleNamespace(id=None, payload=payload, created_at=kaggle_packages.now()),
        )
        if package is not None:
            payload["package_id"] = package["id"]
        job_id = store.enqueue(
            conn, "kaggle_tts", payload=payload,
            book_id=book_id,
            dedupe_key=dedupe_key,
        )
        if job_id is not None and package is not None:
            kaggle_packages.update(conn, package["id"], last_job_id=job_id)
        _save_export_audio_settings(
            conn, book_id, model_id=model_id, voice_id=voice_id,
            max_chars=max_chars, with_effects=with_effects,
        )
        conn.commit()
    return JSONResponse({"job_id": job_id})


@router.get("/books/{book_id}/patches/kaggle-drive-result")
def check_kaggle_drive_result(
    request: Request, book_id: int, account_id: int = Query(...), batch: str = Query(...),
):
    """Check (không tải) thư mục Drive/result của một batch Kaggle.

    Kaggle API không tạo zip và không tải trực tiếp từ Kaggle: kernel ghi merged
    WAV + timeline sidecar vào Drive/result, worker/app chỉ đọc thư mục này.
    Endpoint này liệt kê file đã có để UI tick chọn từng patch rồi gọi
    kaggle-drive-import tải dần từng patch thay vì đợi cả batch.
    """
    with locked_conn(request) as conn:
        book = repository.get_book(conn, book_id)
        if book is None:
            raise HTTPException(status_code=404, detail="book not found")
        if google_drive.get_account(conn, account_id) is None:
            raise HTTPException(status_code=400, detail="Google Drive account not found")
        try:
            service = google_drive.get_drive_service(conn, account_id)
            folder_id = google_drive.find_batch_folder(service, batch)
            if folder_id is None:
                return JSONResponse({"batch": batch, "files": [], "patches": []})
            files = google_drive.list_result_files(service, folder_id)
        except Exception as exc:
            logger.exception("check Drive/result failed for batch %s", batch)
            raise HTTPException(status_code=500, detail=f"Drive/result check failed: {exc}")
        patches = repository.list_patches(conn, book_id)
        available = {f.get("name") for f in files}
        items = []
        for p in patches:
            wav = drive_export.result_wav_name(p)
            items.append({
                "patch_id": p.id,
                "patch_index": p.patch_index,
                "status": p.status,
                "result_wav": wav,
                # Chunks + done marker (merged here on import), or a merged WAV
                # from a notebook that still merged.
                "ready": chunk_import.marker_name(wav) in available or wav in available,
            })
    return JSONResponse({"batch": batch, "files": files, "patches": items})


@router.post("/books/{book_id}/patches/kaggle-drive-import")
def import_kaggle_drive_result(
    request: Request, book_id: int,
    account_id: int = Form(...), batch: str = Form(...), patch_ids: list[int] = Form(...),
    auto_create_video: int | None = Form(None),
    auto_upload_youtube: int | None = Form(None),
    automation_mode: str = Form("per_patch"),
):
    """Tải từng patch đã chọn từ Drive/result và cài đặt dần (progressive import).

    Chỉ tải đúng WAV + timeline sidecar của các patch được tick, không tải cả
    thư mục result, không đụng tới Kaggle Output/zip. Mỗi patch xong được
    mark done + chuỗi automation ngay (per_patch) hoặc hook cũ khi không bật
    automation, nên kernel còn chạy vẫn tạo được audio/video dần dần.
    """
    with locked_conn(request) as conn:
        book = repository.get_book(conn, book_id)
        if book is None:
            raise HTTPException(status_code=404, detail="book not found")
        if google_drive.get_account(conn, account_id) is None:
            raise HTTPException(status_code=400, detail="Google Drive account not found")
        patches = []
        for pid in dict.fromkeys(patch_ids):
            p = repository.get_patch(conn, pid)
            if p is None or p.book_id != book_id:
                raise HTTPException(status_code=404, detail=f"patch {pid} not found")
            patches.append(p)
        if not patches:
            raise HTTPException(status_code=400, detail="no patches selected")
    tmp_dir = Path(tempfile.mkdtemp(prefix="kaggle-drive-import-"))
    try:
        with locked_conn(request) as conn:
            service = google_drive.get_drive_service(conn, account_id)
            folder_id = google_drive.find_batch_folder(service, batch)
            if folder_id is None:
                raise HTTPException(status_code=404, detail=f"Drive batch folder not found: {batch}")
            available = {f.get("name") for f in google_drive.list_result_files(service, folder_id)}
            # Patches with a done marker are merged here from their chunks; only the
            # rest (older notebooks that merged) need their result WAV downloaded.
            chunked = {p.id for p in patches
                       if chunk_import.marker_name(drive_export.result_wav_name(p)) in available}
            wanted: set[str] = set()
            for p in patches:
                if p.id in chunked:
                    continue
                wav = drive_export.result_wav_name(p)
                wanted.update({wav, Path(wav).stem + ".timeline.json"})
            downloaded = (google_drive.download_selected_results(service, folder_id, str(tmp_dir), wanted)
                          if wanted else [])
        by_name = {Path(d).name: Path(d) for d in downloaded}
        imported: list[int] = []
        missing: list[int] = []
        errors: dict[int, str] = {}
        for p in patches:
            audio_path = repository.get_patch_audio_path(book_id, p.patch_index)
            if p.id in chunked:
                try:
                    audio_path = Path(chunk_import.import_from_drive(
                        lambda: locked_conn(request), service, folder_id, p, tmp_dir / "chunks"))
                except chunk_import.ChunkImportError as exc:
                    logger.warning("chunk import failed for patch %s: %s", p.id, exc)
                    errors[p.id] = str(exc)
                    missing.append(p.id)
                    continue
            else:
                src = by_name.get(drive_export.result_wav_name(p))
                if src is None or not src.is_file():
                    missing.append(p.id)
                    continue
                try:
                    sf.info(str(src))
                except Exception:
                    logger.warning("Drive/result WAV invalid for patch %s", p.id, exc_info=True)
                    missing.append(p.id)
                    continue
                try:
                    patch_import.install_imported_wav(src, audio_path)
                except Exception:
                    logger.warning("install Drive/result WAV failed for patch %s", p.id, exc_info=True)
                    missing.append(p.id)
                    continue
            _warm_thumbnail(request, p.id)
            with locked_conn(request) as conn:
                repository.mark_patch_done(conn, p.id, str(audio_path))
                want_video = bool(auto_create_video) if auto_create_video is not None else False
                want_upload = bool(auto_upload_youtube) if auto_upload_youtube is not None else False
                if want_video or want_upload:
                    policy = {"auto_create_video": want_video, "auto_upload_youtube": want_upload}
                    if want_upload:
                        policy["auto_create_video"] = True
                    enqueue_patch_video(conn, p.id, request_policy=policy)
                else:
                    on_patch_audio_ready(conn, p.id)
            imported.append(p.id)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("import Drive/result failed for batch %s", batch)
        raise HTTPException(status_code=500, detail=f"Drive/result import failed: {exc}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return JSONResponse({"imported": imported, "missing": missing,
                         "errors": {str(pid): reason for pid, reason in errors.items()}})


@router.post("/books/{book_id}/patches/{patch_id}/import")
def import_patch_from_drive(request: Request, book_id: int, patch_id: int):
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        if patch.status == "processing":
            raise HTTPException(status_code=400, detail="cannot import while the patch is processing")
        export = repository.get_latest_patch_export(conn, patch_id)
        if export is None:
            raise HTTPException(status_code=400, detail="this patch has never been exported")
        if not export.local_folder_path:
            raise HTTPException(status_code=400, detail="Legacy Drive API export: export again through Google Drive Desktop or upload result files manually")
        package_folder = Path(export.local_folder_path)
        if not package_folder.is_dir():
            raise HTTPException(status_code=400, detail="Export folder is unavailable; check Google Drive Desktop or export again")

        plan_inputs = repository.fetch_patch_chunk_inputs(conn, patch)

    expected_chunk_count = len(repository.build_chunk_plan_from_inputs(plan_inputs))

    chunk_dir = Path(settings.data_root) / "books" / str(book_id) / "patches" / f"{patch_id}_chunks"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    # Imported chunks are not LightTTS output — invalidate its reuse marker.
    (chunk_dir / ".light_tts_meta").unlink(missing_ok=True)

    # Copying and merging the chunk WAVs is hundreds of MB of disk I/O. It runs outside
    # locked_conn so the shared connection - and therefore every other request - stays
    # free; only the short status writes below take the lock.
    try:
        batch_root = package_folder
        while not (batch_root / "batch_manifest.json").is_file() and batch_root != batch_root.parent:
            batch_root = batch_root.parent
        manifest_path = batch_root / "batch_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else None
        entry = next((item for item in (manifest or {}).get("patches", []) if item.get("patch_id") == patch_id), None)
        result = patch_import.resolve_batch_result(package_folder, patch_id)
        audio_path = Path(settings.data_root) / "books" / str(book_id) / "patches" / f"{patch_id}.wav"
        if result and result.is_file():
            installed = False
            try:
                sf.info(str(result))
                patch_import.install_imported_wav(result, audio_path)
                installed = True
            except Exception:
                logger.warning("batch result WAV invalid for patch %s; falling back to chunks", patch_id, exc_info=True)
            if installed:
                _warm_thumbnail(request, patch_id)
                with locked_conn(request) as conn:
                    repository.mark_patch_done(conn, patch_id, str(audio_path))
                    on_patch_audio_ready(conn, patch_id)
                    repository.update_patch_export(conn, export.id, status="imported", imported_chunk_count=expected_chunk_count)
                return RedirectResponse(url=f"/books/{book_id}/patches/{patch_id}/chunks", status_code=303)
        patch_folder = patch_import.safe_batch_path(batch_root, entry.get("folder", "")) if entry else package_folder
        if patch_folder and (patch_folder / "manifest.json").is_file():
            # Current notebooks leave only chunks: merge them through the same pipeline
            # a local TTS run uses. Anything short of a complete, matching set falls
            # through to the chunk-progress import below.
            with locked_conn(request) as conn:
                patch_row = repository.get_patch(conn, patch_id)
            try:
                merged = chunk_import.assemble_patch_from_chunks(
                    lambda: locked_conn(request), patch_row, chunk_import.read_patch_folder(patch_folder))
            except chunk_import.ChunkImportError as exc:
                logger.info("patch %s chunks not mergeable yet (%s); importing chunk progress", patch_id, exc)
            else:
                _warm_thumbnail(request, patch_id)
                with locked_conn(request) as conn:
                    repository.mark_patch_done(conn, patch_id, merged)
                    on_patch_audio_ready(conn, patch_id)
                    repository.update_patch_export(conn, export.id, status="imported", imported_chunk_count=expected_chunk_count)
                return RedirectResponse(url=f"/books/{book_id}/patches/{patch_id}/chunks", status_code=303)
        chunk_source_dir = patch_folder / "output" if patch_folder else package_folder / "output"
        if not chunk_source_dir.is_dir():
            chunk_source_dir = package_folder / "output"
        if not chunk_source_dir.is_dir():
            chunk_source_dir = package_folder

        imported = 0
        expected_info = None
        for i in range(expected_chunk_count):
            name = f"chunk_{i:03d}.wav"
            local_path = chunk_dir / name
            if local_path.exists():
                info = sf.info(str(local_path))
                if expected_info is None:
                    expected_info = (info.samplerate, info.channels)
                elif (info.samplerate, info.channels) != expected_info:
                    raise ValueError("chunk samplerate/channels mismatch")
                imported += 1
                continue
            source_path = patch_import.safe_batch_path(batch_root, str(chunk_source_dir.relative_to(batch_root) / name)) if chunk_source_dir.is_relative_to(batch_root) else None
            if source_path is None or not source_path.is_file():
                break  # first missing chunk: stop here, contiguous prefix ends
            info = sf.info(str(source_path))
            if expected_info is None:
                expected_info = (info.samplerate, info.channels)
            elif (info.samplerate, info.channels) != expected_info:
                raise ValueError("chunk samplerate/channels mismatch")
            shutil.copy2(source_path, local_path)
            imported += 1

        if imported >= expected_chunk_count:
            book_dir = Path(settings.data_root) / "books" / str(book_id) / "patches"
            audio_path = Path(book_dir / f"{patch_id}.wav")
            chunk_paths = [str(chunk_dir / f"chunk_{i:03d}.wav") for i in range(expected_chunk_count)]
            temp_audio = audio_path.with_name(f".{audio_path.stem}.{uuid.uuid4().hex}.tmp.wav")
            try:
                audio_merge.concat_wavs(chunk_paths, str(temp_audio), pause_ms=300,
                                        max_seconds=audio_merge.YOUTUBE_MAX_SECONDS)
                metadata = []
                patch_manifest = (patch_folder or package_folder) / "manifest.json"
                if patch_manifest.is_file():
                    metadata = patch_import.timeline_metadata(json.loads(patch_manifest.read_text(encoding="utf-8")))
                timeline = patch_import.build_import_timeline([Path(p) for p in chunk_paths], metadata, 300)
                patch_import.install_imported_wav(temp_audio, audio_path, timeline)
            finally:
                temp_audio.unlink(missing_ok=True)
            # Chunk files (downloaded from Drive) are intentionally kept on disk, same as
            # the local synthesis path in worker.py - not auto-deleted after merge.
            _warm_thumbnail(request, patch_id)
            with locked_conn(request) as conn:
                repository.mark_patch_done(conn, patch_id, str(audio_path))
                on_patch_audio_ready(conn, patch_id)
                repository.update_patch_export(conn, export.id, status="imported", imported_chunk_count=imported)
        else:
            with locked_conn(request) as conn:
                repository.update_patch_chunk_progress(conn, patch_id, imported)
                repository.update_patch_export(conn, export.id, status="partially_imported", imported_chunk_count=imported)
    except Exception as exc:
        logger.exception("import from Google Drive Desktop failed for patch %s", patch_id)
        with locked_conn(request) as conn:
            repository.update_patch_export(conn, export.id, status="failed", error_message=str(exc))
        raise HTTPException(status_code=500, detail=f"Drive Desktop import failed: {exc}")

    return RedirectResponse(url=f"/books/{book_id}/patches/{patch_id}/chunks", status_code=303)


@router.post("/books/{book_id}/patches/backgrounds/generate")
async def generate_patch_backgrounds(request: Request, book_id: int):
    """Xếp hàng tạo ảnh nền AI riêng cho từng patch (Pollinations, miễn phí).

    Body JSON: ``{"style": "realistic", "patch_ids": [...], "only_missing": true}``.
    - ``style`` khóa phong cách theo cả sách và lưu vào ``overlay_config``
      (``ai_background_style``) để lần sau mặc định đúng style đã chọn; bỏ trống
      thì dùng style đã lưu, chưa có thì job tự rút ngẫu nhiên.
    - ``patch_ids`` bỏ trống = mọi patch của sách; ``only_missing`` (mặc định
      true) bỏ qua patch đã có ``image_path`` để không vẽ lại ảnh cũ.
    Mỗi patch là một job ``background_gen`` riêng (dedupe theo patch, retry giữ
    nguyên seed) — tiến độ xem ở trang Queue. Lỗi mạng ở một patch không chặn
    các patch khác, cũng không chặn publish (thumbnail fallback về nền chung).
    """
    from app import background_gen

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    style = str(body.get("style") or "").strip()
    if style and style not in background_gen.STYLES:
        raise HTTPException(400, f"style không hợp lệ (đã có: {', '.join(sorted(background_gen.STYLES))})")
    only_missing = body.get("only_missing", True) is not False
    raw_ids = body.get("patch_ids") or []

    with locked_conn(request) as conn:
        book = repository.get_book(conn, book_id)
        if book is None:
            raise HTTPException(404, "book not found")
        cfg = image_overlay.parse_overlay_config(book.overlay_config)
        effective_style = style or cfg.get("ai_background_style") or ""
        if style and style != cfg.get("ai_background_style"):
            cfg["ai_background_style"] = style
            conn.execute(
                "UPDATE book SET overlay_config = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (json.dumps(cfg, ensure_ascii=False), book_id),
            )
            conn.commit()
        all_patches = repository.list_patches(conn, book_id)
        if raw_ids:
            wanted = {int(pid) for pid in raw_ids if isinstance(pid, int) or str(pid).isdigit()}
            targets = [p for p in all_patches if p.id in wanted]
        else:
            targets = list(all_patches)
        if only_missing:
            targets = [p for p in targets if not p.image_path]
        queued = 0
        for patch in targets:
            payload = {"patch_id": patch.id, "book_id": book_id}
            if effective_style:
                payload["style"] = effective_style
            if store.enqueue(
                conn, "background_gen", payload=payload,
                book_id=book_id, patch_id=patch.id,
                dedupe_key=f"background_gen:patch={patch.id}",
            ) is not None:
                queued += 1
    return JSONResponse({
        "ok": True,
        "queued": queued,
        "skipped": len(targets) - queued,
        "targets": len(targets),
        "style": effective_style or None,
    })


@router.post("/books/{book_id}/patches/{patch_id}/background")
async def set_patch_background(
    request: Request,
    book_id: int,
    patch_id: int,
    background_path: str = Form(default=""),
):
    """Set patch background to an existing library path (empty = clear to book default)."""
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        path = background_path.strip() or None
        if path:
            from app.routes.books import _list_backgrounds
            allowed = {item["path"] for item in _list_backgrounds()}
            if path not in allowed:
                raise HTTPException(status_code=400, detail="unknown background path")
        repository.save_patch_image(conn, patch_id, path)
    return JSONResponse({"ok": True, "patch_id": patch_id})


@router.post("/books/{book_id}/patches/{patch_id}/upload-audio")
async def upload_patch_audio(
    request: Request,
    book_id: int,
    patch_id: int,
    audio: UploadFile = File(...),
):
    """Upload a completed audio file for a patch and mark it as done."""
    ext = Path(audio.filename or "").suffix.lower()
    if ext not in {".wav", ".mp3", ".ogg", ".flac"}:
        raise HTTPException(status_code=400, detail=f"Unsupported audio format: {ext}")

    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")

    audio_dir = Path(settings.data_root) / "books" / str(book_id) / "patches"
    audio_dir.mkdir(parents=True, exist_ok=True)
    audio_path = audio_dir / f"{patch_id}.wav"
    with open(audio_path, "wb") as dest:
        shutil.copyfileobj(audio.file, dest)

    _warm_thumbnail(request, patch_id)
    with locked_conn(request) as conn:
        repository.mark_patch_done(conn, patch_id, str(audio_path))
        on_patch_audio_ready(conn, patch_id)

    return JSONResponse({"ok": True, "patch_id": patch_id})


@router.post("/books/{book_id}/patches/{patch_id}/audio-settings")
async def set_patch_audio_settings(request: Request, book_id: int, patch_id: int):
    """Gán giọng đọc riêng cho patch (model + voice). Chuỗi rỗng = kế thừa sách.

    Giọng riêng luôn thắng cấu hình chung khi chạy TTS; muốn đổi hàng loạt thì
    reset patch về kế thừa qua /patches/reset-voices."""
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    tts_model = str(body.get("tts_model") or "").strip() or None
    tts_voice_id = str(body.get("tts_voice_id") or "").strip() or None
    if tts_model is not None:
        from app.tts_engine import resolve_engine_id

        try:
            tts_model = resolve_engine_id(tts_model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        repository.set_patch_audio_settings(conn, patch_id, tts_model, tts_voice_id)
    return JSONResponse({"ok": True, "patch_id": patch_id,
                         "tts_model": tts_model, "tts_voice_id": tts_voice_id})


@router.post("/books/{book_id}/patches/reset-voices")
async def reset_patch_voices(request: Request, book_id: int):
    """Xoá giọng riêng của các patch (về kế thừa cấu hình sách)."""
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    try:
        patch_ids = [int(value) for value in body.get("patch_ids") or []]
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="patch_ids must be a list of integers")
    with locked_conn(request) as conn:
        book = repository.get_book(conn, book_id)
        if book is None:
            raise HTTPException(status_code=404, detail="book not found")
        owned = {patch.id for patch in repository.list_patches(conn, book_id)}
        reset = repository.clear_patch_audio_settings(
            conn, [patch_id for patch_id in patch_ids if patch_id in owned])
    return JSONResponse({"ok": True, "reset": reset})


def _youtube_patch(conn, book_id, patch_id):
    book = repository.get_book(conn, book_id)
    patch = repository.get_patch(conn, patch_id)
    if not book or not patch or patch.book_id != book_id:
        raise HTTPException(404, "patch not found")
    return book, patch


@router.get("/books/{book_id}/youtube-metadata-preview")
def youtube_metadata_preview(request: Request, book_id: int, patch_id: int | None = None):
    with locked_conn(request) as conn:
        book = repository.get_book(conn, book_id)
        patch = repository.get_patch(conn, patch_id) if patch_id else next(iter(repository.list_patches(conn, book_id)), None)
        if not book or not patch or patch.book_id != book_id:
            raise HTTPException(404, "patch not found")
        from app.production_defaults import resolve_effective_youtube_metadata
        return resolve_effective_youtube_metadata(
            conn, book, patch, get_patch_youtube_override(conn, patch.id),
            repository.build_patch_metadata_context(conn, book, patch))


@router.post("/books/{book_id}/youtube-metadata-preview")
async def youtube_metadata_preview_draft(request: Request, book_id: int):
    """Resolve the rendered title/description/tags from a draft config without saving it."""
    data = await request.json()
    config = data.get("config")
    patch_id = data.get("patch_id")
    with locked_conn(request) as conn:
        book = repository.get_book(conn, book_id)
        if book is None:
            raise HTTPException(404, "book not found")
        patch = repository.get_patch(conn, patch_id) if patch_id else next(iter(repository.list_patches(conn, book_id)), None)
        if not patch or patch.book_id != book_id:
            last_patch = next(iter(repository.list_patches(conn, book_id)), None)
            if not last_patch:
                raise HTTPException(400, "book has no patches to preview against")
            patch = last_patch
        try:
            validated = validate_book_youtube_config(config) if config is not None else None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        from app.production_defaults import get_effective_youtube_config
        if validated is None:
            validated = get_effective_youtube_config(conn, book)
        context = {**repository.build_patch_metadata_context(conn, book, patch),
                   "intro_seconds": 0.0}
        try:
            return resolve_patch_youtube_metadata(
                book, patch, get_patch_youtube_override(conn, patch.id), context, config=validated)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc


@router.post("/books/{book_id}/patches/youtube-description")
async def push_youtube_descriptions(request: Request, book_id: int):
    """Dựng lại description từ cấu hình hiện tại và đẩy lên các video đã đăng.

    Body: {patch_ids: [int], chapters_enabled: bool | null, dry_run: bool}.
    chapters_enabled null = theo cấu hình YouTube của sách; true/false ghi đè cho
    riêng lượt cập nhật này (hiện / ẩn danh sách tên chương). dry_run chỉ trả về
    description sẽ gửi, không gọi YouTube. Tiêu đề, tags và quyền riêng tư giữ nguyên.
    """
    data = await request.json()
    raw_ids = data.get("patch_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(400, "patch_ids không được để trống")
    try:
        patch_ids = list(dict.fromkeys(int(value) for value in raw_ids))
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "patch_ids phải là danh sách số") from exc
    chapters = data.get("chapters_enabled")
    if chapters is not None and not isinstance(chapters, bool):
        raise HTTPException(400, "chapters_enabled phải là true, false hoặc null")
    dry_run = bool(data.get("dry_run"))

    from app.production_defaults import get_effective_youtube_config

    items: list[dict] = []
    with locked_conn(request) as conn:
        book = repository.get_book(conn, book_id)
        if book is None:
            raise HTTPException(404, "book not found")
        try:
            config = dict(get_effective_youtube_config(conn, book))
        except ValueError as exc:
            raise HTTPException(400, f"cấu hình YouTube không hợp lệ: {exc}") from exc
        if chapters is not None:
            config["chapters_enabled"] = chapters
        # Chỉ cần description: không sinh nhãn AI (gọi model) cho mỗi patch.
        config["auto_ai_labels"] = False
        for patch_id in patch_ids:
            item: dict = {"patch_id": patch_id}
            items.append(item)
            patch = repository.get_patch(conn, patch_id)
            if patch is None or patch.book_id != book_id:
                item.update(status="skipped", reason="patch không thuộc sách này")
                continue
            item["patch_index"] = patch.patch_index
            upload = conn.execute(
                """SELECT yu.id, yu.youtube_video_id, yu.account_id
                     FROM patch_pipeline pp
                     JOIN youtube_uploads yu ON yu.id = pp.youtube_upload_id
                    WHERE pp.patch_id=? AND yu.status='done' AND yu.youtube_video_id IS NOT NULL
                      AND yu.youtube_video_id != ''""",
                (patch_id,),
            ).fetchone()
            if upload is None:
                item.update(status="skipped", reason="patch chưa đăng lên YouTube")
                continue
            context = {**repository.build_patch_metadata_context(conn, book, patch), "intro_seconds": 0.0}
            try:
                metadata = resolve_patch_youtube_metadata(
                    book, patch, get_patch_youtube_override(conn, patch_id), context, config=config)
            except ValueError as exc:
                item.update(status="failed", reason=str(exc))
                continue
            item.update(upload_id=upload["id"], youtube_video_id=upload["youtube_video_id"],
                        account_id=upload["account_id"], description=metadata["description"])

    pending = [item for item in items if "description" in item and "status" not in item]
    if dry_run:
        for item in pending:
            item["status"] = "preview"
    elif pending:
        if not youtube.is_configured():
            raise HTTPException(400, "YouTube chưa được cấu hình")

        def push(conn):
            for item in pending:
                try:
                    with youtube.use_account(item["account_id"]):
                        youtube.update_video_description(conn, item["youtube_video_id"], item["description"])
                    conn.execute("UPDATE youtube_uploads SET description=? WHERE id=?",
                                 (item["description"], item["upload_id"]))
                    conn.commit()
                    item["status"] = "updated"
                except Exception as exc:  # noqa: BLE001 - one video failing must not stop the batch
                    logger.warning("cập nhật description cho patch %s thất bại", item["patch_id"], exc_info=True)
                    item.update(status="failed", reason=str(exc)[:500])

        # Gọi YouTube ngoài db_lock để không chặn các request khác.
        await asyncio.to_thread(_off_lock, request, push)

    for item in items:
        item.pop("account_id", None)
        item.pop("upload_id", None)
    counts = {status: sum(1 for item in items if item.get("status") == status)
              for status in ("updated", "preview", "skipped", "failed")}
    return {"items": items, **counts, "requested": len(patch_ids)}


@router.post("/books/{book_id}/patches/youtube-remap")
async def remap_youtube_video_urls(request: Request, book_id: int):
    """Dò tên video YouTube đã upload và gắn lại URL video với patch tương ứng.

    Body: {dry_run: bool, prefer_playlist?: bool}. dry_run chỉ trả về kế hoạch, không
    ghi DB. Nguồn gồm youtube_uploads đã xong, bảng videos cũ có youtube_video_id và
    playlist YouTube của sách; video chưa có dòng upload sẽ được tạo dòng hoàn tất
    khi áp dụng để patch_pipeline trỏ tới và UI hiện được link YouTube.
    """
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001 - body rỗng/không hợp lệ
        data = {}
    if not isinstance(data, dict):
        raise HTTPException(400, "body phải là JSON object")
    dry_run = bool(data.get("dry_run"))
    from app.youtube_patch_remap import load_book_playlist, remap_book_youtube_videos

    with locked_conn(request) as conn:
        if repository.get_book(conn, book_id) is None:
            raise HTTPException(404, "book not found")
    playlist = await asyncio.to_thread(
        _off_lock, request, lambda conn: load_book_playlist(conn, book_id, refresh=dry_run))
    with locked_conn(request) as conn:
        return remap_book_youtube_videos(conn, book_id, dry_run=dry_run, playlist=playlist,
                                         prefer_playlist=data.get("prefer_playlist") is True)


@router.get("/books/{book_id}/patches/{patch_id}/youtube-metadata")
def get_youtube_metadata(request: Request, book_id: int, patch_id: int):
    with locked_conn(request) as conn:
        book, patch = _youtube_patch(conn, book_id, patch_id)
        override = get_patch_youtube_override(conn, patch_id)
        pipeline = conn.execute("SELECT stage,last_error,thumbnail_path,video_path,thumbnail_status,video_status,upload_status,playlist_status FROM patch_pipeline WHERE patch_id = ?", (patch_id,)).fetchone()
        context = repository.build_patch_metadata_context(conn, book, patch)
        from app.production_defaults import resolve_effective_youtube_metadata
        return {"metadata": resolve_effective_youtube_metadata(conn, book, patch, override, context), "override": override, "pipeline": dict(pipeline) if pipeline else {}}


@router.post("/books/{book_id}/patches/{patch_id}/youtube-metadata")
async def save_youtube_metadata(request: Request, book_id: int, patch_id: int):
    data = await request.json()
    with locked_conn(request) as conn:
        book, patch = _youtube_patch(conn, book_id, patch_id)
        try:
            save_patch_youtube_override(conn, patch_id, data)
            from app.production_defaults import resolve_effective_youtube_metadata
            return resolve_effective_youtube_metadata(
                conn, book, patch, data, repository.build_patch_metadata_context(conn, book, patch))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc


@router.post("/books/{book_id}/patches/{patch_id}/publish")
async def publish_patch(request: Request, book_id: int, patch_id: int):
    data = await request.json()
    with locked_conn(request) as conn:
        book, patch = _youtube_patch(conn, book_id, patch_id)
        if not youtube.is_configured() or not youtube.get_creds_from_db(conn):
            raise HTTPException(400, "YouTube connection is required")
        if getattr(request.app.state, "job_queue", None) is None:
            raise HTTPException(503, "Upload worker is unavailable")
        override = {k: v for k, v in data.items() if k != "force_new"}
        if any(k in {"title", "description", "genre_tags", "tags", "privacy_status", "playlist"} for k in override):
            save_patch_youtube_override(conn, patch_id, override)
        effective_override = get_patch_youtube_override(conn, patch_id)
        from app.production_defaults import resolve_effective_youtube_metadata
        metadata = resolve_effective_youtube_metadata(
            conn, book, patch, effective_override, repository.build_patch_metadata_context(conn, book, patch))
    force_new = bool(data.get("force_new"))
    # The publish stage renders the thumbnail with PIL (and the video if it is still
    # missing), so it goes off the shared lock and off the event loop like every other
    # slow publish step.
    pipeline = await asyncio.to_thread(
        _off_lock, request,
        lambda conn: _advance_and_enqueue(conn, patch_id, book_id=book_id, force_new=force_new),
    )
    return {"metadata": metadata, "pipeline": pipeline}


@router.post("/books/{book_id}/patches/{patch_id}/publish/retry")
def retry_publish_patch(request: Request, book_id: int, patch_id: int, force_new: bool = False):
    with locked_conn(request) as conn:
        _youtube_patch(conn, book_id, patch_id)
    return _run_publish_stage(request, patch_id, book_id=book_id, force_new=force_new)


@router.post("/books/{book_id}/patches/{patch_id}/republish-confirm")
def republish_confirm(request: Request, book_id: int, patch_id: int):
    """Xác nhận publish lại một patch đã publish: audio mới được chấp nhận, pipeline
    được reset để dựng video mới + upload — lịch sử upload cũ giữ nguyên."""
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        try:
            pipeline = confirm_patch_republish(conn, patch_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        automation = enqueue_patch_video(conn, patch_id, force_new=True)
    return {"pipeline": pipeline, "automation": automation}


@router.post("/books/{book_id}/patches/{patch_id}/import-local")
async def import_patch_from_upload(
    request: Request,
    book_id: int,
    patch_id: int,
    files: list[UploadFile] = File(...),
):
    """Import synthesized audio from uploaded files - no Google Drive connection needed.

    Accepts either the individual chunk_NNN.wav files, or a single .zip containing them
    (e.g. what you'd download after running the notebook on another Google account). Used
    for the fully-offline round trip: download package locally -> run on any Colab/Kaggle
    account -> upload the resulting .wav files back here.
    """
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(status_code=404, detail="patch not found")
        if patch.status == "processing":
            raise HTTPException(status_code=400, detail="cannot import while the patch is processing")

        plan_inputs = repository.fetch_patch_chunk_inputs(conn, patch)

    expected_chunk_count = len(
        await asyncio.to_thread(repository.build_chunk_plan_from_inputs, plan_inputs)
    )

    chunk_dir = Path(settings.data_root) / "books" / str(book_id) / "patches" / f"{patch_id}_chunks"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    # Uploaded chunks are not LightTTS output — invalidate its reuse marker.
    (chunk_dir / ".light_tts_meta").unlink(missing_ok=True)

    # Unzipping and merging the uploads is heavy disk I/O, so it stays outside
    # locked_conn: holding the shared connection through it would block every other
    # request for the whole import.
    def _import_chunks() -> tuple[int, Path | None]:
        # Pull every chunk_NNN.wav out of the uploads (loose .wav files and/or .zip archives)
        # and drop them into the chunk dir, keeping only names we actually expect.
        wanted = {f"chunk_{i:03d}.wav" for i in range(expected_chunk_count)}
        saved = 0
        for upload in files:
            name = Path(upload.filename or "").name
            if name.lower().endswith(".zip"):
                tmp_zip = chunk_dir / f".upload_{uuid.uuid4().hex[:8]}.zip"
                try:
                    with open(tmp_zip, "wb") as out:
                        shutil.copyfileobj(upload.file, out)
                    with zipfile.ZipFile(tmp_zip) as zf:
                        for member in zf.namelist():
                            base = Path(member).name
                            if base in wanted:
                                with zf.open(member) as src, open(chunk_dir / base, "wb") as dst:
                                    shutil.copyfileobj(src, dst)
                                saved += 1
                finally:
                    tmp_zip.unlink(missing_ok=True)
            elif name in wanted:
                with open(chunk_dir / name, "wb") as out:
                    shutil.copyfileobj(upload.file, out)
                saved += 1

        if saved == 0:
            raise HTTPException(
                status_code=400,
                detail="no matching chunk_NNN.wav files found in the upload",
            )

        # Same contiguous-prefix logic as the Drive import: count how many chunks we have
        # in order, merge into the patch WAV if the whole set is present, else just record
        # progress so the local worker (or another upload) can finish the rest.
        imported = 0
        for i in range(expected_chunk_count):
            if (chunk_dir / f"chunk_{i:03d}.wav").exists():
                imported += 1
            else:
                break

        if imported < expected_chunk_count:
            return imported, None

        book_dir = Path(settings.data_root) / "books" / str(book_id) / "patches"
        audio_path = Path(book_dir / f"{patch_id}.wav")
        chunk_paths = [str(chunk_dir / f"chunk_{i:03d}.wav") for i in range(expected_chunk_count)]
        temp_audio = audio_path.with_name(f".{audio_path.stem}.{uuid.uuid4().hex}.wav")
        try:
            audio_merge.concat_wavs(chunk_paths, str(temp_audio), pause_ms=300,
                                    max_seconds=audio_merge.YOUTUBE_MAX_SECONDS)
            patch_import.install_imported_wav(temp_audio, audio_path, None)
        except audio_merge.AudioTooLongError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            temp_audio.unlink(missing_ok=True)
        return imported, audio_path

    imported, audio_path = await asyncio.to_thread(_import_chunks)

    if audio_path is not None:
        await asyncio.to_thread(_warm_thumbnail, request, patch_id)

    with locked_conn(request) as conn:
        if audio_path is not None:
            repository.mark_patch_done(conn, patch_id, str(audio_path))
            on_patch_audio_ready(conn, patch_id)
        else:
            repository.update_patch_chunk_progress(conn, patch_id, imported)

    return RedirectResponse(url=f"/books/{book_id}/patches/{patch_id}/chunks", status_code=303)


# drive_export names a batch's merged files "<patch_index:03d> - <patch name>.wav"
# (plus a matching .timeline.json), so the leading number is the only part that
# identifies the patch - the name half is free text the user may have renamed around.
_RESULT_INDEX_RE = re.compile(r"^\s*(\d{1,4})(?!\d)")
_RESULT_BOOK_EPISODE_RE = re.compile(r"^\s*(\d+)_(\d{1,4})(?!\d)")


def _result_patch_index(filename: str, book_id: int | None = None) -> int | None:
    """Resolve a zero-based patch index from either legacy ``NNN - name`` files or
    the canonical ``<book_id>_<episode>`` name (episode is one-based)."""
    name = Path(filename).name
    canonical = _RESULT_BOOK_EPISODE_RE.match(name)
    if canonical:
        if book_id is not None and int(canonical.group(1)) != book_id:
            return None
        episode = int(canonical.group(2))
        return episode - 1 if episode > 0 else None
    match = _RESULT_INDEX_RE.match(name)
    return int(match.group(1)) if match else None


def _write_timeline_sidecar(audio_path: Path, timeline: dict) -> None:
    sidecar = audio_path.with_suffix(".timeline.json")
    temp = sidecar.with_name(f".{sidecar.name}.{uuid.uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(timeline), encoding="utf-8")
        os.replace(temp, sidecar)
    finally:
        temp.unlink(missing_ok=True)


def _install_result_upload(audio_path: Path, audio: UploadFile | None, timeline_file: UploadFile | None) -> dict:
    """Install one patch's uploaded result WAV and/or timeline sidecar.

    A timeline is kept only when it describes the WAV it lands on - the same rule
    load_timeline applies to a sidecar read from disk - so one dropped against the
    wrong patch is reported back rather than installed. Raises ValueError with a
    user-facing reason when nothing can be installed at all."""
    timeline = None
    if timeline_file is not None:
        try:
            timeline = json.loads(timeline_file.file.read().decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError(f"timeline không đọc được: {exc}") from exc

    if audio is None:
        # A timeline on its own backfills the sidecar of audio already in place.
        if not audio_path.is_file():
            raise ValueError("chưa có audio để gắn timeline")
        info = audio_info(audio_path)
        checked = validate_timeline(timeline, info.samplerate, info.frames)
        if checked is not None:
            _write_timeline_sidecar(audio_path, checked)
        return {"audio": False, "timeline": "installed" if checked else "rejected"}

    staged = audio_path.with_name(f".{audio_path.name}.{uuid.uuid4().hex}.upload")
    try:
        with open(staged, "wb") as dest:
            shutil.copyfileobj(audio.file, dest)
        try:
            info = audio_info(staged)
        except sf.SoundFileError as exc:
            raise ValueError(f"WAV không hợp lệ: {exc}") from exc
        checked = validate_timeline(timeline, info.samplerate, info.frames) if timeline is not None else None
        # checked=None also clears a stale sidecar left by an earlier upload.
        patch_import.install_imported_wav(staged, audio_path, checked)
    finally:
        staged.unlink(missing_ok=True)
    return {
        "audio": True,
        "timeline": "none" if timeline is None else ("installed" if checked else "rejected"),
    }


def _result_patch_publish_state(conn, patch_id: int) -> str | None:
    pipeline = conn.execute(
        """SELECT pp.stage, pp.youtube_upload_id, yu.status AS youtube_status,
                  yu.youtube_video_id
             FROM patch_pipeline pp
             LEFT JOIN youtube_uploads yu ON yu.id=pp.youtube_upload_id
            WHERE pp.patch_id=?""", (patch_id,),
    ).fetchone()
    if pipeline and pipeline["youtube_video_id"]:
        return "published"
    live_job = conn.execute(
        """SELECT 1 FROM job
            WHERE (patch_id=? OR (job_type='patch_video' AND json_extract(payload_json, '$.patch_id')=?))
              AND job_type IN ('patch_video', 'youtube_upload')
              AND status IN ('pending', 'running') LIMIT 1""", (patch_id, patch_id),
    ).fetchone()
    if live_job or (pipeline and pipeline["youtube_status"] in {"pending", "uploading"}):
        return "active"
    return None


def _result_inbox(book_id: int) -> Path:
    # Mỗi ebook dùng chính data/books/<book_id> làm nơi nhận file lớn để toàn bộ
    # EPUB, WAV, timeline và artefact liên quan nằm chung một hồ sơ dễ quản lý.
    folder = Path(settings.data_root) / "books" / str(book_id)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _archive_move(root: Path, source: Path, kind: str) -> Path:
    """Move a processed result file into <root>/processed or <root>/rejected,
    collision-safe (suffix .1, .2, ... — files are never overwritten)."""
    dest_dir = root / kind
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / source.name
    n = 1
    while dest.exists():
        base = source.name[:len(source.name) - len(source.suffix)]
        dest = dest_dir / f"{base}.{n}{source.suffix}"
        n += 1
    source.replace(dest)
    return dest


def _row_file_outcomes(row: dict, group: dict, outcome: dict | None) -> list[dict]:
    """Per-file outcome for a result row: which of the dropped files went where."""
    entries = []
    audio_file = group.get("audio")
    if audio_file is not None:
        ok = bool(outcome and outcome.get("audio"))
        entries.append({
            "filename": audio_file.filename,
            "outcome": "processed" if ok else "rejected",
            "reason": None if ok else row.get("detail"),
        })
    timeline_file = group.get("timeline")
    if timeline_file is not None:
        timeline_outcome = (outcome or {}).get("timeline")
        entries.append({
            "filename": timeline_file.filename,
            "outcome": "rejected" if timeline_outcome == "rejected" else "processed",
            "reason": row.get("detail") if timeline_outcome == "rejected" else None,
        })
    if not entries and row.get("filename"):
        entries.append({
            "filename": row["filename"], "outcome": "rejected",
            "reason": row.get("detail"),
        })
    return entries


def _inbox_chunk_dirs(folder: Path) -> list[Path]:
    """Top-level inbox folders holding notebook chunk output (a batch folder, its
    patches/ folder or one patch_NNN folder, as extracted from Drive's zip)."""
    # The inbox is the book's own data folder: skip the app's folders (the chapter
    # chunk store alone can hold thousands of files) instead of walking them.
    own = {"processed", "rejected", "chapters", "audio", "patches"}
    return [
        path for path in folder.iterdir()
        if path.is_dir() and path.name not in own and not path.name.startswith(".")
        and next(chunk_import.find_patch_folders(path), None) is not None
    ]


@router.get("/books/{book_id}/patches/result-inbox")
def result_inbox_status(request: Request, book_id: int):
    with locked_conn(request) as conn:
        if repository.get_book(conn, book_id) is None:
            raise HTTPException(status_code=404, detail="book not found")
        patches = repository.list_patches(conn, book_id)
    folder = _result_inbox(book_id)
    files = sorted(
        path.name for path in folder.iterdir()
        if path.is_file() and path.name.lower().endswith((".wav", ".timeline.json", ".zip"))
    ) + sorted(f"{path.name}/" for path in _inbox_chunk_dirs(folder))
    processed_dir = folder / "processed"
    rejected_dir = folder / "rejected"
    processed = sorted(p.name for p in processed_dir.iterdir() if p.is_file()) if processed_dir.is_dir() else []
    rejected = sorted(p.name for p in rejected_dir.iterdir() if p.is_file()) if rejected_dir.is_dir() else []
    states = {}
    for patch in patches:
        if patch.status != "done" or not patch.audio_path:
            continue
        try:
            with locked_conn(request) as inner:
                check = evaluate_patch_preflight(inner, patch.id)
        except Exception:
            continue
        states[patch.id] = {"state": check["state"], "code": check["code"],
                            "error": check["error"]}
    return {"path": str(folder.resolve()), "files": files, "count": len(files),
            "processed": processed, "rejected": rejected, "patches": states}


@router.post("/books/{book_id}/patches/result-inbox/open")
def open_result_inbox(request: Request, book_id: int):
    with locked_conn(request) as conn:
        if repository.get_book(conn, book_id) is None:
            raise HTTPException(status_code=404, detail="book not found")
    folder = _result_inbox(book_id).resolve()
    try:
        if sys.platform == "win32":
            os.startfile(str(folder))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(folder)])
        else:
            subprocess.Popen(["xdg-open", str(folder)])
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Không mở được folder: {exc}") from exc
    return {"ok": True, "path": str(folder)}


@router.post("/books/{book_id}/patches/result-inbox/process")
async def process_result_inbox(request: Request, book_id: int):
    """Process local large files without sending them through HTTP multipart.

    Legacy ``NNN - name`` inputs are renamed to ``<book_id>_<episode:03d>`` before
    being installed, while already-canonical files are accepted unchanged.
    """
    with locked_conn(request) as conn:
        if repository.get_book(conn, book_id) is None:
            raise HTTPException(status_code=404, detail="book not found")
        patches = {patch.patch_index: patch for patch in repository.list_patches(conn, book_id)}
    folder = _result_inbox(book_id)
    candidates = sorted(
        path for path in folder.iterdir()
        if path.is_file() and (path.name.lower().endswith(".wav") or path.name.lower().endswith(".timeline.json"))
    )
    # Notebook chunk output: Drive's zip(s) of the batch folder, or that folder
    # already extracted here. Both are merged locally.
    zips = sorted(path for path in folder.iterdir() if path.is_file() and path.name.lower().endswith(".zip"))
    chunk_dirs = sorted(_inbox_chunk_dirs(folder))
    renamed: list[dict] = []
    ready: list[Path] = []
    occupied: set[Path] = set()
    for source in candidates:
        index = _result_patch_index(source.name, book_id)
        if index is None or index not in patches:
            ready.append(source)
            continue
        suffix = ".timeline.json" if source.name.lower().endswith(".timeline.json") else ".wav"
        target = folder / f"{book_id}_{index + 1:03d}{suffix}"
        if source != target:
            if target.exists() or target in occupied:
                ready.append(source)
                continue
            source.rename(target)
            renamed.append({"from": source.name, "to": target.name})
        occupied.add(target)
        ready.append(target)
    if not ready and not zips and not chunk_dirs:
        return {"ok": True, "installed": 0, "renamed": [], "results": [], "path": str(folder.resolve())}
    handles = []
    uploads = []
    try:
        for path in [*ready, *zips]:
            handle = open(path, "rb")
            handles.append(handle)
            uploads.append(UploadFile(filename=path.name, file=handle))
        result = await _install_results(request, book_id, uploads, chunk_dirs)
    finally:
        for handle in handles:
            handle.close()
    result["renamed"] = renamed
    result["path"] = str(folder.resolve())

    # Lưu trữ file đã xử lý: file OK vào <book>/processed, file lỗi vào <book>/rejected
    # kèm file .reason.txt — giữ vĩnh viễn để đối soát, không bao giờ ghi đè. Một zip /
    # thư mục chunk phủ nhiều patch: chỉ cần một patch ghép được là tính đã xử lý.
    outcome_by_file: dict[str, tuple[str, str | None]] = {}
    for row in result.get("results", []):
        for entry in row.get("file_outcomes") or []:
            if outcome_by_file.get(entry["filename"], ("",))[0] == "processed":
                continue
            outcome_by_file[entry["filename"]] = (entry["outcome"], entry.get("reason"))
    archived = {"processed": [], "rejected": []}
    for target in [*ready, *zips, *chunk_dirs]:
        outcome, reason = outcome_by_file.get(target.name, (None, None))
        if outcome is None or outcome == "kept":
            continue
        dest = _archive_move(folder, target, outcome)
        archived[outcome].append({"from": target.name, "to": dest.name})
        if outcome == "rejected" and reason:
            try:
                dest.with_name(dest.name + ".reason.txt").write_text(str(reason), encoding="utf-8")
            except OSError:
                logger.warning("cannot write reason file for rejected inbox file %s", dest, exc_info=True)
    result["archived"] = archived
    return result


async def _install_chunk_folders(
    request: Request, book_id: int, labels: list[str], root: Path,
    patches: dict, publish_states: dict, done_ids: set[int],
) -> list[dict]:
    """Merge every patch_NNN chunk folder under ``root`` into its patch's audio.

    The patch is identified by its manifest's patch_id (the folder name is only a
    fallback for manifests without one); a manifest from another book is refused.
    ``labels`` are the dropped files the folders came from, for the per-file report.
    Returned ok rows carry ``audio_path`` for the caller to mark done."""
    def outcomes(outcome: str, reason: str | None = None) -> list[dict]:
        return [{"filename": label, "outcome": outcome, "reason": reason} for label in labels]

    by_id = {p.id: p for p in patches.values()}
    folders = list(chunk_import.find_patch_folders(root))
    if not folders:
        reason = "không có thư mục patch_NNN kèm manifest.json"
        return [{"filename": ", ".join(labels), "status": "skipped", "detail": reason,
                 "file_outcomes": outcomes("rejected", reason)}]
    rows = []
    for folder in folders:
        row = {"filename": f"{', '.join(labels)} › {folder.name}"}
        try:
            source = chunk_import.read_patch_folder(folder)
        except chunk_import.ChunkImportError as exc:
            rows.append({**row, "status": "error", "detail": str(exc), "file_outcomes": outcomes("rejected", str(exc))})
            continue
        manifest = source.manifest
        # Manifest từ sách/DB khác (vd. sách 37 import lại thành sách 3): book_id và
        # patch_id không còn nghĩa ở đây, nên khớp theo số thứ tự trong tên thư mục
        # patch_NNN. An toàn nhờ assemble_patch_from_chunks đối chiếu từng đoạn văn.
        foreign = manifest.get("book_id") not in (None, book_id)
        patch = None
        if not foreign and manifest.get("patch_id") is not None:
            patch = by_id.get(manifest.get("patch_id"))
        if patch is None and (foreign or manifest.get("patch_id") is None):
            try:
                patch = patches.get(int(folder.name.removeprefix("patch_")))
            except ValueError:
                patch = None
        if patch is None:
            reason = "không khớp patch nào của sách này"
            rows.append({**row, "status": "skipped", "detail": reason, "file_outcomes": outcomes("rejected", reason)})
            continue
        row.update(patch_id=patch.id, patch_index=patch.patch_index, patch_name=patch.name or str(patch.patch_index))
        if patch.id in done_ids:
            reason = f"trùng kết quả cho patch {patch.patch_index:03d}"
            rows.append({**row, "status": "skipped", "detail": reason, "file_outcomes": outcomes("rejected", reason)})
            continue
        if patch.status == "processing":
            rows.append({**row, "status": "error", "detail": "patch đang xử lý",
                         "file_outcomes": outcomes("rejected", "patch đang xử lý")})
            continue
        if publish_states[patch.id] == "active":
            reason = "patch đang tạo hoặc upload video"
            rows.append({**row, "status": "error", "detail": reason, "publish_status": "blocked_active_pipeline",
                         "file_outcomes": outcomes("rejected", reason)})
            continue
        try:
            audio_path = await asyncio.to_thread(
                chunk_import.assemble_patch_from_chunks, lambda: locked_conn(request), patch, source,
                ignore_ids=foreign)
        except (chunk_import.ChunkImportError, OSError, RuntimeError) as exc:
            logger.warning("chunk import failed for patch %s", patch.id, exc_info=True)
            rows.append({**row, "status": "error", "detail": str(exc), "file_outcomes": outcomes("rejected", str(exc))})
            continue
        done_ids.add(patch.id)
        timeline = "installed" if Path(audio_path).with_suffix(".timeline.json").is_file() else "none"
        rows.append({**row, "status": "ok", "audio": True, "timeline": timeline,
                     "publish_status": "pending_automation", "audio_path": audio_path,
                     "file_outcomes": outcomes("processed")})
    return rows


@router.post("/books/{book_id}/patches/upload-results")
async def upload_batch_results(
    request: Request,
    book_id: int,
    files: list[UploadFile] = File(...),
):
    """Install a batch's results in one drop.

    A ``.zip`` of the batch folder (or its ``patches/`` folder) - what Drive hands
    over when a folder is downloaded, possibly split over several zips - carries
    each patch's chunk WAVs and manifest.json; those patches are merged here, the
    way a local TTS run merges them (app/chunk_import.py). Merged WAVs from older
    notebooks still install as before: every "NNN - name.wav" is matched to the
    patch with index NNN, and a "NNN - name.timeline.json" beside it becomes the
    chapter sidecar. Timelines may also arrive on their own to backfill patches
    whose audio is already installed. Each file is reported back individually - one
    bad file never blocks the rest of the drop."""
    return await _install_results(request, book_id, files, [])


async def _install_results(
    request: Request, book_id: int, files: list[UploadFile], chunk_dirs: list[Path],
) -> dict:
    """upload_batch_results' body; ``chunk_dirs`` are folders already on disk (the
    result inbox) searched for patch_NNN chunk folders like an uploaded zip."""
    with locked_conn(request) as conn:
        if repository.get_book(conn, book_id) is None:
            raise HTTPException(status_code=404, detail="book not found")
        book = repository.get_book(conn, book_id)
        patches = {p.patch_index: p for p in repository.list_patches(conn, book_id)}
        policy = resolve_automation_policy(book)
        publish_states = {p.id: _result_patch_publish_state(conn, p.id) for p in patches.values()}

    groups: dict[int, dict[str, UploadFile]] = {}
    skipped: list[dict] = []
    zips: list[UploadFile] = []
    for upload in files:
        name = Path(upload.filename or "").name
        lower = name.lower()
        if lower.endswith(".zip"):
            zips.append(upload)
            continue
        kind = "timeline" if lower.endswith(".timeline.json") else "audio" if lower.endswith(".wav") else None
        index = _result_patch_index(name, book_id)
        if kind is None:
            reason = "chỉ nhận .zip (chunk của batch), .wav và .timeline.json"
        elif index is None or index not in patches:
            reason = "không khớp patch nào của sách này"
        elif kind in groups.get(index, {}):
            reason = f"trùng file {kind} cho patch {index:03d}"
        else:
            groups.setdefault(index, {})[kind] = upload
            continue
        skipped.append({"filename": name, "status": "skipped", "detail": reason,
                        "file_outcomes": [{"filename": name, "outcome": "rejected", "reason": reason}]})

    audio_dir = Path(settings.data_root) / "books" / str(book_id) / "patches"
    audio_dir.mkdir(parents=True, exist_ok=True)

    results: list[dict] = []
    installed_audio: list[tuple[int, Path]] = []
    installed_timelines: list[int] = []
    for index in sorted(groups):
        patch, group = patches[index], groups[index]
        audio_path = audio_dir / f"{patch.id}.wav"
        row = {
            "patch_id": patch.id,
            "patch_index": index,
            "patch_name": patch.name or str(index),
            "filename": (group.get("audio") or group["timeline"]).filename,
        }
        if patch.status == "processing":
            # Same refusal as the single-patch import: the worker owns this patch's
            # audio right now, so installing over it would race the merge.
            row["file_outcomes"] = _row_file_outcomes(row, group, None)
            results.append({**row, "status": "error", "detail": "patch đang xử lý"})
            continue
        if publish_states[patch.id] == "active":
            row["file_outcomes"] = _row_file_outcomes(row, group, None)
            results.append({**row, "status": "error", "detail": "patch đang tạo hoặc upload video", "publish_status": "blocked_active_pipeline"})
            continue
        try:
            outcome = await asyncio.to_thread(
                _install_result_upload, audio_path, group.get("audio"), group.get("timeline")
            )
        except (ValueError, OSError) as exc:
            logger.warning("result upload failed for patch %s", patch.id, exc_info=True)
            row["detail"] = str(exc)
            row["file_outcomes"] = _row_file_outcomes(row, group, None)
            results.append({**row, "status": "error", "detail": row["detail"]})
            continue
        if outcome["audio"]:
            installed_audio.append((patch.id, audio_path))
        if outcome.get("timeline") == "installed":
            installed_timelines.append(patch.id)
        row["file_outcomes"] = _row_file_outcomes(row, group, outcome)
        results.append({**row, "status": "ok", **outcome,
                        "publish_status": "pending_automation" if outcome["audio"] else "skipped_no_new_audio"})

    if zips or chunk_dirs:
        staging = Path(tempfile.mkdtemp(prefix=".chunk-import-", dir=_result_inbox(book_id)))
        try:
            sources: list[tuple[list[str], Path]] = [([d.name], d) for d in chunk_dirs]
            if zips:
                # All zips extract into one tree: Drive splits a big folder download
                # across several archives, and one patch's chunks may straddle two.
                tree = staging / "tree"
                tree.mkdir()
                names = []
                for upload in zips:
                    name = Path(upload.filename or "").name
                    archive = staging / f"{uuid.uuid4().hex}.zip"
                    try:
                        with open(archive, "wb") as out:
                            await asyncio.to_thread(shutil.copyfileobj, upload.file, out)
                        await asyncio.to_thread(chunk_import.extract_chunk_zip, archive, tree)
                        names.append(name)
                    except (zipfile.BadZipFile, OSError) as exc:
                        reason = f"zip không đọc được: {exc}"
                        skipped.append({"filename": name, "status": "skipped", "detail": reason,
                                        "file_outcomes": [{"filename": name, "outcome": "rejected", "reason": reason}]})
                    finally:
                        archive.unlink(missing_ok=True)
                if names:
                    sources.append((names, tree))
            done_ids = {patch_id for patch_id, _ in installed_audio}
            for labels, root in sources:
                rows = await _install_chunk_folders(request, book_id, labels, root, patches,
                                                    publish_states, done_ids)
                for row in rows:
                    if row.get("status") == "ok":
                        installed_audio.append((row["patch_id"], Path(row.pop("audio_path"))))
                        done_ids.add(row["patch_id"])
                    results.append(row)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    for patch_id, _ in installed_audio:
        await asyncio.to_thread(_warm_thumbnail, request, patch_id)

    with locked_conn(request) as conn:
        for patch_id, audio_path in installed_audio:
            repository.mark_patch_done(conn, patch_id, str(audio_path))

    # Cổng tự động hoá: với mỗi patch vừa có audio, enqueue_patch_video chạy preflight
    # (waiting_config / waiting_timeline / awaiting_republish_confirmation) và chỉ xếp
    # job patch_video khi sẵn sàng. Audio không đổi sau khi publish -> awaiting_confirmation
    # và KHÔNG reset pipeline (lịch sử upload giữ nguyên).
    with locked_conn(request) as conn:
        for patch_id, _ in installed_audio:
            result = next(row for row in results if row.get("patch_id") == patch_id)
            try:
                automation = enqueue_patch_video(conn, patch_id, force_new=True)
            except Exception as exc:  # audio remains installed and can be retried manually
                logger.warning("result publish enqueue failed for patch %s", patch_id, exc_info=True)
                result["publish_status"] = "enqueue_failed"
                result["publish_error"] = str(exc)
                continue
            state = automation["state"]
            if state == "queued":
                result["publish_status"] = "queued"
                result["job_id"] = automation["job_id"]
            elif state == "no_automation":
                result["publish_status"] = "skipped_auto_upload_disabled"
            elif state == "waiting_timeline":
                result["publish_status"] = "waiting_timeline"
                result["publish_error"] = automation.get("error")
            elif state == "waiting_config":
                result["publish_status"] = "waiting_config"
                result["publish_error"] = automation.get("error")
            elif state == "awaiting_republish_confirmation":
                result["publish_status"] = "awaiting_republish_confirmation"
                result["publish_error"] = automation.get("error")
            else:
                result["publish_status"] = "enqueue_failed"
                result["publish_error"] = automation.get("error")

    statuses = [r.get("publish_status") for r in results if r.get("status") == "ok"]
    return {
        "ok": True,
        "installed": len(installed_audio),
        "auto_upload": policy["auto_upload_youtube"],
        "auto_create_video": policy["auto_create_video"],
        "publish_ready": any(s == "queued" for s in statuses),
        "publish_warning": next(
            (r["publish_error"] for r in results if r.get("publish_status") == "waiting_config"
             and r.get("publish_error")), None),
        "results": results + skipped,
    }


@router.post("/books/{book_id}/patches/{patch_id}/publish/confirm")
def confirm_patch_publish(request: Request, book_id: int, patch_id: int):
    """Xác nhận publish lại sau khi audio thay đổi: đóng dấu audio hiện tại và ngay
    lập tức preflight + snapshot + enqueue video mới (upload intent theo policy).

    Lịch sử upload cũ (youtube_uploads) được giữ nguyên; pipeline trỏ sang render mới."""
    from fastapi import HTTPException

    with locked_conn(request) as conn:
        book = repository.get_book(conn, book_id)
        if book is None:
            raise HTTPException(status_code=404, detail="book not found")
        try:
            outcome = confirm_patch_republish(conn, patch_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    pipeline = outcome.get("pipeline") or {}
    return {
        "ok": True,
        "patch_id": patch_id,
        "state": outcome["state"],
        "job_id": outcome.get("job_id"),
        "deduplicated": outcome.get("deduplicated"),
        "code": outcome.get("code"),
        "error": outcome.get("error"),
        "stage": pipeline.get("stage"),
        "republish_confirmed_for": pipeline.get("republish_confirmed_for"),
        "note": "video mới đã được xếp hàng; upload sẽ chạy khi render xong",
    }
