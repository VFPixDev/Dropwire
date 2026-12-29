import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import AnswerInlineQuery, SendRichMessage
from aiogram.types import InputRichBlockPhoto, InputRichBlockVideo, InputRichMessageContent, User

from src.handlers import inline, messages
from src.models.media_card import Button, MediaCard
from src.providers import clips, youtube
from src.providers.link_router import LinkMatch, detect_source, find_supported_links
from src.providers.media_urls import trusted_media_url
from src.providers.oembed import OEmbedData
from src.providers.short_urls import parse_clip
from src.rendering.media_rich import attachments, build_article, format_metadata
from src.services.database import Database
from src.services.settings import PRIVATE_SETTINGS

REEL = "https://www.instagram.com/reel/Chunk8-jurw/"
TIKTOK = "https://www.tiktok.com/@scout2015/video/6718335390845095173"
SHORTS = "https://www.youtube.com/shorts/dQw4w9WgXcQ"


@pytest.mark.parametrize(
    "url,source",
    [
        (TIKTOK + "?is_copy_url=1", "tiktok"),
        ("https://vt.tiktok.com/AbCD123/", "tiktok"),
        ("https://vm.tiktok.com/AbCD123/", "tiktok"),
        ("https://www.tiktok.com/t/AbCD123/", "tiktok"),
        (REEL + "?igsh=c", "instagram"),
        ("https://instagram.com/reels/ABC12-3/", "instagram"),
        ("https://www.instagram.com/user/reel/ABC12-3/", "instagram"),
        (SHORTS + "?si=abc", "youtube"),
        ("https://www.tiktok.com/@user", None),
        ("https://instagram.com/stories/abcde/", None),
        ("https://instagram.com.evil.example/reel/abcde", None),
        ("https://user@vm.tiktok.com/abcd", None),
        ("https://vm.tiktok.com:123/abcde", None),
        ("https://youtube.com/shorts/dQw4w9WgXcQ/more", None),
    ],
)
def test_clip_routes(url, source):
    assert detect_source(url) == source


def test_canonical_reels_and_shorts_are_deduplicated_in_order():
    links = find_supported_links(
        f"{REEL} {SHORTS} {TIKTOK} https://instagram.com/reels/Chunk8-jurw https://youtu.be/dQw4w9WgXcQ"
    )
    assert [link.url for link in links] == [REEL, SHORTS, TIKTOK]


@pytest.mark.parametrize("target", [REEL, TIKTOK, "https://bad.example/reel/Chunk8-jurw/", "http://localhost/"])
def test_share_redirect_stays_on_same_provider(monkeypatch, target):
    share = parse_clip("https://www.instagram.com/share/reel/Code123/?igsh=abc")
    assert share.short
    requests = []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(302, headers={"location": target})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(clips.httpx, "AsyncClient", lambda **kw: client)
    if target == REEL:
        assert asyncio.run(clips._resolve(share)).url == REEL
    else:
        with pytest.raises(ValueError):
            asyncio.run(clips._resolve(share))
    assert requests == [share.url]


@pytest.mark.parametrize(
    "url,host,source", [(REEL, "scontent.cdninstagram.com", "instagram"), (TIKTOK, "v19.tiktok.com", "tiktok")]
)
def test_clip_metadata_and_video_delivery(monkeypatch, url, host, source):
    data = {
        "url": f"https://{host}/video.mp4?token=short",
        "thumbnail": f"https://{host}/cover.jpg",
        "duration": 12,
        "description": "First line\n<Second>",
        "ext": "mp4",
        "protocol": "https",
        "channel": "Creator",
        "uploader": "artist",
        "view_count": 1234,
    }
    mock = AsyncMock(return_value=data)
    monkeypatch.setattr(clips, "_extract", mock)
    card = asyncio.run(clips.fetch_clip_card(url + "?tracking=yes"))
    mock.assert_awaited_once_with(url)
    assert card.source == source and card.original_url == url
    assert card.title == "First line" and card.text == "<Second>"
    assert card.duration_text == "0:12" and card.stats.views == 1234
    video, photo = attachments(card)
    assert "token=" not in video.key
    assert isinstance(build_article(card, video, "", "").blocks[0], InputRichBlockVideo)
    assert isinstance(build_article(card, photo, "", "").blocks[0], InputRichBlockPhoto)
    data["filesize"] = 100 * 1024 * 1024
    assert asyncio.run(clips.fetch_clip_card(url)).video_url is None


@pytest.mark.parametrize(
    "bad",
    [
        "https://i.scdn.co.evil.example/foo",
        "https://user@i.scdn.co/bar",
        "https://i.scdn.co:444/file",
        "file:///tmp/cover",
        "http://i.scdn.co/image",
    ],
)
def test_invalid_artwork_never_reaches_telegram(bad):
    assert trusted_media_url("spotify", bad) is None


@pytest.mark.parametrize(
    "source,url,cover",
    [
        ("spotify", "https://open.spotify.com/track/xyz", "https://i.scdn.co/image/abc"),
        ("soundcloud", "https://soundcloud.com/artist/song", "https://i1.sndcdn.com/art.jpg"),
    ],
)
def test_music_uses_rich_articles_even_without_cache(monkeypatch, source, url, cover):
    card = MediaCard(
        source,
        "music",
        url,
        title="A < B & C",
        author_name="A & B",
        thumbnail_url=cover,
        buttons=[Button("Open", url=url)],
        hashtags=["#music"],
    )
    mock = AsyncMock(return_value=card)
    monkeypatch.setattr(inline, "fetch_media_card", mock)
    update = SimpleNamespace(get_bot=lambda: None)
    user = User(id=42, first_name="User", is_bot=False)
    result = asyncio.run(
        inline._build_inline_result(update, None, LinkMatch(source, url, 0), PRIVATE_SETTINGS, user, None)
    )
    for article in [result.primary, result.fallback]:
        assert isinstance(article.input_message_content, InputRichMessageContent)
        html = article.input_message_content.rich_message.html
        assert "<b>A &lt; B &amp; C</b>" in html and "A &amp; B" in html
        assert "#music" not in html and "<footer>" in html
    assert result.primary.thumbnail_url == cover and result.fallback.thumbnail_url is None
    assert card.hashtags == ["#music"]


def test_shorts_without_api_key(monkeypatch):
    monkeypatch.setattr(youtube.config, "YOUTUBE_API_KEY", "")
    monkeypatch.setattr(youtube.config, "WEB_BASE_URL", "")
    monkeypatch.setattr(youtube, "fetch_oembed", AsyncMock(return_value=OEmbedData("Title", None, "A", None, None)))
    card = asyncio.run(youtube.fetch_youtube_card(SHORTS + "?si=abc"))
    assert card.original_url == SHORTS and card.media_type == "shorts"
    assert card.hashtags == ["#youtube", "#shorts", "#a"]
    assert format_metadata(card) == "YouTube Shorts"
    assert len(card.buttons) == 1 and card.buttons[0].url == SHORTS


def test_network_timeout_never_retries_with_lighter_article():
    send = AsyncMock(
        side_effect=TelegramNetworkError(SendRichMessage(chat_id=42, rich_message={"blocks": []}), "timeout")
    )
    context = SimpleNamespace(bot=SimpleNamespace(send_rich_message=send), application=SimpleNamespace(bot_data={}))
    card = MediaCard("instagram", "reels", REEL, video_url="https://video.cdninstagram.com/file.mp4")
    update = SimpleNamespace(effective_chat=SimpleNamespace(id=42))
    with pytest.raises(TelegramNetworkError):
        asyncio.run(messages.send_media_card(update, context, card, None, PRIVATE_SETTINGS, None))
    send.assert_awaited_once()


def test_expired_inline_query_is_not_retried():
    error = TelegramBadRequest(AnswerInlineQuery(inline_query_id="x", results=[]), "query is too old")
    query = SimpleNamespace(answer=AsyncMock(side_effect=error))
    asyncio.run(inline._answer_inline(query, []))
    query.answer.assert_awaited_once()


def test_inline_retries_share_one_load_even_after_timeout(monkeypatch):
    async def run():
        event = asyncio.Event()

        async def fetch(link):
            await event.wait()
            return MediaCard(link.source, "reels", link.url)

        mock = AsyncMock(side_effect=fetch)
        monkeypatch.setattr(inline, "fetch_media_card", mock)
        link = LinkMatch("instagram", REEL, 0)
        first = asyncio.create_task(inline._fetch_article(link))
        await asyncio.sleep(0)
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        event.set()
        assert (await inline._fetch_article(link)).original_url == REEL
        assert (await inline._fetch_article(link)).original_url == REEL
        mock.assert_awaited_once()

    asyncio.run(run())


def test_cache_retention_only_removes_expired_media(tmp_path):
    async def run():
        db = Database(str(tmp_path / "data.sqlite3"))
        await db.connect()
        try:
            await db.init_schema()
            await db.upsert_cached_media("old", "photo", "1")
            await db.conn.execute("UPDATE media_cache SET cached_at='2001-01-01'")
            await db.upsert_cached_media("new", "photo", "2")
            assert await db.prune_media_cache() == 1
            assert await db.get_cached_media("old") is None
            assert (await db.get_cached_media("new"))["file_id"] == "2"
        finally:
            await db.close()

    asyncio.run(run())


def test_tiktok_upload_is_bounded_and_only_accepts_mp4(monkeypatch):
    from contextlib import asynccontextmanager

    monkeypatch.setattr(clips.config, "MAX_MEDIA_MB", 1)
    mp4 = b"\x00\x00\x00\x20ftyp" + b"video"

    async def run():
        for data, valid in ((mp4, True), (b"<html>error", False), (mp4 + b"0" * 1024**2, False)):

            @asynccontextmanager
            async def extractor(url, *args, content=data):
                assert url == TIKTOK
                assert args[args.index("--max-filesize") + 1] == "1048576"
                stream = asyncio.StreamReader()
                stream.feed_data(content)
                stream.feed_eof()
                yield SimpleNamespace(stdout=stream, wait=AsyncMock(return_value=0))

            monkeypatch.setattr(clips, "_extractor", extractor)
            result = await clips.tiktok_upload(TIKTOK)
            assert (result is not None) is valid
            if valid:
                assert result.data == data
        assert await clips.tiktok_upload(REEL) is None

    asyncio.run(run())


def test_tiktok_inline_video_uses_stable_key_and_cleans_up(tmp_path, monkeypatch):
    from aiogram.types import BufferedInputFile
    from src.rendering.media_rich import inline_attachment, build_inline_article

    async def run():
        db = Database(str(tmp_path / "data.sqlite3"))
        await db.connect()
        try:
            await db.init_schema()
            await db.set_setting("global", 0, "inline_cache_chat_id", "-1001")
            mock = AsyncMock(return_value=BufferedInputFile(b"test", filename="clip.mp4"))
            monkeypatch.setattr("src.services.media_cache.tiktok_upload", mock)
            sent = SimpleNamespace(message_id=15, video=SimpleNamespace(file_id="telegram-id"))
            bot = SimpleNamespace(send_video=AsyncMock(return_value=sent), delete_message=AsyncMock())
            for token in ("one", "two"):
                card = MediaCard(
                    "tiktok", "tiktok", TIKTOK, video_url=f"https://v19.tiktok.com/media.mp4?token={token}"
                )
                media, keys = await inline_attachment(bot, db, card)
                assert keys == ("video:" + TIKTOK,)
                assert media.media.media == "telegram-id"
                assert "tg://video?id=cover" in build_inline_article(card, media, "", "").html
                assert await db.get_cached_media(card.video_url) is None
            bot.send_video.assert_awaited_once()
            bot.delete_message.assert_awaited_once_with(chat_id=-1001, message_id=15)
            mock.assert_awaited_once_with(TIKTOK)
        finally:
            await db.close()

    asyncio.run(run())


def test_quota_error_preserves_shorts_via_oembed(monkeypatch):
    monkeypatch.setattr(youtube.config, "YOUTUBE_API_KEY", "dummy")
    monkeypatch.setattr(youtube.config, "WEB_BASE_URL", "https://example.com")
    monkeypatch.setattr(youtube, "request_provider", AsyncMock(return_value=httpx.Response(403)))
    monkeypatch.setattr(youtube, "fetch_oembed", AsyncMock(return_value=OEmbedData("Title", None, "A", None, None)))
    card = asyncio.run(youtube.fetch_youtube_card(SHORTS))
    assert card.buttons[0].url == SHORTS
    assert card.buttons[1].callback_data == "download:youtube:dQw4w9WgXcQ"
