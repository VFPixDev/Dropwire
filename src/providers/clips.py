"""Public TikTok and Instagram Reels, without account cookies or persistent files."""

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin

import httpx
from aiogram.types import BufferedInputFile
from bs4 import BeautifulSoup

from src.config import config
from src.media.clip_video import prepare_clip
from src.models.media_card import Button, CardStats, MediaCard
from src.providers.media_urls import trusted_media_url
from src.providers.short_urls import ClipLink, parse_clip
from src.providers.youtube import format_seconds
from src.providers.youtube_urls import extract_video_id
from src.rendering.hashtags import build_hashtags
from src.services.providers import PROVIDERS

logger = logging.getLogger(__name__)
_slots = asyncio.Semaphore(2)
_FIELDS = "title,description,channel,uploader,thumbnail,duration,upload_date,view_count"


async def _resolve(clip: ClipLink) -> ClipLink:
    if not clip.short:
        return clip
    async with httpx.AsyncClient(follow_redirects=False, timeout=4) as client:
        for _ in range(3):
            async with client.stream("GET", clip.url) as response:
                target = response.headers.get("location") if response.is_redirect else None
            dest = parse_clip(urljoin(clip.url, target)) if target else None
            if dest is None or dest.source != clip.source or dest.url == clip.url:
                break
            if not dest.short:
                return dest
            clip = dest
    raise ValueError("Не удалось раскрыть короткую ссылку. Пришлите полную ссылку на ролик.")


_TIKTOK = "b[ext=mp4][protocol=https][vcodec^=h264]/b[ext=mp4][protocol=https],ba[ext=mp3][protocol=https]"
_ADAPTIVE = (
    "bv[ext=mp4][vcodec^=avc][protocol=https]+ba[ext=m4a][protocol=https]"
    "/b[ext=mp4][protocol=https]/bv[ext=mp4][protocol=https]+ba[protocol=https]"
)


def clip_source(url: str) -> str | None:
    clip = parse_clip(url)
    if clip and not clip.short and clip.url == url:
        return clip.source
    video_id = extract_video_id(url)
    if video_id and url == f"https://www.youtube.com/shorts/{video_id}":
        return "youtube"
    return None


@contextlib.asynccontextmanager
async def _extractor(url: str, *args: str):
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "yt_dlp",
        "--ignore-config",
        "--no-plugin-dirs",
        "--use-extractors",
        "TikTok,Instagram,Youtube",
        "--quiet",
        "--no-warnings",
        "--no-playlist",
        "--no-cache-dir",
        "--socket-timeout",
        "5",
        "--retries",
        "1",
        "--extractor-retries",
        "0",
        *args,
        "--",
        url,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=os.name == "posix",
        limit=config.PROVIDER_RESPONSE_MAX_KB * 1024,
    )
    try:
        yield proc
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                # yt-dlp may be running a Deno challenge or merging tracks in FFmpeg.
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
        await proc.communicate()


async def _extract(url: str) -> dict:
    limit = config.PROVIDER_RESPONSE_MAX_KB * 1024
    async with _extractor(url, "--simulate", "--format", "bv*", "--print", f"%(.{{{_FIELDS}}})j") as proc:
        line = await proc.stdout.readline()
        if line and len(line) <= limit:
            data = json.loads(line)
            if isinstance(data, dict):
                return data
        raise ValueError("Ролик недоступен. Проверьте ссылку и доступ без авторизации.")


async def clip_upload(url: str) -> BufferedInputFile | None:
    source = clip_source(url)
    if not source:
        return None
    limit = min(config.MAX_MEDIA_MB, 50) * 1024 * 1024
    seconds = config.MAX_VIDEO_DURATION_MINUTES * 60
    if source == "youtube":
        seconds = min(seconds, 181)
    # Allow room for two concurrent downloads, temporary split tracks and the
    # merged file on the 256 MiB tmpfs. yt-dlp checks each stream separately.
    stream_limit = min(limit * 2 if config.COMPRESS_MEDIA else limit, 28 * 1024 * 1024)
    formats = _TIKTOK if source == "tiktok" else _ADAPTIVE
    if source == "instagram":
        # Reels can be intentionally silent. Shorts should never silently lose an audio stream.
        formats += "/bv[ext=mp4][protocol=https]"
    formats = formats.replace("[protocol=https]", f"[protocol=https][filesize<=?{stream_limit}]")
    try:
        async with asyncio.timeout(90), _slots:
            with TemporaryDirectory(prefix="dropwire_clip_") as folder:
                path = Path(folder) / "source.mp4"
                args = (
                    "--format",
                    formats,
                    "--format-sort",
                    "res:720",
                    "--merge-output-format",
                    "mp4",
                    "--max-filesize",
                    str(stream_limit),
                    "--match-filter",
                    f"!is_live & duration <=? {seconds}",
                    "--playlist-items",
                    "1",
                    "--output",
                    str(path.with_suffix(".%(ext)s")),
                )
                async with _extractor(url, *args) as proc:
                    code = await proc.wait()
                # A missing optional TikTok soundtrack must not discard the completed MP4.
                if (code and source != "tiktok") or not path.is_file() or path.stat().st_size > 2 * stream_limit:
                    logger.info("No downloadable MP4 for %s (status %d)", source, code)
                    return None
                content = await prepare_clip(path, limit, seconds, tiktok=source == "tiktok")
                if content:
                    return BufferedInputFile(content, filename=f"{source}.mp4")
    except (TimeoutError, OSError, ValueError) as exc:
        logger.warning("Clip preparation failed for %s (%s)", source, type(exc).__name__)
    return None


async def _instagram_preview(url: str) -> dict:
    # Instagram may expose public Open Graph metadata even when guest video
    # playback is restricted. Stop reading after the head, before the app payload.
    head = bytearray()
    limit = min(config.PROVIDER_RESPONSE_MAX_KB * 1024, 192 * 1024)
    async with httpx.AsyncClient(follow_redirects=False, timeout=5) as client:
        async with client.stream("GET", url) as response:
            if response.status_code != 200:
                return {}
            async for chunk in response.aiter_bytes(16384):
                head.extend(chunk[: limit - len(head)])
                if len(head) >= limit or b"</head>" in head:
                    break
    html = BeautifulSoup(head.decode("utf-8", "replace"), "lxml")
    tags = {tag.get("property"): tag["content"] for tag in html.select("meta[property][content]")}
    canonical = parse_clip(tags.get("og:url", ""))
    if not canonical or canonical.url != url:
        return {}
    return {"title": tags.get("og:title"), "thumbnail": tags.get("og:image")}


async def fetch_clip_card(url: str) -> MediaCard:
    clip = parse_clip(url)
    if clip is None:
        raise ValueError("Некорректная ссылка на ролик")
    notice = None
    try:
        async with asyncio.timeout(25), _slots:
            clip = await _resolve(clip)
            try:
                async with asyncio.timeout(16):
                    data = await _extract(clip.url)
            except ValueError, TimeoutError:
                if clip.source != "instagram":
                    raise
                data = await _instagram_preview(clip.url)
                notice = "Instagram не отдал видео без входа. Откройте ролик в приложении."
    except (TimeoutError, httpx.HTTPError, ValueError, OSError) as exc:
        raise RuntimeError(
            f"Ролик {PROVIDERS[clip.source]} недоступен. Проверьте ссылку и доступ без авторизации."
        ) from exc

    source = clip.source
    is_tiktok = source == "tiktok"
    media_type = "tiktok" if is_tiktok else "reels"
    author = data.get("channel" if is_tiktok else "uploader")
    handle = data.get("uploader" if is_tiktok else "channel")
    author_url = None
    if isinstance(handle, str) and re.fullmatch(r"[a-zA-Z0-9._]{1,32}", handle) and handle not in {".", ".."}:
        author_url = f"https://www.tiktok.com/@{handle}" if is_tiktok else f"https://www.instagram.com/{handle}/"
    published = None
    with contextlib.suppress(ValueError):
        published = datetime.strptime(str(data.get("upload_date")), "%Y%m%d")
    duration = data.get("duration")
    if not isinstance(duration, (int, float)) or not 0 < duration < 86400:
        duration = None
    if duration and duration > config.MAX_VIDEO_DURATION_MINUTES * 60:
        notice = "Длительность ролика превышает лимит бота."

    caption = str(data.get("description") or data.get("title") or "").strip()
    if not data:
        raise ValueError("У ролика нет доступных данных")
    title, _, body = caption.partition("\n")
    if len(title) > 160:
        title, body = PROVIDERS[source], caption
    return MediaCard(
        source=source,
        media_type=media_type,
        original_url=clip.url,
        title=title or PROVIDERS[source],
        text=body.strip()[:900] or None,
        author_name=author,
        author_handle=handle,
        author_url=author_url,
        duration_text=format_seconds(int(duration)) if duration else None,
        published_at=published,
        stats=CardStats(views=data.get("view_count")),
        thumbnail_url=trusted_media_url(source, data.get("thumbnail")),
        video_notice=notice,
        buttons=[Button(text=f"▶ Открыть в {'TikTok' if is_tiktok else 'Instagram'}", url=clip.url)],
        hashtags=build_hashtags(source, "video" if is_tiktok else "reels", handle),
    )
