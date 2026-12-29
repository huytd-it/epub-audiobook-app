"""Nhạc nền theo cảnh: chia patch thành đoạn theo không khí rồi chọn bản nhạc.

Model cảnh (app/scene_model.py) chấm không khí từng chunk. Chấm lẻ từng chunk thì nhạc
đổi liên tục, nên dãy điểm được làm mượt bằng Viterbi: đổi không khí phải "trả giá", nên
chỉ đổi khi vài chunk liền nhau cùng nói vậy. Đoạn trung tính để trống - nhạc chạy suốt
mười tiếng làm người nghe mệt và mất tác dụng ở chỗ cần nó.

Nhạc trộn lúc ghép patch, nằm dưới giọng và nhường dải tần tiếng nói; chunk trong kho giữ
nguyên, tắt đi rồi ghép lại là hết.
"""
from __future__ import annotations

import hashlib
import json
import logging
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np

from app import scene_model
from app.audio_finish import MusicBed
from app.audio_mastering import TARGET_CHUNK_RMS_DBFS
from app.config import settings

logger = logging.getLogger(__name__)

MIN_CUE_SECONDS = 45.0
MAX_CUE_SECONDS = 240.0
# Cảnh dài hơn một bản nhạc: nghỉ chừng này rồi mới vào bản khác, thay vì lặp lại.
REST_SECONDS = 40.0
FADE_IN_SECONDS = 4.0
FADE_OUT_SECONDS = 6.0
_SWITCH_COST = 2.2
_NEUTRAL_BIAS = 0.35
# Một cảnh ma quái vừa căng thẳng vừa rùng rợn vừa hành động nên điểm bị chia nhỏ: điều kiện
# chính là đoạn đó không trung tính, chứ không phải một không khí áp đảo.
_MIN_MOOD = 0.25
_MAX_NEUTRAL = 0.4
_CHUNK_SECONDS = 25.0
# Cảnh đánh nhau chịu được nhạc to hơn cảnh yên.
_MOOD_GAIN_DB = {"action": 1.5, "epic": 1.5, "calm": -1.0, "sad": -0.5, "mystery": -0.5}
_DECODE_TIMEOUT = 180
# Khoét dải 1-4 kHz, nơi phụ âm nằm, và nén cho đoạn cao trào không vọt lên đè giọng.
_TRACK_FILTER = ("silenceremove=start_periods=1:start_threshold=-50dB,highpass=f=70,"
                 "equalizer=f=2200:width_type=q:width=0.7:g=-5,"
                 "acompressor=threshold=-26dB:ratio=3.5:attack=60:release=900")


@dataclass(frozen=True)
class MusicLibrary:
    tracks: list[dict]
    level_db: float
    # Đuôi chương đã có nhạc cuối chương của bước dựng video (app/music_bed.py).
    tail_seconds: float = 0.0


@dataclass
class MusicPlan:
    beds: list[MusicBed] = field(default_factory=list)
    cues: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def log_lines(self) -> list[str]:
        lines = [f"nhạc nền bỏ qua: {problem}" for problem in self.problems]
        lines.append(f"nhạc nền: {len(self.cues)} đoạn, "
                     f"{sum(cue['end_seconds'] - cue['start_seconds'] for cue in self.cues) / 60:.1f} phút")
        for cue in self.cues:
            start, end = (f"{int(s) // 3600}:{int(s) % 3600 // 60:02d}:{int(s) % 60:02d}"
                          for s in (cue["start_seconds"], cue["end_seconds"]))
            lines.append(f"  {start}-{end} {scene_model.MOOD_LABELS[cue['mood']]}: {cue['name']}")
        return lines


def load_library(conn, book, finish: dict) -> MusicLibrary | None:
    """Kho nhạc cho một sách, hoặc None khi tắt nhạc theo cảnh."""
    if not finish.get("auto_music"):
        return None
    from app import repository
    from app.production_defaults import get_effective_video_config

    tail = 0.0
    if book is not None and book.music_id:
        tail = float(get_effective_video_config(conn, book).get("music_chapter_end_seconds") or 0) + 3.0
    return MusicLibrary(repository.list_scene_music(conn), float(finish["music_level_db"]), tail)


def mood_scores(plan: list[dict]) -> np.ndarray:
    """Điểm không khí của từng chunk. Mỗi câu hỏi đã gồm cả hai chunk kề bên, nên chỉ hỏi
    cách một chunk (chương dài đỡ vài chục giây CPU); chunk ở giữa lấy trung bình hai bên."""
    asked = [i for i in range(len(plan)) if i % 2 == 0 or i == len(plan) - 1]
    answers = scene_model.mood_probabilities([scene_model.mood_passage(plan, i) for i in asked])
    known = dict(zip(asked, answers))
    return np.array([known[i] if i in known else (known[i - 1] + known[i + 1]) / 2 for i in range(len(plan))])


def smooth_moods(scores: np.ndarray, seconds: list[float]) -> list[int]:
    """Dãy không khí hợp lý nhất cho các chunk liền nhau (Viterbi, giá đổi cố định)."""
    if not len(scores):
        return []
    weight = np.clip(np.asarray(seconds) / _CHUNK_SECONDS, 0.2, 2.0)[:, None]
    gain = np.log(np.maximum(scores, 1e-4)) * weight
    gain[:, 0] += _NEUTRAL_BIAS * weight[:, 0]
    total, back = gain[0], []
    for row in gain[1:]:
        best = int(np.argmax(total))
        switch = total[best] - _SWITCH_COST
        back.append(np.where(total >= switch, np.arange(len(total)), best))
        total = np.maximum(total, switch) + row
    path = [int(np.argmax(total))]
    for step in reversed(back):
        path.append(int(step[path[-1]]))
    return path[::-1]


def find_scenes(plan: list[dict], scores: np.ndarray, starts: list[float], ends: list[float],
                tail_seconds: float = 0.0) -> list[tuple[float, float, str]]:
    """``(bắt đầu, kết thúc, không khí)`` của các cảnh đáng có nhạc, không vắt qua chương."""
    moods = list(scene_model.MOODS)
    bounds = [i for i, item in enumerate(plan) if i == 0 or item.get("is_chapter_start")] + [len(plan)]
    scenes = []
    for low, high in zip(bounds, bounds[1:]):
        path = smooth_moods(scores[low:high], [ends[i] - starts[i] for i in range(low, high)])
        limit = ends[high - 1] - tail_seconds
        at = 0
        while at < len(path):
            stop = at
            while stop < len(path) and path[stop] == path[at]:
                stop += 1
            first, last = low + at, low + stop - 1
            begin, end = starts[first], min(ends[last], limit)
            if path[at] and end - begin >= MIN_CUE_SECONDS:
                length = np.subtract(ends[first:last + 1], starts[first:last + 1])
                mean = np.average(scores[first:last + 1], axis=0, weights=length)
                if mean[path[at]] >= _MIN_MOOD and mean[0] <= _MAX_NEUTRAL:
                    scenes.append((begin, end, moods[path[at]]))
            at = stop
    return scenes


@lru_cache(maxsize=2)
def _load_track(path: str, _mtime: int, sample_rate: int) -> np.ndarray:
    """Bản nhạc mono int16 ở mức giọng đọc; ``MusicBed.gain`` hạ nó xuống dưới giọng."""
    result = subprocess.run(
        [settings.get_ffmpeg_path(), "-v", "error", "-nostdin", "-i", path, "-map", "0:a:0", "-af", _TRACK_FILTER,
         "-ac", "1", "-ar", str(sample_rate), "-t", str(int(MAX_CUE_SECONDS) + 30), "-f", "f32le", "-"],
        capture_output=True, timeout=_DECODE_TIMEOUT)
    audio = np.frombuffer(result.stdout[:len(result.stdout) // 4 * 4], dtype="<f4")
    seconds = audio[:len(audio) // sample_rate * sample_rate].reshape(-1, sample_rate)
    if result.returncode != 0 or not len(seconds):
        raise ValueError("file nhạc hỏng hoặc quá ngắn")
    level = float(np.percentile(np.sqrt(np.mean(seconds ** 2, axis=1)), 80))
    if level < 1e-4:
        raise ValueError("file nhạc im lặng")
    scaled = audio * (10.0 ** (TARGET_CHUNK_RMS_DBFS / 20.0) / level)
    return (np.clip(scaled, -1.0, 1.0) * 32767).astype(np.int16)


def _loader(track: dict, sample_rate: int):
    path = Path(track["file_path"])
    mtime = path.stat().st_mtime_ns

    def load() -> np.ndarray:
        try:
            return _load_track(str(path), mtime, sample_rate)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            logger.warning("nhạc nền %s: %s", path.name, exc)
            return np.zeros(0, dtype=np.int16)

    return load


def _shuffled(tracks: list[dict], seed: str) -> list[dict]:
    return sorted(tracks, key=lambda track: hashlib.md5(f"{seed}|{track['id']}".encode()).digest())


def plan_music(plan: list[dict], frame_counts: list[int], sample_rate: int, pauses: list[int],
               library: MusicLibrary | None, *, seed: str) -> MusicPlan:
    """Các đoạn nhạc của một patch. Không ném lỗi: thiếu model hay thiếu nhạc thì patch ra
    không có nhạc, kèm lý do trong nhật ký."""
    result = MusicPlan()
    if library is None:
        return result
    by_mood: dict[str, list[dict]] = {}
    for track in library.tracks:
        if Path(track["file_path"]).is_file() and (track.get("duration_sec") or 0) >= MIN_CUE_SECONDS:
            by_mood.setdefault(track["mood"], []).append(track)
    if not by_mood:
        result.problems.append("kho nhạc chưa có bản nào được gắn không khí")
        return result
    if not scene_model.available():
        result.problems.append("chưa có model cảnh")
        return result
    try:
        scores = mood_scores(plan)
    except Exception as exc:  # noqa: BLE001 - nhạc nền không được phép làm hỏng audio
        logger.warning("model cảnh lỗi", exc_info=True)
        result.problems.append(f"model cảnh lỗi: {exc}")
        return result

    starts, ends, frame = [], [], 0
    for index, frames in enumerate(frame_counts):
        frame += round(sample_rate * pauses[index] / 1000)
        starts.append(frame / sample_rate)
        frame += frames
        ends.append(frame / sample_rate)

    queues = {mood: _shuffled(tracks, seed) for mood, tracks in by_mood.items()}
    for begin, end, mood in find_scenes(plan, scores, starts, ends, library.tail_seconds):
        while mood in queues and end - begin >= MIN_CUE_SECONDS:
            track = queues[mood].pop(0)
            queues[mood].append(track)
            stop = min(end, begin + min(MAX_CUE_SECONDS, float(track["duration_sec"]) - 2.0))
            if stop - begin < MIN_CUE_SECONDS:
                break
            level = library.level_db + _MOOD_GAIN_DB.get(mood, 0.0)
            result.beds.append(MusicBed(round(begin * sample_rate), round(stop * sample_rate), 10.0 ** (level / 20.0),
                                        round(FADE_IN_SECONDS * sample_rate), round(FADE_OUT_SECONDS * sample_rate),
                                        _loader(track, sample_rate)))
            result.cues.append({"start_seconds": round(begin, 2), "end_seconds": round(stop, 2), "mood": mood,
                                "music_id": track["id"], "name": track["name"], "license": track.get("license") or ""})
            begin = stop + REST_SECONDS
    return result


def _credits_path(audio_path) -> Path:
    return Path(audio_path).with_suffix(".music.json")


def write_credits(audio_path, cues: list[dict]) -> None:
    """Lưu các đoạn nhạc cạnh audio patch để ghi nguồn khi đăng video.

    File riêng chứ không nằm trong timeline: dọn audio đã đăng xoá luôn timeline, mà mô tả
    YouTube cập nhật lại sau đó vẫn phải ghi đủ nguồn. Ghép lại không có nhạc thì xoá."""
    path = _credits_path(audio_path)
    if cues:
        path.write_text(json.dumps({"cues": cues}, ensure_ascii=False, indent=1), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


def read_credits(audio_path) -> list[dict]:
    """Mỗi bản nhạc patch đã dùng một lần, theo thứ tự xuất hiện."""
    try:
        cues = json.loads(_credits_path(audio_path).read_text(encoding="utf-8"))["cues"]
        seen = {}
        for cue in cues:
            seen.setdefault(cue["music_id"], {"name": cue["name"], "license": cue["license"]})
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return list(seen.values())
