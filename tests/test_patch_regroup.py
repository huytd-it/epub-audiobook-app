"""Safe patch building/regrouping: video lock, custom segments, tail merge, stale detection."""
import sqlite3

import pytest

from app import db as app_db
from app import repository


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(repository.settings, "data_root", tmp_path)
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    app_db.init_schema(c)
    yield c
    c.close()


def _seed(conn, chapter_count: int, patch_size: int = 10) -> int:
    now = "2026-01-01T00:00:00+00:00"
    cur = conn.execute(
        "INSERT INTO book (title, original_filename, epub_path, patch_size, status, created_at, updated_at) "
        "VALUES ('test', 't.epub', 't.epub', ?, 'ready', ?, ?)",
        (patch_size, now, now),
    )
    book_id = cur.lastrowid
    for i in range(chapter_count):
        conn.execute(
            "INSERT INTO chapter (book_id, chapter_index, title, text, char_count, chapter_no) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (book_id, i, f"Chương {i + 1}: Ch{i}", f"nội dung chương {i} " * 10, 100, i + 1),
        )
    conn.commit()
    return book_id


def _lock_with_video(conn, patch_id: int):
    now = "2026-01-01T00:00:00+00:00"
    conn.execute(
        """INSERT INTO patch_pipeline
           (patch_id, stage, video_status, video_path, config_snapshot, media_snapshot, created_at, updated_at)
           VALUES (?, 'upload', 'done', 'video.mp4', '{}', '{}', ?, ?)""",
        (patch_id, now, now),
    )
    conn.commit()


def test_auto_build_locks_patch_with_video(conn):
    book_id = _seed(conn, 30, 10)
    patches = repository.auto_build_patches(conn, book_id, 0, 29, 10)
    locked = patches[1]
    _lock_with_video(conn, locked.id)

    plan = repository.preview_auto_build_plan(conn, book_id, 0, 29, 10)
    # The whole prefix up to the locked patch is protected, including patch 0 before it.
    assert [item["patch_index"] for item in plan["kept"]] == [0, 1]
    assert [item["patch_index"] for item in plan["replaced"]] == [2]

    rebuilt = repository.auto_build_patches(conn, book_id, 0, 29, 10)
    assert repository.get_patch(conn, locked.id) is not None
    assert [patch.id for patch in rebuilt[:2]] == [patch.id for patch in patches[:2]]
    assert [(p.chapter_start, p.chapter_end) for p in rebuilt] == [(0, 9), (10, 19), (20, 29)]


def test_custom_patch_size_for_later_range_keeps_locked_prefix(conn):
    book_id = _seed(conn, 30, 10)
    patches = repository.auto_build_patches(conn, book_id, 0, 9, 10)
    locked = patches[0]
    _lock_with_video(conn, locked.id)

    rebuilt = repository.auto_build_patches(conn, book_id, 10, 29, 20)
    assert rebuilt[0].id == locked.id
    assert [(p.chapter_start, p.chapter_end) for p in rebuilt if p.id != locked.id] == [(10, 29)]


def test_extend_merges_partial_tail_and_keeps_locked_patch(conn):
    book_id = _seed(conn, 25, 10)
    patches = repository.auto_build_patches(conn, book_id, 0, 14, 10)
    locked = patches[0]
    _lock_with_video(conn, locked.id)
    # Chapters 15..24 are new/uncovered.
    from app.epub_parser import ParsedChapter

    parsed = [
        ParsedChapter(title=f"Chương {i + 1}: Ch{i}", text=f"nội dung chương {i} " * 10)
        for i in range(25)
    ]
    # Simulate chapters 15..24 not existing before by deleting them, appending via import helpers.
    conn.execute("DELETE FROM chapter WHERE book_id = ? AND chapter_index >= 15", (book_id,))
    conn.commit()
    repository.append_new_chapters(conn, book_id, parsed, update_changed=False)
    # append_new_chapters matches existing by chapter_no and appends the 10 new chapters as indices 15..24.

    plan = repository.preview_extend_patches(conn, book_id, 10)
    assert [(item["chapter_start"], item["chapter_end"]) for item in plan] == [(10, 19), (20, 24)]
    assert plan[0]["replaces"] == [1]

    created = repository.extend_patches(conn, book_id, 10)
    assert repository.get_patch(conn, locked.id) is not None
    assert [(p.chapter_start, p.chapter_end) for p in created] == [(10, 19), (20, 24)]


def test_snapshot_edit_marks_patch_content_changed(conn):
    book_id = _seed(conn, 5, 5)
    patch = repository.auto_build_patches(conn, book_id, 0, 4, 5)[0]
    repository.mark_patch_done(conn, patch.id, "audio.wav")

    assert repository.patch_content_changed_map(conn, book_id) == {}

    repository.update_chapter(conn, book_id, 2, text="nội dung đã sửa hoàn toàn " * 10)
    changed = repository.patch_content_changed_map(conn, book_id)
    assert patch.id in changed
    assert "3" in changed[patch.id]


def test_locked_prefix_keeps_10_per_patch_while_rest_rebuilt_50(conn):
    book_id = _seed(conn, 100, 10)
    patches = repository.auto_build_patches(conn, book_id, 0, 99, 10)
    locked_ids = [patches[0].id, patches[1].id]
    # Any patch that entered the video pipeline (even still pending/queued) is locked.
    for patch in patches[:2]:
        _lock_with_video(conn, patch.id)

    rebuilt = repository.auto_build_patches(conn, book_id, 0, 99, 50)

    assert [p.id for p in rebuilt[:2]] == locked_ids
    assert [(p.chapter_start, p.chapter_end, p.patch_size) for p in rebuilt] == [
        (0, 9, 10),
        (10, 19, 10),
        (20, 69, 50),
        (70, 99, 50),
    ]


def test_locked_video_range_blocks_all_middle_patches_up_to_it(conn):
    book_id = _seed(conn, 100, 10)
    patches = repository.auto_build_patches(conn, book_id, 0, 99, 10)
    # Video exists on patch #3 and #7; patches #1,2,4,5,6 between them are unlocked.
    for index in (2, 6):
        _lock_with_video(conn, patches[index].id)

    plan = repository.preview_auto_build_plan(conn, book_id, 0, 99, 50)
    assert [item["patch_index"] for item in plan["kept"]] == list(range(7))
    assert plan["effective_start"] == 70
    assert plan["blocked_end_chapter"] == 69
    assert plan["blocked_patch_index"] == 6
    assert [(item["patch_index"], item["chapter_start"], item["chapter_end"]) for item in plan["patches"]] == [
        (7, 70, 99)
    ]

    preserved_ids = [patch.id for patch in patches[:7]]
    rebuilt = repository.auto_build_patches(conn, book_id, 0, 99, 50)
    assert [patch.id for patch in rebuilt[:7]] == preserved_ids
    assert [(p.chapter_start, p.chapter_end) for p in rebuilt] == [
        (0, 9), (10, 19), (20, 29), (30, 39), (40, 49), (50, 59), (60, 69), (70, 99)
    ]
    assert rebuilt[-1].patch_size == 50


def test_multi_range_custom_patch_sizes_preview_matches_apply(conn):
    book_id = _seed(conn, 60, 5)
    ranges = [
        {"start_chapter": "0", "end_chapter": "19", "patch_size": "5"},
        {"start_chapter": "20", "end_chapter": "39", "patch_size": "10"},
        {"start_chapter": "40", "end_chapter": "", "patch_size": "15"},
    ]
    plan = repository.preview_auto_build_ranges_plan(conn, book_id, ranges)
    assert [item["planned_count"] for item in plan["ranges"]] == [4, 2, 2]
    assert [
        (item["chapter_start"], item["chapter_end"], item["patch_size"])
        for item in plan["patches"]
    ] == [
        (0, 4, 5), (5, 9, 5), (10, 14, 5), (15, 19, 5),
        (20, 29, 10), (30, 39, 10),
        (40, 54, 15), (55, 59, 15),
    ]

    for raw in ranges:
        repository.auto_build_patches(
            conn,
            book_id,
            int(raw["start_chapter"]),
            int(raw["end_chapter"]) if raw["end_chapter"] else None,
            int(raw["patch_size"]),
        )
    patches = repository.list_patches(conn, book_id)
    assert [
        (patch.chapter_start, patch.chapter_end, patch.patch_size)
        for patch in patches
    ] == [
        (0, 4, 5), (5, 9, 5), (10, 14, 5), (15, 19, 5),
        (20, 29, 10), (30, 39, 10),
        (40, 54, 15), (55, 59, 15),
    ]


def test_append_inserts_middle_chapter_in_toc_order_and_remaps_patches(conn):
    from app.epub_parser import ParsedChapter

    book_id = _seed(conn, 10, 5)
    # Chapters 1,2,4,5,...,11 (missing Chương 3).
    conn.execute("DELETE FROM chapter WHERE book_id = ? AND chapter_index = 2", (book_id,))
    conn.execute("UPDATE chapter SET chapter_index = chapter_index - 1 WHERE book_id = ? AND chapter_index > 2", (book_id,))
    for i in range(9):
        conn.execute(
            "UPDATE chapter SET title = ? WHERE book_id = ? AND chapter_index = ?",
            (f"Chương {i + 1 if i < 2 else i + 2}: Ch{i}", book_id, i),
        )
    conn.commit()
    patches = repository.auto_build_patches(conn, book_id, 0, 8, 5)
    locked = patches[0]
    _lock_with_video(conn, locked.id)

    parsed = [
        ParsedChapter(title=f"Chương {n}: Ch{n - 1}", text=f"nội dung chương {n - 1} " * 10)
        for n in range(1, 12)
    ]
    result = repository.append_new_chapters(conn, book_id, parsed, update_changed=False)

    assert result["inserted"] == 2
    chapters = repository.list_chapters(conn, book_id)
    assert [chapter.chapter_no for chapter in chapters] == list(range(1, 12))
    assert chapters[2].title.startswith("Chương 3")
    # New middle chapter becomes index 2; later chapters shift down by one.
    assert chapters[2].chapter_index == 2
    assert chapters[3].chapter_no == 4
    # Appended tail chapter stays uncovered until the merge step.
    assert repository.uncovered_chapter_indices(conn, book_id) == [10]

    after = repository.list_patches(conn, book_id)
    assert after[0].id == locked.id
    assert [(p.chapter_start, p.chapter_end) for p in after] == [(0, 5), (6, 9)]
    assert repository.patch_content_changed_map(conn, book_id).get(locked.id)


def test_append_tail_merges_into_partial_custom_tail_patch(conn):
    from app.epub_parser import ParsedChapter

    book_id = _seed(conn, 60, 10)
    first = repository.auto_build_patches(conn, book_id, 0, 9, 10)[0]
    _lock_with_video(conn, first.id)
    repository.auto_build_patches(conn, book_id, 10, 59, 30)
    patches_before = repository.list_patches(conn, book_id)
    tail = patches_before[-1]
    assert (tail.chapter_start, tail.chapter_end, tail.patch_size) == (40, 59, 30)

    parsed = [
        ParsedChapter(title=f"Chương {i + 1}: Ch{i}", text=f"nội dung chương {i} " * 10)
        for i in range(70)
    ]
    repository.append_new_chapters(conn, book_id, parsed, update_changed=False)
    plan = repository.preview_extend_patches(conn, book_id)
    assert [(item["chapter_start"], item["chapter_end"], item["patch_size"]) for item in plan] == [
        (40, 69, 30)
    ]
    assert plan[0]["replaces"] == [tail.patch_index]

    created = repository.extend_patches(conn, book_id)
    assert [(p.chapter_start, p.chapter_end, p.patch_size) for p in created] == [(40, 69, 30)]
    assert repository.get_patch(conn, first.id) is not None
    assert repository.uncovered_chapter_indices(conn, book_id) == []


def test_planned_patches_warn_when_estimated_audio_exceeds_youtube_limit(conn):
    book_id = _seed(conn, 60, 10)
    # 30 000 ký tự/chương ≈ 2 000 giây; giới hạn 43 200 giây ≈ 21,6 chương.
    conn.execute("UPDATE chapter SET char_count = 30000 WHERE book_id = ?", (book_id,))
    conn.commit()

    def plan(size):
        ranges = [{"start_chapter": "0", "end_chapter": "", "patch_size": str(size)}]
        return repository.preview_auto_build_ranges_plan(conn, book_id, ranges)["patches"]

    over = plan(30)
    assert [(p["estimated_seconds"], p["duration_warning"]) for p in over] == [(60000, "over")] * 2
    suggested = over[0]["suggested_patch_size"]
    assert suggested == 20
    assert all(p["duration_warning"] is None and p["suggested_patch_size"] is None for p in plan(suggested))
    assert plan(21)[0]["duration_warning"] == "near"

    # Chương bị loại không được đọc nên không tính vào thời lượng.
    conn.execute("UPDATE chapter SET is_excluded = 1 WHERE book_id = ? AND chapter_index BETWEEN 1 AND 15", (book_id,))
    conn.commit()
    first = repository._planned_patch_entry(conn, book_id, 0, 29, 0, 30)
    assert (first["chapter_count"], first["estimated_seconds"], first["duration_warning"]) == (15, 30000, None)


def test_extend_plan_warns_and_single_oversized_chapter_has_no_suggestion(conn):
    book_id = _seed(conn, 2, 1)
    conn.execute("UPDATE chapter SET char_count = 700000 WHERE book_id = ? AND chapter_index = 1", (book_id,))
    conn.commit()
    short, long = repository.preview_extend_patches(conn, book_id)
    assert short["duration_warning"] is None
    assert (long["duration_warning"], long["suggested_patch_size"]) == ("over", None)
