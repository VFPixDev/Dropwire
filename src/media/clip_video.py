"""Prepare short MP4s for streaming in Telegram articles."""

import asyncio
import contextlib
import logging
import math
import re
from array import array
from pathlib import Path

from src.config import config
from src.media.compress import VideoMetadata, probe_video

logger = logging.getLogger(__name__)


async def _ffmpeg(*args: str) -> tuple[bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-nostats",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await proc.communicate()
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.communicate()
    if proc.returncode:
        raise ValueError("FFmpeg could not process clip")
    return out, err


def _input(path: Path) -> list[str]:
    return ["-protocol_whitelist", "file", "-format_whitelist", "mov,mp3", "-threads", "2", "-i", str(path)]


async def _sample(path: Path) -> tuple[array, float]:
    # Measure levels at source resolution. Mono 1 kHz PCM is only for comparing timing.
    pcm, stats = await _ffmpeg(
        *_input(path),
        "-vn",
        "-t",
        "181",
        "-af",
        "volumedetect,highpass=f=120",
        "-ar",
        "1000",
        "-ac",
        "1",
        "-f",
        "s16le",
        "pipe:1",
    )
    samples = array("h", pcm)
    levels = dict(re.findall(rb"(mean|max)_volume: (-?[\d.]+) dB", stats))
    gain = 0.0
    if b"mean" in levels and b"max" in levels:
        gain = max(0.0, min(5.0, -18 - float(levels[b"mean"]), -2 - float(levels[b"max"])))
    return samples, gain


def _correlation(left: array, right: array) -> float:
    energy = math.sumprod(left, left) * math.sumprod(right, right)
    return math.sumprod(left, right) / math.sqrt(energy) if energy else 0.0


def _matching_delay(original: array, candidate: array) -> int | None:
    # TikTok may offer a backing track without the creator's speech. Check the
    # whole recording, including the end, before replacing the embedded mix.
    if not 1000 <= len(original) <= 180_000 or abs(len(original) - len(candidate)) > 250:
        return None
    windows = range(250, len(original) - 749, 500)
    start = max(windows, key=lambda i: math.sumprod(original[i : i + 500], original[i : i + 500]))
    reference = original[start : start + 500]
    delay = max(range(-150, 151), key=lambda d: _correlation(reference, candidate[start + d : start + d + 500]))
    if abs(len(candidate) - delay - len(original)) > 100:
        return None
    matched = 0
    for i in range(max(0, -delay), min(len(original), len(candidate) - delay) - 249, 250):
        left, right = original[i : i + 250], candidate[i + delay : i + delay + 250]
        if max(map(abs, left)) < 100 and max(map(abs, right)) < 100:
            continue
        if _correlation(left, right) < 0.80:
            return None
        matched += 1
    return delay if matched >= 3 else None


async def _tiktok_audio(source: Path, meta: VideoMetadata) -> tuple[list[str], list[str]]:
    original, gain = await _sample(source)
    extra = []
    stream = "0:a:0"
    filters = []
    music = source.with_suffix(".mp3")
    # A small bitrate difference rarely justifies another lossy encode.
    duration = len(original) / 1000
    music_bitrate = music.stat().st_size * 8 / duration if duration and music.is_file() else 0
    if meta.audio_bitrate and music_bitrate > meta.audio_bitrate * 1.25:
        try:
            candidate, music_gain = await _sample(music)
            delay = await asyncio.to_thread(_matching_delay, original, candidate)
        except ValueError:
            delay = None
        if delay is not None:
            logger.info("TikTok audio matched, offset=%d ms", delay)
            extra = _input(music)
            stream = "1:a:0"
            gain = music_gain
            if delay > 0:
                filters.extend([f"atrim=start={delay / 1000}", "asetpts=PTS-STARTPTS"])
            elif delay < 0:
                filters.append(f"adelay={-delay}:all=1")
    if gain:
        filters.append(f"volume={gain:.2f}dB")
    if not filters and not extra and meta.audio_codec == "aac":
        return [], ["-map", stream, "-c:a", "copy"]
    audio = ["-map", stream, "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"]
    if filters:
        audio += ["-af", ",".join(filters)]
    return extra, audio


async def prepare_clip(source: Path, limit: int, max_seconds: int, *, tiktok: bool) -> bytes | None:
    meta = await asyncio.to_thread(probe_video, str(source))
    if not meta or not meta.duration or meta.duration > max_seconds:
        return None
    extra = []
    audio = ["-an"]
    if meta.audio_codec:
        if tiktok and meta.duration <= 180:
            extra, audio = await _tiktok_audio(source, meta)
        elif meta.audio_codec == "aac":
            audio = ["-map", "0:a:0", "-c:a", "copy"]
        else:
            audio = ["-map", "0:a:0", "-c:a", "aac", "-b:a", "160k"]
    video = ["-c:v", "copy"]
    size = source.stat().st_size
    if "aac" in audio:
        size += meta.duration * max(0, 160_000 - (meta.audio_bitrate or 0)) // 8
    if size > limit and not config.COMPRESS_MEDIA:
        if source.stat().st_size > limit or meta.audio_codec != "aac":
            return None
        # An optional audio upgrade should never force a larger upload.
        size = source.stat().st_size
        extra, audio = [], ["-map", "0:a:0", "-c:a", "copy"]
    if size > limit or meta.video_codec != "h264" or meta.pixel_format != "yuv420p":
        bitrate = int(limit * 0.92 * 8 / (meta.duration + 1)) - 160_000
        if bitrate < 100_000:
            return None
        video = [
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-b:v",
            str(min(bitrate, 4_000_000)),
        ]
    output = source.with_name("telegram.mp4")
    await _ffmpeg(
        "-v",
        "error",
        *_input(source),
        *extra,
        "-map",
        "0:v:0",
        *video,
        *audio,
        "-map_metadata",
        "-1",
        "-movflags",
        "+faststart",
        "-fs",
        str(limit + 1),
        str(output),
    )
    if not 0 < output.stat().st_size <= limit:
        return None
    result = await asyncio.to_thread(probe_video, str(output))
    if not result or result.video_codec != "h264" or (meta.audio_codec and result.audio_codec != "aac"):
        return None
    if not result.duration or abs(result.duration - meta.duration) > 1:
        return None
    return await asyncio.to_thread(output.read_bytes)
