"""Bounded MyMemory fallback for public X post text."""

import asyncio
from collections import OrderedDict
from html import unescape
import logging
import re
from time import monotonic

import httpx

from src.config import config
from src.providers.http import request_provider
from src.twitter.models import QuotedTweet, Tweet
from src.twitter.translate import language_code, valid_translation

logger = logging.getLogger(__name__)
ENDPOINT = "https://api.mymemory.translated.net/get"
CHUNK_BYTES = 500
MAX_CHUNKS = 8
TIMEOUT_SECONDS = 2.5
CACHE_SIZE = 256
CACHE_SECONDS = 3600
PROTECTED_TEXT = re.compile(r"(https?://\S+|(?<!\w)[@#]\w+|\n+)", re.IGNORECASE)
_cache: OrderedDict[tuple[str, str, str], tuple[float, str, str | None]] = OrderedDict()


def translation_needed(item: Tweet | QuotedTweet, target: str) -> bool:
    return (
        language_code(item.language) != target
        and not valid_translation(item.translated_text)
        and any(char.isalpha() for char in PROTECTED_TEXT.sub("", item.text))
    )


async def translate_missing_text(item: Tweet | QuotedTweet, target: str) -> None:
    if not config.TWITTER_TRANSLATION_FALLBACK or not translation_needed(item, target):
        return

    source = language_code(item.language) or "autodetect"
    key = (item.text, source, target)
    cached = _cache.get(key)
    if cached is not None and cached[0] > monotonic():
        _cache.move_to_end(key)
        _, item.translated_text, item.source_language = cached
        return

    if len(item.text.encode("utf-8")) > CHUNK_BYTES * MAX_CHUNKS:
        return
    parts = _translation_parts(item.text)
    if not parts or sum(translatable for _, translatable in parts) > MAX_CHUNKS:
        return

    translated_parts = []
    detected_sources: set[str] = set()
    pair = f"{source}|{'zh-CN' if target == 'zh' else target}"
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS), httpx.AsyncClient() as client:
            for part, translatable in parts:
                if not translatable:
                    translated_parts.append(part)
                    continue
                result = await _translate_part(client, part, pair)
                if result is None:
                    return
                translated, detected = result
                translated_parts.append(translated)
                if detected:
                    detected_sources.add(detected)
    except (TimeoutError, httpx.HTTPError, ValueError) as exc:
        logger.info("Twitter translation fallback failed language=%s error=%s", target, type(exc).__name__)
        return

    translated = "".join(translated_parts).strip()
    if translated == item.text.strip() or detected_sources == {target}:
        return
    source_language = source if source != "autodetect" else None
    if source_language is None and len(detected_sources) == 1:
        source_language = next(iter(detected_sources))
    item.translated_text = translated
    item.source_language = source_language
    _cache[key] = (monotonic() + CACHE_SECONDS, translated, source_language)
    _cache.move_to_end(key)
    if len(_cache) > CACHE_SIZE:
        _cache.popitem(last=False)


def _translation_parts(text: str) -> list[tuple[str, bool]]:
    parts = []
    for index, part in enumerate(PROTECTED_TEXT.split(text)):
        if index % 2:
            parts.append((part, False))
            continue

        while part:
            # Leave whitespace outside requests so paragraphs and chunk boundaries survive.
            prefix = part[: len(part) - len(part.lstrip())]
            if prefix:
                parts.append((prefix, False))
            part = part.lstrip()
            if not part:
                break
            encoded = part.encode("utf-8")
            if len(encoded) <= CHUNK_BYTES:
                chunk = part.rstrip()
            else:
                limit = len(encoded[:CHUNK_BYTES].decode("utf-8", errors="ignore"))
                boundary = next((i for i in range(limit, 0, -1) if part[i].isspace()), limit)
                chunk = part[:boundary].rstrip()
            parts.append((chunk, any(char.isalpha() for char in chunk)))
            part = part[len(chunk) :]
    return parts


async def _translate_part(client: httpx.AsyncClient, text: str, pair: str) -> tuple[str, str | None] | None:
    response = await request_provider(client, ENDPOINT, params={"q": text, "langpair": pair})
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or str(data.get("responseStatus")) != "200" or data.get("quotaFinished"):
        logger.info("MyMemory rejected a Twitter translation request")
        return None
    result = data.get("responseData")
    if not isinstance(result, dict):
        return None
    translated = result.get("translatedText")
    translated = valid_translation(unescape(translated)) if isinstance(translated, str) else None
    if not translated or translated.casefold().startswith("mymemory warning:"):
        return None
    detected = result.get("detectedLanguage") or data.get("detectedLanguage")
    return translated, language_code(detected) if isinstance(detected, str) else None
