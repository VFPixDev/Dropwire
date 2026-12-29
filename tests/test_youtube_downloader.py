import asyncio
from unittest.mock import Mock

import pytest
from yt_dlp import YoutubeDL

from src.services.youtube_downloader import YtDlpDownloader


def test_youtube_format_selector_prefers_iphone_safe_video(tmp_path):
    downloader = YtDlpDownloader(str(tmp_path / "downloads"))

    selector = downloader._build_format_selector("720")

    assert "vcodec^=avc1" in selector
    assert "acodec^=mp4a" in selector
    assert "ext=mp4" in selector


def test_youtube_audio_selector_prefers_m4a(tmp_path):
    downloader = YtDlpDownloader(str(tmp_path / "downloads"))

    selector = downloader._build_format_selector("audio")

    assert "ext=m4a" in selector
    assert "acodec^=mp4a" in selector


def test_iphone_transcode_command_guarantees_expected_codecs(tmp_path):
    downloader = YtDlpDownloader(str(tmp_path / "downloads"))
    command = downloader._build_iphone_ffmpeg_command(
        "ffmpeg",
        tmp_path / "source.webm",
        tmp_path / "ready.mp4",
    )

    assert command[command.index("-c:v") + 1] == "libx264"
    assert command[command.index("-pix_fmt") + 1] == "yuv420p"
    assert command[command.index("-c:a") + 1] == "aac"
    assert command[command.index("-movflags") + 1] == "+faststart"


def test_short_and_watch_requests_share_only_compact_metadata(tmp_path, monkeypatch):
    downloader = YtDlpDownloader(str(tmp_path))
    extract = Mock(
        return_value={
            "duration": 12,
            "formats": [
                {"height": 640, "width": 360, "url": "temporary"},
                {"height": 1280, "width": 720},
                {"height": 1920, "width": 1080},
                {"height": 480, "vcodec": "none"},
            ],
        }
    )
    monkeypatch.setattr(downloader, "_extract_info_sync", extract)

    async def run():
        options, seconds = await asyncio.gather(
            downloader.get_available_format_options("https://youtube.com/shorts/dQw4w9WgXcQ?si=example"),
            downloader.get_duration_seconds("dQw4w9WgXcQ"),
        )
        assert seconds == 12
        assert [option.key for option in options] == ["360", "720", "1080", "audio"]
        assert await downloader.get_duration_seconds("dQw4w9WgXcQ") == 12

    asyncio.run(run())
    extract.assert_called_once_with("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert "temporary" not in repr(downloader._metadata)


def test_failed_expired_and_evicted_metadata_get_retried(tmp_path, monkeypatch):
    downloader = YtDlpDownloader(str(tmp_path))
    monkeypatch.setattr("src.services.youtube_downloader._METADATA_LIMIT", 1)
    extract = Mock(side_effect=[None, {"duration": 1}, {"duration": 2}, {"duration": 3}, {"duration": 4}])
    monkeypatch.setattr(downloader, "_extract_info_sync", extract)

    async def run():
        with pytest.raises(RuntimeError):
            await downloader.get_duration_seconds("dQw4w9WgXcQ")
        assert await downloader.get_duration_seconds("dQw4w9WgXcQ") == 1
        assert await downloader.get_duration_seconds("abcdefghijk") == 2
        monkeypatch.setattr("src.services.youtube_downloader._METADATA_TTL", 0)
        assert await downloader.get_duration_seconds("dQw4w9WgXcQ") == 3
        assert await downloader.get_duration_seconds("dQw4w9WgXcQ") == 4

    asyncio.run(run())


@pytest.mark.parametrize("portrait", [True, False])
@pytest.mark.parametrize("target", [360, 720, 1080])
def test_real_yt_dlp_selector_limits_the_short_edge(tmp_path, portrait, target):
    downloader = YtDlpDownloader(str(tmp_path))
    formats = [
        {
            "format_id": str(size),
            "height": long_edge if portrait else size,
            "width": size if portrait else long_edge,
            "ext": "mp4",
            "vcodec": "avc1",
            "acodec": "mp4a",
        }
        for size, long_edge in [(360, 640), (720, 1280), (1080, 1920), (1440, 2560)]
    ]
    with YoutubeDL({"quiet": True}, auto_init=False) as ydl:
        select = ydl.build_format_selector(downloader._build_format_selector(str(target)))
        picked = list(select({"formats": formats, "has_merged_format": True, "incomplete_formats": False}))
    assert [item["format_id"] for item in picked] == [str(target)]


def test_short_prefers_requested_resolution_over_low_quality_muxed_mp4(tmp_path):
    downloader = YtDlpDownloader(str(tmp_path))
    formats = [
        {"format_id": "360", "width": 360, "height": 640, "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a"},
        {
            "format_id": "1080",
            "width": 1080,
            "height": 1920,
            "ext": "webm",
            "vcodec": "vp9",
            "acodec": "none",
            "url": "https://example.com/v",
        },
        {"format_id": "audio", "ext": "m4a", "vcodec": "none", "acodec": "mp4a", "url": "https://example.com/a"},
    ]
    with YoutubeDL({"quiet": True}, auto_init=False) as ydl:
        select = ydl.build_format_selector(downloader._build_format_selector("1080"))
        picked = list(select({"formats": formats, "has_merged_format": True, "incomplete_formats": False}))
    assert [item["format_id"] for item in picked[0]["requested_formats"]] == ["1080", "audio"]
