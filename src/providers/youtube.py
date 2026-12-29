import logging
from urllib.parse import urlparse
from datetime import datetime

import httpx
import isodate

from src.config import config
from src.models.media_card import Button, CardStats, MediaCard
from src.rendering.hashtags import build_hashtags
from src.providers.youtube_urls import extract_video_id
from src.providers.http import request_provider
from src.providers.oembed import fetch_oembed

logger = logging.getLogger(__name__)


def format_seconds(total_seconds: int) -> str:
    hours, remainder = divmod(max(total_seconds, 0), 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02}:{seconds:02}"
    return f"{minutes}:{seconds:02}"


def parse_duration_to_seconds(iso_duration: str) -> int:
    duration = isodate.parse_duration(iso_duration or "PT0S")
    return max(int(duration.total_seconds()), 0)


async def fetch_youtube_channel_tag(channel_id: str, client: httpx.AsyncClient) -> str | None:
    if not channel_id:
        return None

    params = {
        "part": "snippet",
        "id": channel_id,
        "key": config.YOUTUBE_API_KEY,
    }
    response = await request_provider(client, "https://www.googleapis.com/youtube/v3/channels", params=params)
    if response.status_code != 200:
        logger.warning("YouTube channel API error %s", response.status_code)
        return None

    data = response.json()
    items = data.get("items", [])
    if not items:
        return None

    snippet = items[0].get("snippet", {})
    custom_url = snippet.get("customUrl")
    if isinstance(custom_url, str) and custom_url.strip():
        return custom_url
    return None


async def fetch_youtube_card(url: str) -> MediaCard:
    video_id = extract_video_id(url)
    if not video_id:
        raise ValueError("Не удалось распознать YouTube-ссылку")
    short = urlparse(url).path.startswith("/shorts/")
    media_type = "shorts" if short else "video"
    original = f"https://www.youtube.com/shorts/{video_id}" if short else f"https://youtu.be/{video_id}"
    buttons = [Button(text="▶ Открыть", url=original)]
    if config.WEB_BASE_URL:
        buttons.append(Button(text="📥 Скачать", callback_data=f"download:youtube:{video_id}"))

    async def basic_card() -> MediaCard:
        data = await fetch_oembed(
            "https://www.youtube.com/oembed", f"https://www.youtube.com/watch?v={video_id}", "YouTube"
        )
        return MediaCard(
            source="youtube",
            media_type=media_type,
            original_url=original,
            title=data.title,
            author_name=data.author_name,
            author_url=data.author_url,
            thumbnail_url=data.thumbnail_url,
            buttons=buttons,
            hashtags=build_hashtags("youtube", media_type, data.author_name),
        )

    if not config.YOUTUBE_API_KEY:
        return await basic_card()

    params = {
        "part": "snippet,contentDetails,statistics",
        "id": video_id,
        "key": config.YOUTUBE_API_KEY,
    }

    timeout = httpx.Timeout(20.0, connect=10.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            response = await request_provider(client, "https://www.googleapis.com/youtube/v3/videos", params=params)
        except httpx.HTTPError:
            return await basic_card()
        if response.status_code != 200:
            logger.warning("YouTube API HTTP %s, using oEmbed", response.status_code)
            return await basic_card()

        data = response.json()
        items = data.get("items", [])
        if not items:
            raise ValueError("Видео не найдено или недоступно")

        item = items[0]
        snippet = item.get("snippet", {})
        statistics = item.get("statistics", {})
        content_details = item.get("contentDetails", {})
        live_status = snippet.get("liveBroadcastContent", "none")
        if live_status in {"live", "upcoming"}:
            raise ValueError("Стримы и премьеры пока не поддерживаются")

        duration_seconds = parse_duration_to_seconds(content_details.get("duration", "PT0S"))
        thumbnails = snippet.get("thumbnails", {})
        thumbnail_url = (
            thumbnails.get("maxres", {}).get("url")
            or thumbnails.get("high", {}).get("url")
            or thumbnails.get("medium", {}).get("url")
            or thumbnails.get("default", {}).get("url")
        )
        published_at = datetime.fromisoformat(snippet["publishedAt"]) if snippet.get("publishedAt") else None
        author = snippet.get("channelTitle", "Unknown")
        channel_id = str(snippet.get("channelId", ""))
        try:
            author_tag = await fetch_youtube_channel_tag(channel_id, client) or author
        except httpx.HTTPError, ValueError:
            logger.info("YouTube channel metadata unavailable; using channel title")
            author_tag = author
        author_url = (
            f"https://www.youtube.com/{author_tag}"
            if author_tag.startswith("@")
            else f"https://www.youtube.com/channel/{channel_id}"
        )

    return MediaCard(
        source="youtube",
        media_type=media_type,
        original_url=original,
        title=snippet.get("title", "Без названия"),
        text=None,
        author_name=author,
        author_handle=author_tag,
        author_url=author_url,
        published_at=published_at,
        thumbnail_url=thumbnail_url,
        duration_text=format_seconds(duration_seconds),
        stats=CardStats(
            views=int(statistics["viewCount"]) if "viewCount" in statistics else None,
            likes=int(statistics["likeCount"]) if "likeCount" in statistics else None,
        ),
        buttons=buttons,
        hashtags=build_hashtags("youtube", media_type, author_tag),
    )
