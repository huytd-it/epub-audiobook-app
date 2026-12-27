"""CRUD mẫu lớp chữ thumbnail (trang /overlay-templates và tab Thumbnail của sách)."""
from __future__ import annotations

from io import BytesIO

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from app import image_overlay, overlay_templates
from app.deps import locked_conn

router = APIRouter(prefix="/api/overlay-templates", tags=["overlay-templates"])


class TemplateBody(BaseModel):
    name: str
    tone: str = ""
    layers: list[dict]
    # None = bìa podcast tự suy từ các lớp thumbnail.
    podcast_layers: list[dict] | None = None


class PreviewBody(BaseModel):
    layers: list[dict]
    podcast_layers: list[dict] | None = None
    square: bool = False
    background_path: str = ""
    book_title: str = ""


class LayersBody(BaseModel):
    layers: list[dict]


def _save(request: Request, body: TemplateBody, template_id: int | None = None) -> dict:
    try:
        with locked_conn(request) as conn:
            return overlay_templates.save_template(conn, template_id=template_id, **body.model_dump())
    except overlay_templates.TemplateError as exc:
        raise HTTPException(400, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, "Không tìm thấy mẫu") from exc


def _podcast_layers(layers: list[dict]) -> list[dict]:
    normalized = overlay_templates.normalize_layers(layers)
    return overlay_templates.podcast_layers_from(normalized) if normalized else []


@router.get("")
def list_templates(request: Request):
    with locked_conn(request) as conn:
        return {
            "templates": overlay_templates.list_templates(conn),
            "missing_builtin": overlay_templates.missing_builtin(conn),
            "placeholders": image_overlay.OVERLAY_PLACEHOLDERS,
        }


@router.post("")
def create_template(request: Request, body: TemplateBody):
    return _save(request, body)


@router.post("/restore")
def restore_builtin(request: Request):
    """Thêm lại các mẫu gốc đã xóa."""
    with locked_conn(request) as conn:
        return {"restored": overlay_templates.restore_builtin(conn)}


@router.post("/podcast-layers")
def podcast_layers(body: LayersBody):
    """Lớp bìa podcast suy từ các lớp thumbnail, làm điểm bắt đầu khi tách riêng."""
    return {"layers": _podcast_layers(body.layers)}


@router.post("/preview")
def preview(body: PreviewBody):
    """PNG xem trước. Nền lạ hoặc bỏ trống thì dùng ảnh nền mặc định."""
    from app.routes.video import _safe_background_path

    if not body.square:
        layers = overlay_templates.normalize_layers(body.layers)
    elif body.podcast_layers is None:
        layers = _podcast_layers(body.layers)
    else:
        layers = overlay_templates.normalize_layers(body.podcast_layers)
    try:
        image, _ = overlay_templates.render_sample(
            layers, square=body.square, background=_safe_background_path(body.background_path),
            book_title=body.book_title.strip()[:300] or overlay_templates.SAMPLE_TITLE)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, f"Không vẽ được bản xem trước: {exc}") from exc
    out = BytesIO()
    image.save(out, "PNG", compress_level=1)
    return Response(out.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})


@router.put("/{template_id}")
def update_template(request: Request, template_id: int, body: TemplateBody):
    return _save(request, body, template_id)


@router.delete("/{template_id}")
def delete_template(request: Request, template_id: int):
    with locked_conn(request) as conn:
        if not overlay_templates.delete_template(conn, template_id):
            raise HTTPException(404, "Không tìm thấy mẫu")
    return {"ok": True}


@router.post("/{template_id}/reset")
def reset_template(request: Request, template_id: int):
    """Đưa mẫu gốc đã sửa về ban đầu."""
    try:
        with locked_conn(request) as conn:
            return overlay_templates.reset_template(conn, template_id)
    except overlay_templates.TemplateError as exc:
        raise HTTPException(400, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, "Không tìm thấy mẫu") from exc