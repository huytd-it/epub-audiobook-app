"""Nhạc nền theo cảnh, model xác nhận hiệu ứng, biến thể clip và ghi nguồn nhạc."""
from __future__ import annotations

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from app import audio_finish, repository, scene_model, scene_music, sound_catalog, sound_effects, youtube_metadata
from app.chunk_store import ChunkStore, get_chapter_chunk_dir
from app.config import settings
from app.jobqueue.handlers.audiobook_tts import merge_patch_audio

RATE = 24_000
MOODS = list(scene_model.MOODS)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "test.db"))
    monkeypatch.setattr(settings, "enable_worker", False)


def _tone(seconds, frequency=180.0, level=0.1):
    time = np.arange(int(RATE * seconds)) / RATE
    return (level * np.sin(2 * np.pi * frequency * time)).astype(np.float32)


def _scores(*moods, sure=0.8):
    out = np.full((len(moods), len(MOODS)), (1 - sure) / (len(MOODS) - 1), dtype=np.float32)
    for row, mood in enumerate(moods):
        out[row, MOODS.index(mood)] = sure
    return out


def _plan(count, chapters=(0,)):
    return [{"text": f"Câu số {i}.", "kind": "narration", "is_chapter_start": i in chapters,
             "chapter_title": "Chương" if i in chapters else None, "chapter_index": sum(c <= i for c in chapters) - 1}
            for i in range(count)]


@pytest.fixture
def moods(monkeypatch):
    """Model giả: trả về đúng dãy không khí test đặt ra."""
    def use(*names, **kwargs):
        monkeypatch.setattr(scene_model, "available", lambda: True)
        monkeypatch.setattr(scene_music, "mood_scores", lambda plan: _scores(*names, **kwargs)[:len(plan)])
    return use


@pytest.fixture
def track(tmp_path):
    def make(mood, number=1, seconds=90, frequency=1000.0):
        path = tmp_path / f"{mood}{number}.wav"
        sf.write(path, _tone(seconds, frequency, 0.3), RATE)
        return {"id": number, "name": f"Bản {number}", "file_path": str(path), "duration_sec": seconds, "mood": mood,
                "license": f'"Bản {number}" Tác giả\nCC BY 4.0'}
    return make


# ------------------------------------------------------------- chia cảnh


def test_one_odd_chunk_does_not_change_the_music():
    names = ["tense", "tense", "happy", "tense", "tense"]
    assert scene_music.smooth_moods(_scores(*names, sure=0.6), [20] * 5) == [MOODS.index("tense")] * 5


def test_a_lasting_change_switches_the_mood():
    path = scene_music.smooth_moods(_scores(*["sad"] * 4, *["action"] * 4), [25] * 8)
    assert [MOODS[i] for i in path] == ["sad"] * 4 + ["action"] * 4


def test_scenes_stay_inside_a_chapter_and_leave_its_tail():
    plan = _plan(8, chapters=(0, 4))
    starts = [i * 25.0 for i in range(8)]
    scenes = scene_music.find_scenes(plan, _scores(*["tense"] * 8), starts, [s + 24 for s in starts], tail_seconds=18)
    assert scenes == [(0.0, 81.0, "tense"), (100.0, 181.0, "tense")]


@pytest.mark.parametrize("count", [1, 2, 5, 6])
def test_every_other_chunk_is_asked_and_the_rest_filled_in(monkeypatch, count):
    asked = []

    def answer(passages):
        asked.extend(passages)
        return np.array([[i] * len(MOODS) for i in range(len(passages))], dtype=np.float32)

    monkeypatch.setattr(scene_model, "mood_probabilities", answer)
    scores = scene_music.mood_scores(_plan(count))
    assert len(scores) == count and len(asked) == count // 2 + 1
    # Chunk nào cũng nằm trong ít nhất một đoạn đã hỏi.
    assert all(any(f"Câu số {i}." in passage for passage in asked) for i in range(count))
    if count > 2:
        assert scores[1][0] == pytest.approx((scores[0][0] + scores[2][0]) / 2)


def test_neutral_short_and_unsure_passages_get_no_music():
    starts = [i * 25.0 for i in range(6)]
    ends = [s + 24 for s in starts]
    assert scene_music.find_scenes(_plan(6), _scores(*["none"] * 6), starts, ends) == []
    assert scene_music.find_scenes(_plan(6), _scores("none", "none", "sad", "none", "none", "none", sure=0.95), starts, ends) == []
    assert scene_music.find_scenes(_plan(6), _scores(*["sad"] * 6, sure=0.2), starts, ends) == []


def test_scene_split_between_related_moods_still_gets_music():
    # Cảnh ma quái: vừa căng thẳng vừa rùng rợn vừa hành động, không loại nào quá bán.
    row = np.full(len(MOODS), 0.02)
    for mood, share in (("tense", 0.38), ("horror", 0.27), ("action", 0.15), ("none", 0.08)):
        row[MOODS.index(mood)] = share
    starts = [i * 25.0 for i in range(4)]
    ends = [s + 24 for s in starts]
    assert scene_music.find_scenes(_plan(4), np.array([row] * 4), starts, ends) == [(0.0, 99.0, "tense")]
    # Cùng không khí ấy nhưng phần lớn là kể chuyện trung tính thì để trống.
    row[MOODS.index("none")] = 0.5
    assert scene_music.find_scenes(_plan(4), np.array([row] * 4), starts, ends) == []


# ------------------------------------------------------------ chọn nhạc


def _music_plan(names, tracks, seconds=25):
    plan = _plan(len(names))
    return scene_music.plan_music(plan, [RATE * seconds] * len(names), RATE, [0] * len(names),
                                  scene_music.MusicLibrary(tracks, -22.0), seed="001.wav")


def test_long_scene_rests_then_uses_another_track(moods, track):
    moods(*["tense"] * 10)
    result = _music_plan(["tense"] * 10, [track("tense", 1), track("tense", 2)])
    first, second = result.cues
    assert first["music_id"] != second["music_id"]
    assert second["start_seconds"] - first["end_seconds"] == scene_music.REST_SECONDS
    assert first["end_seconds"] - first["start_seconds"] <= 90
    assert _music_plan(["tense"] * 10, [track("tense", 1), track("tense", 2)]).cues == result.cues


def test_missing_pieces_are_reported_not_raised(monkeypatch, moods, track):
    assert "kho nhạc" in _music_plan(["sad"] * 4, []).problems[0]
    assert "chưa có model" in _music_plan(["sad"] * 4, [track("sad")]).problems[0]
    moods(*["sad"] * 4)
    assert _music_plan(["sad"] * 4, [track("happy")]).cues == []

    def broken(_):
        raise RuntimeError("hỏng")

    monkeypatch.setattr(scene_music, "mood_scores", broken)
    assert "hỏng" in _music_plan(["sad"] * 4, [track("sad")]).problems[0]


# ------------------------------------------------------------------ trộn


def test_bed_fades_sits_below_the_voice_and_is_block_independent():
    track = (np.ones(RATE * 10) * 32767 * 0.1).astype(np.int16)
    bed = audio_finish.MusicBed(RATE, RATE * 9, 0.5, RATE, RATE, lambda: track)
    silence = np.zeros(RATE * 10, dtype=np.float32)
    whole = audio_finish.PatchMixer(RATE, len(silence), None, beds=[bed])(silence, 0)
    mixer = audio_finish.PatchMixer(RATE, len(silence), None, beds=[bed])
    parts = np.concatenate([mixer(silence[at:at + 7001], at) for at in range(0, len(silence), 7001)])
    np.testing.assert_allclose(parts, whole, atol=1e-6)
    level = 0.05 * 10 ** (-3 / 20)
    assert np.abs(whole[:RATE]).max() == np.abs(whole[RATE * 9:]).max() == 0
    assert whole[RATE + 200] < level * 0.01 and whole[RATE * 5] == pytest.approx(level, rel=0.01)
    assert whole[int(RATE * 8.5)] == pytest.approx(level / 2, rel=0.02)


def test_track_shorter_than_its_cue_ends_quietly():
    track = np.full(RATE * 3, 3000, dtype=np.int16)
    out = np.zeros(RATE * 6, dtype=np.float32)
    audio_finish.MusicBed(0, RATE * 6, 1.0, 10, RATE, lambda: track).add_to(out, 0)
    assert abs(out[RATE * 3 - 2]) < 1e-4 and np.abs(out[RATE * 3:]).max() == 0


def test_merged_patch_has_music_only_in_its_scene(tmp_path, moods, track):
    names = ["none"] * 3 + ["sad"] * 4 + ["none"] * 3
    moods(*names, sure=0.9)
    paths = []
    for index in range(len(names)):
        paths.append(str(tmp_path / f"chunk{index}.wav"))
        sf.write(paths[-1], _tone(20), RATE)
    out = tmp_path / "001.wav"
    finish = audio_finish.validate_finish({"noise_color": "off", "auto_music": True})
    library = scene_music.MusicLibrary([track("sad")], -22.0)
    notes = merge_patch_audio(_plan(len(names)), paths, [20 * RATE] * len(names), RATE, [0] * len(names), str(out),
                              effects=[], music=library, finish=finish)
    audio, _ = sf.read(out)

    def music_db(at):
        spectrum = np.abs(np.fft.rfft(audio[int(at * RATE):int((at + 4) * RATE)] * np.hanning(4 * RATE)))
        return 20 * np.log10(spectrum[4 * 995:4 * 1005].max() / spectrum[4 * 175:4 * 185].max() + 1e-9)

    # Giọng test có RMS -23 dBFS, mức nhạc tính theo giọng chuẩn -20 dBFS.
    assert music_db(90) == pytest.approx(-22 - 0.5 + 3, abs=1.5)
    assert music_db(30) < -60 and music_db(170) < -60
    assert any("Buồn: Bản 1" in line for line in notes)
    assert scene_music.read_credits(out) == [{"name": "Bản 1", "license": '"Bản 1" Tác giả\nCC BY 4.0'}]
    # Ghép lại không có nhạc thì phần ghi nguồn cũng phải hết.
    merge_patch_audio(_plan(len(names)), paths, [20 * RATE] * len(names), RATE, [0] * len(names), str(out),
                      effects=[], finish=finish)
    assert scene_music.read_credits(out) == []


# -------------------------------------------------------- hiệu ứng + model


def _effect(tmp_path, name, marker="[Đóng cửa]", triggers="đóng sầm cửa"):
    path = tmp_path / f"{name}.wav"
    sf.write(path, _tone(0.5, 600 if name == "a" else 900, 0.5), RATE)
    return {"marker": marker, "triggers": triggers, "gain_db": 0.0, "file_path": str(path)}


def _place(texts, effects, seconds=100):
    plan = [{"text": text, "kind": "narration", "is_chapter_start": False, "chapter_title": None} for text in texts]
    sources = [_tone(seconds) for _ in texts]
    return sound_effects.plan_effects(plan, sources, [len(s) for s in sources], RATE, [0] * len(texts), effects, seed="x")


def test_model_decides_which_phrases_become_sounds(tmp_path, monkeypatch):
    asked = []

    def judge(requests):
        asked.extend(requests)
        return np.array([0.9 if "Lan" in passage else 0.1 for _, passage in requests], dtype=np.float32)

    monkeypatch.setattr(scene_model, "available", lambda: True)
    monkeypatch.setattr(scene_model, "effect_probabilities", judge)
    result = _place(["Lan đóng sầm cửa.", "Cơ hội ấy như đã bị cuộc đời đóng sầm cửa."], [_effect(tmp_path, "a")])
    assert len(result.placed) == 1 and result.placed[0][0] < 100
    assert asked[0][0] == "a door slamming shut" and "« đóng sầm cửa »" in asked[0][1]


def test_surest_phrase_wins_the_spacing(tmp_path, monkeypatch):
    monkeypatch.setattr(scene_model, "available", lambda: True)
    monkeypatch.setattr(scene_model, "effect_probabilities", lambda requests: np.array([0.65, 0.95], dtype=np.float32))
    result = _place(["Hắn đóng sầm cửa.", "Lan đóng sầm cửa."], [_effect(tmp_path, "a")], seconds=20)
    assert len(result.placed) == 1 and result.placed[0][0] > 20


def test_variants_take_turns(tmp_path):
    effects = [_effect(tmp_path, "a"), _effect(tmp_path, "b")]
    result = _place(["Hắn đóng sầm cửa."] * 3, effects)
    first, second, third = (clip for _, clip in result.clips)
    assert not np.array_equal(first, second) and np.array_equal(first, third)


def test_catalog_phrases_belong_to_one_entry_each():
    owners = {}
    for effect in sound_catalog.CATALOG:
        assert sound_catalog.find(sound_effects.marker_key(effect.marker)) is effect
        for phrase in sound_effects.clean_triggers(effect.triggers).split(", "):
            assert owners.setdefault(phrase, effect.marker) == effect.marker, phrase


# ------------------------------------------------------------- API, nguồn


def _client():
    from app.main import app

    return TestClient(app)


def test_music_mood_api_feeds_the_library(track):
    with _client() as client:
        conn = client.app.state.conn
        item = track("sad")
        music = repository.create_music(conn, name="A", file_path=item["file_path"], duration_sec=90)
        assert client.post(f"/music/{music.id}/mood", json={"mood": "none"}).status_code == 400
        assert client.post(f"/music/{music.id}/mood", json={"mood": "sad"}).status_code == 200
        listed = client.get("/music/list").json()
        assert listed["music"][0]["mood"] == "sad" and "none" not in [m["value"] for m in listed["moods"]]
        assert scene_music.load_library(conn, None, {"auto_music": False}) is None
        library = scene_music.load_library(conn, None, audio_finish.validate_finish({"auto_music": True}))
        assert [t["mood"] for t in library.tracks] == ["sad"]
        repository.delete_music(conn, music.id)
        assert repository.list_scene_music(conn) == [] and repository.music_moods(conn) == {}


def test_effect_variants_share_marker_and_phrases():
    import io

    with _client() as client:
        for _ in range(2):
            data = io.BytesIO()
            sf.write(data, _tone(0.5), RATE, format="WAV")
            assert client.post("/effects/add", data={"marker": "[Đóng cửa]"},
                               files={"file": ("a.wav", data.getvalue())}).status_code == 200
        first, second = client.get("/effects/list").json()["effects"]
        assert first["file_path"] != second["file_path"] and first["triggers"] == second["triggers"]
        client.post(f"/effects/{first['id']}/edit", json={"marker": "[Sập cửa]", "triggers": "sập cửa", "gain_db": -3})
        first, second = client.get("/effects/list").json()["effects"]
        assert (second["marker"], second["triggers"]) == ("[Sập cửa]", "sập cửa")
        assert sorted([first["gain_db"], second["gain_db"]]) == [-3, 0]


def test_preview_finds_a_scene_with_music(moods, track):
    from urllib.parse import unquote

    chunks = ChunkStore(get_chapter_chunk_dir(1, 0))
    chunks.dir.mkdir(parents=True)
    for index in range(12):
        sf.write(chunks.path(index), _tone(20), RATE)
        chunks.record(index, key="k", text=f"Câu số {index}.", frames=20 * RATE, sample_rate=RATE)
    moods(*["sad"] * 12)
    with _client() as client:
        conn = client.app.state.conn
        music = repository.create_music(conn, name="Bản buồn", file_path=track("sad")["file_path"], duration_sec=90)
        repository.set_music_mood(conn, music.id, "sad")
        response = client.post("/production-settings/audio-preview", json={"book_id": 1, "audio": {"auto_music": True}})
    assert response.status_code == 200
    assert "Buồn: Bản buồn" in unquote(response.headers["X-Preview-Notes"])


def test_description_credits_each_track_and_states_the_licence_once():
    tracks = [{"name": n, "license": f'"{n}" Kevin MacLeod\nLicensed under CC BY 4.0\nhttp://example/by'} for n in ("A", "B")]
    lines = youtube_metadata._scene_music_lines(tracks)
    assert lines[1:] == ['"A" Kevin MacLeod', '"B" Kevin MacLeod', "Licensed under CC BY 4.0", "http://example/by"]
    assert youtube_metadata._scene_music_lines([]) == []
