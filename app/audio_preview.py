"""Nghe thử lớp hoàn thiện audio trên chunk thật, qua đúng đường ghép của patch."""
from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

from app import audio_finish, audio_merge, scene_model, scene_music, sound_effects
from app.audio_info import audio_info
from app.audio_mastering import normalize_wav_in_place
from app.chunk_store import ChunkStore, get_book_chapters_dir
from app.config import settings

_TARGET_SECONDS = 20.0
_MAX_CHUNKS = 6
# Nghe thử có nhạc/hiệu ứng: dò từng chương tới khi gặp một cảnh, rồi cắt quanh nó.
_SCENE_SECONDS = 75.0
_SCENE_CHAPTERS = 8
_SCENE_CHUNKS = 60


def _chapter_chunks(directory: Path, target_seconds: float, max_chunks: int) -> list[dict]:
    """Các chunk liền nhau của một chương, bỏ chunk đầu (tên chương)."""
    store = ChunkStore(directory)
    entries = store.manifest()["chunks"]
    picked, seconds = [], 0.0
    for index in range(1, 1 + max_chunks):
        entry = entries.get(str(index))
        if not isinstance(entry, dict) or not entry.get("sample_rate") or not store.path(index).is_file():
            break
        length = int(entry.get("frames") or 0) / int(entry["sample_rate"])
        picked.append({"path": str(store.path(index)), "text": entry.get("text") or "", "seconds": length})
        seconds += length
        if seconds >= target_seconds and len(picked) >= 2:
            break
    return picked


def _chapters(book_id: int | None) -> Iterator[Path]:
    """Thư mục chương của sách, hoặc của các sách có audio gần nhất khi không chỉ định."""
    if book_id:
        roots = [get_book_chapters_dir(book_id)]
    else:
        roots = sorted((Path(settings.data_root) / "books").glob("*/chapters"),
                       key=lambda path: path.stat().st_mtime, reverse=True)
    for root in roots:
        for chapter in sorted(root.iterdir()) if root.is_dir() else []:
            if chapter.is_dir():
                yield chapter


def find_sample(book_id: int | None) -> list[dict]:
    """~20 giây chunk thật; rỗng khi chưa có audio nào."""
    for chapter in _chapters(book_id):
        sample = _chapter_chunks(chapter, _TARGET_SECONDS, _MAX_CHUNKS)
        if sum(item["seconds"] for item in sample) >= _TARGET_SECONDS and len(sample) >= 2:
            return sample
    return []


def find_scene(book_id: int | None, *, effects: list[dict], music: scene_music.MusicLibrary | None) -> list[dict]:
    """Đoạn có nhạc nền (hoặc hiệu ứng, khi không bật nhạc) để nghe thử; rỗng nếu vài
    chương đầu không có cảnh nào."""
    if not scene_model.available():
        return []
    library = [{"marker": effect["marker"], "triggers": effect.get("triggers") or ""} for effect in effects]
    checked = 0
    for chapter in _chapters(book_id):
        chunks = _chapter_chunks(chapter, float("inf"), _SCENE_CHUNKS)
        if len(chunks) < 8:
            continue
        checked += 1
        first = None
        if music is not None:
            starts, ends, at = [], [], 0.0
            for item in chunks:
                starts.append(at)
                at += item["seconds"]
                ends.append(at)
            moods = {track["mood"] for track in music.tracks}
            scenes = [s for s in scene_music.find_scenes(chunks, scene_music.mood_scores(chunks), starts, ends)
                      if s[2] in moods]
            if scenes:
                first = starts.index(scenes[0][0])
        elif hits := sound_effects.confirmed_triggers(chunks, library):
            first = hits[0][0]
        if first is not None:
            sample, seconds = chunks[max(0, first - 1):first], 0.0
            for item in chunks[first:]:
                sample.append(item)
                seconds += item["seconds"]
                if seconds >= _SCENE_SECONDS:
                    break
            return sample
        if checked == _SCENE_CHAPTERS:
            break
    return []


def render(sample: list[dict], audio_config: dict, *, effects: list[dict] | None = None,
           music: scene_music.MusicLibrary | None = None) -> tuple[bytes, list[str]]:
    """Ghép ``sample`` như một patch thật: ``(WAV, nhật ký nhạc và hiệu ứng)``."""
    from app.jobqueue.handlers.audiobook_tts import build_mixer

    finish = audio_finish.validate_finish(audio_config)
    paths = [item["path"] for item in sample]
    infos = [audio_info(path) for path in paths]
    pauses = audio_merge.build_pause_plan(sample, audio_config["chunk_pause_ms"],
                                          audio_config["chapter_pause_ms"], natural=finish["natural_pauses"])
    mix = build_mixer(sample, paths, [info.frames for info in infos], infos[0].samplerate, pauses,
                      effects=effects or [], music=music, finish=finish, seed="preview")
    fd, name = tempfile.mkstemp(prefix="audio-preview-", suffix=".wav")
    os.close(fd)
    try:
        audio_merge.concat_wavs(paths, name, pause_ms=pauses, mixer=mix.mixer)
        normalize_wav_in_place(name)
        return Path(name).read_bytes(), mix.notes
    finally:
        Path(name).unlink(missing_ok=True)
