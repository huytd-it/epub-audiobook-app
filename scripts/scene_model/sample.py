"""Lấy mẫu dữ liệu train model cảnh từ truyện trong DB: đoạn văn (không khí) và chỗ
khớp cụm từ hiệu ứng. Chia train/val/test theo SÁCH để điểm test phản ánh truyện mới.

    python scripts/scene_model/sample.py [--mood 2400] [--fx 1900]
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app import scene_model, sound_catalog, sound_effects  # noqa: E402
from app.chunker import split_into_tts_chunk_items  # noqa: E402
from app.config import settings  # noqa: E402

TEST_BOOKS = {33, 43, 45, 53}
VAL_BOOKS = {25, 49}
# Từ gợi ý cho các không khí hiếm gặp khi lấy mẫu ngẫu nhiên; cần ít nhất hai từ trong đoạn.
RARE = {
    "sad": ("nước mắt", "khóc", "qua đời", "bi thương", "đau lòng", "nghẹn ngào", "cô độc", "mộ", "di ảnh", "tuyệt vọng", "vĩnh biệt", "nhớ thương"),
    "romantic": ("hôn", "ôm lấy", "ôm chặt", "yêu", "đỏ mặt", "dịu dàng", "trái tim", "nắm tay", "vợ chồng", "người yêu", "tựa vào"),
    "calm": ("bữa cơm", "ngủ", "nghỉ ngơi", "yên bình", "ấm áp", "thoải mái", "trà", "ánh nắng", "thong thả", "gió nhẹ", "yên tĩnh"),
    "epic": ("đột phá", "chấn động", "khí thế", "vạn", "thần thánh", "hào hùng", "uy áp", "quỳ", "anh hùng", "thiên địa", "rung chuyển"),
    "horror": ("quỷ", "xác chết", "máu", "lạnh sống lưng", "rợn", "ma", "oán", "thi thể", "âm u", "kinh hoàng", "thối rữa"),
}


def split_of(book_id: int) -> str:
    return "test" if book_id in TEST_BOOKS else "val" if book_id in VAL_BOOKS else "train"


def chapter_plan(text: str) -> list[dict]:
    return [{"text": sound_effects.nfc(item["text"]), "kind": item.get("kind", "narration")}
            for item in split_into_tts_chunk_items(text, 400)]


def enrich(con, books: list[int], per_mood: int, rng: random.Random, taken: set[str]) -> list[dict]:
    """Thêm đoạn cho các không khí hiếm: lấy đoạn có từ gợi ý, nhãn vẫn do người chấm nhãn
    quyết. Chỉ lấy từ sách train nên không làm đẹp điểm test."""
    rows, pools = [], {mood: re.compile("|".join(words), re.I) for mood, words in RARE.items()}
    found: dict[str, list[dict]] = defaultdict(list)
    ids = [row for book in books for row in con.execute(
        "SELECT id, book_id FROM chapter WHERE book_id = ? AND is_excluded = 0 AND char_count > 1500", (book,))]
    rng.shuffle(ids)
    for chapter, book in ids:
        if all(len(found[mood]) >= per_mood for mood in pools):
            break
        plan = chapter_plan(con.execute("SELECT text FROM chapter WHERE id = ?", (chapter,)).fetchone()[0] or "")
        for at in range(1, len(plan) - 1):
            passage = scene_model.mood_passage(plan, at)
            for mood, pattern in pools.items():
                if len(found[mood]) < per_mood and len(set(m.lower() for m in pattern.findall(passage))) >= 2:
                    if f"m{chapter}-{at}" not in taken:
                        taken.add(f"m{chapter}-{at}")
                        found[mood].append({"id": f"m{chapter}-{at}", "book": book, "split": "train", "text": passage})
                    break
            else:
                continue
            break  # mỗi chương nhiều nhất một đoạn
    for mood, items in found.items():
        print("bù", mood, len(items))
        rows += items
    return rows


def more(con, books: list[int], moods: int, fx: int, rng: random.Random, taken: set[str]) -> tuple[list[dict], list[dict]]:
    """Thêm mẫu cho tập train: đoạn ngẫu nhiên và chỗ khớp cụm từ chưa lấy, chia đều theo hiệu ứng."""
    effects = [{"marker": e.marker, "triggers": e.triggers} for e in sound_catalog.CATALOG]
    ids = [row for book in books for row in con.execute(
        "SELECT id, book_id FROM chapter WHERE book_id = ? AND is_excluded = 0 AND char_count > 1500", (book,))]
    rng.shuffle(ids)
    passages, hits, per_book = [], defaultdict(list), defaultdict(int)
    limit = -(-moods // len(books)) * 2
    for chapter, book in ids[:6000]:
        plan = chapter_plan(con.execute("SELECT text FROM chapter WHERE id = ?", (chapter,)).fetchone()[0] or "")
        if len(plan) < 4:
            continue
        at = rng.randrange(1, len(plan) - 1)
        if len(passages) < moods and per_book[book] < limit and f"m{chapter}-{at}" not in taken:
            per_book[book] += 1
            passages.append({"id": f"m{chapter}-{at}", "book": book, "split": "train",
                             "text": scene_model.mood_passage(plan, at)})
        for index, end, effect, phrase in sound_effects.find_triggers(plan, effects):
            if f"f{chapter}-{index}-{end}" not in taken:
                hits[effect["marker"]].append({
                    "id": f"f{chapter}-{index}-{end}", "book": book, "split": "train", "effect": effect["marker"],
                    "phrase": phrase, "text": scene_model.effect_passage(plan, index, end - len(phrase), end)})
    chosen = []
    for left, marker in enumerate(sorted(hits, key=lambda m: len(hits[m]))):
        rng.shuffle(hits[marker])
        chosen += hits[marker][:(fx - len(chosen)) // (len(hits) - left)]
    rng.shuffle(chosen)
    return passages, chosen

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mood", type=int, default=2400)
    parser.add_argument("--fx", type=int, default=1900)
    parser.add_argument("--enrich", type=int, default=0, help="chỉ thêm N đoạn cho mỗi không khí hiếm vào mood.jsonl")
    parser.add_argument("--more", type=int, nargs=2, metavar=("MOOD", "FX"), help="chỉ thêm mẫu vào tập train")
    args = parser.parse_args()
    out = Path(settings.data_root) / "scene_model"
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20261229)
    con = sqlite3.connect(f"file:{Path(settings.db_path).as_posix()}?mode=ro", uri=True)
    books = [row[0] for row in con.execute("SELECT id FROM book ORDER BY id")]
    if args.enrich:
        taken = {json.loads(line)["id"] for line in (out / "mood.jsonl").read_text(encoding="utf-8").splitlines()}
        rows = enrich(con, [b for b in books if split_of(b) == "train"], args.enrich, rng, taken)
        with open(out / "mood.jsonl", "a", encoding="utf-8") as handle:
            handle.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        return
    if args.more:
        taken = {json.loads(line)["id"] for name in ("mood", "fx")
                 for line in (out / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()}
        added = more(con, [b for b in books if split_of(b) == "train"], *args.more, rng, taken)
        for name, rows in zip(("mood", "fx"), added):
            with open(out / f"{name}.jsonl", "a", encoding="utf-8") as handle:
                handle.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
            print("thêm", name, len(rows))
        return
    effects = [{"marker": e.marker, "triggers": e.triggers} for e in sound_catalog.CATALOG]
    moods, hits = [], defaultdict(list)
    per_book = -(-args.mood // len(books))
    for book in books:
        ids = [row[0] for row in con.execute(
            "SELECT id FROM chapter WHERE book_id = ? AND is_excluded = 0 AND char_count > 1500", (book,))]
        rng.shuffle(ids)
        for order, chapter in enumerate(ids[:max(per_book, 260)]):
            plan = chapter_plan(con.execute("SELECT text FROM chapter WHERE id = ?", (chapter,)).fetchone()[0] or "")
            if len(plan) < 4:
                continue
            if order < per_book:
                at = rng.randrange(1, len(plan) - 1)
                moods.append({"id": f"m{chapter}-{at}", "book": book, "split": split_of(book),
                              "text": scene_model.mood_passage(plan, at)})
            for index, end, effect, phrase in sound_effects.find_triggers(plan, effects):
                hits[effect["marker"]].append({
                    "id": f"f{chapter}-{index}-{end}", "book": book, "split": split_of(book),
                    "effect": effect["marker"], "phrase": phrase,
                    "text": scene_model.effect_passage(plan, index, end - len(phrase), end)})
    # Chia đều theo hiệu ứng, nếu không "vụ nổ" và "sụp đổ" chiếm nửa tập.
    chosen, quota = [], args.fx
    for left, marker in enumerate(sorted(hits, key=lambda m: len(hits[m]))):
        pool = hits[marker]
        rng.shuffle(pool)
        take = min(len(pool), quota // (len(hits) - left))
        chosen += pool[:take]
        quota -= take
    for name, rows in (("mood", moods), ("fx", chosen)):
        rng.shuffle(rows)
        (out / f"{name}.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
        print(name, len(rows), {s: sum(r["split"] == s for r in rows) for s in ("train", "val", "test")})


if __name__ == "__main__":
    main()
