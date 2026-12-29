"""Nền ồn + hiệu ứng qua đường chạy thật: API cấu hình, nghe thử và job TTS."""
from __future__ import annotations

import io
from datetime import datetime, timezone

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from app import db, repository
from app.chunk_store import ChunkStore, get_chapter_chunk_dir
from app.config import settings
from app.jobqueue import joblog, store
from app.jobqueue.context import JobContext
from app.jobqueue.handlers import audiobook_tts
from app.jobqueue.joblog import JobLogger
from app.production_defaults import get_effective_audio_config

RATE = 24_000
TEXT = ("Đêm ấy trời đổ mưa rất to và gió thổi ào ào ngoài hiên nhà cũ. "
        "Hắn tức giận đóng sầm cửa. Rồi mọi thứ lại chìm vào im lặng như chưa từng có gì.")


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "test.db"))
    monkeypatch.setattr(settings, "enable_worker", False)


def _book(conn, text=TEXT):
    now = datetime.now(timezone.utc).isoformat()
    conn.execute("INSERT INTO book (id, title, original_filename, epub_path, patch_size, status, created_at, updated_at) "
                 "VALUES (1, 'Sách', 'a.epub', '/tmp/a.epub', 10, 'ready', ?, ?)", (now, now))
    conn.execute("INSERT INTO chapter (book_id, chapter_index, title, text, char_count) VALUES (1, 0, 'Chương 1', ?, ?)",
                 (text, len(text)))
    patch_id = conn.execute(
        "INSERT INTO patch (book_id, patch_index, chapter_start, chapter_end, status, attempt_count, created_at, updated_at) "
        "VALUES (1, 0, 0, 0, 'pending', 0, ?, ?)", (now, now)).lastrowid
    conn.commit()
    return patch_id


def _client():
    from app.main import app

    return TestClient(app)


def _tone(seconds, frequency=180.0):
    time = np.arange(int(RATE * seconds)) / RATE
    return (0.1 * np.sin(2 * np.pi * frequency * time)).astype(np.float32)


# --------------------------------------------------------------- cấu hình


def test_book_audio_settings_keep_finish_when_the_client_does_not_send_it():
    base = {"model_id": "edge-tts", "voice_id": "", "max_chars": 400}
    with _client() as client:
        _book(client.app.state.conn)
        assert client.get("/books/1/audio-settings").json()["noise_color"] == "white"
        saved = client.post("/books/1/audio-settings", json={
            **base, "noise_color": "pink", "noise_level_db": -50, "natural_pauses": False}).json()
        assert (saved["noise_color"], saved["noise_level_db"], saved["natural_pauses"]) == ("pink", -50, False)
        client.post("/books/1/audio-settings", json=base)
        kept = client.get("/books/1/audio-settings").json()
    assert (kept["noise_color"], kept["noise_level_db"], kept["natural_pauses"]) == ("pink", -50, False)


def test_global_finish_reaches_inheriting_books():
    with _client() as client:
        conn = client.app.state.conn
        _book(conn)
        client.post("/production-settings", json={"audio": {"noise_color": "brown", "noise_level_db": -48}})
        audio = get_effective_audio_config(conn, repository.get_book(conn, 1))
    assert (audio["noise_color"], audio["noise_level_db"], audio["natural_pauses"]) == ("brown", -48, True)


def test_preview_mixes_unsaved_settings_into_real_chunks():
    chunks = ChunkStore(get_chapter_chunk_dir(1, 0))
    chunks.dir.mkdir(parents=True)
    body = {"book_id": 1, "audio": {"noise_color": "white", "noise_level_db": -50, "chunk_pause_ms": 1000}}
    with _client() as client:
        assert client.post("/production-settings/audio-preview", json=body).status_code == 404
        for index in range(4):
            sf.write(chunks.path(index), _tone(8), RATE)
            chunks.record(index, key="k", text=f"Câu số {index}.", frames=8 * RATE, sample_rate=RATE)
        noisy = client.post("/production-settings/audio-preview", json=body)
        body["audio"]["noise_color"] = "off"
        clean = client.post("/production-settings/audio-preview", json=body)
    assert noisy.status_code == clean.status_code == 200
    (a, rate), (b, _) = (sf.read(io.BytesIO(r.content)) for r in (noisy, clean))
    assert rate == RATE and len(a) == len(b) > 24 * RATE
    gap = slice(int(8.1 * RATE), int(8.6 * RATE))
    assert np.abs(b[gap]).max() < 1e-3 < np.sqrt(np.mean(a[gap] ** 2)) * 2


# ---------------------------------------------------------------- hiệu ứng


def _wav_bytes(audio, rate):
    out = io.BytesIO()
    sf.write(out, audio, rate, format="WAV")
    return out.getvalue()


def test_effect_library_suggests_edits_and_reports_bad_files():
    with _client() as client:
        good = {"file": ("d.wav", _wav_bytes(_tone(1, 440), 44_100), "audio/wav")}
        client.post("/effects/add", data={"marker": "[Đóng cửa]"}, files=good)
        client.post("/effects/add", data={"marker": "[Hỏng]", "triggers": "a b,  c d ,a b"},
                    files={"file": ("x.wav", b"\x00" * 100, "audio/wav")})
        first, second = sorted(client.get("/effects/list").json()["effects"], key=lambda e: e["id"])
        assert "đóng sầm cửa" in first["triggers"] and first["problem"] == ""
        assert second["triggers"] == "a b, c d" and second["problem"]
        client.post(f"/effects/{first['id']}/edit",
                    json={"marker": "[Đóng cửa]", "description": "", "triggers": "", "gain_db": 99})
        client.post(f"/effects/{second['id']}/edit", json={"marker": "[Hỏng]", "description": "x"})
        first, second = sorted(client.get("/effects/list").json()["effects"], key=lambda e: e["id"])
    assert first["triggers"] == "" and first["gain_db"] == 12
    assert second["triggers"] == "a b, c d" and second["gain_db"] == 0


# ----------------------------------------------------------------- job TTS


class _Engine:
    sample_rate = RATE

    def __init__(self, seconds=None):
        self.calls, self.seconds = [], seconds or (lambda call, text: len(text.split()) / 3.5)

    def synthesize_chunk(self, text, reference_wav_path=None, prompt_text=None):
        self.calls.append(text)
        return _tone(self.seconds(len(self.calls), text))


def _run(tmp_path, monkeypatch, engine, name="a.db", **payload):
    conn = db.connect(str(tmp_path / name))
    db.init_schema(conn)
    patch_id = _book(conn)
    effect = tmp_path / "door.wav"
    sf.write(effect, 0.5 * np.sin(2 * np.pi * 2000 * np.arange(44_100) / 44_100), 44_100)
    repository.create_sound_effect(conn, None, "[Đóng cửa]", str(effect), triggers="đóng sầm cửa")
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: engine)
    job_id = store.enqueue(conn, "audiobook_tts", payload={"patch_id": patch_id, **payload}, book_id=1)
    ctx = JobContext(store.claim(conn, "audiobook_tts", "w"), conn, JobLogger(job_id, "audiobook_tts"), lambda: False)
    result = audiobook_tts.handle(ctx)
    ctx.close()
    audio, rate = sf.read(result["audio_path"])
    return audio, rate, joblog.tail(job_id)


@pytest.mark.parametrize("write_chunk_files", [True, False])
def test_job_places_the_effect_right_after_its_phrase(tmp_path, monkeypatch, write_chunk_files):
    monkeypatch.setattr(settings, "tts_write_chunk_files", write_chunk_files)
    audio, rate, log = _run(tmp_path, monkeypatch, _Engine(), with_effects=True)
    assert "hiệu ứng: đặt 1 chỗ" in log and "đóng sầm cửa" in log
    # Tiếng hiệu ứng ở 2 kHz, giọng giả ở 180 Hz: tìm lúc 2 kHz bật lên.
    window = rate // 20
    frames = audio[:len(audio) // window * window].reshape(-1, window)
    energy = np.abs(np.fft.rfft(frames, axis=1))[:, round(2000 * window / rate)]
    onset = float(np.flatnonzero(energy > energy.max() * 0.3)[0]) * window / rate
    words_before = len(TEXT[:TEXT.index("đóng sầm cửa") + len("đóng sầm cửa")].split())
    title_words = 2  # "Chương 1" đứng đầu chunk mở chương
    assert onset == pytest.approx((words_before + title_words) / 3.5, abs=1.0)


def test_job_without_effects_only_adds_the_bed(tmp_path, monkeypatch):
    _, _, log = _run(tmp_path, monkeypatch, _Engine(), with_effects=False)
    assert "hiệu ứng" not in log


@pytest.mark.parametrize("write_chunk_files", [True, False])
def test_sampling_engine_rereads_a_truncated_chunk(tmp_path, monkeypatch, write_chunk_files):
    monkeypatch.setattr(settings, "tts_write_chunk_files", write_chunk_files)
    engine = _Engine(lambda call, text: 0.5 if call == 1 else len(text.split()) / 3.5)
    audio, rate, log = _run(tmp_path, monkeypatch, engine, tts_engine="zerotts")
    assert "đọc cụt" in log and engine.calls[0] == engine.calls[1]
    assert len(audio) / rate > 8


def test_deterministic_engine_is_not_reread(tmp_path, monkeypatch):
    engine = _Engine(lambda call, text: 0.5)
    _run(tmp_path, monkeypatch, engine, tts_engine="edge-tts")
    assert len(engine.calls) == len(set(engine.calls))
