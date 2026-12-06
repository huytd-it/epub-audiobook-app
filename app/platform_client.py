"""Gọi novel-platform: API công khai của Reader và ``/internal`` của core-api.

Hợp đồng ``/internal``: ``novel-platform/contracts/internal.openapi.yaml``.
Audiobook dùng nó theo hai chiều:

- ĐỌC kho chương (``GET /internal/books/{uid}/chapters?with_content=true``) khi
  nhập/đồng bộ truyện từ platform.
- GHI link video YouTube theo mốc giây từng chương
  (``PUT /internal/videos/{provider}/{external_id}``) và playlist của sách
  (``PUT /internal/books/{uid}/playlist``) sau khi upload xong.

Request tới ``/internal`` phải xuất phát từ IP trong ``INTERNAL_ALLOWED_IPS``,
KHÔNG đi qua Cloudflare Tunnel và mang ``Authorization: Bearer <token>`` khớp
``INTERNAL_TOKENS``; không đạt hai điều kiện đầu thì server trả 404 trần.

Bảo mật: token KHÔNG bao giờ được đưa vào log hay thông báo lỗi.
"""
from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import urlencode

import requests

from app.config import settings

# Trần của endpoint liệt kê chương khi có nội dung.
LIST_PAGE_WITH_CONTENT = 200
LIST_PAGE_META = 5000

_RETRY_ATTEMPTS = 3
_RETRY_DELAY_SECONDS = 2.0
_RETRY_BACKOFF = 2.0
_RETRY_MAX_DELAY_SECONDS = 30.0
_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})

_BLOCKED_HINT = (
    "core-api trả 404 trần: request không được coi là nội bộ. Kiểm tra IP máy này có "
    "trong INTERNAL_ALLOWED_IPS, PLATFORM_URL trỏ thẳng vào core-api (không qua "
    "Cloudflare Tunnel), và luật ingress ^/internal của cloudflared không chắn đường này."
)


class PlatformError(RuntimeError):
    """Lỗi khi nói chuyện với core-api (đã ẩn token)."""


class PlatformNotConfigured(PlatformError):
    """Thiếu PLATFORM_URL/PLATFORM_TOKEN."""


def configured() -> bool:
    return bool(settings.platform_enabled and settings.platform_url and settings.platform_token)


def _base_url() -> str:
    return (settings.platform_url or "").rstrip("/")


def _headers(internal: bool) -> dict[str, str]:
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if internal:
        headers["Authorization"] = f"Bearer {settings.platform_token}"
    return headers


def _body(resp: requests.Response) -> Any:
    if not resp.content:
        return None
    try:
        return resp.json()
    except ValueError:
        return None


def _not_found_kind(resp: requests.Response) -> str:
    """``not_found`` khi server thật sự không thấy tài nguyên; ``blocked`` khi 404
    là lớp bảo vệ ``/internal`` (sai IP, qua tunnel, cloudflared chặn).

    core-api luôn trả ``{"error", "message"}`` cho lỗi của chính endpoint, còn
    các lớp chặn trả 404 trần.
    """
    data = _body(resp)
    if isinstance(data, dict) and data.get("error"):
        return str(data["error"])
    return "blocked"


def _describe_error(resp: requests.Response) -> str:
    data = _body(resp)
    if isinstance(data, dict):
        parts = [str(data[key]) for key in ("error", "message") if data.get(key)]
        if parts:
            return f"HTTP {resp.status_code}: {' — '.join(parts)}"
    return f"HTTP {resp.status_code}: {resp.text[:200]}"


def _retry_after_seconds(resp: requests.Response | None, attempt: int) -> float:
    raw = resp.headers.get("Retry-After", "") if resp is not None else ""
    try:
        if raw:
            return min(max(float(raw.strip()), 0.0), _RETRY_MAX_DELAY_SECONDS)
    except ValueError:
        pass
    return min(_RETRY_DELAY_SECONDS * (_RETRY_BACKOFF ** (attempt - 1)), _RETRY_MAX_DELAY_SECONDS)


def request(
    method: str,
    path: str,
    *,
    payload: Any = None,
    internal: bool = True,
    allow_missing: bool = False,
) -> Any:
    """Gọi platform, retry lỗi tạm thời, trả JSON đã parse.

    ``allow_missing=True``: trả ``None`` khi tài nguyên chưa tồn tại (404
    ``not_found``) thay vì raise. 404 của lớp bảo vệ vẫn raise kèm hướng dẫn.
    """
    if internal and not configured():
        raise PlatformNotConfigured(
            "Chưa cấu hình novel-platform: điền PLATFORM_URL và PLATFORM_TOKEN (xem .env.example)."
        )
    url = _base_url() + path
    last_error = ""
    for attempt in range(1, _RETRY_ATTEMPTS + 1):
        resp: requests.Response | None = None
        try:
            resp = requests.request(
                method,
                url,
                headers=_headers(internal),
                json=payload,
                timeout=settings.platform_timeout_seconds,
            )
        except requests.exceptions.Timeout:
            last_error = f"quá thời gian ({settings.platform_timeout_seconds:.0f}s)"
        except requests.exceptions.RequestException as exc:
            last_error = f"lỗi kết nối: {exc}"
        else:
            if resp.status_code < 400:
                return _body(resp)
            if resp.status_code == 404:
                if internal and _not_found_kind(resp) == "blocked":
                    raise PlatformError(f"{method} {path} bị chặn — {_BLOCKED_HINT}")
                if allow_missing:
                    return None
            if resp.status_code == 401:
                raise PlatformError(
                    f"{method} {path} thất bại — HTTP 401: token không khớp INTERNAL_TOKENS "
                    "của core-api (token phải dài >= 32 ký tự)."
                )
            last_error = _describe_error(resp)
            if resp.status_code not in _RETRYABLE_STATUS:
                raise PlatformError(f"{method} {path} thất bại — {last_error}")
        if attempt < _RETRY_ATTEMPTS:
            time.sleep(_retry_after_seconds(resp, attempt))
    raise PlatformError(f"{method} {path} thất bại sau {_RETRY_ATTEMPTS} lần — {last_error}")


# ---------------------------------------------------------------- đọc công khai


def list_public_books(*, limit: int = 500) -> list[dict]:
    """Catalog sách đã xuất bản của Reader (dùng để chọn truyện cần nhập)."""
    data = request("GET", f"/api/books?limit={int(limit)}", internal=False)
    return data if isinstance(data, list) else []


def get_public_book(slug: str) -> dict | None:
    """Metadata một sách theo slug; ``None`` khi chưa xuất bản/không tồn tại."""
    return request(
        "GET", f"/api/books/{requests.utils.quote(slug, safe='')}", internal=False, allow_missing=True
    )


# ------------------------------------------------------------------- /internal


def fetch_chapters(book_uid: str, *, with_content: bool = True) -> list[dict]:
    """Toàn bộ chương của sách trên platform, theo thứ tự ``index``.

    Mỗi chương: ``chapter_uid``, ``index``, ``title``, ``is_free``,
    ``content_hash``, ``revision_id``, ``updated_at`` và ``content`` khi
    ``with_content=True`` (khi đó danh sách được lấy 200 chương mỗi trang).
    """
    limit = LIST_PAGE_WITH_CONTENT if with_content else LIST_PAGE_META
    chapters: list[dict] = []
    from_index = 0
    while True:
        query = urlencode({"with_content": str(with_content).lower(), "from_index": from_index, "limit": limit})
        data = request(
            "GET",
            f"/internal/books/{book_uid}/chapters?{query}",
            allow_missing=True,
        )
        if data is None:
            return chapters
        chapters.extend(data.get("chapters") or [])
        next_from = data.get("next_from_index")
        if next_from is None:
            return chapters
        from_index = int(next_from)


def put_video(provider: str, external_id: str, payload: dict) -> dict:
    """Ghi video + mốc giây từng chương (upsert theo ``provider/external_id``)."""
    data = request("PUT", f"/internal/videos/{provider}/{external_id}", payload=payload)
    return data or {}


def put_playlist(book_uid: str, playlist_id: str | None) -> dict:
    """Gắn (hoặc gỡ, khi rỗng/None) playlist YouTube của sách."""
    data = request("PUT", f"/internal/books/{book_uid}/playlist", payload={"playlist_id": playlist_id or None})
    return data or {}