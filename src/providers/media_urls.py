"""Allow only provider CDN URLs for web media passed to Telegram."""

from urllib.parse import urlparse

_CDNS = {
    "spotify": ("scdn.co", "spotifycdn.com", "spotify.com"),
    "soundcloud": ("sndcdn.com",),
    "tiktok": ("tiktokcdn.com", "tiktokcdn-us.com", "tiktokcdn-eu.com", "tiktokv.com", "tiktok.com"),
    "instagram": ("cdninstagram.com", "fbcdn.net"),
}


def trusted_media_url(source: str, url: str | None) -> str | None:
    if not isinstance(url, str) or not url or len(url) > 4096 or "\\" in url or any(c.isspace() for c in url):
        return None
    try:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.username is not None or parsed.port not in {None, 443} or parsed.fragment:
            return None
    except ValueError:
        return None
    host = parsed.hostname or ""
    if source == "youtube":
        if host in {"i.ytimg.com", "img.youtube.com"} and parsed.path.startswith(("/vi/", "/vi_webp/")):
            return url
    elif any(host == domain or host.endswith("." + domain) for domain in _CDNS.get(source, ())):
        return url
    return None
