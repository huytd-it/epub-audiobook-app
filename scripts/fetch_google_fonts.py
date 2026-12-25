"""Tải font Google Fonts (có subset tiếng Việt) vào frontend/public/fonts.

Dùng CSS API v2 với User-Agent cũ để Google trả file TrueType tĩnh đầy đủ
(không chia unicode-range), mỗi weight một file. Chạy lại an toàn: file đã có
được bỏ qua. Font Google phát hành theo SIL OFL / Apache 2.0.

    python scripts/fetch_google_fonts.py
"""
from __future__ import annotations

import re
import sys
import urllib.request
from pathlib import Path

FONT_DIR = Path(__file__).resolve().parent.parent / "frontend" / "public" / "fonts"
# (family, weights) - chỉ chọn font có subset "vietnamese" trên Google Fonts.
FAMILIES: list[tuple[str, tuple[int, ...]]] = [
    ("Be Vietnam Pro", (400, 700, 900)),
    ("Roboto", (400, 700, 900)),
    ("Roboto Condensed", (400, 700)),
    ("Roboto Slab", (400, 700)),
    ("Noto Sans", (400, 700)),
    ("Noto Serif", (400, 700)),
    ("Inter", (400, 700, 900)),
    ("Montserrat", (400, 700, 900)),
    ("Lexend", (400, 700)),
    ("Nunito", (400, 800)),
    ("Open Sans", (400, 700)),
    ("Mulish", (400, 800)),
    ("Quicksand", (500, 700)),
    ("Josefin Sans", (400, 700)),
    ("Raleway", (400, 800)),
    ("Oswald", (400, 700)),
    ("Anton", (400,)),
    ("Barlow", (400, 700)),
    ("Barlow Condensed", (600, 800)),
    ("Saira Condensed", (600, 800)),
    ("Chakra Petch", (500, 700)),
    ("Paytone One", (400,)),
    ("Baloo 2", (500, 800)),
    ("Comfortaa", (400, 700)),
    ("Lora", (400, 700)),
    ("Merriweather", (400, 900)),
    ("Playfair Display", (400, 700, 900)),
    ("EB Garamond", (400, 700)),
    ("Cormorant Garamond", (500, 700)),
    ("Alegreya", (400, 800)),
    ("Source Serif 4", (400, 700)),
    ("Dancing Script", (400, 700)),
    ("Lobster", (400,)),
    ("Pattaya", (400,)),
    ("Charm", (400, 700)),
    ("Itim", (400,)),
    ("Patrick Hand", (400,)),
    ("Bungee", (400,)),
    ("Bangers", (400,)),
    ("Sedgwick Ave Display", (400,)),
]
WEIGHT_NAMES = {100: "Thin", 200: "ExtraLight", 300: "Light", 400: "Regular", 500: "Medium",
                600: "SemiBold", 700: "Bold", 800: "ExtraBold", 900: "Black"}
# UA không phải trình duyệt -> Google trả một file .ttf đầy đủ ký tự (không chia
# unicode-range theo subset như khi trả woff2 cho trình duyệt).
USER_AGENT = "Wget/1.21"


def _get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def fetch(family: str, weight: int) -> Path | None:
    name = family.replace(" ", "")
    target = FONT_DIR / f"{name}-{WEIGHT_NAMES[weight]}.ttf"
    if target.is_file() and target.stat().st_size > 0:
        return target
    css_url = ("https://fonts.googleapis.com/css2?family="
               f"{family.replace(' ', '+')}:wght@{weight}")
    try:
        css = _get(css_url).decode("utf-8")
    except Exception as exc:  # noqa: BLE001 - báo và đi tiếp với font khác
        print(f"  ! {family} {weight}: {exc}", file=sys.stderr)
        return None
    urls = re.findall(r"url\((https://fonts\.gstatic\.com/[^)]+\.ttf)\)", css)
    if not urls:
        print(f"  ! {family} {weight}: không có file ttf", file=sys.stderr)
        return None
    target.write_bytes(_get(urls[0]))
    return target


def main() -> int:
    FONT_DIR.mkdir(parents=True, exist_ok=True)
    count = 0
    for family, weights in FAMILIES:
        for weight in weights:
            path = fetch(family, weight)
            if path:
                count += 1
                print(f"  ok {path.name}")
    print(f"{count} font trong {FONT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())