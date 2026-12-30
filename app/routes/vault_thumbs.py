"""API: chọn video trong MediaVault và tạo thumbnail đa dạng cho từng tập.

Trình duyệt không gọi thẳng MediaVault (nó chỉ nhận loopback): mọi thứ đi qua đây.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from app import mediavault, repository, vault_thumbs
from app.deps import locked_conn
from app.http_cache import revalidated_file
from app.image_overlay import ensure_patch_thumbnail, thumbnail_version, vault_thumbnail_source
from app.jobqueue import store
from app.production_defaults import get_effective_branding_config
from app.routes.patches import _off_lock

logger = logging.getLogger(__name__)
router = APIRouter()

# Video có cạnh ngắn dưới mức này cho thumbnail 16:9 bị mờ.
LOW_RES_HEIGHT = 720


def _vault_error(exc: mediavault.MediaVaultError) -> HTTPException:
    return HTTPException(502, str(exc))


def _describe_info(info: dict) -> dict:
    width, height = int(info.get("width") or 0), int(info.get("height") or 0)
    return {**info, "vertical": height > width > 0,
            "low_res": 0 < min(width, height) < LOW_RES_HEIGHT}


# ------------------------------------------------------------- MediaVault

@router.get("/api/mediavault/status")
def vault_status():
    try:
        info = mediavault.health()
        return {"ok": True, "url": mediavault.base_url(), "ffmpeg": bool(info.get("ffmpeg")),
                "version": info.get("version")}
    except mediavault.MediaVaultError as exc:
        return {"ok": False, "url": mediavault.base_url(), "error": str(exc)}


VIDEO_SORTS = {"newest", "oldest", "published", "largest", "longest", "sharpest", "title", "least_used"}


def _facet(items: list[dict], key: str, label: str | None = None) -> list[dict]:
    """[{value, label, count}] của một trường, nhiều video nhất trước."""
    found: dict[str, dict] = {}
    for item in items:
        value = item[key]
        if value:
            row = found.setdefault(value, {"value": value, "label": item[label or key] or value, "count": 0})
            row["count"] += 1
    return sorted(found.values(), key=lambda row: (-row["count"], row["label"]))


def _sort_videos(items: list[dict], sort: str) -> list[dict]:
    """Sắp xếp ổn định: bằng nhau thì giữ thứ tự mới tải trước của MediaVault."""
    if sort == "oldest":
        return items[::-1]
    if sort == "title":
        return sorted(items, key=lambda i: (not i["title"], i["title"].casefold()))
    if sort == "least_used":
        return sorted(items, key=lambda i: len(i["used_books"]))
    keys = {
        "published": lambda i: i["published_at"],
        "largest": lambda i: i["size"],
        "longest": lambda i: (i["info"] or {}).get("duration") or 0,
        "sharpest": lambda i: min((i["info"] or {}).get("width") or 0, (i["info"] or {}).get("height") or 0),
    }
    return sorted(items, key=keys[sort], reverse=True) if sort in keys else items


@router.get("/api/mediavault/videos")
def vault_videos(request: Request, q: str = "", keyword: str = "", author: str = "",
                 platform: str = "", usage: str = "", orientation: str = "", quality: str = "",
                 sort: str = "newest", offset: int = 0, limit: int = 48, book_id: int | None = None):
    """Một trang video trong Vault, kèm sách nào đã từng lấy ảnh từ video đó.

    ``usage``: unused | unused_here | used_here; ``orientation``: landscape | portrait;
    ``quality``: hd; ``sort``: xem ``VIDEO_SORTS``. Lọc và sắp xếp trên cả kho rồi mới
    cắt trang, vì MediaVault không biết sách nào đã dùng video hay kích thước khung."""
    if sort not in VIDEO_SORTS:
        raise HTTPException(400, "Kiểu sắp xếp không hợp lệ")
    try:
        cards = mediavault.list_all_videos(q=q)
    except mediavault.MediaVaultError as exc:
        raise _vault_error(exc) from exc
    items = []
    for card in cards:
        siblings = card.get("siblings") or [card]
        videos = sorted((s for s in siblings if s.get("kind") == "video"),
                        key=lambda s: (s.get("ordinal") or 0, s.get("id") or 0))
        if not videos:
            continue
        items.append({
            "asset_id": videos[0]["id"],
            "video_asset_ids": [v["id"] for v in videos],
            "post_id": card.get("post_id"),
            "platform": card.get("platform") or "",
            "platform_post_id": card.get("platform_post_id"),
            "title": card.get("title") or "",
            "author": card.get("author") or "",
            "author_id": card.get("author_id") or "",
            "keyword": card.get("source_keyword") or "",
            "poster_id": card.get("poster_id") or videos[0]["id"],
            "size": sum(int(v.get("size") or 0) for v in videos),
            "published_at": int(card.get("created_at") or 0),
        })
    facets = {"platforms": _facet(items, "platform"), "keywords": _facet(items, "keyword"),
              "authors": _facet(items, "author_id", "author")}

    used: dict[int, list[dict]] = {}
    with locked_conn(request) as conn:
        rows = conn.execute(
            """SELECT DISTINCT t.source_post_id, b.id, b.title FROM thumb_pool_image t
                 JOIN book b ON b.id = t.book_id WHERE t.source_post_id IS NOT NULL""").fetchall()
    for row in rows:
        used.setdefault(row["source_post_id"], []).append({"id": row["id"], "title": row["title"]})
    for item in items:
        item["used_books"] = used.get(item["post_id"], [])
        item["used_here"] = book_id is not None and any(b["id"] == book_id for b in item["used_books"])

    if platform:
        items = [i for i in items if i["platform"] == platform]
    if keyword:
        items = [i for i in items if i["keyword"] == keyword]
    if author:
        items = [i for i in items if i["author_id"] == author]
    if usage == "unused":
        items = [i for i in items if not i["used_books"]]
    elif usage in {"unused_here", "used_here"}:
        items = [i for i in items if i["used_here"] == (usage == "used_here")]

    # Kích thước phải mở file mới biết: chỉ đọc khi cần, sau khi các bộ lọc rẻ đã chạy.
    probe = orientation in {"landscape", "portrait"} or quality == "hd" or sort in {"longest", "sharpest"}
    infos = mediavault.video_infos([(i["asset_id"], i["size"]) for i in items], probe=probe)
    for item in items:
        info = infos.get(item["asset_id"])
        item["info"] = _describe_info(info) if info else None
    if orientation in {"landscape", "portrait"}:
        items = [i for i in items if i["info"] and i["info"]["vertical"] == (orientation == "portrait")]
    if quality == "hd":
        items = [i for i in items if i["info"] and i["info"].get("height") and not i["info"]["low_res"]]

    offset, limit = max(0, offset), max(1, min(limit, 200))
    return {"total": len(items), "offset": offset, "facets": facets,
            "items": _sort_videos(items, sort)[offset:offset + limit]}


@router.get("/api/mediavault/keywords")
def vault_keywords():
    try:
        return {"items": mediavault.keywords()}
    except mediavault.MediaVaultError as exc:
        raise _vault_error(exc) from exc


@router.get("/api/mediavault/assets/{asset_id}/thumb")
def vault_thumb(asset_id: int, w: int = 320):
    try:
        data, mime = mediavault.fetch_image(f"/api/assets/{asset_id}/thumb", {"w": max(96, min(w, 720))})
    except mediavault.MediaVaultError as exc:
        raise HTTPException(404, str(exc)) from exc
    return Response(data, media_type=mime, headers={"Cache-Control": "private, max-age=86400"})


@router.get("/api/mediavault/assets/{asset_id}/info")
def vault_video_info(asset_id: int):
    try:
        info = mediavault.video_info(asset_id)
    except mediavault.MediaVaultError as exc:
        raise _vault_error(exc) from exc
    return _describe_info(info)


# --------------------------------------------------------------- tổng quan

def _overview(conn, book_id: int) -> dict:
    book = repository.get_book(conn, book_id)
    if book is None:
        raise HTTPException(404, "book not found")
    patches = repository.list_patches(conn, book_id)
    branding = get_effective_branding_config(conn, book)
    uploaded = vault_thumbs.uploaded_patches(conn, [p.id for p in patches])
    pool = {row["patch_id"]: dict(row) for row in conn.execute(
        "SELECT * FROM thumb_pool_image WHERE book_id=? AND patch_id IS NOT NULL", (book_id,))}
    pipelines = {row["patch_id"]: dict(row) for row in conn.execute(
        """SELECT pp.patch_id, pp.thumbnail_path, pp.video_status FROM patch_pipeline pp
             JOIN patch p ON p.id = pp.patch_id WHERE p.book_id=?""", (book_id,))}
    counts = conn.execute(
        """SELECT COUNT(*) AS total, SUM(patch_id IS NULL) AS free,
                  COUNT(DISTINCT source_key) AS sources
             FROM thumb_pool_image WHERE book_id=?""", (book_id,)).fetchone()
    rows = []
    for patch in sorted(patches, key=lambda p: p.patch_index):
        image = pool.get(patch.id) if vault_thumbnail_source(patch) else None
        pipeline = pipelines.get(patch.id) or {}
        rows.append({
            "id": patch.id,
            "index": patch.patch_index,
            "episode": patch.patch_index + 1,
            "name": patch.name or f"Tập {patch.patch_index + 1}",
            "is_first": patch.patch_index == 0,
            "image_id": image["id"] if image else None,
            "source_title": image["source_title"] if image else "",
            "source_author": image["source_author"] if image else "",
            "source_key": image["source_key"] if image else "",
            "frame_no": image["frame_no"] if image else 0,
            "low_res": bool(image and 0 < image["height"] < LOW_RES_HEIGHT),
            "uploaded": patch.id in uploaded,
            "rendered": pipeline.get("video_status") == "done",
            "needs_push": patch.id in uploaded and vault_thumbs.needs_push(patch, pipeline.get("thumbnail_path")),
            "version": thumbnail_version(book, patch, branding),
        })
    job = conn.execute(
        """SELECT id, status, phase, progress_current, progress_total, error_message, result_json
             FROM job WHERE job_type='thumb_from_vault' AND book_id=? ORDER BY id DESC LIMIT 1""",
        (book_id,),
    ).fetchone()
    last_job = None
    if job is not None:
        last_job = {k: job[k] for k in ("id", "status", "phase", "progress_current",
                                         "progress_total", "error_message")}
        try:
            last_job["result"] = json.loads(job["result_json"]) if job["result_json"] else None
        except ValueError:
            last_job["result"] = None
    return {
        "book_id": book_id,
        "patches": rows,
        "pool": {"total": counts["total"] or 0, "free": counts["free"] or 0,
                 "sources": counts["sources"] or 0},
        "job": last_job,
    }


@router.get("/books/{book_id}/vault-thumbs")
def vault_overview(request: Request, book_id: int):
    with locked_conn(request) as conn:
        return _overview(conn, book_id)


@router.get("/books/{book_id}/vault-thumbs/pool")
def vault_pool(request: Request, book_id: int):
    """Mọi ảnh trong kho của sách (để chọn tay cho một tập)."""
    with locked_conn(request) as conn:
        rows = conn.execute(
            """SELECT t.id, t.source_key, t.source_title, t.source_author, t.frame_no, t.width,
                      t.height, t.patch_id, p.patch_index
                 FROM thumb_pool_image t LEFT JOIN patch p ON p.id = t.patch_id
                WHERE t.book_id=? ORDER BY t.id""", (book_id,)).fetchall()
    return {"items": [{**dict(row), "episode": row["patch_index"] + 1 if row["patch_index"] is not None else None}
                      for row in rows]}


@router.get("/books/{book_id}/vault-thumbs/pool/{image_id}")
def vault_pool_image(request: Request, book_id: int, image_id: int):
    with locked_conn(request) as conn:
        row = conn.execute("SELECT path FROM thumb_pool_image WHERE id=? AND book_id=?",
                           (image_id, book_id)).fetchone()
    if row is None or not Path(row["path"]).is_file():
        raise HTTPException(404, "ảnh không còn trong kho")
    return FileResponse(row["path"], headers={"Cache-Control": "private, max-age=86400"})


@router.get("/books/{book_id}/patches/{patch_id}/thumbnail")
def patch_thumbnail(request: Request, book_id: int, patch_id: int):
    """Thumbnail YouTube thật của tập (ảnh Vault nếu có, nếu không là overlay chung)."""
    from app.config import settings

    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(404, "patch not found")
        book = repository.get_book(conn, book_id)
        branding = get_effective_branding_config(conn, book)
    path = ensure_patch_thumbnail(book, patch, settings.default_font_path or None, branding=branding)
    if not path or not Path(path).is_file():
        raise HTTPException(404, "Chưa có ảnh nền để tạo thumbnail")
    return revalidated_file(request, path, "image/png")


@router.get("/books/{book_id}/patches/{patch_id}/vault-candidates")
def vault_candidates(request: Request, book_id: int, patch_id: int, limit: int = 48):
    """Danh sách ứng viên cho modal chọn khung của một tập."""
    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(404, "patch not found")
        items = vault_thumbs.candidate_images(conn, book_id, patch, limit=limit)
    return {"items": items, "total": len(items)}


# ------------------------------------------------------------------ tạo ảnh

@router.post("/books/{book_id}/vault-thumbs/generate")
async def vault_generate(request: Request, book_id: int):
    """Body: ``{asset_ids, only_missing=true, include_uploaded=true, push_youtube=true}``.

    ``asset_ids`` là id video (asset) trong MediaVault; mỗi bài chỉ tính một lần."""
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    raw_ids = body.get("asset_ids") or []
    asset_ids = list(dict.fromkeys(int(a) for a in raw_ids if str(a).isdigit()))
    if not asset_ids:
        raise HTTPException(400, "Chưa chọn video nào trong Vault")
    only_missing = body.get("only_missing", True) is not False
    include_uploaded = body.get("include_uploaded", True) is not False
    push_youtube = body.get("push_youtube", True) is not False
    try:
        multiplier = int(body.get("multiplier") or 1)
    except (TypeError, ValueError):
        multiplier = 1
    multiplier = max(1, multiplier)

    def describe() -> list[dict]:
        sources: dict[int, dict] = {}
        for asset_id in asset_ids:
            detail = mediavault._request("GET", f"/api/assets/{asset_id}")
            asset = detail.get("asset") or {}
            if asset.get("kind") != "video" or asset.get("post_id") in sources:
                continue
            videos = sorted((s for s in detail.get("siblings") or [] if s.get("kind") == "video"),
                            key=lambda s: (s.get("ordinal") or 0, s.get("id") or 0))
            sources[asset["post_id"]] = {
                "post_id": asset["post_id"],
                "asset_id": asset["id"],
                "video_asset_ids": [v["id"] for v in videos] or [asset["id"]],
                "platform_post_id": asset.get("platform_post_id") or "",
                "title": asset.get("title") or "",
                "author": asset.get("author") or "",
            }
        return list(sources.values())

    try:
        sources = await asyncio.to_thread(describe)
    except mediavault.MediaVaultError as exc:
        raise _vault_error(exc) from exc
    if not sources:
        raise HTTPException(400, "Các mục đã chọn không còn là video trong Vault")

    with locked_conn(request) as conn:
        if repository.get_book(conn, book_id) is None:
            raise HTTPException(404, "book not found")
        targets = vault_thumbs.target_patches(conn, book_id, include_uploaded=include_uploaded,
                                              only_missing=only_missing)
        if not targets:
            raise HTTPException(400, "Không còn tập nào cần ảnh (tập 1 luôn giữ thumbnail chính)")
        # Đúng số người dùng yêu cầu (tập × hệ số), không trừ ảnh còn dư trong kho.
        # MediaVault lấy frame_count khung cho từng video, một bài có thể có nhiều video.
        video_count = sum(len(s["video_asset_ids"]) for s in sources)
        frame_count = vault_thumbs.frames_per_video(len(targets), video_count, multiplier)
        run_id, run_dir = vault_thumbs.new_run_dir(book_id)
        payload = {
            "book_id": book_id, "run_id": run_id, "run_dir": str(run_dir),
            "sources": sources, "frame_count": frame_count,
            "patch_ids": [p.id for p in targets], "push_youtube": push_youtube,
            # Tạo lại cả tập đã có ảnh: không gán lại đúng ảnh cũ của chúng.
            "fresh": not only_missing,
        }
        uploaded = len(vault_thumbs.uploaded_patches(conn, payload["patch_ids"]))
        job_id = store.enqueue(conn, "thumb_from_vault", payload=payload, book_id=book_id,
                               dedupe_key=f"thumb_from_vault:book={book_id}", max_attempts=3)
    if job_id is None:
        raise HTTPException(409, "Sách này đang có một lượt tạo thumbnail chạy dở")
    return JSONResponse({
        "ok": True, "job_id": job_id, "targets": len(targets), "videos": len(sources),
        "frames_per_video": frame_count, "images": frame_count * video_count,
        "run_id": run_id, "uploaded_targets": uploaded,
        "multiplier": multiplier, "candidate_multiplier": multiplier,
    })


# ------------------------------------------------------------- sửa từng tập

@router.post("/books/{book_id}/patches/{patch_id}/vault-thumb")
async def vault_patch_action(request: Request, book_id: int, patch_id: int):
    """Body ``{action: "next" | "clear" | "set", image_id?, push_youtube?}``."""
    try:
        body = await request.json()
    except ValueError:
        body = {}
    action = str((body or {}).get("action") or "")
    if action not in {"next", "clear", "set"}:
        raise HTTPException(400, "action phải là next, clear hoặc set")
    push = (body or {}).get("push_youtube", False) is True

    with locked_conn(request) as conn:
        patch = repository.get_patch(conn, patch_id)
        if patch is None or patch.book_id != book_id:
            raise HTTPException(404, "patch not found")
        if patch.patch_index == 0:
            raise HTTPException(400, "Tập 1 luôn dùng thumbnail chính của sách")

    def work(conn) -> dict:
        book = repository.get_book(conn, book_id)
        current = repository.get_patch(conn, patch_id)
        touched = [patch_id]
        if action == "clear":
            vault_thumbs.clear(conn, current)
        elif action == "set":
            image_id = int((body or {}).get("image_id") or 0)
            try:
                result = vault_thumbs.set_image(conn, current, image_id)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            if result.get("moved_from"):
                touched.append(result["moved_from"])
        else:
            before = conn.execute("SELECT id FROM thumb_pool_image WHERE patch_id=?", (patch_id,)).fetchone()
            _, missing = vault_thumbs.assign(conn, book_id, [current],
                                             exclude_ids={before["id"]} if before else set())
            if missing:
                raise HTTPException(409, "Kho hết ảnh chưa dùng — chọn thêm video trong Vault")
        paths = {pid: vault_thumbs.render(conn, book, repository.get_patch(conn, pid)) for pid in touched}
        pushed = False
        if push and paths.get(patch_id):
            upload = vault_thumbs.uploaded_patches(conn, [patch_id]).get(patch_id)
            if upload:
                try:
                    vault_thumbs.push_youtube(conn, repository.get_patch(conn, patch_id), paths[patch_id], upload)
                    pushed = True
                except Exception as exc:  # noqa: BLE001
                    raise HTTPException(502, f"Đã đổi ảnh nhưng không đặt được thumbnail YouTube: {exc}") from exc
        return {"ok": True, "pushed": pushed, "touched": touched}

    return JSONResponse(await asyncio.to_thread(_off_lock, request, work))


@router.post("/books/{book_id}/vault-thumbs/push")
async def vault_push(request: Request, book_id: int):
    """Đẩy thumbnail Vault lên YouTube cho các tập đã đăng còn chưa cập nhật."""
    from app import youtube

    try:
        body = await request.json()
    except ValueError:
        body = {}
    wanted = {int(p) for p in (body or {}).get("patch_ids") or [] if str(p).isdigit()}
    if not youtube.is_configured():
        raise HTTPException(400, "YouTube chưa được cấu hình")

    def work(conn) -> dict:
        overview = _overview(conn, book_id)
        book = repository.get_book(conn, book_id)
        items = [p for p in overview["patches"] if p["needs_push"] and (not wanted or p["id"] in wanted)]
        uploads = vault_thumbs.uploaded_patches(conn, [p["id"] for p in items])
        pushed, failed = 0, []
        for item in items:
            patch = repository.get_patch(conn, item["id"])
            path = vault_thumbs.render(conn, book, patch)
            upload = uploads.get(item["id"])
            if not path or not upload:
                continue
            try:
                vault_thumbs.push_youtube(conn, patch, path, upload)
                pushed += 1
            except Exception as exc:  # noqa: BLE001 - một video lỗi không chặn cả lượt
                logger.warning("đặt thumbnail YouTube cho patch %s thất bại", patch.id, exc_info=True)
                failed.append({"patch_id": patch.id, "episode": patch.patch_index + 1, "error": str(exc)[:300]})
        return {"ok": True, "pushed": pushed, "failed": failed}

    return JSONResponse(await asyncio.to_thread(_off_lock, request, work))
