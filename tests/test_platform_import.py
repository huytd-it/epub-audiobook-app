"""app.platform_import: nhập/đồng bộ truyện từ novel-platform."""
from __future__ import annotations

import hashlib
import json

import pytest

from app import db, platform_client, platform_import

META = {
    "title": "Truyện A",
    "author": "Tác Giả",
    "description": "Mô tả",
    "cover_url": "",
    "genre": ["Tiên hiệp"],
}


def _chapters(*texts: str) -> list[dict]:
    return [
        {
            "chapter_uid": f"uid-{i + 1}",
            "index": i + 1,  # /internal là 1-based
            "title": f"Chương {i + 1}",
            "content": text,
            "content_hash": "sha256:" + hashlib.sha256(text.encode()).hexdigest(),
        }
        for i, text in enumerate(texts)
    ]


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(str(tmp_path / "app.db"))
    db.init_schema(connection)
    yield connection
    connection.close()


@pytest.fixture
def platform(monkeypatch):
    state = {"meta": dict(META), "chapters": _chapters("Một.", "Hai.")}

    def get_book(slug):
        state["slug"] = slug
        return dict(state["meta"])

    def fetch(uid, *, with_content=True):
        state["uid"] = uid
        return [dict(c) for c in state["chapters"]]

    monkeypatch.setattr(platform_client, "get_public_book", get_book)
    monkeypatch.setattr(platform_client, "fetch_chapters", fetch)
    return state


def test_nhap_lan_dau_tao_sach_va_chuong_theo_uid(conn, platform):
    summary = platform_import.sync_book(conn, uid="book-uid", slug="truyen-a", patch_size=1, build_patches=True)

    assert summary["created"] is True
    book = conn.execute("SELECT * FROM book WHERE platform_uid='book-uid'").fetchone()
    assert book["platform_slug"] == "truyen-a"
    assert book["title"] == "Truyện A"
    chapters = conn.execute(
        "SELECT chapter_index, title, platform_uid, platform_hash FROM chapter WHERE book_id=? ORDER BY chapter_index",
        (book["id"],),
    ).fetchall()
    # index 1-based của platform -> chapter_index 0-based của audiobook.
    assert [c["chapter_index"] for c in chapters] == [0, 1]
    assert [c["platform_uid"] for c in chapters] == ["uid-1", "uid-2"]
    assert chapters[0]["platform_hash"].startswith("sha256:")
    patches = conn.execute("SELECT chapter_start, chapter_end FROM patch WHERE book_id=?", (book["id"],)).fetchall()
    assert [(p["chapter_start"], p["chapter_end"]) for p in patches] == [(0, 0), (1, 1)]


def test_dong_bo_lai_khong_doi_gi(conn, platform):
    platform_import.sync_book(conn, uid="book-uid", slug="truyen-a")
    summary = platform_import.sync_book(conn, uid="book-uid")
    assert summary["chapters"] == {"inserted": 0, "updated": 0, "unchanged": 2}
    assert summary["stale_patches"] == []


def test_chuong_doi_noi_dung_thi_cap_nhat_va_patch_cu_thanh_stale(conn, platform):
    platform_import.sync_book(conn, uid="book-uid", slug="truyen-a", patch_size=1, build_patches=True)
    book_id = conn.execute("SELECT id FROM book WHERE platform_uid='book-uid'").fetchone()["id"]
    patch_id = conn.execute(
        "SELECT id FROM patch WHERE book_id=? AND chapter_start=1", (book_id,)
    ).fetchone()["id"]
    # Patch chương 2 đã TTS với hash cũ của chương index 1.
    conn.execute(
        "UPDATE patch SET source_snapshot_json=? WHERE id=?",
        (json.dumps({"1": _chapters("Một.", "Hai.")[1]["content_hash"]}), patch_id),
    )
    conn.commit()

    platform["chapters"] = _chapters("Một.", "Hai đã sửa.")
    summary = platform_import.sync_book(conn, uid="book-uid")

    assert summary["chapters"]["updated"] == 1
    assert [s["patch_id"] for s in summary["stale_patches"]] == [patch_id]
    row = conn.execute("SELECT source_stale_at, source_stale_reason FROM patch WHERE id=?", (patch_id,)).fetchone()
    assert row["source_stale_at"] and row["source_stale_reason"].endswith(": 2")
    assert conn.execute("SELECT text FROM chapter WHERE book_id=? AND chapter_index=1", (book_id,)).fetchone()["text"] == "Hai đã sửa."


def test_patch_chua_tts_khong_bi_danh_dau_stale(conn, platform):
    platform_import.sync_book(conn, uid="book-uid", slug="truyen-a")
    platform["chapters"] = _chapters("Một đổi.", "Hai.")
    summary = platform_import.sync_book(conn, uid="book-uid")
    assert summary["stale_patches"] == []


def test_dry_run_khong_ghi_gi(conn, platform):
    summary = platform_import.sync_book(conn, uid="book-uid", slug="truyen-a", dry_run=True)
    assert summary["created"] is True
    assert conn.execute("SELECT COUNT(*) AS c FROM book").fetchone()["c"] == 0


def test_slug_la_bat_buoc_cho_lan_nhap_dau(conn, platform):
    with pytest.raises(ValueError, match="slug"):
        platform_import.sync_book(conn, uid="book-uid")


def test_sach_khong_con_chuong_tren_platform_bi_giu_nguyen(conn, platform):
    platform_import.sync_book(conn, uid="book-uid", slug="truyen-a")
    platform["chapters"] = _chapters("Một.")  # chương 2 biến mất khỏi platform
    platform_import.sync_book(conn, uid="book-uid")
    count = conn.execute("SELECT COUNT(*) AS c FROM chapter").fetchone()["c"]
    assert count == 2, "không bao giờ xoá chương/audio local khi platform bớt chương"


def test_status_tong_hop_uid_va_patch_stale(conn, platform):
    platform_import.sync_book(conn, uid="book-uid", slug="truyen-a")
    book_id = conn.execute("SELECT id FROM book WHERE platform_uid='book-uid'").fetchone()["id"]
    conn.execute("UPDATE patch SET source_stale_at='2026-01-01', source_stale_reason='x' WHERE book_id=?", (book_id,))
    conn.commit()
    status = platform_import.platform_status(conn, book_id)
    assert status["platform_uid"] == "book-uid"
    assert len(status["stale_patches"]) == conn.execute("SELECT COUNT(*) AS c FROM patch WHERE book_id=?", (book_id,)).fetchone()["c"]