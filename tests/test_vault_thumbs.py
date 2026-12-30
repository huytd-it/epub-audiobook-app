"""Thumbnail từng tập từ MediaVault: gán ảnh, vẽ, job và đẩy YouTube (MediaVault giả)."""
from __future__ import annotations

import random
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import db, image_overlay, mediavault, repository, vault_thumbs, youtube
from app.config import settings
from app.jobqueue import store
from app.jobqueue.context import JobContext
from app.jobqueue.handlers import thumb_from_vault
from app.jobqueue.joblog import JobLogger
from app.jobqueue.models import JobFatalError
from app.main import app

NOW = "2026-01-01T00:00:00+00:00"


def _noise(path: Path, seed: int) -> None:
    """Ảnh ô vuông ngẫu nhiên: mỗi seed một dHash khác hẳn."""
    rng = random.Random(seed)
    small = Image.new("RGB", (9, 8))
    small.putdata([tuple(rng.randrange(256) for _ in range(3)) for _ in range(72)])
    path.parent.mkdir(parents=True, exist_ok=True)
    small.resize((640, 360), Image.NEAREST).save(path, quality=95)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_root", str(tmp_path / "data"))
    c = db.connect(":memory:")
    db.init_schema(c)
    return c


def _seed(conn, tmp_path, patches: int = 6) -> tuple[int, list[int]]:
    background = tmp_path / "main.jpg"
    _noise(background, 999)
    book_id = conn.execute(
        """INSERT INTO book (title,original_filename,epub_path,video_resolution,background_image_path,
                             status,created_at,updated_at)
           VALUES ('Sách','b.epub','b.epub','1280x720',?,'ready',?,?)""",
        (str(background), NOW, NOW)).lastrowid
    ids = [conn.execute(
        """INSERT INTO patch (book_id,patch_index,chapter_start,chapter_end,chapter_no_start,
                              chapter_no_end,name,chunk_count,status,created_at,updated_at)
           VALUES (?,?,0,1,0,1,?,1,'pending',?,?)""",
        (book_id, i, f"P{i}", NOW, NOW)).lastrowid for i in range(patches)]
    conn.commit()
    return book_id, ids


def _mark_uploaded(conn, patch_id: int, video_id: str = "yt1") -> int:
    upload_id = conn.execute(
        """INSERT INTO youtube_uploads (video_path,title,status,youtube_video_id,created_at)
           VALUES ('v.mp4','T','done',?,?)""", (video_id, NOW)).lastrowid
    conn.execute(
        """INSERT INTO patch_pipeline (patch_id,stage,thumbnail_path,youtube_upload_id,config_snapshot,media_snapshot,
                                       created_at,updated_at)
           VALUES (?,'published','old.png',?,'{}','{}',?,?)""", (patch_id, upload_id, NOW, NOW))
    conn.commit()
    return upload_id


def _sources(count: int) -> list[dict]:
    return [{"post_id": 10 + i, "asset_id": 100 + i, "video_asset_ids": [100 + i],
             "platform_post_id": f"77{i}", "title": f"V{i}", "author": "A"} for i in range(count)]


def _fill(conn, book_id: int, videos: int, frames: int, run: str = "r1", seed: int = 0) -> None:
    run_dir = vault_thumbs.pool_root(book_id) / run
    for v in range(videos):
        for f in range(1, frames + 1):
            _noise(run_dir / f"77{v}_{f:02d}.jpg", seed + v * 100 + f)
    vault_thumbs.import_run(conn, book_id, run, run_dir, _sources(videos))


def _targets(conn, book_id, **kwargs):
    return vault_thumbs.target_patches(conn, book_id, include_uploaded=True, only_missing=True, **kwargs)


def test_assignment_is_unique_and_never_repeats_a_video_on_neighbours(conn, tmp_path):
    book_id, ids = _seed(conn, tmp_path, 9)
    _fill(conn, book_id, videos=3, frames=4)
    plan, missing = vault_thumbs.assign(conn, book_id, _targets(conn, book_id))
    assert missing == []
    assert ids[0] not in plan  # tập 1 giữ thumbnail chính
    assert len({img["path"] for img in plan.values()}) == 8
    keys = [plan[i]["source_key"] for i in ids[1:]]
    assert all(a != b for a, b in zip(keys, keys[1:]))
    assert vault_thumbs.vault_thumbnail_source(repository.get_patch(conn, ids[0])) is None


def test_near_duplicate_frames_are_skipped(conn, tmp_path):
    book_id, _ = _seed(conn, tmp_path, 4)
    run_dir = vault_thumbs.pool_root(book_id) / "r1"
    for name in ("770_01", "770_02", "771_01"):
        _noise(run_dir / f"{name}.jpg", 5)  # ba khung giống hệt nhau
    vault_thumbs.import_run(conn, book_id, "r1", run_dir, _sources(2))
    plan, missing = vault_thumbs.assign(conn, book_id, _targets(conn, book_id))
    assert (len(plan), len(missing)) == (1, 2)


def test_patch_without_a_replacement_keeps_its_image(conn, tmp_path):
    book_id, ids = _seed(conn, tmp_path, 3)
    _fill(conn, book_id, videos=2, frames=1)
    vault_thumbs.assign(conn, book_id, _targets(conn, book_id))
    before = repository.get_patch(conn, ids[1])
    image_id = conn.execute("SELECT id FROM thumb_pool_image WHERE patch_id=?", (ids[1],)).fetchone()[0]
    _, missing = vault_thumbs.assign(conn, book_id, [before], exclude_ids={image_id})
    assert [p.id for p in missing] == [ids[1]]
    assert repository.get_patch(conn, ids[1]).thumbnail_image_path == before.thumbnail_image_path
    assert conn.execute("SELECT patch_id FROM thumb_pool_image WHERE id=?", (image_id,)).fetchone()[0] == ids[1]


def test_vault_thumbnail_is_a_separate_file_from_the_video_overlay(conn, tmp_path):
    book_id, ids = _seed(conn, tmp_path, 3)
    _fill(conn, book_id, videos=2, frames=2)
    vault_thumbs.assign(conn, book_id, _targets(conn, book_id))
    book = repository.get_book(conn, book_id)
    patch = repository.get_patch(conn, ids[1])
    overlay = image_overlay.ensure_patch_overlay(book, patch)
    before = Path(overlay).read_bytes()
    thumb = image_overlay.ensure_patch_thumbnail(book, patch)
    assert thumb != overlay and image_overlay.is_vault_thumbnail(thumb)
    assert not image_overlay.is_vault_thumbnail(overlay)
    assert Path(overlay).read_bytes() == before
    first = repository.get_patch(conn, ids[0])
    assert not image_overlay.is_vault_thumbnail(image_overlay.ensure_patch_thumbnail(book, first))


def _fake_vault(monkeypatch, *, videos: int, frames: int, status: str = "done"):
    calls: dict = {"started": 0}

    def start(post_ids, output_dir, frame_count, **_):
        calls["started"] += 1
        calls["frame_count"] = frame_count
        for v in range(videos):
            for f in range(1, frames + 1):
                _noise(Path(output_dir) / f"77{v}_{f:02d}.jpg", v * 100 + f)
        return {"id": "job_x"}

    monkeypatch.setattr(mediavault, "start_frames", start)
    monkeypatch.setattr(mediavault, "get_job", lambda _id: {"status": status, "done": videos, "total": videos})
    monkeypatch.setattr(mediavault, "job_logs", lambda *_a, **_k: [])
    monkeypatch.setattr(thumb_from_vault, "POLL_SECONDS", 0)
    return calls


def _run_job(conn, payload: dict):
    job_id = store.enqueue(conn, "thumb_from_vault", payload=payload, book_id=payload["book_id"],
                           dedupe_key="k")
    job = store.claim(conn, "thumb_from_vault", "w")
    return thumb_from_vault.handle(JobContext(job, conn, JobLogger(job_id, "thumb_from_vault"), lambda: False))


def test_job_renders_thumbnails_and_updates_uploaded_videos(conn, tmp_path, monkeypatch):
    book_id, ids = _seed(conn, tmp_path, 5)
    upload_id = _mark_uploaded(conn, ids[2])
    calls = _fake_vault(monkeypatch, videos=2, frames=3)
    pushed = []
    monkeypatch.setattr(youtube, "is_configured", lambda: True)
    monkeypatch.setattr(youtube, "set_thumbnail", lambda _c, vid, path: pushed.append((vid, path)))
    result = _run_job(conn, {
        "book_id": book_id, "run_id": "r1", "run_dir": str(vault_thumbs.pool_root(book_id) / "r1"),
        "sources": _sources(2), "frame_count": 3, "patch_ids": ids[1:], "push_youtube": True,
    })
    assert calls["started"] == 1
    assert (result["assigned"], result["missing"], result["pushed"]) == (4, 0, 1)
    path = conn.execute("SELECT thumbnail_path FROM patch_pipeline WHERE patch_id=?", (ids[2],)).fetchone()[0]
    assert pushed == [("yt1", path)] and Path(path).is_file()
    patch = repository.get_patch(conn, ids[2])
    assert patch.thumbnail_pushed_path == path and not vault_thumbs.needs_push(patch, path)
    assert conn.execute("SELECT thumbnail_status FROM youtube_uploads WHERE id=?", (upload_id,)).fetchone()[0] == "done"


def test_job_without_push_leaves_uploaded_video_marked(conn, tmp_path, monkeypatch):
    book_id, ids = _seed(conn, tmp_path, 3)
    _mark_uploaded(conn, ids[1])
    _fake_vault(monkeypatch, videos=2, frames=2)
    monkeypatch.setattr(youtube, "set_thumbnail", lambda *_: pytest.fail("không được gọi YouTube"))
    _run_job(conn, {"book_id": book_id, "run_id": "r1", "run_dir": str(vault_thumbs.pool_root(book_id) / "r1"),
                    "sources": _sources(2), "frame_count": 2, "patch_ids": ids[1:], "push_youtube": False})
    path = conn.execute("SELECT thumbnail_path FROM patch_pipeline WHERE patch_id=?", (ids[1],)).fetchone()[0]
    assert vault_thumbs.needs_push(repository.get_patch(conn, ids[1]), path)


def test_job_resumes_the_same_mediavault_job(conn, tmp_path, monkeypatch):
    book_id, ids = _seed(conn, tmp_path, 3)
    calls = _fake_vault(monkeypatch, videos=1, frames=3)
    run_dir = vault_thumbs.pool_root(book_id) / "r1"
    _noise(run_dir / "770_01.jpg", 1)
    _run_job(conn, {"book_id": book_id, "run_id": "r1", "run_dir": str(run_dir), "mv_job_id": "job_x",
                    "sources": _sources(1), "frame_count": 3, "patch_ids": ids[1:]})
    assert calls["started"] == 0


def test_job_fails_clearly_when_mediavault_is_down(conn, tmp_path, monkeypatch):
    book_id, ids = _seed(conn, tmp_path, 3)

    def down(*_a, **_k):
        raise mediavault.MediaVaultError("Không kết nối được MediaVault")

    monkeypatch.setattr(mediavault, "start_frames", down)
    with pytest.raises(JobFatalError, match="Không kết nối được MediaVault"):
        _run_job(conn, {"book_id": book_id, "run_id": "r1", "run_dir": str(vault_thumbs.pool_root(book_id) / "r1"),
                        "sources": _sources(1), "frame_count": 3, "patch_ids": ids[1:]})


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "test.db"))
    monkeypatch.setattr(settings, "data_root", str(tmp_path / "data"))
    monkeypatch.setattr(settings, "enable_worker", False)
    with TestClient(app) as c:
        yield c


def test_generate_route_queues_one_job_per_book(client, tmp_path, monkeypatch):
    conn = client.app.state.conn
    book_id, ids = _seed(conn, tmp_path, 5)

    def request(_method, path, **_):
        asset_id = int(path.rsplit("/", 1)[1])
        asset = {"id": asset_id, "post_id": asset_id * 2, "kind": "video", "platform_post_id": str(asset_id)}
        return {"asset": asset, "siblings": [asset]}

    monkeypatch.setattr(mediavault, "_request", request)
    body = {"asset_ids": [5, 6, 5]}
    response = client.post(f"/books/{book_id}/vault-thumbs/generate", json=body)
    assert response.status_code == 200, response.text
    assert (response.json()["targets"], response.json()["videos"]) == (4, 2)
    payload = store.list_jobs(conn, job_type="thumb_from_vault")[0].payload
    assert payload["patch_ids"] == ids[1:]
    assert client.post(f"/books/{book_id}/vault-thumbs/generate", json=body).status_code == 409
    assert client.post(f"/books/{book_id}/vault-thumbs/generate", json={}).status_code == 400


def test_patch_actions_change_clear_and_serve_the_thumbnail(client, tmp_path):
    conn = client.app.state.conn
    book_id, ids = _seed(conn, tmp_path, 3)
    _mark_uploaded(conn, ids[1])
    _fill(conn, book_id, videos=3, frames=1)
    vault_thumbs.assign(conn, book_id, _targets(conn, book_id))
    url = f"/books/{book_id}/patches/{ids[1]}"
    before = repository.get_patch(conn, ids[1]).thumbnail_image_path

    assert client.post(f"{url}/vault-thumb", json={"action": "next"}).status_code == 200
    changed = repository.get_patch(conn, ids[1]).thumbnail_image_path
    assert changed and changed != before
    thumb = client.get(f"{url}/thumbnail")
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/png"
    assert client.get(f"{url}/overlay-image").content == thumb.content
    rows = client.get(f"/books/{book_id}/vault-thumbs").json()["patches"]
    assert [r["needs_push"] for r in rows] == [False, True, False]

    assert client.post(f"{url}/vault-thumb", json={"action": "clear"}).status_code == 200
    assert repository.get_patch(conn, ids[1]).thumbnail_image_path is None
    path = conn.execute("SELECT thumbnail_path FROM patch_pipeline WHERE patch_id=?", (ids[1],)).fetchone()[0]
    assert not image_overlay.is_vault_thumbnail(path)
    first = client.post(f"/books/{book_id}/patches/{ids[0]}/vault-thumb", json={"action": "next"})
    assert first.status_code == 400

def test_frames_per_video_multiplies_by_targets():
    # Hệ số nhân theo số tập đích: 4 tập ×3 trên 2 video -> ceil(12/2)=6 khung/video.
    assert vault_thumbs.frames_per_video(4, 2) == 2
    assert vault_thumbs.frames_per_video(4, 2, 3) == 6
    assert vault_thumbs.frames_per_video(4, 2, 12) == 24
    assert vault_thumbs.frames_per_video(0, 0, 6) == 0


def test_candidate_images_put_current_first_and_exclude_other_patches(conn, tmp_path):
    book_id, ids = _seed(conn, tmp_path, 4)
    _fill(conn, book_id, videos=2, frames=6)
    vault_thumbs.assign(conn, book_id, _targets(conn, book_id))
    patch = repository.get_patch(conn, ids[1])
    items = vault_thumbs.candidate_images(conn, book_id, patch)
    assert items and items[0]["is_current"] is True
    assert all(not i["assigned_here"] or i["is_current"] for i in items)
    # Không đưa ảnh đang gắn tập khác vào ứng viên của tập này.
    other_ids = {r[0] for r in conn.execute(
        "SELECT id FROM thumb_pool_image WHERE patch_id IN (?,?)", (ids[2], ids[3]))}
    assert not ({i["id"] for i in items} & other_ids)
    # Tập 1 không có ảnh Vault: ứng viên vẫn lấy được từ kho tự do.
    first = repository.get_patch(conn, ids[0])
    first_items = vault_thumbs.candidate_images(conn, book_id, first)
    assert first_items and all(not i["is_current"] for i in first_items)


def test_candidate_images_route_leaves_no_open_write_transaction(client, tmp_path):
    conn = client.app.state.conn
    book_id, ids = _seed(conn, tmp_path, 3)
    _fill(conn, book_id, videos=2, frames=2)
    vault_thumbs.assign(conn, book_id, _targets(conn, book_id))
    response = client.get(f"/books/{book_id}/patches/{ids[1]}/vault-candidates?limit=48")
    assert response.status_code == 200, response.text
    # Endpoint GET phải nhả write lock để dispatcher/worker khác không bị
    # "database is locked" trên connection dùng chung.
    assert conn.in_transaction is False


def test_generate_asks_for_exactly_the_requested_images_despite_leftover_pool(client, tmp_path, monkeypatch):
    """10 tập ×2 từ 2 video = 20 ảnh, dù kho của sách còn nhiều ảnh chưa dùng."""
    conn = client.app.state.conn
    book_id, _ = _seed(conn, tmp_path, 11)
    _fill(conn, book_id, videos=2, frames=9)

    def request(_method, path, **_):
        asset_id = int(path.rsplit("/", 1)[1])
        asset = {"id": asset_id, "post_id": asset_id * 2, "kind": "video", "platform_post_id": str(asset_id)}
        return {"asset": asset, "siblings": [asset]}

    monkeypatch.setattr(mediavault, "_request", request)
    response = client.post(f"/books/{book_id}/vault-thumbs/generate", json={"asset_ids": [5, 6], "multiplier": 2})
    assert response.status_code == 200, response.text
    assert (response.json()["targets"], response.json()["frames_per_video"], response.json()["images"]) == (10, 10, 20)
    assert store.list_jobs(conn, job_type="thumb_from_vault")[0].payload["frame_count"] == 10


def test_vault_videos_filter_and_sort_across_all_pages(client, tmp_path, monkeypatch):
    conn = client.app.state.conn
    book_id, _ = _seed(conn, tmp_path, 3)
    _fill(conn, book_id, videos=1, frames=1)  # sách này đã dùng bài 10
    sizes = {100: (1920, 1080, 30), 101: (1080, 1920, 90), 102: (640, 360, 60)}
    cards = [{"id": a, "post_id": a - 90, "kind": "video", "title": t, "platform": p, "author": f"A{u}",
              "author_id": u, "source_keyword": "", "size": s, "created_at": s}
             for a, t, p, u, s in ((102, "c", "dy", "u1", 5), (101, "a", "bili", "u2", 9), (100, "b", "dy", "u1", 7))]
    probed = []

    def request(_method, path, params=None, **_):
        if path == "/api/assets":
            start = params["offset"]
            return {"items": cards[start:start + 2], "total": 3}  # MediaVault trả từng trang 2 bài
        asset_id = int(path.split("/")[3])
        probed.append(asset_id)
        width, height, duration = sizes[asset_id]
        return {"width": width, "height": height, "duration": duration}

    monkeypatch.setattr(mediavault, "_request", request)
    monkeypatch.setattr(mediavault, "_info_cache", {})

    def ids(**params):
        response = client.get("/api/mediavault/videos", params={"book_id": book_id, **params})
        assert response.status_code == 200, response.text
        return [i["asset_id"] for i in response.json()["items"]]

    assert ids() == [102, 101, 100] and probed == []  # không mở file khi chưa cần
    assert ids(sort="oldest") == [100, 101, 102]
    assert ids(sort="title") == [101, 100, 102]
    assert ids(sort="largest") == ids(sort="published") == [101, 100, 102]
    assert ids(sort="least_used") == [102, 101, 100]
    assert ids(platform="dy") == ids(author="u1") == [102, 100]
    assert ids(usage="used_here") == [100]
    assert ids(usage="unused_here") == ids(usage="unused") == [102, 101]
    assert ids(orientation="portrait") == [101]
    assert ids(orientation="landscape", quality="hd") == [100]
    assert ids(sort="longest") == [101, 102, 100]
    assert ids(sort="sharpest") == [101, 100, 102]
    assert sorted(probed) == [100, 101, 102]  # mỗi video chỉ đọc một lần
    page = client.get("/api/mediavault/videos", params={"platform": "dy", "limit": 1, "offset": 1}).json()
    assert (page["total"], [i["asset_id"] for i in page["items"]]) == (2, [100])
    assert page["facets"]["authors"][0] == {"value": "u1", "label": "Au1", "count": 2}
    assert client.get("/api/mediavault/videos", params={"sort": "x"}).status_code == 400
