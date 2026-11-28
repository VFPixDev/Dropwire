"""Translation languages and validation of upstream translation responses."""

from html import unescape
import re

from src.twitter.models import QuotedTweet, Tweet


def language_code(value: str | None) -> str | None:
    match = re.fullmatch(r"([a-z]{2})(?:[-_][a-z0-9]+)*", (value or "").lower())
    return match[1] if match else None


def valid_translation(text: str | None) -> str | None:
    """Reject service notices returned as successful translations by FxTwitter."""
    if not isinstance(text, str) or not text.strip():
        return None
    normalized = re.sub(r"\s+", " ", unescape(text)).casefold().replace("’", "'")
    if "deepl" in normalized and any(
        marker in normalized
        for marker in (
            "older version of deepl",
            "old version of deepl",
            "update to the latest version",
            "старая версия deepl",
            "старую версию deepl",
            "обновите его до последней версии",
            "ancienne version de deepl",
            "alte version von deepl",
            "ältere version von deepl",
            "旧版本的 deepl",
            "deeplの古いバージョン",
            "versión antigua de deepl",
            "старою версією deepl",
            "versione precedente di deepl",
            "deepl'in eski bir sürümünü",
            "starszej wersji deepl",
            "versão mais antiga do deepl",
            "oudere versie van deepl",
            "deepl versi lama",
            "starší verzi deepl",
            "quota exceeded",
            "too many requests",
            "service unavailable",
            "authentication failed",
        )
    ):
        return None
    return text.strip()


def copy_translation(item: Tweet | QuotedTweet, localized: Tweet | QuotedTweet) -> None:
    """Copy translation metadata while retaining the original post and its media."""
    translated = valid_translation(localized.translated_text)
    if translated and translated != item.text.strip():
        item.translated_text = translated
        item.source_language = localized.source_language
    if not item.language:
        item.language = localized.language


# Поддерживаемые языки
SUPPORTED_LANGUAGES = {
    "ru": "Русский",
    "en": "English",
    "uk": "Українська",
    "es": "Español",
    "fr": "Français",
    "de": "Deutsch",
    "it": "Italiano",
    "pt": "Português",
    "ja": "日本語",
    "ko": "한국어",
    "zh": "中文",
    "ar": "العربية",
    "tr": "Türkçe",
    "pl": "Polski",
    "nl": "Nederlands",
}
