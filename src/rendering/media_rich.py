"""Rich articles for video and music providers in chats and inline results."""

from dataclasses import dataclass
from html import escape
import logging
from urllib.parse import urlparse

from aiogram.types import (
    BufferedInputFile,
    InputMediaPhoto,
    InputMediaVideo,
    InputRichBlockBlockQuotation,
    InputRichBlockDivider,
    InputRichBlockFooter,
    InputRichBlockParagraph,
    InputRichBlockPhoto,
    InputRichBlockVideo,
    InputRichMessage,
    InputRichMessageMedia,
    RichTextBold,
    RichTextUrl,
)

from src.models.media_card import MediaCard
from src.providers.clips import clip_source
from src.providers.media_urls import trusted_media_url
from src.rendering.twitter_rich import _rich_text_from_html
from src.services.media_cache import cache_card_media

logger = logging.getLogger(__name__)
_LABELS = {
    "shorts": "YouTube Shorts",
    "tiktok": "TikTok",
    "reels": "Instagram Reels",
    "music": "Трек",
    "album": "Альбом",
    "artist": "Исполнитель",
    "playlist": "Плейлист",
    "podcast": "Подкаст",
}
_AUTHOR_HOSTS = {
    "www.youtube.com",
    "youtube.com",
    "www.tiktok.com",
    "www.instagram.com",
    "soundcloud.com",
    "www.soundcloud.com",
    "open.spotify.com",
}


@dataclass(frozen=True)
class Attachment:
    kind: str
    url: str
    key: str


def attachments(card: MediaCard) -> list[Attachment]:
    result = []
    if (
        card.media_type in {"shorts", "reels", "tiktok"}
        and not card.video_notice
        and clip_source(card.original_url) == card.source
    ):
        result.append(Attachment("video", card.original_url, f"video:v2:{card.original_url}"))
    if cover := trusted_media_url(card.source, card.thumbnail_url):
        key = f"photo:{card.original_url}" if card.source in {"instagram", "tiktok"} else cover
        result.append(Attachment("photo", cover, key))
    return result


def _author_url(card: MediaCard) -> str | None:
    if card.author_url:
        try:
            url = urlparse(card.author_url)
            if url.scheme == "https" and url.netloc in _AUTHOR_HOSTS:
                return card.author_url
        except ValueError:
            return None
    return None


def format_metadata(card: MediaCard) -> str:
    parts = []
    if card.source in {"spotify", "soundcloud"}:
        parts.append("Spotify" if card.source == "spotify" else "SoundCloud")
    if label := _LABELS.get(card.media_type):
        parts.append(label)
    if card.stats.views is not None:
        views = card.stats.views
        label = _plural(views, "просмотр", "просмотра", "просмотров") if views < 1_000 else "просмотров"
        parts.append(f"{_format_compact_count(views)} {label}")
    if card.published_at is not None:
        parts.append(card.published_at.strftime("%d.%m.%Y"))
    if card.duration_text:
        parts.append(card.duration_text)
    return " · ".join(parts)


def build_article(
    card: MediaCard,
    attachment: Attachment | None,
    sender_quote: str,
    hashtags: str,
    *,
    video: BufferedInputFile | str | None = None,
) -> InputRichMessage:
    blocks = []
    if sender_quote:
        blocks.extend(
            (
                InputRichBlockBlockQuotation(blocks=[InputRichBlockParagraph(text=_rich_text_from_html(sender_quote))]),
                InputRichBlockDivider(),
            )
        )
    if attachment:
        if attachment.kind == "video":
            if video is None:
                raise ValueError("Video requires an upload or Telegram file ID")
            blocks.append(InputRichBlockVideo(video=InputMediaVideo(media=video, supports_streaming=True)))
        else:
            blocks.append(InputRichBlockPhoto(photo=InputMediaPhoto(media=attachment.url)))
    blocks.append(InputRichBlockParagraph(text=RichTextBold(text=card.title or "Без названия")))
    if name := card.author_name or card.author_handle:
        url = _author_url(card)
        blocks.append(InputRichBlockParagraph(text=RichTextUrl(text=name, url=url) if url else name))
    if card.text:
        blocks.append(InputRichBlockParagraph(text=card.text))
    if card.video_notice:
        blocks.append(InputRichBlockFooter(text=card.video_notice))
    elif card.media_type in {"shorts", "reels", "tiktok"} and (not attachment or attachment.kind != "video"):
        blocks.append(InputRichBlockFooter(text="Не удалось прикрепить видео. Откройте оригинал по кнопке ниже."))
    if meta := format_metadata(card):
        blocks.append(InputRichBlockFooter(text=meta))
    if hashtags:
        blocks.extend((InputRichBlockDivider(), InputRichBlockFooter(text=hashtags)))
    return InputRichMessage(blocks=blocks)


async def inline_attachment(bot, database, card: MediaCard) -> tuple[InputRichMessageMedia | None, tuple[str, ...]]:
    if database is not None:
        for item in attachments(card):
            try:
                cached = await cache_card_media(bot, database, card.source, item.kind, item.url, item.key)
            except Exception:
                logger.warning("Inline media cache unavailable for %s", card.source, exc_info=True)
                continue
            if cached:
                media = InputMediaVideo if item.kind == "video" else InputMediaPhoto
                return InputRichMessageMedia(id="cover", media=media(media=cached.file_id)), (item.key,)
    return None, ()


def build_inline_article(
    card: MediaCard, media: InputRichMessageMedia | None, sender_quote: str, hashtags: str
) -> InputRichMessage:
    parts = []
    if sender_quote:
        parts.extend((sender_quote, "<hr/>"))
    if media:
        if isinstance(media.media, InputMediaVideo):
            parts.append('<video src="tg://video?id=cover"></video>')
        else:
            parts.append('<img src="tg://photo?id=cover"/>')
    parts.append(f"<p><b>{escape(card.title or 'Без названия')}</b></p>")
    if name := card.author_name or card.author_handle:
        author = escape(name)
        if url := _author_url(card):
            author = f'<a href="{escape(url, quote=True)}">{author}</a>'
        parts.append(f"<p>{author}</p>")
    if card.text:
        parts.append(f"<p>{escape(card.text)}</p>")
    if card.video_notice:
        parts.append(f"<footer>{escape(card.video_notice)}</footer>")
    if meta := format_metadata(card):
        parts.append(f"<footer>{escape(meta)}</footer>")
    if hashtags:
        parts.extend(("<hr/>", f"<footer>{escape(hashtags)}</footer>"))
    return InputRichMessage(html="".join(parts), media=[media] if media else None)


def _format_compact_count(value: int) -> str:
    if value < 1_000:
        return str(value)
    if value < 1_000_000:
        return f"{_decimal(value / 1_000)} тыс."
    if value < 1_000_000_000:
        return f"{_decimal(value / 1_000_000)} млн"
    return f"{_decimal(value / 1_000_000_000)} млрд"


def _decimal(value: float) -> str:
    precision = 0 if value >= 10 else 1
    return f"{value:.{precision}f}".replace(".", ",")


def _plural(value: int, one: str, few: str, many: str) -> str:
    if value % 10 == 1 and value % 100 != 11:
        return one
    if value % 10 in {2, 3, 4} and value % 100 not in {12, 13, 14}:
        return few
    return many
