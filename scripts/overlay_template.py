"""Thiết kế mẫu lớp chữ thumbnail từ dòng lệnh, dùng bởi skill overlay-template-design.

    python scripts/overlay_template.py list                 danh sách mẫu đang có
    python scripts/overlay_template.py gallery -o out.jpg   ảnh tổng hợp mọi mẫu
    python scripts/overlay_template.py fonts                font bundle, đủ dấu tiếng Việt
    python scripts/overlay_template.py show 5               in mẫu dạng JSON để sửa tiếp
    python scripts/overlay_template.py check mau.json       vẽ thử và soát lỗi
    python scripts/overlay_template.py save mau.json        thêm mẫu (--id 5: ghi đè mẫu 5)

Mẫu ghi thẳng vào DB của app, backend không cần chạy.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageStat  # noqa: E402

from app import db, font_catalog, image_overlay, overlay_templates as templates  # noqa: E402
from app.config import settings  # noqa: E402

SHORT_TITLE = "Kiếm Lai"
LONG_TITLE = "Xuyên Thành Phản Diện, Ta Bị Nữ Chính Nghe Được Tiếng Lòng"
# Góc dưới phải mà YouTube đè thời lượng video lên (dạng 10:23:45), theo tỷ lệ khung.
BADGE_ZONE = (0.83, 0.88)
OVERLAP_TOLERANCE = 4
CELL = (640, 360)
FEED_SIZE = (168, 94)  # cỡ thumbnail ở cột đề xuất của YouTube


def _connect():
    conn = db.connect(settings.db_path)
    templates.init_schema(conn)
    return conn


def _read(path: str) -> dict:
    """Đọc và kiểm tra file mẫu. ``podcast_layers`` luôn có, kể cả khi suy từ thumbnail."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise templates.TemplateError(f"Không đọc được {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise templates.TemplateError("File mẫu phải là một object JSON")
    unknown = set(raw) - {"name", "tone", "layers", "podcast_layers"}
    if unknown:
        raise templates.TemplateError(f"Không có trường {', '.join(sorted(unknown))}")
    layers = templates.clean_layers(raw.get("layers"))
    custom = raw.get("podcast_layers")
    return {
        "name": raw.get("name") or "", "tone": raw.get("tone") or "", "layers": layers, "custom": custom,
        "podcast_layers": templates.podcast_layers_from(layers) if custom is None
        else templates.clean_layers(custom, "Lớp bìa podcast"),
    }


# --- Soát lỗi --------------------------------------------------------------

def _luminance(color: str) -> float:
    channels = [value / 255 for value in image_overlay._hex_to_rgb(color)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(first: str, second: str) -> float:
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _legibility_warning(layer: dict) -> str | None:
    """Chữ phải tách khỏi nền bằng khung đủ đặc, hoặc bằng viền/bóng tương phản."""
    text, box, shadow = layer["text_color"], layer["box"], layer["shadow"]
    outlines = [layer["stroke_color"]] if layer["stroke_width"] >= 4 else []
    if shadow["enabled"] and shadow["offset"] >= 4:
        outlines.append(shadow["color"])
    if any(_contrast(text, color) >= 3 for color in outlines):
        return None
    if not box["enabled"] or box["opacity"] < 60:
        return "chữ nằm thẳng trên ảnh nền, cần khung nền hoặc viền chữ từ 4px có màu tương phản"
    ratio = min(_contrast(text, color) for color in box["gradient_stops"] or [box["color"]])
    return f"tương phản chữ với khung nền chỉ {ratio:.1f}:1, cần từ 3:1" if ratio < 3 else None


def _text_area(rect: tuple[int, int, int, int], layer: dict, scale: float) -> tuple[int, int, int, int]:
    """Phần chữ của khối, bỏ khoảng đệm khung nền: nhãn đè lên viền khung vẫn đọc được."""
    x, y, w, h = rect
    box = layer["box"]
    pad_x, pad_y = (round(box[key] * scale) if box["enabled"] else 0 for key in ("padding_x", "padding_y"))
    return x + pad_x, y + pad_y, w - 2 * pad_x, h - 2 * pad_y


def inspect(layers: list[dict], *, square: bool) -> tuple[list[str], list[str]]:
    """(lỗi, cảnh báo) của một bộ lớp, đo trên ảnh thật với tên sách ngắn và dài."""
    where = "Bìa podcast" if square else "Thumbnail"
    errors: list[str] = []
    warnings: list[str] = []
    for title in (SHORT_TITLE, LONG_TITLE):
        image, rects = templates.render_sample(layers, square=square, book_title=title)
        width, height = image.size
        scale = image_overlay.overlay_scale(image.size)
        texts = [_text_area(rect, layer, scale) for rect, layer in zip(rects, layers)]
        case = f"{where}, tên {'ngắn' if title == SHORT_TITLE else 'dài'}"
        for index, ((_, _, w, h), (tx, ty, tw, th)) in enumerate(zip(rects, texts), 1):
            if w > width or h > height:
                errors.append(f"{case}: lớp {index} tràn khung ({w}x{h} trên {width}x{height})")
            if not square and tx + tw > width * BADGE_ZONE[0] and ty + th > height * BADGE_ZONE[1]:
                warnings.append(f"{case}: chữ lớp {index} lấn góc dưới phải, YouTube đè thời lượng lên đó")
        # Lớp sau vẽ đè lên lớp trước: cả khối của nó không được phủ lên chữ của lớp trước.
        for first, second in combinations(range(len(rects)), 2):
            a, b = texts[first], rects[second]
            across = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
            down = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
            if across > OVERLAP_TOLERANCE and down > OVERLAP_TOLERANCE:
                errors.append(f"{case}: lớp {second + 1} đè lên chữ lớp {first + 1} ({across}x{down}px)")
        covered = sum(w * h for _, _, w, h in rects) / (width * height)
        if covered > (0.7 if square else 0.6):
            warnings.append(f"{case}: chữ che {covered:.0%} ảnh nền")
    for index, layer in enumerate(layers, 1):
        problem = _legibility_warning(layer)
        if problem:
            warnings.append(f"{where}, lớp {index}: {problem}")
        smallest = (70 if square else 80) if "{book_title}" in layer["text"] else 50
        if layer["font_size"] < smallest:
            warnings.append(f"{where}, lớp {index}: cỡ chữ {layer['font_size']} khó đọc trên điện thoại, nên từ {smallest}")
    text = " ".join(layer["text"] for layer in layers)
    if square:
        if any(key in text for key in ("{episode}", "{chapter", "{patch_")):
            warnings.append("Bìa podcast: bìa đại diện cả sách, không dùng số tập hay số chương")
        if "{book_title}" not in text:
            warnings.append("Bìa podcast: thiếu {book_title}")
    else:
        warnings += [f"Thumbnail: thiếu {{{key}}}" for key in ("episode", "book_title", "chapter")
                     if "{" + key not in text]
    return list(dict.fromkeys(errors)), list(dict.fromkeys(warnings))


# --- Ảnh tổng hợp ----------------------------------------------------------

def _sample_backgrounds() -> list[Path]:
    """Ảnh sáng nhất, trung bình và tối nhất trong thư viện: chữ phải đọc được trên cả ba."""
    folder = Path(settings.data_root) / "backgrounds"
    files = sorted(p for p in folder.glob("*") if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"})
    measured = []
    for path in files[::max(1, len(files) // 24)]:
        try:
            with Image.open(path) as image:
                image.draft("L", (64, 64))
                measured.append((ImageStat.Stat(image.convert("L")).mean[0], path))
        except OSError:
            continue
    if not measured:
        return [Path(settings.default_background_image)]
    measured.sort(reverse=True)
    return list(dict.fromkeys(measured[index][1] for index in (0, len(measured) // 2, -1)))


def _check_sheet(template: dict, backgrounds: list[Path], titles: tuple[str, str], out: Path) -> None:
    """Mỗi cột một ảnh nền: tên ngắn, tên dài, hai bìa podcast, rồi cỡ nhỏ như trên YouTube."""
    square = (CELL[0] // 2, CELL[0] // 2)
    sheet = Image.new("RGB", (CELL[0] * len(backgrounds), CELL[1] * 2 + square[1] + FEED_SIZE[1] + 16), "#202020")
    for column, background in enumerate(backgrounds):
        left = column * CELL[0]
        for row, title in enumerate(titles):
            image, _ = templates.render_sample(template["layers"], background=background, book_title=title)
            sheet.paste(image.resize(CELL, Image.LANCZOS), (left, row * CELL[1]))
            sheet.paste(image.resize(FEED_SIZE, Image.LANCZOS),
                        (left + 8 + row * (FEED_SIZE[0] + 8), CELL[1] * 2 + square[1] + 8))
            cover, _ = templates.render_sample(
                template["podcast_layers"], square=True, background=background, book_title=title)
            sheet.paste(cover.resize(square, Image.LANCZOS), (left + row * square[0], CELL[1] * 2))
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, quality=88)


def _gallery_sheet(items: list[dict], out: Path) -> None:
    columns, cell, label = 4, (400, 225), 24
    rows = -(-len(items) // columns)
    sheet = Image.new("RGB", (columns * cell[0], rows * (cell[1] + label)), "#202020")
    draw = ImageDraw.Draw(sheet)
    font = image_overlay._load_font(None, 15)
    backgrounds = _sample_backgrounds()
    background = backgrounds[len(backgrounds) // 2]
    for index, item in enumerate(items):
        x, y = index % columns * cell[0], index // columns * (cell[1] + label)
        image, _ = templates.render_sample(item["layers"], background=background)
        sheet.paste(image.resize(cell, Image.LANCZOS), (x, y))
        draw.text((x + 6, y + cell[1] + 2), f"{item['id']}. {item['name']}", font=font, fill="#FFFFFF")
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, quality=88)


# --- Lệnh ------------------------------------------------------------------

def _compact(layers: list[dict]) -> list[dict]:
    """Bỏ các giá trị trùng mặc định; đọc lại cho ra đúng lớp ban đầu."""
    default = templates.normalize_layers([{"box": {}, "shadow": {}}], {})[0]
    compact = []
    for layer in layers:
        item = {key: value for key, value in layer.items()
                if key in ("text", "position", "alignment", "font_size", "text_color") or value != default[key]}
        item["font_path"] = templates._portable_font(layer["font_path"])
        for key in ("box", "shadow"):
            item.pop(key, None)
            if layer[key]["enabled"]:
                item[key] = {name: value for name, value in layer[key].items()
                             if name == "color" or value != default[key][name]}
        compact.append(item)
    return compact


def cmd_list(args) -> int:
    for item in templates.list_templates(_connect()):
        kind = "gốc" if item["builtin"] else "tự tạo"
        print(f"{item['id']:>4}  {item['name']}  [{kind}]  {item['tone']}")
    return 0


def cmd_gallery(args) -> int:
    _gallery_sheet(templates.list_templates(_connect()), Path(args.out))
    print(f"Đã vẽ {args.out}")
    return 0


def cmd_fonts(args) -> int:
    usable = {font["path"] for font in image_overlay.list_overlay_fonts()}
    for font in font_catalog.bundled_fonts():
        if font["path"] in usable:
            print(f"{font['file']}  ({font['name']}, {font['weight']})")
    return 0


def cmd_show(args) -> int:
    item = templates.get_template(_connect(), args.id)
    if item is None:
        raise templates.TemplateError(f"Không có mẫu id {args.id}")
    print(json.dumps({
        "name": item["name"], "tone": item["tone"], "layers": _compact(item["layers"]),
        "podcast_layers": _compact(item["podcast_layers"]) if item["podcast_custom"] else None,
    }, ensure_ascii=False, indent=2))
    return 0


def _report(template: dict) -> bool:
    """In kết quả soát; True khi không có lỗi."""
    failed = False
    for square, key in ((False, "layers"), (True, "podcast_layers")):
        errors, warnings = inspect(template[key], square=square)
        failed |= bool(errors)
        for line in errors:
            print(f"LỖI       {line}")
        for line in warnings:
            print(f"CẢNH BÁO  {line}")
    return not failed


def cmd_check(args) -> int:
    template = _read(args.file)
    passed = _report(template)
    out = Path(args.out) if args.out else Path(args.file).with_suffix(".jpg")
    backgrounds = [Path(image_overlay.resolve_media_path(path)) for path in args.background] or _sample_backgrounds()
    _check_sheet(template, backgrounds, (SHORT_TITLE, args.title), out)
    print(f"{'Không có lỗi' if passed else 'Còn lỗi phải sửa'}. Ảnh thử: {out}")
    return 0 if passed else 1


def cmd_save(args) -> int:
    template = _read(args.file)
    if not _report(template):
        print("Chưa lưu: sửa các lỗi trên trước.")
        return 1
    try:
        saved = templates.save_template(
            _connect(), name=template["name"], tone=template["tone"], layers=template["layers"],
            podcast_layers=template["custom"], template_id=args.id)
    except LookupError as exc:
        raise templates.TemplateError(f"Không có mẫu id {args.id}") from exc
    print(f'Đã lưu mẫu "{saved["name"]}" (id {saved["id"]}), xem ở /overlay-templates/{saved["id"]}')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Thiết kế mẫu lớp chữ thumbnail")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="danh sách mẫu").set_defaults(run=cmd_list)
    gallery = commands.add_parser("gallery", help="ảnh tổng hợp mọi mẫu")
    gallery.add_argument("-o", "--out", required=True)
    gallery.set_defaults(run=cmd_gallery)
    commands.add_parser("fonts", help="font dùng được").set_defaults(run=cmd_fonts)
    show = commands.add_parser("show", help="in một mẫu dạng JSON")
    show.add_argument("id", type=int)
    show.set_defaults(run=cmd_show)
    check = commands.add_parser("check", help="vẽ thử và soát lỗi")
    check.add_argument("file")
    check.add_argument("-o", "--out", help="mặc định: cạnh file mẫu, đuôi .jpg")
    check.add_argument("-b", "--background", action="append", default=[], help="ảnh nền thử, lặp lại được")
    check.add_argument("--title", default=LONG_TITLE, help="tên sách dài để thử")
    check.set_defaults(run=cmd_check)
    save = commands.add_parser("save", help="lưu mẫu vào app")
    save.add_argument("file")
    save.add_argument("--id", type=int, help="ghi đè mẫu này thay vì thêm mới")
    save.set_defaults(run=cmd_save)
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except templates.TemplateError as exc:
        print(f"LỖI       {exc}")
        return 1


if __name__ == "__main__":
    # Cấu hình (.env, data/) tính theo thư mục gốc của dự án.
    os.chdir(ROOT)
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())