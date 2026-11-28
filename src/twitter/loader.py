"""Load a complete tweet while keeping localization metadata separate."""

from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext

from src.twitter.fetcher import fetch_tweet_data, fetch_tweet_html
from src.twitter.models import Tweet
from src.twitter.parser import parse_tweet_html
from src.twitter.parser_api import parse_tweet_api
from src.twitter.reference_translation import hydrate_reference_translations
from src.twitter.translate import copy_translation, language_code, valid_translation
from src.twitter.translation_fallback import translate_missing_text

logger = logging.getLogger(__name__)
FX_TRANSLATION_TIMEOUT_SECONDS = 2.5


async def fetch_complete_tweet(
    normalized_url: str,
    tweet_id: str,
    username: str,
    language: str | None,
) -> Tweet | None:
    if language:
        original, localized = await asyncio.gather(
            _safe_fetch_version(normalized_url, tweet_id, username, None),
            _safe_fetch_version(normalized_url, tweet_id, username, language),
        )
    else:
        original = await _safe_fetch_version(normalized_url, tweet_id, username, None)
        localized = None

    if original is not None:
        for item in (original, original.quoted_tweet, original.parent_tweet):
            if item is not None:
                item.translated_text = item.source_language = None
    else:
        original = localized
    if original is None or not language:
        return original

    if localized is not None and localized is not original:
        copy_translation(original, localized)

    await asyncio.gather(
        translate_missing_text(original, language),
        hydrate_reference_translations(original, language, localized),
    )
    return original


async def _safe_fetch_version(normalized_url: str, tweet_id: str, username: str, language: str | None) -> Tweet | None:
    try:
        return await _fetch_version(normalized_url, tweet_id, username, language)
    except Exception:
        logger.warning("Could not load tweet version tweet_id=%s language=%s", tweet_id, language, exc_info=True)
        return None


async def _fetch_version(
    normalized_url: str,
    tweet_id: str,
    username: str,
    language: str | None,
) -> Tweet | None:
    tweet = None
    budget = asyncio.timeout(FX_TRANSLATION_TIMEOUT_SECONDS) if language else nullcontext()
    try:
        async with budget:
            data = await fetch_tweet_data(tweet_id, username, language)
            tweet = parse_tweet_api(data, normalized_url, language=language) if data else None
            if tweet is not None and (
                not language or valid_translation(tweet.translated_text) or language_code(tweet.language) == language
            ):
                return tweet

            html = await fetch_tweet_html(tweet_id, username, language)
            html_tweet = parse_tweet_html(html, normalized_url) if html else None
            if tweet is None:
                return html_tweet
            if html_tweet is not None:
                copy_translation(tweet, html_tweet)
    except TimeoutError:
        if not language:
            raise
        logger.info("FxTwitter translation timed out tweet_id=%s language=%s", tweet_id, language)
    return tweet
