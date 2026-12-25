"""app.audio_info: độ dài đúng cả khi header WAV bị tràn (file > 4 GiB, job 13559).

Không tạo file 4 GiB thật: header được sửa cho khai báo ít dữ liệu hơn thực tế
(đúng hiện tượng của một WAV tràn) và ngưỡng RIFF_MAX_BYTES được hạ xuống."""
from __future__ import annotations

import struct

import numpy as np
import soundfile as sf

from app import audio_info as ai
from app.youtube_metadata import WAV_FRAME_CAP, repair_capped_timeline, validate_timeline

RATE = 8000


def _write_wav(path, frames: int, channels: int = 1) -> None:
    data = np.zeros((frames, channels), dtype=np.int16)
    sf.write(str(path), data, RATE, subtype="PCM_16")


def _truncate_header(path, declared_frames: int, channels: int = 1) -> None:
    """Ghi đè trường size của chunk data như một header 32-bit đã tràn."""
    raw = bytearray(path.read_bytes())
    pos = raw.index(b"data")
    raw[pos + 4:pos + 8] = struct.pack("<I", declared_frames * 2 * channels)
    path.write_bytes(bytes(raw))


def test_normal_wav_matches_soundfile(tmp_path):
    path = tmp_path / "a.wav"
    _write_wav(path, RATE * 3)
    info = ai.audio_info(path)
    assert info.frames == sf.info(str(path)).frames == RATE * 3
    assert info.duration == 3.0


def test_oversized_wav_counts_frames_from_file_size(tmp_path, monkeypatch):
    path = tmp_path / "big.wav"
    _write_wav(path, RATE * 5)
    _truncate_header(path, RATE * 2)
    assert sf.info(str(path)).frames == RATE * 2  # header lies, like a > 4 GiB WAV
    monkeypatch.setattr(ai, "RIFF_MAX_BYTES", 100)
    assert ai.audio_info(path).frames == RATE * 5
    assert ai.audio_duration(path) == 5.0


def test_oversized_stereo_wav(tmp_path, monkeypatch):
    path = tmp_path / "big2.wav"
    _write_wav(path, RATE * 4, channels=2)
    _truncate_header(path, RATE, channels=2)
    monkeypatch.setattr(ai, "RIFF_MAX_BYTES", 100)
    assert ai.audio_info(path).frames == RATE * 4


def test_small_wav_is_trusted_even_if_header_is_short(tmp_path):
    """Dưới 4 GiB header là chuẩn: không tự đoán lại từ kích thước file."""
    path = tmp_path / "short.wav"
    _write_wav(path, RATE * 5)
    _truncate_header(path, RATE * 2)
    assert ai.audio_info(path).frames == RATE * 2


def test_expected_patch_duration_uses_real_length(tmp_path, monkeypatch):
    from app.jobqueue.handlers.patch_video import _expected_duration_seconds

    path = tmp_path / "patch.wav"
    _write_wav(path, RATE * 6)
    _truncate_header(path, RATE * 2)
    monkeypatch.setattr(ai, "RIFF_MAX_BYTES", 100)
    assert _expected_duration_seconds(str(path), {}) == 6.0


def test_capped_timeline_total_is_repaired():
    frames = WAV_FRAME_CAP + 500_000_000
    timeline = {
        "version": 1, "sample_rate": 48000, "total_frames": WAV_FRAME_CAP,
        "chapters": [
            {"chapter_index": 1, "title": "A", "start_frame": 0, "start_seconds": 0.0},
            {"chapter_index": 2, "title": "B", "start_frame": 2_500_000_000,
             "start_seconds": 2_500_000_000 / 48000},
        ],
    }
    assert validate_timeline(timeline, 48000, frames) is None
    repaired = repair_capped_timeline(timeline, frames)
    assert validate_timeline(repaired, 48000, frames) is not None
    # Timeline bình thường không bị đụng tới.
    assert repair_capped_timeline(timeline, WAV_FRAME_CAP) is timeline
