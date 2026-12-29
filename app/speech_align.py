"""Tìm thời điểm một vị trí trong văn bản được đọc tới, từ chính audio của chunk.

Không nhận dạng giọng nói: văn bản của chunk đã biết chắc, chỉ thiếu mốc thời gian bên
trong. Tiếng Việt đọc khá đều theo âm tiết và nghỉ ở dấu câu, nên chỉ cần ghép các dấu
câu với các khoảng nghỉ đo được rồi nội suy theo âm tiết giữa hai mốc. Chạy bằng numpy,
vài mili giây mỗi chunk.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass

import numpy as np

_FRAME_SECONDS = 0.01
_SILENCE_DBFS = -42.0
_MIN_PAUSE_SECONDS = 0.07
_WORD_RE = re.compile(r"\S+")
_VOWELS = frozenset("aeiouy")
_STRONG_STOPS = ".!?…"
_WEAK_STOPS = ",;:–—"
# Số khoảng nghỉ / dấu câu liên tiếp được phép bỏ qua khi ghép hai chuỗi.
_MAX_SKIP = 6


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _syllables(word: str) -> int:
    """Từ tiếng Việt có đúng một cụm nguyên âm; tên nước ngoài có nhiều hơn."""
    count, inside, seen = 0, False, False
    for char in unicodedata.normalize("NFD", word.lower()):
        if unicodedata.combining(char):
            continue
        seen = seen or char.isalnum()
        vowel = char in _VOWELS
        count += vowel and not inside
        inside = vowel
    return max(count, 1) if seen else 0


# Giọng đọc truyện ở 3-4 âm tiết/giây (99,5% chunk dưới 5); trên mức này thì audio không
# thể chứa hết văn bản. Chunk quá ngắn thì nhịp dao động mạnh nên không kết luận.
_MAX_WORDS_PER_SECOND = 5.5
_MIN_WORDS_TO_JUDGE = 15


def is_cut_short(text: str, seconds: float) -> bool:
    """True khi audio ngắn tới mức chắc chắn thiếu một phần văn bản."""
    words = sum(1 for word in text.split() if any(char.isalnum() for char in word))
    return words >= _MIN_WORDS_TO_JUDGE and words > seconds * _MAX_WORDS_PER_SECOND


@dataclass(frozen=True)
class _Boundary:
    syllables: int  # số âm tiết đứng trước dấu câu
    strong: bool


def _pauses(audio: np.ndarray, sample_rate: int) -> tuple[float, float, list[tuple[float, float]]]:
    """(giây bắt đầu nói, giây ngừng nói, [khoảng nghỉ ở giữa])."""
    size = max(1, round(sample_rate * _FRAME_SECONDS))
    usable = len(audio) // size * size
    total = len(audio) / sample_rate
    if not usable:
        return 0.0, total, []
    power = np.mean(audio[:usable].reshape(-1, size) ** 2, axis=1)
    voiced = np.flatnonzero(power > 10.0 ** (_SILENCE_DBFS / 10.0))
    if not voiced.size:
        return 0.0, total, []
    step = size / sample_rate
    gaps = np.flatnonzero(np.diff(voiced) > 1)
    pauses = [((voiced[i] + 1) * step, voiced[i + 1] * step) for i in gaps]
    return voiced[0] * step, (voiced[-1] + 1) * step, [
        (start, end) for start, end in pauses if end - start >= _MIN_PAUSE_SECONDS]


def _match(boundaries: list[_Boundary], pauses: list[tuple[float, float]],
           spoken_before: list[float], syllables: int, speech: float) -> list[tuple[int, int]]:
    """Ghép đơn điệu dấu câu ↔ khoảng nghỉ (quy hoạch động).

    Chi phí của hai mốc liên tiếp là độ lệch giữa tốc độ đọc đo được trên đoạn đó và
    tốc độ trung bình của cả chunk; bỏ qua một dấu kết câu hay một khoảng nghỉ dài thì
    bị phạt, vì gần như lúc nào chúng cũng đi cùng nhau."""
    rate = speech / syllables
    skip_boundary = [0.9 if b.strong else 0.25 for b in boundaries]
    skip_pause = [min(1.2, (end - start) * 3.0) for start, end in pauses]
    nodes: dict[tuple[int, int], tuple[float, tuple[int, int] | None]] = {(-1, -1): (0.0, None)}

    def segment(prev: tuple[int, int], count_to: int, spoken_to: float) -> float:
        count = count_to - (boundaries[prev[0]].syllables if prev[0] >= 0 else 0)
        spoken = spoken_to - (spoken_before[prev[1]] if prev[1] >= 0 else 0.0)
        if count <= 0 or spoken <= 0:
            return math.inf
        # Đoạn càng dài thì tốc độ càng ổn định, nên độ lệch càng đáng tin.
        return 1.5 * math.sqrt(count) * abs(math.log(spoken / (count * rate)))

    for b in range(len(boundaries)):
        for p in range(len(pauses)):
            best = (math.inf, None)
            for pb in range(max(-1, b - _MAX_SKIP), b):
                for pp in range(max(-1, p - _MAX_SKIP), p):
                    node = nodes.get((pb, pp))
                    if node is None:
                        continue
                    cost = (node[0] + segment((pb, pp), boundaries[b].syllables, spoken_before[p])
                            + sum(skip_boundary[pb + 1:b]) + sum(skip_pause[pp + 1:p]))
                    if cost < best[0]:
                        best = (cost, (pb, pp))
            if best[1] is not None:
                nodes[(b, p)] = best

    final, last = math.inf, (-1, -1)
    for node, (cost, _) in nodes.items():
        total = (cost + segment(node, syllables, speech)
                 + sum(skip_boundary[node[0] + 1:]) + sum(skip_pause[node[1] + 1:]))
        if total < final:
            final, last = total, node
    path = []
    while last != (-1, -1):
        path.append(last)
        last = nodes[last][1]
    return path[::-1]


class ChunkAlignment:
    """Mốc thời gian của một chunk; dựng một lần, hỏi được nhiều vị trí."""

    def __init__(self, audio: np.ndarray, sample_rate: int, text: str):
        audio = np.asarray(audio, dtype=np.float32)
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        self._words: list[tuple[int, int, int]] = []  # (đầu, cuối, âm tiết đứng trước)
        boundaries, count = [], 0
        for match in _WORD_RE.finditer(nfc(text)):
            word = match.group()
            self._words.append((match.start(), match.end(), count))
            count += _syllables(word)
            stop = word.rstrip("\"'”’»)]}")[-1:]
            if stop and stop in _STRONG_STOPS + _WEAK_STOPS and count:
                strong = stop in _STRONG_STOPS
                if boundaries and boundaries[-1].syllables == count:
                    strong = strong or boundaries.pop().strong
                boundaries.append(_Boundary(count, strong))
        self._syllables = count
        while boundaries and boundaries[-1].syllables >= count:
            boundaries.pop()
        begin, stop_at, pauses = _pauses(audio, sample_rate)
        spoken_before, spoken, cursor = [], 0.0, begin
        for start, end in pauses:
            spoken += start - cursor
            spoken_before.append(spoken)
            cursor = end
        speech = spoken + stop_at - cursor
        self._begin, self._pauses, self._spoken = begin, pauses, spoken_before
        # Neo (âm tiết, giây đã nói) để nội suy; khoảng nghỉ khớp dấu câu lưu riêng.
        anchors = [(0, 0.0)]
        self._at_boundary: dict[int, tuple[float, float]] = {}
        if count and speech > 0:
            for b, p in _match(boundaries, pauses, spoken_before, count, speech):
                anchors.append((boundaries[b].syllables, spoken_before[p]))
                self._at_boundary[boundaries[b].syllables] = pauses[p]
        anchors.append((max(count, 1), max(speech, 0.0)))
        self._anchor_x = [float(x) for x, _ in anchors]
        self._anchor_y = [y for _, y in anchors]

    def _real_time(self, spoken: float) -> float:
        """Đổi "giây đã nói" (không kể nghỉ) thành giây thật trong chunk."""
        passed = sum(end - start for (start, end), before in zip(self._pauses, self._spoken)
                     if before < spoken)
        return self._begin + spoken + passed

    def seconds_at(self, offset: int) -> float:
        """Giây (tính từ đầu chunk) mà giọng đọc tới ký tự ``offset`` của văn bản.

        Vị trí nằm đúng chỗ dấu câu trả về lúc giọng vừa ngừng, để hiệu ứng rơi vào
        khoảng nghỉ thay vì đè lên câu sau."""
        count = float(self._syllables)
        for start, end, before in self._words:
            if offset <= start:
                count = float(before)
                break
            if offset < end:
                count = before + (offset - start) / (end - start)
                break
        pause = self._at_boundary.get(int(count)) if count == int(count) else None
        if pause is not None:
            return pause[0]
        return self._real_time(float(np.interp(count, self._anchor_x, self._anchor_y)))