"""Nền ồn, nhịp nghỉ tự nhiên và chuẩn âm lượng của bước ghép patch."""
from __future__ import annotations

import numpy as np
import pytest
import soundfile as sf

from app import audio_finish, audio_mastering, audio_merge

RATE = 24_000


def _db(audio) -> float:
    return 20 * float(np.log10(np.sqrt(np.mean(np.square(audio, dtype=np.float64)))))


def _finish(**overrides) -> dict:
    return audio_finish.validate_finish(overrides)


def test_validate_finish_defaults_and_bad_values():
    assert audio_finish.validate_finish(None) == audio_finish.DEFAULT_FINISH
    assert _finish(noise_color="PINK", noise_level_db="-50.4", natural_pauses=0) == {
        "noise_color": "pink", "noise_level_db": -50, "natural_pauses": False, "auto_music": False, "music_level_db": -22}
    broken = _finish(noise_color="purple", noise_level_db=float("nan"))
    assert broken["noise_color"] == "white" and broken["noise_level_db"] == -56
    assert _finish(noise_level_db=0)["noise_level_db"] == audio_finish.MAX_NOISE_LEVEL_DB


@pytest.mark.parametrize("color", ["white", "pink", "brown"])
def test_noise_is_continuous_and_at_the_requested_level(color):
    total = RATE * 130  # hơn hai vòng lặp
    mixer = audio_finish.PatchMixer(RATE, total, _finish(noise_color=color, noise_level_db=-50), seed="p")
    noise = mixer(np.zeros(total, dtype=np.float32), 0)
    assert _db(noise) == pytest.approx(-50, abs=0.2)
    inner = noise[RATE:-RATE]
    # Chỗ nối vòng không được nhảy bậc: bước nhảy lớn nhất vẫn cỡ các bước khác.
    steps = np.abs(np.diff(inner))
    seam = (len(audio_finish.noise_loop(color, RATE)) - mixer._offset) - RATE
    assert steps[seam - 2:seam + 2].max() <= steps.max()
    assert steps[seam - 2:seam + 2].max() < 8 * steps.mean()


def test_mixer_output_does_not_depend_on_block_boundaries():
    rng = np.random.default_rng(1)
    voice = (0.1 * rng.standard_normal(RATE * 3)).astype(np.float32)
    clip = (0.05 * rng.standard_normal(RATE)).astype(np.float32)
    mixer = audio_finish.PatchMixer(RATE, len(voice), _finish(), [(RATE, clip), (int(RATE * 1.5), clip)], seed="x")
    whole = mixer(voice, 0)
    pieces, at = [], 0
    for size in (1, 777, RATE, 5, len(voice)):
        pieces.append(mixer(voice[at:at + size], at))
        at += size
    assert np.array_equal(whole, np.concatenate(pieces))


def test_both_concat_paths_fill_the_gap_with_noise_and_agree(tmp_path):
    time = np.arange(RATE) / RATE
    chunks = [(0.2 * np.sin(2 * np.pi * f * time)).astype(np.float32) for f in (200, 300)]
    paths = []
    for index, chunk in enumerate(chunks):
        paths.append(str(tmp_path / f"c{index}.wav"))
        sf.write(paths[-1], chunk, RATE, subtype="FLOAT")
    pauses = [0, 500]
    total = 2 * RATE + RATE // 2
    mixer = audio_finish.PatchMixer(RATE, total, _finish(), seed="same")
    streamed, in_memory, plain = (str(tmp_path / f"{n}.wav") for n in ("a", "b", "c"))
    audio_merge.concat_wavs(paths, streamed, pause_ms=pauses, mixer=mixer)
    audio_merge.concat_chunks_to_wav(chunks, RATE, in_memory, pause_ms=pauses, mixer=mixer)
    audio_merge.concat_wavs(paths, plain, pause_ms=pauses)

    a, b, c = (sf.read(p, dtype="float32")[0] for p in (streamed, in_memory, plain))
    assert len(a) == len(b) == len(c) == total
    assert np.abs(a - b).max() <= 2 / 32768
    gap = slice(RATE + 100, RATE + RATE // 2 - 100)
    assert not c[gap].any()
    assert _db(a[gap]) == pytest.approx(audio_finish.DEFAULT_NOISE_LEVEL_DB, abs=0.7)


def test_natural_pauses_vary_deterministically_and_keep_the_chapter_beat():
    texts = ["Câu một.", "Câu hai.", "Câu ba bị cắt,", "phần còn lại.", "Chương mới."]
    plan = [{"text": text, "is_chapter_start": index == 4} for index, text in enumerate(texts)]
    pauses = audio_merge.build_pause_plan(plan, 500, 2000, natural=True)
    assert pauses == audio_merge.build_pause_plan(plan, 500, 2000, natural=True)
    assert pauses[0] == 0 and pauses[4] == 2000
    assert all(410 <= pause <= 590 for pause in pauses[1:3]) and pauses[1] != pauses[2]
    assert pauses[3] < 400  # hết max_chars giữa câu: nghỉ ngắn
    assert audio_merge.build_pause_plan(plan, 500, 2000) == [0, 500, 500, 500, 2000]
    assert audio_merge.build_pause_plan(plan, 0, 0, natural=True) == [0] * 5


def test_mastering_keeps_the_noise_floor_steady_when_peaks_need_limiting(tmp_path):
    """loudnorm linear=true rơi về chế độ dynamic khi đỉnh chạm trần và làm nền phập phồng."""
    rng = np.random.default_rng(3)
    seconds = 40
    time = np.arange(RATE * seconds) / RATE
    speaking = (time % 2.0) < 1.5
    loud = np.where((time // 10) % 2 == 0, 1.0, 0.45)
    voice = speaking * loud * 0.09 * np.sin(2 * np.pi * 220 * time)
    voice[::RATE // 3] += 0.7 * speaking[::RATE // 3]  # đỉnh nhọn
    path = tmp_path / "patch.wav"
    sf.write(path, voice + 0.0016 * rng.standard_normal(len(time)), RATE, subtype="PCM_16")

    audio_mastering.normalize_wav_in_place(path)

    out, _ = sf.read(path)
    assert len(out) == len(time)
    measured = audio_mastering.measure_loudness(path)
    assert abs(measured.input_i - audio_mastering.TARGET_LUFS) <= audio_mastering.LOUDNESS_TOLERANCE_LU + 0.05
    assert measured.input_tp <= audio_mastering.TARGET_TRUE_PEAK_DBFS + 0.05
    gaps = [_db(out[int((k * 2 + 1.6) * RATE):int((k * 2 + 1.9) * RATE)]) for k in range(seconds // 2)]
    assert max(gaps) - min(gaps) < 1.0

    before = path.read_bytes()
    audio_mastering.normalize_wav_in_place(path)
    assert path.read_bytes() == before
