"""Client cho MediaVault (D:\\Tools\\mediavault) chạy cùng máy.

MediaVault chỉ nhận kết nối loopback, nên trình duyệt không gọi thẳng mà đi qua
backend này. Mọi lỗi được gói thành ``MediaVaultError`` với câu báo tiếng Việt
lấy từ envelope ``{"ok": false, "error": {"message": ...}}`` của MediaVault.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from app.config import settings

TERMINAL = {"done", "failed", "cancelled"}


class MediaVaultError(Exception):
    """MediaVault không chạy, trả lỗi, hoặc trả dữ liệu lạ."""


def base_url() -> str:
    return (settings.mediavault_url or "http://127.0.0.1:8771").rstrip("/")


def _message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"MediaVault trả HTTP {response.status_code}"
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict) and error.get("message"):
        return str(error["message"])
    if isinstance(error, str) and error:
        return error
    return f"MediaVault trả HTTP {response.status_code}"


def _request(method: str, path: str, *, timeout: float = 15.0, **kwargs) -> Any:
    try:
        response = httpx.request(method, base_url() + path, timeout=timeout, **kwargs)
    except httpx.HTTPError as exc:
        raise MediaVaultError(
            f"Không kết nối được MediaVault ở {base_url()} — hãy chạy `mvault serve` ({exc.__class__.__name__})"
        ) from exc
    if response.status_code >= 400:
        raise MediaVaultError(_message(response))
    try:
        body = response.json()
    except ValueError as exc:
        raise MediaVaultError("MediaVault trả dữ liệu không phải JSON") from exc
    if isinstance(body, dict) and body.get("ok") is False:
        raise MediaVaultError(_message(response))
    return body.get("data") if isinstance(body, dict) and "data" in body else body


def health() -> dict:
    return _request("GET", "/api/health", timeout=4.0)


def list_videos(*, q: str = "", author: str = "", keyword: str = "",
                offset: int = 0, limit: int = 48) -> dict:
    """Một trang bài có video đã tải (mỗi thẻ là một bài, kèm siblings)."""
    params: dict[str, Any] = {"kind": "video", "offset": max(0, offset), "limit": max(1, min(limit, 200))}
    if q.strip():
        params["q"] = q.strip()
    if author.strip():
        params["author"] = author.strip()
    if keyword.strip():
        params["keyword"] = keyword.strip()
    return _request("GET", "/api/assets", params=params)


def keywords() -> list[dict]:
    return _request("GET", "/api/keywords") or []


def list_all_videos(*, q: str = "") -> list[dict]:
    """Mọi bài có video khớp ``q``, mới tải trước (gộp các trang của MediaVault)."""
    cards: list[dict] = []
    while True:
        page = list_videos(q=q, offset=len(cards), limit=200)
        items = page.get("items") or []
        cards.extend(items)
        if not items or len(cards) >= int(page.get("total") or 0):
            return cards


def video_info(asset_id: int) -> dict:
    """{duration, fps, width, height} của một video."""
    return _request("GET", f"/api/assets/{int(asset_id)}/video-info", timeout=30.0)


# (asset_id, dung lượng) -> video_info; tải lại bản khác thì dung lượng đổi nên đọc lại.
_info_cache: dict[tuple[int, int], dict] = {}


def video_infos(assets: list[tuple[int, int]], *, probe: bool) -> dict[int, dict]:
    """{asset_id: video_info} cho các cặp (asset_id, dung lượng).

    ``probe=False`` chỉ trả những video đã đọc trước đó. Video không đọc được thì
    vắng mặt trong kết quả và được thử lại ở lần sau."""
    missing = [key for key in assets if key not in _info_cache]
    if probe and missing:
        def read(key: tuple[int, int]) -> None:
            try:
                _info_cache[key] = video_info(key[0])
            except MediaVaultError:
                pass

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(read, missing))
    return {key[0]: _info_cache[key] for key in assets if key in _info_cache}


def fetch_image(path: str, params: dict | None = None) -> tuple[bytes, str]:
    """Ảnh poster/khung hình (bytes, content-type) để proxy cho trình duyệt."""
    try:
        response = httpx.get(base_url() + path, params=params, timeout=40.0)
    except httpx.HTTPError as exc:
        raise MediaVaultError(f"Không kết nối được MediaVault ở {base_url()}") from exc
    if response.status_code >= 400:
        raise MediaVaultError(_message(response))
    return response.content, response.headers.get("content-type", "image/jpeg")


def start_frames(post_ids: list[int], output_dir: str, frame_count: int, *,
                 frame_times: dict[str, list[float]] | None = None,
                 remove_text: bool = True) -> dict:
    """Xếp job "Ảnh từ video" của MediaVault: ảnh 16:9 (cạnh ngắn 1080), xoá chữ,
    đặt tên ``{id}_01.jpg`` vào ``output_dir``."""
    options = {
        "output_dir": output_dir,
        "name_template": "{id}",
        "on_conflict": "overwrite",
        "mode": "frames",
        "frame_count": max(1, int(frame_count)),
        "frame_format": "jpg",
        "crop": "16:9",
        "max_side": 1080,
        "subtitles": "remove" if remove_text else "keep",
        "strip_metadata": True,
        "frame_times": frame_times or {},
    }
    return _request("POST", "/api/process", json={"post_ids": post_ids, "options": options}, timeout=30.0)


def get_job(job_id: str) -> dict:
    return _request("GET", f"/api/jobs/{job_id}")


def job_logs(job_id: str, after: int = 0) -> list[dict]:
    return _request("GET", f"/api/jobs/{job_id}/logs", params={"after": after}) or []


def cancel_job(job_id: str) -> None:
    try:
        _request("POST", f"/api/jobs/{job_id}/cancel")
    except MediaVaultError:
        pass
