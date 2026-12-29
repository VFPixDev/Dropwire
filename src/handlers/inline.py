from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, replace
from hashlib import sha256
from html import escape
import logging
import re
import time

from aiogram.types import (
    InlineQueryResult,
    InlineQueryResultArticle,
    InputRichMessage,
    InputRichMessageContent,
    User,
)

from src.telegram_runtime import BadRequest, ContextTypes, Update
from src.telegram_ui import InlineKeyboardButton, InlineKeyboardMarkup

from src.config import config
from src.handlers.messages import telegram_timeout_kwargs
from src.models.media_card import MediaCard
from src.providers.link_router import LinkMatch, find_supported_links
from src.providers.cards import fetch_media_card
from src.providers.media_urls import trusted_media_url
from src.rendering.media_rich import build_inline_article, inline_attachment
from src.rendering.hashtags import build_hashtags, render_hashtags
from src.rendering.twitter_rich import build_twitter_rich_message
from src.services.database import Database
from src.services.providers import PROVIDERS, is_provider_enabled
from src.services.settings import EffectiveSettings, get_effective_settings, get_translation_language, is_user_allowed
from src.twitter.loader import fetch_complete_tweet
from src.twitter.normalize import extract_tweet_id, extract_username, normalize_url
from src.twitter.models import Tweet
from src.twitter.translation_fallback import translation_needed
from src.utils.sender_quote import format_sender_quote
from src.utils.text_format import translated_or_original_text

logger = logging.getLogger(__name__)

INLINE_FETCH_TIMEOUT_SECONDS = 7
INLINE_CACHE_SECONDS = 60
INLINE_TWEET_CACHE_SECONDS = 300
INLINE_TWEET_FAILURE_CACHE_SECONDS = 15
INLINE_CACHE_SIZE = 128
_inline_fetch_slots = asyncio.Semaphore(4)
_article_cache: OrderedDict[tuple[str, str], tuple[float, MediaCard]] = OrderedDict()
_article_tasks: dict[tuple[str, str], asyncio.Task[MediaCard]] = {}
_tweet_cache: OrderedDict[str, tuple[float, Tweet | None]] = OrderedDict()
_tweet_fetch_tasks: dict[str, asyncio.Task[Tweet | None]] = {}


@dataclass(frozen=True)
class BuiltInlineResult:
    primary: InlineQueryResultArticle
    fallback: InlineQueryResultArticle
    cache_urls: tuple[str, ...] = ()
    cache_time: int = INLINE_CACHE_SECONDS


async def handle_inline_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.inline_query
    user = update.effective_user
    if query is None or user is None:
        return

    if not is_user_allowed(user.id):
        await _answer_inline(query, [])
        return

    links = find_supported_links(query.query or "")
    if not links:
        await _answer_inline(query, [], cache_time=1)
        return

    link = links[0]
    database_value = context.application.bot_data.get("database")
    database = database_value if isinstance(database_value, Database) else None
    if not await is_provider_enabled(database, link.source):
        await _answer_inline(query, [], cache_time=5)
        return

    settings = await get_effective_settings(database, update)
    comment = (query.query or "")[: link.start].strip() or None

    try:
        async with asyncio.timeout(INLINE_FETCH_TIMEOUT_SECONDS):
            built = await _build_inline_result(update, database, link, settings, user, comment)
    except TimeoutError:
        logger.info("Inline preparation continues in background user_id=%s source=%s", user.id, link.source)
        pending = _build_status_result(
            link,
            "⏳ Подготавливаю карточку",
            "Медиа загружается в Telegram. Повторите запрос через несколько секунд.",
        )
        await _answer_inline(query, [pending.primary], cache_time=0)
        return
    except Exception as exc:
        logger.warning("Inline fetch failed user_id=%s source=%s error=%s", user.id, link.source, type(exc).__name__)
        failed = _build_status_result(
            link,
            "Не удалось подготовить карточку",
            "Проверьте ссылку или повторите запрос позже.",
        )
        await _answer_inline(query, [failed.primary], cache_time=1)
        return

    if built is None:
        failed = _build_status_result(
            link,
            "Не удалось получить публикацию",
            "Проверьте доступность ссылки.",
        )
        await _answer_inline(query, [failed.primary], cache_time=1)
        return

    try:
        await _answer_inline(query, [built.primary], cache_time=built.cache_time)
    except BadRequest as exc:
        if built.primary is built.fallback:
            raise
        logger.info("Telegram rejected inline preview, using article fallback: %s", exc)
        if database is not None and built.cache_urls:
            try:
                await database.delete_cached_media(list(built.cache_urls))
            except Exception:
                logger.warning("Could not invalidate media cache", exc_info=True)
        await _answer_inline(query, [built.fallback], cache_time=1)


async def _build_inline_result(
    update: Update,
    database: Database | None,
    link: LinkMatch,
    settings: EffectiveSettings,
    user: User,
    comment: str | None,
) -> BuiltInlineResult | None:
    if link.source == "twitter":
        language = await get_translation_language(database, update)
        tweet = await _fetch_tweet(link.url, language)
        if tweet is None:
            return None

        hashtags = ""
        if settings.enable_hashtags:
            hashtags = render_hashtags(build_hashtags("twitter", "post", tweet.username))
        sender_quote = (
            format_sender_quote(user, comment, settings.sender_quote_mode) if settings.include_sender_quote else ""
        )
        texts = [
            translated_or_original_text(item)
            for item in (tweet, tweet.quoted_tweet, tweet.parent_tweet)
            if item is not None
        ]
        text = "\n\n".join(filter(None, texts))
        preview_url = _tweet_preview_url(tweet)
        title = f"{tweet.display_name} (@{tweet.username})"
        description = _plain_description(text)
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔗 Открыть оригинал", url=tweet.url)]])
        rich_result = await _build_rich_twitter_result(
            update,
            database,
            link,
            tweet,
            title,
            description,
            text,
            preview_url,
            keyboard,
            sender_quote=sender_quote,
            hashtags=hashtags,
        )
        if rich_result is not None:
            return replace(rich_result, cache_time=1) if _translation_incomplete(tweet, language) else rich_result

        return _build_status_result(link, title, "Публикация доступна по кнопке оригинала.")

    card = await _fetch_article(link)
    quote = format_sender_quote(user, comment, settings.sender_quote_mode) if settings.include_sender_quote else ""
    tags = render_hashtags(card.hashtags) if settings.enable_hashtags else ""
    media, keys = await inline_attachment(update.get_bot(), database, card)
    preview = trusted_media_url(card.source, card.thumbnail_url)

    def article(attachment, thumbnail):
        message = build_inline_article(card, attachment, quote, tags)
        identity = f"{link.url}:{message.html}:{thumbnail}:{keys if attachment else ()}"
        return InlineQueryResultArticle(
            id=sha256(identity.encode()).hexdigest()[:32],
            title=_single_line(card.title or _source_title(card.source), 120),
            description=_single_line(_card_description(card), 180),
            thumbnail_url=thumbnail,
            input_message_content=InputRichMessageContent(rich_message=message),
            reply_markup=_url_only_keyboard(card),
        )

    primary = article(media, preview)
    fallback = article(None, None) if media or preview else primary
    return BuiltInlineResult(primary=primary, fallback=fallback, cache_urls=keys)


async def _fetch_article(link: LinkMatch) -> MediaCard:
    # Cache only public metadata. Sender quotes, keyboards and tags are built per request.
    key = (link.source, link.url)
    cached = _article_cache.get(key)
    if cached and cached[0] > time.monotonic():
        _article_cache.move_to_end(key)
        return cached[1]

    async def load() -> MediaCard:
        async with asyncio.timeout(35), _inline_fetch_slots:
            card = await fetch_media_card(link)
        _article_cache[key] = (time.monotonic() + INLINE_CACHE_SECONDS, card)
        _article_cache.move_to_end(key)
        while len(_article_cache) > INLINE_CACHE_SIZE:
            _article_cache.popitem(last=False)
        return card

    def finished(task: asyncio.Task) -> None:
        _article_tasks.pop(key, None)
        if not task.cancelled():
            task.exception()

    if key not in _article_tasks:
        if len(_article_tasks) >= INLINE_CACHE_SIZE:
            raise RuntimeError("Too many pending inline articles")
        task = asyncio.create_task(load())
        _article_tasks[key] = task
        task.add_done_callback(finished)
    return await asyncio.shield(_article_tasks[key])


async def _fetch_tweet(url: str, language: str | None) -> Tweet | None:
    normalized_url = normalize_url(url)
    if not normalized_url:
        return None
    tweet_id = extract_tweet_id(normalized_url)
    username = extract_username(normalized_url)
    if not tweet_id or not username:
        return None

    key = f"{tweet_id}:{language or '-'}"
    now = time.monotonic()
    cached = _tweet_cache.get(key)
    if cached is not None:
        expires_at, tweet = cached
        if expires_at > now:
            _tweet_cache.move_to_end(key)
            return tweet
        _tweet_cache.pop(key, None)

    task = _tweet_fetch_tasks.get(key)
    if task is None:
        if len(_tweet_fetch_tasks) >= INLINE_CACHE_SIZE:
            return None
        task = asyncio.create_task(
            _load_and_cache_tweet(key, normalized_url, tweet_id, username, language),
            name=f"inline-tweet-{tweet_id}",
        )
        _tweet_fetch_tasks[key] = task
    return await asyncio.shield(task)


async def _load_and_cache_tweet(
    key: str,
    normalized_url: str,
    tweet_id: str,
    username: str,
    language: str | None,
) -> Tweet | None:
    try:
        try:
            async with _inline_fetch_slots, asyncio.timeout(60):
                tweet = await fetch_complete_tweet(normalized_url, tweet_id, username, language)
        except Exception:
            logger.warning("Background inline tweet fetch failed tweet_id=%s", tweet_id, exc_info=True)
            tweet = None

        ttl = (
            INLINE_TWEET_FAILURE_CACHE_SECONDS
            if tweet is None or _translation_incomplete(tweet, language)
            else INLINE_TWEET_CACHE_SECONDS
        )
        _tweet_cache[key] = (time.monotonic() + ttl, tweet)
        _tweet_cache.move_to_end(key)
        while len(_tweet_cache) > INLINE_CACHE_SIZE:
            _tweet_cache.popitem(last=False)
        return tweet
    finally:
        current = asyncio.current_task()
        if _tweet_fetch_tasks.get(key) is current:
            _tweet_fetch_tasks.pop(key, None)


def _translation_incomplete(tweet: Tweet, language: str | None) -> bool:
    return bool(language) and any(
        item is not None and translation_needed(item, language)
        for item in (tweet, tweet.quoted_tweet, tweet.parent_tweet)
    )


async def shutdown_inline_tasks() -> None:
    tasks = (*_tweet_fetch_tasks.values(), *_article_tasks.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _build_status_result(link: LinkMatch, title: str, description: str) -> BuiltInlineResult:
    result_key = sha256(f"status:{title}:{link.url}".encode("utf-8")).hexdigest()[:32]
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔗 Открыть оригинал", url=link.url)]])
    article = InlineQueryResultArticle(
        id=f"s{result_key}",
        title=title,
        description=description,
        input_message_content=InputRichMessageContent(
            rich_message=InputRichMessage(html=f"<p><b>{escape(title)}</b></p><p>{escape(description)}</p>"),
        ),
        reply_markup=keyboard,
    )
    return BuiltInlineResult(primary=article, fallback=article)


async def _build_rich_twitter_result(
    update: Update,
    database: Database | None,
    link: LinkMatch,
    tweet: Tweet,
    title: str,
    description: str,
    text: str,
    preview_url: str | None,
    keyboard: InlineKeyboardMarkup | None,
    sender_quote: str = "",
    hashtags: str = "",
) -> BuiltInlineResult | None:
    rich = await build_twitter_rich_message(
        update.get_bot(),
        database,
        tweet,
        sender_quote=sender_quote,
        hashtags=hashtags,
        inline=True,
    )
    if rich is None:
        return None

    safe_title = _single_line(title, 120) or _source_title(link.source)
    safe_description = _single_line(description, 180)
    result_key = sha256(f"rich-v3:{link.url}:{text}".encode("utf-8")).hexdigest()[:32]
    article = InlineQueryResultArticle(
        id=f"r{result_key}",
        title=safe_title,
        description=safe_description,
        thumbnail_url=preview_url,
        input_message_content=InputRichMessageContent(rich_message=rich.message),
        reply_markup=keyboard,
    )
    fallback = article
    if rich.cache_urls or preview_url:
        plain = await build_twitter_rich_message(
            update.get_bot(), None, tweet, sender_quote=sender_quote, hashtags=hashtags, inline=True, media_mode="none"
        )
        fallback = article.model_copy(
            update={
                "id": f"f{result_key}",
                "thumbnail_url": None,
                "input_message_content": InputRichMessageContent(rich_message=plain.message),
            }
        )
    return BuiltInlineResult(
        primary=article,
        fallback=fallback,
        cache_urls=rich.cache_urls,
    )


def _url_only_keyboard(card: MediaCard) -> InlineKeyboardMarkup | None:
    rows = [[InlineKeyboardButton(button.text, url=button.url)] for button in card.buttons if button.url]
    return InlineKeyboardMarkup(rows) if rows else None


def _tweet_preview_url(tweet) -> str | None:
    for media in tweet.media:
        if media.type == "photo":
            return media.url
        if media.thumbnail_url:
            return media.thumbnail_url
    return None


def _card_description(card: MediaCard) -> str:
    parts = [_source_title(card.source)]
    if card.author_name:
        parts.append(card.author_name)
    if card.duration_text:
        parts.append(card.duration_text)
    return " · ".join(parts)


def _source_title(source: str) -> str:
    return PROVIDERS.get(source, config.APP_NAME)


def _plain_description(text: str) -> str:
    return _single_line(re.sub(r"<[^>]+>", " ", text or ""), 180)


def _single_line(text: str, limit: int) -> str:
    normalized = " ".join((text or "").split())
    if len(normalized) <= limit:
        return normalized
    return normalized[: max(0, limit - 3)].rstrip() + "..."


async def _answer_inline(query, results: list[InlineQueryResult], cache_time: int = INLINE_CACHE_SECONDS) -> None:
    timeouts = telegram_timeout_kwargs()
    try:
        await query.answer(
            results=results,
            cache_time=cache_time,
            is_personal=True,
            request_timeout=min(timeouts["request_timeout"], 5),
        )
    except BadRequest as exc:
        if "query is too old" not in exc.message.lower() and "query id is invalid" not in exc.message.lower():
            raise
