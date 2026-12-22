"""Remove abandoned Dropwire work files without sweeping the shared temp directory."""

import logging
import re
import tempfile
import time
from pathlib import Path

logger = logging.getLogger(__name__)


def cleanup_temp_files(temp_dir: str | None = None, max_age_seconds: int = 3600) -> None:
    root = Path(temp_dir or tempfile.gettempdir())
    cutoff = time.time() - max_age_seconds
    try:
        for path in root.glob("dropwire_*"):
            try:
                if path.is_symlink() or path.stat().st_mtime >= cutoff:
                    continue
                if re.fullmatch(r"dropwire_tweet_(?:[0-9]+|unknown)_[a-z0-9_]+\.html", path.name) and path.is_file():
                    path.unlink(missing_ok=True)
                elif re.fullmatch(r"dropwire_prepare_[a-z0-9_]+", path.name) and path.is_dir():
                    for name in ("source.mp4", "compressed.mp4"):
                        (path / name).unlink(missing_ok=True)
                    path.rmdir()
            except FileNotFoundError:
                continue
            except OSError:
                logger.warning("Не удалось очистить временный путь %s", path, exc_info=True)
    except OSError:
        logger.warning("Не удалось прочитать временный каталог %s", root, exc_info=True)
