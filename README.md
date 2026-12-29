<div align="center">

# Dropwire

**Отправьте ссылку в Telegram и получите одну статью с медиа, автором и кнопкой оригинала.**

[![CI](https://github.com/VFPixDev/Dropwire/actions/workflows/ci.yml/badge.svg?event=pull_request)](https://github.com/VFPixDev/Dropwire/actions/workflows/ci.yml)
[![Release](https://github.com/VFPixDev/Dropwire/actions/workflows/release.yml/badge.svg?branch=main)](https://github.com/VFPixDev/Dropwire/actions/workflows/release.yml)
[![Версия](https://img.shields.io/github/v/release/VFPixDev/Dropwire)](https://github.com/VFPixDev/Dropwire/releases/latest)
[![MIT](https://img.shields.io/badge/license-MIT-19795d)](LICENSE)

[Запуск](#запуск) · [Источники](#источники) · [Настройки](#настройки) · [Обновление](#обновление) · [Разработка](#разработка)

</div>

## Запуск

Нужны Docker с Compose и токен от [@BotFather](https://t.me/BotFather). Готовый образ [ghcr.io/vfpixdev/dropwire](https://github.com/VFPixDev/Dropwire/pkgs/container/dropwire) доступен для Linux amd64 и arm64.

```bash
git clone https://github.com/VFPixDev/Dropwire.git
cd Dropwire
cp .env.example .env
chmod 600 .env
```

Впишите в `.env` свой `BOT_TOKEN` и числовой Telegram ID в `BOT_ADMIN_IDS`. Для нескольких владельцев разделите ID запятыми. Пустой `TELEGRAM_USER_IDS` разрешает доступ всем пользователям.

```bash
docker compose pull
docker compose up -d
docker compose ps
docker compose logs --tail 30 dropwire-bot
```

Откройте личный чат с ботом, нажмите **Старт** и отправьте ссылку. Для проверки подойдёт `https://youtu.be/jNQXAC9IVRw`. Включать веб-загрузки и получать ключи музыкальных сервисов для первого запуска не требуется.

> [!TIP]
> Для собственной сборки выполните `docker build --pull --no-cache-filter system -t dropwire:local .`, затем `DROPWIRE_IMAGE=dropwire:local docker compose up -d`. Это также позволяет проверить ветку до публикации релиза.

## Источники

| Сервис | Пример ссылки | Что появится в статье |
|---|---|---|
| Twitter / X | `x.com/user/status/123` | Текст, фото, видео, GIF, цитаты, ответы, опросы и перевод |
| YouTube | `youtu.be/VIDEO_ID`, `youtube.com/watch?v=VIDEO_ID` | Обложка, название, канал и доступные метаданные |
| YouTube Shorts | `youtube.com/shorts/VIDEO_ID` | Метка Shorts, переход в вертикальный плеер, выбор качества при включённых загрузках |
| TikTok | `tiktok.com/@user/video/123`, `vm.tiktok.com/…`, `vt.tiktok.com/…` | Видео или обложка, описание, автор и доступная статистика |
| Instagram Reels | `instagram.com/reel/CODE/`, `instagram.com/reels/CODE/` | Видео или обложка, автор и описание |
| Spotify | `open.spotify.com/track/ID`, `spotify.link/…` | Обложка, название, тип записи и доступные сведения об исполнителе |
| SoundCloud | `soundcloud.com/artist/track`, `on.soundcloud.com/…` | Обложка, название, автор и переход в сервис |

Используйте полные ссылки с `https://`. В одном сообщении можно отправить до пяти ссылок по умолчанию. Бот сохраняет порядок, пропускает повторы и прикрепляет комментарий перед первой ссылкой к первой статье, если включена цитата отправителя.

Все карточки используют **Telegram Rich Messages**. Если Telegram отклоняет вложение, бот сохраняет содержимое статьи и ссылку на оригинал. Для TikTok и Reels подходят публичные видео, доступные с сервера без входа в аккаунт. Региональные ограничения, требования авторизации и лимит размера могут помешать воспроизведению. Музыка остаётся в исходном сервисе.

## Настройки

| Команда | Действие |
|---|---|
| `/start` и `/help` | Меню, примеры ссылок и справка |
| `/settings` | Перевод, настройки групп и глобальные параметры |
| `/downloads` | Последние доступные файлы и новые ссылки в личном чате |
| `/del` | Ответьте на статью в группе, чтобы удалить карточки исходного сообщения |
| `/admin` | В личном чате владельца доступны переключатели источников и счётчики |

### Группы и перевод

Добавьте бота в группу. В личном чате откройте **Настройки → Группы**, выберите чат и включите ответы. Управлять профилем может действующий администратор или участник, добавивший бота. Для чтения обычных сообщений проверьте режим приватности бота в BotFather. Если автоматические ответы выключены, упомяните бота вместе со ссылкой.

- Ответы сохраняют тему форума и могут продолжать исходную ветку обсуждения.
- Удаление исходного текста требует соответствующего права Telegram и происходит после успешной обработки всех ссылок. Сообщения с пользовательскими вложениями сохраняются.
- Перевод X выбирается по порядку «группа → отправитель → глобальная настройка». «Выключить» блокирует наследование. «Наследовать» снимает переопределение.
- При отсутствии перевода у FxTwitter бот может отправлять публичный текст поста, цитаты и ответа в MyMemory. Чтобы отключить этот резервный сервис, задайте `TWITTER_TRANSLATION_FALLBACK=0`.

### Inline и медиакэш

В BotFather включите `/setinline`. Введите в любом чате `@имя_бота https://…` и выберите статью. В личных чатах и inline используются компактные настройки без групповых хештегов и цитаты отправителя. Inline показывает только кнопки со ссылками.

Для вложений inline нужны Telegram `file_id`. Бот сохраняет их при обычной отправке. Чтобы готовить ещё не встречавшиеся файлы, создайте закрытый канал, добавьте бота с правами публикации и удаления, откройте **Настройки → Глобальные → Технический медиакэш** и перешлите сообщение из канала. Бот удаляет временные публикации после загрузки. Записи кэша старше 30 дней очищаются автоматически.

### Ключи и загрузки

Полный список переменных приведён в [образце окружения](.env.example).

| Переменная | Назначение |
|---|---|
| `YOUTUBE_API_KEY` | Просмотры, дата и длительность. Без ключа и при ошибке API используется oEmbed |
| `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` | Расширенные сведения Spotify |
| `MAX_LINKS_PER_MESSAGE`, `MAX_MEDIA_MB` | Ограничения на число ссылок и размер медиа |
| `WEB_BASE_URL`, `DOWNLOAD_TOKEN_SECRET` | Адрес сервиса выдачи файлов и отдельный секрет подписи |
| `DOWNLOAD_LINK_TTL_MINUTES`, `DOWNLOAD_FILE_RETENTION_HOURS` | Срок действия ссылки и время хранения файла, по умолчанию 60 минут и 24 часа |

<details>
<summary><strong>Как включить скачивание YouTube и Shorts</strong></summary>

1. Выпустите TLS-сертификат и замените домен и пути сертификата в [конфигурации Nginx](deploy/nginx/dropwire.conf). Для Nginx на хосте оставьте `WEB_BIND_ADDRESS=127.0.0.1`. При размещении в Docker используйте общую сеть и upstream `dropwire-web:8080`.
2. В `.env` задайте `WEB_BASE_URL=https://ваш-домен` и отдельный `DOWNLOAD_TOKEN_SECRET` длиной от 32 символов. Сгенерировать его можно командой `openssl rand -hex 32`.
3. Подключите конфигурацию Nginx, выполните `sudo nginx -t && sudo systemctl reload nginx` и `docker compose up -d`.
4. Отправьте YouTube-ссылку в чат и нажмите **Скачать**. Бот предложит качество в личном чате. Видео готовится в MP4/H.264 с AAC при наличии звука, аудио отдельно в M4A. Сервер поддерживает HTTP Range.

Ссылка даёт доступ к файлу до истечения срока. Не публикуйте её в логах. Пока файл хранится, через `/downloads` можно получить новую ссылку. Подробнее в [памятке по безопасности](.github/SECURITY.md).

</details>

## Обновление

```bash
docker compose pull
docker compose up -d
docker compose ps
```

По умолчанию используется `latest`. Для фиксации версии или отката укажите в `.env` значение `DROPWIRE_IMAGE=ghcr.io/vfpixdev/dropwire:1.4.2`, подставив нужную версию из [релизов](https://github.com/VFPixDev/Dropwire/releases). Перед обновлением сохраните резервную копию тома `data`. Бот работает в режиме polling, оставляйте один экземпляр на токен.

## Разработка

Для локальной разработки нужны Python 3.15, FFmpeg с ffprobe и Deno для YouTube.

```bash
python3.15 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
ruff check .
bandit -q -r src
```

В Windows создайте окружение через `py -3.15 -m venv .venv` и активируйте его командой `.\.venv\Scripts\Activate.ps1`. Автотесты работают без локального `.env`.

### CI и релизы

В pull request запускаются [проверки Python и контейнера](.github/workflows/ci.yml). После попадания изменений в `main` [Release](.github/workflows/release.yml) повторяет проверки, собирает Linux amd64 и arm64, публикует образы в GHCR и создаёт GitHub Release для проверенного коммита с автоматически собранными примечаниями.

Версию определяют заголовки коммитов с последнего стабильного тега. Например, после `v1.4.2` заголовок `fix: …` даст `v1.4.3`, `feat: …` даст `v1.5.0`, а `feat!: …` даст `v2.0.0`. Для squash merge сохраняйте префикс в заголовке PR. Поддерживаются и ручные аннотированные теги `vX.Y.Z`. Образ получает теги полной версии, серии, основной версии и `latest`. Развёртывание на сервере выполняется отдельно.

[Проверки и диагностика](docs/TESTING.md) · [Аудит](docs/AUDIT-2026-12-29.md) · [Планы](docs/ROADMAP.md) · [MIT](LICENSE)
