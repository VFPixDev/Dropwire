import asyncio
import os

import httpx

from src.providers.clips import fetch_clip_card
from src.providers.soundcloud import fetch_soundcloud_card
from src.providers.spotify import fetch_spotify_card
from src.providers.youtube import fetch_youtube_card
from src.twitter.loader import fetch_complete_tweet

TWITTER_URL = "https://x.com/Magicpika1/status/2077299922492395991"
YOUTUBE_URL = "https://youtu.be/dQw4w9WgXcQ"
SHORTS_URL = "https://www.youtube.com/shorts/jNQXAC9IVRw"
TIKTOK_URL = "https://www.tiktok.com/@scout2015/video/6718335390845095173"
REEL_URL = "https://www.instagram.com/reel/Chunk8-jurw/"
SPOTIFY_URL = "https://open.spotify.com/track/11dFghVXANMlKmJXsNCbNl"
SOUNDCLOUD_URL = "https://soundcloud.com/forss/flickermood"


async def _check_telegram() -> bool:
    token = os.getenv("BOT_TOKEN", "")
    if not token:
        print("telegram: skipped (BOT_TOKEN is not configured)")
        return True

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(f"https://api.telegram.org/bot{token}/getMe")
        payload = response.json() if response.is_success else {}
    except (httpx.HTTPError, ValueError) as exc:
        print(f"telegram: failed ({type(exc).__name__})")
        return False
    if not isinstance(payload, dict):
        payload = {}
    result = payload.get("result") if isinstance(payload, dict) else None
    username = result.get("username", "") if isinstance(result, dict) else ""
    inline_enabled = bool(result.get("supports_inline_queries")) if isinstance(result, dict) else False
    ok = response.is_success and payload.get("ok") is True
    inline_state = "inline=on" if inline_enabled else "inline=off"
    print(f"telegram: {'ok' if ok else 'failed'} {username} ({inline_state})".rstrip())
    return ok


async def _check_card(name: str, fetcher, url: str) -> bool:
    try:
        card = await fetcher(url)
    except Exception as exc:
        print(f"{name}: failed ({type(exc).__name__})")
        return False
    ok = bool(card.title and card.original_url and card.buttons)
    print(f"{name}: {'ok' if ok else 'incomplete'}")
    return ok


async def _check_twitter() -> bool:
    tweet = await fetch_complete_tweet(TWITTER_URL, "2077299922492395991", "Magicpika1", None)
    ok = tweet is not None and bool(tweet.text and tweet.username)
    print(f"twitter: {'ok' if ok else 'failed'}")
    return ok


async def _check_twitter_translation() -> bool:
    tweet = await fetch_complete_tweet("https://x.com/jack/status/20", "20", "jack", "ru")
    ok = tweet is not None and bool(tweet.translated_text and tweet.translated_text != tweet.text)
    print(f"twitter translation (en -> ru): {'ok' if ok else 'failed'}")
    return ok


async def main() -> int:
    checks = await asyncio.gather(
        _check_telegram(),
        _check_twitter(),
        _check_twitter_translation(),
        _check_card("youtube", fetch_youtube_card, YOUTUBE_URL),
        _check_card("shorts", fetch_youtube_card, SHORTS_URL),
        _check_card("tiktok", fetch_clip_card, TIKTOK_URL),
        _check_card("reels", fetch_clip_card, REEL_URL),
        _check_card("spotify", fetch_spotify_card, SPOTIFY_URL),
        _check_card("soundcloud", fetch_soundcloud_card, SOUNDCLOUD_URL),
    )
    return 0 if all(checks) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
