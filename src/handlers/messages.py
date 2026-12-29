from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional
from weakref import WeakValueDictionary

from aiogram.types import ReplyParameters

from src.telegram_runtime import BadRequest, ContextTypes, NetworkError, TelegramError, Update
from src.telegram_ui import InlineKeyboardButton, InlineKeyboardMarkup
from src.config import config
from src.providers.link_router import LinkMatch, find_supported_links
from src.providers.cards import fetch_media_card
from src.providers.clips import clip_upload
from src.models.media_card import MediaCard
from src.rendering.hashtags import build_hashtags, render_hashtags
from src.rendering.telegram_cards import build_card_keyboard
from src.rendering.twitter_rich import build_twitter_rich_message
from src.rendering.media_rich import attachments, build_article
from src.twitter.normalize import normalize_url, extract_tweet_id, extract_username
from src.twitter.loader import fetch_complete_tweet
from src.services.database import Database
from src.services.media_cache import remember_card_media, remember_sent_rich_media
from src.services.settings import (
    EffectiveSettings,
    get_effective_settings,
    get_translation_language,
    is_user_allowed,
    remember_group,
)
from src.services.providers import PROVIDERS, is_provider_enabled
from src.utils.sender_quote import format_sender_quote
from src.utils.rate_limit import rate_limiter

logger = logging.getLogger(__name__)
_processing_locks: WeakValueDictionary[tuple[int, int], asyncio.Lock] = WeakValueDictionary()


def get_reply_to_message_id(update: Update, settings: Optional[EffectiveSettings] = None) -> int | None:
    """Preserve group reply chains, ignoring implicit forum-topic root replies."""
    reply_to_message = settings.reply_to_message if settings else config.REPLY_TO_MESSAGE
    if reply_to_message and update.message:
        chat = update.effective_chat
        replied = getattr(update.message, "reply_to_message", None)
        thread_id = getattr(update.message, "message_thread_id", None)
        is_topic = getattr(update.message, "is_topic_message", False)
        if chat is not None and chat.type in {"group", "supergroup"} and replied is not None:
            if not (is_topic and replied.message_id == thread_id):
                return replied.message_id
        return update.message.message_id
    return None


def get_reply_parameters(update: Update, settings: Optional[EffectiveSettings] = None) -> ReplyParameters | None:
    message_id = get_reply_to_message_id(update, settings)
    return ReplyParameters(message_id=message_id, allow_sending_without_reply=True) if message_id else None


def original_link_keyboard(url: str) -> InlineKeyboardMarkup:
    """Создает клавиатуру с кнопкой ссылки на оригинал"""
    keyboard = [[InlineKeyboardButton("🔗 Открыть оригинал", url=url)]]
    return InlineKeyboardMarkup(keyboard)


def telegram_timeout_kwargs() -> dict[str, float]:
    return {"request_timeout": max(config.TELEGRAM_READ_TIMEOUT, config.TELEGRAM_WRITE_TIMEOUT)}


def build_sender_quote_prefix(
    update: Update,
    user_comment: Optional[str] = None,
    settings: Optional[EffectiveSettings] = None,
) -> str:
    include_quote = settings.include_sender_quote if settings else config.INCLUDE_SENDER_QUOTE
    quote_mode = settings.sender_quote_mode if settings else config.SENDER_QUOTE_MODE
    if not include_quote or update.effective_user is None:
        return ""
    return format_sender_quote(update.effective_user, user_comment, quote_mode)


async def send_text_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    thread_id: Optional[int] = None,
    settings: Optional[EffectiveSettings] = None,
    **kwargs,
):
    """Отправляет текст без reply, если настройка выключена"""
    chat = update.effective_chat
    if chat is None:
        logger.warning("Не удалось отправить сообщение: effective_chat отсутствует")
        return

    chat_id = chat.id
    send_kwargs = {**telegram_timeout_kwargs(), **kwargs}
    return await context.bot.send_message(
        chat_id=chat_id,
        text=text,
        message_thread_id=thread_id,
        reply_parameters=get_reply_parameters(update, settings),
        **send_kwargs,
    )


async def _record_delivery(update: Update, context: ContextTypes.DEFAULT_TYPE, sent) -> None:
    chat = update.effective_chat
    user = update.effective_user
    source = update.message
    if chat is None or user is None or source is None or chat.type not in {"group", "supergroup"}:
        return
    database = context.application.bot_data.get("database")
    if not isinstance(database, Database):
        return
    messages = sent if isinstance(sent, (list, tuple)) else [sent]
    try:
        for message in messages:
            message_id = getattr(message, "message_id", None)
            if isinstance(message_id, int):
                await database.record_delivery_message(chat.id, source.message_id, user.id, message_id)
    except Exception:
        logger.exception("Не удалось сохранить журнал доставки chat_id=%s", chat.id)


async def _try_send_rich_tweet_card(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    tweet,
    thread_id: int | None,
    settings: EffectiveSettings | None,
    user_comment: str | None,
    hashtags: str,
):
    database_value = context.application.bot_data.get("database")
    database = database_value if isinstance(database_value, Database) else None
    if update.effective_chat is None:
        return None

    sender_quote = build_sender_quote_prefix(update, user_comment, settings)
    reply_parameters = get_reply_parameters(update, settings)
    media_deadline = asyncio.get_running_loop().time() + 60
    for mode in ("auto", "upload", "none"):
        try:
            async with asyncio.timeout_at(media_deadline if mode != "none" else None):
                rich = await build_twitter_rich_message(
                    context.bot,
                    database,
                    tweet,
                    sender_quote=sender_quote,
                    hashtags=hashtags,
                    media_mode=mode,
                )
        except TimeoutError:
            logger.info("Twitter media timed out in mode %s", mode)
            continue
        if rich is None:
            continue
        try:
            sent = await context.bot.send_rich_message(
                chat_id=update.effective_chat.id,
                rich_message=rich.message,
                message_thread_id=thread_id,
                reply_parameters=reply_parameters,
                reply_markup=original_link_keyboard(tweet.url),
                **telegram_timeout_kwargs(),
            )
        except BadRequest as exc:
            logger.info("Telegram rejected Twitter Rich Message mode=%s: %s", mode, exc)
            if database is not None and rich.cache_urls:
                try:
                    await database.delete_cached_media(list(rich.cache_urls))
                except Exception:
                    logger.warning("Could not invalidate media cache", exc_info=True)
            if not (
                tweet.media
                or tweet.quoted_tweet
                and tweet.quoted_tweet.media
                or tweet.parent_tweet
                and tweet.parent_tweet.media
            ):
                break
            continue

        await _record_delivery(update, context, sent)
        if database is not None and getattr(sent, "rich_message", None) is not None:
            try:
                await remember_sent_rich_media(database, tweet, sent.rich_message)
            except Exception:
                logger.warning("Не удалось сохранить Telegram file_id из Rich Message", exc_info=True)
        return sent
    return None


def should_reply_in_chat(update: Update, settings: EffectiveSettings) -> bool:
    """Определяет, нужно ли отвечать в этом чате"""
    message = update.message
    if message is None:
        return False
    chat = message.chat

    # В личке всегда отвечаем
    if chat.type == "private":
        return True

    # В группах
    bot_username = update.get_bot().username

    # Если бот упомянут
    message_text = message.text or getattr(message, "caption", None) or ""
    if bot_username and f"@{bot_username}".casefold() in message_text.casefold():
        return True

    # Если включен режим ответов в группах
    if settings.reply_in_groups:
        return True

    return False


def check_whitelist(user_id: int) -> bool:
    """Проверяет whitelist пользователей"""
    return is_user_allowed(user_id)


async def send_tweet_card(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    tweet,
    thread_id: Optional[int] = None,
    user_comment: Optional[str] = None,
    settings: Optional[EffectiveSettings] = None,
):
    """Отправляет карточку твита"""

    if update.effective_chat is None or update.effective_user is None:
        logger.warning("Не удалось отправить твит: нет effective_chat/effective_user")
        return

    hashtags = ""
    enable_hashtags = settings.enable_hashtags if settings else config.ENABLE_HASHTAGS
    if enable_hashtags:
        hashtags = render_hashtags(build_hashtags("twitter", "post", tweet.username))
    try:
        sent = await _try_send_rich_tweet_card(update, context, tweet, thread_id, settings, user_comment, hashtags)
        if sent is not None:
            return True
    except NetworkError as exc:
        # Telegram may already have accepted the message. Do not duplicate it.
        logger.warning("Ambiguous Twitter delivery; no retry: %s", exc)
        return False

    # A server without Rich Message support still leaves an actionable source link.
    sent = await send_text_message(
        update,
        context,
        "⚠️ Не удалось отправить карточку. Публикация доступна по кнопке ниже.",
        thread_id=thread_id,
        reply_markup=original_link_keyboard(tweet.url),
        settings=settings,
    )
    await _record_delivery(update, context, sent)
    return False


async def process_tweet_url(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    original_url: str,
    thread_id: Optional[int] = None,
    user_comment: Optional[str] = None,
    settings: Optional[EffectiveSettings] = None,
):
    """Обрабатывает одну ссылку на твит"""
    normalized_url = normalize_url(original_url)

    if not normalized_url:
        logger.warning(f"Не удалось нормализовать URL: {original_url}")
        return False

    tweet_id = extract_tweet_id(normalized_url)
    username = extract_username(normalized_url)

    if not tweet_id or not username:
        logger.warning(f"Не удалось извлечь данные из URL: {normalized_url}")
        return False

    if update.effective_user is None:
        logger.warning("Не удалось обработать твит: effective_user отсутствует")
        return False

    database = context.application.bot_data.get("database")
    lang_code = await get_translation_language(database if isinstance(database, Database) else None, update)

    # Получаем данные твита
    logger.info(f"Обработка твита: {tweet_id} (язык: {lang_code or 'нет'})")

    try:
        async with asyncio.timeout(60):
            tweet = await fetch_complete_tweet(normalized_url, tweet_id, username, lang_code)
    except Exception:
        logger.exception("Tweet fetch failed tweet_id=%s", tweet_id)
        tweet = None

    if not tweet:
        await send_text_message(
            update,
            context,
            "❌ Не удалось получить публикацию. Откройте оригинал по кнопке ниже.",
            reply_markup=original_link_keyboard(normalized_url),
            thread_id=thread_id,
            settings=settings,
        )
        return False

    # Если перевод не получен, но запрошен
    if lang_code and not tweet.translated_text:
        logger.info("Перевод не получен от источника")

    # Отправляем карточку
    try:
        return await send_tweet_card(update, context, tweet, thread_id, user_comment, settings)
    except Exception as e:
        logger.error("Ошибка при отправке твита: %s", e)
        await send_text_message(
            update,
            context,
            "❌ Не удалось отправить карточку твита.",
            reply_markup=original_link_keyboard(normalized_url),
            thread_id=thread_id,
            settings=settings,
        )
        return False


async def send_media_card(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    card: MediaCard,
    thread_id: int | None,
    settings: EffectiveSettings | None,
    user_comment: str | None,
):
    if update.effective_chat is None:
        return None
    database = context.application.bot_data.get("database")
    quote = build_sender_quote_prefix(update, user_comment, settings)
    tags = render_hashtags(card.hashtags) if (settings.enable_hashtags if settings else config.ENABLE_HASHTAGS) else ""
    pending = [*attachments(card), None]
    refresh = False
    while pending:
        item = pending.pop(0)
        video = None
        if item and item.kind == "video":
            cached = None
            if not refresh and isinstance(database, Database):
                try:
                    cached = await database.get_cached_media(item.key)
                except Exception:
                    logger.warning("Cannot read video cache", exc_info=True)
            video = cached["file_id"] if cached else await clip_upload(item.url)
            if video is None:
                continue
        try:
            sent = await context.bot.send_rich_message(
                chat_id=update.effective_chat.id,
                rich_message=build_article(card, item, quote, tags, video=video),
                message_thread_id=thread_id,
                reply_parameters=get_reply_parameters(update, settings),
                reply_markup=build_card_keyboard(card),
                **telegram_timeout_kwargs(),
            )
        except BadRequest:
            if item is None:
                raise
            if isinstance(video, str):
                refresh = True
                pending.insert(0, item)
                try:
                    await database.delete_cached_media([item.key])
                except Exception:
                    logger.warning("Could not invalidate video cache", exc_info=True)
            logger.info("Telegram rejected %s attachment for %s", item.kind, card.source)
            continue
        await _record_delivery(update, context, sent)
        if item and isinstance(database, Database) and getattr(sent, "rich_message", None):
            try:
                await remember_card_media(database, item.key, item.kind, sent.rich_message)
            except Exception:
                logger.warning("Could not cache delivered article media", exc_info=True)
        return sent
    return None


async def process_media_url(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    link: LinkMatch,
    thread_id: int | None,
    user_comment: str | None,
    settings: EffectiveSettings,
) -> bool:
    name = PROVIDERS[link.source]
    try:
        async with asyncio.timeout(35):
            card = await fetch_media_card(link)
        return await send_media_card(update, context, card, thread_id, settings, user_comment) is not None
    except NetworkError:
        logger.warning("Ambiguous %s delivery, skipping retry", name)
        return False
    except TelegramError:
        error = f"Telegram не смог отправить статью {name}."
    except (ValueError, RuntimeError) as exc:
        logger.info("Metadata unavailable for %s (%s)", name, type(exc).__name__)
        error = (
            "Instagram не отдал ролик. Проверьте, открывается ли он без входа в аккаунт."
            if link.source == "instagram"
            else f"Не удалось получить данные {name}. Проверьте доступность ссылки."
        )
    except Exception:
        logger.exception("Could not prepare %s article", name)
        error = f"Не удалось получить данные {name}."
    await send_text_message(
        update,
        context,
        f"❌ {error}",
        thread_id=thread_id,
        settings=settings,
        reply_markup=original_link_keyboard(link.url),
    )
    return False


async def _send_processing_notice(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    thread_id: int | None,
    links_count: int,
):
    if update.effective_chat is None:
        return None
    text = "⏳ Принял, подготавливаю…" if links_count == 1 else f"⏳ Принял, подготавливаю 1 из {links_count}…"
    try:
        return await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text=text,
            message_thread_id=thread_id,
            **telegram_timeout_kwargs(),
        )
    except TelegramError as exc:
        logger.info("Не удалось отправить статус обработки: %s", exc)
        return None


async def _edit_processing_notice(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    notice,
    text: str,
) -> None:
    if update.effective_chat is None or notice is None:
        return
    try:
        await context.bot.edit_message_text(
            chat_id=update.effective_chat.id,
            message_id=notice.message_id,
            text=text,
            **telegram_timeout_kwargs(),
        )
    except TelegramError:
        logger.debug("Не удалось обновить статус обработки", exc_info=True)


async def _delete_processing_notice(update: Update, context: ContextTypes.DEFAULT_TYPE, notice) -> None:
    if update.effective_chat is None or notice is None:
        return
    try:
        await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=notice.message_id)
    except TelegramError:
        logger.debug("Не удалось удалить статус обработки", exc_info=True)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик текстовых сообщений"""

    if update.message is None or update.effective_user is None or update.effective_chat is None:
        logger.warning("Пропущен update без message/effective_user/effective_chat")
        return

    # Whitelist
    user_id = update.effective_user.id
    if not check_whitelist(user_id):
        logger.warning(f"Пользователь {user_id} не в whitelist")
        return

    # Ищем поддерживаемые ссылки
    message_text = update.message.text or getattr(update.message, "caption", None) or ""
    entities = (
        getattr(update.message, "entities", None)
        if update.message.text
        else getattr(update.message, "caption_entities", None)
    )
    # The Bot API counts UTF-16 units, including two units for most emoji.
    utf16_text = message_text.encode("utf-16-le")
    text_links = (
        (len(utf16_text[: 2 * entity.offset].decode("utf-16-le", errors="ignore")), entity.url)
        for entity in entities or ()
        if entity.type == "text_link" and entity.url
    )
    links = find_supported_links(message_text, text_links=text_links)

    if not links:
        return

    database = context.application.bot_data.get("database")
    database = database if isinstance(database, Database) else None
    await remember_group(database, update)
    settings = await get_effective_settings(database, update)

    # Проверка нужно ли отвечать
    if not should_reply_in_chat(update, settings):
        return

    chat_id = update.effective_chat.id

    thread_id = update.message.message_thread_id if update.message.is_topic_message else None

    total_links_count = len(links)
    if len(links) > config.MAX_LINKS_PER_MESSAGE:
        logger.info(
            "Ограничено число ссылок user_id=%s chat_id=%s: %s -> %s",
            user_id,
            chat_id,
            len(links),
            config.MAX_LINKS_PER_MESSAGE,
        )
        links = links[: config.MAX_LINKS_PER_MESSAGE]
        await send_text_message(
            update,
            context,
            f"ℹ️ За одно сообщение обрабатываю не больше {config.MAX_LINKS_PER_MESSAGE} ссылок.",
            thread_id=thread_id,
            settings=settings,
        )

    # Извлекаем комментарий если есть текст перед первой ссылкой
    user_comment = None
    first_url_pos = links[0].start
    if first_url_pos > 0:
        user_comment = message_text[:first_url_pos].strip()
        # Убираем упоминание бота из комментария
        bot_username = update.get_bot().username
        if bot_username:
            user_comment = re.sub(re.escape(f"@{bot_username}"), "", user_comment, flags=re.IGNORECASE).strip()
        if user_comment:
            logger.info("Найден комментарий пользователя длиной %s символов", len(user_comment))

    notice = await _send_processing_notice(update, context, thread_id, len(links))
    keep_notice = False
    lock = _processing_locks.setdefault((user_id, chat_id), asyncio.Lock())

    try:
        async with lock:
            if not await rate_limiter.wait_until_allowed(user_id, chat_id):
                logger.info("Очередь обработки переполнена user_id=%s chat_id=%s", user_id, chat_id)
                keep_notice = True
                await _edit_processing_notice(
                    update,
                    context,
                    notice,
                    "⚠️ Сейчас слишком много запросов. Повторите через несколько секунд.",
                )
                return

            processed_count = 0
            for idx, link in enumerate(links):
                if idx > 0:
                    await _edit_processing_notice(
                        update,
                        context,
                        notice,
                        f"⏳ Подготавливаю {idx + 1} из {len(links)}…",
                    )

                # Комментарий только для первой найденной ссылки.
                comment = user_comment if idx == 0 else None

                if not await is_provider_enabled(database, link.source):
                    await send_text_message(
                        update,
                        context,
                        f"ℹ️ Источник {link.source} временно отключён владельцем бота.",
                        thread_id=thread_id,
                        settings=settings,
                    )
                    continue

                try:
                    if link.source == "twitter":
                        success = await process_tweet_url(update, context, link.url, thread_id, comment, settings)
                    else:
                        success = await process_media_url(update, context, link, thread_id, comment, settings)
                except Exception:
                    logger.exception("Link processing failed source=%s", link.source)
                    success = False
                    await send_text_message(
                        update,
                        context,
                        "❌ Не удалось обработать ссылку. Откройте оригинал по кнопке ниже.",
                        thread_id=thread_id,
                        settings=settings,
                        reply_markup=original_link_keyboard(link.url),
                    )

                if success:
                    processed_count += 1

            logger.info("Обработано %s из %s ссылок", processed_count, len(links))

            chat = update.effective_chat
            if (
                settings.remove_message_in_groups
                and chat.type in ["group", "supergroup"]
                and update.message.text
                and update.message.message_id
                and processed_count == total_links_count
            ):
                try:
                    await context.bot.delete_message(chat_id=chat.id, message_id=update.message.message_id)
                    logger.info("Удалено сообщение %s в группе %s", update.message.message_id, chat.id)
                except TelegramError as exc:
                    logger.warning("Не удалось удалить сообщение: %s", exc)
    finally:
        if not keep_notice:
            await _delete_processing_notice(update, context, notice)
