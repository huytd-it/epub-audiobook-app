"""Global sound effect library routes: CRUD, bulk add/edit."""
from __future__ import annotations

import asyncio
import logging
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from app import repository, sound_effects
from app.config import settings
from app.deps import locked_conn

logger = logging.getLogger(__name__)

router = APIRouter()


def _effects_dir() -> Path:
    """Tính lúc gọi, để cấu hình đổi sau khi import (test) không ghi vào thư viện thật."""
    directory = Path(settings.data_root) / "effects"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _free_path(stem: str, ext: str) -> Path:
    """Đường dẫn chưa dùng: clip thứ hai cùng marker là biến thể, không được ghi đè clip đầu."""
    directory = _effects_dir()
    names = (f"{stem}{ext}", *(f"{stem}_{number}{ext}" for number in range(2, 1000)))
    return next(directory / name for name in names if not (directory / name).exists())


def _triggers_for(conn, marker: str) -> str:
    """Cụm từ của một marker mới thêm: theo các biến thể đã có, không thì gợi ý theo tên."""
    key = sound_effects.marker_key(marker)
    for effect in repository.list_sound_effects(conn):
        if sound_effects.marker_key(effect["marker"]) == key:
            return effect["triggers"]
    return sound_effects.suggest_triggers(marker)


_MIME_MAP = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg"}


@router.get("/effects/list")
def list_effects(request: Request):
    with locked_conn(request) as conn:
        effects = repository.list_sound_effects(conn)
    # Ngoài khoá DB: file mới phải giải mã một lần để biết có dùng được không.
    with ThreadPoolExecutor(8) as pool:
        problems = pool.map(sound_effects.clip_problem, effects)
        return JSONResponse({"effects": [{**effect, "problem": problem} for effect, problem in zip(effects, problems)]})


@router.post("/effects/add")
async def add_effect(
    request: Request,
    marker: str = Form(...),
    file: UploadFile = File(...),
    description: str = Form(default=""),
    triggers: str = Form(default=""),
    gain_db: str = Form(default="0"),
):
    ext = Path(file.filename or "").suffix or ".wav"
    safe_name = marker.strip("[]").replace(" ", "_").replace("/", "_")
    dest = _free_path(safe_name, ext)
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)
    with locked_conn(request) as conn:
        eid = repository.create_sound_effect(
            conn, None, marker, str(dest), description,
            triggers=sound_effects.clean_triggers(triggers) or _triggers_for(conn, marker),
            gain_db=sound_effects.clean_gain(gain_db))
    return JSONResponse({"ok": True, "id": eid})


@router.post("/effects/{effect_id}/edit")
async def edit_effect(request: Request, effect_id: int):
    body = await request.json()
    marker = body.get("marker", "").strip()
    description = body.get("description", "")
    if not marker:
        raise HTTPException(status_code=400, detail="marker required")
    with locked_conn(request) as conn:
        effect = repository.get_sound_effect(conn, effect_id)
        if effect is None:
            raise HTTPException(status_code=404, detail="effect not found")
        repository.update_sound_effect(
            conn, effect_id, marker, description,
            triggers=sound_effects.clean_triggers(body.get("triggers", effect["triggers"])),
            gain_db=sound_effects.clean_gain(body.get("gain_db", effect["gain_db"])))
    return JSONResponse({"ok": True})


@router.post("/effects/{effect_id}/delete")
def delete_effect(request: Request, effect_id: int):
    with locked_conn(request) as conn:
        effect = repository.get_sound_effect(conn, effect_id)
        if effect is None:
            raise HTTPException(status_code=404, detail="effect not found")
        p = Path(effect["file_path"])
        if p.exists():
            p.unlink(missing_ok=True)
        repository.delete_sound_effect(conn, effect_id)
    return JSONResponse({"ok": True})


@router.get("/effects/{effect_id}/audio")
def serve_effect_audio(request: Request, effect_id: int):
    with locked_conn(request) as conn:
        effect = repository.get_sound_effect(conn, effect_id)
    if effect is None:
        raise HTTPException(status_code=404, detail="effect not found")
    p = Path(effect["file_path"]).resolve()
    if not p.exists():
        raise HTTPException(status_code=404, detail="file not found")
    return FileResponse(str(p), media_type=_MIME_MAP.get(p.suffix.lower(), "application/octet-stream"))


@router.post("/effects/bulk-add")
async def bulk_add_effects(request: Request, files: list[UploadFile] = File(...)):
    """Upload multiple audio files. Marker = filename without extension."""

    # Write every upload to disk first, off the lock and off the event loop; the shared
    # connection is only taken for the short inserts afterwards.
    def _save_all() -> list[tuple[str, Path]]:
        saved = []
        for f in files:
            stem = Path(f.filename or "unknown").stem
            ext = Path(f.filename or "").suffix or ".wav"
            dest = _free_path(stem, ext)
            with open(dest, "wb") as out:
                shutil.copyfileobj(f.file, out)
            saved.append((f"[{stem}]", dest))
        return saved

    saved = await asyncio.to_thread(_save_all)

    added = []
    with locked_conn(request) as conn:
        for marker, dest in saved:
            eid = repository.create_sound_effect(conn, None, marker, str(dest), "",
                                                 triggers=_triggers_for(conn, marker))
            added.append({"id": eid, "marker": marker})
    return JSONResponse({"ok": True, "added": len(added), "effects": added})
