"""app.audio_info: độ dài đúng cả khi header WAV bị tràn (file > 4 GiB, job 13559).

Không tạo file 4 GiB thật: header được sửa cho khai báo ít dữ liệu hơn thực tế
(đúng hiện tượng của một WAV tràn) và ngưỡng RIFF_MAX_BYTES được hạ xuống."""
from __future__ import annotations

import struct

import numpy as np
import pytest
import soundfile as sf

from app import audio_info as ai
from app import audio_merge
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


def test_wav_format_switches_to_rf64_past_the_riff_limit():
    assert ai.wav_format(48000 * 3600 * 12, 1) == "WAV"       # 12 giờ mono vẫn vừa WAV thường
    assert ai.wav_format(48000 * 3600 * 13, 1) == "RF64"
    assert ai.wav_format(48000 * 3600 * 7, 2) == "RF64"


def _ramp(frames: int, channels: int = 1) -> np.ndarray:
    data = (np.arange(frames * channels) % 20000 - 10000).astype(np.int16)
    return data.reshape(-1, channels) if channels > 1 else data


@pytest.mark.parametrize("channels", [1, 2])
def test_concat_keeps_the_tail_of_an_oversized_input_and_writes_rf64(tmp_path, monkeypatch, channels):
    data = _ramp(RATE * 5, channels)
    source, out = tmp_path / "big.wav", tmp_path / "out.wav"
    sf.write(str(source), data, RATE, subtype="PCM_16")
    _truncate_header(source, RATE * 2, channels=channels)
    monkeypatch.setattr(ai, "RIFF_MAX_BYTES", 100)

    audio_merge.concat_wavs([str(source), str(source)], str(out), pause_ms=1000)

    assert sf.info(str(out)).format == "RF64"
    merged, _ = sf.read(str(out), dtype="int16")
    assert len(merged) == RATE * 11
    np.testing.assert_array_equal(merged[:RATE * 5], data)
    np.testing.assert_array_equal(merged[RATE * 6:], data)


def test_small_concat_stays_a_plain_wav(tmp_path):
    source, out = tmp_path / "a.wav", tmp_path / "out.wav"
    _write_wav(source, RATE)
    audio_merge.concat_wavs([str(source)], str(out))
    assert out.read_bytes()[:4] == b"RIFF"


def test_too_long_merge_is_refused_before_touching_the_output(tmp_path):
    source, out = tmp_path / "a.wav", tmp_path / "out.wav"
    _write_wav(source, RATE * 2)
    out.write_bytes(b"old")
    # 2s + 1s nghỉ + 2s = 5s: đúng ngưỡng thì được, quá một chút thì chặn.
    with pytest.raises(audio_merge.AudioTooLongError, match="YouTube"):
        audio_merge.concat_wavs([str(source)] * 2, str(out), pause_ms=1000, max_seconds=4.9)
    assert out.read_bytes() == b"old"
    chunks = [np.zeros(RATE * 2, dtype=np.float32)] * 2
    with pytest.raises(audio_merge.AudioTooLongError):
        audio_merge.concat_chunks_to_wav(chunks, RATE, str(out), pause_ms=1000, max_seconds=4.9)
    assert out.read_bytes() == b"old"
    audio_merge.concat_wavs([str(source)] * 2, str(out), pause_ms=1000, max_seconds=5)
    assert sf.info(str(out)).frames == RATE * 5
