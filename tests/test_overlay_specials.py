# -*- coding: utf-8 -*-
"""Kiểm tra 4 tính năng vẽ mới của overlay: gradient, viền box, glow, chữ dọc."""
from PIL import Image, ImageDraw
from app import image_overlay as io


def _base(**over):
    cfg = {
        "text": "TEST", "position": "bottom", "alignment": "center",
        "font_size": 99, "font_path": "", "text_color": "#FFFFFF",
        "text_transform": "uppercase", "line_spacing": 3, "max_width": 86,
        "stroke_width": 0, "stroke_color": "#000000", "margin": 72,
        "offset_x": 0, "offset_y": 0,
        "shadow": {"enabled": True, "color": "#7C2D12", "offset": 9},
        "box": {"enabled": True, "color": "#DC2626", "opacity": 100,
                "padding_x": 54, "padding_y": 27, "radius": 30,
                "gradient": {"stops": ["#DC2626", "#F97316", "#FACC15"]}},
        "glow": {"blur": 0, "color": "#FF8A3D"},
        "vertical": False, "max_height": 72,
    }
    cfg.update(over)
    return cfg


def test_gradient_box_draws():
    img = Image.new("RGB", (1280, 720), (32, 48, 64))
    x0, y0, w, h = io._draw_text_block(img, ImageDraw.Draw(img), ["TEST"], _base(), (255, 255, 255))
    assert w > 100 and h > 60
    # góc phải của box phải gần màu vàng cuối gradient hơn màu nền gốc
    px = img.getpixel((x0 + w - 8, y0 + h // 2))
    assert px[0] > 180 and px[1] > 120, px


def test_box_border_and_inner_draw():
    img = Image.new("RGB", (1280, 720), (32, 48, 64))
    cfg = _base(box={"enabled": True, "color": "#100B0A", "opacity": 90,
                     "padding_x": 72, "padding_y": 36, "radius": 6,
                     "border": {"width": 5, "color": "#D8A84E"},
                     "inner": {"width": 3, "color": "#D8A84E", "gap": 12}},
                shadow={"enabled": False, "color": "#000000", "offset": 0})
    x0, y0, w, h = io._draw_text_block(img, ImageDraw.Draw(img), ["TEST"], cfg, (243, 208, 138))
    assert w > 150
    px = img.getpixel((x0 + 2, y0 + h // 2))
    assert px[0] > 120 and px[1] > 80, px


def test_glow_shadow_draws():
    img = Image.new("RGB", (1280, 720), (32, 48, 64))
    before = list(img.getdata())
    cfg = _base(position="center",
                box={"enabled": False, "color": "#000000", "opacity": 0, "padding_x": 0, "padding_y": 0, "radius": 0},
                shadow={"enabled": False, "color": "#000000", "offset": 0},
                glow={"blur": 42, "color": "#FF8A3D", "color2": "#FF5A2A"},
                stroke_width=5, stroke_color="#FF8A3D")
    x0, y0, w, h = io._draw_text_block(img, ImageDraw.Draw(img), ["TEST"], cfg, (255, 247, 230))
    after = list(img.getdata())
    changed = sum(1 for a, b in zip(before, after) if a != b)
    assert changed > 500


def test_vertical_text_draws():
    img = Image.new("RGB", (1280, 720), (32, 48, 64))
    cfg = _base(position="center", alignment="right", vertical=True, max_height=72,
                box={"enabled": True, "color": "#F4E8D0", "opacity": 95,
                     "padding_x": 33, "padding_y": 54, "radius": 6},
                shadow={"enabled": False, "color": "#000000", "offset": 0},
                glow={"blur": 0, "color": "#FF8A3D"})
    x0, y0, w, h = io._draw_text_block(img, ImageDraw.Draw(img), ["TEST"], cfg, (43, 29, 18))
    # Chữ dọc: hộp cao hơn rộng (khung dọc ở mép phải)
    assert h > w, (w, h)
    assert x0 + w <= 1280 and y0 >= 0


def _dark_pixels(img, box):
    return sum(1 for p in img.crop(box).convert("L").getdata() if p < 90)


def test_vertical_text_is_drawn_inside_its_box():
    """Hồi quy: chữ dọc từng bị cắt mất, chỉ còn khung nền trống."""
    img = Image.new("RGB", (1920, 1080), (255, 255, 255))
    cfg = _base(position="center", alignment="right", vertical=True, max_height=72, font_size=86,
                box={"enabled": True, "color": "#F4E8D0", "opacity": 100,
                     "padding_x": 30, "padding_y": 48, "radius": 0},
                shadow={"enabled": False, "color": "#000000", "offset": 0})
    lines = io.build_overlay_lines(img, "Văn Minh Sụp Đổ, Thượng Cổ Kỷ Nguyên Tái Hiện", cfg)
    x0, y0, w, h = io._draw_text_block(img, ImageDraw.Draw(img), lines, cfg, (43, 29, 18))
    assert len(lines) > 1, "tên dài phải xuống dòng theo chiều cao ảnh"
    assert 0 <= y0 and y0 + h <= 1080
    inside = _dark_pixels(img, (x0, y0, x0 + w, y0 + h))
    assert inside > 2000
    assert _dark_pixels(img, (0, 0, 1920, 1080)) == inside, "chữ không được tràn ra ngoài khung"


def test_saved_gradient_survives_being_saved_again():
    import json

    layer = {"text": "x", "box": {"enabled": True, "gradient": {"stops": ["#DC2626", "#FACC15"]}}}
    once = io.overlay_cfg_from_values({"overlays_json": json.dumps([layer])})["overlays"]
    twice = io.overlay_cfg_from_values({"overlays_json": json.dumps(once)})["overlays"]
    assert once[0]["box"]["gradient_stops"] == ["#DC2626", "#FACC15"]
    assert twice == once
