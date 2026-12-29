"""Render or recover one patch video through the unified queue."""
from __future__ import annotations

from functools import partial
from pathlib import Path
import json
import logging
import tempfile

import soundfile as sf

from app import gameplay_renderer, image_overlay, media_library, repository, video_gen
from app.audio_info import audio_info
from app.gameplay_repository import apply_replay_stats, consume_reserved, load_replay
from app.config import settings
from app.image_overlay import save_video_branding
from app.jobqueue import store
from app.jobqueue.models import JobFatalError
from app.jobqueue.render_progress import ENCODE_END, ENCODE_START, SCALE, RenderProgress, render_stats
from app.patch_publishing import (MAX_PATCH_RENDER_ATTEMPTS, audio_fingerprint,
                                  enqueue_patch_publish, seed_patch_video)
from app.production_defaults import get_effective_branding_config, get_effective_video_config
from app.video_integrity import (VideoExpectation, validate_video,
                                 validation_report_json)
from app.video_publish import VideoValidationError, publish_validated_video
from app.video_recovery import resume_upload_after_render
from app.video_repository import upsert_patch_video


# Sáu mốc cũ (0..6) trên thang SCALE: đoạn giữa ENCODE_START..ENCODE_END do
# RenderProgress điền theo tiến độ encode thật thay vì đứng yên ở 2/6 suốt lần render.
_STEP_UNITS = {0: 0, 1: 10, 2: ENCODE_START, 3: ENCODE_END, 4: 960, 5: 980, 6: SCALE}


def _step(ctx, step: int, phase: str) -> None:
    ctx.progress(_STEP_UNITS[step], SCALE, phase=phase)


def _render_profile(*, common: dict, audio: str, background: str, sequence: bool,
                    crossfade: bool, waveform: bool, branding: bool, extras: int) -> tuple[dict, float]:
    """(mô tả cấu hình để hiển thị + làm chữ ký ước lượng, số lượt encode toàn bài)."""
    width, height = common["resolution"]
    burns_subtitles = Path(audio).with_suffix(".ass").is_file()
    effects = [name for name, on in (("sóng âm", waveform), ("phụ đề", burns_subtitles),
                                      ("logo", branding), ("chuyển cảnh", sequence and crossfade),
                                      ("intro/outro", extras > 0)) if on]
    config = {
        "resolution": f"{width}x{height}", "fps": common["fps"], "codec": common["codec"],
        "background": background, "effects": "+".join(effects),
    }
    passes = 1.0
    if sequence:
        # Lượt dựng nền, lượt xfade (nếu có), và lượt ghép cuối chỉ encode lại khi có
        # hiệu ứng vẽ lên hình — không thì chỉ remux, nhanh tới mức không đáng tính.
        passes = 1.0 + (1.0 if crossfade else 0.0) + (1.0 if (waveform or burns_subtitles or branding) else 0.0)
    return config, passes


def _expected_duration_seconds(audio_path: str, render_config: dict) -> float | None:
    """WAV length — what the muxed output should measure. Phase 1: intro/outro ignored."""
    try:
        total = 0.0
        for path in [audio_path]:
            if not path or not Path(path).is_file():
                continue
            # audio_info, không phải sf.info: WAV > 4 GiB có header tràn và sf.info
            # kẹp ở 2**31-1 frame (job 13559: video đúng 55679s bị coi là lệch 44739s).
            total += audio_info(path).duration
        return total
    except (OSError, RuntimeError, ValueError, sf.SoundFileError):
        return None


def _expected_video(audio_path: str, render_config: dict) -> VideoExpectation:
    """The frozen config a patch render was asked to produce; duration measured
    from the source WAV so a truncated output is caught at validation time."""
    width = height = None
    try:
        width, height = (int(v) for v in str(render_config.get("resolution") or "0x0").split("x"))
    except (TypeError, ValueError):
        width = height = None
    fps = None
    try:
        fps = float(render_config.get("fps"))
    except (TypeError, ValueError):
        fps = None
    return VideoExpectation(
        duration_seconds=_expected_duration_seconds(audio_path, render_config),
        width=width or None,
        height=height or None,
        fps=fps,
        pixel_format="yuv420p",
        rotation=0,
    )


def _persist_validation_report(ctx, patch_id: int, result,
                               expected: VideoExpectation | None = None) -> None:
    ctx.conn.execute(
        "UPDATE patch_pipeline SET validation_report_json=?, updated_at=CURRENT_TIMESTAMP WHERE patch_id=?",
        (validation_report_json(result, expected), patch_id),
    )
    ctx.conn.commit()


def _mark_pipeline_video_done(ctx, patch_id: int, video_id: int, video_path: str) -> None:
    """patch_pipeline là nguồn duy nhất cho badge "Video" ở bảng Patches, nên mọi nhánh
    render xong đều phải ghi video_status='done' — kể cả khi không upload YouTube. Trước
    đây chỉ nhánh recovery/snapshot và nhánh upload mới ghi, nên video render thường chỉ
    hiện badge sau khi bấm "Upload YouTube"."""
    if ctx.conn.execute(
        "SELECT 1 FROM patch_pipeline WHERE patch_id=?", (patch_id,)
    ).fetchone() is None:
        try:
            enqueue_patch_publish(ctx.conn, patch_id)
        except Exception as exc:  # snapshot metadata hỏng: render vẫn tính là thành công
            ctx.log(f"không tạo được patch_pipeline sau render: {exc}", level=logging.WARNING)
            return
    # stage='published' được giữ nguyên: render lại một patch đã đăng không được đẩy nó
    # ngược về bước upload.
    ctx.conn.execute(
        """UPDATE patch_pipeline SET video_status='done', video_id=?, video_path=?,
           stage=CASE WHEN stage='published' THEN stage ELSE 'upload' END,
           last_error=NULL, updated_at=CURRENT_TIMESTAMP WHERE patch_id=?""",
        (video_id, video_path, patch_id),
    )
    ctx.conn.commit()


def _account_render_attempt(ctx, patch_id: int, pipeline, recovery_upload_id: int | None) -> int:
    """Đếm và khóa số lần render một patch video (tổng tối đa MAX_PATCH_RENDER_ATTEMPTS).

    Tăng 1 mỗi lần handler vào (kể cả retry sau lỗi và rerender phục hồi); vượt ngưỡng
    => định dạng job thành fatal và ghi trạng thái failed lên pipeline."""
    attempts = int(pipeline.get("render_attempts") or 0)
    if attempts >= MAX_PATCH_RENDER_ATTEMPTS:
        ctx.conn.execute(
            """UPDATE patch_pipeline SET preflight_status='failed',
               preflight_error_code='render_attempt_limit',
               preflight_error=?, updated_at=CURRENT_TIMESTAMP WHERE patch_id=?""",
            (f"Đã render {attempts}/{MAX_PATCH_RENDER_ATTEMPTS} lần — không chạy tiếp", patch_id),
        )
        if recovery_upload_id is not None:
            ctx.conn.execute(
                """UPDATE youtube_uploads SET status='failed', validation_status='failed',
                   validation_error_code='render_attempt_limit',
                   validation_error_message=? WHERE id=?""",
                (f"render attempt limit {MAX_PATCH_RENDER_ATTEMPTS} exhausted", recovery_upload_id),
            )
        ctx.conn.commit()
        raise JobFatalError(
            f"render_attempt_limit: patch {patch_id} đã render {attempts}/{MAX_PATCH_RENDER_ATTEMPTS} lần")
    next_attempts = attempts + 1
    ctx.conn.execute(
        """UPDATE patch_pipeline SET render_attempts=?,
           preflight_status=CASE WHEN ? >= ? THEN 'failed' ELSE preflight_status END,
           updated_at=CURRENT_TIMESTAMP WHERE patch_id=?""",
        (next_attempts, next_attempts, MAX_PATCH_RENDER_ATTEMPTS, patch_id),
    )
    ctx.conn.commit()
    return next_attempts


def _card_options(config: dict, backdrop: str | None) -> dict:
    """kwargs cho generate_background_sequence khi bật chế độ card (ảnh gốc sạch làm
    nền, ảnh/video nền thành card nghiêng); {} khi tắt hoặc thiếu ảnh gốc."""
    if not config.get("background_card_enabled") or not backdrop or not Path(backdrop).is_file():
        return {}
    low = config.get("background_card_width_min") or video_gen.CARD_WIDTH_RANGE[0]
    high = config.get("background_card_width_max") or video_gen.CARD_WIDTH_RANGE[1]
    x, y = config.get("background_card_x"), config.get("background_card_y")
    position = (float(x), float(y)) if x is not None and y is not None else None
    return {
        "base_image": backdrop,
        "card_width_range": (float(low), float(high)),
        "card_tilt_enabled": bool(config.get("background_card_tilt_enabled", True)),
        "card_position": position,
    }


def _render_from_snapshot(ctx, patch, book, pipeline: dict, snapshot: dict) -> str:
    """Render theo snapshot đóng băng lúc enqueue — config/audio/media không được
    đọc lại từ DB; bất kỳ lệch lạc nào (audio đổi, media thiếu) là fatal."""
    audio = snapshot.get("audio_path")
    if not audio or snapshot.get("audio_fingerprint") != audio_fingerprint(patch):
        raise JobFatalError(
            "source_changed: audio khác với snapshot lúc enqueue — hãy xử lý inbox lại")
    if not Path(audio).is_file():
        raise JobFatalError(f"source_unavailable: audio missing: {audio}")
    thumbnail = snapshot.get("thumbnail_path")
    vault_thumb = image_overlay.is_vault_thumbnail(thumbnail)
    if not vault_thumb and (not thumbnail or not Path(thumbnail).is_file()):
        raise JobFatalError(f"source_unavailable: thumbnail missing: {thumbnail}")
    render_config = snapshot.get("render_config")
    if not isinstance(render_config, dict):
        raise JobFatalError("source_unavailable: invalid render config snapshot")
    branding = snapshot.get("branding") if isinstance(snapshot.get("branding"), dict) else None
    # Thumbnail từ MediaVault chỉ dành cho YouTube (và có thể đã bị đổi ảnh sau khi
    # enqueue): ảnh dự phòng trong video vẫn là overlay chung của sách.
    video_still = thumbnail
    if vault_thumb:
        video_still = image_overlay.ensure_patch_overlay(
            book, patch, settings.default_font_path or None, branding=branding)
        if not video_still or not Path(video_still).is_file():
            raise JobFatalError("source_unavailable: không tạo được overlay của tập")
    for key in ("music_path",):
        value = render_config.get(key)
        if value and not Path(value).is_file():
            raise JobFatalError(f"source_unavailable: {key} missing: {value}")
    # Phase 1: pending jobs may still carry intro_audio/outro_audio — ignore.
    output = str(repository.get_patch_video_path(book.id, patch.patch_index))
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    _step(ctx, 1, "overlay")
    _step(ctx, 2, "encoding")
    background_type = snapshot.get("background_type", "media")
    image = snapshot.get("image") or video_still
    sequence = bool(snapshot.get("sequence"))
    backgrounds = [p for p in snapshot.get("backgrounds") or [] if isinstance(p, str)]
    if sequence:
        # Snapshot chụp cả thư mục nền lúc enqueue: vài file bị xoá/đổi tên sau đó
        # không đáng làm hỏng cả lần render, miễn là còn nền dùng được.
        if not backgrounds:
            raise JobFatalError("source_unavailable: sequence background list empty")
        missing = [p for p in backgrounds if not Path(p).is_file()]
        if len(missing) == len(backgrounds):
            raise JobFatalError(f"source_unavailable: all {len(missing)} backgrounds missing: {missing[0]}")
        if missing:
            backgrounds = [p for p in backgrounds if p not in set(missing)]
            ctx.log(f"bỏ qua {len(missing)} nền không còn trên đĩa (còn {len(backgrounds)}): "
                    + ", ".join(Path(p).name for p in missing[:10]), level=logging.WARNING)
    elif background_type == "media" and (not image or not Path(image).is_file()):
        raise JobFatalError(f"source_unavailable: background missing: {image}")

    width, height = str(render_config.get("resolution") or "1920x1080").split("x")
    resolution = (int(width), int(height))
    common = {
        "resolution": resolution,
        "fps": int(render_config.get("fps") or 30),
        "fit_mode": render_config.get("fit_mode") or "auto",
        "codec": render_config.get("codec") or "libx264",
        "quality": int(render_config.get("crf") or 20),
        "audio_bitrate": render_config.get("audio_bitrate") or "320k",
    }
    intro = None
    outro = None
    music_path = render_config.get("music_path")
    music_volume = render_config.get("music_volume", 0.20)
    # Snapshots frozen before chapter-end music shipped carry none of these
    # keys; music_bed falls back to the defaults video_config hands out, so an
    # old snapshot renders the same way a fresh one would.
    music_mix = {
        key: render_config[key]
        for key in ("music_chapter_end_seconds", "music_random_start", "music_fade_enabled")
        if key in render_config
    }
    seq_config = snapshot.get("sequence_config") or {}
    waveform_config = seq_config
    # Snapshot cũ (trước khi có card) không mang khoá này -> render như trước.
    # Snapshot chưa có card_backdrop (hoặc ảnh đã bị xoá) thì tra lại ảnh gốc hiện tại.
    backdrop = snapshot.get("card_backdrop")
    if not backdrop or not Path(backdrop).is_file():
        backdrop = image_overlay.clean_backdrop(book, patch)
    card = _card_options(seq_config, backdrop)

    # Transparent branding layers (plus a moving-watermark sidecar) for FFmpeg.
    branding_overlay_path = save_video_branding(
        resolution, branding,
        Path(settings.data_root) / "books" / str(book.id) / ".branding" / f"branding_{patch.id}.png",
        text_overlays=seq_config.get("video_text_overlays"), book=book, patch=patch)

    def render_main(target: str) -> None:
        if background_type == "gameplay":
            gameplay = snapshot.get("gameplay") or {}
            clips = gameplay.get("clips") or []
            if not clips:
                raise JobFatalError("source_unavailable: gameplay replay list empty")
            with tempfile.TemporaryDirectory(prefix="gameplay_") as tmp:
                paths = []
                for clip in clips:
                    path = clip.get("file_path")
                    replay_id = clip.get("replay_id")
                    if not path or replay_id is None:
                        raise JobFatalError("source_unavailable: invalid gameplay clip snapshot")
                    needs_render = not Path(path).is_file()
                    if not needs_render:
                        try:
                            corrupt = Path(path).stat().st_size == 0
                        except OSError:
                            corrupt = True
                        if not corrupt:
                            rate = video_gen._probe_frame_rate(path)
                            geom = video_gen._probe_video_geometry(path)
                            corrupt = (rate == 0.0 and geom is None)
                        needs_render = corrupt
                        if corrupt:
                            ctx.log(f"gameplay clip corrupt, re-rendering: {path}", level=logging.WARNING)
                    if needs_render:
                        Path(path).parent.mkdir(parents=True, exist_ok=True)
                        gameplay_renderer.render_replay(load_replay(ctx.conn, int(replay_id)), path,
                                                        resolution=common["resolution"], fps=common["fps"],
                                                        quality=common["quality"])
                        apply_replay_stats(ctx.conn, int(replay_id))
                    paths.append(path)
                visual = str(Path(tmp) / "visual.mp4")
                video_gen.concat_video_segments(
                    paths,
                    visual,
                    resolution=common["resolution"],
                    fps=common["fps"],
                    quality=common["quality"],
                )
                waveform_policy = gameplay.get("waveform_policy", "forbidden")
                effects = {**seq_config, "waveform_enabled": bool(seq_config.get("waveform_enabled"))
                           and waveform_policy != "forbidden"}

                video_gen.generate_segment(
                    visual, audio, target, image_type="none", use_nvenc=False,
                    music_path=music_path, music_volume=music_volume,
                    music_mix=music_mix, **common,
                    waveform_config=effects,
                    progress_bar=bool(seq_config.get("progress_bar_enabled")),
                    branding_overlay_path=branding_overlay_path,
                )
        elif sequence:
            video_gen.generate_background_sequence(
                backgrounds, audio, target,
                image_duration=float(seq_config.get("image_duration_seconds", 15)),
                mode=seq_config.get("background_mode", "sequential"),
                seed=f"{book.id}-{patch.id}",
                start_index=patch.patch_index,
                music_path=music_path, music_volume=music_volume, music_mix=music_mix,
                crossfade=bool(seq_config.get("crossfade_enabled")),
                crossfade_seconds=float(seq_config.get("crossfade_seconds", 1)),
                ken_burns=bool(seq_config.get("ken_burns_enabled")),
                progress_bar=bool(seq_config.get("progress_bar_enabled")),
                **common, waveform_config=waveform_config,
                branding_overlay_path=branding_overlay_path, **card,
            )
        elif card and video_gen.is_video_background(image):
            # Một video nền duy nhất: vẫn đặt thành card trên ảnh gốc.
            video_gen.generate_background_sequence(
                [image], audio, target,
                image_duration=float(seq_config.get("image_duration_seconds", 15)),
                seed=f"{book.id}-{patch.id}", start_index=patch.patch_index,
                music_path=music_path, music_volume=music_volume, music_mix=music_mix,
                progress_bar=bool(seq_config.get("progress_bar_enabled")),
                **common, waveform_config=waveform_config,
                branding_overlay_path=branding_overlay_path, **card,
            )
        else:
            video_gen.generate_segment(
                image, audio, target,
                image_type=snapshot.get("image_type") or "none",
                use_nvenc=settings.use_nvenc, music_path=music_path,
                music_volume=music_volume, music_mix=music_mix, **common,
                waveform_config=waveform_config,
                branding_overlay_path=branding_overlay_path,
            )

    def render(target: str) -> None:
        if not intro and not outro:
            render_main(target)
            return
        with tempfile.TemporaryDirectory(prefix="patch_video_") as tmp:
            segments = []
            if intro:
                intro_video = str(Path(tmp) / "intro.mp4")
                video_gen.generate_segment(image, intro, intro_video, image_type="none", **common, branding_overlay_path=branding_overlay_path)
                segments.append(intro_video)
            main_video = str(Path(tmp) / "main.mp4")
            render_main(main_video)
            segments.append(main_video)
            if outro:
                outro_video = str(Path(tmp) / "outro.mp4")
                video_gen.generate_segment(image, outro, outro_video, image_type="none", **common, branding_overlay_path=branding_overlay_path)
                segments.append(outro_video)
            video_gen.concat_segments(segments, target)

    ctx.log(f"render patch {patch.id} từ snapshot (sequence={sequence})")
    expected = _expected_video(audio, render_config)
    validator = partial(validate_video, expected=expected)
    if background_type == "gameplay":
        background_kind = "gameplay"
    elif sequence:
        background_kind = "chuỗi nền"
    else:
        background_kind = "video nền" if video_gen.is_video_background(image) else "ảnh tĩnh"
    profile, passes = _render_profile(
        common=common, audio=audio, background=background_kind, sequence=sequence,
        crossfade=bool(seq_config.get("crossfade_enabled")),
        waveform=bool(seq_config.get("waveform_enabled")),
        branding=bool(branding_overlay_path), extras=bool(intro) + bool(outro))
    with ctx.keep_alive(), RenderProgress(
            ctx, video_seconds=expected.duration_seconds, config=profile, passes=passes):
        try:
            result = publish_validated_video(output, render, validator=validator)
        except VideoValidationError as exc:
            _persist_validation_report(ctx, patch.id, exc.result, expected)
            raise
    _persist_validation_report(ctx, patch.id, result, expected)
    return output


def handle(ctx) -> dict:
    patch_id = ctx.job.payload.get("patch_id")
    if patch_id is None:
        raise JobFatalError("payload missing patch_id")
    patch = repository.get_patch(ctx.conn, patch_id)
    if patch is None:
        raise JobFatalError(f"patch {patch_id} not found")
    book = repository.get_book(ctx.conn, patch.book_id)
    pipeline = ctx.conn.execute("SELECT * FROM patch_pipeline WHERE patch_id=?", (patch_id,)).fetchone()
    if book is None:
        raise JobFatalError("source_unavailable: book missing")
    # Chỉ-đọc: dùng resolver để tìm file thật (tương thích cả layout cũ/mới)
    _resolved = repository.resolve_patch_audio(patch)
    if _resolved is None:
        raise JobFatalError(f"source_unavailable: audio missing: {patch.audio_path}")
    _resolved_audio = str(_resolved)
    recovery_upload_id = ctx.job.payload.get("recovery_upload_id")
    recovery_pipeline = (dict(pipeline) if pipeline else None) if recovery_upload_id is not None else None
    _step(ctx, 0, "preparing")

    snapshot = ctx.job.payload.get("snapshot")
    if isinstance(snapshot, dict):
        if ctx.job.payload.get("schema_version") not in {1, 2, 3, 4}:
            raise JobFatalError("payload snapshot unsupported")
        pipeline_row = dict(pipeline) if pipeline else {}
        _account_render_attempt(ctx, patch_id, pipeline_row, recovery_upload_id)
        output = _render_from_snapshot(ctx, patch, book, pipeline_row, snapshot)
        _step(ctx, 4, "registering")
        if ctx.should_cancel():
            # Render 36 phút cho một job đã bị hủy (trường hợp job 6268): giữ file
            # trên đĩa nhưng không đăng ký videos/pipeline, để bản render thay thế
            # (job 6287) không bị đè trạng thái.
            ctx.log("job đã bị hủy: bỏ qua đăng ký video", level=logging.WARNING)
            _step(ctx, 6, "done")
            return {"output_path": output, "video_id": None, "youtube": None,
                "render": render_stats(ctx)}
        video = upsert_patch_video(ctx.conn, book_id=book.id, patch_id=patch_id,
                                   file_path=output, resolution=book.video_resolution)
        _mark_pipeline_video_done(ctx, patch_id, video["id"], output)
        if snapshot.get("background_type") == "gameplay":
            token = (snapshot.get("gameplay") or {}).get("reservation_token") if snapshot.get("schema_version") == 3 else None
            for clip_path in consume_reserved(ctx.conn, patch_id, token):
                Path(clip_path).unlink(missing_ok=True)
    else:
        output = (recovery_pipeline["video_path"] if recovery_pipeline else None) or str(
            repository.get_patch_video_path(book.id, patch.patch_index)
        )
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        if recovery_pipeline:
            _account_render_attempt(ctx, patch_id, recovery_pipeline, recovery_upload_id)
        media = json.loads(recovery_pipeline["media_snapshot"] or "{}") if recovery_pipeline else {}
        render_config = media.get("render_config")
        if recovery_pipeline:
            persisted_snapshot = media.get("render_snapshot")
            if isinstance(persisted_snapshot, dict):
                output = _render_from_snapshot(ctx, patch, book, recovery_pipeline, persisted_snapshot)
                _step(ctx, 4, "registering")
                if ctx.should_cancel():
                    ctx.log("job đã bị hủy: bỏ qua đăng ký video", level=logging.WARNING)
                    _step(ctx, 6, "done")
                    return {"output_path": output, "video_id": None, "youtube": None,
                "render": render_stats(ctx)}
                video = upsert_patch_video(ctx.conn, book_id=book.id, patch_id=patch_id,
                                           file_path=output, resolution=book.video_resolution)
                _mark_pipeline_video_done(ctx, patch_id, video["id"], output)
                if persisted_snapshot.get("background_type") == "gameplay":
                    token = ((persisted_snapshot.get("gameplay") or {}).get("reservation_token")
                             if persisted_snapshot.get("schema_version") == 3 else None)
                    for clip_path in consume_reserved(ctx.conn, patch_id, token):
                        Path(clip_path).unlink(missing_ok=True)
                resume_upload_after_render(ctx.conn, recovery_upload_id)
                _step(ctx, 6, "done")
                return {"output_path": output, "video_id": video["id"], "youtube": None,
                "render": render_stats(ctx)}
            image = recovery_pipeline["thumbnail_path"]
            if image and image_overlay.is_vault_thumbnail(image):
                # Thumbnail lấy từ MediaVault chỉ dành cho YouTube: video dựng bằng
                # overlay chung như trước.
                image = image_overlay.ensure_patch_overlay(
                    book, patch, settings.default_font_path or None,
                    branding=get_effective_branding_config(ctx.conn, book)) or image
            if not image or not Path(image).is_file():
                raise JobFatalError(f"source_unavailable: thumbnail missing: {image}")
            if render_config is not None and not isinstance(render_config, dict):
                raise JobFatalError("source_unavailable: invalid render config snapshot")
            render_config = render_config or {
                "resolution": book.video_resolution or "1920x1080",
                "fps": book.video_fps or 30,
                "fit_mode": "auto",
            }
            for key in ("music_path",):
                value = render_config.get(key)
                if value and not Path(value).is_file():
                    raise JobFatalError(f"source_unavailable: {key} missing: {value}")
            _step(ctx, 1, "overlay")
            _step(ctx, 2, "encoding")
            expected = _expected_video(_resolved_audio, render_config or {})
            validator = partial(validate_video, expected=expected)
            profile = {
                "resolution": render_config.get("resolution"), "fps": render_config.get("fps"),
                "codec": render_config.get("codec") or "libx264",
                "background": "video nền" if video_gen.is_video_background(image) else "ảnh tĩnh",
                "effects": "",
            }
            with ctx.keep_alive(), RenderProgress(
                    ctx, video_seconds=expected.duration_seconds, config=profile):
                try:
                    result = publish_validated_video(
                        output,
                        lambda temp: video_gen.generate_standalone_video(
                            _resolved_audio, image, temp, **render_config),
                        validator=validator,
                    )
                except VideoValidationError as exc:
                    _persist_validation_report(ctx, patch_id, exc.result, expected)
                    raise
            _persist_validation_report(ctx, patch_id, result, expected)
        else:
            config = get_effective_video_config(ctx.conn, book)
            branding = get_effective_branding_config(ctx.conn, book)
            fallback = video_gen.resolve_patch_image(patch, book, settings.default_background_image)
            raw_bg = video_gen.resolve_configured_patch_image(patch, config, fallback or "")
            if not raw_bg:
                raise JobFatalError("source_unavailable: background missing")
            backgrounds = media_library.expand_backgrounds(config)
            sequence = len(backgrounds) > 1 and not (patch.image_path and Path(patch.image_path).exists())
            _step(ctx, 1, "overlay")
            if sequence or video_gen.is_video_background(raw_bg):
                image, image_type = raw_bg, "none"
            else:
                image = image_overlay.ensure_patch_overlay(
                    book, patch, settings.default_font_path or None, background_path=raw_bg,
                    branding=branding,
                    extra_overlays=image_overlay.narrator_credit_overlays(book, config, patch),
                ) or raw_bg
                image_type = patch.image_type if patch.image_type and patch.image_type != "static" else (book.default_image_animation or "none")
            music_path = None
            if book.music_id is not None:
                music = repository.get_music(ctx.conn, book.music_id)
                if music and Path(music.file_path).is_file():
                    music_path = music.file_path
            intro = None
            outro = None
            width, height = (book.video_resolution or "1920x1080").split("x")
            resolution = (int(width), int(height))
            common = {
                "resolution": resolution, "fps": book.video_fps or 30,
                "fit_mode": config.get("fit_mode") or "auto",
                "codec": config["codec"], "quality": config["quality"],
                "audio_bitrate": config["audio_bitrate"],
            }

            # Transparent branding layers (plus a moving-watermark sidecar) for FFmpeg.
            branding_overlay_path = save_video_branding(
                resolution, branding,
                Path(settings.data_root) / "books" / str(book.id) / ".branding" / f"branding_{patch.id}.png",
                text_overlays=config.get("video_text_overlays"), book=book, patch=patch)
            backdrop = None
            if config.get("background_card_enabled") and (sequence or video_gen.is_video_background(raw_bg)):
                backdrop = image_overlay.card_backdrop(book, patch, config)
            card = _card_options(config, backdrop)

            # Legacy path không có snapshot: dùng audio đã resolve (chỉ-đọc)
            _audio = _resolved_audio

            def render_main(target: str) -> None:
                if sequence:
                    video_gen.generate_background_sequence(
                        backgrounds, _audio, target,
                        image_duration=float(config.get("image_duration_seconds", 15)),
                        mode=config.get("background_mode", "sequential"), seed=f"{book.id}-{patch.id}",
                        start_index=patch.patch_index, music_path=music_path,
                        music_volume=book.music_volume, music_mix=config,
                        crossfade=bool(config.get("crossfade_enabled")),
                        crossfade_seconds=float(config.get("crossfade_seconds", 1)),
                        ken_burns=bool(config.get("ken_burns_enabled")),
                        progress_bar=bool(config.get("progress_bar_enabled")), **common,
                        waveform_config=config,
                        branding_overlay_path=branding_overlay_path, **card,
                    )
                elif card and video_gen.is_video_background(image):
                    video_gen.generate_background_sequence(
                        [image], _audio, target,
                        image_duration=float(config.get("image_duration_seconds", 15)),
                        seed=f"{book.id}-{patch.id}", start_index=patch.patch_index,
                        music_path=music_path, music_volume=book.music_volume, music_mix=config,
                        progress_bar=bool(config.get("progress_bar_enabled")), **common,
                        waveform_config=config,
                        branding_overlay_path=branding_overlay_path, **card,
                    )
                else:
                    video_gen.generate_segment(
                        image, _audio, target, image_type=image_type,
                        use_nvenc=settings.use_nvenc, music_path=music_path,
                        music_volume=book.music_volume, music_mix=config, **common,
                        waveform_config=config,
                        branding_overlay_path=branding_overlay_path,
                    )

            def render(target: str) -> None:
                if not intro and not outro:
                    render_main(target)
                    return
                with tempfile.TemporaryDirectory(prefix="patch_video_") as tmp:
                    segments = []
                    if intro:
                        intro_video = str(Path(tmp) / "intro.mp4")
                        video_gen.generate_segment(raw_bg, intro, intro_video, image_type="none", **common, branding_overlay_path=branding_overlay_path)
                        segments.append(intro_video)
                    main_video = str(Path(tmp) / "main.mp4")
                    render_main(main_video); segments.append(main_video)
                    if outro:
                        outro_video = str(Path(tmp) / "outro.mp4")
                        video_gen.generate_segment(raw_bg, outro, outro_video, image_type="none", **common, branding_overlay_path=branding_overlay_path)
                        segments.append(outro_video)
                    video_gen.concat_segments(segments, target)

            ctx.log(f"render patch {patch_id}: audio={_audio} background={raw_bg}")
            _step(ctx, 2, "encoding")
            render_config = {**common, "intro_audio": intro, "outro_audio": outro}
            expected = _expected_video(_audio, render_config)
            validator = partial(validate_video, expected=expected)
            if sequence:
                background_kind = "chuỗi nền"
            else:
                background_kind = "video nền" if video_gen.is_video_background(raw_bg) else "ảnh tĩnh"
            profile, passes = _render_profile(
                common=common, audio=_audio, background=background_kind, sequence=sequence,
                crossfade=bool(config.get("crossfade_enabled")),
                waveform=bool(config.get("waveform_enabled")),
                branding=bool(branding_overlay_path), extras=bool(intro) + bool(outro))
            with ctx.keep_alive(), RenderProgress(
                    ctx, video_seconds=expected.duration_seconds, config=profile, passes=passes):
                try:
                    result = publish_validated_video(output, render, validator=validator)
                except VideoValidationError as exc:
                    _persist_validation_report(ctx, patch_id, exc.result, expected)
                    raise
            _persist_validation_report(ctx, patch_id, result, expected)

        _step(ctx, 4, "registering")
        if ctx.should_cancel():
            ctx.log("job đã bị hủy: bỏ qua đăng ký video", level=logging.WARNING)
            _step(ctx, 6, "done")
            return {"output_path": output, "video_id": None, "youtube": None,
                "render": render_stats(ctx)}
        video = upsert_patch_video(ctx.conn, book_id=book.id, patch_id=patch_id,
                                   file_path=output, resolution=book.video_resolution)
        _mark_pipeline_video_done(ctx, patch_id, video["id"], output)

    youtube_status = None
    if ctx.should_cancel():
        ctx.log("job đã bị hủy: bỏ qua publish/upload", level=logging.WARNING)
    elif recovery_upload_id is not None:
        resume_upload_after_render(ctx.conn, recovery_upload_id)
    elif ctx.job.payload.get("upload_youtube"):
        from app.patch_publishing import run_patch_publish_stage
        _step(ctx, 5, "publishing")
        seed_patch_video(ctx.conn, patch_id, video["id"], output)
        youtube_status = run_patch_publish_stage(ctx.conn, patch_id)
        upload_id = youtube_status.get("youtube_upload_id")
        if upload_id:
            privacy = ctx.job.payload.get("privacy")
            if privacy in {"private", "unlisted", "public"}:
                ctx.conn.execute(
                    "UPDATE youtube_uploads SET privacy_status=? WHERE id=?",
                    (privacy, upload_id),
                )
                ctx.conn.commit()
            store.enqueue(
                ctx.conn, "youtube_upload", payload={"upload_id": upload_id},
                book_id=book.id, patch_id=patch_id,
                dedupe_key=f"youtube_upload:upload={upload_id}",
            )
    _step(ctx, 6, "done")
    ctx.log(f"video xong -> {output}")
    return {"output_path": output, "video_id": video["id"], "youtube": youtube_status,
                "render": render_stats(ctx)}
