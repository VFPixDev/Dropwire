import asyncio
from datetime import datetime
from types import SimpleNamespace

from aiogram.types import (
    InlineQueryResultArticle,
    InputRichMessageContent,
    User,
)

from src.handlers.inline import (
    _build_inline_result,
    _build_status_result,
    _build_rich_twitter_result,
)
from src.models.media_card import Button, MediaCard
from src.providers.link_router import LinkMatch
from src.services.settings import EffectiveSettings
from src.services.database import Database
from src.twitter.models import MediaItem, QuotedTweet, Tweet


def _settings(**overrides) -> EffectiveSettings:
    values = {
        "reply_in_groups": True,
        "remove_message_in_groups": False,
        "reply_to_message": False,
        "enable_hashtags": True,
        "include_sender_quote": True,
        "sender_quote_mode": "username",
    }
    values.update(overrides)
    return EffectiveSettings(**values)


def test_inline_rich_article_preserves_sender_and_url_only_buttons(monkeypatch):
    link = LinkMatch("youtube", "https://youtu.be/dQw4w9WgXcQ", 0)
    card = MediaCard(
        source="youtube",
        media_type="video",
        original_url=link.url,
        title="Video",
        thumbnail_url="https://example.com/thumb.jpg",
        buttons=[
            Button("Open", url=link.url),
            Button("Download", callback_data="download:youtube:dQw4w9WgXcQ"),
        ],
    )

    async def fetch(link):
        return card

    monkeypatch.setattr("src.handlers.inline.fetch_media_card", fetch)
    user = User(id=123, first_name="Alice", is_bot=False, username="alice")
    built = asyncio.run(
        _build_inline_result(SimpleNamespace(get_bot=lambda: None), None, link, _settings(), user, "look")
    )
    for result in (built.primary, built.fallback):
        assert isinstance(result, InlineQueryResultArticle)
        assert isinstance(result.input_message_content, InputRichMessageContent)
        assert "<blockquote>@alice: look</blockquote>" in result.input_message_content.rich_message.html
        assert result.reply_markup.inline_keyboard[0][0].url == link.url
        assert len(result.reply_markup.inline_keyboard) == 1


def test_rich_inline_collage_supports_quote_media_without_outer_media(tmp_path):
    async def run():
        database = Database(str(tmp_path / "dropwire.sqlite3"))
        await database.connect()
        await database.init_schema()
        try:
            urls = [
                "https://pbs.twimg.com/media/quote-one.jpg",
                "https://pbs.twimg.com/media/quote-two.jpg",
            ]
            for index, url in enumerate(urls):
                await database.upsert_cached_media(url, "photo", f"file-{index}", width=1200, height=800)

            link = LinkMatch("twitter", "https://x.com/outer/status/11", 0)
            tweet = Tweet(
                display_name="Outer",
                username="outer",
                url=link.url,
                text="Reply",
                date=datetime(2026, 8, 27),
                quoted_tweet=QuotedTweet(
                    display_name="Quoted",
                    username="quoted",
                    url="https://x.com/quoted/status/10",
                    text="Original",
                    media=[MediaItem(type="photo", url=url) for url in urls],
                ),
            )
            update = SimpleNamespace(get_bot=lambda: None)
            built = await _build_rich_twitter_result(
                update,
                database,
                link,
                tweet,
                "Outer (@outer)",
                "Reply",
                "Text above media",
                urls[0],
                None,
            )

            assert built is not None
            rich = built.primary.input_message_content.rich_message
            assert rich.blocks is None
            assert "<blockquote><p>Quoted (" in rich.html
            assert '<tg-collage><img src="tg://photo?id=m0"/><img src="tg://photo?id=m1"/></tg-collage>' in rich.html
            assert [attachment.media.media for attachment in rich.media] == ["file-0", "file-1"]
        finally:
            await database.close()

    asyncio.run(run())


def test_rich_inline_collage_combines_cached_video_and_photos(tmp_path):
    async def run():
        database = Database(str(tmp_path / "dropwire.sqlite3"))
        await database.connect()
        await database.init_schema()
        try:
            video_url = "https://video.twimg.com/amplify_video/example/vid/avc1/1080x1920/video.mp4"
            photo_urls = [
                "https://pbs.twimg.com/media/one.jpg?name=orig",
                "https://pbs.twimg.com/media/two.jpg?name=orig",
            ]
            await database.upsert_cached_media(video_url, "video", "video-file", width=1080, height=1920, duration=74)
            for index, url in enumerate(photo_urls):
                await database.upsert_cached_media(url, "photo", f"photo-file-{index}", width=1206, height=882)

            link = LinkMatch("twitter", "https://x.com/mixed/status/3", 0)
            tweet = Tweet(
                display_name="Mixed",
                username="mixed",
                url=link.url,
                text="Video and two photos",
                date=datetime(2026, 8, 27, 7, 47),
                media=[
                    MediaItem(type="video", url=video_url, width=1080, height=1920, duration=74),
                    *(MediaItem(type="photo", url=url, width=1206, height=882) for url in photo_urls),
                ],
            )
            built = await _build_rich_twitter_result(
                SimpleNamespace(get_bot=lambda: None),
                database,
                link,
                tweet,
                "Mixed (@mixed)",
                "Video and two photos",
                "Video and two photos",
                photo_urls[0],
                None,
            )

            assert built is not None
            rich = built.primary.input_message_content.rich_message
            assert rich.blocks is None
            assert (
                '<tg-collage><video src="tg://video?id=m0"></video>'
                '<img src="tg://photo?id=m1"/><img src="tg://photo?id=m2"/></tg-collage>'
            ) in rich.html
            assert [attachment.media.media for attachment in rich.media] == [
                "video-file",
                "photo-file-0",
                "photo-file-1",
            ]
        finally:
            await database.close()

    asyncio.run(run())


def test_inline_status_is_compact_article():
    link = LinkMatch("twitter", "https://x.com/example/status/123", 0)

    built = _build_status_result(link, "Подготавливаю", "Подождите несколько секунд")

    assert isinstance(built.primary, InlineQueryResultArticle)
    assert built.primary is built.fallback
    assert built.primary.title == "Подготавливаю"
    assert built.primary.description == "Подождите несколько секунд"
    assert built.primary.reply_markup.inline_keyboard[0][0].url == link.url
