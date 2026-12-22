import asyncio
import os
from unittest.mock import AsyncMock

from src.media.cleanup import cleanup_temp_files
from src.services.youtube_downloader import YtDlpDownloader


def test_download_cleanup_only_removes_expired_dropwire_outputs(tmp_path):
    downloader = YtDlpDownloader(str(tmp_path))
    video = tmp_path / "dQw4w9WgXcQ_0123456789.mp4"
    audio = tmp_path / "dQw4w9WgXcQ_abcdef0123.m4a"
    excluded = tmp_path / "dQw4w9WgXcQ_012345678a.mp4"
    fresh = tmp_path / "dQw4w9WgXcQ_012345678b.mp4"
    fresh.touch()
    unrelated = tmp_path / "family.mp4"
    link = tmp_path / "dQw4w9WgXcQ_0000000000.mp4"
    link.symlink_to(unrelated)
    for path in (video, audio, excluded, unrelated):
        path.touch()
        os.utime(path, (0, 0))

    abandoned = tmp_path / "job_dQw4w9WgXcQ_1234abcd"
    personal = tmp_path / "job_notes"
    for path in (abandoned, personal):
        path.mkdir()
        (path / "data").touch()
        os.utime(path, (0, 0))

    asyncio.run(downloader.cleanup_stale_files(3600, exclude_paths={excluded}))

    assert not any(path.exists() for path in (video, audio, abandoned))
    assert all(path.exists() for path in (excluded, fresh, unrelated, link, personal / "data"))


def test_audio_retention_starts_when_download_finishes(tmp_path, monkeypatch):
    downloader = YtDlpDownloader(str(tmp_path))

    def download(url, quality, directory, emit):
        source = directory / "audio.m4a"
        source.write_bytes(b"audio")
        os.utime(source, (0, 0))
        return source

    monkeypatch.setattr(downloader, "_download_sync", download)
    result = asyncio.run(downloader.download("dQw4w9WgXcQ", "audio", AsyncMock()))
    asyncio.run(downloader.cleanup_stale_files(3600))
    assert result.file_path.read_bytes() == b"audio"


def test_shared_temp_cleanup_preserves_unrelated_files_and_symlinks(tmp_path):
    old = tmp_path / "dropwire_prepare_a1b2c3d4"
    old.mkdir()
    (old / "source.mp4").touch()
    (old / "compressed.mp4").touch()
    dump = tmp_path / "dropwire_tweet_123_abcd1234.html"
    other = tmp_path / "compressed_backup.zip"
    target = tmp_path / "private"
    target.mkdir()
    (target / "source.mp4").touch()
    link = tmp_path / "dropwire_prepare_aaaa0000"
    link.symlink_to(target, target_is_directory=True)
    fresh = tmp_path / "dropwire_tweet_unknown_abcd1234.html"
    for path in (dump, other, fresh):
        path.touch()
    for path in (dump, old, target, other):
        os.utime(path, (0, 0))

    cleanup_temp_files(str(tmp_path))

    assert not old.exists() and not dump.exists()
    assert other.exists() and fresh.exists() and (link / "source.mp4").exists()
