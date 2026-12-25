from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_APP_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    # extra="ignore": .env is shared with other tooling, so an unknown key there must not
    # take the whole app (and the test suite) down at import time.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # ------------------------------------------------------------------
    # Background video ingestion (keyword-driven: Pexels + DTK v5 sidecar)
    # ------------------------------------------------------------------
    bg_video_root: str = ""  # empty => "<data_root>/backgrounds"; set to absolute path to override
    bg_video_default_keyword: str = "thien-nhien"
    bg_video_max_clip_seconds: float = 45.0
    bg_video_target_seconds: int = 3600
    pexels_api_key: str = ""
    pixabay_api_key: str = ""
    pexels_per_page: int = 20
    # Douyin_TikTok_Download_API v5 sidecar (self-hosted). See docker/compose.dtk.yml.
    dtk_base_url: str = "http://127.0.0.1:8000"
    dtk_api_key: str = ""
    dtk_timeout_seconds: float = 60.0
    dtk_poll_interval_seconds: float = 2.0
    dtk_poll_timeout_seconds: float = 120.0

    data_root: str = str(_APP_ROOT / "data")
    db_path: str = str(_APP_ROOT / "data" / "app.db")
    log_path: str = str(_APP_ROOT / "data" / "app.log")
    default_patch_size: int = 10
    default_page_size: int = 20
    tts_max_chars: int = 400
    tts_engine: str = "voxcpm2"
    default_background_image: str = str(_APP_ROOT / "app" / "assets" / "default_background.jpg")
    use_nvenc: bool = False
    worker_poll_interval: float = 2.0
    worker_shutdown_timeout_seconds: float = 300.0
    enable_worker: bool = True  # set ENABLE_WORKER=false in dev to suppress the background loop
    tts_write_chunk_files: bool = True  # set TTS_WRITE_CHUNK_FILES=false to skip per-chunk WAV files
    tts_chunk_concurrency: int = 1  # parallel TTS chunks per patch; keep local/GPU engines at 1 by default
    ffmpeg_path: str = str(_APP_ROOT / "assets" / "bin" / "ffmpeg.exe")
    reset_all_jobs_on_startup: bool = False  # dev-only: reset every patch + book_job → pending on boot
    # Khởi động sạch: xoá toàn bộ hàng đợi job còn sót của lần chạy trước và KHÔNG tự
    # enqueue lại bất cứ việc gì (backfill video/upload, reconcile automation). Sau khi
    # boot, job chỉ sinh ra khi người dùng bấm. Đặt CLEAN_START_ON_STARTUP=false để quay
    # lại hành vi cũ: app tự nhặt lại mọi việc dở dang.
    clean_start_on_startup: bool = True

    # ------------------------------------------------------------------
    # novel-platform (/internal) — kho chương dùng chung với novel2epub.
    # URL phải trỏ thẳng vào core-api trong mạng nội bộ: /internal từ chối
    # request đi qua Cloudflare Tunnel. Token lấy từ INTERNAL_TOKENS của
    # core-api (>= 32 ký tự) và KHÔNG bao giờ được log.
    # ------------------------------------------------------------------
    platform_url: str = "http://127.0.0.1:8000"
    platform_token: str = ""
    platform_timeout_seconds: float = 120.0
    platform_enabled: bool = True

    # YouTube upload
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_default_tags: str = "audiobook,epub,video"
    youtube_default_privacy: str = "private"  # private | unlisted | public
    youtube_auto_upload: bool = True  # auto-upload after video generation
    # Tự khai báo "Sử dụng AI" (Altered/Synthetic content) cho mọi video đẩy lên.
    # Map thẳng sang status.containsSyntheticMedia của videos.insert - đúng ô mà YouTube
    # Studio hỏi "Bạn có sử dụng AI để tạo hoặc chỉnh sửa nội dung...". Video ở đây là
    # giọng đọc tổng hợp + cảnh dựng nên mặc định bật; đặt
    # YOUTUBE_DECLARE_ALTERED_CONTENT=false trong .env nếu muốn tự tick tay.
    youtube_declare_altered_content: bool = True

    # Sinh mô tả + thẻ YouTube bằng AI (nút "Sinh nội dung & thẻ" ở tab YouTube của
    # Cấu hình sản xuất). Provider cố ý nằm trong .env chứ không phải UI: chọn
    # ai_content_provider rồi đặt key của provider đó, xem app/ai_content.py cho
    # danh sách provider và tên biến môi trường tương ứng.
    #   gemini -> GEMINI_API_KEY (bắt buộc), openai -> OPENAI_API_KEY (bắt buộc),
    #   custom  -> AI_CONTENT_API_KEY (không bắt buộc, chỉ cần AI_CONTENT_BASE_URL;
    #              server local như Ollama thường không cần key).
    # Để trống thì suy ra: có base_url riêng => custom, không thì gemini.
    ai_content_provider: str = ""
    # Để trống => lấy model mặc định của provider (xem PROVIDERS trong app/ai_content.py).
    ai_content_model: str = ""
    # Chỉ dùng cho provider=custom (OpenAI-compatible: OpenRouter, Groq, Ollama, vLLM...).
    ai_content_base_url: str = ""
    # Để trống => đọc biến môi trường chuẩn của provider.
    ai_content_api_key: str = ""
    ai_content_timeout_seconds: float = 90.0

    # Hugging Face token for Colab/Kaggle notebooks (baked into the exported package so the
    # notebook can download VoxCPM2 without hitting unauthenticated rate limits). Leave empty
    # to rely on secrets/prompt in the notebook instead. Get a token at:
    # https://huggingface.co/settings/tokens
    hf_token: str = ""

    # Google Drive export (Colab/Kaggle round trip). Can reuse the same OAuth client as
    # YouTube - just enable the Drive API on that Google Cloud project.
    google_drive_client_id: str = ""
    google_drive_client_secret: str = ""

    # rclone binary used to push staging folders (codex5-10 targets) up to Google Drive
    # from the /drive page. Defaults to the name on PATH; set an absolute path to override.
    rclone_path: str = "rclone"

    # Font path for text overlay on patch background images (Pillow).
    # Set to the absolute path of a .ttf/.otf font file supporting Vietnamese.
    # If empty or file not found, Pillow falls back to its built-in bitmap font.
    default_font_path: str = ""

    # MediaVault (D:\Tools\mediavault) chạy cùng máy: nguồn video để tạo thumbnail
    # đa dạng cho từng tập. Chỉ nghe loopback nên luôn gọi từ backend này.
    mediavault_url: str = "http://127.0.0.1:8771"

    # Maximum music file size in MB for uploads to the music library.
    music_max_size_mb: int = 20

    # ZeroTTS weights directory (config.json + onnx/ + voices/). Empty => "<data_root>/zerotts",
    # which is where scripts/download_zerotts.py puts them. The weights are ~910 MB and are not
    # fetched on demand: without them the engine refuses to load and says how to get them.
    zerotts_model_dir: str = ""
    # Repo folder that keeps a copy of every imported ZeroTTS voice pack (~1 MB each) so it
    # can be committed and pulled on another machine. Empty => "<app>/voice_packs/zerotts".
    zerotts_voice_packs_dir: str = ""
    # onnxruntime intra-op threads for ZeroTTS. Measured flat from 4 upward on a 28-core CPU
    # (memory-bandwidth bound, not thread bound), so the package default is kept.
    zerotts_threads: int = 4

    # Lightweight TTS preview
    light_tts_backend: str = "edge-tts"
    light_tts_voice: str = "vi-VN-HoaiMyNeural"
    # Directory holding piper *.onnx models. A piper voice id is resolved to
    # "<piper_voices_dir>/<id>.onnx" at synth time. Empty => use the id as-is.
    piper_voices_dir: str = ""
    # How many times to attempt each LightTTS chunk before reporting it failed.
    light_tts_chunk_retries: int = 3
    # Remote providers: JSON array with id/name/adapter/model/voice/api_key_env and
    # optional base_url/voices. Secrets stay in their named environment variables.
    tts_api_providers: str = ""
    # ------------------------------------------------------------------
    # Generative AI (content + thumbnail). Extensible provider registry lives
    # in app/ai_providers.py — "openai" works out of the box and any
    # OpenAI-compatible server works via ai_base_url ("custom" adapter).
    # Secrets stay in env vars (OPENAI_API_KEY / AI_API_KEY), never in the DB.
    # ------------------------------------------------------------------
    # Default provider id: "openai" | "custom" | a JSON-configured id.
    ai_provider: str = "openai"
    # Chat model for content generation (titles/descriptions/tags/prompts).
    ai_text_model: str = "gpt-4o-mini"
    # Image model for thumbnails/covers.
    ai_image_model: str = "gpt-image-1"
    # Base URL override for OpenAI-compatible servers (empty = api.openai.com).
    ai_base_url: str = ""
    # Extra providers as JSON array: [{"id","adapter":"openai"|"custom",
    # "api_key_env","base_url","text_model","image_model"}]. Same shape idea as
    # TTS_API_PROVIDERS so future adapters (gemini/anthropic/...) slot in.
    ai_api_providers: str = ""
    # Timeout (seconds) for a single AI HTTP call.
    ai_timeout_seconds: float = 120.0
    # Queue job chạy nền
    # Loại nào không liệt kê ở đây nhận queue_default_concurrency.
    queue_concurrency: str = "audiobook_tts=1,audiobook_tts_api=4,video=2,youtube_upload=1,patch_video=1,gameplay_clip=1,youtube_metadata_gen=2"
    queue_default_concurrency: int = 10
    queue_log_retention_days: int = 7
    # Job 'running' im lặng quá lâu bị coi là chết và trả về 'pending'.
    queue_reap_after_seconds: int = 120
    # Ôm GPU/CPU khi render patch video — một job tại một thời điểm tránh cạnh tranh
    # với audiobook_tts và giữ luồng upload ổn định.
    patch_video_concurrency: int = 1
    gameplay_clip_concurrency: int = 1
    gameplay_pool_target_seconds: int = 3600
    gameplay_pool_maintainer_enabled: bool = False
    gameplay_renderer_version: str = "1"

    # Kaggle Kernels API automation
    # GPU type for pushed kernels. T4 (sm_75) works with the PyTorch builds in
    # Kaggle's current image; P100 (sm_60) does NOT -- torch reports
    # cuda.is_available() == True but dies on the first real op with
    # "no kernel image is available for execution on the device".
    kaggle_machine_shape: str = "NvidiaTeslaT4"
    kaggle_poll_interval_seconds: int = 30
    # Download each Kaggle-run TTS model once per account into a CPU "model cache"
    # kernel and attach its output to every TTS kernel (app/kaggle_model_cache.py).
    kaggle_model_cache: bool = True
    # How long a TTS job waits for that cache kernel before running without it.
    kaggle_model_cache_timeout_seconds: int = 900
    # Kaggle GPU notebook sessions are capped; this is the app's own safety timeout for
    # one push->poll cycle, independent of whatever Kaggle currently enforces.
    kaggle_max_session_hours: int = 9
    kaggle_weekly_gpu_quota_hours: int = 30

    # Facebook Page + TikTok credentials cho Socials hub (fallback .env khi chưa
    # thêm tài khoản trong app).
    facebook_page_id: str = ""
    facebook_page_access_token: str = ""
    facebook_api_version: str = "v21.0"
    tiktok_client_key: str = ""
    tiktok_client_secret: str = ""
    tiktok_access_token: str = ""

    @staticmethod
    @lru_cache(maxsize=1)
    def get_ffmpeg_path() -> str:
        import shutil
        from pathlib import Path
        _PROJECT_BIN = Path(__file__).resolve().parent.parent / "assets" / "bin"
        local = _PROJECT_BIN / "ffmpeg.exe"
        if local.exists():
            return str(local)
        configured = Settings().ffmpeg_path
        # The default can point at a bundled path that is absent in a source
        # checkout. Still honor an installed FFmpeg on PATH (including Windows
        # package-manager shims) before returning that stale configured path.
        for candidate in (configured, "ffmpeg"):
            exe = shutil.which(candidate)
            if exe:
                return exe
        fallbacks = [
            r"C:\ProgramData\chocolatey\bin\ffmpeg.exe",
            str(Path.home() / "AppData/Local/Microsoft/WinGet/Packages/Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe/ffmpeg-8.1.2-full_build/bin/ffmpeg.exe"),
        ]
        for p in fallbacks:
            if Path(p).exists():
                return p
        return Settings().ffmpeg_path

    @staticmethod
    @lru_cache(maxsize=1)
    def get_ffprobe_path() -> str:
        import shutil
        from pathlib import Path
        _PROJECT_BIN = Path(__file__).resolve().parent.parent / "assets" / "bin"
        local = _PROJECT_BIN / "ffprobe.exe"
        if local.exists():
            return str(local)
        exe = shutil.which("ffprobe")
        if exe:
            return exe
        ffmpeg_path = Settings.get_ffmpeg_path()
        if ffmpeg_path != "ffmpeg":
            candidate = str(Path(ffmpeg_path).parent / "ffprobe.exe")
            if Path(candidate).exists():
                return candidate
        return "ffprobe"


settings = Settings()
