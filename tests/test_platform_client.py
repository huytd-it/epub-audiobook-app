"""app.platform_client: giao thức với /internal của novel-platform."""
from __future__ import annotations

import json

import pytest

from app import platform_client
from app.config import settings


class _Resp:
    def __init__(self, status_code: int, payload=None, *, raw: bytes = b""):
        self.status_code = status_code
        self._payload = payload
        self.headers: dict[str, str] = {}
        self.content = raw if payload is None else json.dumps(payload).encode()
        self.text = self.content.decode()

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


@pytest.fixture
def cfg(monkeypatch):
    monkeypatch.setattr(settings, "platform_url", "http://platform.test")
    monkeypatch.setattr(settings, "platform_token", "t" * 40)
    monkeypatch.setattr(settings, "platform_enabled", True)


def _fake(monkeypatch, responses):
    calls = []

    def request(method, url, *, headers=None, json=None, timeout=None):
        calls.append({"method": method, "url": url, "headers": headers or {}, "json": json})
        out = responses.pop(0)
        return out if isinstance(out, _Resp) else _Resp(*out) if isinstance(out, tuple) else out

    monkeypatch.setattr(platform_client.requests, "request", request)
    return calls


def test_chua_cau_hinh_thi_bao_loi_ro_rang(monkeypatch):
    monkeypatch.setattr(settings, "platform_token", "")
    with pytest.raises(platform_client.PlatformNotConfigured):
        platform_client.put_playlist("uid", "PL1")


def test_token_di_theo_bearer_va_khong_co_trong_loi(cfg, monkeypatch):
    _fake(monkeypatch, [_Resp(401, {"error": "unauthorized", "message": "sai token"})])
    with pytest.raises(platform_client.PlatformError) as excinfo:
        platform_client.put_playlist("uid", "PL1")
    assert "401" in str(excinfo.value)
    assert "t" * 40 not in str(excinfo.value)


def test_404_tran_la_bi_chan_kem_huong_dan(cfg, monkeypatch):
    """Lớp bảo vệ /internal trả 404 không body JSON — không được nhầm là 'không tồn tại'."""
    _fake(monkeypatch, [_Resp(404, raw=b"not found")])
    with pytest.raises(platform_client.PlatformError) as excinfo:
        platform_client.fetch_chapters("book-uid")
    assert "INTERNAL_ALLOWED_IPS" in str(excinfo.value)


def test_404_json_not_found_va_allow_missing_tra_none(cfg, monkeypatch):
    _fake(monkeypatch, [_Resp(404, {"error": "not_found", "message": "không có sách"})])
    assert platform_client.fetch_chapters("book-uid") == []


def test_fetch_chapters_di_het_trang(cfg, monkeypatch):
    page1 = {"chapters": [{"chapter_uid": "a", "index": 1}], "next_from_index": 2}
    page2 = {"chapters": [{"chapter_uid": "b", "index": 2}], "next_from_index": None}
    calls = _fake(monkeypatch, [(200, page1), (200, page2)])

    chapters = platform_client.fetch_chapters("book-uid")

    assert [c["chapter_uid"] for c in chapters] == ["a", "b"]
    assert "from_index=0" in calls[0]["url"] and "with_content=true" in calls[0]["url"]
    assert "from_index=2" in calls[1]["url"]
    assert calls[0]["headers"]["Authorization"] == "Bearer " + "t" * 40


def test_put_video_gui_dung_duong_dan_va_payload(cfg, monkeypatch):
    calls = _fake(monkeypatch, [(200, {"video_id": "v-uuid", "replaced": []})])
    payload = {"book_uid": "b", "chapters": []}

    result = platform_client.put_video("youtube", "abc123", payload)

    assert result["video_id"] == "v-uuid"
    assert calls[0]["method"] == "PUT"
    assert calls[0]["url"].endswith("/internal/videos/youtube/abc123")
    assert calls[0]["json"] == payload


def test_public_api_khong_gui_token(cfg, monkeypatch):
    calls = _fake(monkeypatch, [(200, [{"slug": "a"}])])
    assert platform_client.list_public_books() == [{"slug": "a"}]
    assert "Authorization" not in calls[0]["headers"]
    assert calls[0]["url"].endswith("/api/books?limit=500")