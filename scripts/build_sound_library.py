"""Tải và chọn clip cho danh mục hiệu ứng (app/sound_catalog.py).

Nguồn: bản sao Freesound của LAION trên Hugging Face, chỉ lấy clip CC0 (dùng thương mại,
không phải ghi nguồn). Mỗi loại tải vài chục ứng viên, cắt lấy đúng một sự kiện, rồi chấm
bằng CLAP - model so khớp âm thanh với mô tả chữ - cộng với độ sạch của bản thu.

Chạy trong .venv-laya (torch):
    .venv-laya/Scripts/python -I scripts/build_sound_library.py index
    .venv-laya/Scripts/python -I scripts/build_sound_library.py fetch
    .venv-laya/Scripts/python -I scripts/build_sound_library.py pick
rồi nạp vào app bằng scripts/import_sound_library.py (chạy trong .venv).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.sound_catalog import CATALOG  # noqa: E402

# `-I` bỏ qua PYTHONIOENCODING, mà tên hiệu ứng là tiếng Việt.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

OUT = ROOT / "data" / "sound_library"
RAW, CLIPS = OUT / "raw", OUT / "clips"
DATASET = "benjamin-paine/freesound-laion-640k"
SERVER = "https://datasets-server.huggingface.co"
RATE = 48_000
PER_EFFECT = 28
MAX_BYTES = 9_000_000
KEEP = 3
MIN_VARIANT_CLAP = 0.2
SUSTAINED = {"Mưa", "Gió rít", "Lửa cháy", "Sóng biển", "Đám đông xôn xao", "Đám đông reo hò", "Vỗ tay", "Đồng hồ",
             "Radio nhiễu", "Còi báo động", "Động cơ xe", "Vó ngựa", "Bước chân", "Chạy", "Gõ bàn phím", "Tim đập",
             "Thì thầm ma quái", "Trẻ con khóc", "Nữ khóc", "Hít thở"}
# CLAP nghe giống nhau nhưng tên clip cho biết là sai: chuông nhà thờ, tiếng hoạt hình...
BANNED_TITLES = {"": ("cartoon", "toy", "8bit", "8 bit", "chiptune", "synth", "remix", "loop music"),
                 "Chuông chùa": ("church", "cathedral", "clock tower", "midday"),
                 "Chuông thông báo": ("button", "ui ", "game", "cow")}
# Mô tả gây nhiễu: clip nghiêng về các câu này là clip hỏng cho mục đích của mình.
BAD_PROMPTS = ("a person speaking", "music playing", "background hiss and room noise", "electronic synthesizer noise")


_pause = threading.Lock()
_resume_at = 0.0


def _open(url: str, tries: int = 5):
    global _resume_at
    attempt = 0
    while True:
        time.sleep(max(0.0, _resume_at - time.time()))
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (generic client)"})
            return urllib.request.urlopen(request, timeout=90)
        except Exception as exc:  # noqa: BLE001 - mạng: thử lại rồi mới bỏ
            code = getattr(exc, "code", None)
            if code == 429:
                # Hết lượt gọi: mọi luồng cùng chờ. Bỏ clip ở đây là bỏ đúng những clip hợp nhất.
                with _pause:
                    _resume_at = max(_resume_at, time.time() + 20)
                continue
            attempt += 1
            if attempt == tries or code in (403, 404):
                raise
            time.sleep(4 * attempt)


def slug(marker: str) -> str:
    return f"{[e.marker for e in CATALOG].index(marker):02d}"


def index() -> None:
    """Metadata của cả kho (vài cột, không đụng tới audio) -> index.jsonl, chỉ giữ CC0."""
    import pyarrow.parquet as pq
    from huggingface_hub import HfFileSystem

    fs = HfFileSystem()
    files = sorted(f for f in fs.ls(f"datasets/{DATASET}/data", detail=False) if "/train-" in f)

    def read(path: str) -> list[tuple]:
        for attempt in range(4):
            try:
                with fs.open(path, block_size=2 ** 18, cache_type="readahead") as handle:
                    table = pq.read_table(handle, columns=["title", "tags", "username", "freesound_id", "license"])
                return list(zip(*(table[name].to_pylist() for name in table.column_names)))
            except Exception:  # noqa: BLE001
                if attempt == 3:
                    raise
                time.sleep(3 * (attempt + 1))
        return []

    offset, kept = 0, 0
    with ThreadPoolExecutor(24) as pool, open(OUT / "index.jsonl", "w", encoding="utf-8") as out:
        for number, rows in enumerate(pool.map(read, files)):
            for position, (title, tags, user, sound_id, license_) in enumerate(rows):
                if license_ in (0, "CC0-1.0"):
                    kept += 1
                    out.write(json.dumps({"row": offset + position, "id": sound_id, "user": user, "title": title or "",
                                          "tags": tags or []}, ensure_ascii=False) + "\n")
            offset += len(rows)
            if number % 100 == 0:
                print(f"{number}/{len(files)} file, {offset} clip, {kept} CC0", flush=True)
    print(f"xong: {offset} clip, {kept} CC0")


def _words(text: str) -> set[str]:
    return {word[:-1] if len(word) > 3 and word.endswith("s") else word for word in re.findall(r"[a-z]+", text.lower())}


def fetch_effect(effect, entries: list[dict]) -> str:
    folder = RAW / slug(effect.marker)
    folder.mkdir(parents=True, exist_ok=True)
    listing = folder / "index.json"
    if listing.is_file():
        return f"{effect.marker}: đã có"
    queries = [_words(query) for query in effect.queries]
    ranked = []
    for entry in entries:
        title, tags = entry["words"], entry["tag_words"]
        best = max(sum(2 if w in title else 1 if w in tags else 0 for w in q) / (2 * len(q))
                   if q <= title | tags else 0.0 for q in queries)
        if best:
            # Tên ngắn, đúng chữ thường là một tiếng riêng lẻ chứ không phải cả bản phối.
            ranked.append((best - 0.02 * max(0, len(title) - 4), entry))
    ranked.sort(key=lambda item: -item[0])
    kept, per_user = [], {}
    for _, entry in ranked:
        if len(kept) >= PER_EFFECT:
            break
        if per_user.get(entry["user"], 0) >= 4:
            continue
        done = next((path for path in folder.glob(f"{entry['id']}.*") if path.stat().st_size), None)
        if done:  # lần chạy trước bị ngắt giữa chừng
            per_user[entry["user"]] = per_user.get(entry["user"], 0) + 1
            kept.append({"id": entry["id"], "user": entry["user"], "title": entry["title"], "file": done.name})
            continue
        try:
            params = urllib.parse.urlencode({"dataset": DATASET, "config": "default", "split": "train",
                                             "offset": entry["row"], "length": 1})
            with _open(f"{SERVER}/rows?{params}") as response:
                row = json.load(response)["rows"][0]["row"]
            if row["freesound_id"] != entry["id"] or row["license"] != 0:
                raise ValueError("lệch chỉ mục")
            source = row["audio"][0]
            with _open(source["src"]) as response:
                if int(response.headers.get("Content-Length") or 0) > MAX_BYTES:
                    continue
                data = response.read(MAX_BYTES + 1)
        except Exception as exc:  # noqa: BLE001
            print(f"  bỏ {entry['id']}: {exc}", flush=True)
            continue
        if len(data) > MAX_BYTES:
            continue
        name = f"{entry['id']}.{'flac' if 'flac' in source['type'] else 'wav' if 'wav' in source['type'] else 'mp3'}"
        (folder / name).write_bytes(data)
        per_user[entry["user"]] = per_user.get(entry["user"], 0) + 1
        kept.append({"id": entry["id"], "user": entry["user"], "title": entry["title"], "file": name})
    if len(kept) < min(8, len(ranked)):
        raise RuntimeError(f"chỉ tải được {len(kept)}/{len(ranked)} clip, chạy lại fetch")
    listing.write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")
    return f"{effect.marker}: {len(kept)}/{len(ranked)} clip CC0"


def fetch() -> None:
    entries = [json.loads(line) for line in (OUT / "index.jsonl").read_text(encoding="utf-8").splitlines()]
    for entry in entries:
        entry["words"], entry["tag_words"] = _words(entry["title"]), _words(" ".join(entry["tags"]))
    with ThreadPoolExecutor(6) as pool:
        futures = [pool.submit(fetch_effect, effect, entries) for effect in CATALOG]
        for effect, future in zip(CATALOG, futures):
            try:
                print(future.result(), flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"LỖI {effect.marker}: {exc}", flush=True)

# ---------------------------------------------------------------------------


def decode(path: Path) -> np.ndarray:
    result = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-t", "40", "-i", str(path), "-map", "0:a:0",
                             "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"], capture_output=True, timeout=90)
    return np.frombuffer(result.stdout[:len(result.stdout) // 4 * 4], dtype="<f4").copy()


def envelope(audio: np.ndarray) -> np.ndarray:
    hop = RATE // 100
    frames = audio[:len(audio) // hop * hop].reshape(-1, hop)
    return 20 * np.log10(np.sqrt(np.mean(frames ** 2, axis=1)) + 1e-7)


def cuts(audio: np.ndarray, effect) -> list[np.ndarray]:
    """Các đoạn ứng viên trong một file: mỗi đoạn bắt đầu ngay tại đầu một sự kiện."""
    level = envelope(audio)
    if len(level) < 15:
        return []
    limit = int(effect.max_seconds * 100)
    peak = level.max()
    active = level > max(peak - 26, np.percentile(level, 10) + 6)
    if not active.any():
        active = level > peak - 26
    edges = np.flatnonzero(np.diff(np.concatenate([[0], active.view(np.int8)])) == 1)
    starts, previous = [], -10**9
    for edge in edges:
        if edge - previous >= 60:  # hai lần gõ cách nhau dưới 0,6 s là một sự kiện
            starts.append(edge)
        previous = edge
        while previous < len(active) and active[previous]:
            previous += 1
    if effect.marker in SUSTAINED and len(level) > limit * 2:
        starts += [len(level) // 3, len(level) // 2]
    out = []
    for start in sorted(starts, key=lambda s: -level[s:s + limit].max())[:3]:
        stop = min(len(level), start + limit)
        if effect.marker not in SUSTAINED:
            quiet = np.flatnonzero(level[start + 10:stop] < level[start:stop].max() - 40)
            # Đuôi vang xong thì dừng, nhưng không cắt giữa hai tiếng gõ liền nhau.
            for q in quiet:
                if (level[start + 10 + q:min(stop, start + 70 + q)] < level[start:stop].max() - 34).all():
                    stop = start + 10 + q
                    break
        clip = audio[max(0, start - 1) * (RATE // 100):stop * (RATE // 100)]
        if len(clip) >= RATE // 6:
            out.append(clip)
    return out


def cleanliness(audio: np.ndarray, clip: np.ndarray, sustained: bool) -> tuple[float, dict]:
    """0..1: rè (clipping), nền ồn, băng thông hẹp (bản thu điện thoại, mp3 nén nát)."""
    peak = np.abs(clip).max()
    clipped = float(np.mean(np.abs(clip) > peak * 0.995)) if peak > 0.98 else 0.0
    level = envelope(audio)
    snr = float(level.max() - np.percentile(level, 5))
    spectrum = np.abs(np.fft.rfft(clip * np.hanning(len(clip)))) ** 2
    share = np.cumsum(spectrum) / max(spectrum.sum(), 1e-12)
    width = float(np.searchsorted(share, 0.995) * RATE / len(clip))
    score = 1.0 - min(1.0, clipped * 40)
    if not sustained:
        score *= np.clip((snr - 12) / 30, 0.15, 1.0)
    score *= np.clip(width / 5000, 0.4, 1.0)
    return float(score), {"snr": round(snr, 1), "rong": round(width), "re": round(clipped, 4)}


def load_clap(prompts: list[str]):
    """``(vector của các mô tả, hàm đổi danh sách clip 48 kHz thành vector)``."""
    import torch
    from transformers import ClapModel, ClapProcessor

    name = "laion/larger_clap_general"
    model, processor = ClapModel.from_pretrained(name).eval(), ClapProcessor.from_pretrained(name)

    def pooled(value):
        value = value if torch.is_tensor(value) else value.pooler_output
        return torch.nn.functional.normalize(value, dim=-1)

    def embed(clips: list[np.ndarray]):
        vectors = []
        with torch.inference_mode():
            for low in range(0, len(clips), 16):
                batch = [clip / max(np.abs(clip).max(), 1e-6) * 0.7 for clip in clips[low:low + 16]]
                vectors.append(pooled(model.get_audio_features(**processor(audio=batch, sampling_rate=RATE, return_tensors="pt"))))
        return torch.cat(vectors)

    with torch.inference_mode():
        texts = pooled(model.get_text_features(**processor(text=prompts, return_tensors="pt", padding=True)))
    return texts, embed


def write_wav(path: Path, clip: np.ndarray) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes((np.clip(clip, -1, 1) * 32767).astype("<i2").tobytes())


def banned(marker: str, title: str) -> bool:
    title = title.lower()
    return any(word in title for word in BANNED_TITLES[""] + BANNED_TITLES.get(marker, ()))


def pick(only: list[str]) -> None:
    """Chọn clip cho mọi loại, hoặc chỉ các loại trong ``only`` (loại khác giữ kết quả cũ)."""
    texts, embed = load_clap([f"the sound of {effect.sound}" for effect in CATALOG] + [f"the sound of {p}" for p in BAD_PROMPTS])
    CLIPS.mkdir(parents=True, exist_ok=True)
    kept = json.loads((OUT / "library.json").read_text(encoding="utf-8")) if only else []
    report = [row for row in kept if row["marker"] not in only]
    for number, effect in enumerate(CATALOG):
        if only and effect.marker not in only:
            continue
        folder = RAW / slug(effect.marker)
        if not (folder / "index.json").is_file():
            print(f"THIẾU {effect.marker}")
            continue
        found = []
        for item in json.loads((folder / "index.json").read_text(encoding="utf-8")):
            if banned(effect.marker, item["title"]):
                continue
            try:
                audio = decode(folder / item["file"])
            except subprocess.SubprocessError:
                continue
            if len(audio) < RATE // 5 or np.abs(audio).max() < 0.01:
                continue
            for clip in cuts(audio, effect):
                clean, detail = cleanliness(audio, clip, effect.marker in SUSTAINED)
                found.append((item, clip, clean, detail))
        if not found:
            print(f"KHÔNG CÓ {effect.marker}")
            continue
        similarity = (embed([clip for _, clip, _, _ in found]) @ texts.T).numpy()
        rows = []
        for (item, clip, clean, detail), scores in zip(found, similarity):
            own, bad = float(scores[number]), float(scores[len(CATALOG):].max())
            rank = int((scores[:len(CATALOG)] > own).sum())
            total = own - 0.35 * max(0.0, bad - own * 0.6) - 0.02 * min(rank, 8) + 0.12 * clean
            rows.append((total, own, rank, item, clip, clean, detail))
        rows.sort(key=lambda row: -row[0])
        chosen, users = [], set()
        for row in rows:
            if row[3]["id"] in {c[3]["id"] for c in chosen} or (row[3]["user"] in users and len(rows) > 12):
                continue
            # Biến thể phụ phải thật sự giống tiếng cần tìm; thua xa bản đầu thì chỉ giữ thêm một.
            if chosen and (row[1] < MIN_VARIANT_CLAP or row[2] > 2):
                continue
            if len(chosen) >= 2 and row[0] < chosen[0][0] - 0.12:
                break
            chosen.append(row)
            users.add(row[3]["user"])
            if len(chosen) == KEEP:
                break
        for old in CLIPS.glob(f"{number:02d}_*.wav"):
            old.unlink()
        for variant, (total, own, rank, item, clip, clean, detail) in enumerate(chosen, 1):
            fade = min(len(clip) // 3, int(0.35 * RATE))
            clip = clip * (0.7 / max(np.abs(clip).max(), 1e-6))
            clip[:96] *= np.linspace(0, 1, 96)
            clip[len(clip) - fade:] *= np.linspace(1, 0, fade) ** 2
            path = CLIPS / f"{number:02d}_{variant}.wav"
            write_wav(path, clip)
            report.append({"marker": effect.marker, "file": path.name, "freesound_id": item["id"], "user": item["user"],
                           "title": item["title"], "clap": round(own, 3), "rank": rank, "score": round(total, 3),
                           "seconds": round(len(clip) / RATE, 2), **detail})
            print(f"{effect.marker:18} {variant} clap={own:.2f} hạng={rank} {len(clip) / RATE:.1f}s snr={detail['snr']} "
                  f"| {re.sub(r'\s+', ' ', item['title'])[:60]}", flush=True)
    order = [effect.marker for effect in CATALOG]
    report.sort(key=lambda row: (order.index(row["marker"]), row["file"]))
    (OUT / "library.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("index", "fetch", "pick"))
    parser.add_argument("--only", nargs="*", default=[], help="pick: chỉ chọn lại các loại này")
    args = parser.parse_args()
    if args.step == "pick":
        pick(args.only)
    else:
        {"index": index, "fetch": fetch}[args.step]()
