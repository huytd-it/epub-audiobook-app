"""Chỉnh bước đổi điểm model thành cảnh nhạc (app/scene_music.py) trên các chương liền mạch.

    .venv/Scripts/python scripts/scene_model/tune_scenes.py sample   # -> data/scene_model/scenes.jsonl
    (gắn nhãn như mood.jsonl, ghi vào scenes.labels.jsonl)
    .venv/Scripts/python scripts/scene_model/tune_scenes.py tune

Kiểm tra chéo theo sách trên sách val và test (không sách nào có trong tập train). Điểm tính theo giây nghe: đúng không khí
+1, đúng lựa chọn thứ hai +0,6, sai không khí -0,7, có nhạc ở chỗ trung tính -1, im lặng 0.
"""
from __future__ import annotations

import argparse
import itertools
import json
import random
import sqlite3
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app import scene_model, scene_music  # noqa: E402
from app.config import settings  # noqa: E402
from sample import TEST_BOOKS, VAL_BOOKS, chapter_plan, split_of  # noqa: E402

DATA = Path(settings.data_root) / "scene_model"
MOODS = list(scene_model.MOODS)
CHARS_PER_SECOND = 16.0


def sample(per_split: int) -> None:
    rng = random.Random(4)
    con = sqlite3.connect(f"file:{Path(settings.db_path).as_posix()}?mode=ro", uri=True)
    rows = []
    for books in (sorted(VAL_BOOKS), sorted(TEST_BOOKS)):
        for number in range(per_split):
            book = books[number % len(books)]
            ids = [r[0] for r in con.execute(
                "SELECT id FROM chapter WHERE book_id = ? AND is_excluded = 0 AND char_count BETWEEN 5000 AND 16000", (book,))]
            chapter = rng.choice(ids)
            plan = chapter_plan(con.execute("SELECT text FROM chapter WHERE id = ?", (chapter,)).fetchone()[0])
            rows += [{"id": f"s{chapter}-{i}", "chapter": chapter, "book": book, "split": split_of(book), "chunk": item["text"],
                      "text": scene_model.mood_passage(plan, i)} for i, item in enumerate(plan)]
    (DATA / "scenes.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(len(rows), "đoạn,", len({r["chapter"] for r in rows}), "chương")


def value(chosen: str, label: dict) -> float:
    if chosen == "none":
        return 0.0
    if chosen == label["mood"]:
        return 1.0
    if chosen == label["alt"]:
        return 0.6
    return -1.0 if label["mood"] == "none" else -0.7


def judge(chapters: list[dict]) -> dict:
    total = scenic = played = right = neutral = gain = 0.0
    for mood, label, start, end in (row for chapter in chapters for row in _played(chapter)):
        seconds = end - start
        total += seconds
        scenic += seconds * (label["mood"] != "none")
        gain += seconds * value(mood, label)
        if mood != "none":
            played += seconds
            right += seconds * (mood in (label["mood"], label["alt"]))
            neutral += seconds * (label["mood"] == "none")
    return {name: round(float(number), 3) for name, number in {
        "diem": gain / max(scenic, 1), "phu": played / total, "canh_that": scenic / total,
        "dung": right / max(played, 1), "nhac_o_doan_trung_tinh": neutral / max(played, 1)}.items()}


def _played(chapter: dict):
    scenes = scene_music.find_scenes(chapter["plan"], chapter["scores"], chapter["starts"], chapter["ends"])
    for label, start, end in zip(chapter["labels"], chapter["starts"], chapter["ends"]):
        yield next((mood for low, high, mood in scenes if low <= start < high), "none"), label, start, end


def load() -> dict[str, list[dict]]:
    labels = {r["id"]: r for r in map(json.loads, (DATA / "scenes.labels.jsonl").read_text(encoding="utf-8").splitlines())}
    grouped: dict[int, list[dict]] = {}
    for row in map(json.loads, (DATA / "scenes.jsonl").read_text(encoding="utf-8").splitlines()):
        grouped.setdefault(row["chapter"], []).append(row)
    out: dict[str, list[dict]] = {"val": [], "test": []}
    cache = DATA / "scenes.npz"
    known = dict(np.load(cache)) if cache.is_file() else {}
    for chapter, rows in grouped.items():
        plan = [{"text": r["chunk"], "is_chapter_start": i == 0} for i, r in enumerate(rows)]
        if str(chapter) not in known:
            known[str(chapter)] = scene_music.mood_scores(plan)
        ends = list(np.cumsum([max(1.0, len(r["chunk"]) / CHARS_PER_SECOND) for r in rows]))
        out[rows[0]["split"]].append({"plan": plan, "scores": known[str(chapter)], "starts": [0.0, *ends[:-1]], "ends": ends, "book": rows[0]["book"],
                                      "labels": [labels[r["id"]] for r in rows]})
    np.savez(cache, **known)
    return out


NAMES = ("_SWITCH_COST", "_NEUTRAL_BIAS", "_MIN_MOOD", "_MAX_NEUTRAL")
GRID = ((1.5, 2.2, 3.0, 4.0, 5.0), (-0.3, 0.0, 0.2, 0.35, 0.5, 0.7), (0.0, 0.2, 0.25, 0.3, 0.35, 0.42), (0.2, 0.3, 0.4, 0.5, 1.0))


def use(choice) -> None:
    for name, item in zip(NAMES, choice):
        setattr(scene_music, name, item)


def tune() -> None:
    """Kiểm tra chéo theo sách: ngưỡng chọn trên các sách khác rồi chấm trên sách bị giấu.

    Chọn trên hai sách val thôi thì khớp may: bộ thắng ở đó lại thua xa trên sách khác."""
    now = tuple(getattr(scene_music, name) for name in NAMES)
    books: dict[int, list[dict]] = {}
    for items in load().values():
        for chapter in items:
            books.setdefault(chapter["book"], []).append(chapter)
    everything = [chapter for items in books.values() for chapter in items]
    print("đang dùng", now, judge(everything))
    use((2.2, 0.35, 0.42, 1.0))
    print("luật cũ (một không khí >= 0,42)", judge(everything))
    use(now)
    # Trần: thay điểm model bằng chính nhãn, vẫn qua bước chia cảnh.
    print("trần nếu model đọc như người gắn nhãn", judge([{**c, "scores": oracle(c["labels"])} for c in everything]))
    choices = list(itertools.product(*GRID))
    table = np.zeros((len(choices), len(books)))
    weight = np.array([sum(e - s for c in items for label, s, e in zip(c["labels"], c["starts"], c["ends"]) if label["mood"] != "none")
                       for items in books.values()])
    for row, choice in enumerate(choices):
        use(choice)
        table[row] = [judge(items)["diem"] for items in books.values()]
    hidden = []
    for column, book in enumerate(books):
        rest = np.delete(np.arange(len(books)), column)
        best = int(np.argmax(table[:, rest] @ weight[rest]))
        hidden.append(table[best, column])
        print("giấu sách", book, "chọn", choices[best], "điểm", table[best, column], "| đang dùng", table[choices.index(now), column] if now in choices else "")
    print("kiểm tra chéo", round(float(np.array(hidden) @ weight / weight.sum()), 3))
    order = np.argsort(-(table @ weight))
    for row in order[:8]:
        use(choices[row])
        print(choices[row], judge(everything), "theo sách", table[row].tolist())


def oracle(labels: list[dict]) -> np.ndarray:
    out = np.full((len(labels), len(MOODS)), 0.01)
    for row, label in enumerate(labels):
        out[row, MOODS.index(label["alt"])] += (1 - label["sure"]) * 0.8
        out[row, MOODS.index(label["mood"])] += label["sure"]
    return out / out.sum(1, keepdims=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("sample", "tune"))
    parser.add_argument("--chapters", type=int, default=8, help="số chương mỗi tập")
    args = parser.parse_args()
    sample(args.chapters) if args.step == "sample" else tune()
