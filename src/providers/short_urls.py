"""Parse public clips before issuing any provider requests."""

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlparse


@dataclass(frozen=True)
class ClipLink:
    source: Literal["tiktok", "instagram"]
    url: str
    short: bool = False


def parse_clip(url: str) -> ClipLink | None:
    try:
        parsed = urlparse(url)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.username is not None
            or parsed.port is not None
            or parsed.params
        ):
            return None
    except ValueError:
        return None

    host = parsed.hostname
    if host in {"instagram.com", "www.instagram.com", "m.instagram.com"}:
        if re.fullmatch(r"/share/reel/[A-Za-z0-9_-]{4,64}/?", parsed.path):
            return ClipLink("instagram", f"https://www.instagram.com{parsed.path}", True)
        match = re.fullmatch(r"/(?:[\w.]{1,30}/)?reels?/([\w-]{5,32})/?", parsed.path, re.ASCII)
        if match:
            return ClipLink("instagram", f"https://www.instagram.com/reel/{match[1]}/")
    if host in {"tiktok.com", "www.tiktok.com", "m.tiktok.com"}:
        match = re.fullmatch(r"/@([\w.]{1,32})/video/([0-9]{1,24})/?", parsed.path, re.ASCII)
        if match:
            return ClipLink("tiktok", f"https://www.tiktok.com/@{match[1]}/video/{match[2]}")
        if re.fullmatch(r"/t/[A-Za-z0-9_-]{4,64}/?", parsed.path):
            return ClipLink("tiktok", f"https://www.tiktok.com{parsed.path}", True)
    if host in {"vm.tiktok.com", "vt.tiktok.com"} and re.fullmatch(r"/[A-Za-z0-9_-]{4,64}/?", parsed.path):
        return ClipLink("tiktok", f"https://{host}{parsed.path}", True)
    return None
