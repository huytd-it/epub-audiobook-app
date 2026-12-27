"""Cache ảnh xem trước: server phải vẽ lại khi nội dung đổi, trình duyệt phải hỏi lại."""
import json
import os
import time
from dataclasses import MISSING, fields, replace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from PIL import Image

from app import image_overlay
from app.http_cache import revalidated_file
from app.models import Book, Patch


@pytest.fixture
def art(tmp_path, monkeypatch):
    monkeypatch.setattr(image_overlay.settings, "data_root", str(tmp_path))
    paths = {}
    for name, color, age in (("new", (200, 0, 0), 10), ("old", (0, 0, 200), 5000)):
        path = tmp_path / f"{name}.png"
        Image.new("RGB", (640, 360), color).save(path)
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        paths[name] = str(path)
    book = Book(id=1, title="Sách A", epub_path="", original_filename="", patch_size=5, status="ready",
                final_audio_path=None, final_video_path=None, voice_clip_path=None, voice_transcript=None,
                created_at="", updated_at="", background_image_path=paths["new"],
                overlay_config=json.dumps({"overlays": [{"text": "{book_title}", "font_size": 60}]}))
    required = {field.name: None for field in fields(Patch) if field.default is MISSING}
    patch = Patch(**{**required, "id": 5, "book_id": 1, "patch_index": 0,
                     "chapter_start": 0, "chapter_end": 4, "name": "Tập 1"})
    return book, patch, paths


def _corner(path):
    with Image.open(path) as img:
        return img.convert("RGB").getpixel((2, 2))


def _count_renders(monkeypatch):
    calls = []
    real = image_overlay.render_patch_overlay
    monkeypatch.setattr(image_overlay, "render_patch_overlay",
                        lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    return calls


def test_switching_to_an_older_background_redraws_the_thumbnail(art):
    book, patch, paths = art
    first = image_overlay.ensure_patch_thumbnail(book, patch)
    assert _corner(first) == (200, 0, 0)
    second = image_overlay.ensure_patch_thumbnail(replace(book, background_image_path=paths["old"]), patch)
    assert second == first and _corner(second) == (0, 0, 200)


def test_unchanged_thumbnail_is_served_from_cache(art, monkeypatch):
    book, patch, _ = art
    calls = _count_renders(monkeypatch)
    for _ in range(3):
        image_overlay.ensure_patch_thumbnail(book, patch, branding={})
    assert len(calls) == 1


@pytest.mark.parametrize("change", ["title", "overlay_config", "branding"])
def test_text_and_branding_changes_redraw_the_thumbnail(art, monkeypatch, change):
    book, patch, _ = art
    calls = _count_renders(monkeypatch)
    image_overlay.ensure_patch_thumbnail(book, patch)
    branding = None
    if change == "title":
        book = replace(book, title="Sách B")
    elif change == "overlay_config":
        book = replace(book, overlay_config=json.dumps({"overlays": [{"text": "x", "font_size": 90}]}))
    else:
        branding = {"targets": {"thumbnail": True}, "watermark": {"enabled": True, "text": "Kênh"}}
    image_overlay.ensure_patch_thumbnail(book, patch, branding=branding)
    assert len(calls) == 2


def test_thumbnail_saved_before_signatures_is_redrawn_once(art, monkeypatch):
    book, patch, _ = art
    out = image_overlay.get_patch_overlay_path(1, 0)
    out.parent.mkdir(parents=True)
    Image.new("RGB", (640, 360), (0, 255, 0)).save(out)
    calls = _count_renders(monkeypatch)
    image_overlay.ensure_patch_thumbnail(book, patch)
    image_overlay.ensure_patch_thumbnail(book, patch)
    assert _corner(out) == (200, 0, 0) and len(calls) == 1


def test_render_with_another_background_keeps_the_thumbnail_file(art):
    book, patch, paths = art
    thumb = image_overlay.ensure_patch_thumbnail(book, patch)
    still = image_overlay.ensure_patch_overlay(book, patch, background_path=paths["old"])
    assert still != thumb
    assert _corner(still) == (0, 0, 200) and _corner(thumb) == (200, 0, 0)


def test_no_temp_file_is_left_behind(art):
    book, patch, _ = art
    out = image_overlay.ensure_patch_thumbnail(book, patch)
    assert os.listdir(os.path.dirname(out)) == [os.path.basename(out)]


def test_thumbnail_version_follows_what_the_thumbnail_shows(art):
    book, patch, paths = art
    base = image_overlay.thumbnail_version(book, patch, {})
    assert base == image_overlay.thumbnail_version(replace(book, updated_at="later"), patch, {})
    for other in (image_overlay.thumbnail_version(replace(book, title="B"), patch, {}),
                  image_overlay.thumbnail_version(book, replace(patch, image_path=paths["old"]), {}),
                  image_overlay.thumbnail_version(book, patch, {"watermark": {"text": "x"}})):
        assert other != base


def test_browser_revalidates_and_gets_304_until_the_file_changes(tmp_path):
    path = tmp_path / "a.png"
    path.write_bytes(b"one")
    app = FastAPI()

    @app.get("/a")
    def serve(request: Request):
        return revalidated_file(request, path, "image/png")

    client = TestClient(app)
    first = client.get("/a")
    assert first.headers["cache-control"] == "no-cache" and first.content == b"one"
    again = client.get("/a", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.content == b""
    path.write_bytes(b"other")
    changed = client.get("/a", headers={"If-None-Match": first.headers["etag"]})
    assert changed.status_code == 200 and changed.content == b"other"
