"""Hiệu ứng âm thanh: tìm chỗ đặt trong văn bản, chuẩn hoá clip, đổi ra vị trí mẫu.

Hai cách đặt:
  * marker ``[Đóng cửa]`` viết trong văn bản - đặt đúng chỗ đó, và marker bị gỡ khỏi
    phần TTS đọc (nếu không giọng đọc sẽ đọc luôn chữ "Đóng cửa");
  * cụm từ kích hoạt của hiệu ứng ("đóng sầm cửa") - tự đặt ngay sau khi cụm từ được
    đọc xong. Luật lọc phủ định và lời thoại trước, rồi model cảnh (app/scene_model.py)
    đọc ngữ cảnh để bỏ chỗ nói bóng, kể lại hay chỉ nhắc tên; chưa có model thì chỉ dùng luật.

Nhiều dòng trong thư viện cùng marker là các biến thể của một hiệu ứng, được dùng xoay vòng.

Vị trí lấy từ mốc của đúng chunk chứa nó (app/speech_align.py), nên sai số không cộng
dồn theo độ dài patch.
"""
from __future__ import annotations

import hashlib
import logging
import re
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
import soundfile as sf

from app import scene_model, sound_catalog
from app.audio_finish import fade_edges
from app.audio_mastering import TARGET_CHUNK_RMS_DBFS
from app.config import settings
from app.speech_align import ChunkAlignment, nfc

logger = logging.getLogger(__name__)

MIN_GAIN_DB = -24.0
MAX_GAIN_DB = 12.0
# Hiệu ứng nằm dưới giọng ngần này ở gain 0: nghe rõ mà không lấn lời đọc.
_BELOW_VOICE_DB = 7.0
_MAX_CLIP_SECONDS = 6.0
_FADE_OUT_SECONDS = 0.5
_CLIP_PEAK = 0.5
_DECODE_TIMEOUT = 60

# Giãn cách của hiệu ứng tự đặt; marker viết tay không bị giới hạn.
_SAME_EFFECT_GAP_SECONDS = 90.0
_ANY_EFFECT_GAP_SECONDS = 15.0

_BRACKET_RE = re.compile(r"\[([^\[\]\n]{1,60})\]")
_SENTENCE_BREAK_RE = re.compile(r"[.!?…\n]")
_CLAUSE_BREAK_RE = re.compile(r"[.!?…\n,;:]")
_PUNCTUATION = ".,;:!?…"
# Trong mệnh đề có những từ này thì âm thanh không thật sự xảy ra.
_NOT_HAPPENING = frozenset({
    "không", "chẳng", "chưa", "đừng", "chớ", "khỏi", "ngừng", "ngưng", "nín", "thôi",
    "nếu", "muốn", "định", "suýt", "tưởng", "giả", "như", "sẽ",
})
_NEGATION_WORDS = 5


class EffectError(RuntimeError):
    """Clip hiệu ứng không dùng được."""


@dataclass
class EffectPlan:
    """Clip đã sẵn sàng trộn, cùng những gì cần ghi vào nhật ký job."""

    clips: list[tuple[int, np.ndarray]] = field(default_factory=list)
    placed: list[tuple[float, str, str]] = field(default_factory=list)  # (giây, marker, cụm từ)
    problems: list[str] = field(default_factory=list)

    def log_lines(self) -> list[str]:
        lines = [f"hiệu ứng bỏ qua: {problem}" for problem in self.problems]
        lines.append(f"hiệu ứng: đặt {len(self.placed)} chỗ")
        for seconds, marker, phrase in self.placed:
            total = int(seconds)
            clock = f"{total // 3600}:{total % 3600 // 60:02d}:{total % 60:02d}"
            lines.append(f"  {clock} [{marker}]" + (f" ← “{phrase}”" if phrase else ""))
        return lines


# ---------------------------------------------------------------------------
# Marker và cụm từ kích hoạt
# ---------------------------------------------------------------------------


def marker_key(marker: str) -> str:
    """Khoá so khớp: thư viện lưu ``[Nữ khóc]``, ``Nữ_khóc`` hay ``nữ khóc`` đều là một."""
    text = nfc(marker or "").strip().strip("[]").replace("_", " ")
    return " ".join(text.casefold().split())


def suggest_triggers(marker: str) -> str:
    """Cụm từ gợi ý theo tên marker, dùng khi thêm hiệu ứng mà chưa nhập cụm từ."""
    effect = sound_catalog.find(marker_key(marker))
    return clean_triggers(effect.triggers) if effect else ""


def sound_description(marker: str) -> str:
    """Tên âm thanh để hỏi model: mô tả tiếng Anh của danh mục, không có thì chính marker."""
    key = marker_key(marker)
    effect = sound_catalog.find(key)
    return effect.sound if effect else key


def clean_triggers(raw) -> str:
    phrases = [" ".join(nfc(part).split()) for part in re.split(r"[,;\n]", str(raw or ""))]
    return ", ".join(dict.fromkeys(phrase for phrase in phrases if len(phrase) >= 2))[:2000]


def clean_gain(raw) -> float:
    try:
        value = float(raw or 0)
    except (TypeError, ValueError):
        return 0.0
    return max(MIN_GAIN_DB, min(MAX_GAIN_DB, value)) if value == value else 0.0


def strip_markers(text: str, known: frozenset[str]) -> tuple[str, list[tuple[str, int]]]:
    """Gỡ các marker có trong thư viện khỏi văn bản: ``(văn bản, [(khoá, vị trí)])``.

    Chỉ gỡ marker đã biết: "[Trò chơi mới]" trong truyện game là lời kể, phải đọc."""
    if not known or "[" not in text:
        return text, []
    out, found, position = "", [], 0
    for match in _BRACKET_RE.finditer(text):
        key = marker_key(match.group(1))
        if key not in known:
            continue
        out += text[position:match.start()]
        position = match.end()
        while text[position:position + 1] in (" ", "\t"):
            position += 1
        if text[position:position + 1] and text[position] in _PUNCTUATION:
            before = out.rstrip(" \t")[-1:]
            if not before or before == "\n" or before in _PUNCTUATION:
                while text[position:position + 1] and text[position] in _PUNCTUATION + " \t":
                    position += 1
            else:
                out = out.rstrip(" \t")
        found.append((key, len(out)))
    return (out + text[position:], found) if found else (text, [])


def attach_markers(chunks: list[dict], text: str, markers: list[tuple[str, int]]) -> None:
    """Gắn marker vào chunk chứa nó: ``chunk["effects"] = [(khoá, vị trí trong chunk)]``.

    Bước tách chunk có thể thêm dấu câu, gộp khoảng trắng hay bỏ mẩu quá ngắn, nên hai
    bên được so theo chuỗi chữ-số, thứ duy nhất nó giữ nguyên."""
    if not markers or not chunks:
        return
    letters = [i for i, char in enumerate(text) if char.isalnum()]
    stream = "".join(text[i] for i in letters)
    spans, cursor = [], 0
    for chunk in chunks:
        body = "".join(char for char in chunk["text"] if char.isalnum())
        start = stream.find(body, cursor)
        if start < 0:
            start = cursor
        cursor = start + len(body)
        spans.append((start, cursor))
    for key, offset in markers:
        rank = sum(1 for i in letters if i < offset)
        index = next((i for i, (_, end) in enumerate(spans) if rank < end), len(chunks) - 1)
        body, skip = chunks[index]["text"], max(0, rank - spans[index][0])
        at = len(body)
        for i, char in enumerate(body):
            if char.isalnum():
                if skip == 0:
                    at = i
                    break
                skip -= 1
        # Đứng trước ngoặc mở của lượt nói, không phải giữa ngoặc và chữ đầu.
        while 0 < at < len(body) and not body[at - 1].isspace():
            at -= 1
        chunks[index].setdefault("effects", []).append((key, at))


def _inside_quotes(text: str, offset: int) -> bool:
    before = text[:offset]
    return (before.count("“") > before.count("”") or before.count("«") > before.count("»")
            or before.count('"') % 2 == 1)


def _really_happens(text: str, start: int, end: int) -> bool:
    clause = _CLAUSE_BREAK_RE.split(text[:start])[-1]
    if _NOT_HAPPENING & set(clause.casefold().split()[-_NEGATION_WORDS:]):
        return False
    stop = _SENTENCE_BREAK_RE.search(text, end)
    return stop is None or stop.group() != "?"


def find_triggers(plan: list[dict], effects: list[dict]) -> list[tuple[int, int, dict, str]]:
    """``(chunk, vị trí cuối cụm từ, hiệu ứng, cụm từ)`` theo thứ tự đọc."""
    patterns = []
    for effect in effects:
        phrases = [part.strip() for part in clean_triggers(effect.get("triggers")).split(",") if part.strip()]
        if phrases:
            body = "|".join(re.escape(p).replace(r"\ ", r"\s+") for p in sorted(phrases, key=len, reverse=True))
            patterns.append((effect, re.compile(rf"(?<!\w)(?:{body})(?!\w)", re.IGNORECASE)))
    hits = []
    for index, item in enumerate(plan):
        if not patterns or item.get("kind") == "dialogue" or item.get("is_intro") or item.get("is_cta"):
            continue
        text = nfc(item["text"])
        heading = len(item.get("chapter_title") or "") + 10 if item.get("is_chapter_start") else 0
        for effect, pattern in patterns:
            for match in pattern.finditer(text):
                if (match.start() >= heading and not _inside_quotes(text, match.start())
                        and _really_happens(text, match.start(), match.end())):
                    hits.append((index, match.end(), effect, match.group()))
    return sorted(hits, key=lambda hit: hit[:2])


# ---------------------------------------------------------------------------
# Clip
# ---------------------------------------------------------------------------


@lru_cache(maxsize=64)
def _load_clip(path: str, _mtime: int, sample_rate: int, gain_db: float) -> np.ndarray:
    """Giải mã mọi định dạng/sample rate về mono của patch, cắt lặng hai đầu, đưa về
    mức cố định so với giọng đọc và fade cuối."""
    try:
        result = subprocess.run(
            [settings.get_ffmpeg_path(), "-v", "error", "-nostdin", "-i", path, "-map", "0:a:0",
             "-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "-"],
            capture_output=True, timeout=_DECODE_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        raise EffectError(f"không giải mã được: {exc}") from exc
    audio = np.frombuffer(result.stdout[:len(result.stdout) // 4 * 4], dtype="<f4").copy()
    peak = float(np.abs(audio).max(initial=0.0))
    if result.returncode != 0 or peak < 1e-4:
        raise EffectError("file hỏng, rỗng hoặc im lặng")
    loud = np.flatnonzero(np.abs(audio) > peak * 0.02)
    audio = audio[loud[0]:loud[-1] + 1][:int(_MAX_CLIP_SECONDS * sample_rate)]
    voiced = audio[np.abs(audio) > np.abs(audio).max() * 0.05]
    target = 10.0 ** ((TARGET_CHUNK_RMS_DBFS - _BELOW_VOICE_DB + gain_db) / 20.0)
    scale = min(target / float(np.sqrt(np.mean(voiced ** 2))), _CLIP_PEAK / float(np.abs(audio).max()))
    return _fade_out(audio * scale, sample_rate)


def _fade_out(clip: np.ndarray, sample_rate: int) -> np.ndarray:
    fade = min(len(clip), int(_FADE_OUT_SECONDS * sample_rate))
    clip = fade_edges(clip, 0, len(clip), max(1, sample_rate // 200)).astype(np.float32)
    clip[len(clip) - fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32) ** 2
    return clip


def load_clip(effect: dict, sample_rate: int) -> np.ndarray:
    path = Path(effect.get("file_path") or "")
    if not path.is_file():
        raise EffectError("thiếu file âm thanh")
    return _load_clip(str(path), path.stat().st_mtime_ns, sample_rate, clean_gain(effect.get("gain_db")))


@lru_cache(maxsize=1024)
def _clip_problem(path: str, _mtime: int) -> str:
    try:
        _load_clip(path, _mtime, 48_000, 0.0)
    except EffectError as exc:
        return str(exc)
    return ""


def clip_problem(effect: dict) -> str:
    """Lý do clip không dùng được, hoặc chuỗi rỗng - cho trang thư viện hiệu ứng."""
    path = Path(effect.get("file_path") or "")
    return _clip_problem(str(path), path.stat().st_mtime_ns) if path.is_file() else "thiếu file âm thanh"


# ---------------------------------------------------------------------------
# Đặt lên timeline
# ---------------------------------------------------------------------------


def _read_mono(source) -> np.ndarray:
    if isinstance(source, np.ndarray):
        return source
    audio, _ = sf.read(str(source), dtype="float32")
    return audio


def _judge(plan: list[dict], hits: list[tuple[int, int, dict, str]]) -> list[float]:
    """Xác suất mỗi chỗ khớp cụm từ là âm thanh thật trong cảnh; 1.0 khi chưa có model."""
    if not hits or not scene_model.available():
        return [1.0] * len(hits)
    texts = [{**item, "text": nfc(item["text"])} for item in plan]
    return scene_model.effect_probabilities([
        (sound_description(effect["marker"]), scene_model.effect_passage(texts, index, end - len(phrase), end))
        for index, end, effect, phrase in hits]).tolist()


def confirmed_triggers(plan: list[dict], effects: list[dict]) -> list[tuple[int, int, dict, str, float]]:
    """Các chỗ khớp cụm từ mà model xác nhận: thêm xác suất vào cuối mỗi mục."""
    hits = find_triggers(plan, effects)
    threshold = scene_model.effect_threshold()
    return [(*hit, chance) for hit, chance in zip(hits, _judge(plan, hits)) if chance >= threshold]


def plan_effects(plan: list[dict], sources: list, frame_counts: list[int], sample_rate: int,
                 pauses: list[int], effects: list[dict], *, seed: str = "") -> EffectPlan:
    """Vị trí và clip của mọi hiệu ứng trong patch. ``sources`` là đường dẫn chunk (hoặc
    mảng mẫu); chỉ chunk có hiệu ứng mới được đọc. Không bao giờ ném lỗi vì một clip
    hỏng: nó được ghi vào ``problems`` thay vì im lặng biến mất."""
    result = EffectPlan()
    variants: dict[str, list[dict]] = {}
    for effect in effects:
        variants.setdefault(marker_key(effect["marker"]), []).append(effect)
    clips: dict[str, list[np.ndarray]] = {}

    def clips_for(key: str) -> list[np.ndarray]:
        if key not in clips:
            clips[key] = []
            for effect in variants[key]:
                try:
                    clips[key].append(load_clip(effect, sample_rate))
                except EffectError as exc:
                    result.problems.append(f"[{key}] {Path(effect.get('file_path') or '').name}: {exc}")
        return clips[key]

    starts, frame = [], 0
    for index, frames in enumerate(frame_counts):
        frame += round(sample_rate * pauses[index] / 1000)
        starts.append(frame)
        frame += frames
    total = frame

    # (chunk, vị trí, khoá, cụm từ, xác suất); marker viết tay luôn được đặt.
    wanted = [(index, offset, key, "", 2.0) for index, item in enumerate(plan)
              for key, offset in item.get("effects") or [] if key in variants]
    library = [{"marker": rows[0]["marker"], "triggers": ", ".join(row.get("triggers") or "" for row in rows)}
               for rows in variants.values()]
    try:
        wanted += [(index, offset, marker_key(effect["marker"]), phrase, chance)
                   for index, offset, effect, phrase, chance in confirmed_triggers(plan, library)]
    except Exception as exc:  # noqa: BLE001 - thà không có hiệu ứng tự đặt còn hơn hỏng audio
        logger.warning("model cảnh lỗi", exc_info=True)
        result.problems.append(f"model cảnh lỗi, bỏ hiệu ứng tự đặt: {exc}")

    alignments: dict[int, ChunkAlignment] = {}
    timed = []
    for index, offset, key, phrase, chance in sorted(wanted, key=lambda w: (w[0], w[1], bool(w[3]))):
        if not clips_for(key):
            continue
        if index not in alignments:
            alignments = {index: ChunkAlignment(_read_mono(sources[index]), sample_rate, plan[index]["text"])}
        seconds = starts[index] / sample_rate + alignments[index].seconds_at(offset)
        if index and offset == 0:
            # Marker đứng giữa hai chunk: vang lên ngay khi câu trước dứt, trong khoảng nghỉ.
            seconds = starts[index] / sample_rate - pauses[index] / 1000
        timed.append((seconds, key, phrase, chance))

    # Chỗ chắc chắn nhất giữ chỗ trước, để một chỗ lưỡng lự đứng sớm hơn không đẩy nó ra.
    kept: list[tuple[float, str, str]] = []
    for seconds, key, phrase, _chance in sorted(timed, key=lambda t: (-t[3], t[0])):
        if phrase and any(abs(seconds - other) < (_SAME_EFFECT_GAP_SECONDS if key == name else _ANY_EFFECT_GAP_SECONDS)
                          for other, name, _ in kept):
            continue
        kept.append((seconds, key, phrase))

    used: dict[str, int] = {}
    for seconds, key, phrase in sorted(kept):
        turn = used.get(key, int(hashlib.md5(f"{seed}|{key}".encode("utf-8")).hexdigest()[:8], 16))
        used[key] = turn + 1
        clip = clips[key][turn % len(clips[key])]
        start = min(round(seconds * sample_rate), total)
        if start + len(clip) > total:
            clip = _fade_out(clip[:total - start], sample_rate) if total - start > sample_rate // 10 else clip[:0]
        if not len(clip):
            continue
        result.clips.append((start, clip))
        result.placed.append((seconds, key, phrase))
    return result
