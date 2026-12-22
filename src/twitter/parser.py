import json
import re
import logging
import tempfile
from datetime import datetime
from typing import Optional
from urllib.parse import unquote, urlparse
from bs4 import BeautifulSoup
from src.twitter.models import Tweet, TweetStats, MediaItem, QuotedTweet, Poll, PollOption
from src.config import config

logger = logging.getLogger(__name__)

TRANSLATION_HEADER_PATTERNS = (
    r"^translated\s+from\s+(.+)$",
    r"^переведено\s+с\s+(.+)$",
    r"^перекладено\s+з\s+(.+)$",
    r"^traducido\s+(?:de|del|desde)\s+(.+)$",
    r"^traduit\s+(?:de|du|des|depuis)\s+(.+)$",
    r"^übersetzt\s+aus\s+(.+)$",
    r"^tradotto\s+(?:da|dal|dalla|dai|dagli|dalle|dall\')\s+(.+)$",
    r"^traduzido\s+(?:de|do|da|dos|das)\s+(.+)$",
)
QUOTE_MARKERS_LOWER = ("quoting", "цитируя", "цитирует", "を引用")
TRANSLATION_HINT_WORDS = (
    "translated",
    "перевед",
    "переклад",
    "traduit",
    "traduc",
    "tradotto",
    "traduz",
    "übersetzt",
)
SOURCE_LANGUAGE_SEPARATORS = (
    " from ",
    " с ",
    " з ",
    " de ",
    " del ",
    " du ",
    " des ",
    " desde ",
    " depuis ",
    " da ",
    " do ",
    " aus ",
)


def parse_number(text: Optional[str]) -> Optional[int]:
    """Парсит число из текста (поддерживает K, M)"""
    if not text:
        return None

    text = text.strip().upper().replace(",", "").replace(" ", "")

    multipliers = {"K": 1000, "M": 1000000, "B": 1000000000}

    for suffix, mult in multipliers.items():
        if suffix in text:
            try:
                num = float(text.replace(suffix, ""))
                return int(num * mult)
            except ValueError:
                return None

    try:
        return int(text)
    except ValueError:
        return None


def parse_date(date_str: Optional[str]) -> Optional[datetime]:
    """Парсит дату из различных форматов"""
    if not date_str:
        return None

    formats = [
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%d %H:%M:%S",
        "%d.%m.%Y %H:%M",
    ]

    for fmt in formats:
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            continue

    return None


def extract_json_ld(soup: BeautifulSoup) -> Optional[dict]:
    """Извлекает JSON-LD данные из HTML"""
    script = soup.find("script", type="application/ld+json")
    if script and script.string:
        try:
            return json.loads(script.string)
        except json.JSONDecodeError:
            pass
    return None


def extract_og_meta(soup: BeautifulSoup, property_name: str) -> Optional[str]:
    """Извлекает Open Graph meta теги"""
    tag = soup.find("meta", property=property_name)
    if tag and tag.get("content"):
        return tag["content"]
    return None


def extract_image_meta(soup: BeautifulSoup) -> list[str]:
    """Collect every Open Graph/Twitter image URL in document order."""
    urls: list[str] = []
    for tag in soup.find_all("meta"):
        key = str(tag.get("property") or tag.get("name") or "").lower()
        if not re.fullmatch(r"(?:og|twitter):image(?::\d+)?", key):
            continue
        url = str(tag.get("content") or "").strip()
        if url and url not in urls:
            urls.append(url)
    return urls


def extract_mosaic_photo_urls(url: str) -> list[str]:
    """Expand an FxTwitter HTML mosaic URL into original Twitter photos."""
    segments = [unquote(part) for part in urlparse(url).path.split("/") if part]
    status_index = next((index for index, part in enumerate(segments) if part.isdigit()), None)
    candidates = segments[status_index + 1 :] if status_index is not None else segments[1:]
    photo_ids: list[str] = []
    for candidate in candidates:
        photo_id = candidate.split(".", 1)[0]
        if re.fullmatch(r"[A-Za-z0-9_-]+", photo_id) and photo_id not in photo_ids:
            photo_ids.append(photo_id)
    return [f"https://pbs.twimg.com/media/{photo_id}?format=jpg&name=orig" for photo_id in photo_ids[:4]]


def parse_poll_from_html(soup: BeautifulSoup) -> Optional[Poll]:
    """Парсит опрос из HTML"""
    # Ищем элементы опроса
    poll_question = soup.find("div", class_=re.compile("poll-question|poll-title"))
    poll_options = soup.find_all("div", class_=re.compile("poll-option|poll-choice"))

    if not poll_question or not poll_options:
        return None

    question = poll_question.get_text(strip=True)
    options = []
    total_votes = 0

    for option_div in poll_options:
        text = option_div.find(class_=re.compile("option-text|choice-text"))
        percent = option_div.find(class_=re.compile("option-percent|choice-percent"))
        votes = option_div.find(class_=re.compile("option-votes|choice-votes"))

        if text:
            option_text = text.get_text(strip=True)
            option_percent = 0.0
            option_votes = 0

            if percent:
                percent_text = percent.get_text(strip=True).replace("%", "")
                try:
                    option_percent = float(percent_text)
                except ValueError:
                    pass

            if votes:
                option_votes = parse_number(votes.get_text(strip=True)) or 0
                total_votes += option_votes

            options.append(PollOption(text=option_text, votes=option_votes, percent=option_percent))

    # Статус опроса
    status_elem = soup.find(class_=re.compile("poll-status|poll-state"))
    is_ended = False
    time_left = None

    if status_elem:
        status_text = status_elem.get_text(strip=True).lower()
        is_ended = "ended" in status_text or "завершён" in status_text or "closed" in status_text
        if not is_ended and ("left" in status_text or "осталось" in status_text):
            time_left = status_text

    if options:
        return Poll(question=question, options=options, total_votes=total_votes, is_ended=is_ended, time_left=time_left)

    return None


def is_video_thumbnail(url: str) -> bool:
    """Проверяет, является ли URL превью для видео"""
    if not url:
        return False

    # Различные паттерны превью видео
    video_thumb_patterns = [
        "ext_tw_video_thumb",
        "tweet_video_thumb",
        "amplify_video_thumb",
        "/tweet_video/",
        "/ext_tw_video/",
    ]

    return any(pattern in url for pattern in video_thumb_patterns)


def normalize_text_breaks(text: str) -> str:
    """Нормализует переносы строк в тексте твита."""
    if not text:
        return ""

    text = re.sub(r"<br\s*/?>", "\n", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\\n", "\n")
    return text


def extract_source_language_from_header(line: str) -> Optional[str]:
    """Пытается извлечь язык из строки вида '📑 Translated from ...'."""
    cleaned = line.strip().replace("\u00a0", " ")
    cleaned = cleaned.replace("’", "'").replace("`", "'")
    cleaned = re.sub(r"\s+", " ", cleaned)
    has_icon = cleaned.startswith("📑")
    if has_icon:
        cleaned = cleaned[1:].strip()

    for pattern in TRANSLATION_HEADER_PATTERNS:
        match = re.match(pattern, cleaned, flags=re.IGNORECASE)
        if match:
            return match.group(1).strip(" .:;,-")

    lowered = cleaned.lower()
    if not any(hint in lowered for hint in TRANSLATION_HINT_WORDS):
        return None

    for separator in SOURCE_LANGUAGE_SEPARATORS:
        idx = lowered.rfind(separator)
        if idx >= 0:
            candidate = cleaned[idx + len(separator) :].strip(" .:;,-")
            if candidate:
                return candidate
    return None


def trim_empty_edges(lines: list[str]) -> list[str]:
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def strip_leading_translation_header(text: str) -> tuple[str, Optional[str]]:
    """Удаляет первую служебную строку про перевод и возвращает язык, если нашли."""
    normalized = normalize_text_breaks(text)
    lines = normalized.split("\n")
    first_non_empty = next((idx for idx, line in enumerate(lines) if line.strip()), None)
    if first_non_empty is None:
        return "", None

    header_line = lines[first_non_empty].strip()
    source_language = extract_source_language_from_header(header_line)
    if source_language is None:
        return normalized, None

    content_lines = lines[first_non_empty + 1 :]
    content_lines = trim_empty_edges(content_lines)
    return "\n".join(content_lines), source_language


def parse_tweet_html(html: str, original_url: str) -> Optional[Tweet]:
    """Парсит HTML страницы твита"""
    if config.DUMP_TWEET_HTML:
        tweet_id_match = re.search(r"/status/(\d+)", original_url)
        tweet_id = tweet_id_match.group(1) if tweet_id_match else "unknown"
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                prefix=f"dropwire_tweet_{tweet_id}_",
                suffix=".html",
                delete=False,
            ) as f:
                f.write(html)
                dump_path = f.name
            logger.info(f"HTML dump saved: {dump_path} (len={len(html)})")
        except Exception as e:
            logger.warning(f"Не удалось сохранить HTML дамп: {e}")

    soup = BeautifulSoup(html, "lxml")

    # Debug: проверяем что пришло
    title = soup.find("title")
    logger.debug(f"HTML Title: {title.string if title else 'None'}")

    # Извлекаем базовые данные из Open Graph
    author_title = extract_og_meta(soup, "og:title") or ""
    if author_title.casefold() in {"fxtwitter", "fixupx", "vxtwitter"} and not extract_og_meta(soup, "og:url"):
        return None
    logger.debug(f"og:title: {author_title}")

    # Парсим имя и username АВТОРА РЕТВИТА (из og:title)
    retweet_display_name = author_title
    retweet_username = "unknown"

    # Пытаемся извлечь username из разных мест
    if " (@" in author_title:
        parts = author_title.split(" (@")
        retweet_display_name = parts[0].strip()
        retweet_username = parts[1].rstrip(")").strip()
    else:
        # Из URL (это автор оригинального твита, но пока сохраним)
        username_match = re.search(r"x\.com/([^/]+)/status", original_url)
        if username_match:
            retweet_username = username_match.group(1)

    logger.debug(f"Retweet author: name={retweet_display_name}, username={retweet_username}")

    # Текст твита из description
    text = extract_og_meta(soup, "og:description") or extract_og_meta(soup, "twitter:description") or ""
    # Иногда в og:description первым идёт служебная строка "📑 ...", убираем её.
    text, source_language_from_text = strip_leading_translation_header(text)
    logger.debug(f"Text length: {len(text)}")

    # Проверяем если это ретвит/цитата (содержит "Quoting")
    quoted = None
    original_author_username = None  # Автор оригинального твита
    quote_markers = ["Quoting", "Цитируя", "Цитирует", "を引用"]

    lower_text = text.lower()
    quote_pos = None
    quote_marker = None
    for marker in quote_markers:
        pos = lower_text.find(marker.lower())
        if pos >= 0 and (quote_pos is None or pos < quote_pos):
            quote_pos = pos
            quote_marker = marker

    if quote_marker is not None:
        logger.debug("Detected quoting tweet")
        # Парсим quoted tweet из текста
        # Формат: "текст ретвита" Quoting Display Name (@username) \n "quoted text"
        quoting_pos = quote_pos

        if quoting_pos is not None and quoting_pos > 0:
            # Текст после Quoting это информация о цитируемом твите
            quoting_text = text[quoting_pos + len(quote_marker) :].strip()

            # Парсим Quoting текст вида: "Display Name (@username) \n "quoted text""
            lines = quoting_text.split("\n")

            quoted_author = None
            quoted_content = []
            quoted_display = None

            logger.debug(f"Quoting text has {len(lines)} lines")

            if lines:
                # Первая строка содержит имя и username ОРИГИНАЛЬНОГО АВТОРА
                first_line = lines[0].strip()
                logger.debug(f"First line of quoted: {first_line[:100]}")

                # Ищем username в скобках - это автор ОРИГИНАЛЬНОГО твита
                username_match = re.search(r"\(@([a-zA-Z0-9_]+)\)", first_line)

                if username_match:
                    original_author_username = username_match.group(1)
                    quoted_author = original_author_username
                    # Display name - всё до (@username)
                    quoted_display = re.sub(r"\s*\(@[a-zA-Z0-9_]+\)\s*", "", first_line).strip()
                    quoted_display = re.sub(r"\s*を引用\s*$", "", quoted_display).strip()
                    logger.debug(
                        f"Extracted original author: display={quoted_display}, username={original_author_username}"
                    )
                else:
                    quoted_display = first_line
                    logger.debug("No username found in first line")

                # Остальные строки это quoted текст
                for line in lines[1:]:
                    line = line.strip()
                    if line and not line.startswith("http"):  # Пропускаем пустые и ссылки
                        quoted_content.append(line)

                logger.debug(f"Quoted content has {len(quoted_content)} lines")

            if quoted_author:
                quoted_text = " ".join(quoted_content)
                quoted = QuotedTweet(
                    display_name=quoted_display or quoted_author,
                    username=quoted_author,
                    url=f"https://x.com/{quoted_author}",  # Ссылка на профиль автора оригинального твита
                    text=quoted_text,
                )
                logger.debug(f"Parsed quoted tweet: author={quoted_author}, text={quoted_text[:50]}")

    # Убираем prefix автора из текста если есть
    if retweet_display_name and text.startswith(retweet_display_name):
        text = text[len(retweet_display_name) :].lstrip(": ")
        text, extracted_from_prefixed_text = strip_leading_translation_header(text)
        if not source_language_from_text and extracted_from_prefixed_text:
            source_language_from_text = extracted_from_prefixed_text

    # Дата
    date_str = extract_og_meta(soup, "article:published_time")
    date = parse_date(date_str) if date_str else None
    if date is None:
        date = datetime.now()

    # Медиа
    media = []
    has_video = False
    video_thumb_urls = set()  # Сохраняем URLs превью видео

    # Видео
    video_url = extract_og_meta(soup, "og:video") or extract_og_meta(soup, "twitter:player:stream")
    if video_url and not video_url.startswith("blob:"):
        logger.debug(f"Found video: {video_url}")
        media_type = "animation" if "tweet_video" in video_url else "video"
        media.append(MediaItem(type=media_type, url=video_url))
        has_video = True

    # Фото (может быть мозаика или отдельное изображение)
    image_urls = extract_image_meta(soup)
    for image_url in image_urls:
        # Пропускаем если это фото профиля
        if "profile_images" in image_url:
            logger.debug(f"Skipping profile image: {image_url}")
            continue
        # Если есть видео и это превью - сохраняем URL и пропускаем
        elif has_video and is_video_thumbnail(image_url):
            logger.debug(f"Skipping video thumbnail: {image_url}")
            video_thumb_urls.add(image_url)
            continue
        # Проверяем если это мозаика fxtwitter
        elif "mosaic.fxtwitter.com" in image_url:
            logger.debug(f"Found mosaic image: {image_url}")
            for twitter_photo_url in extract_mosaic_photo_urls(image_url):
                if twitter_photo_url not in [item.url for item in media]:
                    media.append(MediaItem(type="photo", url=twitter_photo_url))
                    logger.debug(f"Added photo from mosaic: {twitter_photo_url}")
        elif not has_video and image_url not in [item.url for item in media]:
            # Обычное одиночное фото
            logger.debug(f"Found image: {image_url}")
            media.append(MediaItem(type="photo", url=image_url))

    # Если есть видео, проверяем дополнительные изображения и исключаем превью
    if has_video:
        if video_thumb_urls:
            thumbnail_url = sorted(video_thumb_urls)[0]
            for media_item in media:
                if media_item.type in {"video", "animation"} and not media_item.thumbnail_url:
                    media_item.thumbnail_url = thumbnail_url

    # FxTwitter's HTML preview exposes quote media as the page media. If the
    # outer post has no own text, keep that media attached to the nested quote.
    if quoted is not None and media and quote_pos is not None and not text[:quote_pos].strip():
        quoted.media = media
        media = []

    logger.debug(f"Total media items: {len(media)}, video thumbnails skipped: {len(video_thumb_urls)}")

    # Статистика - ищем в мета тегах или структурированных данных
    stats = TweetStats()

    # Сначала пытаемся найти в owoembed ссылке
    oembed_link = soup.find("link", rel="alternate", type="application/json+oembed")
    logger.debug(f"oembed_link found: {oembed_link is not None}")

    if oembed_link:
        oembed_url = oembed_link.get("href")
        logger.debug(f"oembed_url: {oembed_url[:100] if oembed_url else 'None'}")

        if oembed_url:
            from urllib.parse import urlparse, parse_qs, unquote

            parsed_url = urlparse(oembed_url)
            params = parse_qs(parsed_url.query)
            logger.debug(f"params keys: {list(params.keys())}")

            if "text" in params:
                stats_text = unquote(params["text"][0])
                logger.debug(f"Found stats text: {stats_text}")

                # Парсим текст вида: "💬 239   🔁 23.0K   ❤️ 144.8K   👁️ 1.49M"

                # Replies (💬)
                replies_match = re.search(r"💬\s+([\d.KMB]+)", stats_text)
                if replies_match:
                    stats.replies = parse_number(replies_match.group(1))
                    logger.debug(f"Parsed replies: {stats.replies}")

                # Reposts (🔁)
                reposts_match = re.search(r"🔁\s+([\d.KMB]+)", stats_text)
                if reposts_match:
                    stats.reposts = parse_number(reposts_match.group(1))
                    logger.debug(f"Parsed reposts: {stats.reposts}")

                # Likes (❤️)
                likes_match = re.search(r"❤️?\s+([\d.KMB]+)", stats_text)
                if likes_match:
                    stats.likes = parse_number(likes_match.group(1))
                    logger.debug(f"Parsed likes: {stats.likes}")

                # Views (👁️)
                views_match = re.search(r"👁️?\s+([\d.KMB]+)", stats_text)
                if views_match:
                    stats.views = parse_number(views_match.group(1))
                    logger.debug(f"Parsed views: {stats.views}")

    # Пытаемся найти JSON-LD если owoembed не сработал
    if stats.replies is None:
        json_ld = extract_json_ld(soup)
        if json_ld and isinstance(json_ld, dict):
            interaction = json_ld.get("interactionStatistic", [])
            if isinstance(interaction, list):
                for stat in interaction:
                    if isinstance(stat, dict):
                        stat_type = stat.get("interactionType", "")
                        value = stat.get("userInteractionCount")

                        if "Comment" in stat_type or "Reply" in stat_type:
                            stats.replies = parse_number(str(value))
                        elif "Share" in stat_type:
                            stats.reposts = parse_number(str(value))
                        elif "Like" in stat_type:
                            stats.likes = parse_number(str(value))

    logger.debug(f"Stats: replies={stats.replies}, reposts={stats.reposts}, likes={stats.likes}, views={stats.views}")

    # Views из мета тега (если есть)
    views_meta = soup.find("meta", attrs={"name": "twitter:views"})
    if views_meta:
        stats.views = parse_number(views_meta.get("content", ""))

    # Опрос
    poll = parse_poll_from_html(soup)
    if poll:
        logger.debug(f"Found poll with {len(poll.options)} options")

    # Перевод
    translated_text = None
    source_language = None

    translation_div = soup.find("div", class_=re.compile("translation|translated"))
    if translation_div:
        logger.debug("Translation block found in HTML")
        raw_text = translation_div.get_text(separator="\n", strip=True)
        raw_text, extracted_source_language = strip_leading_translation_header(raw_text)
        translated_text = raw_text or None

        lang_elem = soup.find(class_=re.compile("source-lang|original-lang"))
        if lang_elem:
            source_language = lang_elem.get_text(strip=True)
            logger.debug(f"Source language detected: {source_language}")
        elif extracted_source_language:
            source_language = extracted_source_language
            logger.debug(f"Source language detected from translation header: {source_language}")
        else:
            logger.debug("Source language element not found")
    else:
        logger.debug("Translation block not found in HTML")
        # Fallback: пытаемся извлечь перевод из og:description с любым языком заголовка
        og_desc = extract_og_meta(soup, "og:description") or ""
        if og_desc:
            normalized_desc = normalize_text_breaks(og_desc)
            desc_text, extracted_source_language = strip_leading_translation_header(normalized_desc)
            if extracted_source_language or desc_text != normalized_desc:
                if extracted_source_language:
                    source_language = extracted_source_language

                translated_lines = []
                for line in desc_text.split("\n"):
                    if any(marker in line.lower() for marker in QUOTE_MARKERS_LOWER):
                        break
                    translated_lines.append(line.rstrip())

                translated_lines = trim_empty_edges(translated_lines)
                if translated_lines:
                    translated_text = "\n".join(translated_lines).strip()
                    logger.debug("Translation extracted from og:description")

    if not source_language and source_language_from_text:
        source_language = source_language_from_text

    from src.twitter.translate import valid_translation

    translated_text = valid_translation(translated_text)
    if translated_text is None:
        source_language = None
    # A localized HTML description can itself be a DeepL service notice.
    if text and valid_translation(text) is None:
        return None
    if not (text or media or quoted or poll):
        return None

    # Возвращаем твит с правильными данными автора РЕТВИТА
    return Tweet(
        display_name=retweet_display_name,  # Имя автора ретвита
        username=retweet_username,  # Username автора ретвита
        url=original_url,
        text=text,
        date=date,
        media=media,
        quoted_tweet=quoted,  # Содержит данные оригинального автора
        stats=stats,
        poll=poll,
        translated_text=translated_text,
        source_language=source_language,
    )
