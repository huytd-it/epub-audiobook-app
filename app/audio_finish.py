"""Lớp hoàn thiện khi ghép patch: nền ồn liên tục, nhịp nghỉ tự nhiên, hiệu ứng.

Hai dấu hiệu lộ giọng máy nằm ở chỗ ghép chứ không ở giọng đọc. Engine TTS tự có
nền ồn quanh -57 dBFS trong từng chunk, nhưng khoảng nghỉ app chèn giữa hai chunk là
im lặng số tuyệt đối, nên nền cứ bật/tắt theo từng câu; và khoảng nghỉ nào cũng dài
đúng bằng nhau. Module này phủ một lớp ồn mỏng, liên tục lên cả patch và cho độ dài
khoảng nghỉ biến thiên nhẹ.

Mọi thứ chỉ áp lúc ghép: chunk trong kho giữ nguyên, nên đổi cấu hình rồi ghép lại là
đủ, không phải tổng hợp lại giọng. Kết quả là tất định - cùng patch, cùng cấu hình thì
ra cùng audio.
"""
from __future__ import annotations

import bisect
import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

NOISE_COLORS = ("off", "white", "pink", "brown")
DEFAULT_NOISE_COLOR = "white"
# RMS của nền, cùng thang với audio_mastering.TARGET_CHUNK_RMS_DBFS (giọng = -20 dBFS):
# -56 là thấp hơn giọng 36 dB, ngang nền ồn sẵn có của engine nên lấp được khoảng nghỉ
# mà không thành tiếng xì. Chuẩn âm lượng sau đó nâng cả hai lên cùng một mức.
DEFAULT_NOISE_LEVEL_DB = -56
MIN_NOISE_LEVEL_DB = -70
MAX_NOISE_LEVEL_DB = -40

# Nhạc nền theo cảnh (app/scene_music.py): thấp hơn giọng đọc bao nhiêu dB.
DEFAULT_MUSIC_LEVEL_DB = -22
MIN_MUSIC_LEVEL_DB = -36
MAX_MUSIC_LEVEL_DB = -12

DEFAULT_FINISH = {
    "noise_color": DEFAULT_NOISE_COLOR,
    "noise_level_db": DEFAULT_NOISE_LEVEL_DB,
    "natural_pauses": True,
    "auto_music": False,
    "music_level_db": DEFAULT_MUSIC_LEVEL_DB,
}

_NOISE_LOOP_SECONDS = 60
_NOISE_LOW_HZ = 40.0
_NOISE_HIGH_HZ = 14_000.0
_NOISE_EDGE_SECONDS = 0.02
# Đủ để mép chunk không "tách" khi nối vào khoảng nghỉ, quá ngắn để mất phụ âm đầu.
EDGE_FADE_SECONDS = 0.004
# Hiệu ứng cộng thêm lên giọng có thể vượt 0 dBFS; bước chuẩn âm lượng đưa mức tuyệt
# đối về đúng nên hạ cả bản trộn ở đây không làm nhỏ kết quả.
_EFFECTS_HEADROOM = 10.0 ** (-3.0 / 20.0)

_PAUSE_JITTER = 0.18
# Chunk bị cắt giữa câu (hết max_chars): nghỉ dài như hết câu nghe rất máy.
_MID_SENTENCE_PAUSE = 0.55
_CLOSERS = "\"'”’»)]}"
_SENTENCE_END = ".!?…"


def _level(raw, default: int, low: int, high: int) -> int:
    try:
        value = default if raw is None or raw == "" else int(round(float(raw)))
    except (TypeError, ValueError, OverflowError):
        value = default
    return max(low, min(high, value))


def validate_finish(raw) -> dict:
    """Các khoá hoàn thiện của cấu hình audio; giá trị hỏng rơi về mặc định thay vì
    chặn việc lưu các trường bên cạnh (cùng nguyên tắc với validate_pause_ms)."""
    raw = raw if isinstance(raw, dict) else {}
    color = str(raw.get("noise_color") or DEFAULT_NOISE_COLOR).strip().lower()
    natural = raw.get("natural_pauses")
    return {
        "noise_color": color if color in NOISE_COLORS else DEFAULT_NOISE_COLOR,
        "noise_level_db": _level(raw.get("noise_level_db"), DEFAULT_NOISE_LEVEL_DB, MIN_NOISE_LEVEL_DB, MAX_NOISE_LEVEL_DB),
        "natural_pauses": True if natural is None else bool(natural),
        "auto_music": bool(raw.get("auto_music")),
        "music_level_db": _level(raw.get("music_level_db"), DEFAULT_MUSIC_LEVEL_DB, MIN_MUSIC_LEVEL_DB, MAX_MUSIC_LEVEL_DB),
    }


def natural_pause(pause_ms: int, previous_text: str, text: str) -> int:
    """Khoảng nghỉ giữa hai chunk trong cùng chương, co giãn theo ngữ cảnh.

    Độ lệch lấy từ hash của chính hai câu, nên bản nghe thử, audio, timeline và phụ đề
    đều tính ra cùng một con số."""
    ending = previous_text.rstrip().rstrip(_CLOSERS).rstrip()[-1:]
    scale = 1.0 if ending and ending in _SENTENCE_END else _MID_SENTENCE_PAUSE
    digest = hashlib.md5(f"{previous_text}|{text}".encode("utf-8")).digest()
    spread = int.from_bytes(digest[:4], "big") / 0xFFFFFFFF * 2 - 1
    return round(pause_ms * scale * (1 + _PAUSE_JITTER * spread))


@lru_cache(maxsize=4)
def noise_loop(color: str, sample_rate: int) -> np.ndarray:
    """Một vòng ồn RMS = 1, dựng trong miền tần số nên hai đầu khớp nhau tự nhiên."""
    size = int(_NOISE_LOOP_SECONDS * sample_rate)
    rng = np.random.default_rng(20_261_229)
    freqs = np.fft.rfftfreq(size, 1 / sample_rate)
    exponent = {"white": 0.0, "pink": 0.5, "brown": 1.0}[color]
    shape = np.zeros_like(freqs)
    band = (freqs >= _NOISE_LOW_HZ) & (freqs <= min(_NOISE_HIGH_HZ, sample_rate * 0.45))
    shape[band] = freqs[band] ** -exponent
    spectrum = shape * (rng.standard_normal(freqs.size) + 1j * rng.standard_normal(freqs.size))
    loop = np.fft.irfft(spectrum, size)
    loop = (loop / np.sqrt(np.mean(loop ** 2))).astype(np.float32)
    loop.setflags(write=False)
    return loop


def fade_edges(block: np.ndarray, start: int, total: int, fade: int) -> np.ndarray:
    """Fade hai mép của một chunk dài ``total`` frame; ``block`` là đoạn từ ``start``."""
    fade = min(fade, total // 2)
    end = start + len(block)
    if fade <= 0 or (start >= fade and end <= total - fade):
        return block
    position = np.arange(start, end, dtype=np.float32)
    gain = np.minimum(1.0, np.minimum((position + 1) / fade, (total - position) / fade))
    return block * (gain[:, None] if block.ndim > 1 else gain)


@dataclass(frozen=True)
class MusicBed:
    """Một đoạn nhạc nền trên timeline của patch. ``load`` trả về bản nhạc mono int16 và
    chỉ được gọi khi bước ghép đi tới đoạn đó."""

    start: int
    end: int
    gain: float
    fade_in: int
    fade_out: int
    load: Callable[[], np.ndarray]

    def add_to(self, out: np.ndarray, start: int) -> None:
        """Cộng phần nhạc rơi vào khối ``out`` bắt đầu ở frame ``start``."""
        low, high = max(start, self.start), min(start + len(out), self.end)
        if low >= high:
            return
        track = self.load()
        length = min(self.end - self.start, len(track))
        position = np.arange(low - self.start, min(high - self.start, length), dtype=np.float32)
        if not len(position):
            return
        fade = np.minimum(1.0, np.minimum(position / max(1, self.fade_in), (length - position) / max(1, self.fade_out)))
        # sin²: tai nghe thấy nhạc nổi lên dần đều, không có điểm "bật".
        envelope = np.sin(fade * (np.pi / 2)) ** 2 * (self.gain / 32767.0)
        first = low - self.start
        out[low - start:low - start + len(position)] += track[first:first + len(position)] * envelope


class PatchMixer:
    """Trộn nền ồn, nhạc nền và clip hiệu ứng vào audio patch, từng khối một.

    Patch có thể dài 10 giờ (3,4 GB), nên không bao giờ giữ cả file trong RAM: bước
    ghép gọi ``mixer(block, start)`` cho mọi khối nó ghi, kể cả khoảng nghỉ."""

    def __init__(self, sample_rate: int, total_frames: int, finish: dict | None,
                 clips: list[tuple[int, np.ndarray]] | None = None, *, beds: list[MusicBed] | None = None,
                 seed: str = ""):
        finish = validate_finish(finish) if finish is not None else {"noise_color": "off"}
        self.total = total_frames
        self.edge_fade = max(1, round(sample_rate * EDGE_FADE_SECONDS))
        self._noise = None
        if finish["noise_color"] != "off":
            self._noise = noise_loop(finish["noise_color"], sample_rate)
            self._level = 10.0 ** (finish["noise_level_db"] / 20.0)
            self._offset = int(hashlib.md5(seed.encode("utf-8")).hexdigest()[:8], 16) % len(self._noise)
            self._noise_edge = max(1, round(sample_rate * _NOISE_EDGE_SECONDS))
        self._clips = sorted(((start, clip) for start, clip in clips or [] if len(clip)), key=lambda c: c[0])
        self._starts = [start for start, _ in self._clips]
        self._longest = max((len(clip) for _, clip in self._clips), default=0)
        self._beds = beds or []
        self._gain = _EFFECTS_HEADROOM if self._clips or self._beds else 1.0

    def _noise_at(self, start: int, count: int) -> np.ndarray:
        index = (np.arange(start, start + count) + self._offset) % len(self._noise)
        return fade_edges(self._noise[index] * self._level, start, self.total, self._noise_edge)

    def __call__(self, block: np.ndarray, start: int) -> np.ndarray:
        out = np.array(block, dtype=np.float32)
        end = start + len(out)
        added = np.zeros(len(out), dtype=np.float32)
        if self._noise is not None:
            added += self._noise_at(start, len(out))
        for bed in self._beds:
            bed.add_to(added, start)
        first = bisect.bisect_left(self._starts, start - self._longest)
        for clip_start, clip in self._clips[first:bisect.bisect_left(self._starts, end)]:
            low, high = max(start, clip_start), min(end, clip_start + len(clip))
            if low < high:
                added[low - start:high - start] += clip[low - clip_start:high - clip_start]
        out += added[:, None] if out.ndim > 1 else added
        return out * self._gain