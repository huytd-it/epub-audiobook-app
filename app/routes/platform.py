"""Nối audiobook với novel-platform: nhập/đồng bộ truyện và đẩy link video.

- Nhập truyện: chọn sách trong catalog công khai của web đọc, kéo toàn bộ chương
  đã dịch qua `/internal` vào thư viện audiobook.
- Đồng bộ lại: so `content_hash` từng chương; chương đổi nội dung thì patch chứa
  nó được đánh dấu "cần TTS lại" (không tự render).
- Đẩy video: đẩy lại link YouTube + playlist của một upload lên web đọc khi
  lần đẩy tự động lúc upload bị lỗi mạng.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app import platform_client, platform_import, platform_push, repository
from app.deps import locked_conn

router = APIRouter()


class ImportRequest(BaseModel):
    uid: str
    slug: str = ""
    patch_size: int = 10
    build_patches: bool = False
    dry_run: bool = False


@router.get("/api/platform/books")
def api_platform_books(request: Request):
    """Catalog công khai của web đọc + sách local đã nối (uid, patch stale)."""
    try:
        books = platform_client.list_public_books()
    except platform_client.PlatformError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    with locked_conn(request) as conn:
        linked = [
            dict(row)
            for row in conn.execute(
                """SELECT b.id, b.title, b.platform_uid, b.platform_slug,
                          (SELECT COUNT(*) FROM patch p
                            WHERE p.book_id = b.id AND p.source_stale_at IS NOT NULL) AS stale_patches
                     FROM book b WHERE b.platform_uid <> '' ORDER BY b.title"""
            )
        ]
    imported = {row["platform_uid"] for row in linked}
    return {
        "configured": platform_client.configured(),
        "books": [{**book, "imported_book_id": next(
            (row["id"] for row in linked if row["platform_uid"] == book.get("id")), None
        )} for book in books],
        "linked": linked,
    }


@router.post("/api/platform/import")
def api_platform_import(request: Request, payload: ImportRequest):
    """Nhập hoặc đồng bộ một truyện từ web đọc (theo uid)."""
    with locked_conn(request) as conn:
        try:
            return platform_import.sync_book(
                conn,
                uid=payload.uid,
                slug=payload.slug,
                patch_size=payload.patch_size,
                build_patches=payload.build_patches,
                dry_run=payload.dry_run,
            )
        except platform_client.PlatformError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/platform/books/{book_id}/sync")
def api_platform_sync(request: Request, book_id: int):
    """Đồng bộ lại sách đã nối theo platform_uid đã lưu."""
    with locked_conn(request) as conn:
        book = repository.get_book(conn, book_id)
        if book is None:
            raise HTTPException(status_code=404, detail="Không tìm thấy sách")
        if not book.platform_uid:
            raise HTTPException(status_code=400, detail="Sách chưa nối với novel-platform")
        try:
            return platform_import.sync_book(
                conn, uid=book.platform_uid, slug=book.platform_slug
            )
        except platform_client.PlatformError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/platform/books/{book_id}/status")
def api_platform_status(request: Request, book_id: int):
    with locked_conn(request) as conn:
        try:
            return platform_import.platform_status(conn, book_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/platform/uploads/{upload_id}/push")
def api_platform_push_upload(request: Request, upload_id: int):
    """Đẩy lại link video + playlist của một upload lên web đọc."""
    with locked_conn(request) as conn:
        result = platform_push.push_upload(conn, upload_id, force=True)
    if result["status"] == "failed":
        raise HTTPException(status_code=502, detail=result.get("error") or "đẩy thất bại")
    return result