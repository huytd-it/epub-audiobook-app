"""Thư viện mẫu lớp chữ: mẫu gốc, CRUD, kiểm tra dữ liệu, xem trước và công cụ dòng lệnh."""
from __future__ import annotations

import json
import sys
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import db, font_catalog, overlay_templates
from app.main import app

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import overlay_template as cli  # noqa: E402

API = "/api/overlay-templates"
BUILTIN = len(overlay_templates._seeds())
FONT = "BeVietnamPro-Bold.ttf"


def _layers(**title) -> list[dict]:
    outline = {"stroke_width": 10, "stroke_color": "#101010", "text_color": "#FFFFFF"}
    return [
        {"text": "Tập {episode}", "alignment": "left", "font_path": FONT, "font_size": 66, **outline},
        {"text": "{book_title}", "position": "bottom", "alignment": "left", "offset_y": -90, "font_size": 110,
         "max_width": 75, **outline, **title},
        {"text": "Chương {chapter}", "position": "bottom", "alignment": "left", "font_size": 58, **outline},
    ]


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app.config import settings
    from app.routes import video as video_routes

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "test.db"))
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(video_routes, "_BACKGROUNDS_DIR", tmp_path / "backgrounds")
    with TestClient(app) as c:
        yield c


def _library(client) -> dict:
    response = client.get(API)
    assert response.status_code == 200, response.text
    return response.json()


# --- Mẫu gốc ---------------------------------------------------------------

def test_builtin_templates_are_valid_and_untouched(client):
    library = _library(client)
    assert len(library["templates"]) == BUILTIN and library["missing_builtin"] == 0
    for template in library["templates"]:
        assert template["builtin"] and not template["modified"] and not template["podcast_custom"]
        # Font thiếu sẽ âm thầm về font mặc định, nên phải chắc là tìm thấy hết.
        assert all(Path(layer["font_path"]).is_file() for layer in template["layers"])
    for seed in overlay_templates._seeds().values():
        overlay_templates.clean_layers(seed["layers"], seed["name"])


def test_deleted_builtin_stays_deleted_until_restored(client):
    first = _library(client)["templates"][0]
    assert client.delete(f"{API}/{first['id']}").status_code == 200
    overlay_templates.init_schema(client.app.state.conn)  # như một lần khởi động lại

    library = _library(client)
    assert len(library["templates"]) == BUILTIN - 1 and library["missing_builtin"] == 1
    assert client.post(f"{API}/restore").json() == {"restored": 1}
    assert _library(client)["templates"][0]["name"] == first["name"]


def test_editing_and_resetting_a_builtin(client):
    template = _library(client)["templates"][0]
    edited = client.put(f"{API}/{template['id']}", json={"name": "Bản của tôi", "layers": _layers()}).json()
    assert edited["builtin"] and edited["modified"] and edited["name"] == "Bản của tôi"

    reset = client.post(f"{API}/{template['id']}/reset").json()
    assert not reset["modified"]
    assert (reset["name"], reset["layers"]) == (template["name"], template["layers"])


def test_unmodified_builtin_follows_the_shipped_file(client, monkeypatch):
    seeds = {key: dict(seed) for key, seed in overlay_templates._seeds().items()}
    key = next(iter(seeds))
    seeds[key]["name"] = "Tên bản mới"
    monkeypatch.setattr(overlay_templates, "_seeds", lambda: seeds)
    template = _library(client)["templates"][0]
    assert template["name"] == "Tên bản mới" and not template["modified"]


# --- CRUD ------------------------------------------------------------------

def test_create_update_delete(client):
    created = client.post(API, json={"name": "  Mẫu   mới ", "tone": "thử", "layers": _layers()})
    assert created.status_code == 200, created.text
    template = created.json()
    assert template["name"] == "Mẫu mới" and not template["builtin"]
    # Mẫu tự tạo đứng đầu danh sách.
    assert _library(client)["templates"][0]["id"] == template["id"]

    updated = client.put(f"{API}/{template['id']}", json={"name": "Mẫu mới", "layers": _layers(font_size=130)}).json()
    assert updated["layers"][1]["font_size"] == 130 and updated["tone"] == ""

    assert client.delete(f"{API}/{template['id']}").status_code == 200
    assert client.delete(f"{API}/{template['id']}").status_code == 404
    assert client.put(f"{API}/{template['id']}", json={"name": "x", "layers": _layers()}).status_code == 404
    assert client.post(f"{API}/{template['id']}/reset").status_code == 404


def test_bundled_font_is_stored_by_file_name(client):
    template = client.post(API, json={"name": "Font", "layers": _layers()}).json()
    assert template["layers"][0]["font_path"] == str(font_catalog.BUNDLED_FONT_DIR / FONT)
    stored = client.app.state.conn.execute(
        "SELECT layers_json FROM overlay_template WHERE id = ?", (template["id"],)).fetchone()[0]
    assert json.loads(stored)[0]["font_path"] == FONT


def test_layers_read_back_can_be_saved_again(client):
    """Trang sửa gửi lại đúng thứ nó đọc được, kể cả gradient và viền dạng phẳng."""
    for template in _library(client)["templates"]:
        body = {"name": template["name"], "tone": template["tone"], "layers": template["layers"],
                "podcast_layers": template["podcast_layers"]}
        saved = client.put(f"{API}/{template['id']}", json=body)
        assert saved.status_code == 200, saved.text
        assert saved.json()["layers"] == template["layers"]
        assert saved.json()["podcast_layers"] == template["podcast_layers"]


@pytest.mark.parametrize("layer, message", [
    ({"text_color": "đỏ"}, "màu 'đỏ'"),
    ({"box": {"gradient": {"stops": ["#FFFFFF", "#12"]}}}, "màu '#12'"),
    ({"font_path": "KhongCo.ttf"}, "không có font"),
    ({"font_size": 400}, "giá trị gần nhất là 200"),
    ({"box": {"padding": 10}}, "không có trường 'padding'"),
    ({"font": FONT}, "không có trường 'font'"),
    ({"position": "middle"}, "top, center, bottom"),
    ({"text": "  "}, "chưa có nội dung"),
])
def test_invalid_layers_are_rejected(client, layer, message):
    response = client.post(API, json={"name": "Hỏng", "layers": _layers(**layer)})
    assert response.status_code == 400
    assert message in response.json()["detail"]
    assert len(_library(client)["templates"]) == BUILTIN


def test_name_is_required_and_unique(client):
    assert client.post(API, json={"name": " ", "layers": _layers()}).status_code == 400
    assert client.post(API, json={"name": "Trùng", "layers": _layers()}).status_code == 200
    duplicate = client.post(API, json={"name": "TRÙNG", "layers": _layers()})
    assert duplicate.status_code == 400 and "Đã có mẫu tên" in duplicate.json()["detail"]


# --- Bìa podcast và xem trước ----------------------------------------------

def test_podcast_layers_follow_the_thumbnail_until_customised(client):
    template = client.post(API, json={"name": "Bìa", "layers": _layers()}).json()
    assert not template["podcast_custom"]
    label, title = template["podcast_layers"]
    assert label["text"] == "Sách nói" and title["text"] == "{book_title}"
    assert title["font_size"] == 92 and title["offset_y"] == 0
    assert client.post(f"{API}/podcast-layers", json={"layers": template["layers"]}).json()["layers"] == [label, title]

    own = client.put(f"{API}/{template['id']}", json={
        "name": "Bìa", "layers": _layers(), "podcast_layers": [{"text": "{book_title}", "font_size": 140}]}).json()
    assert own["podcast_custom"] and [layer["font_size"] for layer in own["podcast_layers"]] == [140]


def test_preview_renders_both_frames(client):
    images = {}
    for square in (False, True):
        response = client.post(f"{API}/preview", json={"layers": _layers(), "square": square})
        assert response.status_code == 200, response.text
        images[square] = Image.open(BytesIO(response.content))
    assert images[False].size == overlay_templates.THUMBNAIL_SIZE
    assert images[True].size == (overlay_templates.PODCAST_SIZE,) * 2


def test_preview_ignores_files_outside_the_library(client, tmp_path):
    secret = tmp_path / "secret.png"
    Image.new("RGB", (64, 36), (255, 0, 0)).save(secret)
    response = client.post(f"{API}/preview", json={"layers": _layers(), "background_path": str(secret)})
    assert Image.open(BytesIO(response.content)).convert("RGB").getpixel((640, 300)) != (255, 0, 0)


def test_preview_reports_a_bad_colour(client):
    assert client.post(f"{API}/preview", json={"layers": _layers(text_color="#12")}).status_code == 400


# --- scripts/overlay_template.py -------------------------------------------

def test_checker_accepts_builtin_templates():
    conn = db.connect(":memory:")
    db.init_schema(conn)
    for template in overlay_templates.list_templates(conn):
        assert cli.inspect(template["layers"], square=False) == ([], []), template["name"]


def test_checker_finds_real_problems():
    bad = overlay_templates.clean_layers([
        {"text": "{book_title}", "position": "bottom", "alignment": "right", "font_size": 120, "text_color": "#FFFFFF"},
        {"text": "Tập {episode}", "position": "bottom", "alignment": "right", "font_size": 40,
         "text_color": "#FFFFFF", "box": {"color": "#FFEE88", "opacity": 100}},
    ])
    errors, warnings = cli.inspect(bad, square=False)
    assert any("đè lên chữ lớp 1" in line for line in errors)
    for expected in ("YouTube đè thời lượng", "nằm thẳng trên ảnh nền", "tương phản", "cỡ chữ 40", "thiếu {chapter}"):
        assert any(expected in line for line in warnings), expected


def test_show_output_round_trips():
    conn = db.connect(":memory:")
    db.init_schema(conn)
    for template in overlay_templates.list_templates(conn):
        assert overlay_templates.clean_layers(cli._compact(template["layers"])) == template["layers"]


def test_cli_checks_then_saves(client, tmp_path, capsys):
    draft = tmp_path / "mau.json"
    draft.write_text(json.dumps({"name": "Từ agent", "layers": _layers()}), encoding="utf-8")
    assert cli.main(["check", str(draft)]) == 0
    assert Image.open(tmp_path / "mau.jpg").width == cli.CELL[0]
    assert cli.main(["save", str(draft)]) == 0
    assert _library(client)["templates"][0]["name"] == "Từ agent"

    overlapping = _layers(offset_y=0)
    draft.write_text(json.dumps({"name": "Chồng lớp", "layers": overlapping}), encoding="utf-8")
    assert cli.main(["save", str(draft)]) == 1
    assert "Chưa lưu" in capsys.readouterr().out
    assert len(_library(client)["templates"]) == BUILTIN + 1