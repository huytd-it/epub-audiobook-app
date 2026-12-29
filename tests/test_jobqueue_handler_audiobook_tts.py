"""Handler audiobook_tts: synthesize, ghi tiến độ, resume, và nối chuỗi sang video."""
from __future__ import annotations

from datetime import datetime, timezone

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from app import db, repository
from app.config import settings
from app.jobqueue import joblog, store
from app.jobqueue.context import JobContext
from app.jobqueue.joblog import JobLogger
from app.jobqueue.handlers import audiobook_tts
from app.jobqueue.models import JobFatalError


class _FakeEngine:
    sample_rate = 24000

    def __init__(self):
        self.calls = []

    def synthesize_chunk(self, text, reference_wav_path=None, prompt_text=None):
        self.calls.append(text)
        return np.zeros(self.sample_rate // 10, dtype="float32")


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    yield


def _book_with_patch(conn, *, text="Câu một. Câu hai. Câu ba."):
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO book (id, title, original_filename, epub_path, patch_size,
                              status, created_at, updated_at)
           VALUES (1, 'Sách', 'a.epub', '/tmp/a.epub', 10, 'ready', ?, ?)""", (now, now))
    conn.execute(
        """INSERT INTO chapter (book_id, chapter_index, title, text, char_count)
           VALUES (1, 0, 'Chương 1', ?, ?)""", (text, len(text)))
    cur = conn.execute(
        """INSERT INTO patch (book_id, patch_index, chapter_start, chapter_end, status,
                               attempt_count, created_at, updated_at)
           VALUES (1, 0, 0, 0, 'pending', 0, ?, ?)""", (now, now))
    conn.commit()
    return cur.lastrowid


def _ctx(conn, job_type="audiobook_tts", **payload):
    job_id = store.enqueue(conn, job_type, payload=payload, book_id=1)
    job = store.claim(conn, job_type, "w")
    return JobContext(job, conn, JobLogger(job_id, job_type), lambda: False), job_id


def test_missing_patch_is_a_fatal_error(tmp_path):
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    ctx, _ = _ctx(conn, patch_id=999)
    with pytest.raises(JobFatalError):
        audiobook_tts.handle(ctx)


def test_patch_with_no_speakable_text_is_fatal(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn, text="   ")
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: _FakeEngine())
    ctx, _ = _ctx(conn, patch_id=patch_id)
    with pytest.raises(JobFatalError):
        audiobook_tts.handle(ctx)
    assert repository.get_patch(conn, patch_id).status == "failed"


def test_successful_run_writes_audio_and_marks_the_patch_done(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn)
    engine = _FakeEngine()
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: engine)
    ctx, job_id = _ctx(conn, patch_id=patch_id)
    result = audiobook_tts.handle(ctx)
    patch = repository.get_patch(conn, patch_id)
    assert patch.status == "done"
    assert patch.audio_path == result["audio_path"]
    assert sf.info(result["audio_path"]).frames > 0
    assert engine.calls


def test_retry_skips_tts_when_valid_audio_result_already_exists(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "existing.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn)
    conn.execute(
        "UPDATE book SET auto_create_video=1, auto_upload_youtube=0 WHERE id=1")
    conn.commit()
    audio = tmp_path / "existing.wav"
    sf.write(audio, np.zeros(2400, dtype="float32"), 24000)
    conn.execute(
        "UPDATE patch SET status='failed', audio_path=?, error_message='worker interrupted' WHERE id=?",
        (str(audio), patch_id),
    )
    conn.commit()
    monkeypatch.setattr(
        audiobook_tts, "get_engine",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("TTS must be skipped")),
    )
    ctx, _ = _ctx(conn, patch_id=patch_id, auto_create_video=True)

    result = audiobook_tts.handle(ctx)

    assert result["skipped"] is True
    assert result["audio_path"] == str(audio)
    assert repository.get_patch(conn, patch_id).status == "done"
    jobs = store.list_jobs(conn, job_type="patch_video")
    assert len(jobs) == 1
    assert jobs[0].payload["patch_id"] == patch_id


def test_run_without_chunk_files_writes_audio_and_progress(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn)
    engine = _FakeEngine()
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: engine)
    monkeypatch.setattr(settings, "tts_write_chunk_files", False)
    ctx, job_id = _ctx(conn, patch_id=patch_id)

    result = audiobook_tts.handle(ctx)
    ctx.flush()

    job = store.get(conn, job_id)
    assert sf.info(result["audio_path"]).frames > 0
    assert job.progress_current == job.progress_total == result["chunks"]
    assert not (tmp_path / "books" / "1" / "patches" / f"{patch_id}_chunks").exists()


def test_progress_is_reported_per_chunk(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn)
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: _FakeEngine())
    ctx, job_id = _ctx(conn, patch_id=patch_id)
    audiobook_tts.handle(ctx)
    ctx.flush()
    job = store.get(conn, job_id)
    assert job.progress_total > 0
    assert job.progress_current == job.progress_total
    assert job.phase == "synthesizing"


def test_job_log_carries_each_chunks_text_and_synthesized_duration(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn, text="Câu một. Câu hai. Câu ba.")
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: _FakeEngine())
    ctx, job_id = _ctx(conn, patch_id=patch_id)
    audiobook_tts.handle(ctx)
    ctx.close()

    log_text = joblog.tail(job_id)
    assert "Câu một. Câu hai. Câu ba." in log_text
    assert "xong: 0.1s audio" in log_text


def test_job_log_carries_chunk_text_in_the_write_chunk_files_branch(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn, text="Câu một. Câu hai. Câu ba.")
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: _FakeEngine())
    monkeypatch.setattr(settings, "tts_write_chunk_files", True)
    ctx, job_id = _ctx(conn, patch_id=patch_id)
    audiobook_tts.handle(ctx)
    ctx.close()

    log_text = joblog.tail(job_id)
    assert "Câu một. Câu hai. Câu ba." in log_text
    assert "xong: 0.1s audio" in log_text


def test_next_chunk_index_is_persisted_so_a_rerun_resumes(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn)
    engine = _FakeEngine()
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: engine)
    ctx, job_id = _ctx(conn, patch_id=patch_id)
    audiobook_tts.handle(ctx)
    first_calls = len(engine.calls)
    store.finish(conn, job_id, result={})
    repository._update_status(conn, "patch", patch_id, status="pending")
    ctx2, _ = _ctx(conn, patch_id=patch_id)
    audiobook_tts.handle(ctx2)
    assert len(engine.calls) == first_calls


def test_model_config_change_invalidates_chunks_and_restarts_at_zero(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn, text="Câu một rất dài. Câu hai rất dài. Câu ba rất dài. Câu bốn rất dài.")
    state = {"cfg": "a"}
    engine = _FakeEngine()
    engine.config_fingerprint = lambda: state["cfg"]
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: engine)

    ctx, job_id = _ctx(conn, patch_id=patch_id, tts_engine="edge-tts")
    audiobook_tts.handle(ctx)
    first_calls = len(engine.calls)
    store.finish(conn, job_id, result={})

    # Same model/config + text => resume, nothing regenerated.
    repository._update_status(conn, "patch", patch_id, status="pending")
    ctx2, job_id2 = _ctx(conn, patch_id=patch_id, tts_engine="edge-tts")
    audiobook_tts.handle(ctx2)
    assert len(engine.calls) == first_calls
    store.finish(conn, job_id2, result={})

    # Model/config fingerprint changed => stale chunks wiped, restart at zero.
    state["cfg"] = "b"
    repository._update_status(conn, "patch", patch_id, status="pending")
    ctx3, _ = _ctx(conn, patch_id=patch_id, tts_engine="edge-tts")
    audiobook_tts.handle(ctx3)
    assert len(engine.calls) > first_calls


def test_handle_keeps_the_job_alive_through_synthesis_and_finalize(tmp_path, monkeypatch):
    """Model load, chunk synthesis và gộp final.wav đều im lặng lâu; job phải nằm
    trong keep_alive suốt hai giai đoạn đó, nếu không reaper sẽ trả nó về 'pending'
    dù nó đang chạy (xem runner._reaper / store.reap_stale)."""
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn)
    audio = tmp_path / "patch.wav"
    sf.write(audio, np.zeros(2400, dtype="float32"), 24000)

    events = []

    class KeepAlive:
        def __enter__(self):
            events.append("enter")

        def __exit__(self, *args):
            events.append("exit")

    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: _FakeEngine())
    monkeypatch.setattr(
        audiobook_tts, "synthesize_patch",
        lambda *a, **k: events.append("synthesize") or (str(audio), 3),
    )
    monkeypatch.setattr(
        audiobook_tts, "finalize_book_if_ready",
        lambda *a, **k: events.append("finalize"),
    )

    ctx, _ = _ctx(conn, patch_id=patch_id)
    monkeypatch.setattr(ctx, "keep_alive", lambda: KeepAlive())
    audiobook_tts.handle(ctx)

    assert events == ["enter", "synthesize", "exit", "enter", "finalize", "exit"]


def test_cancel_between_chunks_stops_the_run(tmp_path, monkeypatch):
    import asyncio
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn, text="Một. Hai. Ba. Bốn. Năm. Sáu. Bảy. Tám.")
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: _FakeEngine())
    job_id = store.enqueue(conn, "audiobook_tts", payload={"patch_id": patch_id}, book_id=1)
    job = store.claim(conn, "audiobook_tts", "w")
    ctx = JobContext(job, conn, JobLogger(job_id, "audiobook_tts"), lambda: True)
    with pytest.raises(asyncio.CancelledError):
        audiobook_tts.handle(ctx)
    assert repository.get_patch(conn, patch_id).status != "done"


def test_finishing_the_last_patch_enqueues_a_video_job(tmp_path, monkeypatch):
    # Legacy book (patch automation off): finalize_book_if_ready still owns the
    # book-level video auto-render.
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn)
    conn.execute(
        "UPDATE book SET background_image_path='/tmp/bg.jpg', auto_create_video=0 WHERE id=1")
    conn.commit()
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: _FakeEngine())
    ctx, _ = _ctx(conn, patch_id=patch_id)
    audiobook_tts.handle(ctx)
    assert repository.get_book(conn, 1).final_audio_path is not None
    video_jobs = store.list_jobs(conn, job_type="video")
    assert len(video_jobs) == 1
    assert video_jobs[0].payload["book_job_id"] == repository.get_book_job(conn, 1, "video").id


def test_finishing_the_last_patch_skips_book_video_when_patch_automation_is_on(tmp_path, monkeypatch):
    # book.auto_create_video defaults to 1: the per-patch pipeline (enqueue_patch_video,
    # called earlier in _finish_audio_result) already owns rendering/uploading for this
    # book, so the legacy book-level video job must NOT also be auto-enqueued — doing so
    # produced a duplicate video + duplicate YouTube upload for the same book.
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn)
    conn.execute("UPDATE book SET background_image_path='/tmp/bg.jpg' WHERE id=1")
    conn.commit()
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: _FakeEngine())
    ctx, _ = _ctx(conn, patch_id=patch_id)
    audiobook_tts.handle(ctx)
    assert repository.get_book(conn, 1).final_audio_path is not None
    assert store.list_jobs(conn, job_type="video") == []


def test_no_video_job_when_the_book_has_no_image(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn)
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: _FakeEngine())
    ctx, _ = _ctx(conn, patch_id=patch_id)
    audiobook_tts.handle(ctx)
    assert store.list_jobs(conn, job_type="video") == []


@pytest.mark.parametrize("write_chunk_files", [True, False])
def test_synthesize_patch_writes_a_subtitle_sidecar(tmp_path, monkeypatch, write_chunk_files):
    monkeypatch.setattr(settings, "tts_write_chunk_files", write_chunk_files)
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn, text="Câu một. Câu hai. Câu ba.")
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: _FakeEngine())
    ctx, _ = _ctx(conn, patch_id=patch_id)
    audiobook_tts.handle(ctx)

    patch = repository.get_patch(conn, patch_id)
    from pathlib import Path
    subtitle_path = Path(patch.audio_path).with_suffix(".ass")
    assert subtitle_path.is_file()
    content = subtitle_path.read_text(encoding="utf-8")
    assert "[Events]" in content
    assert "Dialogue:" in content
    assert "Câu một" in content


def test_subtitle_sidecar_survives_a_generation_failure(tmp_path, monkeypatch):
    """A caption bug must never take down an otherwise-good TTS run (see
    subtitle_gen.try_generate's docstring)."""
    from app import subtitle_gen
    monkeypatch.setattr(subtitle_gen, "build_cues", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn)
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: _FakeEngine())
    ctx, _ = _ctx(conn, patch_id=patch_id)
    audiobook_tts.handle(ctx)
    assert repository.get_patch(conn, patch_id).status == "done"


def _two_chapter_plan(second_text="Chương hai câu một."):
    def build(_inputs):
        return [
            {"text": "Chương một câu một.", "chapter_index": 0, "chapter_title": "A", "is_chapter_start": True},
            {"text": "Chương một câu hai.", "chapter_index": 0, "chapter_title": "A", "is_chapter_start": False},
            {"text": second_text, "chapter_index": 1, "chapter_title": "B", "is_chapter_start": True},
        ]
    return build


def test_regenerating_a_patch_only_resynthesizes_the_changed_chapter(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "tts_write_chunk_files", True)
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn)
    engine = _FakeEngine()
    seen = []
    orig = engine.synthesize_chunk
    engine.synthesize_chunk = lambda text, **k: (seen.append(text), orig(text, **k))[1]
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: engine)

    monkeypatch.setattr(repository, "build_chunk_plan_from_inputs", _two_chapter_plan())
    ctx, _ = _ctx(conn, patch_id=patch_id)
    audiobook_tts.handle(ctx)
    first_audio = Path(repository.get_patch(conn, patch_id).audio_path)
    first_frames = sf.info(str(first_audio)).frames
    assert len(seen) == 3

    # Chapter 2's text changes: regenerate the patch; chapter 1 must come from cache.
    seen.clear()
    first_audio.unlink()
    repository.mark_patch_failed(conn, patch_id, "x")
    monkeypatch.setattr(repository, "build_chunk_plan_from_inputs", _two_chapter_plan("Chương hai đã sửa."))
    audiobook_tts.handle(ctx)
    assert seen == ["Chương hai đã sửa."]
    assert sf.info(str(first_audio)).frames == first_frames


def test_zerotts_runs_parallel_chunk_synthesis_with_isolated_worker_engines(tmp_path, monkeypatch):
    import time
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn, text="Đoạn 1. Đoạn 2. Đoạn 3. Đoạn 4.")

    engines_created = []

    class _ZeroTTSFakeEngine(_FakeEngine):
        active_providers = ["CPUExecutionProvider"]

        def __init__(self):
            super().__init__()
            engines_created.append(self)

        def synthesize_chunk(self, text, **kwargs):
            time.sleep(0.02)
            return super().synthesize_chunk(text, **kwargs)

    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: _ZeroTTSFakeEngine())
    monkeypatch.setattr(audiobook_tts, "get_worker_engine", lambda *a, **k: _ZeroTTSFakeEngine())
    monkeypatch.setattr(settings, "tts_write_chunk_files", True)

    ctx, job_id = _ctx(conn, patch_id=patch_id, tts_engine="zerotts", chunk_concurrency=3)
    result = audiobook_tts.handle(ctx)
    patch = repository.get_patch(conn, patch_id)
    assert patch.status == "done"
    assert sf.info(result["audio_path"]).frames > 0
    # Multiple isolated worker engines were instantiated for parallel synthesis
    assert len(engines_created) >= 2


def test_local_non_zerotts_engine_stays_strictly_sequential_even_with_high_concurrency(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "a.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn, text="Đoạn 1. Đoạn 2. Đoạn 3.")

    worker_engine_called = []

    class _VoxEngine(_FakeEngine):
        pass

    vox = _VoxEngine()
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: vox)
    monkeypatch.setattr(audiobook_tts, "get_worker_engine", lambda *a, **k: worker_engine_called.append(True) or vox)
    monkeypatch.setattr(settings, "tts_write_chunk_files", True)

    # Even if chunk_concurrency is 5, voxcpm2 must run sequential (parallelism = 1)
    ctx, job_id = _ctx(conn, patch_id=patch_id, tts_engine="voxcpm2", chunk_concurrency=5)
    result = audiobook_tts.handle(ctx)
    assert repository.get_patch(conn, patch_id).status == "done"
    # worker_engine was NOT called because parallelism was forced to 1
    assert len(worker_engine_called) == 0


@pytest.mark.parametrize("write_chunk_files", [True, False])
def test_patch_longer_than_youtube_allows_is_fatal_and_writes_no_audio(tmp_path, monkeypatch, write_chunk_files):
    from app import audio_merge

    conn = db.connect(str(tmp_path / "long.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn)
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: _FakeEngine())
    monkeypatch.setattr(settings, "tts_write_chunk_files", write_chunk_files)
    monkeypatch.setattr(audio_merge, "YOUTUBE_MAX_SECONDS", 0.05)
    ctx, _ = _ctx(conn, patch_id=patch_id)

    with pytest.raises(JobFatalError, match="YouTube"):
        audiobook_tts.handle(ctx)

    patch = repository.get_patch(conn, patch_id)
    assert patch.status == "failed"
    assert "YouTube" in patch.error_message
    assert not repository.get_patch_audio_path(1, 0).exists()


def test_too_long_patch_is_refused_from_cached_chunks_without_synthesizing(tmp_path, monkeypatch):
    from app import audio_merge

    conn = db.connect(str(tmp_path / "cached.db"))
    db.init_schema(conn)
    patch_id = _book_with_patch(conn)
    engine = _FakeEngine()
    monkeypatch.setattr(audiobook_tts, "get_engine", lambda *a, **k: engine)
    monkeypatch.setattr(settings, "tts_write_chunk_files", True)
    monkeypatch.setattr(audio_merge, "YOUTUBE_MAX_SECONDS", 0.05)
    for _ in range(2):
        ctx, job_id = _ctx(conn, patch_id=patch_id)
        with pytest.raises(JobFatalError):
            audiobook_tts.handle(ctx)
        store.fail(conn, job_id, "quá dài", fatal=True, worker_id="w")
    # Lần hai chặn ngay từ chunk đã có trong kho.
    assert len(engine.calls) == 1
