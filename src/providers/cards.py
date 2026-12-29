from src.models.media_card import MediaCard
from src.providers.clips import fetch_clip_card
from src.providers.link_router import LinkMatch
from src.providers.soundcloud import fetch_soundcloud_card
from src.providers.spotify import fetch_spotify_card
from src.providers.youtube import fetch_youtube_card


async def fetch_media_card(link: LinkMatch) -> MediaCard:
    fetch = {
        "youtube": fetch_youtube_card,
        "spotify": fetch_spotify_card,
        "soundcloud": fetch_soundcloud_card,
        "tiktok": fetch_clip_card,
        "instagram": fetch_clip_card,
    }[link.source]
    return await fetch(link.url)
