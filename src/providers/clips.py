"""Public TikTok and Instagram Reels, without account cookies or persistent files."""

import asyncio
import contextlib
import json
import re
import sys
from datetime import datetime
from urllib.parse import urljoin

import httpx
from aiogram.types import BufferedInputFile

from src.config import config
from src.models.media_card import Button, CardStats, MediaCard
from src.providers.media_urls import trusted_media_url
from src.providers.short_urls import ClipLink, parse_clip
from src.providers.youtube import format_seconds
from src.rendering.hashtags import build_hashtags
from src.services.providers import PROVIDERS

_slots = asyncio.Semaphore(2)
_FIELDS = "title,description,channel,uploader,thumbnail,url,ext,protocol,duration,upload_date,view_count,filesize,filesize_approx"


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


_MP4 = "best[ext=mp4][protocol=https][vcodec^=h264]/best[ext=mp4][protocol=https]"


@contextlib.asynccontextmanager
async def _extractor(url: str, *args: str):
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "yt_dlp",
        "--ignore-config",
        "--no-plugin-dirs",
        "--use-extractors",
        "TikTok,Instagram",
        "--no-playlist",
        "--no-cache-dir",
        "--socket-timeout",
        "5",
        "--retries",
        "0",
        "--extractor-retries",
        "0",
        *args,
        "--",
        url,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        limit=config.PROVIDER_RESPONSE_MAX_KB * 1024,
    )
    try:
        yield proc
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        await proc.communicate()


async def _extract(url: str) -> dict:
    limit = config.PROVIDER_RESPONSE_MAX_KB * 1024
    async with _extractor(url, "--simulate", "--format", f"{_MP4}/best", "--print", f"%(.{{{_FIELDS}}})j") as proc:
        line = await proc.stdout.readline()
        if line and len(line) <= limit:
            data = json.loads(line)
            if isinstance(data, dict):
                return data
        raise ValueError("Ролик недоступен. Проверьте ссылку и доступ без авторизации.")


async def tiktok_upload(url: str) -> BufferedInputFile | None:
    # TikTok web media often requires the same public session that resolved it.
    clip = parse_clip(url)
    if not clip or clip.source != "tiktok" or clip.short:
        return None
    limit = min(config.MAX_MEDIA_MB, 20) * 1024 * 1024
    args = (
        "--format",
        _MP4,
        "--max-filesize",
        str(limit),
        "--match-filter",
        f"duration <=? {config.MAX_VIDEO_DURATION_MINUTES * 60}",
        "--output",
        "-",
    )
    try:
        async with asyncio.timeout(22), _slots, _extractor(clip.url, *args) as proc:
            try:
                await proc.stdout.readexactly(limit + 1)
            except asyncio.IncompleteReadError as eof:
                if await proc.wait() == 0 and eof.partial[4:8] == b"ftyp":
                    return BufferedInputFile(eof.partial, filename="tiktok.mp4")
    except TimeoutError, OSError:
        return None
    return None


async def fetch_clip_card(url: str) -> MediaCard:
    clip = parse_clip(url)
    if clip is None:
        raise ValueError("Некорректная ссылка на ролик")
    try:
        async with asyncio.timeout(18), _slots:
            clip = await _resolve(clip)
            data = await _extract(clip.url)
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
    size = data.get("filesize") or data.get("filesize_approx")
    if not isinstance(size, (int, float)):
        size = None
    video = None
    if (
        data.get("ext") == "mp4"
        and data.get("protocol") == "https"
        and (not size or size <= min(config.MAX_MEDIA_MB, 20) * 1024 * 1024)
        and (not duration or duration <= config.MAX_VIDEO_DURATION_MINUTES * 60)
    ):
        video = trusted_media_url(source, data.get("url"))

    caption = str(data.get("description") or data.get("title") or "").strip()
    if not caption and not video and not data.get("thumbnail"):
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
        video_url=video,
        buttons=[Button(text=f"▶ Открыть в {'TikTok' if is_tiktok else 'Instagram'}", url=clip.url)],
        hashtags=build_hashtags(source, "video" if is_tiktok else "reels", handle),
    )
