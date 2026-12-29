"""Video generation: static image, Ken Burns animated, multi-segment concat, standalone."""
from __future__ import annotations

import logging
import random
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from app import font_catalog, media_library, music_bed, subtitle_gen
from app.audio_mastering import VIDEO_SAMPLE_RATE, VIDEO_TARGET_LUFS, loudnorm_filter
from app.config import settings
from app.models import Book, Patch
from app.subtitle_gen import ass_bgr

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str, dict], None]

# Background files with these extensions are treated as looping video
# backgrounds instead of still images. Single source of truth shared with the
# upload/preview routes.
VIDEO_BACKGROUND_EXTENSIONS = {".mp4", ".webm", ".mov"}

# Every segment's audio is encoded to exactly this format. concat_segments
# stream-copies the audio, writing a single AudioSpecificConfig taken from the
# first segment, so a segment that disagrees on rate or layout yields a file
# that muxes and probes cleanly but fails to decode ("channel element N is not
# allocated"). Segment audio must therefore never be inherited from the input:
# greeting audio is a raw user upload and narration is TTS output whose rate
# depends on the engine. 48kHz stereo is YouTube's recommended upload format.
AUDIO_SAMPLE_RATE = VIDEO_SAMPLE_RATE
AUDIO_CHANNELS = 2
# Normalize the final narration mix, not each TTS chunk.  A single output-stage
# pass keeps patch-to-patch loudness consistent, raises naturally quiet voices,
# and leaves true-peak headroom for AAC encoding.
# Normalize in the *output* channel layout. Converting mono only after loudnorm
# attenuates each stereo channel by 3 dB, wasting true-peak headroom; measuring
# the final layout first also keeps mono, stereo and music-mix paths consistent.
AUDIO_LOUDNESS_FILTER = "aformat=channel_layouts=stereo," + loudnorm_filter(
    target_lufs=VIDEO_TARGET_LUFS, sample_rate=AUDIO_SAMPLE_RATE,
)

# Still-image sources (JPEG/PNG) decode as full-range YUV, and '-pix_fmt yuv420p'
# keeps that range: x264 tags the stream full-range and ffprobe reports the
# deprecated alias 'yuvj420p', which the integrity validator rejects. Squeezing
# every chain into limited range through scale first makes probes report a plain
# 'yuv420p' stream.
_LIMITED_RANGE_SUFFIX = ",scale=in_range=auto:out_range=tv"


def is_video_background(path: str | Path | None) -> bool:
    """True if the background path points to a loopable video (by extension)."""
    if not path:
        return False
    return Path(path).suffix.lower() in VIDEO_BACKGROUND_EXTENSIONS


def _emit(on_progress: ProgressCallback | None, event: str, **fields) -> None:
    if on_progress is not None:
        try:
            on_progress(event, fields)
        except Exception:
            pass


# Windows kills ffmpeg processes under memory-commit pressure or stray console
# events before they produce any diagnostic output; the exit status is then a
# raw NTSTATUS (>= 0x80000000) such as 0xC0000142 DLL_INIT_FAILED or
# 0xC000013A CONTROL_C_EXIT instead of ffmpeg's own 1/255. The identical
# command succeeds when rerun moments later, so retry these instead of burning
# a job-level render attempt (patch renders are capped at MAX_PATCH_RENDER_ATTEMPTS).
_ENCODER_RETRIES = 2

# ffmpeg also returns its own negative AVERROR as the process exit status, and
# Windows hands that back as an unsigned DWORD: ENOENT (-2) arrives as
# 0xFFFFFFFE, which lands inside the NTSTATUS range above. Those are
# deterministic ffmpeg errors ("No such file or directory" on an input or the
# output directory) that no amount of retrying fixes, so only exit statuses
# below this floor count as a crash worth retrying.
_ERRNO_EXIT_FLOOR = 0xFFFFFF00


def _is_transient_crash(returncode: int) -> bool:
    """True for the Windows NTSTATUS crash statuses worth retrying.

    Only NTSTATUS codes with error severity (0xC0000000-0xCFFFFFFF) are
    genuine Windows crashes such as DLL_INIT_FAILED / CONTROL_C_EXIT /
    ACCESS_VIOLATION.  ffmpeg's own failures are returned as AVERROR_* values
    (FFERRTAG fourcc codes like 0xBE... or -errno values like 0xFFFFFFFE)
    which also have the high bit set but are deterministic, so retrying them
    only burns render attempts.
    """
    return 0xC0000000 <= returncode <= 0xCFFFFFFF


# callback(out_seconds, speed, fps, done): vị trí ffmpeg đã mã hóa tới trong lần gọi
# hiện tại. Gắn theo thread vì mỗi job render chạy trọn trong một thread của runner,
# nhờ vậy không phải luồn tham số qua mọi hàm generate_*/concat_*.
EncoderProgress = Callable[[float, float | None, float | None, bool], None]
_encoder_progress = threading.local()


@contextmanager
def encoder_progress(callback: EncoderProgress):
    """Trong khối này, mọi lần ffmpeg mã hóa lại (không phải stream copy) trên thread
    hiện tại báo tiến độ thật qua ``callback``."""
    previous = getattr(_encoder_progress, "callback", None)
    _encoder_progress.callback = callback
    try:
        yield
    finally:
        _encoder_progress.callback = previous


def _is_stream_copy(cmd: list[str]) -> bool:
    """Lệnh chỉ remux (-c copy / -c:v copy) chạy vài giây, không đáng tính tiến độ."""
    return any(flag in ("-c", "-c:v") and value == "copy" for flag, value in zip(cmd, cmd[1:]))


def _float_or_none(raw: str) -> float | None:
    try:
        return float(raw)
    except ValueError:
        return None  # ffmpeg in "N/A" trước khi có frame đầu tiên


def _run_with_progress(
    cmd: list[str], callback: EncoderProgress, *, cwd: str | None = None
) -> subprocess.CompletedProcess:
    """Như subprocess.run(check=True, capture_output=True) nhưng đọc '-progress' của
    ffmpeg trong lúc chạy. stderr đi vào file tạm: để nó trong PIPE mà không đọc song
    song thì ffmpeg treo khi buffer đầy."""
    full = [cmd[0], "-progress", "pipe:1", "-nostats", *cmd[1:]]
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as stderr_file:
        process = subprocess.Popen(full, stdout=subprocess.PIPE, stderr=stderr_file,
                                   text=True, encoding="utf-8", errors="replace", cwd=cwd)
        out_seconds, speed, fps = 0.0, None, None
        try:
            assert process.stdout is not None
            for line in process.stdout:
                key, _, value = line.strip().partition("=")
                if key in ("out_time_us", "out_time_ms"):
                    # Tên gọi lịch sử: cả hai khóa đều tính bằng micro giây.
                    micros = _float_or_none(value)
                    if micros is not None and micros >= 0:
                        out_seconds = micros / 1_000_000
                elif key == "speed":
                    speed = _float_or_none(value.rstrip("x"))
                elif key == "fps":
                    fps = _float_or_none(value)
                elif key == "progress":
                    try:
                        callback(out_seconds, speed, fps, value == "end")
                    except Exception:  # noqa: BLE001 — báo tiến độ không được làm hỏng render
                        pass
        except BaseException:
            process.kill()
            raise
        finally:
            process.stdout.close()
            returncode = process.wait()
        stderr_file.seek(0)
        stderr = stderr_file.read()
    if returncode:
        raise subprocess.CalledProcessError(returncode, cmd, output="", stderr=stderr)
    return subprocess.CompletedProcess(cmd, returncode, "", stderr)


def _run_encoder(cmd: list[str], *, cwd: str | None = None) -> subprocess.CompletedProcess:
    delay = 2.0
    last_exc: subprocess.CalledProcessError | None = None
    callback = getattr(_encoder_progress, "callback", None)
    for attempt in range(_ENCODER_RETRIES + 1):
        try:
            if callback is not None and not _is_stream_copy(cmd):
                return _run_with_progress(cmd, callback, cwd=cwd)
            return subprocess.run(cmd, check=True, capture_output=True, text=True, cwd=cwd)
        except subprocess.CalledProcessError as exc:
            if not _is_transient_crash(exc.returncode):
                logger.warning("ffmpeg failed (%s): %s", exc.returncode,
                               (exc.stderr or "")[-500:])
                raise
            last_exc = exc
            if attempt < _ENCODER_RETRIES:
                logger.warning(
                    "ffmpeg crashed with exit status %s, retrying (%d/%d): %s",
                    exc.returncode, attempt + 1, _ENCODER_RETRIES, cmd[0],
                )
                time.sleep(delay)
                delay *= 2
    assert last_exc is not None
    # Every retry is exhausted: log the diagnostics too, otherwise the crash
    # branch swallows ffmpeg's own message and the failure is undebuggable.
    logger.warning("ffmpeg failed after %d retries (%s): %s", _ENCODER_RETRIES,
                   last_exc.returncode, (last_exc.stderr or "")[-500:])
    raise last_exc


def _ensure_out_dir(out_path: str) -> None:
    """Recreate the output directory immediately before writing to it.

    A render can run for hours between the caller's mkdir and the final mux
    (gameplay episodes concat ~200 clips), and the output directory is empty
    that whole time — long enough for a cleanup pass to remove it. ffmpeg then
    exits ENOENT with the partial render already paid for.
    """
    parent = Path(out_path).parent
    if str(parent):
        parent.mkdir(parents=True, exist_ok=True)


def _probe_audio_seconds(path: str) -> float | None:
    """Duration of an audio file in seconds, or None if it cannot be determined.

    Returning None rather than raising keeps generate_segment working on inputs
    ffprobe cannot read: the caller falls back to '-shortest' alone, which is the
    behaviour that shipped before the duration bound was added.
    """
    try:
        result = subprocess.run(
            [settings.get_ffprobe_path(), "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, check=True,
        )
        seconds = float(result.stdout.strip())
    except (OSError, subprocess.SubprocessError, AttributeError, TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


def _resolve_fit_mode(mode: str, width: int, height: int) -> str:
    """Resolve 'auto' against the frame shape; pass any explicit mode through."""
    if mode != "auto":
        return mode
    return "blur" if height >= width else "contain"


def _build_fit_filter(width: int, height: int, mode: str = "contain") -> str:
    """Build the filter chain that fits an arbitrary source into width x height.

    'contain' letterboxes the source inside the frame (the original behaviour,
    and the only sensible choice while both source and target are 16:9).
    'cover' fills the frame and crops the overflow. 'blur' fills the frame with
    a blurred, cropped copy of the source and centres the untouched image on
    top - the standard treatment for portrait output, where the background
    library is landscape and 'contain' would leave two thirds of the frame
    black.

    'auto' resolves to 'blur' as soon as the frame stops being landscape, and
    to 'contain' otherwise. Resolving here rather than at the call sites keeps
    every caller free to pass the stored config value straight through.

    'blur' returns a multi-chain graph (chains separated by ';') with one
    implicit input and one implicit output. That composes both as a bare '-vf'
    argument and as the body of a labelled '[0:v]...[out]' filter_complex
    chain, so callers do not have to special-case it. Labels are prefixed with
    'fit' to stay clear of the waveform graph's labels.
    """
    mode = _resolve_fit_mode(mode, width, height)
    if mode == "cover":
        return (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height}"
        )
    if mode == "blur":
        return (
            "split=2[fitbg][fitfg];"
            f"[fitbg]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},gblur=sigma=25[fitbgb];"
            f"[fitfg]scale={width}:{height}:force_original_aspect_ratio=decrease[fitfgs];"
            "[fitbgb][fitfgs]overlay=(W-w)/2:(H-h)/2"
        )
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
    )


# Windows-only, matching the rest of this codebase's font handling (see
# image_overlay.py's _FONT_PATHS): the burned-in subtitle style is resolved
# by name through Windows' own DirectWrite font provider, which this ffmpeg
# build's libass uses automatically. fontsdir is kept as an explicit,
# verified-working fallback rather than relied on alone - see
# _build_subtitle_filter's docstring.
# fontsdir points at the project's bundled (Google) fonts; Windows fonts are
# still found by family name through DirectWrite, so both sets are usable.
_SUBTITLE_FONTS_DIR = str(font_catalog.BUNDLED_FONT_DIR)
_SUBTITLE_ALIGNMENT_BY_POSITION = {"top": 8, "center": 5, "bottom": 2}


def _escape_ffmpeg_filter_path(path) -> str:
    """Escape a filesystem path for use as a value inside an ffmpeg
    filtergraph option string (e.g. subtitles=filename=...:fontsdir=...).

    Backslashes become forward slashes (both are accepted on Windows) and the
    value is wrapped in single quotes so ',' and ':' inside it are read
    literally by ffmpeg's own filtergraph parser - except a drive-letter
    colon, which still needs its own backslash escape even inside single
    quotes, or libass's *separate* argument parser (one layer further in)
    truncates the value at the first colon. Confirmed against a real ffmpeg
    build (subprocess, not a shell) rather than assumed from memory - both
    layers have their own quoting rules and disagreeing with either silently
    breaks the filter instead of raising.
    """
    normalized = str(path).replace("\\", "/")
    escaped = normalized.replace(":", r"\:")
    return f"'{escaped}'"


def _build_subtitle_filter(subtitle_path: Path, config: dict) -> str | None:
    """Build the ffmpeg 'subtitles' filter for burning in captions, or None
    when subtitles are off or this segment's audio has no caption sidecar.

    A missing sidecar is a silent no-op, not an error: a voice-clip intro or
    outro is never TTS'd chunk by chunk (see subtitle_gen's module docstring)
    and so never gets one, and a patch synthesized before this feature
    shipped simply predates it. Either way the segment still renders, just
    without captions.

    Uses the 'subtitles' filter rather than 'ass': only 'subtitles' exposes
    force_style, which is what lets font size/colour/position come from
    whatever video_config is current *at render time* rather than being
    frozen into the .ass file when subtitle_gen wrote it at TTS time - so a
    pure style change never requires regenerating cues/timing, only
    whatever renders next.
    """
    if not config.get("subtitle_enabled") or not subtitle_path.is_file():
        return None
    font_size = config.get("subtitle_font_size", 60)
    font_family = str(config.get("subtitle_font_family") or subtitle_gen.DEFAULT_FONT_NAME)
    color = ass_bgr(config.get("subtitle_color", "#ffffff"))
    alignment = _SUBTITLE_ALIGNMENT_BY_POSITION.get(config.get("subtitle_position", "bottom"), 2)
    # WrapStyle=0 (smart wrap) + side margins: sidecars written before this
    # carry WrapStyle 2 (no wrapping), so a big font ran off the frame edges.
    # libass accepts WrapStyle as a force_style override of [Script Info].
    margin_x = round(subtitle_gen.PLAY_RES[0] * 0.06)
    force_style = (
        f"WrapStyle=0,Fontname={font_family},Fontsize={font_size},PrimaryColour={color},Alignment={alignment},"
        f"MarginL={margin_x},MarginR={margin_x}"
    )
    if config.get("subtitle_background_enabled"):
        # BorderStyle=4 (libass >= 0.17) draws ONE box in BackColour behind
        # the whole cue; BorderStyle=3 boxes each wrapped line separately and
        # the semi-transparent boxes overlap into a darker band between lines.
        box = ass_bgr(config.get("subtitle_background_color", "#000000"))
        opacity = float(config.get("subtitle_background_opacity", 0.6))
        alpha = f"{round((1 - max(0.0, min(1.0, opacity))) * 255):02X}"
        # With BorderStyle=4 libass grows the box by Outline + Shadow on every
        # side (verified against a real render), and Shadow draws no offset
        # copy of the text in this mode - so Shadow is the box padding while
        # Outline stays a thin text outline.
        padding = max(0, min(80, int(config.get("subtitle_background_padding", 16) or 0)))
        force_style += f",BorderStyle=4,BackColour=&H{alpha}{box[4:]},Outline=2,Shadow={padding}"
    filename_arg = _escape_ffmpeg_filter_path(subtitle_path)
    fontsdir_arg = _escape_ffmpeg_filter_path(_SUBTITLE_FONTS_DIR)
    return f"subtitles=filename={filename_arg}:fontsdir={fontsdir_arg}:force_style='{force_style}'"


def _build_zoompan_filter(image_type: str, width: int, height: int, fps: int, duration: float) -> str:
    """Build ffmpeg zoompan filter string for Ken Burns effects."""
    total_frames = int(duration * fps)
    if total_frames < 1:
        total_frames = 1

    if image_type == "zoom-in":
        return (
            f"zoompan=z='min(zoom+0.0015,1.5)':d={total_frames}"
            f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":s={width}x{height}:fps={fps}"
        )
    elif image_type == "zoom-out":
        return (
            f"zoompan=z='if(eq(on,1),1.5,max(zoom-0.0015,1.0))':d={total_frames}"
            f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":s={width}x{height}:fps={fps}"
        )
    elif image_type == "pan-left":
        return (
            f"zoompan=z='1.2':d={total_frames}"
            f":x='iw*0.2*(1-on/{total_frames})':y='ih/2-(ih/zoom/2)'"
            f":s={width}x{height}:fps={fps}"
        )
    elif image_type == "pan-right":
        return (
            f"zoompan=z='1.2':d={total_frames}"
            f":x='iw*0.2*(on/{total_frames})':y='ih/2-(ih/zoom/2)'"
            f":s={width}x{height}:fps={fps}"
        )
    else:
        return (
            f"zoompan=z='1':d={total_frames}:s={width}x{height}:fps={fps}"
        )


# --- narration waveform overlay ------------------------------------------------
# These mirror frontend/src/components/common/WaveformPreview.tsx. The settings
# dialog animates a *bar* visualiser, so the burned-in overlay has to be built
# from bars too: one showfreqs column per bar, blown up with nearest-neighbour so
# each column becomes a solid column, then combed with a transparent grid so the
# gaps land where the preview draws them. (showwaves, the old source, is a
# per-frame oscilloscope - a hair-thin trace that looks nothing like the preview.)
_WAVE_BAR_PITCH = 34        # frame px per bar; a 1920 band lands on the preview's 56-bar cap
_WAVE_BAR_GAP = 10 / 17     # share of each slot left empty, as in the preview: bars are
                            # 7/17 of a slot, ~30% thinner than the former 10/17
_WAVE_SCALE = 0.7           # waveform band/diameter drawn at ~70% of waveform_height
_WAVE_MIN_BARS = 14
_WAVE_MAX_BARS = 56
_WAVE_RADIAL_BARS = 32
_WAVE_MARGIN = 0.06         # the preview insets the band by 6% of the stage
_WAVE_INNER = 0.3           # circular layout: hole radius as a share of the disc
# The preview draws every style out of the same bars; only "point" swaps the
# column for a floating cap.
_WAVE_MODES = {"line": "bar", "cline": "bar", "p2p": "bar", "point": "dot"}

# Wrap a bar strip into the preview's ring: sample the strip by (angle, radius)
# instead of (x, y). Column -> spoke, height above the strip's baseline -> reach
# past the inner hole, with a faint stroke on the hole itself. The colour is
# painted back on afterwards.
#
# The (angle, radius) lookup never changes between frames, so it is computed once:
# geq evaluates each table on a single frame, ``loop`` repeats it, and ``remap``
# just indexes the strip per frame. Evaluating hypot/atan2 per pixel per frame
# (the previous geq-on-every-frame form) was ~2/3 of the whole mux's CPU time.
_WAVE_RADIUS = "hypot(X-W/2\\,Y-H/2)"
_WAVE_IN_RING = f"between({_WAVE_RADIUS}\\,W*{_WAVE_INNER}\\,W/2)"
_WAVE_OFF_FRAME = 65535     # remap paints coordinates outside the strip with `fill`


def _wave_polar_chains(size: int, fps: int, source: str, label: str) -> list[str]:
    """Chains turning the ``size``-square bar strip ``source`` into its ring ``label``."""
    def table(name: str, pix_fmt: str, expr: str) -> str:
        # trim keeps nullsrc from being pulled forever; loop=-1 repeats the frame.
        return (f"nullsrc=s={size}x{size}:r={fps},format={pix_fmt},geq=lum='{expr}'"
                f",trim=end_frame=1,loop=loop=-1:size=1[{name}]")

    angle = "floor(mod(atan2(X-W/2\\,H/2-Y)/(2*PI)+1\\,1)*W)"
    reach = (f"clip(floor(H-1-({_WAVE_RADIUS}-W*{_WAVE_INNER})"
             f"/(W/2-W*{_WAVE_INNER})*H)\\,0\\,H-1)")
    stroke = f"{_WAVE_IN_RING}*lte(abs({_WAVE_RADIUS}-W*{_WAVE_INNER})\\,2)"
    return [
        table("wavexmap", "gray16le", f"if({_WAVE_IN_RING}\\,{angle}\\,{_WAVE_OFF_FRAME})"),
        table("waveymap", "gray16le", f"if({_WAVE_IN_RING}\\,{reach}\\,{_WAVE_OFF_FRAME})"),
        table("waveringsrc", "gray", f"if({stroke}\\,115\\,0)"),
        # remap's black fill lands on limited-range 16, not 0; the strip itself is
        # pure 0/255, so flooring the low end only clears the fill.
        (f"{source}[wavexmap][waveymap]remap=format=gray:fill=black"
         f",lut=c0='if(lt(val\\,17)\\,0\\,val)'[wavepolar]"),
        f"[wavepolar][waveringsrc]blend=all_mode=lighten:shortest=1[{label}]",
    ]


def _even(value: float, minimum: int = 2) -> int:
    """Filter sizes must stay even or swscale rounds them away from the frame."""
    return max(minimum, int(value) // 2 * 2)


def _wave_bar_count(span: int) -> int:
    return max(_WAVE_MIN_BARS, min(_WAVE_MAX_BARS, round(span / _WAVE_BAR_PITCH)))


def _wave_slot(span: int, bars: int) -> int:
    """Pixels per bar. Kept whole so the nearest-neighbour blow-up and the comb
    that cuts the gaps land on the same column boundaries, and nudged up when
    that would leave the strip an odd number of pixels wide."""
    slot = max(4, round(span / bars))
    return slot + 1 if (slot * bars) % 2 else slot


def _wave_paint(color: str, opacity: float) -> str:
    """showfreqs paints its bars on solid black, and overlaying that straight drops
    a black slab over the frame. So the strip is drawn white, that white becomes
    the alpha channel - antialiased edges included - and the configured colour is
    stamped back over it. Keying off a coloured strip instead would break on dim
    colours: colorchannelmixer's gains stop at 2, well short of the 255/peak a
    near-black waveform would need."""
    red, green, blue = (int(color[index:index + 2], 16) for index in (0, 2, 4))
    return (f"format=rgba,colorchannelmixer=ab={opacity:.4f}:aa=0"
            f",lutrgb=r={red}:g={green}:b={blue}")


def _wave_strip(*, bars: int, slot: int, rows: int, thickness: int, mode: str,
                paint: str | None, fps: int) -> str:
    """One bar strip, ``bars*slot`` wide, with the bars standing on its bottom edge.

    ``rows`` is the height showfreqs renders at: "point" draws only a cap, so it
    is rendered short and stretched to make the cap as chunky as the preview's dot.
    """
    length = bars * slot
    gap = max(2, round(slot * _WAVE_BAR_GAP))
    parts = [
        f"showfreqs=s={bars}x{rows}:mode={mode}:ascale=log:fscale=log"
        f":win_size=2048:rate={fps}:colors=0xffffff",
        paint or "format=gray",
        f"scale={length}:{thickness}:flags=neighbor",
        # drawgrid also rules a horizontal line at y=0; a cell twice the strip
        # height, offset one height up, keeps every horizontal rule off the bars.
        f"drawgrid=x=0:y=-{thickness}:w={slot}:h={2 * thickness}:t={gap}"
        f":color={'black@0' if paint else 'black'}:replace=1",
    ]
    return ",".join(parts)


def _wave_image(style: str, *, bars: int, slot: int, thickness: int, paint: str,
                fps: int, source: str, label: str) -> tuple[list[str], int]:
    """Chains turning ``source`` into ``label``, plus the height they produce."""
    mode = _WAVE_MODES.get(style, "bar")
    length = bars * slot
    if style == "line":
        # Bars stand on the baseline, the way the preview fills "line" upward.
        strip = _wave_strip(bars=bars, slot=slot, rows=thickness, thickness=thickness,
                            mode=mode, paint=paint, fps=fps)
        return [f"{source}{strip}[{label}]"], thickness
    # cline/p2p/point reach both ways from the centre line, so mirror one half
    # strip around it. p2p keeps the two halves apart, as the preview does.
    gap = _even(thickness * 0.06, 0) if style == "p2p" else 0
    body = _even(thickness / 2 - gap, 4)
    rows = max(4, body // 5) if mode == "dot" else body
    strip = _wave_strip(bars=bars, slot=slot, rows=rows, thickness=body,
                        mode=mode, paint=paint, fps=fps)
    chains = [f"{source}{strip},split=2[wavetop][wavebotsrc]"]
    top = "[wavetop]"
    if gap:
        chains.append(f"[wavetop]pad={length}:{body + gap}:0:0:color=black@0[wavetoppad]")
        top = "[wavetoppad]"
    flip = f"vflip,pad={length}:{body + gap}:0:{gap}:color=black@0" if gap else "vflip"
    chains.append(f"[wavebotsrc]{flip}[wavebot]")
    chains.append(f"{top}[wavebot]vstack=inputs=2[{label}]")
    return chains, 2 * (body + gap)


def _waveform_chains(config: dict, width: int, height: int, audio_input: int,
                     video_label: str, fps: int = 30) -> tuple[list[str], str, str]:
    """Burn the narration waveform the way WaveformPreview.tsx draws it, and hand
    the untouched narration back for output mixing."""
    band = round(int(config.get("waveform_height", 120)) * _WAVE_SCALE)
    style = config.get("waveform_style", "line")
    color = str(config.get("waveform_color", "#ffffff")).lstrip("#")
    opacity = float(config.get("waveform_opacity", 0.85))
    layout = config.get("waveform_layout", "horizontal")
    background = str(config.get("waveform_background_color", "#050816")).lstrip("#")
    background_opacity = float(config.get("waveform_background_opacity", 0.55))
    position = config.get("waveform_position", "bottom")
    margin = max(16, round(height * _WAVE_MARGIN))
    paint = _wave_paint(color, opacity)

    if layout == "circular":
        # One square disc, sized off the band slider but never wider than the
        # preview's 90%-of-stage cap. The wrap is done on a work canvas that is
        # never tiny: at the outer radius one strip column stretches over several
        # pixels, so a strip cut to the final size would leave the bars jagged.
        size = _even(min(band, width * 0.9, height - 2 * margin), 64)
        work = max(size, 288)
        slot = _wave_slot(work, _WAVE_RADIAL_BARS)
        work = _WAVE_RADIAL_BARS * slot
        red, green, blue = (int(color[index:index + 2], 16) for index in (0, 2, 4))
        strip = _wave_strip(bars=_WAVE_RADIAL_BARS, slot=slot, rows=work, thickness=work,
                            mode="bar", paint=None, fps=fps)
        wave_chains = [
            f"[waveaudio]{strip}[wavestrip]",
            *_wave_polar_chains(work, fps, "[wavestrip]", "wavemask"),
            "[wavemask]split=2[wavemaska][wavemaskb]",
            f"[wavemaska]format=rgba,lutrgb=r={red}:g={green}:b={blue}[waveplate]",
            f"[waveplate][wavemaskb]alphamerge,colorchannelmixer=aa={opacity}"
            f",scale={size}:{size}[wave]",
        ]
        wave_w = wave_h = size
        x = (width - size) // 2
    elif layout == "vertical":
        # The preview hugs the left edge and runs the full height under a quarter
        # turn; cclock puts the bars' baseline on the right and time bottom-to-top.
        span = _even(height - 2 * margin)
        bars = _wave_bar_count(span)
        slot = _wave_slot(span, bars)
        wave_chains, thickness = _wave_image(
            style, bars=bars, slot=slot, thickness=_even(band),
            paint=paint, fps=fps, source="[waveaudio]", label="waveimg")
        wave_chains.append("[waveimg]transpose=cclock[wave]")
        wave_w, wave_h = thickness, bars * slot
        x = round(width * _WAVE_MARGIN)
    else:
        span = _even(width * 0.94)
        bars = _wave_bar_count(span)
        slot = _wave_slot(span, bars)
        wave_chains, wave_h = _wave_image(
            style, bars=bars, slot=slot, thickness=_even(band),
            paint=paint, fps=fps, source="[waveaudio]", label="wave")
        wave_w = bars * slot
        x = (width - wave_w) // 2

    y = {"top": margin, "center": (height - wave_h) // 2}.get(position, height - wave_h - margin)
    pad = max(12, round((wave_h if layout == "horizontal" else wave_w) * 0.12))
    panel_x, panel_w = (0, width) if layout == "horizontal" else (x - pad, wave_w + 2 * pad)

    chains = [f"[{audio_input}:a]asplit=2[narration][waveaudio]", *wave_chains]
    base = video_label
    if background_opacity > 0:
        chains.append(
            f"{video_label}drawbox=x={panel_x}:y={y - pad}:w={panel_w}:h={wave_h + 2 * pad}"
            f":color=0x{background}@{background_opacity}:t=fill[withpanel]"
        )
        base = "[withpanel]"
    chains += [
        "[wave]split=2[waveglowsrc][wavelit]",
        "[waveglowsrc]gblur=sigma=6[waveglow]",
        f"{base}[waveglow]overlay=x={x}:y={y}:shortest=1[withglow]",
        f"[withglow][wavelit]overlay=x={x}:y={y}:shortest=1[vout]",
    ]
    return chains, "[vout]", "[narration]"


def _prepare_music_bed(
    audio_path: str, music_path: str | None, out_path: str, music_mix: dict | None
) -> tuple[str | None, bool]:
    """Resolve the music input for one mux: ``(path, loop)``.

    Without a music config (the standalone Video Creator) this is the caller's
    own file, stream-looped under the whole narration as it always was. With
    one, the music becomes a bed under the last seconds of every chapter (see
    app/music_bed.py) - already the right length, so it must not be looped -
    and ``None`` when there is nothing to place, which means "render this
    segment without music".
    """
    if not music_path or not music_bed.is_enabled(music_mix):
        return music_path, True
    bed_path = str(Path(out_path).with_name(f".{Path(out_path).stem}.musicbed.wav"))
    return music_bed.build_chapter_bed(audio_path, music_path, bed_path, music_mix), False


def _hash01(seed: str, salt: float) -> str:
    """FFmpeg expression for a pseudo-random 0..1 value fixed per ``seed``."""
    noise = f"sin(({seed})*{salt}+1)*43758.5453"
    return f"({noise}-floor({noise}))"


def _watermark_motion_xy(motion: dict) -> tuple[str, str]:
    """overlay x/y expressions for a moving watermark sprite (W/H frame, w/h sprite)."""
    period = max(3.0, float(motion.get("seconds") or 20))
    margin = max(0, int(motion.get("margin") or 0))
    if motion.get("mode") == "random":
        hop = f"floor(t/{period:g})"
        x = f"{margin}+max(0\,W-w-{2 * margin})*{_hash01(hop, 12.9898)}"
        y = f"{margin}+max(0\,H-h-{2 * margin})*{_hash01(hop, 78.233)}"
        return x, y
    # scroll: enter at the left edge, leave at the right, then start again.
    return f"-w+mod(t\,{period:g})*(W+w)/{period:g}", str(int(motion.get("y") or 0))


def _branding_chains(video_label: str, branding_overlay_path: str | None,
                     first_input: int) -> tuple[list[str], list[str], str]:
    """``(inputs, chains, label)`` that lay the branding over ``video_label``.

    The PNG layers are looped so they cover every frame: a bare one-frame PNG
    paired with ``shortest=1`` used to end the overlay - and the video - after
    the first frame. ``shortest=1`` against the looped layer ends it with the
    main video instead. A moving watermark (see image_overlay.save_video_branding)
    goes on top as a second, animated layer.
    """
    if not branding_overlay_path:
        return [], [], video_label
    from app import image_overlay

    inputs = ["-loop", "1", "-i", branding_overlay_path]
    chains = [f"{video_label}[{first_input}:v]overlay=0:0:shortest=1[vbranded]"]
    label = "[vbranded]"
    motion = image_overlay.load_branding_motion(branding_overlay_path)
    if motion:
        inputs += ["-loop", "1", "-i", str(motion["sprite"])]
        x, y = _watermark_motion_xy(motion)
        chains.append(f"{label}[{first_input + 1}:v]overlay=x={x}:y={y}:shortest=1:eval=frame[vwatermark]")
        label = "[vwatermark]"
    return inputs, chains, label


def generate_segment(
    image_path: str,
    audio_path: str,
    out_path: str,
    *,
    image_type: str = "none",
    resolution: tuple[int, int] = (1920, 1080),
    fps: int = 30,
    fit_mode: str = "contain",
    audio_bitrate: str = "320k",
    crf: int = 20,
    use_nvenc: bool = False,
    music_path: str | None = None,
    music_volume: float = 0.20,
    music_mix: dict | None = None,
    codec: str = "libx264",
    quality: int | None = None,
    marquee_path: str | None = None,
    marquee_meta: str | None = None,
    waveform_config: dict | None = None,
    progress_bar: bool = False,
    on_progress: ProgressCallback | None = None,
    branding_overlay_path: str | None = None,
) -> None:
    """Generate a single video segment from image + audio.

    image_path may be a still image OR a looping video background (see
    VIDEO_BACKGROUND_EXTENSIONS). For a video background the clip is stream-looped
    for the audio duration; image_type (Ken Burns) is ignored and the video's own
    audio track is dropped (only narration + optional music are kept).

    image_type: 'none' (static), 'zoom-in', 'zoom-out', 'pan-left', 'pan-right'
    fit_mode: 'contain' (letterbox), 'cover' (crop to fill), 'blur' (blurred
        backdrop + centred image). See _build_fit_filter.
    music_path: optional background music file (looped, mixed at music_volume ratio)
    music_mix: optional chapter-end music config (see app/music_bed.py). When
        given the music is not looped under the narration: it is rendered into
        a bed under the last seconds of every chapter.

    on_progress: optional callback(event: str, fields: dict) for progress logging.
    Events: segment.start, segment.ffmpeg_start, segment.ffmpeg_done, segment.done,
            segment.failed.
    """
    _ensure_out_dir(out_path)
    if music_path is not None and not Path(music_path).exists():
        raise FileNotFoundError(f"music file not found: {music_path}")
    music_path, loop_music = _prepare_music_bed(audio_path, music_path, out_path, music_mix)

    video_codec = "h264_nvenc" if use_nvenc or codec == "h264_nvenc" else "libx264"
    width, height = resolution
    is_video_bg = is_video_background(image_path)

    _emit(on_progress, "segment.start", path=out_path, image_type=image_type,
          resolution=f"{width}x{height}", fps=fps, codec=video_codec,
          video_background=is_video_bg)

    encode_quality = crf if quality is None else quality
    if use_nvenc or codec == "h264_nvenc":
        quality_args = ["-cq", str(encode_quality)]
        tune_args = []
    else:
        quality_args = ["-crf", str(encode_quality)]
        # '-tune stillimage' only helps genuine still frames; a video background
        # has real motion, so skip it there.
        tune_args = [] if is_video_bg else ["-tune", "stillimage"]

    if is_video_bg:
        # Loop the clip indefinitely; '-shortest' cuts it at the audio duration.
        inputs = [
            "-stream_loop", "-1", "-i", image_path,
            "-i", audio_path,
        ]
    else:
        inputs = [
            "-loop", "1", "-i", image_path,
            "-i", audio_path,
        ]
    next_idx = 2
    music_idx: int | None = None
    if music_path:
        inputs.extend((["-stream_loop", "-1"] if loop_music else []) + ["-i", music_path])
        music_idx = next_idx
        next_idx += 1

    # Both input shapes are infinite ('-loop 1' on a still, '-stream_loop -1' on a
    # clip), so the output length comes from the narration. '-shortest' alone is
    # not enough once the audio is resampled to AUDIO_SAMPLE_RATE: the resampler's
    # latency delays the audio EOF and roughly 1.5s of extra video frames slip
    # through, leaving the video track longer than the audio. Bounding the output
    # with an explicit '-t' keeps the two tracks aligned.
    _emit(on_progress, "segment.probe_duration", path=out_path, audio=audio_path)
    narration_seconds = _probe_audio_seconds(audio_path)
    duration_args = ["-t", f"{narration_seconds:.6f}"] if narration_seconds else []

    if image_type == "none" or is_video_bg:
        # 'fps' must be pinned explicitly: '-loop 1' on a still image defaults to
        # 25fps and a video background inherits its own rate. Segments that
        # disagree get time-stretched by concat_segments' stream copy.
        base_vf = f"{_build_fit_filter(width, height, fit_mode)},fps={fps}{_LIMITED_RANGE_SUFFIX}"
    else:
        zp_filter = _build_zoompan_filter(
            image_type, width, height, fps, narration_seconds or 10.0
        )
        # zoompan's 's=' only sets the output size, it does not preserve the
        # source aspect, so a landscape still fed straight into a portrait frame
        # comes out stretched. Fitting first fixes that - but it also downscales
        # the source to the frame size before the zoom, which costs sharpness at
        # full zoom. Only pay that price when the caller actually asked to
        # reframe; 'contain' keeps the original full-resolution behaviour.
        resolved = _resolve_fit_mode(fit_mode, width, height)
        prefix = "" if resolved == "contain" else f"{_build_fit_filter(width, height, resolved)},"
        base_vf = f"{prefix}{zp_filter},scale=in_range=auto:out_range=tv,format=yuv420p"
    if progress_bar and narration_seconds:
        base_vf += f",drawbox=x=0:y=ih-8:w='iw*t/{narration_seconds:.6f}':h=8:color=0xbaff39@0.9:t=fill"

    waveform = waveform_config if waveform_config and waveform_config.get("waveform_enabled") else None
    subtitle_filter = _build_subtitle_filter(Path(audio_path).with_suffix(".ass"), waveform_config or {})
    audio_chains: list[str] = []
    narration_label = "[1:a]"
    video_map_label = "[vout]"
    video_chains: list[str] = []
    if waveform:
        waveform_chains, video_map_label, narration_label = _waveform_chains(
            waveform, width, height, 1, "[vbase]", fps)
        video_chains = [f"[0:v]{base_vf}[vbase]", *waveform_chains]
    if music_idx is not None:
        audio_chains.append(f"[{music_idx}:a]volume={music_volume}[music]")
        audio_chains.append(f"{narration_label}[music]amix=inputs=2:duration=first:normalize=0[aout]")
        audio_map_label = "[aout]"
    else:
        audio_map_label = narration_label

    # Normalize after the optional music mix so every output path has the same
    # perceived loudness and the narration/music ratio remains unchanged.
    # The branding layers are extra inputs, which a plain '-vf' cannot take.
    use_graph = music_idx is not None or bool(waveform) or bool(branding_overlay_path)
    if use_graph:
        audio_chains.append(f"{audio_map_label}{AUDIO_LOUDNESS_FILTER}[anorm]")
        audio_map_label = "[anorm]"

    if use_graph:
        # Label the video chain: ffmpeg 5+ rejects mapping raw 0:v once it is
        # consumed by the complex filtergraph.
        chains = video_chains + audio_chains if waveform else audio_chains + [f"[0:v]{base_vf}[vout]"]
        if subtitle_filter:
            chains.append(f"{video_map_label}{subtitle_filter}[vsub]")
            video_map_label = "[vsub]"
        branding_inputs, branding_chains, video_map_label = _branding_chains(
            video_map_label, branding_overlay_path, next_idx)
        inputs.extend(branding_inputs)
        chains.extend(branding_chains)
        cmd = [
            settings.get_ffmpeg_path(), "-y",
            *inputs,
            "-filter_complex", ";".join(chains),
            "-map", video_map_label,
            "-map", audio_map_label,
            "-c:v", video_codec,
            *tune_args,
            "-c:a", "aac", "-b:a", audio_bitrate, "-aac_coder", "twoloop",
            "-ar", str(AUDIO_SAMPLE_RATE), "-ac", str(AUDIO_CHANNELS),
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            "-r", str(fps),
            *quality_args,
            *duration_args,
            "-shortest",
            out_path,
        ]
    else:
        # A video background carries its own audio; map streams explicitly so the
        # narration (input 1) is kept and the background's audio is dropped. Still
        # images have no audio, so default stream selection is fine there.
        map_args = ["-map", "0:v", "-map", "1:a"] if is_video_bg else []
        final_vf = f"{base_vf},{subtitle_filter}" if subtitle_filter else base_vf
        cmd = [
            settings.get_ffmpeg_path(), "-y",
            *inputs,
            "-vf", final_vf,
            *map_args,
            "-c:v", video_codec,
            *tune_args,
            "-af", AUDIO_LOUDNESS_FILTER,
            "-c:a", "aac", "-b:a", audio_bitrate, "-aac_coder", "twoloop",
            "-ar", str(AUDIO_SAMPLE_RATE), "-ac", str(AUDIO_CHANNELS),
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            "-r", str(fps),
            *quality_args,
            *duration_args,
            "-shortest",
            out_path,
        ]

    _emit(on_progress, "segment.ffmpeg_start", path=out_path)
    t0 = time.monotonic()
    try:
        _run_encoder(cmd)
    except subprocess.CalledProcessError as exc:
        stderr_tail = (exc.stderr or "")[-500:]
        _emit(on_progress, "segment.failed", path=out_path,
              returncode=exc.returncode, stderr_tail=stderr_tail)
        raise
    finally:
        if not loop_music and music_path:
            Path(music_path).unlink(missing_ok=True)

    elapsed = time.monotonic() - t0
    out_size = Path(out_path).stat().st_size if Path(out_path).exists() else 0
    _emit(on_progress, "segment.ffmpeg_done", path=out_path,
          elapsed_seconds=round(elapsed, 2), size_bytes=out_size)
    _emit(on_progress, "segment.done", path=out_path)


def _probe_frame_rate(path: str) -> float:
    """Container-declared framerate (r_frame_rate) of a file's video stream."""
    try:
        result = subprocess.run(
            [settings.get_ffprobe_path(), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=r_frame_rate",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return 0.0
    # An unreadable rate means "unknown", never a hard failure: the guard below
    # must not be able to break a concat that ffmpeg itself would accept.
    try:
        raw = result.stdout.strip()
        num, _, den = raw.partition("/")
        rate = float(num) / float(den or 1)
    except (AttributeError, TypeError, ValueError, ZeroDivisionError):
        return 0.0
    return rate if rate > 0 else 0.0


def _probe_video_geometry(path: str) -> tuple[int, int] | None:
    try:
        result = subprocess.run(
            [settings.get_ffprobe_path(), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height",
             "-of", "csv=p=0:s=x", path],
            capture_output=True, text=True, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        width, height = (int(value) for value in result.stdout.strip().split("x", 1))
    except (AttributeError, TypeError, ValueError):
        return None
    return (width, height) if width > 0 and height > 0 else None


def _normalize_video_segment(
    source: str,
    target: str,
    *,
    resolution: tuple[int, int],
    fps: int,
    quality: int,
) -> None:
    """Make a legacy gameplay clip safe for stream-copy concat.

    Only mismatching clips take this path. The intermediate CRF is two points
    better than the requested final encode to minimize generational loss when
    generate_segment later combines the visual with narration.
    """
    width, height = resolution
    video_filter = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,"
        f"setsar=1,fps={fps},format=yuv420p"
    )
    _run_encoder([
        settings.get_ffmpeg_path(), "-y", "-hide_banner", "-nostdin", "-nostats",
        "-i", source, "-map", "0:v:0", "-an", "-vf", video_filter,
        "-c:v", "libx264", "-preset", "veryfast",
        "-crf", str(max(16, int(quality) - 2)),
        "-r", str(int(fps)), "-fps_mode", "cfr", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", target,
    ])


def _assert_uniform_frame_rate(segment_paths: list[str]) -> None:
    """Reject a stream-copy concat whose inputs disagree on framerate.

    The MP4 muxer applies the first input's frame duration to every packet, so a
    mismatch silently stretches part of the video track. The result uploads fine
    but YouTube cannot process it, which is far worse than failing here.
    """
    rates = [(p, _probe_frame_rate(p)) for p in segment_paths]
    known = [r for _, r in rates if r > 0]
    if not known:
        return
    baseline = known[0]
    offenders = [
        (p, r) for p, r in rates if r > 0 and abs(r - baseline) / baseline > 0.005
    ]
    if offenders:
        detail = ", ".join(f"{Path(p).name}={r:.3f}fps" for p, r in offenders)
        raise ValueError(
            f"refusing to concat segments with mixed framerate "
            f"(baseline {baseline:.3f}fps): {detail}"
        )


def _probe_audio_format(path: str) -> tuple[str, int, int] | None:
    """(codec, sample_rate, channels) of a file's first audio stream, or None."""
    try:
        result = subprocess.run(
            [settings.get_ffprobe_path(), "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_name,sample_rate,channels",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, check=True,
        )
        codec, rate, channels = [l for l in result.stdout.strip().splitlines() if l]
        return codec, int(rate), int(channels)
    except (OSError, subprocess.SubprocessError, AttributeError, TypeError, ValueError):
        # An unreadable format means "unknown", never a hard failure: the guard
        # below must not be able to break a concat that ffmpeg itself accepts.
        return None


def _assert_uniform_audio_format(segment_paths: list[str]) -> None:
    """Reject a stream-copy concat whose inputs disagree on audio format.

    The MP4 muxer writes one AudioSpecificConfig for the output track, taken from
    the first input. Packets from a segment encoded at another sample rate or
    channel count are copied in verbatim, so the file muxes and probes cleanly
    but any decoder configured from that first header hits invalid syntax at the
    boundary. The result uploads fine but YouTube cannot process it, which is far
    worse than failing here.
    """
    formats = [(p, _probe_audio_format(p)) for p in segment_paths]
    known = [(p, f) for p, f in formats if f is not None]
    if not known:
        return
    baseline = known[0][1]
    offenders = [(p, f) for p, f in known if f != baseline]
    if offenders:
        detail = ", ".join(
            f"{Path(p).name}={c}/{r}Hz/{ch}ch" for p, (c, r, ch) in offenders
        )
        c, r, ch = baseline
        raise ValueError(
            f"refusing to concat segments with mixed audio format "
            f"(baseline {c}/{r}Hz/{ch}ch): {detail}"
        )


def _assert_segments_exist(segment_paths: list[str]) -> None:
    """Fail loudly when a segment listed for concat is missing.

    The concat demuxer treats an unopenable entry as a soft demux error: it
    logs 'Impossible to open ...', skips the segment and still exits 0, so a
    silently truncated video sails through as a success.
    """
    missing = [p for p in segment_paths if not Path(p).is_file()]
    if missing:
        raise FileNotFoundError(
            "refusing to concat with missing segments: " + ", ".join(missing))


def concat_segments(
    segment_paths: list[str],
    out_path: str,
    *,
    on_progress: ProgressCallback | None = None,
) -> None:
    """Concat multiple segment videos into one using ffmpeg concat demuxer."""
    if not segment_paths:
        raise ValueError("No segments to concat")

    _emit(on_progress, "concat.start", count=len(segment_paths), path=out_path)

    _assert_segments_exist(segment_paths)
    _ensure_out_dir(out_path)

    if len(segment_paths) == 1:
        Path(out_path).write_bytes(Path(segment_paths[0]).read_bytes())
        _emit(on_progress, "concat.done", count=1, path=out_path, mode="copy_single")
        return

    _assert_uniform_frame_rate(segment_paths)
    _assert_uniform_audio_format(segment_paths)

    list_file = tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False)
    try:
        for p in segment_paths:
            safe = p.replace("\\", "/").replace("'", "'\\''")
            list_file.write(f"file '{safe}'\n")
        list_file.close()

        cmd = [
            settings.get_ffmpeg_path(), "-y",
            "-f", "concat", "-safe", "0",
            "-i", list_file.name,
            "-c", "copy",
            "-movflags", "+faststart",
            out_path,
        ]
        _emit(on_progress, "concat.ffmpeg_start", count=len(segment_paths))
        t0 = time.monotonic()
        try:
            _run_encoder(cmd)
        except subprocess.CalledProcessError as exc:
            stderr_tail = (exc.stderr or "")[-500:]
            _emit(on_progress, "concat.failed", returncode=exc.returncode,
                  stderr_tail=stderr_tail)
            raise
        elapsed = time.monotonic() - t0
        out_size = Path(out_path).stat().st_size if Path(out_path).exists() else 0
        _emit(on_progress, "concat.ffmpeg_done", count=len(segment_paths),
              elapsed_seconds=round(elapsed, 2), size_bytes=out_size)
    finally:
        Path(list_file.name).unlink(missing_ok=True)

    _emit(on_progress, "concat.done", count=len(segment_paths), path=out_path)


def concat_video_segments(
    segment_paths: list[str],
    out_path: str,
    *,
    resolution: tuple[int, int] | None = None,
    fps: int | None = None,
    quality: int = 20,
) -> None:
    """Concat video-only gameplay clips, repairing legacy profiles when asked.

    With no target spec this remains a strict stream-copy concat. A target spec
    lets patch rendering recover old snapshots that contain clips reserved under
    different render profiles; only clips whose geometry or fps differs are
    transcoded before the lossless concat step.
    """
    if not segment_paths:
        raise ValueError("No video segments to concat")
    _assert_segments_exist(segment_paths)
    _ensure_out_dir(out_path)
    if (resolution is None) != (fps is None):
        raise ValueError("resolution and fps must be provided together")

    with tempfile.TemporaryDirectory(prefix="gameplay_concat_") as normalize_dir:
        concat_paths = list(segment_paths)
        if resolution is not None and fps is not None:
            normalized: list[str] = []
            for index, path in enumerate(segment_paths):
                rate = _probe_frame_rate(path)
                geometry = _probe_video_geometry(path)
                rate_matches = rate > 0 and abs(rate - fps) / fps <= 0.005
                if rate_matches and geometry == resolution:
                    normalized.append(path)
                    continue
                repaired = str(Path(normalize_dir) / f"{index:04d}.mp4")
                _normalize_video_segment(
                    path, repaired, resolution=resolution, fps=fps, quality=quality
                )
                normalized.append(repaired)
            concat_paths = normalized

        _assert_uniform_frame_rate(concat_paths)
        list_file = tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False)
        try:
            for path in concat_paths:
                safe = path.replace("\\", "/").replace("'", "'\\''")
                list_file.write(f"file '{safe}'\n")
            list_file.close()
            _run_encoder([settings.get_ffmpeg_path(), "-y", "-f", "concat", "-safe", "0",
                          "-i", list_file.name, "-c", "copy", "-movflags", "+faststart", out_path])
        finally:
            Path(list_file.name).unlink(missing_ok=True)


def _probe_duration(path: str) -> float:
    result = subprocess.run(
        [settings.get_ffprobe_path(), "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", path],
        capture_output=True, text=True, check=True,
    )
    return max(0.01, float(result.stdout.strip()))


# --- "card" backgrounds over clean artwork --------------------------------------
# The clean source artwork (no text, logo or frame) fills the frame as a still backdrop and every background
# (still or clip) sits on top of it as a slightly tilted, slightly smaller card
# with a thin border and a soft drop shadow. The tilt, width and nudge are drawn
# once per patch from a seeded RNG: every background of one video shares the
# same card, the next patch gets a different one, and a re-render of the same
# patch comes out identical.
CARD_WIDTH_RANGE = (70, 80)         # card width, % of the frame width (configurable)
CARD_ANGLE_RANGE = (1.5, 4.5)       # absolute tilt in degrees, sign is random
CARD_JITTER = 0.025                 # max centre nudge as a share of the frame
CARD_BORDER = 0.006                 # border thickness as a share of the frame width
CARD_SHADOW_OPACITY = 0.55


def card_layout(seed: str, width_range: tuple[float, float] | None = None, *,
                tilt_enabled: bool = True,
                position: tuple[float, float] | None = None) -> dict:
    """Geometry of the background card for one patch (see CARD_* above).

    width_range is (min, max) in % of the frame width; the drawn width lands
    anywhere inside it, so min == max pins the size and only the tilt varies.
    position is the card centre as (x, y) in % of the frame; None keeps the
    seeded nudge around the centre. tilt_enabled=False draws the card upright."""
    rng = random.Random(f"{seed}:card")
    low, high = sorted(width_range or CARD_WIDTH_RANGE)
    angle = rng.uniform(*CARD_ANGLE_RANGE) * rng.choice((-1, 1))
    scale = rng.uniform(low, high) / 100
    if position is not None:
        cx, cy = float(position[0]) / 100, float(position[1]) / 100
    else:
        cx = 0.5 + rng.uniform(-CARD_JITTER, CARD_JITTER)
        cy = 0.5 + rng.uniform(-CARD_JITTER, CARD_JITTER)
    return {
        "scale": scale,
        "angle": angle if tilt_enabled else 0.0,
        "cx": cx,
        "cy": cy,
    }


def _card_piece_graph(width: int, height: int, fps: int, length: float, layout: dict,
                      *, ken_burns: bool = False) -> str:
    """filter_complex for one piece: input 0 = backdrop, input 1 = background.

    Output label is [vout], already yuv420p limited range. The shadow is built
    from a single solid frame and looped, so its blur is paid once per piece
    rather than once per frame."""
    card_w = _even(width * layout["scale"])
    card_h = _even(card_w * height / width)
    border = max(2, round(width * CARD_BORDER))
    outer_w, outer_h = card_w + 2 * border, card_h + 2 * border
    tilted = abs(layout["angle"]) > 1e-9
    if tilted:
        angle = f"{layout['angle'] * 3.141592653589793 / 180:.6f}"
        rotate = f"rotate=a={angle}:c=none:ow=rotw({angle}):oh=roth({angle})"
        card_filter = f"pad={outer_w}:{outer_h}:{border}:{border}:color=white,{rotate}[card]"
        shadow_rotate = f"{rotate},"
    else:
        card_filter = f"pad={outer_w}:{outer_h}:{border}:{border}:color=white[card]"
        shadow_rotate = ""
    blur = max(6, round(width * 0.008))
    pad = blur * 3
    shadow_dx, shadow_dy = round(width * 0.006), round(height * 0.012)
    x = f"{round(width * layout['cx'])}-w/2"
    y = f"{round(height * layout['cy'])}-h/2"
    content = (f"scale={card_w}:{card_h}:force_original_aspect_ratio=increase,"
               f"crop={card_w}:{card_h},setsar=1")
    if ken_burns:
        content += (f",zoompan=z='min(zoom+0.0005,1.15)':d={max(1, int(length * fps))}"
                    f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={card_w}x{card_h}:fps={fps}")
    return ";".join([
        f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1,fps={fps},format=rgba[base]",
        f"[1:v]{content},fps={fps},format=rgba,{card_filter}",
        f"color=c=black:s={outer_w}x{outer_h}:r={fps},format=rgba,"
        f"colorchannelmixer=aa={CARD_SHADOW_OPACITY},{shadow_rotate}"
        f"pad=iw+{2 * pad}:ih+{2 * pad}:{pad}:{pad}:color=black@0,gblur=sigma={blur},"
        "trim=end_frame=1,loop=loop=-1:size=1[shadow]",
        f"[base][shadow]overlay=x='{x}+{shadow_dx}':y='{y}+{shadow_dy}':shortest=0[based]",
        f"[based][card]overlay=x='{x}':y='{y}':shortest=1,format=yuv420p"
        f"{_LIMITED_RANGE_SUFFIX}[vout]",
    ])


def generate_background_sequence(
    backgrounds: list[str], audio_path: str, out_path: str, *,
    resolution: tuple[int, int], fps: int, image_duration: float,
    fit_mode: str = "contain",
    mode: str = "sequential", seed: str = "", music_path: str | None = None,
    music_volume: float = 0.20, music_mix: dict | None = None,
    codec: str = "libx264", quality: int = 20,
    audio_bitrate: str = "320k", on_progress: ProgressCallback | None = None,
    start_index: int = 0,
    crossfade: bool = False, crossfade_seconds: float = 1,
    ken_burns: bool = False, progress_bar: bool = False,
    waveform_config: dict | None = None,
    branding_overlay_path: str | None = None,
    base_image: str | None = None,
    card_width_range: tuple[float, float] | None = None,
    card_tilt_enabled: bool = True,
    card_position: tuple[float, float] | None = None,
) -> None:
    """Render rotating silent backgrounds, then mux narration/music once.

    base_image: when given (the clean source artwork), it becomes the still backdrop
    of every piece and each background is laid over it as a card - see
    _card_piece_graph. The card geometry comes from card_layout(seed), so it
    stays fixed for the whole video. card_width_range is its (min, max) width in
    % of the frame; card_tilt_enabled=False keeps the card upright and
    card_position=(x, y) places its centre in % of the frame. fit_mode is then
    unused: the card always crops to fill."""
    _ensure_out_dir(out_path)
    duration = _probe_duration(audio_path)
    # Built before the (expensive) background pieces so a broken music input
    # fails fast; deleted again once the final mux has consumed it.
    music_path, loop_music = _prepare_music_bed(audio_path, music_path, out_path, music_mix)
    valid = [p for p in backgrounds if Path(p).is_file()]
    if base_image and not Path(base_image).is_file():
        logger.warning("card backdrop missing, rendering full-frame backgrounds: %s", base_image)
        base_image = None
    layout = (card_layout(seed, card_width_range, tilt_enabled=card_tilt_enabled,
                          position=card_position)
              if base_image else None)
    plan = plan_background_segments(
        valid, duration, image_duration, mode, seed=seed, start_index=start_index,
        clip_duration=_video_background_duration_probe())
    if not plan:
        raise ValueError("No valid backgrounds for sequence")
    width, height = resolution
    video_codec = "h264_nvenc" if codec == "h264_nvenc" else "libx264"
    fade = 0.0
    if crossfade and len(plan) > 1:
        fade = min(float(crossfade_seconds), min(length for _, length in plan) / 2)
        # plan_background_segments lays the pieces end to end to cover the
        # narration, but every xfade overlaps its two pieces, so the crossfaded
        # visual comes out (n-1)*fade shorter than the audio and the final mux's
        # -shortest clips that much off the tail of the narration. Lengthen each
        # piece after the first to pay for the overlap it is about to lose.
        plan = [(background, length + fade if index else length)
                for index, (background, length) in enumerate(plan)]
    with tempfile.TemporaryDirectory(prefix="video_backgrounds_") as temp:
        pieces = []
        for index, (background, length) in enumerate(plan):
            piece = str(Path(temp) / f"piece_{index:04d}.mp4")
            if base_image:
                graph = _card_piece_graph(
                    width, height, fps, length, layout,
                    ken_burns=ken_burns and not is_video_background(background))
                if progress_bar:
                    graph = graph.removesuffix("[vout]") + (
                        f",drawbox=x=0:y=ih-8:w='iw*t/{max(length, 0.01)}':h=8:color=white@0.85:t=fill[vout]")
                loop = ["-stream_loop", "-1"] if is_video_background(background) else ["-loop", "1"]
                cmd = [
                    settings.get_ffmpeg_path(), "-y", "-loop", "1", "-i", base_image,
                    *loop, "-i", background,
                    "-filter_complex", graph, "-map", "[vout]",
                    "-t", str(length), "-an", "-c:v", video_codec,
                    "-pix_fmt", "yuv420p", "-r", str(fps),
                    ("-cq" if video_codec == "h264_nvenc" else "-crf"), str(quality),
                    piece,
                ]
                _run_encoder(cmd)
                pieces.append(piece)
                continue
            if is_video_background(background):
                inputs = [settings.get_ffmpeg_path(), "-y", "-stream_loop", "-1", "-i", background]
            else:
                inputs = [settings.get_ffmpeg_path(), "-y", "-loop", "1", "-i", background]
            filters = _build_fit_filter(width, height, fit_mode)
            if ken_burns and not is_video_background(background):
                filters += f",zoompan=z='min(zoom+0.0005,1.15)':d={max(1, int(length * fps))}:s={width}x{height}:fps={fps}"
            if progress_bar:
                filters += f",drawbox=x=0:y=ih-8:w='iw*t/{max(length, 0.01)}':h=8:color=white@0.85:t=fill"
            filters += _LIMITED_RANGE_SUFFIX
            cmd = inputs + [
                "-t", str(length), "-vf", filters,
                "-an", "-c:v", video_codec,
                "-pix_fmt", "yuv420p", "-r", str(fps),
                ("-cq" if video_codec == "h264_nvenc" else "-crf"), str(quality),
                piece,
            ]
            _run_encoder(cmd)
            pieces.append(piece)
        visual = str(Path(temp) / "visual.mp4")
        if crossfade and len(pieces) > 1:
            graph = []
            for i in range(len(pieces)):
                graph.append(f"[{i}:v]settb=AVTB[v{i}]")
            current = "[v0]"
            elapsed = plan[0][1]
            for i in range(1, len(pieces)):
                out = f"[x{i}]"
                graph.append(f"{current}[v{i}]xfade=transition=fade:duration={fade}:offset={max(0, elapsed - fade)}{out}")
                current = out
                elapsed += plan[i][1] - fade
            # Inline filter_complex preferred: bundled ffmpeg n9.x lacks
            # -filter_complex_script. Fall back to script file only when graph
            # exceeds Windows' 32767 char limit (~16000 safe for graph alone).
            graph_text = ";".join(graph)
            if len(graph_text) < 16000:
                cmd = [settings.get_ffmpeg_path(), "-y"]
                for piece in pieces:
                    cmd += ["-i", piece]
                cmd += ["-filter_complex", graph_text, "-map", current, "-an", "-c:v", video_codec,
                        "-pix_fmt", "yuv420p", "-r", str(fps),
                        ("-cq" if video_codec == "h264_nvenc" else "-crf"), str(quality),
                        visual]
                _run_encoder(cmd)
            else:
                script = Path(temp) / "xfade.txt"
                script.write_text(graph_text, encoding="utf-8")
                cmd = [settings.get_ffmpeg_path(), "-y"]
                for piece in pieces:
                    cmd += ["-i", Path(piece).name]
                cmd += ["-filter_complex_script", script.name, "-map", current, "-an", "-c:v", video_codec,
                        "-pix_fmt", "yuv420p", "-r", str(fps),
                        ("-cq" if video_codec == "h264_nvenc" else "-crf"), str(quality),
                        Path(visual).name]
                try:
                    _run_encoder(cmd, cwd=temp)
                except subprocess.CalledProcessError as exc:
                    if "filter_complex_script" in (exc.stderr or ""):
                        # Fallback to inline if build lacks the option.
                        cmd2 = [settings.get_ffmpeg_path(), "-y"]
                        for piece in pieces:
                            cmd2 += ["-i", piece]
                        cmd2 += ["-filter_complex", graph_text, "-map", current, "-an", "-c:v", video_codec,
                                "-pix_fmt", "yuv420p", "-r", str(fps),
                                ("-cq" if video_codec == "h264_nvenc" else "-crf"), str(quality),
                                visual]
                        _run_encoder(cmd2)
                    else:
                        raise
        else:
            concat_segments(pieces, visual)
        inputs = [settings.get_ffmpeg_path(), "-y", "-i", visual, "-i", audio_path]
        chains = []
        audio_map = "1:a"
        video_map = "0:v:0"
        waveform = waveform_config if waveform_config and waveform_config.get("waveform_enabled") else None
        if waveform:
            waveform_chains, video_map, audio_map = _waveform_chains(
                waveform, width, height, 1, "[0:v]", fps)
            chains.extend(waveform_chains)
        subtitle_filter = _build_subtitle_filter(Path(audio_path).with_suffix(".ass"), waveform_config or {})
        if subtitle_filter:
            # video_map may still be the raw stream selector "0:v:0" here (no
            # waveform ran) rather than a filtergraph label - filter_complex
            # needs a bracketed input, so wrap it the first time any video
            # filter becomes necessary.
            video_in = video_map if video_map.startswith("[") else f"[{video_map}]"
            chains.append(f"{video_in}{subtitle_filter}[vsub]")
            video_map = "[vsub]"
        next_input = 2  # 0 = visual, 1 = narration
        if branding_overlay_path:
            branding_in = video_map if video_map.startswith("[") else f"[{video_map}]"
            branding_inputs, branding_chains, video_map = _branding_chains(
                branding_in, branding_overlay_path, next_input)
            inputs.extend(branding_inputs)
            chains.extend(branding_chains)
            next_input += branding_inputs.count("-i")
        if music_path:
            inputs += (["-stream_loop", "-1"] if loop_music else []) + ["-i", music_path]
            narration_in = audio_map if audio_map.startswith("[") else f"[{audio_map}]"
            chains.extend([f"[{next_input}:a]volume={music_volume}[music]", f"{narration_in}[music]amix=inputs=2:duration=first:normalize=0[aout]"])
            audio_map = "[aout]"
        audio_in = audio_map if audio_map.startswith("[") else f"[{audio_map}]"
        chains.append(f"{audio_in}{AUDIO_LOUDNESS_FILTER}[anorm]")
        audio_map = "[anorm]"
        cmd = inputs
        if chains:
            cmd += ["-filter_complex", ";".join(chains)]
        # A subtitle burn (like the waveform overlay) rewrites pixels, so it
        # forces a re-encode; the fast stream-copy path is only valid when
        # neither is active and the concatenated 'visual' can pass through
        # untouched.
        reencode_video = bool(waveform or subtitle_filter or branding_overlay_path)
        cmd += ["-map", video_map, "-map", audio_map, "-c:v", video_codec if reencode_video else "copy"]
        if reencode_video:
            cmd += ["-pix_fmt", "yuv420p", "-r", str(fps),
                    ("-cq" if video_codec == "h264_nvenc" else "-crf"), str(quality)]
        cmd += ["-c:a", "aac", "-b:a", audio_bitrate, "-aac_coder", "twoloop",
                "-ar", str(AUDIO_SAMPLE_RATE), "-ac", str(AUDIO_CHANNELS),
                "-movflags", "+faststart", "-shortest", out_path]
        try:
            _run_encoder(cmd)
        finally:
            if not loop_music and music_path:
                Path(music_path).unlink(missing_ok=True)


def resolve_patch_image(patch: Patch, book: Book | None, default_image: str) -> str | None:
    """Resolve the image for a patch: patch.image_path -> book.background_image_path -> default."""
    if patch.image_path and Path(patch.image_path).exists():
        return patch.image_path
    if book and book.background_image_path and Path(book.background_image_path).exists():
        return book.background_image_path
    if Path(default_image).exists():
        return default_image
    return None


def resolve_configured_patch_image(patch, config: dict | None, fallback: str) -> str | None:
    """Choose one valid shared background for a patch, honoring patch override."""
    if getattr(patch, "image_path", None) and Path(patch.image_path).exists():
        return patch.image_path
    config = config or {}
    candidates = [p for p in media_library.expand_backgrounds(config) if Path(p).exists()]
    if candidates:
        if config.get("background_mode") == "random":
            rng = random.Random(f"{fallback}:{getattr(patch, 'id', 0)}")
            return rng.choice(candidates)
        return candidates[getattr(patch, "patch_index", 0) % len(candidates)]
    return fallback if fallback and Path(fallback).exists() else None


class UnusableBackground(Exception):
    """A video background ffprobe cannot decode - a truncated or corrupt file
    (e.g. a download that only carries an ftyp header, with no moov atom).
    Handing it to ffmpeg aborts the whole piece with AVERROR_INVALIDDATA, so
    the planner drops it instead of failing the render."""


def _video_background_duration_probe() -> Callable[[str], float | None]:
    """Lookup for the real length of a video background, so a clip plays
    through instead of being cut at the still-image duration.

    Probes lazily and caches: a folder may hold thousands of clips while one
    render only reaches the first few. None means a still image (use the
    still-image duration); an unreadable *video* raises UnusableBackground so
    the caller can leave it out rather than feed ffmpeg a file it will reject."""
    cache: dict[str, float | None] = {}

    def lookup(path: str) -> float | None:
        if not is_video_background(path):
            return None
        if path not in cache:
            try:
                cache[path] = _probe_duration(path)
            except (OSError, ValueError, subprocess.SubprocessError):
                logger.warning("skipping unreadable background video: %s", path)
                cache[path] = None
        duration = cache[path]
        if duration is None:
            raise UnusableBackground(path)
        return duration

    return lookup


def plan_background_segments(backgrounds: list[str], duration: float, image_duration: float, mode: str = "sequential", *, seed: str = "", start_index: int = 0, clip_duration: Callable[[str], float | None] | None = None) -> list[tuple[str, float]]:
    """Return timed background segments whose total duration equals duration.

    A background clip_duration returns a length for (a video) lasts that long;
    every other one lasts image_duration. A background whose clip_duration
    raises UnusableBackground (a corrupt video) is skipped, so one bad clip
    cannot fail a render that could cover the audio with the others."""
    if duration <= 0 or image_duration <= 0 or not backgrounds:
        return []
    ordered = list(backgrounds)
    if mode == "random":
        random.Random(seed).shuffle(ordered)
    result = []
    remaining = float(duration)
    index = start_index
    skipped = 0
    # Stop after a full cycle with no usable background: every remaining clip
    # is unreadable, so there is nothing to plan.
    while remaining > 0 and skipped < len(ordered):
        background = ordered[index % len(ordered)]
        try:
            own = clip_duration(background) if clip_duration else None
        except UnusableBackground:
            skipped += 1
            index += 1
            continue
        skipped = 0
        length = min(float(own or image_duration), remaining)
        result.append((background, length))
        remaining -= length
        index += 1
    return result


def generate_full_video(
    patches: list[Patch],
    book: Book,
    out_path: str,
    *,
    default_image: str,
    use_nvenc: bool = False,
    music_path: str | None = None,
    music_volume: float = 0.20,
    music_mix: dict | None = None,
    codec: str = "libx264",
    quality: int = 20,
    audio_bitrate: str = "320k",
    video_config: dict | None = None,
    intro_audio: str | None = None,
    outro_audio: str | None = None,
    font_path: str | None = None,
    on_progress: ProgressCallback | None = None,
    branding_overlay_path: str | None = None,
) -> None:
    """Generate a full video by creating segments per patch and concatenating.

    music_path: optional background music file looped at music_volume ratio.
    music_mix: optional chapter-end music config, applied per segment (see music_bed).
    font_path: passed to image_overlay.ensure_patch_overlay() for text rendering.

    on_progress: optional callback(event, fields) for progress logging.
    Events: video.start, video.segment_skipped, video.segments_done, video.done, video.failed.
    """
    from app import image_overlay

    w, h = (book.video_resolution or "1920x1080").split("x")
    resolution = (int(w), int(h))
    fps = book.video_fps or 30
    default_anim = book.default_image_animation or "none"
    fit_mode = (video_config or {}).get("fit_mode") or "auto"

    eligible = [p for p in patches if p.audio_path]
    _emit(on_progress, "video.start", path=out_path, total_patches=len(patches),
          eligible_patches=len(eligible), resolution=f"{w}x{h}", fps=fps,
          codec="h264_nvenc" if use_nvenc else "libx264")

    segment_paths: list[str] = []
    tmp_dir = Path(out_path).parent / "_segments"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    try:
        for i, patch in enumerate(patches):
            if not patch.audio_path:
                _emit(on_progress, "video.segment_skipped",
                      patch_index=patch.patch_index, reason="no_audio")
                continue

            seg_path = str(tmp_dir / f"seg_{i:04d}.mp4")

            def _seg_progress(event: str, fields: dict, _p=patch) -> None:
                _emit(on_progress, event, patch_index=_p.patch_index,
                          patch_id=_p.id, **{k: v for k, v in fields.items() if k != "path"})

            shared = media_library.expand_backgrounds(video_config)
            card: dict = {}
            if (video_config or {}).get("background_card_enabled"):
                backdrop = image_overlay.card_backdrop(book, patch, video_config)
                if backdrop:
                    card_x, card_y = video_config.get("background_card_x"), video_config.get("background_card_y")
                    card = {
                        "base_image": backdrop,
                        "card_width_range": (
                            float(video_config.get("background_card_width_min") or CARD_WIDTH_RANGE[0]),
                            float(video_config.get("background_card_width_max") or CARD_WIDTH_RANGE[1])),
                        "card_tilt_enabled": bool(video_config.get("background_card_tilt_enabled", True)),
                        "card_position": (
                            (float(card_x), float(card_y)) if card_x is not None and card_y is not None else None),
                    }
            raw_for_greeting = resolve_configured_patch_image(patch, video_config, resolve_patch_image(patch, book, default_image) or default_image)
            greeting_paths = []
            if raw_for_greeting and intro_audio:
                intro_path = str(tmp_dir / f"intro_{i:04d}.mp4")
                generate_segment(raw_for_greeting, intro_audio, intro_path, image_type="none", resolution=resolution, fps=fps, fit_mode=fit_mode, codec=codec, quality=quality, audio_bitrate=audio_bitrate, branding_overlay_path=branding_overlay_path)
                greeting_paths.append(intro_path)
            if len(shared) > 1 and not (getattr(patch, "image_path", None) and Path(patch.image_path).exists()):
                generate_background_sequence(
                    shared, patch.audio_path, seg_path, resolution=resolution, fps=fps,
                    fit_mode=fit_mode,
                    image_duration=float((video_config or {}).get("image_duration_seconds", 15)),
                    mode=(video_config or {}).get("background_mode", "sequential"),
                    seed=f"{getattr(book, 'id', '')}-{patch.id}", music_path=music_path,
                    music_volume=music_volume, music_mix=music_mix, codec=codec, quality=quality,
                    audio_bitrate=audio_bitrate, on_progress=_seg_progress,
                    start_index=patch.patch_index,
                    crossfade=bool((video_config or {}).get("crossfade_enabled")),
                    crossfade_seconds=float((video_config or {}).get("crossfade_seconds", 1)),
                    ken_burns=bool((video_config or {}).get("ken_burns_enabled")),
                    progress_bar=bool((video_config or {}).get("progress_bar_enabled")),
                    waveform_config=video_config,
                    branding_overlay_path=branding_overlay_path, **card,
                )
                if raw_for_greeting and outro_audio:
                    outro_path = str(tmp_dir / f"outro_{i:04d}.mp4")
                    generate_segment(raw_for_greeting, outro_audio, outro_path, image_type="none", resolution=resolution, fps=fps, fit_mode=fit_mode, codec=codec, quality=quality, audio_bitrate=audio_bitrate, branding_overlay_path=branding_overlay_path)
                    greeting_paths.append(outro_path)
                segment_paths.extend(greeting_paths[:1])
                segment_paths.append(seg_path)
                if len(greeting_paths) > 1:
                    segment_paths.append(greeting_paths[-1])
                continue

            raw_bg = resolve_configured_patch_image(patch, video_config, resolve_patch_image(patch, book, default_image) or default_image)
            if not raw_bg:
                _emit(on_progress, "video.segment_skipped",
                      patch_index=patch.patch_index, reason="no_image")
                continue

            if is_video_background(raw_bg) and card:
                # A lone video background still becomes a card over the clean artwork.
                generate_background_sequence(
                    [raw_bg], patch.audio_path, seg_path, resolution=resolution, fps=fps,
                    image_duration=float((video_config or {}).get("image_duration_seconds", 15)),
                    seed=f"{getattr(book, 'id', '')}-{patch.id}", music_path=music_path,
                    music_volume=music_volume, music_mix=music_mix, codec=codec, quality=quality,
                    audio_bitrate=audio_bitrate, on_progress=_seg_progress,
                    start_index=patch.patch_index,
                    progress_bar=bool((video_config or {}).get("progress_bar_enabled")),
                    waveform_config=video_config,
                    branding_overlay_path=branding_overlay_path, **card,
                )
                segment_paths.extend(greeting_paths[:1])
                segment_paths.append(seg_path)
                if raw_for_greeting and outro_audio:
                    outro_path = str(tmp_dir / f"outro_{i:04d}.mp4")
                    generate_segment(raw_for_greeting, outro_audio, outro_path, image_type="none", resolution=resolution, fps=fps, fit_mode=fit_mode, codec=codec, quality=quality, audio_bitrate=audio_bitrate, branding_overlay_path=branding_overlay_path)
                    segment_paths.append(outro_path)
                _emit(on_progress, "video.segment_done",
                      patch_index=patch.patch_index, patch_id=patch.id,
                      segment_index=len(segment_paths),
                      progress=f"{len(segment_paths)}/{len(eligible)}")
                continue

            if is_video_background(raw_bg):
                image = raw_bg
                anim = "none"
            else:
                overlay = image_overlay.ensure_patch_overlay(
                    book, patch, font_path, background_path=raw_bg,
                    extra_overlays=image_overlay.narrator_credit_overlays(book, video_config, patch),
                )
                image = overlay or raw_bg
                anim = patch.image_type if patch.image_type and patch.image_type != "static" else (book.default_image_animation or "none")

            generate_segment(
                image, patch.audio_path, seg_path,
                image_type=anim,
                resolution=resolution,
                fps=fps,
                fit_mode=fit_mode,
                use_nvenc=use_nvenc,
                music_path=music_path,
                music_volume=music_volume,
                music_mix=music_mix,
                codec=codec,
                quality=quality,
                audio_bitrate=audio_bitrate,
                waveform_config=video_config,
                on_progress=_seg_progress,
                branding_overlay_path=branding_overlay_path,
            )
            segment_paths.extend(greeting_paths[:1])
            segment_paths.append(seg_path)
            if raw_for_greeting and outro_audio:
                outro_path = str(tmp_dir / f"outro_{i:04d}.mp4")
                generate_segment(raw_for_greeting, outro_audio, outro_path, image_type="none", resolution=resolution, fps=fps, fit_mode=fit_mode, codec=codec, quality=quality, audio_bitrate=audio_bitrate, branding_overlay_path=branding_overlay_path)
                segment_paths.append(outro_path)
            _emit(on_progress, "video.segment_done",
                  patch_index=patch.patch_index, patch_id=patch.id,
                  segment_index=len(segment_paths),
                  progress=f"{len(segment_paths)}/{len(eligible)}")

        if not segment_paths:
            _emit(on_progress, "video.failed", reason="no_segments")
            raise ValueError("No segments were generated")

        _emit(on_progress, "video.segments_done", count=len(segment_paths))
        concat_segments(segment_paths, out_path, on_progress=on_progress)

        out_size = Path(out_path).stat().st_size if Path(out_path).exists() else 0
        _emit(on_progress, "video.done", path=out_path, size_bytes=out_size)
    except Exception as exc:
        _emit(on_progress, "video.failed", error=str(exc))
        raise
    finally:
        for p in segment_paths:
            Path(p).unlink(missing_ok=True)
        if tmp_dir.exists():
            try:
                tmp_dir.rmdir()
            except OSError:
                pass


def generate_standalone_video(
    audio_path: str,
    image_path: str,
    out_path: str,
    *,
    resolution: str = "1920x1080",
    fps: int = 30,
    fit_mode: str = "auto",
    codec: str = "libx264",
    audio_bitrate: str = "320k",
    image_type: str = "none",
    crf: int = 20,
    music_path: str | None = None,
    music_volume: float = 0.20,
    music_mix: dict | None = None,
    intro_audio: str | None = None,
    outro_audio: str | None = None,
    on_progress: ProgressCallback | None = None,
    branding_overlay_path: str | None = None,
) -> None:
    """Generate a standalone video from a single audio + image (Video Creator page)."""
    w, h = resolution.split("x")
    res = (int(w), int(h))
    use_nvenc = codec == "h264_nvenc"
    if not intro_audio and not outro_audio:
        generate_segment(
            image_path, audio_path, out_path, image_type=image_type, resolution=res,
            fps=fps, fit_mode=fit_mode, audio_bitrate=audio_bitrate, crf=crf, use_nvenc=use_nvenc,
            music_path=music_path, music_volume=music_volume, music_mix=music_mix,
            on_progress=on_progress,
            branding_overlay_path=branding_overlay_path,
        )
        return

    with tempfile.TemporaryDirectory(prefix="video_greeting_") as tmp:
        segments: list[str] = []
        if intro_audio:
            intro_path = str(Path(tmp) / "intro.mp4")
            generate_segment(image_path, intro_audio, intro_path, resolution=res, fps=fps,
                             fit_mode=fit_mode, audio_bitrate=audio_bitrate, crf=crf,
                             use_nvenc=use_nvenc,
                             branding_overlay_path=branding_overlay_path)
            segments.append(intro_path)
        main_path = str(Path(tmp) / "main.mp4")
        generate_segment(
            image_path, audio_path, main_path, image_type=image_type, resolution=res,
            fps=fps, fit_mode=fit_mode, audio_bitrate=audio_bitrate, crf=crf, use_nvenc=use_nvenc,
            music_path=music_path, music_volume=music_volume, music_mix=music_mix,
            on_progress=on_progress,
            branding_overlay_path=branding_overlay_path,
        )
        segments.append(main_path)
        if outro_audio:
            outro_path = str(Path(tmp) / "outro.mp4")
            generate_segment(image_path, outro_audio, outro_path, resolution=res, fps=fps,
                             fit_mode=fit_mode, audio_bitrate=audio_bitrate, crf=crf,
                             use_nvenc=use_nvenc,
                             branding_overlay_path=branding_overlay_path)
            segments.append(outro_path)
        concat_segments(segments, out_path, on_progress=on_progress)
