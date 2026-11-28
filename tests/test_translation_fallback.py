import asyncio
from collections import OrderedDict
from unittest.mock import AsyncMock

import httpx
import pytest

from src.twitter.models import QuotedTweet
from src.twitter.translation_fallback import CHUNK_BYTES, translate_missing_text


@pytest.fixture(autouse=True)
def isolated_fallback(monkeypatch):
    monkeypatch.setattr("src.twitter.translation_fallback._cache", OrderedDict())
    monkeypatch.setattr("src.twitter.translation_fallback.config.TWITTER_TRANSLATION_FALLBACK", True)


def test_fallback_preserves_links_and_uses_bounded_utf8_chunks(monkeypatch):
    seen = []

    async def request(client, url, *, params):
        text = params["q"]
        assert len(text.encode("utf-8")) <= CHUNK_BYTES
        assert params["langpair"] == "autodetect|en"
        seen.append(text)
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={"responseStatus": 200, "responseData": {"translatedText": "Hello", "detectedLanguage": "ru"}},
        )

    monkeypatch.setattr("src.twitter.translation_fallback.request_provider", request)
    text = "привет " * 49 + "\n\n@user https://t.co/link #tag"
    ref = QuotedTweet("Author", "author", "https://x.com/author/status/2", text)
    asyncio.run(translate_missing_text(ref, "en"))
    again = QuotedTweet("Author", "author", ref.url, text)
    asyncio.run(translate_missing_text(again, "en"))

    assert len(seen) == 2
    assert ref.translated_text == again.translated_text == "Hello Hello \n\n@user https://t.co/link #tag"
    assert ref.source_language == "ru"


def test_fallback_ignores_quota_errors_and_already_target_language(monkeypatch):
    async def request(client, url, **kwargs):
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={"responseStatus": 200, "quotaFinished": True, "responseData": {"translatedText": "Quota reached"}},
        )

    fetch = AsyncMock(side_effect=request)
    monkeypatch.setattr("src.twitter.translation_fallback.request_provider", fetch)
    ref = QuotedTweet("Author", "author", "https://x.com/author/status/2", "Hello", language="en-US")
    asyncio.run(translate_missing_text(ref, "en"))
    fetch.assert_not_awaited()
    asyncio.run(translate_missing_text(ref, "ru"))
    fetch.assert_awaited_once()
    assert ref.translated_text is None
    assert ref.source_language is None
