import asyncio
from array import array
from pathlib import Path
from random import Random
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import AnswerInlineQuery, SendRichMessage
from aiogram.types import BufferedInputFile, InputRichBlockPhoto, InputRichBlockVideo, InputRichMessageContent, User

from src.handlers import inline, messages
from src.media.clip_video import _matching_delay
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
    assert video.url == url and video.key == "video:v2:" + url
    assert isinstance(build_article(card, video, "", "", video="telegram-id").blocks[0], InputRichBlockVideo)
    assert isinstance(build_article(card, photo, "", "").blocks[0], InputRichBlockPhoto)
    data["duration"] = clips.config.MAX_VIDEO_DURATION_MINUTES * 60 + 1
    assert attachments(asyncio.run(clips.fetch_clip_card(url))) == [photo]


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


def test_network_timeout_never_retries_with_lighter_article(monkeypatch):
    send = AsyncMock(
        side_effect=TelegramNetworkError(SendRichMessage(chat_id=42, rich_message={"blocks": []}), "timeout")
    )
    context = SimpleNamespace(bot=SimpleNamespace(send_rich_message=send), application=SimpleNamespace(bot_data={}))
    card = MediaCard("instagram", "reels", REEL)
    monkeypatch.setattr(messages, "clip_upload", AsyncMock(return_value=BufferedInputFile(b"clip", filename="a.mp4")))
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


@pytest.mark.parametrize("url", [SHORTS, TIKTOK, REEL])
def test_clip_download_is_bounded_and_temporary(monkeypatch, url):
    from contextlib import asynccontextmanager

    monkeypatch.setattr(clips.config, "MAX_MEDIA_MB", 1)
    monkeypatch.setattr(clips.config, "COMPRESS_MEDIA", True)
    paths = []

    @asynccontextmanager
    async def extractor(requested, *args):
        assert requested == url
        assert args[args.index("--max-filesize") + 1] == "2097152"
        if url == SHORTS:
            assert "181" in args[args.index("--match-filter") + 1]
            assert "+ba" in args[args.index("--format") + 1]
        path = Path(args[args.index("--output") + 1].replace("%(ext)s", "mp4"))
        paths.append(path)
        path.write_bytes(b"input")
        yield SimpleNamespace(wait=AsyncMock(return_value=0))

    prepare = AsyncMock(return_value=b"converted")
    monkeypatch.setattr(clips, "_extractor", extractor)
    monkeypatch.setattr(clips, "prepare_clip", prepare)
    result = asyncio.run(clips.clip_upload(url))
    assert result.data == b"converted"
    assert prepare.await_args.args[1] == 1024**2
    assert prepare.await_args.kwargs["tiktok"] == (url == TIKTOK)
    assert not paths[0].parent.exists()


@pytest.mark.parametrize(
    "url",
    [
        "https://youtu.be/dQw4w9WgXcQ",
        "https://vt.tiktok.com/AbCD123/",
        "file:///tmp/x",
        REEL + "?foo=bar",
        SHORTS.replace("youtube.com", "youtube.com.evil.example"),
    ],
)
def test_only_canonical_permalinks_are_downloaded(monkeypatch, url):
    mock = AsyncMock()
    monkeypatch.setattr(clips, "_extractor", mock)
    assert asyncio.run(clips.clip_upload(url)) is None
    mock.assert_not_called()


def test_match_soundtrack_delay_and_reject_wrong_music_or_missing_speech():
    rng = Random(42)
    original = array("h", (rng.randrange(-1000, 1000) for _ in range(5000)))
    shifted = array("h", [0] * 50) + original
    assert _matching_delay(original, shifted) == 50
    assert _matching_delay(shifted, original) == -50
    assert _matching_delay(original, original[:2500]) is None
    assert _matching_delay(original, original[::-1]) is None
    shifted[3850:4100] = array("h", [0] * 250)
    assert _matching_delay(original, shifted) is None
    assert _matching_delay(array("h", [0] * 2000), array("h", [0] * 2000)) is None


def test_restricted_reel_keeps_public_preview_and_explains_limit(monkeypatch):
    monkeypatch.setattr(clips, "_extract", AsyncMock(side_effect=ValueError("restricted")))

    def handler(request):
        assert str(request.url) == REEL
        return httpx.Response(
            200,
            text=f'<head><meta property="og:url" content="{REEL}">'
            '<meta property="og:title" content="Original &amp; public">'
            '<meta property="og:image" content="https://scontent.cdninstagram.com/cover.jpg"></head>',
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(clips.httpx, "AsyncClient", lambda **kw: client)
    card = asyncio.run(clips.fetch_clip_card(REEL))
    assert card.title == "Original & public"
    (photo,) = attachments(card)
    assert photo.kind == "photo"
    assert "без входа" in card.video_notice
    assert card.video_notice in str(build_article(card, photo, "", ""))
    assert card.buttons[0].url == REEL


@pytest.mark.parametrize(
    "source,kind,url", [("tiktok", "tiktok", TIKTOK), ("youtube", "shorts", SHORTS), ("instagram", "reels", REEL)]
)
def test_send_video_before_cover_and_refresh_rejected_cache(tmp_path, monkeypatch, source, kind, url):
    async def run():
        db = Database(str(tmp_path / "data.sqlite3"))
        await db.connect()
        try:
            await db.init_schema()
            await db.upsert_cached_media("video:" + url, "video", "old-sound")
            await db.upsert_cached_media("video:v2:" + url, "video", "stale")
            upload = BufferedInputFile(b"fresh", filename="clip.mp4")
            download = AsyncMock(return_value=upload)
            monkeypatch.setattr(messages, "clip_upload", download)
            bad = TelegramBadRequest(SendRichMessage(chat_id=42, rich_message={"blocks": []}), "wrong file id")
            delivered = SimpleNamespace(
                rich_message=SimpleNamespace(blocks=[SimpleNamespace(video=SimpleNamespace(file_id="fresh"))])
            )
            send = AsyncMock(side_effect=[bad, delivered, delivered])
            update = SimpleNamespace(effective_chat=SimpleNamespace(id=42), effective_user=None, message=None)
            context = SimpleNamespace(
                bot=SimpleNamespace(send_rich_message=send), application=SimpleNamespace(bot_data={"database": db})
            )
            card = MediaCard(
                source, kind, url, title="Video", thumbnail_url="https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"
            )
            for _ in range(2):
                await messages.send_media_card(update, context, card, None, PRIVATE_SETTINGS, None)
            assert [call.kwargs["rich_message"].blocks[0].video.media for call in send.await_args_list] == [
                "stale",
                upload,
                "fresh",
            ]
            download.assert_awaited_once_with(url)
        finally:
            await db.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "source,kind,url", [("tiktok", "tiktok", TIKTOK), ("youtube", "shorts", SHORTS), ("instagram", "reels", REEL)]
)
def test_inline_video_uses_stable_key_and_cleans_up(tmp_path, monkeypatch, source, kind, url):
    from src.rendering.media_rich import inline_attachment, build_inline_article

    async def run():
        db = Database(str(tmp_path / "data.sqlite3"))
        await db.connect()
        try:
            await db.init_schema()
            await db.set_setting("global", 0, "inline_cache_chat_id", "-1001")
            mock = AsyncMock(return_value=BufferedInputFile(b"test", filename="clip.mp4"))
            monkeypatch.setattr("src.services.media_cache.clip_upload", mock)
            sent = SimpleNamespace(message_id=15, video=SimpleNamespace(file_id="telegram-id"))
            bot = SimpleNamespace(send_video=AsyncMock(return_value=sent), delete_message=AsyncMock())
            for token in ("one", "two"):
                card = MediaCard(source, kind, url, thumbnail_url=f"https://v19.tiktok.com/cover.jpg?token={token}")
                media, keys = await inline_attachment(bot, db, card)
                assert keys == ("video:v2:" + url,)
                assert media.media.media == "telegram-id"
                assert "tg://video?id=cover" in build_inline_article(card, media, "", "").html
                assert await db.get_cached_media(card.thumbnail_url) is None
            bot.send_video.assert_awaited_once()
            bot.delete_message.assert_awaited_once_with(chat_id=-1001, message_id=15)
            mock.assert_awaited_once_with(url)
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
