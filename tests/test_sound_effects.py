"""Đặt hiệu ứng: marker, cụm từ kích hoạt, clip và vị trí trên timeline."""
from __future__ import annotations

import numpy as np
import pytest
import soundfile as sf

from app import repository, sound_effects
from app.db import connect, init_schema
from app.normalization import NormalizationOptions
from app.speech_align import ChunkAlignment, is_cut_short

RATE = 24_000
DOOR = {"marker": "[Đóng cửa]", "triggers": "đóng sầm cửa, sập cửa", "gain_db": 0.0}


def _speech(seconds: float) -> np.ndarray:
    time = np.arange(int(RATE * seconds)) / RATE
    return (0.1 * np.sin(2 * np.pi * 180 * time)).astype(np.float32)


@pytest.fixture
def door(tmp_path):
    path = tmp_path / "door.wav"
    # 44,1 kHz stereo, có lặng đầu: đúng kiểu file người dùng tải về.
    time = np.arange(44_100) / 44_100
    clip = np.concatenate([np.zeros(22_050), 0.8 * np.sin(2 * np.pi * 440 * time)])
    sf.write(path, np.stack([clip, clip], axis=1), 44_100)
    return {**DOOR, "file_path": str(path)}


def _item(text, **extra):
    return {"text": text, "kind": "narration", "is_chapter_start": False, "chapter_title": None, **extra}


# ----------------------------------------------------------------- marker


def test_marker_key_ignores_brackets_case_and_unicode_form():
    import unicodedata

    assert sound_effects.marker_key("[Đóng_Cửa]") == sound_effects.marker_key(
        unicodedata.normalize("NFD", " đóng  cửa ")) == "đóng cửa"


@pytest.mark.parametrize(("source", "expected"), [
    ("Hắn quay lưng [Đóng cửa] rồi đi.", "Hắn quay lưng rồi đi."),
    ("Hắn quay lưng [Đóng cửa].", "Hắn quay lưng."),
    ("Hắn đi. [Đóng cửa]. Trời tối.", "Hắn đi. Trời tối."),
    ("[Đóng cửa] Trời tối.", "Trời tối."),
])
def test_known_markers_leave_clean_text(source, expected):
    text, found = sound_effects.strip_markers(source, frozenset({"đóng cửa"}))
    assert text == expected
    assert [key for key, _ in found] == ["đóng cửa"]


def test_unknown_brackets_are_story_text():
    text = "Hệ thống: [Nhiệm vụ mới] đã mở."
    assert sound_effects.strip_markers(text, frozenset({"đóng cửa"})) == (text, [])


def test_plan_strips_markers_and_pins_them_to_their_chunk():
    before = "Câu mở đầu khá dài để đầy một chunk đầu tiên của chương này."
    text = f"{before} Hắn bước ra ngoài [Đóng cửa] rồi biến mất trong màn đêm tĩnh mịch."
    inputs = {"limit": 70, "clean_text": text, "effect_markers": frozenset({"đóng cửa"})}
    plan = repository.build_chunk_plan_from_inputs(inputs)
    assert not any("[" in item["text"] for item in plan)
    [(item, (key, offset))] = [(item, hit) for item in plan for hit in item.get("effects", [])]
    assert key == "đóng cửa"
    assert item["text"][offset:].startswith("rồi biến mất")
    # Không có marker thì plan không đổi so với trước.
    plain = repository.build_chunk_plan_from_inputs({"limit": 70, "clean_text": text})
    assert any("[Đóng cửa]" in item["text"] for item in plain) and not any("effects" in item for item in plain)


# ---------------------------------------------------------------- cụm từ


def _phrases(text, **extra):
    return [hit[3] for hit in sound_effects.find_triggers([_item(text, **extra)], [DOOR])]


def test_trigger_matches_whole_phrases_only():
    assert _phrases("Hắn tức giận đóng sầm cửa rồi bỏ đi.") == ["đóng sầm cửa"]
    assert _phrases("Hắn Sập  Cửa.") == ["Sập  Cửa"]
    assert _phrases("Hắn đóng sầm cửahàng.") == []


@pytest.mark.parametrize("text", [
    "Hắn không đóng sầm cửa như mọi khi.",
    "Nếu hắn đóng sầm cửa thì hỏng.",
    "Ai vừa đóng sầm cửa vậy?",
    "“Đừng có mà đóng sầm cửa”, nàng nói.",
    '"Hắn vừa đóng sầm cửa", nàng kể.',
])
def test_trigger_skips_what_does_not_happen(text):
    assert _phrases(text) == []


def test_trigger_skips_dialogue_intro_and_titles():
    text = "Hắn đóng sầm cửa."
    assert _phrases(text, kind="dialogue") == []
    assert _phrases(text, is_intro=True) == [] and _phrases(text, is_cta=True) == []
    title = "Đóng sầm cửa"
    assert _phrases(f"Chương 5: {title}. Trời tối.", is_chapter_start=True, chapter_title=title) == []


def test_question_mark_in_the_next_sentence_does_not_matter():
    assert _phrases("Hắn đóng sầm cửa. Ai đó?") == ["đóng sầm cửa"]


# ------------------------------------------------------------ clip + vị trí


def test_clip_is_resampled_trimmed_and_below_the_voice(door):
    clip = sound_effects.load_clip(door, RATE)
    assert len(clip) == pytest.approx(RATE, rel=0.02)  # lặng đầu bị cắt, đúng cao độ
    body = clip[RATE // 10:RATE // 3]
    level = 20 * np.log10(np.sqrt(np.mean(body ** 2)))
    assert -29 < level < -25
    spectrum = np.abs(np.fft.rfft(clip[:RATE // 2]))
    assert np.argmax(spectrum) * 2 == pytest.approx(440, abs=4)
    louder = sound_effects.load_clip({**door, "gain_db": 6}, RATE)
    assert np.abs(louder).max() / np.abs(clip).max() == pytest.approx(2.0, abs=0.05)


def test_unreadable_clip_is_reported_not_swallowed(tmp_path):
    bad = tmp_path / "bad.mp3"
    bad.write_bytes(b"khong phai audio")
    effect = {**DOOR, "file_path": str(bad)}
    result = sound_effects.plan_effects([_item("Hắn đóng sầm cửa.")], [_speech(2)], [2 * RATE], RATE, [0], [effect])
    assert not result.clips and len(result.problems) == 1
    assert "đóng cửa" in result.log_lines()[0]
    assert sound_effects.clip_problem(effect) and sound_effects.clip_problem({**effect, "file_path": "x"})


def test_effect_lands_in_its_own_chunk_whatever_the_patch_length(door):
    filler = [_item("Một câu kể bình thường.") for _ in range(20)]
    plan = [*filler, _item("Hắn bước ra. Rồi đóng sầm cửa.")]
    sources = [_speech(3.0)] * 21
    result = sound_effects.plan_effects(plan, sources, [3 * RATE] * 21, RATE, [0] + [500] * 20, [door])
    [(seconds, key, phrase)] = result.placed
    assert key == "đóng cửa" and phrase == "đóng sầm cửa"
    assert 20 * 3.5 + 2.5 < seconds <= 21 * 3.5 - 0.5 + 0.01 or seconds == pytest.approx(72.9, abs=0.3)


def test_marker_between_chunks_plays_in_the_pause(door):
    plan = [_item("Câu một."), _item("Câu hai.", effects=[("đóng cửa", 0)])]
    result = sound_effects.plan_effects(plan, [_speech(2)] * 2, [2 * RATE] * 2, RATE, [0, 1000], [{**door, "triggers": ""}])
    assert result.placed[0][0] == pytest.approx(2.0)


def test_auto_effects_are_spaced_out_but_markers_are_not(door):
    plan = [_item("Hắn đóng sầm cửa.") for _ in range(10)]
    sources, frames = [_speech(5)] * 10, [5 * RATE] * 10
    auto = sound_effects.plan_effects(plan, sources, frames, RATE, [0] * 10, [door])
    assert len(auto.placed) == 1
    marked = [_item("Trời tối.", effects=[("đóng cửa", 5)]) for _ in range(10)]
    assert len(sound_effects.plan_effects(marked, sources, frames, RATE, [0] * 10, [door]).placed) == 10


def test_alignment_follows_real_pauses():
    # Câu ngắn 1,3 s, nghỉ 0,6 s, câu dài 4 s: chia theo tỉ lệ ký tự sẽ ra 0,95 s.
    text = "Hắn dừng lại. Sau đó hắn chậm rãi bước qua sân, nhìn lên bầu trời đầy sao mà thở dài."
    audio = np.concatenate([_speech(1.3), np.zeros(int(0.6 * RATE), dtype=np.float32), _speech(4.0)])
    boundary = ChunkAlignment(audio, RATE, text).seconds_at(text.index("Sau đó"))
    assert boundary == pytest.approx(1.3, abs=0.05)  # vang lên ngay khi câu trước dứt


def test_cut_short_detection():
    text = " ".join(["từ"] * 60)
    assert is_cut_short(text, 1.3) and not is_cut_short(text, 17.0)
    assert not is_cut_short("Ngắn thôi.", 0.1)


# ------------------------------------------------------------------ thư viện


def _open(path):
    conn = connect(path)
    init_schema(conn)
    return conn


def test_migration_seeds_triggers_once(tmp_path):
    path = str(tmp_path / "app.db")
    conn = _open(path)
    conn.execute("DROP TABLE sound_effect")
    conn.execute("CREATE TABLE sound_effect (id INTEGER PRIMARY KEY, marker TEXT NOT NULL, file_path TEXT NOT NULL, "
                 "description TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)")
    conn.execute("INSERT INTO sound_effect (marker, file_path, created_at) VALUES ('[Đóng cửa]', 'x', 'now')")
    conn.commit()
    conn.close()
    conn = _open(path)
    [row] = repository.list_sound_effects(conn)
    assert "đóng sầm cửa" in row["triggers"] and row["gain_db"] == 0
    # Người dùng xoá hết cụm từ thì lần khởi động sau không được gieo lại.
    repository.update_sound_effect(conn, row["id"], "[Đóng cửa]", "", "", 0)
    conn.commit()
    conn.close()
    conn = _open(path)
    assert repository.list_sound_effects(conn)[0]["triggers"] == ""
    assert repository.sound_effect_markers(conn) == {"đóng cửa"}
    conn.close()


def test_suggested_triggers_match_known_names_by_word():
    assert "cười ha hả" in sound_effects.suggest_triggers("[Cười]")
    assert sound_effects.suggest_triggers("[Nữ khóc]") != sound_effects.suggest_triggers("[Khóc]")
    assert sound_effects.suggest_triggers("[Tiếng gà gáy]") == ""


def test_normalization_keeps_marker_brackets():
    from app.normalization import normalize_text

    assert "[Đóng cửa]" in normalize_text("Hắn đi [Đóng cửa] mất.", NormalizationOptions())
