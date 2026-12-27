"""Số frame/độ dài audio đúng cả với WAV vượt giới hạn 4 GiB của RIFF.

Header RIFF/WAV chỉ có trường kích thước 32-bit: một file WAV lớn hơn 4 GiB
(ví dụ patch 15,5 giờ mono 48 kHz 16-bit = 5,3 GB) có header bị tràn, và
libsndfile báo số frame bị kẹp ở 2**31 - 1. Đọc độ dài bằng ``sf.info`` khi đó sai
hàng giờ — job 13559 render đúng 55678,94 s nhưng bị validate là lệch vì "mong
đợi" chỉ còn 44739,24 s. Với WAV như vậy, số frame được tính lại từ kích thước
file thật (cùng cách ffprobe làm)."""
from __future__ import annotations

import struct
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

# libsndfile kẹp số frame ở đây khi header WAV không còn mô tả nổi kích thước file.
WAV_FRAME_CAP = 2**31 - 1
# Kích thước tối đa một trường size 32-bit của RIFF mô tả được.
RIFF_MAX_BYTES = 2**32 - 1

_BYTES_PER_SAMPLE = {
    "PCM_U8": 1, "PCM_S8": 1, "PCM_16": 2, "PCM_24": 3, "PCM_32": 4,
    "FLOAT": 4, "DOUBLE": 8, "ULAW": 1, "ALAW": 1,
}


@dataclass(frozen=True)
class AudioInfo:
    frames: int
    samplerate: int
    channels: int

    @property
    def duration(self) -> float:
        return self.frames / self.samplerate if self.samplerate else 0.0


def _wav_data_offset(path: Path) -> int | None:
    """Vị trí byte đầu tiên của chunk ``data`` trong một file RIFF/WAVE."""
    with path.open("rb") as fh:
        head = fh.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            return None
        offset = 12
        while True:
            chunk = fh.read(8)
            if len(chunk) < 8:
                return None
            chunk_id, size = chunk[:4], struct.unpack("<I", chunk[4:])[0]
            if chunk_id == b"data":
                return offset + 8
            # Chunk RIFF được đệm tới số byte chẵn.
            skip = size + (size & 1)
            offset += 8 + skip
            fh.seek(offset)


def _oversized_wav_frames(path: Path, info) -> int | None:
    """Số frame thật của một WAV mà header không mô tả nổi, hoặc None nếu không
    phải trường hợp đó / không tính được."""
    if info.format not in ("WAV", "WAVEX"):
        return None
    size = path.stat().st_size
    if size <= RIFF_MAX_BYTES and info.frames < WAV_FRAME_CAP:
        return None
    sample_bytes = _BYTES_PER_SAMPLE.get(info.subtype)
    if not sample_bytes or not info.channels:
        return None
    offset = _wav_data_offset(path)
    if offset is None or offset >= size:
        return None
    return (size - offset) // (sample_bytes * info.channels)


def audio_info(path: str | Path) -> AudioInfo:
    """Như ``sf.info`` nhưng số frame đúng cả với WAV > 4 GiB.

    Ném cùng các lỗi ``sf.info`` ném (``sf.SoundFileError``, ``RuntimeError``...)
    khi file không đọc được."""
    path = Path(path)
    info = sf.info(str(path))
    frames = info.frames
    try:
        real = _oversized_wav_frames(path, info)
    except OSError:
        real = None
    if real is not None and real > frames:
        frames = real
    return AudioInfo(frames=frames, samplerate=info.samplerate, channels=info.channels)


def audio_duration(path: str | Path) -> float:
    return audio_info(path).duration


def wav_format(frames: int, channels: int, bytes_per_sample: int = 2) -> str:
    """Định dạng ``soundfile`` để ghi chừng này frame: RF64 (trường size 64-bit) khi
    WAV thường không mô tả nổi, còn lại vẫn là WAV thường."""
    # Chừa chỗ cho các chunk header đứng trước phần data.
    return "RF64" if frames * channels * bytes_per_sample + 1024 > RIFF_MAX_BYTES else "WAV"


def read_blocks(path: str | Path, block_frames: int) -> Iterator[np.ndarray]:
    """Đọc tuần tự toàn bộ audio thành các khối float32.

    WAV PCM_16 > 4 GiB có header tràn được đọc thẳng từ phần data: libsndfile dừng
    ở số frame ghi trong header nên sẽ bỏ mất phần đuôi."""
    path = Path(path)
    with sf.SoundFile(str(path)) as source:
        frames, channels = audio_info(path).frames, source.channels
        if frames <= source.frames or source.subtype != "PCM_16":
            while True:
                block = source.read(frames=block_frames, dtype="float32")
                if block.size == 0:
                    return
                yield block
    with path.open("rb") as fh:
        fh.seek(_wav_data_offset(path))
        remaining = frames
        while remaining > 0:
            raw = np.fromfile(fh, dtype="<i2", count=min(block_frames, remaining) * channels)
            if raw.size == 0:
                return
            block = raw.astype(np.float32) / 32768.0
            remaining -= raw.size // channels
            yield block.reshape(-1, channels) if channels > 1 else block
