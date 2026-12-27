"""Overlay text/logo giữ nguyên tỷ lệ trên ảnh/video có độ phân giải khác nhau."""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageChops

from app import image_overlay
from app.production_defaults import validate_branding_config


def _logo(path: Path) -> str:
    Image.new("RGBA", (100, 50), (255, 40, 40, 255)).save(path, "PNG")
    return str(path)


def _text_rect(size, cfg):
    img = Image.new("RGB", size, (10, 10, 10))
    lines = image_overlay.build_overlay_lines(img, "Xin chào", cfg)
    _, rect = image_overlay.render_overlay_with_rect(img, lines, cfg)
    return rect


_TEXT_CFG = {
    "text": "Xin chào", "font_size": 60, "margin": 40, "line_spacing": 10,
    "position": "top", "alignment": "left", "max_width": 90,
    "box": {"enabled": True, "padding_x": 20, "padding_y": 10, "radius": 8},
    "shadow": {"enabled": True, "offset": 4},
}


def test_text_overlay_scales_with_short_side():
    small = _text_rect((960, 540), _TEXT_CFG)
    large = _text_rect((1920, 1080), _TEXT_CFG)
    assert large[2] / small[2] == pytest.approx(2.0, rel=0.08)
    assert large[3] / small[3] == pytest.approx(2.0, rel=0.08)
    assert large[0] == pytest.approx(small[0] * 2, abs=2)
    assert large[1] == pytest.approx(small[1] * 2, abs=2)


def test_text_overlay_relative_layout_independent_of_quality():
    cfg = {**_TEXT_CFG, "position": "bottom", "alignment": "right",
           "shadow": {"enabled": False, "offset": 0}}
    ratios = []
    for size in ((1280, 720), (3840, 2160)):
        x, y, w, h = _text_rect(size, cfg)
        ratios.append((w / size[0], h / size[1], x / size[0], y / size[1]))
    for a, b in zip(*ratios):
        assert a == pytest.approx(b, rel=0.08)


def _logo_bbox(size, logo_path):
    img = Image.new("RGB", size, (0, 0, 0))
    branding = validate_branding_config({
        "watermark": {"enabled": False},
        "logo": {"enabled": True, "path": logo_path, "position": "top-left",
                 "size": 100, "margin": 20, "opacity": 100},
        "targets": {"thumbnail": True, "podcast": True, "video": True},
    })
    out = image_overlay.apply_branding(img, branding, target="thumbnail")
    return ImageChops.difference(img, out).convert("L").getbbox()


def test_branding_logo_scales_with_image_resolution(tmp_path):
    logo = _logo(tmp_path / "logo.png")
    small = _logo_bbox((960, 540), logo)
    large = _logo_bbox((1920, 1080), logo)
    assert small and large
    assert (large[2] - large[0]) == pytest.approx(2 * (small[2] - small[0]), rel=0.08)
    assert (large[3] - large[1]) == pytest.approx(2 * (small[3] - small[1]), rel=0.08)
    assert large[0] == pytest.approx(small[0] * 2, abs=2)
    assert large[1] == pytest.approx(small[1] * 2, abs=2)


def _watermark_bbox(size):
    img = Image.new("RGB", size, (0, 0, 0))
    branding = validate_branding_config({
        "watermark": {"enabled": True, "text": "Channel", "position": "bottom-right",
                      "font_size": 48, "margin": 24, "opacity": 100, "text_color": "#FFFFFF"},
        "targets": {"thumbnail": True},
    })
    out = image_overlay.apply_branding(img, branding, target="thumbnail")
    return ImageChops.difference(img, out).convert("L").getbbox()


def test_branding_watermark_scales_with_image_resolution():
    small = _watermark_bbox((960, 540))
    large = _watermark_bbox((1920, 1080))
    assert small and large
    assert (large[2] - large[0]) == pytest.approx(2 * (small[2] - small[0]), rel=0.10)
    assert (large[3] - large[1]) == pytest.approx(2 * (small[3] - small[1]), rel=0.10)


def test_video_branding_logo_scales_with_resolution(tmp_path):
    logo = _logo(tmp_path / "logo.png")
    branding = validate_branding_config({
        "logo": {"enabled": True, "path": logo, "position": "top-left",
                 "size": 100, "margin": 20, "opacity": 100},
        "targets": {"video": True},
    })
    small = image_overlay.render_branding_overlay((960, 540), branding, target="video")
    large = image_overlay.render_branding_overlay((1920, 1080), branding, target="video")
    sb, lb = small.getchannel("A").getbbox(), large.getchannel("A").getbbox()
    assert lb[2] - lb[0] == pytest.approx(2 * (sb[2] - sb[0]), rel=0.08)
    assert lb[3] - lb[1] == pytest.approx(2 * (sb[3] - sb[1]), rel=0.08)
    assert lb[0] == pytest.approx(sb[0] * 2, abs=2)
    assert lb[1] == pytest.approx(sb[1] * 2, abs=2)


def test_video_branding_watermark_scales_with_resolution():
    branding = validate_branding_config({
        "watermark": {"enabled": True, "text": "Chan", "font_size": 48, "margin": 20,
                      "opacity": 100, "text_color": "#FFFFFF"},
        "targets": {"video": True},
    })
    small = image_overlay.render_branding_overlay((960, 540), branding, target="video")
    large = image_overlay.render_branding_overlay((1920, 1080), branding, target="video")
    sb, lb = small.getchannel("A").getbbox(), large.getchannel("A").getbbox()
    assert lb[2] - lb[0] == pytest.approx(2 * (sb[2] - sb[0]), rel=0.10)
    assert lb[3] - lb[1] == pytest.approx(2 * (sb[3] - sb[1]), rel=0.10)


def test_moving_watermark_sprite_uses_resolution_scale():
    wm = {"enabled": True, "text": "Watermark", "font_size": 48, "opacity": 100}
    small = image_overlay.render_watermark_sprite(wm, (960, 540))
    large = image_overlay.render_watermark_sprite(wm, (1920, 1080))
    assert small is not None and large is not None
    assert large.width == pytest.approx(2 * small.width, rel=0.05)
    assert large.height == pytest.approx(2 * small.height, rel=0.08)
