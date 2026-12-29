"""Nền dạng card trên thumbnail, lớp chữ video và danh mục font bundle."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from PIL import Image

from app import font_catalog, image_overlay, video_gen
from app.jobqueue.handlers.patch_video import _card_options
from app.video_config import validate_text_overlays, validate_video_config


# --- card layout ---------------------------------------------------------------

def test_card_layout_is_stable_per_patch_and_varies_between_patches():
    first = video_gen.card_layout("36-100", (70, 80))
    assert first == video_gen.card_layout("36-100", (70, 80))
    others = [video_gen.card_layout(f"36-{pid}", (70, 80)) for pid in range(101, 106)]
    assert any(layout["angle"] != first["angle"] for layout in others)
    assert any(layout["scale"] != first["scale"] for layout in others)


def test_card_layout_respects_width_range_and_tilt_bounds():
    for pid in range(50):
        layout = video_gen.card_layout(f"1-{pid}", (40, 55))
        assert 0.40 <= layout["scale"] <= 0.55
        low, high = video_gen.CARD_ANGLE_RANGE
        assert low <= abs(layout["angle"]) <= high
    assert video_gen.card_layout("1-1", (65, 65))["scale"] == pytest.approx(0.65)


def test_card_layout_places_centre_and_can_disable_tilt():
    layout = video_gen.card_layout("1-2", (60, 60), tilt_enabled=False, position=(25, 75))
    assert layout["angle"] == 0
    assert layout["scale"] == pytest.approx(0.6)
    assert layout["cx"] == pytest.approx(0.25)
    assert layout["cy"] == pytest.approx(0.75)


def test_card_piece_graph_honours_position_and_skips_rotation_when_flat():
    flat = video_gen.card_layout("1-2", (60, 60), tilt_enabled=False, position=(25, 75))
    graph = video_gen._card_piece_graph(1920, 1080, 30, 4, flat)
    assert "rotate=" not in graph
    assert "overlay=x='480-w/2':y='810-h/2'" in graph
    tilted = video_gen.card_layout("1-2", (60, 60), position=(25, 75))
    assert "rotate=a=" in video_gen._card_piece_graph(1920, 1080, 30, 4, tilted)


def _angles(cmds: list[list[str]]) -> list[str]:
    graphs = [cmd[cmd.index("-filter_complex") + 1] for cmd in cmds if "-filter_complex" in cmd]
    return [m for g in graphs for m in re.findall(r"rotate=a=(-?[0-9.]+)", g)[:1]]


def test_sequence_with_base_image_keeps_one_card_for_the_whole_video(tmp_path, monkeypatch):
    backgrounds = []
    for index in range(3):
        path = tmp_path / f"bg{index}.png"
        Image.new("RGB", (64, 36), (index * 60, 0, 0)).save(path)
        backgrounds.append(str(path))
    thumb = tmp_path / "thumb.png"
    Image.new("RGB", (64, 36)).save(thumb)
    cmds: list[list[str]] = []
    monkeypatch.setattr(video_gen, "_probe_duration", lambda path: 12.0)
    monkeypatch.setattr(video_gen, "_run_encoder", lambda cmd, **kw: cmds.append(cmd))
    monkeypatch.setattr(video_gen, "concat_segments", lambda pieces, out, **kw: None)

    video_gen.generate_background_sequence(
        backgrounds, "audio.wav", str(tmp_path / "out.mp4"), resolution=(1920, 1080), fps=30,
        image_duration=4, seed="7-42", base_image=str(thumb), card_width_range=(60, 60))

    pieces = [cmd for cmd in cmds if "-filter_complex" in cmd and str(thumb) in cmd]
    assert len(pieces) == 3
    assert len(set(_angles(pieces))) == 1
    # 60% of 1920 -> 1152 px wide card, same for every piece
    assert all("scale=1152:648" in cmd[cmd.index("-filter_complex") + 1] for cmd in pieces)


def test_sequence_flat_card_at_custom_position(tmp_path, monkeypatch):
    bg = tmp_path / "bg.png"
    Image.new("RGB", (64, 36), (80, 0, 0)).save(bg)
    thumb = tmp_path / "thumb.png"
    Image.new("RGB", (64, 36)).save(thumb)
    cmds: list[list[str]] = []
    monkeypatch.setattr(video_gen, "_probe_duration", lambda path: 4.0)
    monkeypatch.setattr(video_gen, "_run_encoder", lambda cmd, **kw: cmds.append(cmd))
    monkeypatch.setattr(video_gen, "concat_segments", lambda pieces, out, **kw: None)
    video_gen.generate_background_sequence(
        [str(bg)], "audio.wav", str(tmp_path / "out.mp4"), resolution=(1920, 1080), fps=30,
        image_duration=4, seed="7-42", base_image=str(thumb), card_width_range=(60, 60),
        card_tilt_enabled=False, card_position=(25, 75))
    piece = [cmd for cmd in cmds if "-filter_complex" in cmd and str(thumb) in cmd][0]
    graph = piece[piece.index("-filter_complex") + 1]
    assert "rotate=" not in graph
    assert "overlay=x='480-w/2':y='810-h/2'" in graph


def test_sequence_without_base_image_renders_full_frame(tmp_path, monkeypatch):
    path = tmp_path / "bg.png"
    Image.new("RGB", (64, 36)).save(path)
    cmds: list[list[str]] = []
    monkeypatch.setattr(video_gen, "_probe_duration", lambda p: 5.0)
    monkeypatch.setattr(video_gen, "_run_encoder", lambda cmd, **kw: cmds.append(cmd))
    monkeypatch.setattr(video_gen, "concat_segments", lambda pieces, out, **kw: None)
    video_gen.generate_background_sequence(
        [str(path)], "a.wav", str(tmp_path / "o.mp4"), resolution=(1280, 720), fps=30, image_duration=5)
    assert not any("rotate=" in " ".join(cmd) for cmd in cmds)


def test_missing_thumbnail_falls_back_to_full_frame(tmp_path, monkeypatch):
    path = tmp_path / "bg.png"
    Image.new("RGB", (64, 36)).save(path)
    cmds: list[list[str]] = []
    monkeypatch.setattr(video_gen, "_probe_duration", lambda p: 5.0)
    monkeypatch.setattr(video_gen, "_run_encoder", lambda cmd, **kw: cmds.append(cmd))
    monkeypatch.setattr(video_gen, "concat_segments", lambda pieces, out, **kw: None)
    video_gen.generate_background_sequence(
        [str(path)], "a.wav", str(tmp_path / "o.mp4"), resolution=(1280, 720), fps=30,
        image_duration=5, base_image=str(tmp_path / "missing.png"))
    assert not any("rotate=" in " ".join(cmd) for cmd in cmds)


def test_card_options_follow_config(tmp_path):
    thumb = tmp_path / "t.png"
    thumb.write_bytes(b"x")
    assert _card_options({}, str(thumb)) == {}  # snapshot cũ: không có khoá -> tắt
    assert _card_options({"background_card_enabled": True}, None) == {}
    options = _card_options({"background_card_enabled": True, "background_card_width_min": 50,
                             "background_card_width_max": 65}, str(thumb))
    assert options == {"base_image": str(thumb), "card_width_range": (50.0, 65.0),
                       "card_tilt_enabled": True, "card_position": None}
    options = _card_options({"background_card_enabled": True, "background_card_width_min": 50,
                             "background_card_width_max": 65, "background_card_tilt_enabled": False,
                             "background_card_x": 25, "background_card_y": 75}, str(thumb))
    assert options == {"base_image": str(thumb), "card_width_range": (50.0, 65.0),
                       "card_tilt_enabled": False, "card_position": (25.0, 75.0)}


# --- config validation -------------------------------------------------------------

def test_video_config_defaults_enable_card_mode():
    config = validate_video_config({})
    assert config["background_card_enabled"] is True
    assert (config["background_card_width_min"], config["background_card_width_max"]) == (70, 80)
    assert config["background_card_tilt_enabled"] is True
    assert (config["background_card_x"], config["background_card_y"]) == (50, 50)
    assert config["video_text_overlays"] == []


@pytest.mark.parametrize("patch", [
    {"background_card_width_min": 90, "background_card_width_max": 80},
    {"background_card_width_min": 10},
    {"background_card_width_max": 120},
    {"background_card_enabled": "yes"},
    {"background_card_tilt_enabled": "no"},
    {"background_card_x": 101},
    {"background_card_y": -1},
])
def test_video_config_rejects_bad_card_settings(patch):
    with pytest.raises(ValueError):
        validate_video_config(patch)


def test_text_overlays_fill_defaults_and_drop_unknown_keys():
    [layer] = validate_text_overlays([{"text": "Xin chào", "font_size": 60, "hack": 1}])
    assert layer["text"] == "Xin chào" and layer["font_size"] == 60
    assert "hack" not in layer and layer["align"] == "center"


@pytest.mark.parametrize("layer", [
    {"color": "red"}, {"align": "top"}, {"font_size": 500}, {"x": -1}, {"text": "x" * 301},
])
def test_text_overlays_reject_invalid_values(layer):
    with pytest.raises(ValueError):
        validate_text_overlays([layer])


def test_text_overlays_limit_layer_count():
    with pytest.raises(ValueError):
        validate_text_overlays([{}] * 7)


# --- text overlay rendering ----------------------------------------------------------

class _Book:
    id = 1
    title = "Tên Truyện"


def test_render_video_text_overlays_draws_near_anchor():
    layers = validate_text_overlays([{"text": "{book_title}", "x": 50, "y": 10, "font_size": 60}])
    img = image_overlay.render_video_text_overlays((1920, 1080), layers, _Book())
    assert img is not None and img.size == (1920, 1080) and img.mode == "RGBA"
    bbox = img.getchannel("A").getbbox()
    assert bbox is not None
    left, top, right, bottom = bbox
    assert top < 108 * 1.6 and bottom > 108 * 0.4  # quanh y = 10%
    assert abs((left + right) / 2 - 960) < 40       # căn giữa theo x = 50%


def test_render_video_text_overlays_skips_disabled_and_empty():
    layers = validate_text_overlays([{"enabled": False}, {"text": "   "}])
    assert image_overlay.render_video_text_overlays((1280, 720), layers, _Book()) is None


def test_patch_placeholders_are_blank_without_patch():
    layers = validate_text_overlays([{"text": "{patch_name}"}])
    assert image_overlay.render_video_text_overlays((1280, 720), layers, _Book()) is None


def test_save_video_branding_writes_text_layer_without_branding(tmp_path):
    layers = validate_text_overlays([{"text": "Hello"}])
    out = image_overlay.save_video_branding((1280, 720), None, tmp_path / "b.png",
                                            text_overlays=layers, book=_Book())
    assert out and Image.open(out).getchannel("A").getbbox() is not None
    assert image_overlay.save_video_branding((1280, 720), None, tmp_path / "c.png") is None


# --- font catalog --------------------------------------------------------------------

def test_bundled_fonts_expose_family_names_for_libass():
    families = font_catalog.bundled_families()
    assert "Be Vietnam Pro" in families and "Montserrat" in families
    fonts = {font["file"]: font for font in font_catalog.bundled_fonts()}
    assert fonts["Montserrat-Black.ttf"]["weight"] == 900
    assert fonts["BeVietnamPro-Black.ttf"]["weight"] == 900  # family "Be Vietnam Pro Black"


def test_bundled_font_file_blocks_path_escape():
    assert font_catalog.bundled_font_file("Montserrat-Bold.ttf") is not None
    assert font_catalog.bundled_font_file("../../app/main.py") is None
    assert font_catalog.bundled_font_file("missing.ttf") is None


def test_subtitle_fontsdir_points_at_bundled_fonts():
    assert Path(video_gen._SUBTITLE_FONTS_DIR) == font_catalog.BUNDLED_FONT_DIR


# --- nền card là ảnh gốc sạch ----------------------------------------------------------

def _backdrop_fixture(tmp_path, monkeypatch):
    from types import SimpleNamespace

    default = tmp_path / "default.png"
    art = tmp_path / "art.png"
    for path in (default, art):
        Image.new("RGB", (320, 180), (10, 20, 30)).save(path)
    monkeypatch.setattr(image_overlay.settings, "default_background_image", str(default))
    monkeypatch.setattr(image_overlay.settings, "data_root", str(tmp_path / "data"))
    book = SimpleNamespace(id=5, title="Truyện", background_image_path=str(art), overlay_config=None)
    patch = SimpleNamespace(id=9, patch_index=0, image_path=None, name="Tập 1",
                            chapter_start=0, chapter_end=4)
    return book, patch, art, default


def test_clean_backdrop_uses_source_artwork_not_the_thumbnail(tmp_path, monkeypatch):
    book, patch, art, default = _backdrop_fixture(tmp_path, monkeypatch)
    assert image_overlay.clean_backdrop(book, patch) == str(art)
    own = tmp_path / "own.png"
    Image.new("RGB", (32, 18)).save(own)
    patch.image_path = str(own)
    assert image_overlay.clean_backdrop(book, patch) == str(own)
    patch.image_path, book.background_image_path = None, str(tmp_path / "gone.png")
    assert image_overlay.clean_backdrop(book, patch) == str(default)


def test_clean_backdrop_skips_video_files(tmp_path, monkeypatch):
    book, patch, art, _ = _backdrop_fixture(tmp_path, monkeypatch)
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    patch.image_path = str(clip)
    assert image_overlay.clean_backdrop(book, patch) == str(art)


def test_card_backdrop_only_adds_the_opt_in_narrator_credit(tmp_path, monkeypatch):
    book, patch, art, _ = _backdrop_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(image_overlay, "resolve_narrator_credit", lambda *a: "Giọng đọc: An")
    assert image_overlay.card_backdrop(book, patch, {}) == str(art)
    out = image_overlay.card_backdrop(book, patch, {"narrator_credit_enabled": True})
    assert out != str(art) and Path(out).is_file()
    # Không đụng tới thumbnail của tập.
    assert not image_overlay.get_patch_overlay_path(book.id, patch.patch_index).exists()
