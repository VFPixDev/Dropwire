import asyncio
from collections import OrderedDict
from datetime import datetime
from unittest.mock import AsyncMock

import httpx

from src.twitter.loader import fetch_complete_tweet
from src.twitter.models import MediaItem, Tweet


def test_localized_response_cannot_replace_original_media(monkeypatch):
    calls = []

    async def fake_fetch_data(tweet_id, username, language):
        calls.append(language)
        return {"language": language}

    async def fake_fetch_html(tweet_id, username, language):
        return ""

    def fake_parse_api(data, url, *, language):
        if data["language"] == "ru":
            return Tweet(
                display_name="Author",
                username="author",
                url=url,
                text="Localized response",
                date=datetime(2026, 8, 28),
                media=[MediaItem(type="video", url="https://video.twimg.com/720.mp4")],
                translated_text="Перевод",
                source_language="English",
            )
        return Tweet(
            display_name="Author",
            username="author",
            url=url,
            text="Original",
            date=datetime(2026, 8, 28),
            media=[
                MediaItem(type="video", url="https://video.twimg.com/1080.mp4"),
                MediaItem(type="photo", url="https://pbs.twimg.com/one.jpg"),
                MediaItem(type="photo", url="https://pbs.twimg.com/two.jpg"),
            ],
        )

    monkeypatch.setattr("src.twitter.loader.fetch_tweet_data", fake_fetch_data)
    monkeypatch.setattr("src.twitter.loader.fetch_tweet_html", fake_fetch_html)
    monkeypatch.setattr("src.twitter.loader.parse_tweet_api", fake_parse_api)

    tweet = asyncio.run(fetch_complete_tweet("https://x.com/author/status/1", "1", "author", "ru"))

    assert tweet is not None
    assert calls == [None, "ru"]
    assert [item.type for item in tweet.media] == ["video", "photo", "photo"]
    assert tweet.media[0].url.endswith("1080.mp4")
    assert tweet.translated_text == "Перевод"
    assert tweet.source_language == "English"


def test_missing_fx_translations_fall_back_for_body_and_parent(monkeypatch):
    def raw(tweet_id, text, **fields):
        return {"id": tweet_id, "text": text, "lang": "en", "author": {"screen_name": "author"}, **fields}

    quote = raw("2", "Quoted post")
    parent = raw("3", "Parent post")

    async def fetch_data(tweet_id, username, language):
        quoted = {**quote, "translation": {"text": "Цитата", "target_lang": "ru"}} if language else quote
        fields = {"translation": {"text": "Texte principal", "target_lang": "fr"}} if language else {}
        return {"status": raw("1", "Main post", quote=quoted, parent_tweet=parent, **fields)}

    async def translate(client, endpoint, *, params):
        translations = {"Main post": "Основной пост", "Parent post": "Родительский пост"}
        assert params["langpair"] == "en|ru"
        return httpx.Response(
            200,
            request=httpx.Request("GET", endpoint),
            json={"responseStatus": 200, "responseData": {"translatedText": translations[params["q"]]}},
        )

    monkeypatch.setattr("src.twitter.loader.fetch_tweet_data", fetch_data)
    monkeypatch.setattr("src.twitter.loader.fetch_tweet_html", AsyncMock(return_value=None))
    parent_fetch = AsyncMock(return_value=None)
    monkeypatch.setattr("src.twitter.reference_translation.fetch_tweet_data", parent_fetch)
    monkeypatch.setattr("src.twitter.translation_fallback.request_provider", translate)
    monkeypatch.setattr("src.twitter.translation_fallback.config.TWITTER_TRANSLATION_FALLBACK", True)
    monkeypatch.setattr("src.twitter.translation_fallback._cache", OrderedDict())

    tweet = asyncio.run(fetch_complete_tweet("https://x.com/author/status/1", "1", "author", "ru"))

    assert tweet.text == "Main post"
    assert tweet.translated_text == "Основной пост"
    assert tweet.quoted_tweet.translated_text == "Цитата"
    assert tweet.parent_tweet.translated_text == "Родительский пост"
    assert tweet.source_language == tweet.parent_tweet.source_language == "en"
    parent_fetch.assert_awaited_once_with("3", "author", "ru")


def test_disabled_translation_ignores_upstream_language_cache(monkeypatch):
    fetch_data = AsyncMock(
        return_value={"tweet": {"author": {"screen_name": "author"}, "text": "Hello", "translation": {"text": "Привет"}}}
    )
    monkeypatch.setattr("src.twitter.loader.fetch_tweet_data", fetch_data)

    tweet = asyncio.run(fetch_complete_tweet("https://x.com/author/status/1", "1", "author", None))

    assert tweet.text == "Hello"
    assert tweet.translated_text is None
    fetch_data.assert_awaited_once_with("1", "author", None)
