"""app.platform_push: đẩy link video + playlist của patch sang novel-platform."""
from __future__ import annotations

import json

import numpy as np
import pytest
import soundfile as sf

from app import db, platform_client, platform_push

RATE = 100  # Hz cho WAV ngắn trong test


def _seed(
    conn,
    tmp_path,
    *,
    platform_uid: str = "book-uid",
    snapshot: dict | None = None,
    intro_frames: int = 0,
    playlist_id: str | None = "PL1",
    chapter_uids: tuple[str, ...] = ("c0", "c1", "c2"),
):
    """Sách 3 chương (0..2), một patch đã TTS, một upload YouTube đã xong."""
    audio = tmp_path / "patch.wav"
    sf.write(audio, np.zeros(3000), RATE)
    timeline = {
        "version": 1,
        "sample_rate": RATE,
        "total_frames": 3000,
        "chapters": [
            {"chapter_index": 0, "title": "Chương 1", "start_frame": 0, "start_seconds": 0.0},
            {"chapter_index": 1, "title": "Chương 2", "start_frame": 1000, "start_seconds": 10.0},
            {"chapter_index": 2, "title": "Chương 3", "start_frame": 2000, "start_seconds": 20.0},
        ],
    }
    audio.with_suffix(".timeline.json").write_text(json.dumps(timeline), encoding="utf-8")

    render_config: dict = {}
    if intro_frames:
        intro = tmp_path / "intro.wav"
        sf.write(intro, np.zeros(intro_frames), RATE)
        render_config["intro_audio"] = str(intro)

    now = "2026-01-01T00:00:00+00:00"
    cur = conn.execute(
        """INSERT INTO book (title, original_filename, epub_path, patch_size, status,
                             platform_uid, platform_slug, created_at, updated_at)
           VALUES ('Sách', '', '', 3, 'ready', ?, 'sach', ?, ?)""",
        (platform_uid, now, now),
    )
    book_id = cur.lastrowid
    conn.executemany(
        """INSERT INTO chapter (book_id, chapter_index, title, text, char_count, platform_uid, platform_hash)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        [
            (book_id, i, f"Chương {i + 1}", "Nội dung.", 9, uid, f"sha256:old{i}")
            for i, uid in enumerate(chapter_uids)
        ],
    )
    cur = conn.execute(
        """INSERT INTO patch (book_id, patch_index, chapter_start, chapter_end, status,
                              audio_path, source_snapshot_json, created_at, updated_at)
           VALUES (?, 0, 0, 2, 'done', ?, ?, ?, ?)""",
        (book_id, str(audio), json.dumps(snapshot or {"0": "sha256:old0", "1": "sha256:old1", "2": "sha256:old2"}), now, now),
    )
    patch_id = cur.lastrowid
    cur = conn.execute(
        """INSERT INTO youtube_uploads (video_path, youtube_video_id, title, privacy_status,
                                        status, playlist_id, created_at)
           VALUES ('v.mp4', 'vid1', 'Tập 1', 'public', 'done', ?, ?)""",
        (playlist_id, now),
    )
    upload_id = cur.lastrowid
    conn.execute(
        """INSERT INTO patch_pipeline (patch_id, config_snapshot, media_snapshot, youtube_upload_id,
                                       stage, upload_status, thumbnail_status, playlist_status,
                                       created_at, updated_at)
           VALUES (?, ?, '{}', ?, 'published', 'done', 'done', 'done', ?, ?)""",
        (patch_id, json.dumps({"render_config": render_config}), upload_id, now, now),
    )
    conn.commit()
    return {"book_id": book_id, "patch_id": patch_id, "upload_id": upload_id, "audio": audio}


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(str(tmp_path / "app.db"))
    db.init_schema(connection)
    yield connection
    connection.close()


@pytest.fixture
def platform(monkeypatch):
    sent = {"videos": [], "playlists": []}
    monkeypatch.setattr(platform_client, "configured", lambda: True)
    monkeypatch.setattr(
        platform_client, "put_video",
        lambda provider, external_id, payload: sent["videos"].append((provider, external_id, payload)) or {},
    )
    monkeypatch.setattr(
        platform_client, "put_playlist",
        lambda uid, playlist_id: sent["playlists"].append((uid, playlist_id)) or {},
    )
    return sent


def test_day_moc_giay_tung_chuong_va_playlist(conn, tmp_path, platform):
    ids = _seed(conn, tmp_path)

    result = platform_push.push_upload(conn, ids["upload_id"])

    assert result["status"] == "done"
    provider, external_id, payload = platform["videos"][0]
    assert (provider, external_id) == ("youtube", "vid1")
    assert payload["book_uid"] == "book-uid"
    assert payload["episode"] == 1
    assert payload["privacy"] == "public"
    assert [(c["chapter_uid"], c["start_s"], c["end_s"]) for c in payload["chapters"]] == [
        ("c0", 0.0, 10.0), ("c1", 10.0, 20.0), ("c2", 20.0, None),
    ]
    # source_hash = hash lúc TTS, không phải hash hiện tại của chapter.
    assert [c["source_hash"] for c in payload["chapters"]] == ["sha256:old0", "sha256:old1", "sha256:old2"]
    assert platform["playlists"] == [("book-uid", "PL1")]
    row = conn.execute("SELECT platform_status, platform_pushed_at FROM youtube_uploads WHERE id=?", (ids["upload_id"],)).fetchone()
    assert row["platform_status"] == "done" and row["platform_pushed_at"]


def test_intro_duoc_cong_vao_moc_bat_dau(conn, tmp_path, platform):
    ids = _seed(conn, tmp_path, intro_frames=500)  # 5 giây intro
    platform_push.push_upload(conn, ids["upload_id"])
    starts = [c["start_s"] for c in platform["videos"][0][2]["chapters"]]
    assert starts == [5.0, 15.0, 25.0]


def test_chuong_chua_lien_ket_platform_bi_bo_qua(conn, tmp_path, platform):
    ids = _seed(conn, tmp_path, chapter_uids=("c0", "", "c2"))
    platform_push.push_upload(conn, ids["upload_id"])
    assert [c["chapter_uid"] for c in platform["videos"][0][2]["chapters"]] == ["c0", "c2"]


def test_sach_chua_noi_platform_thi_skip(conn, tmp_path, platform):
    ids = _seed(conn, tmp_path, platform_uid="")
    result = platform_push.push_upload(conn, ids["upload_id"])
    assert result["status"] == "skipped"
    assert platform["videos"] == []


def test_da_day_truoc_do_thi_khong_goi_lai(conn, tmp_path, platform):
    ids = _seed(conn, tmp_path)
    platform_push.push_upload(conn, ids["upload_id"])
    result = platform_push.push_upload(conn, ids["upload_id"])
    assert result["status"] == "done"
    assert len(platform["videos"]) == 1


def test_loi_platform_khong_lam_hong_upload_va_duoc_ghi_lai(conn, tmp_path, monkeypatch):
    ids = _seed(conn, tmp_path)
    monkeypatch.setattr(platform_client, "configured", lambda: True)

    def boom(*_a, **_k):
        raise platform_client.PlatformError("mạng hỏng")

    monkeypatch.setattr(platform_client, "put_video", boom)

    result = platform_push.push_upload(conn, ids["upload_id"])

    assert result["status"] == "failed"
    row = conn.execute("SELECT platform_status, platform_error FROM youtube_uploads WHERE id=?", (ids["upload_id"],)).fetchone()
    assert row["platform_status"] == "failed"
    assert "mạng hỏng" in row["platform_error"]


def test_khong_co_timeline_thi_bao_loi_chu_khong_day_mu(conn, tmp_path, platform):
    ids = _seed(conn, tmp_path)
    ids["audio"].with_suffix(".timeline.json").unlink()
    result = platform_push.push_upload(conn, ids["upload_id"])
    assert result["status"] == "failed"
    assert "timeline" in result["error"]
    assert platform["videos"] == []