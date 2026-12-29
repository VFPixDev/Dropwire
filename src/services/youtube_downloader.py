import asyncio
import contextlib
import json
import logging
import os
import re
import shutil

# ffmpeg and ffprobe use resolved binaries and argument lists without a shell.
import subprocess  # nosec B404
import time
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4
from weakref import WeakValueDictionary

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from src.config import config
from src.providers.youtube_urls import VIDEO_ID_RE, extract_video_id

logger = logging.getLogger(__name__)

# Match only names created by download(), even if DOWNLOAD_DIR is shared.
_JOB_DIR = re.compile(r"job_[A-Za-z0-9_-]{11}_[0-9a-f]{8}")
_STORED_FILE = re.compile(r"[A-Za-z0-9_-]{11}_[0-9a-f]{10}\.(?:mp4|m4a)")
_METADATA_TTL = 300
_METADATA_LIMIT = 128


@dataclass(frozen=True)
class _VideoMetadata:
    duration: int
    resolutions: frozenset[int]


@dataclass
class FormatOption:
    key: str
    label: str


@dataclass
class DownloadedFile:
    file_path: Path
    final_size: int
    format_note: str
    cleanup_paths: list[Path]


class YtDlpDownloader:
    def __init__(self, base_download_dir: str) -> None:
        self.base_download_dir = Path(base_download_dir)
        self.base_download_dir.mkdir(parents=True, exist_ok=True)
        self._active_paths: set[Path] = set()
        self._metadata: OrderedDict[str, tuple[float, _VideoMetadata]] = OrderedDict()
        self._metadata_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    async def _get_metadata(self, video_id: str) -> _VideoMetadata:
        if not VIDEO_ID_RE.fullmatch(video_id):
            raise ValueError("Некорректный YouTube video id")
        async with self._metadata_locks.setdefault(video_id, asyncio.Lock()):
            cached = self._metadata.get(video_id)
            if cached and cached[0] > time.monotonic():
                self._metadata.move_to_end(video_id)
                return cached[1]

            url = f"https://www.youtube.com/watch?v={video_id}"
            info = await asyncio.to_thread(self._extract_info_sync, url)
            if not info or info.get("duration") is None:
                raise RuntimeError("Не удалось определить длительность видео")
            resolutions = set()
            for item in info.get("formats") or ():
                if item.get("vcodec") == "none":
                    continue
                height, width = item.get("height"), item.get("width")
                if isinstance(height, int) and height > 0:
                    resolutions.add(min(height, width) if isinstance(width, int) and width > 0 else height)

            # Do not keep signed stream URLs, cookies or extraction headers in memory.
            metadata = _VideoMetadata(max(int(info["duration"]), 0), frozenset(resolutions))
            self._metadata[video_id] = (time.monotonic() + _METADATA_TTL, metadata)
            self._metadata.move_to_end(video_id)
            while len(self._metadata) > _METADATA_LIMIT:
                self._metadata.popitem(last=False)
            return metadata

    async def get_available_format_options(self, video_url: str) -> list[FormatOption]:
        metadata = await self._get_metadata(extract_video_id(video_url) or "")

        targets = [360, 480, 720, 1080]
        options: list[FormatOption] = []
        used_resolutions: set[int] = set()
        for target in targets:
            candidate = max((size for size in metadata.resolutions if size <= target), default=None)
            if candidate is not None and candidate not in used_resolutions:
                options.append(FormatOption(key=str(target), label=f"🎞 {candidate}p"))
                used_resolutions.add(candidate)

        options.append(FormatOption(key="audio", label="🎵 Только аудио"))
        return options

    async def get_duration_seconds(self, video_id: str) -> int:
        return (await self._get_metadata(video_id)).duration

    async def download(self, video_id: str, quality: str, progress_callback) -> DownloadedFile:
        if not VIDEO_ID_RE.fullmatch(video_id):
            raise ValueError("Некорректный YouTube video id")
        if quality not in {"360", "480", "720", "1080", "audio"}:
            raise ValueError("Некорректное качество загрузки")
        temp_dir = self.base_download_dir / f"job_{video_id}_{uuid4().hex[:8]}"
        temp_dir.mkdir(parents=True, exist_ok=False)
        self._active_paths.add(temp_dir.resolve())
        video_url = f"https://www.youtube.com/watch?v={video_id}"

        loop = asyncio.get_running_loop()
        last_progress_emit_percent = -1
        last_progress_emit_ts = 0.0
        cancelled = threading.Event()
        progress_futures = []
        worker = None

        async def emit(stage: str, percent: int | None = None) -> None:
            try:
                await progress_callback(stage, percent)
            except Exception:
                logger.exception("Progress callback failed: stage=%s percent=%s", stage, percent)

        def sync_emit(stage: str, percent: int | None = None) -> None:
            nonlocal last_progress_emit_percent, last_progress_emit_ts
            if cancelled.is_set() or loop.is_closed():
                raise RuntimeError("Download interrupted")
            if stage == "downloading" and percent is not None:
                now = time.monotonic()
                if percent == last_progress_emit_percent and now - last_progress_emit_ts < 1.5:
                    return
                if (
                    last_progress_emit_percent >= 0
                    and percent - last_progress_emit_percent < 2
                    and now - last_progress_emit_ts < 1.5
                ):
                    return
                last_progress_emit_percent = percent
                last_progress_emit_ts = now
            progress_futures.append(asyncio.run_coroutine_threadsafe(emit(stage, percent), loop))

        try:
            sync_emit("info")
            worker = asyncio.create_task(
                asyncio.to_thread(self._download_sync, video_url, quality, temp_dir, sync_emit)
            )
            final_file = await asyncio.shield(worker)
            await asyncio.gather(*(asyncio.wrap_future(future) for future in progress_futures))

            stored_file = self.base_download_dir / f"{video_id}_{uuid4().hex[:10]}{final_file.suffix}"
            # yt-dlp can preserve the original upload date on audio files.
            os.utime(final_file)
            shutil.move(str(final_file), str(stored_file))
            await self.cleanup([temp_dir])

            format_note = "audio" if quality == "audio" else f"{quality}p"
            return DownloadedFile(
                file_path=stored_file,
                final_size=stored_file.stat().st_size,
                format_note=format_note,
                cleanup_paths=[stored_file],
            )
        except DownloadError as exc:
            await self.cleanup([temp_dir])
            logger.warning("yt-dlp download failed for video_id=%s: %s", video_id, exc)
            raise RuntimeError("Не удалось скачать это видео с YouTube") from exc
        except asyncio.CancelledError:
            cancelled.set()
            if worker is not None:
                with contextlib.suppress(Exception):
                    await worker
            await self.cleanup([temp_dir])
            raise
        except Exception:
            await self.cleanup([temp_dir])
            raise
        finally:
            self._active_paths.discard(temp_dir.resolve())
            if progress_futures:
                await asyncio.gather(
                    *(asyncio.wrap_future(future) for future in progress_futures), return_exceptions=True
                )

    async def cleanup(self, paths: list[Path]) -> None:
        for path in sorted(paths, key=lambda item: len(item.parts), reverse=True):
            try:
                if path.is_file():
                    path.unlink(missing_ok=True)
                elif path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
            except Exception:
                logger.exception("Не удалось удалить временный путь: %s", path)

    def _extract_info_sync(self, video_url: str) -> dict[str, Any]:
        with YoutubeDL(
            {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "noplaylist": True,
                "socket_timeout": 15,
                "retries": 2,
                "extractor_retries": 2,
                "match_filter": self._download_restriction,
            }
        ) as ydl:
            return ydl.extract_info(video_url, download=False)

    @staticmethod
    def _download_restriction(info: dict[str, Any], *, incomplete: bool = False) -> str | None:
        if info.get("is_live") or info.get("live_status") in {"is_live", "is_upcoming"}:
            return "Стримы и премьеры пока не поддерживаются"
        duration = info.get("duration")
        if duration is None:
            return None if incomplete else "Не удалось определить длительность видео"
        if duration > config.MAX_VIDEO_DURATION_MINUTES * 60:
            return "Видео превышает допустимую длительность"
        return None

    def _build_format_selector(self, quality: str) -> str:
        if quality == "audio":
            return "bestaudio[ext=m4a][acodec^=mp4a]/bestaudio[ext=m4a]/bestaudio/best"

        target = int(quality)
        # Match the short edge. Prefer the requested resolution even if it
        # needs transcoding, then try smaller portrait and landscape encodes.
        limits = (
            f"[width={target}][height>={target}]",
            f"[height={target}][width>=?{target}]",
            f"[width<{target}][height>{target}]",
            f"[height<={target}]",
        )
        formats = (
            "bestvideo{}[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a][acodec^=mp4a]",
            "bestvideo{}[ext=mp4]+bestaudio[ext=m4a]",
            "best{}[ext=mp4][vcodec^=avc1][acodec^=mp4a]",
            "best{}[ext=mp4]",
            "bestvideo{}+bestaudio",
            "best{}",
        )
        return "/".join(spec.format(limit) for limit in limits for spec in formats)

    def _download_sync(self, video_url: str, quality: str, temp_dir: Path, sync_emit) -> Path:
        def hook(data: dict[str, Any]) -> None:
            status = data.get("status")
            if status == "downloading":
                downloaded = data.get("downloaded_bytes") or 0
                total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
                if total:
                    sync_emit("downloading", min(max(int(downloaded / total * 100), 0), 100))
            elif status == "finished":
                sync_emit("merging")

        ydl_opts: dict[str, Any] = {
            "format": self._build_format_selector(quality),
            "outtmpl": str(temp_dir / "%(id)s_%(format_id)s.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "merge_output_format": "mp4",
            "progress_hooks": [hook],
            "retries": 3,
            "fragment_retries": 3,
            "max_filesize": config.MAX_FILE_SIZE_MB * 1024 * 1024,
            "socket_timeout": 30,
            "match_filter": self._download_restriction,
        }
        if quality == "audio":
            ydl_opts["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "m4a",
                    "preferredquality": "0",
                }
            ]
        with YoutubeDL(ydl_opts) as ydl:
            ydl.download([video_url])

        if quality == "audio":
            audio_candidates = [file for file in temp_dir.glob("*.m4a") if file.is_file()]
            source_file = max(audio_candidates, key=lambda file: file.stat().st_size) if audio_candidates else None
        else:
            source_file = self._pick_final_file(temp_dir)
        if source_file is None:
            raise RuntimeError("Не удалось найти скачанный файл")
        if quality == "audio":
            self._verify_iphone_media(source_file, audio_only=True)
            return source_file

        sync_emit("converting")
        output_file = temp_dir / "iphone_ready.mp4"
        self._transcode_for_iphone(source_file, output_file)
        self._verify_iphone_media(output_file, audio_only=False)
        return output_file

    def _transcode_for_iphone(self, source_file: Path, output_file: Path) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("FFmpeg не установлен")
        command = self._build_iphone_ffmpeg_command(ffmpeg, source_file, output_file)
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=1800)  # nosec B603
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            stderr = getattr(exc, "stderr", b"") or b""
            logger.error("FFmpeg conversion failed: %s", stderr.decode("utf-8", errors="replace")[-1000:])
            raise RuntimeError("Не удалось подготовить совместимый MP4-файл") from exc

    @staticmethod
    def _build_iphone_ffmpeg_command(ffmpeg: str, source_file: Path, output_file: Path) -> list[str]:
        return [
            ffmpeg,
            "-y",
            "-i",
            str(source_file),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-vf",
            "scale=trunc(iw*sar/2)*2:trunc(ih/2)*2,setsar=1",
            "-c:v",
            "libx264",
            "-profile:v",
            "high",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            "-sn",
            str(output_file),
        ]

    def _verify_iphone_media(self, file_path: Path, audio_only: bool) -> None:
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            raise RuntimeError("FFprobe не установлен")
        command = [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,pix_fmt:format=format_name",
            "-of",
            "json",
            str(file_path),
        ]
        try:
            result = subprocess.run(command, check=True, capture_output=True, timeout=60)  # nosec B603
            payload = json.loads(result.stdout.decode("utf-8"))
        except (
            subprocess.CalledProcessError,
            subprocess.TimeoutExpired,
            UnicodeDecodeError,
            json.JSONDecodeError,
        ) as exc:
            raise RuntimeError("Не удалось проверить формат готового файла") from exc

        streams = payload.get("streams", [])
        audio_streams = [item for item in streams if item.get("codec_type") == "audio"]
        video_streams = [item for item in streams if item.get("codec_type") == "video"]
        format_name = str(payload.get("format", {}).get("format_name", ""))
        if (audio_only and not audio_streams) or any(item.get("codec_name") != "aac" for item in audio_streams):
            raise RuntimeError("Готовый файл не содержит совместимую AAC-аудиодорожку")
        if not any(name in format_name.split(",") for name in {"mov", "mp4", "m4a"}):
            raise RuntimeError("Готовый файл имеет несовместимый контейнер")
        if audio_only:
            return
        if not video_streams or video_streams[0].get("codec_name") != "h264":
            raise RuntimeError("Готовый файл не содержит H.264-видео")
        if video_streams[0].get("pix_fmt") not in {"yuv420p", "yuvj420p"}:
            raise RuntimeError("Готовый файл имеет несовместимый формат пикселей")

    async def cleanup_stale_files(self, max_age_seconds: int, exclude_paths: set[Path] | None = None) -> None:
        safe_age_seconds = max(int(max_age_seconds), 300)
        cutoff = time.time() - safe_age_seconds
        excludes = {path.resolve() for path in (exclude_paths or set())} | self._active_paths
        for file in self.base_download_dir.iterdir():
            try:
                if file.is_symlink() or file.resolve() in excludes:
                    continue
                if _STORED_FILE.fullmatch(file.name) and file.is_file() and file.stat().st_mtime < cutoff:
                    file.unlink(missing_ok=True)
                elif _JOB_DIR.fullmatch(file.name) and file.is_dir() and file.stat().st_mtime < cutoff:
                    shutil.rmtree(file)
            except Exception:
                logger.exception("Не удалось удалить устаревший файл: %s", file)

    def _pick_final_file(self, temp_dir: Path) -> Path | None:
        candidates = [
            file
            for file in temp_dir.glob("*")
            if file.is_file() and not file.name.endswith(".part") and not file.name.endswith(".ytdl")
        ]
        return max(candidates, key=lambda file: file.stat().st_size) if candidates else None
