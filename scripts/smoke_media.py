"""Exercise real FFmpeg conversion without external services or Telegram sends."""

import asyncio
import shutil
import struct
import subprocess
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory

from src.media.compress import compress_image, probe_video
from src.media.prepare import prepare_upload
from src.services.youtube_downloader import YtDlpDownloader


def check_photo(ffmpeg: str) -> None:
    # A transparent PNG with a blue square, stored uncompressed to exercise the size limit.
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", 128, 64, 8, 6, 0, 0, 0)
    row = b"\0" + b"\xff\0\0\0" * 64 + b"\0\0\xff\xff" * 64
    png = (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(row * 64, 0)) + chunk(b"IEND", b"")
    )
    jpeg = compress_image(png, max_bytes=4096)
    assert jpeg and jpeg.startswith(b"\xff\xd8") and len(jpeg) <= 4096
    pixels = subprocess.run(
        [ffmpeg, "-v", "error", "-i", "pipe:0", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
        input=jpeg,
        capture_output=True,
        check=True,
        timeout=10,
    ).stdout
    assert len(pixels) == 128 * 64 * 3 and min(pixels[:3]) > 240
    assert pixels[-1] > 240 and max(pixels[-3:-1]) < 15
    print("photo compression and alpha compositing: ok")


async def main() -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("FFmpeg is required")
    check_photo(ffmpeg)
    with TemporaryDirectory(prefix="dropwire_media_smoke_") as directory:
        root = Path(directory)
        source = root / "source.mp4"
        subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=240x320:r=10:d=1",
                "-vf",
                "setsar=4/3",
                "-c:v",
                "mpeg4",
                "-y",
                str(source),
            ],
            check=True,
            timeout=20,
        )
        downloader = YtDlpDownloader(str(root))
        target = root / "iphone.mp4"
        downloader._transcode_for_iphone(source, target)
        downloader._verify_iphone_media(target, audio_only=False)
        metadata = probe_video(str(target))
        assert metadata and (metadata.width, metadata.height, metadata.sample_aspect_ratio) == (320, 320, "1:1")
        content, metadata = await prepare_upload(source.read_bytes(), "video")
        assert content and metadata and metadata.video_codec == "h264"
        assert (metadata.width, metadata.height, metadata.sample_aspect_ratio) == (320, 320, "1:1")
        print("silent video, aspect ratio and Telegram upload conversion: ok")


if __name__ == "__main__":
    asyncio.run(main())
