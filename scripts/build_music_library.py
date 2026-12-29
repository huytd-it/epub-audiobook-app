"""Chọn và tải nhạc nền cho từng không khí từ Incompetech (Kevin MacLeod, CC BY 4.0).

Lọc theo tag cảm xúc do chính tác giả gắn, rồi chấm bằng CLAP trên nhiều đoạn của bản
nhạc: đúng không khí, không có giọng hát, âm lượng đủ đều để nằm dưới lời đọc.

    .venv-laya/Scripts/python -I scripts/build_music_library.py
rồi nạp bằng scripts/import_sound_library.py (chạy trong .venv).
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from build_sound_library import OUT, RATE, _open, load_clap  # noqa: E402

MUSIC = OUT / "music"
CATALOG_URL = "https://incompetech.com/music/royalty-free/pieces.json"
KEEP, CANDIDATES = 6, 22
# Bản lúc mất hút lúc lấn giọng (dB giữa đoạn to và đoạn nhỏ) thì không làm nền được.
MAX_SPREAD = 12.5
# Mã thể loại của Incompetech: 4 là giai điệu cổ điển ai cũng nhận ra, 7 là nhạc điện tử.
AVOID_GENRES = {"4", "7"}
PER_SERIES = 2
MIN_SECONDS, MAX_SECONDS = 100, 480
# tag cần có (một trong) · tag cấm · mô tả để CLAP chấm
MOODS = {
    "calm": (("Calming", "Relaxed"), ("Dark", "Eerie", "Unnerving", "Intense", "Somber", "Action", "Aggressive", "Suspenseful", "Driving", "Humorous"),
             "calm peaceful gentle ambient background music with soft piano"),
    "happy": (("Humorous", "Bouncy"), ("Dark", "Eerie", "Unnerving", "Somber", "Intense", "Aggressive", "Suspenseful", "Epic"),
              "playful funny lighthearted quirky background music"),
    "sad": (("Somber",), ("Action", "Aggressive", "Humorous", "Bouncy", "Grooving", "Driving", "Eerie"),
            "sad melancholic sorrowful slow piano and strings"),
    "romantic": (("Calming", "Uplifting", "Bright", "Relaxed"), ("Dark", "Eerie", "Unnerving", "Intense", "Action", "Aggressive", "Humorous", "Suspenseful", "Bouncy", "Grooving", "Driving"),
                 "romantic tender love theme with warm strings and piano"),
    "tense": (("Suspenseful", "Unnerving"), ("Humorous", "Bright", "Bouncy", "Uplifting", "Calming", "Grooving"),
              "tense suspenseful thriller underscore building tension"),
    "horror": (("Eerie", "Unnerving"), ("Humorous", "Bright", "Bouncy", "Uplifting", "Calming", "Grooving", "Action"),
               "creepy horror ambient drone, scary dark atmosphere"),
    "action": (("Action", "Aggressive"), ("Humorous", "Calming", "Relaxed", "Bouncy", "Grooving"),
               "intense orchestral action battle music with driving percussion"),
    "epic": (("Epic",), ("Humorous", "Bouncy", "Eerie", "Unnerving", "Grooving", "Relaxed"),
             "epic heroic triumphant orchestral cinematic music"),
    "mystery": (("Mysterious", "Mystical"), ("Humorous", "Bouncy", "Action", "Aggressive", "Grooving", "Bright", "Driving"),
                "mysterious enigmatic ambient music, sense of wonder and secrets"),
}
BAD = ("a person singing with lyrics", "electronic dance music", "rock music with drum kit and electric guitar", "low quality noisy recording")
# Nhạc cụ nổi, chen vào lời đọc hoặc lạc với truyện.
AVOID_INSTRUMENTS = ("vocal", "voice", "banjo", "ukulele", "kazoo", "accordion", "electric guitar", "guitars", "808", "rap", "harmonica", "whistl")


def seconds(length: str) -> int:
    total = 0
    for part in length.split(":"):
        total = total * 60 + int(part)
    return total


def decode_full(path: Path) -> np.ndarray:
    import subprocess

    result = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0", "-ac", "1",
                             "-ar", str(RATE), "-f", "f32le", "-"], capture_output=True, timeout=180)
    return np.frombuffer(result.stdout[:len(result.stdout) // 4 * 4], dtype="<f4")


def track_path(piece: dict) -> Path:
    return MUSIC / "candidates" / piece["filename"].replace("/", "_")


def download(piece: dict) -> None:
    path = track_path(piece)
    if path.is_file():
        return
    try:
        with _open(piece["url"]) as response:
            data = response.read()
    except Exception as exc:  # noqa: BLE001
        print(f"  không tải được {piece['title']}: {exc}", flush=True)
        return
    # Ghi qua file tạm: bản tải dở không được coi là đã có ở lần chạy sau.
    part = path.with_suffix(".part")
    part.write_bytes(data)
    part.replace(path)


def main() -> None:
    (MUSIC / "candidates").mkdir(parents=True, exist_ok=True)
    with _open(CATALOG_URL) as response:
        pieces = json.load(response)
    texts, embed = load_clap([spec[2] for spec in MOODS.values()] + list(BAD))
    names, used, report = list(MOODS), set(), []
    scored: dict[str, tuple] = {}
    ranked: dict[str, list] = {}
    pools: dict[str, list[dict]] = {}
    for mood, (need, ban, _) in MOODS.items():
        pool = []
        for piece in pieces:
            feels = {part.strip() for part in (piece.get("feel") or "").split(",") if part.strip()}
            instruments = (piece.get("instruments") or "").lower()
            if (not feels & set(need) or feels & set(ban) or not MIN_SECONDS <= seconds(piece["length"]) <= MAX_SECONDS
                    or str(piece.get("genre")) in AVOID_GENRES or not instruments
                    or any(word in instruments for word in AVOID_INSTRUMENTS)):
                continue
            # Càng ít tag thừa càng đúng một không khí; bản mới thu âm tốt hơn.
            pool.append((len(feels & set(need)) / len(feels) + (int(piece["uploaded"][:4] or 2005) - 2005) * 0.01, piece))
        pool.sort(key=lambda item: -item[0])
        pools[mood] = [piece for _, piece in pool[:CANDIDATES]]
        print(f"{mood}: {len(pool)} bản hợp tag", flush=True)
    # Incompetech giới hạn tốc độ từng kết nối (~100 KB/s).
    with ThreadPoolExecutor(10) as workers:
        list(workers.map(download, {p["filename"]: p for pool in pools.values() for p in pool}.values()))
    for column, mood in enumerate(MOODS):
        ranked[mood] = []
        for piece in pools[mood]:
            name = piece["filename"]
            path = track_path(piece)
            if name not in scored:
                try:
                    audio = decode_full(path)
                except Exception as exc:  # noqa: BLE001
                    print(f"  bỏ {name}: {exc}", flush=True)
                    continue
                windows = [audio[int(len(audio) * at):int(len(audio) * at) + 10 * RATE] for at in (0.05, 0.25, 0.45, 0.65)]
                similarity = (embed([w for w in windows if len(w) == 10 * RATE]) @ texts.T).mean(0).numpy()
                level = np.sqrt(np.mean(audio[:len(audio) // RATE * RATE].reshape(-1, RATE) ** 2, axis=1)) + 1e-6
                spread = float(np.percentile(20 * np.log10(level), 90) - np.percentile(20 * np.log10(level), 25))
                scored[name] = (similarity, spread)
            similarity, spread = scored[name]
            own, bad = similarity[column], similarity[len(names):].max()
            others = np.delete(similarity[:len(names)], column).max()
            total = float(own + 0.5 * (own - others) - 0.5 * max(0, bad - own + 0.05) - 0.006 * max(0, spread - 9))
            ranked[mood].append((total, piece, path, float(own), spread))
    for mood, rows in ranked.items():
        series: Counter[str] = Counter()
        for total, piece, path, own, spread in sorted(rows, key=lambda row: -row[0]):
            # "SCP-x2x", "Shadowlands 6": các bản cùng loạt nghe na ná nhau.
            family = re.match(r"\W*(\w*)", piece["title"])[1].lower()
            if (piece["filename"] in used or spread > MAX_SPREAD or series[family] == PER_SERIES
                    or sum(item["mood"] == mood for item in report) == KEEP):
                continue
            used.add(piece["filename"])
            series[family] += 1
            report.append({"mood": mood, "title": piece["title"], "file": f"candidates/{path.name}", "license": piece["credit"],
                           "seconds": seconds(piece["length"]), "feel": piece["feel"], "instruments": piece["instruments"],
                           "clap": round(own, 3), "score": round(total, 3), "spread_db": round(spread, 1)})
            print(f"{mood:9} {total:5.2f} clap={own:.2f} dao động={spread:4.1f}dB {piece['title']} [{piece['feel']}]", flush=True)
    (MUSIC / "music.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
