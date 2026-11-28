"""Translation hydration for quoted and parent tweets."""

import asyncio
import logging

from src.twitter.fetcher import fetch_tweet_data
from src.twitter.models import QuotedTweet, Tweet
from src.twitter.normalize import extract_tweet_id
from src.twitter.parser_api import parse_tweet_api
from src.twitter.translate import copy_translation
from src.twitter.translation_fallback import translation_needed, translate_missing_text

logger = logging.getLogger(__name__)
FX_REFERENCE_TIMEOUT_SECONDS = 1.5


async def hydrate_reference_translations(tweet: Tweet, language: str, localized: Tweet | None = None) -> None:
    localized_refs: dict[str, QuotedTweet] = {}
    if localized is not None and localized is not tweet:
        for reference in (localized.quoted_tweet, localized.parent_tweet):
            if reference is not None and (tweet_id := _reference_id(reference)):
                localized_refs[tweet_id] = reference

    references: dict[str, list[QuotedTweet]] = {}
    for reference in (tweet.quoted_tweet, tweet.parent_tweet):
        if reference is not None:
            key = _reference_id(reference) or reference.url
            references.setdefault(key, []).append(reference)

    await asyncio.gather(
        *(_hydrate_references(group, language, localized_refs.get(key)) for key, group in references.items())
    )


async def _hydrate_references(group: list[QuotedTweet], language: str, localized: QuotedTweet | None) -> None:
    primary = group[0]
    if localized is not None:
        for reference in group:
            copy_translation(reference, localized)

    if translation_needed(primary, language) or (not primary.text and not primary.media and not primary.translated_text):
        tweet_id = _reference_id(primary)
        if tweet_id:
            try:
                async with asyncio.timeout(FX_REFERENCE_TIMEOUT_SECONDS):
                    data = await fetch_tweet_data(tweet_id, primary.username, language)
                result = parse_tweet_api(data, primary.url, language=language) if data else None
                if result is not None:
                    if not primary.text:
                        primary.text = result.text
                    copy_translation(primary, result)
            except Exception as exc:
                logger.info(
                    "Could not load FxTwitter reference translation tweet_id=%s error=%s", tweet_id, type(exc).__name__
                )
        await translate_missing_text(primary, language)

    for reference in group[1:]:
        copy_translation(reference, primary)


def _reference_id(reference: QuotedTweet) -> str | None:
    return reference.tweet_id or extract_tweet_id(reference.url)
