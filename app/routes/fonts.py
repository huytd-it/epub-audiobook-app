"""Font dùng cho phụ đề, text overlay và xem trước trong giao diện."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app import font_catalog, image_overlay

router = APIRouter(tags=["fonts"])

# Font Windows có sẵn, đủ dấu tiếng Việt - libass tìm qua DirectWrite.
SYSTEM_SUBTITLE_FAMILIES = [
    "Segoe UI", "Segoe UI Semibold", "Segoe UI Black", "Arial", "Arial Black", "Tahoma",
    "Verdana", "Calibri", "Cambria", "Georgia", "Times New Roman", "Trebuchet MS",
    "Bahnschrift", "Candara", "Corbel", "Constantia",
]


@router.get("/api/fonts")
def list_fonts():
    """``fonts``: file font (overlay chọn theo path); ``bundled``: font dự án kèm
    URL để giao diện nạp @font-face; ``subtitle_families``: tên cho phụ đề."""
    bundled = font_catalog.bundled_fonts()
    return {
        "fonts": image_overlay.list_overlay_fonts(),
        "bundled": bundled,
        "subtitle_families": list(dict.fromkeys(
            SYSTEM_SUBTITLE_FAMILIES + font_catalog.bundled_families())),
    }


@router.get("/fonts/{filename}", include_in_schema=False)
def font_file(filename: str):
    path = font_catalog.bundled_font_file(filename)
    if path is None:
        raise HTTPException(404, "font not found")
    return FileResponse(path, headers={"Cache-Control": "public, max-age=604800"})