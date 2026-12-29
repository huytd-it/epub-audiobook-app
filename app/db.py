"""SQLite connection helper and schema initialization."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS book (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    title           TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    epub_path       TEXT NOT NULL,
    patch_size      INTEGER NOT NULL DEFAULT 10,
    status          TEXT NOT NULL DEFAULT 'parsing',
    final_audio_path TEXT,
    final_video_path TEXT,
    background_image_path TEXT,
    voice_clip_path TEXT,
    voice_transcript TEXT,
    author          TEXT NOT NULL DEFAULT '',
    description     TEXT NOT NULL DEFAULT '',
    language        TEXT NOT NULL DEFAULT '',
    publisher       TEXT NOT NULL DEFAULT '',
    subjects        TEXT NOT NULL DEFAULT '',
    cover_image_path TEXT,
    ai_content_json TEXT,
    ai_thumbnail_path TEXT,
    normalize_numbers_enabled INTEGER NOT NULL DEFAULT 1,
    normalize_junk_enabled INTEGER NOT NULL DEFAULT 1,
    normalize_spellcheck_enabled INTEGER NOT NULL DEFAULT 1,
    normalize_dictionary_enabled INTEGER NOT NULL DEFAULT 0,
    normalize_transliteration_enabled INTEGER NOT NULL DEFAULT 0,
    normalize_abbreviations_enabled INTEGER NOT NULL DEFAULT 1,
    normalize_breaks_enabled INTEGER NOT NULL DEFAULT 1,
    auto_create_video INTEGER NOT NULL DEFAULT 1,
    auto_upload_youtube INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chapter (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id         INTEGER NOT NULL REFERENCES book(id) ON DELETE CASCADE,
    chapter_index   INTEGER NOT NULL,
    title           TEXT,
    text            TEXT NOT NULL,
    char_count      INTEGER NOT NULL,
    chapter_no      INTEGER,
    text_hash       TEXT,
    UNIQUE(book_id, chapter_index)
);

CREATE TABLE IF NOT EXISTS patch (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id         INTEGER NOT NULL REFERENCES book(id) ON DELETE CASCADE,
    patch_index     INTEGER NOT NULL,
    chapter_start   INTEGER NOT NULL,
    chapter_end     INTEGER NOT NULL,
    -- Số chương đọc từ tiêu đề (không phải chỉ số vị trí). Đây mới là danh tính ổn
    -- định của patch: khi re-import EPUB làm chỉ số chương xê dịch, cặp số này cho
    -- phép căn lại chapter_start/chapter_end về đúng khoảng chương ban đầu.
    chapter_no_start INTEGER,
    chapter_no_end   INTEGER,
    name            TEXT,
    patch_size      INTEGER,
    chunk_count     INTEGER NOT NULL DEFAULT 0,
    chunk_count_exact INTEGER NOT NULL DEFAULT 0,
    next_chunk_index INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'pending',
    audio_path      TEXT,
    error_message   TEXT,
    youtube_override TEXT,
    attempt_count   INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE(book_id, patch_index)
);

CREATE INDEX IF NOT EXISTS idx_patch_status ON patch(status);
CREATE INDEX IF NOT EXISTS idx_patch_book_order ON patch(book_id, patch_index);
CREATE INDEX IF NOT EXISTS idx_patch_status_updated ON patch(status, updated_at DESC);

CREATE TABLE IF NOT EXISTS book_job (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id         INTEGER NOT NULL REFERENCES book(id) ON DELETE CASCADE,
    job_type        TEXT NOT NULL DEFAULT 'video',
    status          TEXT NOT NULL DEFAULT 'pending',
    attempt_count   INTEGER NOT NULL DEFAULT 0,
    error_message   TEXT,
    output_path     TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE(book_id, job_type)
);

CREATE INDEX IF NOT EXISTS idx_book_job_status ON book_job(status, book_id, id);
CREATE INDEX IF NOT EXISTS idx_book_job_book_type ON book_job(book_id, job_type);

CREATE TABLE IF NOT EXISTS job (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    priority INTEGER NOT NULL DEFAULT 100,
    book_id INTEGER,
    payload_json TEXT NOT NULL DEFAULT '{}',
    dedupe_key TEXT,
    phase TEXT,
    progress_current INTEGER NOT NULL DEFAULT 0,
    progress_total INTEGER NOT NULL DEFAULT 0,
    result_json TEXT,
    error_message TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    next_retry_at TEXT,
    worker_id TEXT,
    heartbeat_at TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_job_claim ON job(status, job_type, priority, id);
CREATE INDEX IF NOT EXISTS idx_job_book ON job(book_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_job_dedupe ON job(dedupe_key)
    WHERE dedupe_key IS NOT NULL AND status IN ('pending','running','cancelling');

CREATE TABLE IF NOT EXISTS job_dependency (
    job_id INTEGER NOT NULL REFERENCES job(id) ON DELETE CASCADE,
    depends_on_job_id INTEGER NOT NULL REFERENCES job(id) ON DELETE CASCADE,
    PRIMARY KEY (job_id, depends_on_job_id)
);
CREATE INDEX IF NOT EXISTS idx_job_dependency_upstream ON job_dependency(depends_on_job_id);

CREATE TABLE IF NOT EXISTS drive_oauth_client (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    client_id       TEXT NOT NULL,
    client_secret   TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS drive_sync_target (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    account_email   TEXT NOT NULL,
    folder_path     TEXT NOT NULL,
    rclone_remote   TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_state (
    key             TEXT PRIMARY KEY,
    value           TEXT
);

CREATE TABLE IF NOT EXISTS text_replace_rule (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id         INTEGER NOT NULL REFERENCES book(id) ON DELETE CASCADE,
    find            TEXT NOT NULL,
    replace         TEXT NOT NULL DEFAULT '',
    is_regex        INTEGER NOT NULL DEFAULT 0,
    position        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS youtube_credentials (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    access_token    TEXT NOT NULL,
    refresh_token   TEXT NOT NULL,
    token_expiry    TEXT NOT NULL,
    channel_id      TEXT,
    channel_name    TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    original_name TEXT,
    title TEXT DEFAULT '',
    description TEXT DEFAULT '',
    tags TEXT DEFAULT '',
    privacy TEXT DEFAULT 'private',
    file_path TEXT NOT NULL,
    file_size_bytes INTEGER DEFAULT 0,
    duration_sec REAL DEFAULT 0,
    resolution TEXT DEFAULT '1920x1080',
    batch_id TEXT,
    source_audio TEXT,
    background_path TEXT,
    render_config_json TEXT,
    upload_status TEXT DEFAULT 'local_only',
    youtube_video_id TEXT,
    youtube_upload_id INTEGER,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_videos_upload_status ON videos(upload_status);
CREATE INDEX IF NOT EXISTS idx_videos_batch_id ON videos(batch_id);
CREATE INDEX IF NOT EXISTS idx_videos_created_at ON videos(created_at);

CREATE TABLE IF NOT EXISTS batches (
    id TEXT PRIMARY KEY,
    name TEXT DEFAULT '',
    total_files INTEGER DEFAULT 0,
    completed_files INTEGER DEFAULT 0,
    failed_files INTEGER DEFAULT 0,
    status TEXT DEFAULT 'pending',
    config_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS youtube_uploads (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    video_path      TEXT NOT NULL,
    youtube_video_id TEXT,
    title           TEXT,
    description     TEXT,
    tags            TEXT,
    privacy_status  TEXT NOT NULL DEFAULT 'private',
    status          TEXT NOT NULL DEFAULT 'pending',
    validation_status TEXT NOT NULL DEFAULT 'pending',
    validation_error_code TEXT,
    validation_error_message TEXT,
    validated_at TEXT,
    validation_report_json TEXT,
    integrity_retry_count INTEGER NOT NULL DEFAULT 0,
    render_source_type TEXT NOT NULL DEFAULT 'external',
    render_source_id INTEGER,
    error_message   TEXT,
    uploaded_at     TEXT,
    scheduled_publish_at TEXT,
    ai_labels       TEXT,
    not_for_kids    INTEGER NOT NULL DEFAULT 1,
    ai_labels_enabled INTEGER NOT NULL DEFAULT 0,
    altered_content INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL
);

-- Local cache of the channel's live YouTube videos (populated by "Đồng bộ từ
-- YouTube" in the Videos-kênh tab). This is what the channel-wide browse/search/
-- filter/sort/pagination and bulk actions run against, so they stay fast and don't
-- burn API quota on every keystroke; it is a snapshot, refreshed on demand.
CREATE TABLE IF NOT EXISTS youtube_channel_videos (
    video_id        TEXT PRIMARY KEY,
    title           TEXT NOT NULL DEFAULT '',
    description     TEXT NOT NULL DEFAULT '',
    tags            TEXT,
    privacy_status  TEXT NOT NULL DEFAULT 'private',
    category_id     TEXT,
    thumbnail       TEXT,
    duration_sec    INTEGER,
    view_count      INTEGER,
    published_at    TEXT,
    -- JSON list of playlist ids that currently contain this video.
    playlist_ids    TEXT NOT NULL DEFAULT '[]',
    synced_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_youtube_channel_videos_title ON youtube_channel_videos(title);
CREATE INDEX IF NOT EXISTS idx_youtube_channel_videos_published ON youtube_channel_videos(published_at);

CREATE TABLE IF NOT EXISTS google_drive_credentials (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    access_token    TEXT NOT NULL,
    refresh_token   TEXT NOT NULL,
    token_expiry    TEXT NOT NULL,
    account_email   TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS music (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    file_path       TEXT NOT NULL,
    duration_sec    REAL,
    description     TEXT NOT NULL DEFAULT '',
    license         TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL
);

-- Không khí của bản nhạc (app/scene_model.py MOODS); chỉ nhạc có dòng ở đây được tự chọn
-- làm nhạc nền theo cảnh.
CREATE TABLE IF NOT EXISTS music_mood (
    music_id        INTEGER PRIMARY KEY REFERENCES music(id) ON DELETE CASCADE,
    mood            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS patch_warning (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    patch_id        INTEGER NOT NULL REFERENCES patch(id) ON DELETE CASCADE,
    kind            TEXT NOT NULL,
    position        INTEGER NOT NULL,
    length          INTEGER NOT NULL,
    original        TEXT NOT NULL,
    suggestion      TEXT NOT NULL DEFAULT '',
    accepted        INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_patch_warning_patch ON patch_warning(patch_id, kind);

CREATE TABLE IF NOT EXISTS sound_effect (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    marker          TEXT NOT NULL,
    file_path       TEXT NOT NULL,
    description     TEXT NOT NULL DEFAULT '',
    -- Cụm từ trong truyện tự kích hoạt hiệu ứng, cách nhau dấu phẩy; trống = chỉ marker.
    -- Nhiều dòng cùng marker là các biến thể, được dùng xoay vòng.
    triggers        TEXT NOT NULL DEFAULT '',
    gain_db         REAL NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS patch_export (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    patch_id                INTEGER NOT NULL REFERENCES patch(id) ON DELETE CASCADE,
    -- google_drive_credentials.id of the account the export went to; NULL = legacy
    -- export from before multi-account. Deliberately not a FK: disconnecting an
    -- account must neither be blocked by export history nor erase it.
    drive_account_id        INTEGER,
    sync_target_id          INTEGER,
    local_folder_path       TEXT,
    drive_folder_id         TEXT NOT NULL,
    drive_folder_link       TEXT NOT NULL,
    status                  TEXT NOT NULL DEFAULT 'exported',
    exported_chunk_count    INTEGER NOT NULL DEFAULT 0,
    imported_chunk_count    INTEGER NOT NULL DEFAULT 0,
    error_message           TEXT,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_patch_export_patch ON patch_export(patch_id, id DESC);

CREATE TABLE IF NOT EXISTS voice_meta (
    filename    TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    -- Classification slugs from app/voice_taxonomy.py: one gender, and genre as
    -- a comma-separated list (a voice usually suits several story genres).
    gender      TEXT NOT NULL DEFAULT '',
    genre       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS automation_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    schema_version INTEGER NOT NULL DEFAULT 1,
    config_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS media_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    media_type TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS book_media_selection (
    book_id INTEGER NOT NULL REFERENCES book(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    media_asset_id INTEGER NOT NULL REFERENCES media_assets(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    PRIMARY KEY (book_id, role, media_asset_id),
    UNIQUE (book_id, role, position)
);

CREATE TABLE IF NOT EXISTS patch_pipeline (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patch_id INTEGER NOT NULL UNIQUE REFERENCES patch(id) ON DELETE CASCADE,
    stage TEXT NOT NULL DEFAULT 'thumbnail',
    thumbnail_status TEXT NOT NULL DEFAULT 'pending',
    video_status TEXT NOT NULL DEFAULT 'pending',
    upload_status TEXT NOT NULL DEFAULT 'pending',
    playlist_status TEXT NOT NULL DEFAULT 'pending',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    next_retry_at TEXT,
    thumbnail_path TEXT,
    video_path TEXT,
    video_id INTEGER REFERENCES videos(id) ON DELETE SET NULL,
    youtube_upload_id INTEGER REFERENCES youtube_uploads(id) ON DELETE SET NULL,
    config_snapshot TEXT NOT NULL,
    media_snapshot TEXT NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1,
    preflight_status TEXT,
    preflight_error_code TEXT,
    preflight_error TEXT,
    checked_at TEXT,
    policy_snapshot TEXT,
    snapshot_schema_version INTEGER NOT NULL DEFAULT 1,
    render_attempts INTEGER NOT NULL DEFAULT 0,
    validation_report_json TEXT,
    republish_confirmed_for TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_patch_pipeline_claim
ON patch_pipeline(stage, next_retry_at, id);

CREATE TABLE IF NOT EXISTS youtube_playlist_map (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id INTEGER NOT NULL REFERENCES book(id) ON DELETE CASCADE,
    channel_id TEXT NOT NULL,
    playlist_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (book_id, channel_id)
);

-- Trạng thái podcast đã đẩy lên YouTube cho playlist của một sách: giữ riêng
-- khỏi youtube_playlist_map để không đụng vào cơ chế giành quyền tạo playlist.
CREATE TABLE IF NOT EXISTS youtube_podcast_state (
    book_id INTEGER NOT NULL REFERENCES book(id) ON DELETE CASCADE,
    playlist_id TEXT NOT NULL,
    podcast_status TEXT NOT NULL DEFAULT '',
    cover_sha TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (book_id, playlist_id)
);

CREATE TABLE IF NOT EXISTS job (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    job_type         TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending',
    priority         INTEGER NOT NULL DEFAULT 100,
    book_id          INTEGER,
    payload_json     TEXT NOT NULL DEFAULT '{}',
    dedupe_key       TEXT,
    phase            TEXT,
    progress_current INTEGER NOT NULL DEFAULT 0,
    progress_total   INTEGER NOT NULL DEFAULT 0,
    result_json      TEXT,
    error_message    TEXT,
    attempt_count    INTEGER NOT NULL DEFAULT 0,
    max_attempts     INTEGER NOT NULL DEFAULT 3,
    next_retry_at    TEXT,
    worker_id        TEXT,
    heartbeat_at     TEXT,
    created_at       TEXT NOT NULL,
    started_at       TEXT,
    finished_at      TEXT,
    updated_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_job_claim ON job(status, job_type, priority, id);
CREATE INDEX IF NOT EXISTS idx_job_book  ON job(book_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_job_dedupe ON job(dedupe_key)
    WHERE dedupe_key IS NOT NULL AND status IN ('pending','running','cancelling');

CREATE TABLE IF NOT EXISTS material_cache (
    cache_key    TEXT PRIMARY KEY,
    source       TEXT NOT NULL,
    prompt       TEXT NOT NULL,
    file_path    TEXT NOT NULL,
    file_size    INTEGER,
    width        INTEGER,
    height       INTEGER,
    created_at   TEXT NOT NULL,
    last_used_at TEXT NOT NULL,
    use_count    INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_material_cache_last_used ON material_cache(last_used_at);

CREATE TABLE IF NOT EXISTS gameplay_theme (
    id TEXT NOT NULL,
    version INTEGER NOT NULL,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    builtin INTEGER NOT NULL DEFAULT 0,
    manifest_json TEXT NOT NULL DEFAULT '{}',
    asset_dir TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (id, version)
);

CREATE TABLE IF NOT EXISTS gameplay_game (
    game_id TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    family TEXT NOT NULL,
    display_order INTEGER NOT NULL DEFAULT 0,
    config_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gameplay_fighter (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fighter_key TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    class_name TEXT NOT NULL,
    matches INTEGER NOT NULL DEFAULT 0,
    wins INTEGER NOT NULL DEFAULT 0,
    eliminations INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gameplay_replay (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    replay_key TEXT NOT NULL UNIQUE,
    seed INTEGER NOT NULL,
    duration_seconds REAL NOT NULL,
    roster_json TEXT NOT NULL DEFAULT '[]',
    themes_json TEXT NOT NULL DEFAULT '[]',
    map_json TEXT NOT NULL DEFAULT '{}',
    events_json TEXT NOT NULL DEFAULT '[]',
    top3_json TEXT NOT NULL DEFAULT '[]',
    winner_key TEXT NOT NULL DEFAULT '',
    game_id TEXT,
    schema_version INTEGER,
    simulation_version TEXT,
    ruleset_version TEXT,
    renderer_version TEXT,
    payload_json TEXT,
    result_json TEXT,
    content_sha256 TEXT,
    stats_applied INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gameplay_replay_seed ON gameplay_replay(seed);

CREATE TABLE IF NOT EXISTS gameplay_clip (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_key TEXT NOT NULL,
    replay_id INTEGER NOT NULL REFERENCES gameplay_replay(id) ON DELETE RESTRICT,
    duration_seconds REAL NOT NULL,
    file_path TEXT,
    status TEXT NOT NULL DEFAULT 'available',
    reserved_patch_id INTEGER REFERENCES patch(id) ON DELETE SET NULL,
    reservation_token TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    consumed_at TEXT
);

CREATE TABLE IF NOT EXISTS gameplay_score (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    replay_id INTEGER NOT NULL UNIQUE REFERENCES gameplay_replay(id) ON DELETE CASCADE,
    game_id TEXT NOT NULL,
    seed INTEGER NOT NULL,
    player_tag TEXT NOT NULL DEFAULT '',
    score INTEGER NOT NULL DEFAULT 0,
    total_score INTEGER NOT NULL DEFAULT 0,
    level INTEGER NOT NULL DEFAULT 1,
    games INTEGER NOT NULL DEFAULT 1,
    deaths INTEGER NOT NULL DEFAULT 0,
    duration_seconds REAL NOT NULL DEFAULT 0,
    rank_tier TEXT NOT NULL DEFAULT 'D',
    metrics_json TEXT NOT NULL DEFAULT '{}',
    rendered INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    rendered_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_gameplay_score_board
ON gameplay_score(game_id, score DESC, id);

CREATE INDEX IF NOT EXISTS idx_gameplay_clip_profile_status
ON gameplay_clip(profile_key, status, id);
CREATE INDEX IF NOT EXISTS idx_gameplay_clip_reserved_patch
ON gameplay_clip(reserved_patch_id, status);

CREATE TABLE IF NOT EXISTS kaggle_account (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    label            TEXT NOT NULL,
    username         TEXT NOT NULL,
    api_key          TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'idle',
    cooldown_until   TEXT,
    in_use_by_job_id INTEGER,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_kaggle_account_username ON kaggle_account(username);

CREATE TABLE IF NOT EXISTS kaggle_usage (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id   INTEGER NOT NULL REFERENCES kaggle_account(id) ON DELETE CASCADE,
    kernel_ref   TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    gpu_seconds  INTEGER,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_kaggle_usage_account ON kaggle_usage(account_id, started_at DESC);

-- Credentials cho auto-upload Facebook Page + TikTok (mirror youtube_credentials).
CREATE TABLE IF NOT EXISTS facebook_credentials (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    page_id         TEXT NOT NULL DEFAULT '',
    page_name       TEXT,
    page_access_token TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tiktok_credentials (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    open_id         TEXT NOT NULL DEFAULT '',
    display_name    TEXT,
    access_token    TEXT NOT NULL,
    refresh_token   TEXT NOT NULL DEFAULT '',
    token_expiry    TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

-- Socials hub: một bảng tài khoản dùng chung cho mọi mạng (youtube|facebook|tiktok).
-- Ba bảng *_credentials ở trên được giữ lại làm bản gốc của dữ liệu cũ; _migrate chép
-- sang đây một lần rồi mọi mã mới chỉ đọc/ghi social_account.
CREATE TABLE IF NOT EXISTS social_account (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    platform        TEXT NOT NULL,
    label           TEXT NOT NULL DEFAULT '',
    -- channel_id (YouTube) / page_id (Facebook) / open_id (TikTok).
    external_id     TEXT NOT NULL DEFAULT '',
    display_name    TEXT,
    access_token    TEXT NOT NULL DEFAULT '',
    refresh_token   TEXT NOT NULL DEFAULT '',
    token_expiry    TEXT NOT NULL DEFAULT '',
    extra_json      TEXT NOT NULL DEFAULT '{}',
    -- egress_endpoint.id ghim cho tài khoản này; NULL = theo policy của mạng. Không
    -- phải FK: xoá một proxy không được kéo theo tài khoản.
    egress_endpoint_id INTEGER,
    is_default      INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'connected',
    last_error      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (platform, external_id)
);
CREATE INDEX IF NOT EXISTS idx_social_account_platform ON social_account(platform, is_default DESC, id);

-- Điểm thoát mạng: outbound proxy (http/socks) hoặc Vercel relay (xem relay/).
CREATE TABLE IF NOT EXISTS egress_endpoint (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL,
    label           TEXT NOT NULL DEFAULT '',
    url             TEXT NOT NULL,
    secret          TEXT NOT NULL DEFAULT '',
    region          TEXT NOT NULL DEFAULT '',
    enabled         INTEGER NOT NULL DEFAULT 1,
    fail_count      INTEGER NOT NULL DEFAULT 0,
    cooldown_until  TEXT,
    last_used_at    TEXT,
    last_error      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

-- Background video pool theo keyword (ingestion: Pexels + DTK v5 sidecar).
-- Mỗi clip thô lưu tại data/backgrounds/<keyword>/<clip_id>.mp4; variation chống
-- trùng lặp/bản quyền/khó chịu xử lý ở FFmpeg khi render (xem
-- app/services/background_video/keywords.py và app/video_gen.py).
CREATE TABLE IF NOT EXISTS background_clip (
    id              TEXT PRIMARY KEY,
    keyword         TEXT NOT NULL DEFAULT '',
    platform        TEXT NOT NULL DEFAULT '',
    source_url      TEXT NOT NULL DEFAULT '',
    author          TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL DEFAULT '',
    path            TEXT NOT NULL,
    duration_seconds REAL DEFAULT 0,
    width           INTEGER DEFAULT 0,
    height          INTEGER DEFAULT 0,
    fps             INTEGER DEFAULT 0,
    p_hash          TEXT NOT NULL DEFAULT '',
    usage_count     INTEGER NOT NULL DEFAULT 0,
    last_used_at    TEXT,
    tags_json       TEXT NOT NULL DEFAULT '[]',
    license_note    TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'available',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_background_clip_keyword ON background_clip(keyword, status, usage_count);
CREATE INDEX IF NOT EXISTS idx_background_clip_platform ON background_clip(platform, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_background_clip_source
    ON background_clip(source_url) WHERE source_url <> '';
"""


# Several components deliberately open their own connection to the same file so slow work
# never runs on the shared one (upload worker, playlist heartbeat, publish retry). With the
# default rollback journal any writer locks the whole file against every reader, so those
# short background writes would stall unrelated page loads. WAL lets readers run during a
# write, and busy_timeout makes the remaining writer-vs-writer overlap wait instead of
# failing with "database is locked".
_BUSY_TIMEOUT_MS = 15_000


def connect(db_path: str) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False, timeout=_BUSY_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
    # A :memory: database has no journal file to write ahead to; the pragma is a harmless
    # no-op there (it answers "memory"), so no branch is needed.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    from app.kaggle_packages import SCHEMA as kaggle_packages_schema
    conn.executescript(kaggle_packages_schema)
    from app import overlay_templates
    overlay_templates.init_schema(conn)
    _migrate(conn)
    from app.gameplay_repository import seed_catalog
    seed_catalog(conn)
    conn.commit()


def _backfill_patch_voices_from_snapshots(conn: sqlite3.Connection) -> int:
    """Điền tts_model/tts_voice_id còn trống từ .tts_request.json của patch đã chạy.

    Chỉ chạm patch đang NULL cả hai cột — không bao giờ ghi đè giọng đã lưu tay
    hay đã lưu từ lần chạy trước. Engine lạ (model đã gỡ) thì bỏ qua.
    """
    from pathlib import Path

    try:
        from app.config import settings
    except Exception:
        return 0
    try:
        rows = conn.execute(
            "SELECT id, book_id, patch_index FROM patch "
            "WHERE tts_model IS NULL AND tts_voice_id IS NULL"
        ).fetchall()
    except Exception:
        return 0
    filled = 0
    for row in rows:
        episode = f"{row['patch_index'] + 1:03d}"
        candidates = [
            Path(settings.data_root) / "books" / str(row["book_id"]) / "audio"
            / f"{row['book_id']}_{episode}_chunks" / ".tts_request.json",
            Path(settings.data_root) / "books" / str(row["book_id"]) / "patches"
            / f"{row['id']}_chunks" / ".tts_request.json",
        ]
        payload = None
        for path in candidates:
            try:
                if path.is_file():
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    break
            except (OSError, ValueError):
                continue
        if not isinstance(payload, dict) or not payload.get("tts_engine"):
            continue
        try:
            from app.tts_engine import resolve_engine_id

            engine = resolve_engine_id(str(payload["tts_engine"]))
        except Exception:
            continue
        voice = payload.get("voice")
        voice = str(voice).strip() if voice else None
        try:
            conn.execute(
                "UPDATE patch SET tts_model = ?, tts_voice_id = ? WHERE id = ?",
                (engine, voice, row["id"]),
            )
            filled += 1
        except Exception:
            continue
    return filled


def _backfill_patch_video_links(conn: sqlite3.Connection) -> int:
    """Link legacy `videos` rows to the patch whose MP4 they hold.

    Patch videos are written to books/{book_id}/videos/{book_id}_{episode}.mp4
    (new) or legacy books/{book_id}/patch_videos/{patch_id}.mp4, so rows
    inserted before patch_id was populated can be recovered from their path. Without the
    link nothing can find a patch's video through the database, and the UNIQUE index on
    patch_id cannot dedupe the row, so the next writer adds a second one for the same file.
    """
    linked = 0
    rows = conn.execute(
        "SELECT id, file_path FROM videos WHERE patch_id IS NULL AND file_path IS NOT NULL"
    ).fetchall()
    for row in rows:
        path = Path(row["file_path"])
        book_dir = path.parent.parent
        patch_id = None
        book_id = None
        if path.parent.name == "patch_videos" and path.stem.isdigit() and book_dir.name.isdigit():
            patch_id, book_id = int(path.stem), int(book_dir.name)
        elif path.parent.name == "videos" and book_dir.name.isdigit():
            # new naming {book_id}_{episode}.mp4 -> derive patch via book_id + episode
            try:
                stem = path.stem  # e.g. "12_003"
                b, ep = stem.split("_", 1)
                if b.isdigit() and ep.isdigit() and int(b) == int(book_dir.name):
                    book_id = int(b)
                    patch_index = int(ep) - 1
                    prow = conn.execute("SELECT id FROM patch WHERE book_id=? AND patch_index=?", (book_id, patch_index)).fetchone()
                    if prow:
                        patch_id = int(prow["id"])
            except ValueError:
                continue
        else:
            continue
        if patch_id is None or book_id is None:
            continue
        # The path only claims a patch id; the patch may have been deleted since, and
        # another row may already hold this patch_id (the index is UNIQUE).
        patch = conn.execute(
            "SELECT id FROM patch WHERE id=? AND book_id=?", (patch_id, book_id)
        ).fetchone()
        if patch is None:
            continue
        taken = conn.execute("SELECT 1 FROM videos WHERE patch_id=?", (patch_id,)).fetchone()
        if taken is not None:
            continue
        conn.execute(
            "UPDATE videos SET book_id=?, patch_id=? WHERE id=?", (book_id, patch_id, row["id"]))
        linked += 1
    return linked


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after a book table already existed on disk."""
    conn.execute("DROP INDEX IF EXISTS idx_patch_pipeline_claim")
    conn.execute(
        "CREATE INDEX idx_patch_pipeline_claim ON patch_pipeline("
        "stage, next_retry_at, id)"
    )
    duplicates = conn.execute("SELECT book_id, channel_id, MIN(id) AS keep_id FROM youtube_playlist_map GROUP BY book_id, channel_id HAVING COUNT(*) > 1").fetchall()
    for duplicate in duplicates:
        conn.execute("DELETE FROM youtube_playlist_map WHERE book_id=? AND channel_id=? AND id<>?", (duplicate["book_id"], duplicate["channel_id"], duplicate["keep_id"]))
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_youtube_playlist_map_book_channel ON youtube_playlist_map(book_id, channel_id)")
    replay_existing = {row["name"] for row in conn.execute("PRAGMA table_info(gameplay_replay)")}
    for name, definition in {
        "game_id": "TEXT",
        "schema_version": "INTEGER",
        "simulation_version": "TEXT",
        "ruleset_version": "TEXT",
        "renderer_version": "TEXT",
        "payload_json": "TEXT",
        "result_json": "TEXT",
        "content_sha256": "TEXT",
    }.items():
        if name not in replay_existing:
            conn.execute(f"ALTER TABLE gameplay_replay ADD COLUMN {name} {definition}")
    clip_existing = {row["name"] for row in conn.execute("PRAGMA table_info(gameplay_clip)")}
    for name, definition in {
        "game_id": "TEXT",
        "render_profile_json": "TEXT",
        "validated_at": "TEXT",
        "validation_report_json": "TEXT",
    }.items():
        if name not in clip_existing:
            conn.execute(f"ALTER TABLE gameplay_clip ADD COLUMN {name} {definition}")
    pipeline_existing = {row["name"] for row in conn.execute("PRAGMA table_info(patch_pipeline)")}
    for name, definition in {
        "thumbnail_status": "TEXT NOT NULL DEFAULT 'pending'",
        "video_status": "TEXT NOT NULL DEFAULT 'pending'",
        "upload_status": "TEXT NOT NULL DEFAULT 'pending'",
        "playlist_status": "TEXT NOT NULL DEFAULT 'pending'",
        "config_snapshot": "TEXT NOT NULL DEFAULT '{}'",
        "media_snapshot": "TEXT NOT NULL DEFAULT '{}'",
    }.items():
        if name not in pipeline_existing:
            conn.execute(f"ALTER TABLE patch_pipeline ADD COLUMN {name} {definition}")
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(book)")}
    job_existing = {row["name"] for row in conn.execute("PRAGMA table_info(job)")}
    for name, definition in {
        "patch_id": "INTEGER REFERENCES patch(id) ON DELETE CASCADE",
    }.items():
        if name not in job_existing:
            conn.execute(f"ALTER TABLE job ADD COLUMN {name} {definition}")
    # Flow (luồng tuỳ biến) đã bị gỡ. Thứ tự bắt buộc: bỏ index trước, vì SQLite từ chối
    # DROP COLUMN khi cột còn nằm trong index; rồi mới drop bảng, vì job.flow_run_id giữ
    # FK tới flow_run.
    conn.execute("DROP INDEX IF EXISTS idx_job_flow_run")
    for name in ("flow_run_id", "node_id"):
        if name in job_existing:
            conn.execute(f"ALTER TABLE job DROP COLUMN {name}")
    conn.execute("DROP TABLE IF EXISTS flow_run")
    conn.execute("DROP TABLE IF EXISTS flow_definition")
    conn.execute(
        """UPDATE job SET patch_id=CAST(json_extract(payload_json, '$.patch_id') AS INTEGER)
           WHERE patch_id IS NULL
             AND json_type(payload_json, '$.patch_id') IN ('integer', 'real')
             AND EXISTS (
                 SELECT 1 FROM patch
                  WHERE patch.id=CAST(json_extract(job.payload_json, '$.patch_id') AS INTEGER)
             )"""
    )
    def _keep_live_id(rows) -> int:
        # Giu mot job khi nhieu job live trung nhau: co 'running' thi giu ban
        # running moi nhat (dang om worker/slot); chi 'cancelling' + 'pending'
        # thi giu pending moi nhat (ban cancelling sap chet theo yeu cau huy,
        # ban pending la viec thay the); con lai giu ban cu nhat (thu tu claim).
        running = [row["id"] for row in rows if row["status"] == "running"]
        if running:
            return max(running)
        pendings = [row["id"] for row in rows if row["status"] == "pending"]
        if pendings and any(row["status"] == "cancelling" for row in rows):
            return max(pendings)
        return min(row["id"] for row in rows)

    live_duplicates = conn.execute(
        """SELECT job_type, patch_id FROM job
            WHERE patch_id IS NOT NULL
              AND status IN ('pending', 'running', 'cancelling')
            GROUP BY job_type, patch_id HAVING COUNT(*) > 1"""
    ).fetchall()
    for duplicate in live_duplicates:
        rows = conn.execute(
            """SELECT id, status FROM job
                WHERE job_type=? AND patch_id=?
                  AND status IN ('pending', 'running', 'cancelling')
                ORDER BY id""",
            (duplicate["job_type"], duplicate["patch_id"]),
        ).fetchall()
        keep_id = _keep_live_id(rows)
        conn.execute(
            """UPDATE job SET status='cancelled',
                              error_message='duplicate job_type/patch_id removed by migration',
                              finished_at=updated_at
                WHERE job_type=? AND patch_id=? AND id<>?
                  AND status IN ('pending', 'running', 'cancelling')""",
            (duplicate["job_type"], duplicate["patch_id"], keep_id),
        )
    # idx_job_dedupe từng chỉ phủ pending/running: một job đang 'cancelling' (người
    # dùng vừa bấm hủy, worker chưa dừng xong) không chặn enqueue trùng khóa, nên cùng
    # một patch có thể lọt hai job patch_video (job 6287/6268). Mở rộng index sang
    # cancelling, sau khi gom các cặp trùng còn sót (giữ một bản theo
    # _keep_live_id, hủy phần còn lại).
    conn.execute("DROP INDEX IF EXISTS idx_job_dedupe")
    dedupe_duplicates = conn.execute(
        """SELECT dedupe_key FROM job
            WHERE dedupe_key IS NOT NULL
              AND status IN ('pending', 'running', 'cancelling')
            GROUP BY dedupe_key HAVING COUNT(*) > 1"""
    ).fetchall()
    for duplicate in dedupe_duplicates:
        rows = conn.execute(
            """SELECT id, status FROM job
                WHERE dedupe_key=? AND status IN ('pending', 'running', 'cancelling')
                ORDER BY id""",
            (duplicate["dedupe_key"],),
        ).fetchall()
        # Giu mot ban dang chay that (running moi nhat); ban cancelling sap chet
        # thi nhuong cho ban pending thay the. Xem _keep_live_id.
        keep_id = _keep_live_id(rows)
        conn.execute(
            """UPDATE job SET status='cancelled',
                              error_message='duplicate dedupe_key removed by migration',
                              finished_at=updated_at
                WHERE dedupe_key=? AND id<>?
                  AND status IN ('pending', 'running', 'cancelling')""",
            (duplicate["dedupe_key"], keep_id),
        )
    conn.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_job_dedupe ON job(dedupe_key)
            WHERE dedupe_key IS NOT NULL
              AND status IN ('pending', 'running', 'cancelling')"""
    )
    conn.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_job_live_type_patch
            ON job(job_type, patch_id)
            WHERE patch_id IS NOT NULL
              AND status IN ('pending', 'running', 'cancelling')"""
    )
    if "voice_clip_path" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN voice_clip_path TEXT")
    if "voice_transcript" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN voice_transcript TEXT")
    # Descriptive book metadata (EPUB OPF) + AI outputs — lets AI generation
    # ground prompts in the real author/genre/synopsis saved at upload time.
    for _col, _ddl in {
        "author": "TEXT NOT NULL DEFAULT ''",
        "description": "TEXT NOT NULL DEFAULT ''",
        "language": "TEXT NOT NULL DEFAULT ''",
        "publisher": "TEXT NOT NULL DEFAULT ''",
        "subjects": "TEXT NOT NULL DEFAULT ''",
        "cover_image_path": "TEXT",
        "ai_content_json": "TEXT",
        "ai_thumbnail_path": "TEXT",
    }.items():
        if _col not in existing:
            conn.execute(f"ALTER TABLE book ADD COLUMN {_col} {_ddl}")
            existing.add(_col)
    if "automation_config" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN automation_config TEXT")
    if "tts_model" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN tts_model TEXT")
    if "tts_max_chars" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN tts_max_chars INTEGER")
    if "tts_with_effects" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN tts_with_effects INTEGER NOT NULL DEFAULT 0")
    if "tts_voice_id" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN tts_voice_id TEXT")
    if "export_tts_model" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN export_tts_model TEXT")
    if "export_tts_max_chars" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN export_tts_max_chars INTEGER")
    if "export_tts_with_effects" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN export_tts_with_effects INTEGER")
    if "export_tts_voice_id" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN export_tts_voice_id TEXT")
    # book_job and app_state are CREATE TABLE IF NOT EXISTS, so they're picked up by
    # init_schema on a fresh DB and are a no-op on an existing DB; no per-column migration
    # is needed for them.
    chapter_existing = {row["name"] for row in conn.execute("PRAGMA table_info(chapter)")}
    if "is_excluded" not in chapter_existing:
        conn.execute("ALTER TABLE chapter ADD COLUMN is_excluded INTEGER NOT NULL DEFAULT 0")
    # chapter_no + text_hash let a re-imported EPUB be matched against the chapters already
    # stored, so new chapters are appended instead of rebuilding the whole book.
    if "chapter_no" not in chapter_existing:
        conn.execute("ALTER TABLE chapter ADD COLUMN chapter_no INTEGER")
    if "text_hash" not in chapter_existing:
        conn.execute("ALTER TABLE chapter ADD COLUMN text_hash TEXT")
    patch_existing = {row["name"] for row in conn.execute("PRAGMA table_info(patch)")}
    if "image_path" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN image_path TEXT")
    if "image_type" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN image_type TEXT NOT NULL DEFAULT 'static'")
    # Thumbnail từ MediaVault: ảnh nền riêng cho thumbnail (không phải nền video) và
    # thumbnail đã đẩy lên YouTube lần cuối (để biết tập đã đăng nào cần cập nhật).
    if "thumbnail_image_path" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN thumbnail_image_path TEXT")
    if "thumbnail_pushed_path" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN thumbnail_pushed_path TEXT")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS thumb_pool_image (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               book_id INTEGER NOT NULL REFERENCES book(id) ON DELETE CASCADE,
               path TEXT NOT NULL UNIQUE,
               run_id TEXT NOT NULL,
               source_asset_id INTEGER,
               source_post_id INTEGER,
               source_key TEXT NOT NULL DEFAULT '',
               source_title TEXT NOT NULL DEFAULT '',
               source_author TEXT NOT NULL DEFAULT '',
               frame_no INTEGER NOT NULL DEFAULT 0,
               width INTEGER NOT NULL DEFAULT 0,
               height INTEGER NOT NULL DEFAULT 0,
               dhash TEXT NOT NULL DEFAULT '',
               patch_id INTEGER,
               created_at TEXT NOT NULL
           )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_thumb_pool_book ON thumb_pool_image(book_id)")
    if "name" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN name TEXT")
    # Khoảng số chương của patch — nguồn để căn lại chỉ số sau khi re-import EPUB.
    if "chapter_no_start" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN chapter_no_start INTEGER")
    if "chapter_no_end" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN chapter_no_end INTEGER")
    if "chunk_count" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN chunk_count INTEGER NOT NULL DEFAULT 0")
    if "next_chunk_index" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN next_chunk_index INTEGER NOT NULL DEFAULT 0")
    if "chunk_count_exact" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN chunk_count_exact INTEGER NOT NULL DEFAULT 0")
    if "video_resolution" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN video_resolution TEXT NOT NULL DEFAULT '1920x1080'")
    if "video_fps" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN video_fps INTEGER NOT NULL DEFAULT 30")
    if "default_image_animation" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN default_image_animation TEXT NOT NULL DEFAULT 'none'")
    if "max_chars" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN max_chars INTEGER")
    if "clean_text" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN clean_text TEXT")
    if "clean_text_hash" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN clean_text_hash TEXT")
    if "text_fingerprint" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN text_fingerprint TEXT")
    if "youtube_override" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN youtube_override TEXT")
    # Giọng riêng từng patch (NULL = kế thừa cấu hình audio của sách). Chạy TTS
    # xong worker lưu đúng combo đã dùng; patch dựng trước đó được khôi phục từ
    # .tts_request.json cạnh chunk WAV để cột Giọng đọc hiện đúng giọng đã dùng
    # thay vì cấu hình chung hiện tại.
    voice_backfill = "tts_model" not in patch_existing or "tts_voice_id" not in patch_existing
    if "tts_model" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN tts_model TEXT")
    if "tts_voice_id" not in patch_existing:
        conn.execute("ALTER TABLE patch ADD COLUMN tts_voice_id TEXT")
    if voice_backfill:
        _backfill_patch_voices_from_snapshots(conn)
    if "normalize_numbers_enabled" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN normalize_numbers_enabled INTEGER NOT NULL DEFAULT 1")
    if "normalize_junk_enabled" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN normalize_junk_enabled INTEGER NOT NULL DEFAULT 1")
    if "normalize_spellcheck_enabled" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN normalize_spellcheck_enabled INTEGER NOT NULL DEFAULT 1")
    if "normalize_dictionary_enabled" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN normalize_dictionary_enabled INTEGER NOT NULL DEFAULT 0")
    if "normalize_transliteration_enabled" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN normalize_transliteration_enabled INTEGER NOT NULL DEFAULT 0")
    if "normalize_abbreviations_enabled" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN normalize_abbreviations_enabled INTEGER NOT NULL DEFAULT 1")
    if "normalize_breaks_enabled" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN normalize_breaks_enabled INTEGER NOT NULL DEFAULT 1")
    if "music_id" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN music_id INTEGER REFERENCES music(id)")
    if "music_volume" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN music_volume REAL NOT NULL DEFAULT 0.20")
    if "overlay_config" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN overlay_config TEXT")
    effect_existing = {row["name"] for row in conn.execute("PRAGMA table_info(sound_effect)")}
    if "gain_db" not in effect_existing:
        conn.execute("ALTER TABLE sound_effect ADD COLUMN gain_db REAL NOT NULL DEFAULT 0")
    if "triggers" not in effect_existing:
        from app.sound_effects import suggest_triggers

        conn.execute("ALTER TABLE sound_effect ADD COLUMN triggers TEXT NOT NULL DEFAULT ''")
        for row in conn.execute("SELECT id, marker FROM sound_effect").fetchall():
            conn.execute("UPDATE sound_effect SET triggers = ? WHERE id = ?",
                         (suggest_triggers(row["marker"]), row["id"]))
    voice_meta_existing = {row["name"] for row in conn.execute("PRAGMA table_info(voice_meta)")}
    if "gender" not in voice_meta_existing:
        conn.execute("ALTER TABLE voice_meta ADD COLUMN gender TEXT NOT NULL DEFAULT ''")
    if "genre" not in voice_meta_existing:
        conn.execute("ALTER TABLE voice_meta ADD COLUMN genre TEXT NOT NULL DEFAULT ''")
    music_existing = {row["name"] for row in conn.execute("PRAGMA table_info(music)")}
    if "description" not in music_existing:
        conn.execute("ALTER TABLE music ADD COLUMN description TEXT NOT NULL DEFAULT ''")
    if "license" not in music_existing:
        conn.execute("ALTER TABLE music ADD COLUMN license TEXT NOT NULL DEFAULT ''")
    export_existing = {row["name"] for row in conn.execute("PRAGMA table_info(patch_export)")}
    if "drive_account_id" not in export_existing:
        conn.execute("ALTER TABLE patch_export ADD COLUMN drive_account_id INTEGER")
    if "sync_target_id" not in export_existing:
        conn.execute("ALTER TABLE patch_export ADD COLUMN sync_target_id INTEGER")
    if "local_folder_path" not in export_existing:
        conn.execute("ALTER TABLE patch_export ADD COLUMN local_folder_path TEXT")
    if "kaggle_account_id" not in export_existing:
        conn.execute("ALTER TABLE patch_export ADD COLUMN kaggle_account_id INTEGER")
    if "kaggle_kernel_ref" not in export_existing:
        conn.execute("ALTER TABLE patch_export ADD COLUMN kaggle_kernel_ref TEXT")
    gdc_existing = {row["name"] for row in conn.execute("PRAGMA table_info(google_drive_credentials)")}
    if "oauth_client_id" not in gdc_existing:
        conn.execute("ALTER TABLE google_drive_credentials ADD COLUMN oauth_client_id INTEGER")
    uploads_existing = {row["name"] for row in conn.execute("PRAGMA table_info(youtube_uploads)")}
    if "video_id" not in uploads_existing:
        conn.execute("ALTER TABLE youtube_uploads ADD COLUMN video_id INTEGER REFERENCES videos(id) ON DELETE SET NULL")
    upload_columns = {
        "upload_progress": "REAL NOT NULL DEFAULT 0",
        "thumbnail_status": "TEXT NOT NULL DEFAULT 'pending'",
        "thumbnail_error": "TEXT",
        "playlist_status": "TEXT NOT NULL DEFAULT 'pending'",
        "playlist_error": "TEXT",
        "playlist_id": "TEXT",
        "metadata_snapshot": "TEXT",
        "retry_count": "INTEGER NOT NULL DEFAULT 0",
        "next_retry_at": "TEXT",
        "validation_status": "TEXT NOT NULL DEFAULT 'pending'",
        "validation_error_code": "TEXT",
        "validation_error_message": "TEXT",
        "validated_at": "TEXT",
        "integrity_retry_count": "INTEGER NOT NULL DEFAULT 0",
        "render_source_type": "TEXT NOT NULL DEFAULT 'external'",
        "render_source_id": "INTEGER",
    }
    for name, definition in upload_columns.items():
        if name not in uploads_existing:
            conn.execute(f"ALTER TABLE youtube_uploads ADD COLUMN {name} {definition}")
    if "validation_report_json" not in uploads_existing:
        conn.execute("ALTER TABLE youtube_uploads ADD COLUMN validation_report_json TEXT")
    # novel-platform (/internal): định danh bền vững để đồng bộ kho chương và
    # đẩy ngược link video; cột đọc thẳng vào dataclass nên phải có đủ bên models.
    platform_book_existing = {row["name"] for row in conn.execute("PRAGMA table_info(book)")}
    for name, definition in {
        "platform_uid": "TEXT NOT NULL DEFAULT ''",
        "platform_slug": "TEXT NOT NULL DEFAULT ''",
    }.items():
        if name not in platform_book_existing:
            conn.execute(f"ALTER TABLE book ADD COLUMN {name} {definition}")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_book_platform_uid "
        "ON book(platform_uid) WHERE platform_uid <> ''"
    )
    platform_chapter_existing = {row["name"] for row in conn.execute("PRAGMA table_info(chapter)")}
    for name, definition in {
        "platform_uid": "TEXT",
        "platform_hash": "TEXT",
    }.items():
        if name not in platform_chapter_existing:
            conn.execute(f"ALTER TABLE chapter ADD COLUMN {name} {definition}")
    platform_patch_existing = {row["name"] for row in conn.execute("PRAGMA table_info(patch)")}
    for name, definition in {
        "source_snapshot_json": "TEXT",
        "source_stale_at": "TEXT",
        "source_stale_reason": "TEXT",
        "patch_size": "INTEGER",
    }.items():
        if name not in platform_patch_existing:
            conn.execute(f"ALTER TABLE patch ADD COLUMN {name} {definition}")
    for name, definition in {
        "platform_status": "TEXT NOT NULL DEFAULT 'pending'",
        "platform_error": "TEXT",
        "platform_pushed_at": "TEXT",
    }.items():
        if name not in uploads_existing:
            conn.execute(f"ALTER TABLE youtube_uploads ADD COLUMN {name} {definition}")
    pipeline_late = {row["name"] for row in conn.execute("PRAGMA table_info(patch_pipeline)")}
    for name, definition in {
        "preflight_status": "TEXT",
        "preflight_error_code": "TEXT",
        "preflight_error": "TEXT",
        "checked_at": "TEXT",
        "policy_snapshot": "TEXT",
        "snapshot_schema_version": "INTEGER NOT NULL DEFAULT 1",
        "render_attempts": "INTEGER NOT NULL DEFAULT 0",
        "validation_report_json": "TEXT",
        "republish_confirmed_for": "TEXT",
    }.items():
        if name not in pipeline_late:
            conn.execute(f"ALTER TABLE patch_pipeline ADD COLUMN {name} {definition}")
    # Per-book automation flags. New books default both ON (auto_create_video = auto
    # upload implies create). Legacy books keep their old behavior read from the
    # youtube.auto_upload flag in automation_config — strict: JSON true -> both on,
    # anything else (false/missing/broken) -> both off. Runs only when the column has
    # just been created, so later saves via youtube-settings drive the flags instead.
    if "auto_create_video" not in existing:
        conn.execute("ALTER TABLE book ADD COLUMN auto_create_video INTEGER NOT NULL DEFAULT 1")
        conn.execute("ALTER TABLE book ADD COLUMN auto_upload_youtube INTEGER NOT NULL DEFAULT 1")
        for row in conn.execute("SELECT id, automation_config FROM book").fetchall():
            legacy = False
            try:
                raw = json.loads(row["automation_config"] or "{}")
                youtube_cfg = raw.get("youtube")
                legacy = isinstance(youtube_cfg, dict) and isinstance(
                    youtube_cfg.get("auto_upload"), bool) and youtube_cfg["auto_upload"] is True
            except (TypeError, ValueError, json.JSONDecodeError):
                legacy = False
            conn.execute(
                "UPDATE book SET auto_create_video=?, auto_upload_youtube=? WHERE id=?",
                (1 if legacy else 0, 1 if legacy else 0, row["id"]),
            )
    videos_existing = {row["name"] for row in conn.execute("PRAGMA table_info(videos)")}
    if "book_id" not in videos_existing:
        conn.execute("ALTER TABLE videos ADD COLUMN book_id INTEGER REFERENCES book(id) ON DELETE SET NULL")
    if "patch_id" not in videos_existing:
        conn.execute("ALTER TABLE videos ADD COLUMN patch_id INTEGER REFERENCES patch(id) ON DELETE SET NULL")
    if "render_config_json" not in videos_existing:
        conn.execute("ALTER TABLE videos ADD COLUMN render_config_json TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_videos_patch_id ON videos(patch_id) WHERE patch_id IS NOT NULL")
    _backfill_patch_video_links(conn)
    sync_target_existing = {row["name"] for row in conn.execute("PRAGMA table_info(drive_sync_target)")}
    if "rclone_remote" not in sync_target_existing:
        conn.execute("ALTER TABLE drive_sync_target ADD COLUMN rclone_remote TEXT")
    # YouTube uploads: scheduled publish and AI labels
    uploads_cols = {row["name"] for row in conn.execute("PRAGMA table_info(youtube_uploads)")}
    if "scheduled_publish_at" not in uploads_cols:
        conn.execute("ALTER TABLE youtube_uploads ADD COLUMN scheduled_publish_at TEXT")
    if "ai_labels" not in uploads_cols:
        conn.execute("ALTER TABLE youtube_uploads ADD COLUMN ai_labels TEXT")
    if "not_for_kids" not in uploads_cols:
        conn.execute("ALTER TABLE youtube_uploads ADD COLUMN not_for_kids INTEGER NOT NULL DEFAULT 1")
    if "ai_labels_enabled" not in uploads_cols:
        conn.execute("ALTER TABLE youtube_uploads ADD COLUMN ai_labels_enabled INTEGER NOT NULL DEFAULT 0")
    if "altered_content" not in uploads_cols:
        conn.execute("ALTER TABLE youtube_uploads ADD COLUMN altered_content INTEGER NOT NULL DEFAULT 1")
    from app.config import settings
    if settings.google_drive_client_id:
        row = conn.execute("SELECT 1 FROM drive_oauth_client LIMIT 1").fetchone()
        if row is None:
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """INSERT INTO drive_oauth_client (name, client_id, client_secret, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?)""",
                ("Default OAuth Client", settings.google_drive_client_id, settings.google_drive_client_secret, now, now),
            )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS facebook_credentials (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            page_id TEXT NOT NULL DEFAULT '',
            page_name TEXT,
            page_access_token TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS tiktok_credentials (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            open_id TEXT NOT NULL DEFAULT '',
            display_name TEXT,
            access_token TEXT NOT NULL,
            refresh_token TEXT NOT NULL DEFAULT '',
            token_expiry TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    _migrate_strip_intro_voice(conn)
    _migrate_ensure_intro_defaults(conn)
    _migrate_social_accounts(conn)
    _migrate_account_source(conn)


def _migrate_account_source(conn: sqlite3.Connection) -> None:
    """Tài khoản nạp từ kho trên server 2 (app/account_source.py): source='server2'
    và remote_ref = đường dẫn file trên server 2. Key/token của chúng KHÔNG lưu ở đây."""
    for table in ("kaggle_account", "social_account"):
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if "source" not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN source TEXT NOT NULL DEFAULT 'local'")
        if "remote_ref" not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN remote_ref TEXT")


def _migrate_strip_intro_voice(conn: sqlite3.Connection) -> None:
    """Phase 2: strip intro_voice/outro_voice khỏi automation_settings.config_json và book.automation_config."""
    # Global config_json
    for row in conn.execute("SELECT config_json FROM automation_settings WHERE id=1").fetchall():
        try:
            raw = json.loads(row["config_json"] or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        changed = False
        video = raw.get("video")
        if isinstance(video, dict):
            for key in ("intro_voice", "outro_voice"):
                if key in video:
                    video.pop(key, None)
                    changed = True
        if changed:
            conn.execute("UPDATE automation_settings SET config_json=? WHERE id=1", (json.dumps(raw),))

    # Per-book automation_config
    for row in conn.execute("SELECT id, automation_config FROM book").fetchall():
        try:
            raw = json.loads(row["automation_config"] or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        video = raw.get("video")
        if isinstance(video, dict):
            stripped = False
            for key in ("intro_voice", "outro_voice"):
                if key in video:
                    video.pop(key, None)
                    stripped = True
            if stripped:
                conn.execute("UPDATE book SET automation_config=? WHERE id=?", (json.dumps(raw), row["id"]))

    # patch_publishing.media_snapshot render_config
    for row in conn.execute("SELECT patch_id, media_snapshot FROM patch_pipeline").fetchall():
        try:
            media = json.loads(row["media_snapshot"] or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        rc = media.get("render_config") if isinstance(media.get("render_config"), dict) else None
        rs = (media.get("render_snapshot") or {}).get("render_config") if isinstance(media.get("render_snapshot"), dict) else None
        changed = False
        for cfg in (rc, rs):
            if isinstance(cfg, dict):
                for key in ("intro_audio", "outro_audio"):
                    if key in cfg:
                        cfg.pop(key, None)
                        changed = True
        if changed:
            conn.execute("UPDATE patch_pipeline SET media_snapshot=? WHERE patch_id=?", (json.dumps(media), row["patch_id"]))


_LEGACY_INTRO_TMPL = "Ch\u00e0o m\u1eebng \u0111\u1ebfn v\u1edbi k\u00eanh {channel_name}, m\u1eddi b\u1ea1n nghe {book_title} - {chapter_title}"

def _migrate_ensure_intro_defaults(conn: sqlite3.Connection) -> None:
    """Ensure intro group has non-empty templates; repair empty-string templates left by early Phase 1
    and migrate legacy {chapter_title} intro to {chapter_start}/{chapter_end} range."""
    try:
        from app.production_defaults import DEFAULT_INTRO_CONFIG
        raw_row = conn.execute("SELECT config_json FROM automation_settings WHERE id=1").fetchone()
        raw = json.loads(raw_row["config_json"] or "{}") if raw_row else {}
        intro = raw.get("intro") if isinstance(raw.get("intro"), dict) else None
        needs_global = intro is None or not (intro.get("intro_template") or "").strip() or not (intro.get("cta_template") or "").strip()
        legacy_global = isinstance(intro, dict) and (intro.get("intro_template") or "").strip() == _LEGACY_INTRO_TMPL
        if needs_global:
            fixed = dict(DEFAULT_INTRO_CONFIG)
            if isinstance(intro, dict) and intro.get("channel_name"):
                fixed["channel_name"] = intro["channel_name"]
            if isinstance(intro, dict):
                for k in ("intro_enabled", "cta_enabled", "cta_max_per_patch"):
                    if k in intro:
                        fixed[k] = intro[k]
            raw["intro"] = fixed
            conn.execute("UPDATE automation_settings SET config_json=? WHERE id=1", (json.dumps(raw),))
        elif legacy_global:
            intro["intro_template"] = DEFAULT_INTRO_CONFIG["intro_template"]
            raw["intro"] = intro
            conn.execute("UPDATE automation_settings SET config_json=? WHERE id=1", (json.dumps(raw),))
        # Per-book custom intros with empty templates -> switch to inherit so they pick up global
        # Legacy per-book intro_template -> migrate to new range template in place
        for row in conn.execute("SELECT id, automation_config FROM book").fetchall():
            try:
                braw = json.loads(row["automation_config"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            bintro = braw.get("intro")
            if not isinstance(bintro, dict):
                continue
            if (bintro.get("intro_template") or "").strip() == _LEGACY_INTRO_TMPL:
                bintro["intro_template"] = DEFAULT_INTRO_CONFIG["intro_template"]
                conn.execute("UPDATE book SET automation_config=? WHERE id=?", (json.dumps(braw), row["id"]))
                continue
            if not (bintro.get("intro_template") or "").strip() or not (bintro.get("cta_template") or "").strip():
                inherit = braw.get("inherit")
                if isinstance(inherit, dict) and inherit.get("intro") is False:
                    braw["inherit"]["intro"] = True
                    conn.execute("UPDATE book SET automation_config=? WHERE id=?", (json.dumps(braw), row["id"]))
    except Exception:
        pass


def _migrate_social_accounts(conn: sqlite3.Connection) -> None:
    """Chép credentials một-tài-khoản cũ sang social_account và gắn account_id.

    Chạy mỗi lần khởi động nên phải idempotent: một mạng đã có dòng trong
    social_account thì không chép lại. Ngắt tài khoản cuối cùng cũng xoá luôn bảng
    cũ (xem app/social_accounts.py) nên dòng cũ không sống lại ở lần khởi động sau.
    """
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    for table, column in (("youtube_uploads", "account_id"),
                          ("youtube_channel_videos", "account_id"),
                          ("book", "youtube_account_id")):
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER")

    def _copy(platform: str, external_id: str, display_name, access_token: str,
              refresh_token: str = "", token_expiry: str = "") -> None:
        if conn.execute("SELECT 1 FROM social_account WHERE platform=? LIMIT 1",
                        (platform,)).fetchone():
            return
        conn.execute(
            """INSERT OR IGNORE INTO social_account
               (platform, label, external_id, display_name, access_token, refresh_token,
                token_expiry, is_default, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (platform, display_name or "", external_id or "", display_name, access_token,
             refresh_token or "", token_expiry or "", now, now),
        )

    row = conn.execute("SELECT * FROM youtube_credentials ORDER BY id DESC LIMIT 1").fetchone()
    if row is not None:
        _copy("youtube", row["channel_id"], row["channel_name"], row["access_token"],
              row["refresh_token"], row["token_expiry"])
    row = conn.execute("SELECT * FROM facebook_credentials ORDER BY id DESC LIMIT 1").fetchone()
    if row is not None:
        _copy("facebook", row["page_id"], row["page_name"], row["page_access_token"])
    row = conn.execute("SELECT * FROM tiktok_credentials ORDER BY id DESC LIMIT 1").fetchone()
    if row is not None:
        _copy("tiktok", row["open_id"], row["display_name"], row["access_token"],
              row["refresh_token"], row["token_expiry"])

    youtube_default = conn.execute(
        "SELECT id FROM social_account WHERE platform='youtube' ORDER BY is_default DESC, id LIMIT 1"
    ).fetchone()
    if youtube_default is not None:
        conn.execute("UPDATE youtube_uploads SET account_id=? WHERE account_id IS NULL",
                     (youtube_default["id"],))
        conn.execute("UPDATE youtube_channel_videos SET account_id=? WHERE account_id IS NULL",
                     (youtube_default["id"],))
