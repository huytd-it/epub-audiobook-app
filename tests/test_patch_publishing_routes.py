import json
import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.config import settings
from app.patch_publishing import enqueue_patch_publish, retry_patch_publish, seed_patch_video
from app.routes import books, patches
from app.youtube_metadata import DEFAULT_BOOK_YOUTUBE_CONFIG, validate_book_youtube_config
from app import patch_publishing, youtube, youtube_patch_remap
from app import upload_worker


def _client(tmp_path):
    conn = db.connect(str(tmp_path / "routes.db"))
    db.init_schema(conn)
    app.state.conn = conn
    app.state.db_lock = threading.Lock()
    app.state.worker = None
    app.state.job_queue = object()
    return conn, TestClient(app)


def _seed(conn, *, auto_upload=False, audio_path="/tmp/audio.wav"):
    now = "2026-01-01T00:00:00"
    conn.execute("INSERT INTO book (title, original_filename, epub_path, created_at, updated_at, automation_config) VALUES (?, ?, ?, ?, ?, ?)", ("Book", "book.epub", "/tmp/book.epub", now, now, json.dumps({"youtube": {"auto_upload": auto_upload}})))
    book_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute("INSERT INTO patch (book_id, patch_index, chapter_start, chapter_end, status, audio_path, created_at, updated_at) VALUES (?, ?, ?, ?, 'done', ?, ?, ?)", (book_id, 0, 1, 1, audio_path, now, now))
    patch_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    return book_id, patch_id


def test_default_youtube_config_has_disabled_boolean_auto_upload():
    assert DEFAULT_BOOK_YOUTUBE_CONFIG["auto_upload"] is False
    assert validate_book_youtube_config({})["auto_upload"] is False


def test_auto_upload_must_be_boolean():
    with pytest.raises(ValueError, match="auto_upload"):
        validate_book_youtube_config({"auto_upload": "true"})


def test_seeded_video_is_resumed_not_only_enqueued(monkeypatch):
    calls = []
    monkeypatch.setattr(patch_publishing, "run_patch_publish_stage", lambda conn, patch_id: calls.append(patch_id) or {"stage": "upload"})
    monkeypatch.setattr(patch_publishing, "_row", lambda conn, patch_id: {"patch_id": patch_id})
    result = patch_publishing.retry_patch_publish(object(), 7)
    assert result == {"stage": "upload"}
    assert calls == [7]


def test_manual_audio_upload_auto_enqueues_only_when_enabled(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(patch_publishing, "ensure_patch_overlay", lambda *args, **kwargs: "/tmp/thumb.png")
    conn, client = _client(tmp_path)
    book_id, patch_id = _seed(conn, auto_upload=True)
    response = client.post(f"/books/{book_id}/patches/{patch_id}/upload-audio", files={"audio": ("a.wav", b"RIFF", "audio/wav")})
    assert response.status_code == 200
    assert conn.execute("SELECT stage FROM patch_pipeline WHERE patch_id=?", (patch_id,)).fetchone()[0] == "thumbnail"
    conn.close()

    conn, client = _client(tmp_path)
    book_id, patch_id = _seed(conn, auto_upload=False)
    client.post(f"/books/{book_id}/patches/{patch_id}/upload-audio", files={"audio": ("a.wav", b"RIFF", "audio/wav")})
    assert conn.execute("SELECT COUNT(*) FROM patch_pipeline WHERE patch_id=?", (patch_id,)).fetchone()[0] == 0


@pytest.mark.parametrize("configured, credentials, status", [(False, True, 400), (True, False, 400)])
def test_settings_rejects_disconnected_auto_upload(tmp_path, monkeypatch, configured, credentials, status):
    conn, client = _client(tmp_path)
    book_id, _ = _seed(conn)
    monkeypatch.setattr(books.youtube, "is_configured", lambda: configured)
    monkeypatch.setattr(books.youtube, "get_creds_from_db", lambda conn: {"id": 1} if credentials else None)
    response = client.post(f"/books/{book_id}/youtube-settings", json={"auto_upload": True, "playlist": {"mode": "create", "title_template": "{book_title}"}})
    assert response.status_code == status


def test_settings_rejects_inaccessible_existing_playlist(tmp_path, monkeypatch):
    conn, client = _client(tmp_path)
    book_id, _ = _seed(conn)
    monkeypatch.setattr(books.youtube, "is_configured", lambda: True)
    monkeypatch.setattr(books.youtube, "get_creds_from_db", lambda conn: {"id": 1})
    monkeypatch.setattr(books.youtube, "list_playlists", lambda conn: [{"id": "other"}])
    response = client.post(f"/books/{book_id}/youtube-settings", json={"auto_upload": True, "playlist": {"mode": "existing", "playlist_id": "missing"}})
    assert response.status_code == 400


def test_settings_rejects_auto_create_playlist(tmp_path, monkeypatch):
    conn, client = _client(tmp_path)
    book_id, _ = _seed(conn)
    monkeypatch.setattr(books.youtube, "is_configured", lambda: True)
    monkeypatch.setattr(books.youtube, "get_creds_from_db", lambda conn: {"id": 1})
    calls = []
    monkeypatch.setattr(books.youtube, "list_playlists", lambda conn: calls.append(True) or [])
    response = client.post(f"/books/{book_id}/youtube-settings", json={"auto_upload": True, "playlist": {"mode": "create", "title_template": "{book_title}"}})
    assert response.status_code == 400
    assert "no longer supported" in response.json()["detail"]
    assert calls == []




def test_metadata_get_returns_effective_metadata_and_override(tmp_path):
    conn, client = _client(tmp_path)
    book_id, patch_id = _seed(conn)
    conn.execute("UPDATE patch SET youtube_override=? WHERE id=?", (json.dumps({"title": "Custom"}), patch_id)); conn.commit()
    response = client.get(f"/books/{book_id}/patches/{patch_id}/youtube-metadata")
    assert response.status_code == 200
    assert response.json()["metadata"]["title"] == "Custom"
    assert response.json()["override"] == {"title": "Custom"}


def test_publish_saves_override_before_enqueue(tmp_path, monkeypatch):
    conn, client = _client(tmp_path)
    book_id, patch_id = _seed(conn)
    monkeypatch.setattr(patches.youtube, "is_configured", lambda: True)
    monkeypatch.setattr(patches.youtube, "get_creds_from_db", lambda conn: {"id": 1})
    upload_worker.upload_worker = type("Worker", (), {"get_status": lambda self: {"running": True}})()
    seen = []
    # The pipeline resolves metadata from the patch row, so the override has to be
    # persisted before the stage runs - spy on the stage, not on the reset helper.
    monkeypatch.setattr(patches, "run_patch_publish_stage", lambda c, p, **kw: seen.append(c.execute("SELECT youtube_override FROM patch WHERE id=?", (p,)).fetchone()[0]) or {"patch_id": p})
    response = client.post(f"/books/{book_id}/patches/{patch_id}/publish", json={"title": "Saved first"})
    assert response.status_code == 200
    assert json.loads(seen[0])["title"] == "Saved first"


def test_publish_creates_the_upload_it_enqueues(tmp_path, monkeypatch):
    """enqueue_patch_publish never returns a youtube_upload_id - it nulls the column.

    So the publish route has to advance the pipeline before it can enqueue anything,
    otherwise 'Save & Upload' leaves a stage='upload' row that nothing ever picks up.
    """
    conn, client = _client(tmp_path)
    book_id, patch_id = _seed(conn)
    video_path = tmp_path / "v.mp4"; video_path.write_bytes(b"video")
    thumb_path = tmp_path / "thumb.png"; thumb_path.write_bytes(b"thumb")
    video_id = conn.execute("INSERT INTO videos (filename, original_name, file_path, file_size_bytes, created_at, updated_at) VALUES ('v.mp4', 'v.mp4', '/tmp/v.mp4', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)").lastrowid
    conn.commit()
    monkeypatch.setattr(patch_publishing, "ensure_patch_overlay", lambda *args, **kwargs: str(thumb_path))
    seed_patch_video(conn, patch_id, video_id, str(video_path))
    monkeypatch.setattr(patches.youtube, "is_configured", lambda: True)
    monkeypatch.setattr(patches.youtube, "get_creds_from_db", lambda conn: {"id": 1})

    response = client.post(f"/books/{book_id}/patches/{patch_id}/publish", json={})

    assert response.status_code == 200
    upload_id = conn.execute(
        "SELECT youtube_upload_id FROM patch_pipeline WHERE patch_id=?", (patch_id,)).fetchone()[0]
    assert upload_id is not None, "publish did not create a youtube_uploads row"
    job = conn.execute("SELECT payload_json FROM job WHERE job_type='youtube_upload'").fetchone()
    assert job is not None, "publish created an upload but never queued the job for it"
    assert json.loads(job["payload_json"])["upload_id"] == upload_id


def test_publish_force_new_alone_preserves_saved_override(tmp_path, monkeypatch):
    conn, client = _client(tmp_path)
    book_id, patch_id = _seed(conn)
    monkeypatch.setattr(patches.youtube, "is_configured", lambda: True)
    monkeypatch.setattr(patches.youtube, "get_creds_from_db", lambda conn: {"id": 1})
    upload_worker.upload_worker = type("Worker", (), {"get_status": lambda self: {"running": True}})()
    conn.execute("UPDATE patch SET youtube_override=? WHERE id=?", (json.dumps({"title": "Keep me"}), patch_id)); conn.commit()
    monkeypatch.setattr(patches, "run_patch_publish_stage", lambda c, p, **kw: {"patch_id": p})
    response = client.post(f"/books/{book_id}/patches/{patch_id}/publish", json={"force_new": True})
    assert response.status_code == 200
    assert json.loads(conn.execute("SELECT youtube_override FROM patch WHERE id=?", (patch_id,)).fetchone()[0]) == {"title": "Keep me"}


def test_seed_video_retry_creates_one_upload_and_force_new_preserves_video(tmp_path, monkeypatch):
    conn, _ = _client(tmp_path)
    book_id, patch_id = _seed(conn)
    video_path = tmp_path / "v.mp4"; video_path.write_bytes(b"video")
    thumb_path = tmp_path / "thumb.png"; thumb_path.write_bytes(b"thumb")
    video_id = conn.execute("INSERT INTO videos (filename, original_name, file_path, file_size_bytes, created_at, updated_at) VALUES ('v.mp4', 'v.mp4', '/tmp/v.mp4', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)").lastrowid
    conn.commit()
    monkeypatch.setattr(patch_publishing, "ensure_patch_overlay", lambda *args, **kwargs: str(thumb_path))
    seed_patch_video(conn, patch_id, video_id, str(video_path))
    retry_patch_publish(conn, patch_id)
    assert conn.execute("SELECT COUNT(*) FROM youtube_uploads").fetchone()[0] == 1
    upload_id = conn.execute("SELECT youtube_upload_id FROM patch_pipeline WHERE patch_id=?", (patch_id,)).fetchone()[0]
    assert upload_id is not None
    conn.execute("UPDATE patch_pipeline SET video_status='done', video_id=?, video_path=?, thumbnail_status='done', thumbnail_path=? WHERE patch_id=?", (video_id, str(video_path), str(thumb_path), patch_id)); conn.commit()
    response = _client(tmp_path)[1].post(f"/books/{book_id}/patches/{patch_id}/publish/retry?force_new=true")
    assert response.status_code == 200
    row = conn.execute("SELECT video_id, video_path, stage, youtube_upload_id FROM patch_pipeline WHERE patch_id=?", (patch_id,)).fetchone()
    # force_new keeps the rendered video but must re-upload it as a *new* YouTube video,
    # so the row points at a second upload rather than being left with none at all.
    assert tuple(row)[:3] == (video_id, str(video_path), "upload")
    assert row["youtube_upload_id"] not in (None, upload_id)
    assert conn.execute("SELECT COUNT(*) FROM youtube_uploads").fetchone()[0] == 2


# --- Bulk YouTube description push (BookDetail) --------------------------------


def _publish(conn, patch_id, video_id="yt1"):
    now = "2026-01-01T00:00:00"
    cur = conn.execute(
        "INSERT INTO youtube_uploads (video_path, youtube_video_id, title, description, status, created_at) "
        "VALUES ('/tmp/v.mp4', ?, 'T', '00:00 Cu', 'done', ?)", (video_id, now))
    conn.execute(
        "INSERT INTO patch_pipeline (patch_id, stage, config_snapshot, media_snapshot, youtube_upload_id, created_at, updated_at) "
        "VALUES (?, 'published', '{}', '{}', ?, ?, ?)", (patch_id, cur.lastrowid, now, now))
    conn.commit()
    return cur.lastrowid


def _with_chapters(conn, book_id):
    for index, title in ((1, "Chương 1: Mưa"), (2, "Chương 2: Nắng")):
        conn.execute("INSERT INTO chapter (book_id, chapter_index, title, text, char_count) VALUES (?, ?, ?, '', 0)",
                     (book_id, index, title))
    conn.execute("UPDATE patch SET chapter_start=1, chapter_end=2 WHERE book_id=?", (book_id,))
    conn.execute("UPDATE book SET automation_config=? WHERE id=?", (json.dumps({"youtube": {
        "description": "Mo ta sach",
        "description_extra": {"enabled": False, "contact_email": "fixture@example.com"},
    }, "production_modes": {"youtube": "custom"}}), book_id))
    conn.commit()


def test_push_description_updates_published_videos_with_chapter_names(tmp_path, monkeypatch):
    conn, client = _client(tmp_path)
    book_id, patch_id = _seed(conn)
    _with_chapters(conn, book_id)
    upload_id = _publish(conn, patch_id)
    calls = []
    monkeypatch.setattr(youtube, "is_configured", lambda: True)
    monkeypatch.setattr(youtube, "update_video_description",
                        lambda conn, video_id, description: calls.append((video_id, description)) or {})

    response = client.post(f"/books/{book_id}/patches/youtube-description",
                           json={"patch_ids": [patch_id], "chapters_enabled": True})

    assert response.status_code == 200
    assert response.json()["updated"] == 1
    assert len(calls) == 1 and calls[0][0] == "yt1"
    assert "📖 Nội dung:\nChương 1: Mưa\nChương 2: Nắng" in calls[0][1]
    stored = conn.execute("SELECT description FROM youtube_uploads WHERE id=?", (upload_id,)).fetchone()[0]
    assert stored == calls[0][1]


def test_push_description_can_hide_chapters_and_dry_run_skips_youtube(tmp_path, monkeypatch):
    conn, client = _client(tmp_path)
    book_id, patch_id = _seed(conn)
    _with_chapters(conn, book_id)
    _publish(conn, patch_id)
    monkeypatch.setattr(youtube, "update_video_description",
                        lambda *a: pytest.fail("dry_run must not call YouTube"))

    body = client.post(f"/books/{book_id}/patches/youtube-description",
                       json={"patch_ids": [patch_id], "chapters_enabled": False, "dry_run": True}).json()

    assert body["preview"] == 1
    assert "Nội dung" not in body["items"][0]["description"]
    assert "Chương 1: Mưa" not in body["items"][0]["description"]


def test_push_description_skips_unpublished_patches(tmp_path, monkeypatch):
    conn, client = _client(tmp_path)
    book_id, patch_id = _seed(conn)
    monkeypatch.setattr(youtube, "update_video_description", lambda *a: pytest.fail("nothing to push"))

    body = client.post(f"/books/{book_id}/patches/youtube-description", json={"patch_ids": [patch_id]}).json()

    assert body["skipped"] == 1 and body["updated"] == 0


# --- YouTube -> patch URL remap (BookDetail) -----------------------------------


def _set_book_title(conn, book_id, title):
    conn.execute("UPDATE book SET title=? WHERE id=?", (title, book_id))
    conn.commit()


def _add_patch(conn, book_id, index, chapter_start, chapter_end, name=None):
    now = "2026-01-01T00:00:00"
    cur = conn.execute(
        "INSERT INTO patch (book_id, patch_index, chapter_start, chapter_end, chapter_no_start, "
        "chapter_no_end, name, status, audio_path, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'done', '/tmp/audio.wav', ?, ?)",
        (book_id, index, chapter_start, chapter_end, chapter_start, chapter_end,
         name or f"Chương {chapter_start}: Tập {index + 1}", now, now),
    )
    conn.commit()
    return cur.lastrowid


def _add_upload(conn, youtube_video_id, title, *, uploaded_at="2026-01-01T00:00:00",
                metadata_snapshot=""):
    now = "2026-01-01T00:00:00"
    cur = conn.execute(
        "INSERT INTO youtube_uploads (video_path, youtube_video_id, title, description, status, "
        "thumbnail_status, playlist_status, uploaded_at, created_at, metadata_snapshot) "
        "VALUES ('/tmp/up.mp4', ?, ?, '', 'done', 'done', 'done', ?, ?, ?)",
        (youtube_video_id, title, uploaded_at, now, metadata_snapshot),
    )
    conn.commit()
    return cur.lastrowid


def test_youtube_remap_previews_then_applies_uploads(tmp_path):
    conn, client = _client(tmp_path)
    book_id, patch_one = _seed(conn)
    _set_book_title(conn, book_id, "Sách Thử")
    conn.execute(
        "UPDATE patch SET name='Chương 1: Mở đầu', chapter_no_start=1, chapter_no_end=10 WHERE id=?",
        (patch_one,),
    )
    conn.commit()
    patch_two = _add_patch(conn, book_id, 1, 11, 20)
    upload_one = _add_upload(
        conn, "yt1", "Sách Thử - PHẦN 1 | tag", metadata_snapshot='{"title": "giữ nguyên"}')
    upload_two = _add_upload(conn, "yt2", "Sách Thử - Tập 2 | tag")

    preview = client.post(f"/books/{book_id}/patches/youtube-remap", json={"dry_run": True})
    assert preview.status_code == 200
    body = preview.json()
    assert body["dry_run"] is True
    assert body["counts"]["create"] == 2
    assert body["counts"]["applied"] == 0
    assert body["counts"]["matched"] == 2
    assert body["counts"]["duplicate"] == 0 and body["counts"]["unresolved"] == 0
    assert conn.execute("SELECT COUNT(*) FROM patch_pipeline").fetchone()[0] == 0
    assert conn.execute(
        "SELECT render_source_type FROM youtube_uploads WHERE id=?", (upload_one,)
    ).fetchone()[0] == "external"

    applied = client.post(f"/books/{book_id}/patches/youtube-remap", json={"dry_run": False})
    assert applied.status_code == 200
    result = applied.json()
    assert result["counts"]["applied"] == 2 and result["counts"]["create"] == 2
    rows = {
        row["patch_id"]: row for row in conn.execute(
            "SELECT patch_id, stage, thumbnail_status, video_status, upload_status, playlist_status, "
            "youtube_upload_id, video_path, config_snapshot, media_snapshot FROM patch_pipeline"
        )
    }
    assert set(rows) == {patch_one, patch_two}
    for patch_id, upload_id in ((patch_one, upload_one), (patch_two, upload_two)):
        row = rows[patch_id]
        assert row["stage"] == "published"
        assert (row["thumbnail_status"], row["video_status"], row["upload_status"], row["playlist_status"]) == (
            "done", "done", "done", "done")
        assert row["youtube_upload_id"] == upload_id
        assert row["video_path"] == "/tmp/up.mp4"
        assert json.loads(row["media_snapshot"])["patch_id"] == patch_id
    assert json.loads(rows[patch_one]["config_snapshot"])["title"] == "giữ nguyên"
    source = conn.execute(
        "SELECT render_source_type, render_source_id FROM youtube_uploads WHERE id=?", (upload_one,)
    ).fetchone()
    assert tuple(source) == ("patch", patch_one)
    assert conn.execute(
        "SELECT metadata_snapshot FROM youtube_uploads WHERE id=?", (upload_one,)
    ).fetchone()[0] == '{"title": "giữ nguyên"}'

    again = client.post(f"/books/{book_id}/patches/youtube-remap", json={"dry_run": True}).json()
    assert again["counts"]["create"] == 0 and again["counts"]["unchanged"] == 2


def test_youtube_remap_creates_upload_from_legacy_video(tmp_path):
    conn, client = _client(tmp_path)
    book_id, patch_one = _seed(conn)
    _set_book_title(conn, book_id, "Sách Thử")
    conn.execute("UPDATE patch SET chapter_no_start=1, chapter_no_end=10 WHERE id=?", (patch_one,))
    conn.commit()
    patch_two = _add_patch(conn, book_id, 1, 11, 20)
    now = "2026-01-01T00:00:00"
    legacy_id = conn.execute(
        "INSERT INTO videos (filename, original_name, title, description, tags, privacy, file_path, "
        "file_size_bytes, upload_status, youtube_video_id, created_at, updated_at) "
        "VALUES ('legacy.mp4', 'legacy.mp4', ?, 'Mô tả cũ', 'Tag A, Tag B', 'unlisted', "
        "'/tmp/legacy.mp4', 10, 'uploaded', 'legacy-yt', ?, ?)",
        ("Sách Thử - Chương 2-5", now, now),
    ).lastrowid
    linked_id = conn.execute(
        "INSERT INTO videos (filename, original_name, title, description, file_path, file_size_bytes, "
        "youtube_video_id, patch_id, book_id, created_at, updated_at) "
        "VALUES ('linked.mp4', 'linked.mp4', 'Không giống tên sách', '', '/tmp/linked.mp4', 10, "
        "'linked-yt', ?, ?, ?, ?)",
        (patch_two, book_id, now, now),
    ).lastrowid
    conn.commit()

    preview = client.post(f"/books/{book_id}/patches/youtube-remap", json={"dry_run": True}).json()
    assert preview["counts"]["create"] == 2
    assert conn.execute("SELECT COUNT(*) FROM youtube_uploads").fetchone()[0] == 0
    by_patch = {item["patch_id"]: item for item in preview["items"]}
    assert by_patch[patch_one]["will_create_upload"] is True
    assert by_patch[patch_one]["match"] == "chapter"
    assert by_patch[patch_two]["match"] == "legacy_link"

    applied = client.post(f"/books/{book_id}/patches/youtube-remap", json={"dry_run": False}).json()
    assert applied["counts"]["applied"] == 2
    uploads = {row["id"]: row for row in conn.execute("SELECT * FROM youtube_uploads")}
    assert len(uploads) == 2
    created = uploads[conn.execute(
        "SELECT youtube_upload_id FROM patch_pipeline WHERE patch_id=?", (patch_one,)
    ).fetchone()[0]]
    assert created["youtube_video_id"] == "legacy-yt"
    assert created["status"] == "done"
    assert created["thumbnail_status"] == "done" and created["playlist_status"] == "done"
    assert created["validation_status"] == "valid"
    assert created["render_source_type"] == "patch" and created["render_source_id"] == patch_one
    assert created["video_id"] == legacy_id
    assert created["privacy_status"] == "unlisted"
    assert json.loads(created["tags"]) == ["Tag A", "Tag B"]
    assert created["title"] == "Sách Thử - Chương 2-5"
    snapshot = json.loads(created["metadata_snapshot"])
    assert snapshot["title"] == "Sách Thử - Chương 2-5"
    assert snapshot["tags"] == ["Tag A", "Tag B"]
    linked = uploads[conn.execute(
        "SELECT youtube_upload_id FROM patch_pipeline WHERE patch_id=?", (patch_two,)
    ).fetchone()[0]]
    assert linked["youtube_video_id"] == "linked-yt" and linked["video_id"] == linked_id
    assert conn.execute(
        "SELECT video_path FROM patch_pipeline WHERE patch_id=?", (patch_two,)
    ).fetchone()[0] == "/tmp/linked.mp4"


def test_youtube_remap_keeps_published_skips_active_and_reports_conflicts(tmp_path):
    conn, client = _client(tmp_path)
    book_id, patch_published = _seed(conn)
    _set_book_title(conn, book_id, "Sách Thử")
    conn.execute("UPDATE patch SET chapter_no_start=1, chapter_no_end=10 WHERE id=?", (patch_published,))
    conn.commit()
    patch_active = _add_patch(conn, book_id, 1, 11, 20)
    patch_duplicate = _add_patch(conn, book_id, 2, 21, 30)
    now = "2026-01-01T00:00:00"

    published_up = _add_upload(conn, "yt1", "Sách Thử - PHẦN 1")
    conn.execute(
        "INSERT INTO patch_pipeline (patch_id, stage, thumbnail_status, video_status, upload_status, "
        "playlist_status, youtube_upload_id, video_path, config_snapshot, media_snapshot, created_at, updated_at) "
        "VALUES (?, 'published', 'done', 'done', 'done', 'done', ?, '/tmp/up.mp4', '{}', '{}', ?, ?)",
        (patch_published, published_up, now, now),
    )
    active_up = _add_upload(conn, "yt2", "Sách Thử - PHẦN 2")
    conn.execute(
        "INSERT INTO patch_pipeline (patch_id, stage, thumbnail_status, video_status, upload_status, "
        "playlist_status, youtube_upload_id, config_snapshot, media_snapshot, created_at, updated_at) "
        "VALUES (?, 'upload', 'done', 'done', 'uploading', 'pending', ?, '{}', '{}', ?, ?)",
        (patch_active, active_up, now, now),
    )
    old_dup = _add_upload(conn, "yt3-old", "Sách Thử - PHẦN 3", uploaded_at="2026-01-01T00:00:00")
    new_dup = _add_upload(conn, "yt3-new", "Sách Thử - PHẦN 3", uploaded_at="2026-02-01T00:00:00")
    _add_upload(conn, "yt-random", "Sách Thử - video linh tinh")
    conn.commit()

    preview = client.post(f"/books/{book_id}/patches/youtube-remap", json={"dry_run": True}).json()
    counts = preview["counts"]
    assert (counts["create"], counts["update"], counts["unchanged"], counts["skip"]) == (1, 0, 1, 1)
    assert counts["duplicate"] == 1 and counts["unresolved"] == 1
    items = {item["patch_id"]: item for item in preview["items"]}
    assert items[patch_published]["status"] == "unchanged"
    assert items[patch_active]["status"] == "skip"
    assert items[patch_active]["reason"] == "pipeline_active"
    assert items[patch_duplicate]["status"] == "create"
    assert items[patch_duplicate]["youtube_video_id"] == "yt3-new"
    assert preview["duplicates"][0]["youtube_video_id"] == "yt3-old"
    assert preview["duplicates"][0]["kept_youtube_video_id"] == "yt3-new"
    assert preview["unresolved"][0]["reason"] == "no_episode_or_chapter"

    applied = client.post(f"/books/{book_id}/patches/youtube-remap", json={"dry_run": False}).json()
    assert applied["counts"]["applied"] == 1
    published = conn.execute(
        "SELECT stage, youtube_upload_id FROM patch_pipeline WHERE patch_id=?", (patch_published,)
    ).fetchone()
    assert tuple(published) == ("published", published_up)
    active = conn.execute(
        "SELECT stage, upload_status, youtube_upload_id FROM patch_pipeline WHERE patch_id=?", (patch_active,)
    ).fetchone()
    assert tuple(active) == ("upload", "uploading", active_up)
    duplicate = conn.execute(
        "SELECT stage, youtube_upload_id FROM patch_pipeline WHERE patch_id=?", (patch_duplicate,)
    ).fetchone()
    assert tuple(duplicate) == ("published", new_dup)
    assert conn.execute(
        "SELECT youtube_upload_id FROM patch_pipeline WHERE youtube_upload_id=?", (old_dup,)
    ).fetchone() is None


def test_youtube_remap_unknown_book_returns_404(tmp_path):
    _, client = _client(tmp_path)
    response = client.post("/books/999999/patches/youtube-remap", json={"dry_run": True})
    assert response.status_code == 404


def test_youtube_remap_backfills_rendered_thumbnail_for_vault_push(tmp_path, monkeypatch):
    from pathlib import Path
    from app import image_overlay

    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    conn, client = _client(tmp_path)
    book_id, _ = _seed(conn)
    _set_book_title(conn, book_id, "Sách Thử")
    patch_existing = _add_patch(conn, book_id, 1, 11, 20)
    patch_new = _add_patch(conn, book_id, 2, 21, 30)
    for patch_id, index in ((patch_existing, 1), (patch_new, 2)):
        source = tmp_path / f"vault_src_{patch_id}.jpg"
        source.write_bytes(b"src")
        conn.execute("UPDATE patch SET thumbnail_image_path=? WHERE id=?", (str(source), patch_id))
        vault_path = image_overlay.get_patch_vault_thumbnail_path(book_id, index, source)
        vault_path.parent.mkdir(parents=True, exist_ok=True)
        vault_path.write_bytes(b"thumb")
    upload_existing = _add_upload(conn, "yt2", "Sách Thử - PHẦN 2")
    _add_upload(conn, "yt3", "Sách Thử - PHẦN 3")
    now = "2026-01-01T00:00:00"
    conn.execute(
        "INSERT INTO patch_pipeline (patch_id, stage, thumbnail_status, video_status, upload_status, "
        "playlist_status, youtube_upload_id, video_path, thumbnail_path, config_snapshot, media_snapshot, "
        "created_at, updated_at) VALUES (?, 'published', 'done', 'done', 'done', 'done', ?, "
        "'/tmp/up.mp4', NULL, '{}', '{}', ?, ?)",
        (patch_existing, upload_existing, now, now),
    )
    conn.commit()

    preview = client.post(f"/books/{book_id}/patches/youtube-remap", json={"dry_run": True}).json()
    assert {item["patch_id"]: item["status"] for item in preview["items"]} == {
        patch_existing: "unchanged", patch_new: "create"}

    applied = client.post(f"/books/{book_id}/patches/youtube-remap", json={"dry_run": False}).json()
    assert applied["counts"]["unchanged"] == 1 and applied["counts"]["create"] == 1
    paths = {row["patch_id"]: row["thumbnail_path"] for row in conn.execute(
        "SELECT patch_id, thumbnail_path FROM patch_pipeline WHERE patch_id IN (?, ?)",
        (patch_existing, patch_new),
    )}
    assert all(paths[patch_id] and Path(paths[patch_id]).is_file()
               for patch_id in (patch_existing, patch_new))
    overview = client.get(f"/books/{book_id}/vault-thumbs").json()
    by_id = {row["id"]: row for row in overview["patches"]}
    assert by_id[patch_existing]["uploaded"] is True and by_id[patch_existing]["needs_push"] is True
    assert by_id[patch_new]["uploaded"] is True and by_id[patch_new]["needs_push"] is True


@pytest.mark.parametrize("title, book_title, expected", [
    ("Sách Thử - PHẦN 27 | tag 2025", "Sách Thử", ("episode", 27, 27)),
    ("Tập 97 - Sách Thử - Chương 961-970 | tag", "Sách Thử", ("episode", 97, 97)),
    ("27. Sách Thử", "Sách Thử", ("episode", 27, 27)),
    ("Sách Thử - Chương 11-20 - Tập 2", "Sách Thử", ("chapter", 11, 20)),
    ("1984 - PHẦN 3", "1984", ("episode", 3, 3)),
    ("Sách Thử - video linh tinh", "Sách Thử", None),
])
def test_youtube_remap_reads_the_first_number_of_the_title(title, book_title, expected):
    from app.youtube_patch_remap import _parse_title_number

    assert _parse_title_number(title, book_title) == expected


def test_youtube_remap_first_number_wins_over_chapter_range(tmp_path):
    conn, client = _client(tmp_path)
    book_id, _ = _seed(conn)
    _set_book_title(conn, book_id, "Sách Thử")
    _add_patch(conn, book_id, 1, 11, 20)
    patch_three = _add_patch(conn, book_id, 2, 21, 30)
    _add_upload(conn, "yt3", "Tập 3 - Sách Thử - Chương 11-20")
    _add_upload(conn, "yt9", "Sách Thử - PHẦN 9")

    body = client.post(f"/books/{book_id}/patches/youtube-remap", json={"dry_run": True}).json()

    assert [(item["patch_id"], item["match"]) for item in body["items"]] == [(patch_three, "episode")]
    assert body["unresolved"][0]["reason"] == "episode_missing"


def _playlist_book(conn, playlist_id="PLbook"):
    """Sách 4 tập có playlist riêng; tập 1 đã đăng bằng app."""
    book_id, patch_one = _seed(conn)
    _set_book_title(conn, book_id, "Sách Thử")
    conn.execute("UPDATE book SET automation_config=? WHERE id=?",
                 (json.dumps({"youtube": {"playlist": {"mode": "existing", "playlist_id": playlist_id}}}), book_id))
    conn.commit()
    ids = [patch_one] + [_add_patch(conn, book_id, i, i * 10 + 1, i * 10 + 10) for i in range(1, 4)]
    _add_upload(conn, "yt1", "Sách Thử - PHẦN 1")
    return book_id, ids


def _playlist_item(video_id, title, privacy="public"):
    return {"video_id": video_id, "title": title, "description": "Mô tả thật", "playlist_id": "PLbook",
            "privacy": privacy, "published_at": "2026-02-01T00:00:00Z"}


def _fake_playlist(monkeypatch, items):
    calls = []

    def fetch(conn, playlist_id, **_):
        calls.append(playlist_id)
        if isinstance(items, Exception):
            raise items
        return items

    monkeypatch.setattr(youtube, "get_all_playlist_items", fetch)
    monkeypatch.setattr(youtube_patch_remap, "_playlist_cache", {})
    return calls


def test_youtube_remap_maps_playlist_videos_the_app_never_uploaded(tmp_path, monkeypatch):
    conn, client = _client(tmp_path)
    book_id, ids = _playlist_book(conn)
    conn.execute("INSERT INTO videos (filename, title, file_path, youtube_video_id, book_id, created_at, updated_at) "
                 "VALUES ('v.mp4', '', 'v.mp4', 'yt2', ?, '2026-01-01', '2026-01-01')", (book_id,))
    conn.commit()
    calls = _fake_playlist(monkeypatch, [
        _playlist_item("yt1", "Sách Thử - PHẦN 1"),
        _playlist_item("yt2", "[Tập 02] - Quỷ thai ngày tết"),  # không có tên sách
        _playlist_item("yt3", "Tập 3 - Sách Thử - Chương 21-30: Mưa", privacy="unlisted"),
        _playlist_item("yt9", "Tập 9 - Sách Thử"),
        _playlist_item("gone", "Deleted video"),
    ])
    url = f"/books/{book_id}/patches/youtube-remap"

    preview = client.post(url, json={"dry_run": True}).json()
    assert [(i["patch_index"], i["youtube_video_id"], i["source"]) for i in preview["items"]] == [
        (0, "yt1", "upload"), (1, "yt2", "playlist"), (2, "yt3", "playlist")]
    assert preview["playlist"] == {"status": "ok", "error": None, "total": 5}
    assert [(u["youtube_video_id"], u["reason"]) for u in preview["unresolved"]] == [("yt9", "episode_missing")]
    assert conn.execute("SELECT COUNT(*) FROM patch_pipeline").fetchone()[0] == 0

    applied = client.post(url, json={"dry_run": False}).json()
    assert applied["counts"]["applied"] == 3
    assert calls == ["PLbook"]  # áp dụng dùng lại danh sách vừa xem trước
    row = conn.execute(
        """SELECT u.* FROM patch_pipeline pp JOIN youtube_uploads u ON u.id=pp.youtube_upload_id
            WHERE pp.patch_id=? AND pp.stage='published'""", (ids[2],)).fetchone()
    assert (row["youtube_video_id"], row["status"], row["privacy_status"], row["playlist_id"], row["description"]) == (
        "yt3", "done", "unlisted", "PLbook", "Mô tả thật")
    again = client.post(url, json={"dry_run": True}).json()
    assert again["counts"]["unchanged"] == 3 and again["counts"]["create"] == 0
    assert again["counts"]["unresolved"] == 1  # chỉ còn yt9, không báo lại dòng cũ trống tiêu đề của yt2


def test_youtube_remap_keeps_linked_video_unless_playlist_is_preferred(tmp_path, monkeypatch):
    conn, client = _client(tmp_path)
    book_id, ids = _playlist_book(conn)
    _fake_playlist(monkeypatch, [])
    url = f"/books/{book_id}/patches/youtube-remap"
    client.post(url, json={"dry_run": False})
    _fake_playlist(monkeypatch, [_playlist_item("new1", "Tập 1 - Sách Thử")])

    kept = client.post(url, json={"dry_run": True}).json()
    assert [(i["youtube_video_id"], i["status"]) for i in kept["items"]] == [("yt1", "unchanged")]
    assert kept["counts"]["playlist_conflict"] == 1

    swapped = client.post(url, json={"dry_run": False, "prefer_playlist": True}).json()
    assert [(i["youtube_video_id"], i["previous_youtube_video_id"]) for i in swapped["items"]] == [("new1", "yt1")]
    assert conn.execute(
        """SELECT u.youtube_video_id FROM patch_pipeline pp JOIN youtube_uploads u ON u.id=pp.youtube_upload_id
            WHERE pp.patch_id=?""", (ids[0],)).fetchone()[0] == "new1"


def test_youtube_remap_reports_unreadable_playlist_and_still_uses_local_uploads(tmp_path, monkeypatch):
    conn, client = _client(tmp_path)
    book_id, _ = _playlist_book(conn)
    _fake_playlist(monkeypatch, RuntimeError("HTTP 403 quotaExceeded"))
    body = client.post(f"/books/{book_id}/patches/youtube-remap", json={"dry_run": True}).json()
    assert body["counts"]["matched"] == 1
    assert body["playlist"] == {"status": "error", "error": "YouTube đã hết quota hôm nay", "total": 0}


def test_youtube_remap_shared_playlist_needs_the_book_title(tmp_path, monkeypatch):
    conn, client = _client(tmp_path)
    book_id, _ = _playlist_book(conn)
    other_id, _ = _playlist_book(conn)  # cùng playlist
    _set_book_title(conn, other_id, "Truyện Khác Hẳn")
    _fake_playlist(monkeypatch, [
        _playlist_item("a", "Tập 2 - Sách Thử"),
        _playlist_item("b", "Tập 3 - Truyện Khác Hẳn"),
        _playlist_item("c", "Tập 4 - Mưa đêm"),
    ])
    body = client.post(f"/books/{book_id}/patches/youtube-remap", json={"dry_run": True}).json()
    assert [i["youtube_video_id"] for i in body["items"] if i["source"] == "playlist"] == ["a"]
    assert [(u["youtube_video_id"], u["reason"]) for u in body["unresolved"]] == [("c", "no_book_in_title")]
