"""Phục vụ file media có thể bị ghi đè tại cùng một URL (thumbnail, ảnh nền...).

FileResponse trần không gửi Cache-Control, nên trình duyệt tự đoán thời hạn và giữ
ảnh cũ sau khi file đã đổi. Ở đây trình duyệt luôn phải hỏi lại; file chưa đổi thì
nhận 304 rỗng, không phải tải lại vài MB cho mỗi thumbnail.
"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse, Response


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    tags = {tag.strip().removeprefix("W/") for tag in header.split(",")}
    return "*" in tags or etag.removeprefix("W/") in tags


def revalidated_file(request: Request, path: str | Path, media_type: str | None = None) -> Response:
    """File kèm ``no-cache`` + ETag; trả 304 khi bản trong trình duyệt còn đúng."""
    stat = os.stat(path)
    response = FileResponse(str(path), media_type=media_type, stat_result=stat,
                            headers={"Cache-Control": "no-cache"})
    etag = response.headers["etag"]
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers={
            "ETag": etag, "Cache-Control": "no-cache",
            "Last-Modified": response.headers["last-modified"]})
    return response
