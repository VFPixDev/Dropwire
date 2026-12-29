# Testing Dropwire

## Automated

Activate the [development environment](../README.md#разработка) before running these commands. The offline media smoke test uses a dummy token and runs inside the production image.

```bash
python -m pytest -q
ruff check .
bandit -q -r src
python -m pip check
pip-audit -r requirements.txt
docker compose config --quiet
docker build --pull --no-cache-filter system -t dropwire:local .
docker run --rm -i --network none --read-only --tmpfs /tmp:mode=1777 \
  -e BOT_TOKEN=123:test dropwire:local python - < scripts/smoke_media.py
docker scout cves dropwire:local --only-severity critical,high
```

Live checks use public samples. The optional smoke_rich command sends and deletes a real test article in the first configured admin chat. Run it only with an authorized test account.

```bash
docker run --rm --env-file .env -v "${PWD}/scripts:/app/scripts:ro" dropwire:local python -m scripts.smoke_providers
docker run --rm --env-file .env -v "${PWD}/scripts:/app/scripts:ro" dropwire:local python -m scripts.smoke_inline
docker run --rm -i --env-file .env dropwire:local python - < scripts/smoke_rich.py
docker run --rm -i --env-file .env --tmpfs /tmp:size=512m,mode=1777 dropwire:local python - < scripts/smoke_download.py
```

GitHub Actions reads the Python version from the Dockerfile and runs the automated checks on pull requests, pushes to `main` and release tags. CI scans the image with Trivy. Live provider checks are manual.

## Telegram Acceptance

1. Open `/start` in DM and verify Settings, Translation, Downloads and Help.
2. As the configured owner, open `/admin`, toggle one provider off and on, and verify the status text changes.
3. Send one public link from each provider and verify title, author, artwork/media, original button and hashtags.
4. In a group with sender quotes enabled, send `comment + link` and verify the sender quote. Repeat with name, username and mention modes.
5. Send two different supported links in one message and verify exactly one card per unique link.
6. Add the bot to a group. Verify a normal member cannot edit group settings or group translation.
7. Verify the bot adder and a Telegram administrator can edit that group from the bot DM.
8. Verify personal translation in a group affects only that user's links and group translation affects the group.
9. Start a YouTube download, choose a quality twice and verify only one job starts.
10. Open the signed link on iPhone Safari, download it, seek in the video and open it in the native player.
11. Open `/downloads` and verify a fresh link can be issued while the retained file exists.
12. Inspect `docker compose logs --tail 200`; there should be no tracebacks, leaked secrets or restart loop.
13. Connect a private technical cache channel from the owner settings and verify the bot has posting and deletion rights. Request previously uncached inline media and confirm no staging message remains in the channel.
14. Type `@dropwire_bot <public Twitter link>` in another chat and verify video plus photos appear in one Rich Message collage with the original button below it.
15. Verify a quoted post and a reply include the referenced post text and media inside one quotation block, with exactly one visual interval for a media-only post.
16. Verify a Twitter GIF plays as an animation and a normal video keeps its original aspect ratio.
17. In a group, reply `/del` to a card as its requester and verify the article is deleted while the original link remains. Verify another regular member cannot delete it and a group administrator can.
18. Send a YouTube link and verify the full-size thumbnail, linked channel, absolute publication date and the Open / Download buttons in one row when both the API key and WEB_BASE_URL are configured. Inline mode must expose only the source link.
19. Simulate an unavailable Twitter attachment and verify the other attachments remain in their original sections, the card keeps its Rich Message layout and the original button remains available. No album, pointing-finger message or separate button message should appear.
20. Disable personal or group translation while global translation is enabled; verify it stays disabled in that scope. A DeepL service notice must never replace post or quote text or create a translation attribution.
21. Send several links with one unavailable or beyond the per-message limit; verify the original message remains. Repeat with links in a media caption and an uppercase bot mention.
22. Enable replies and source-message removal in a group. Reply to another person's message with a supported link; verify the card replies to that person's message, stays in the same topic, and only the sender's text link is removed. Repeat for Twitter, YouTube, Spotify and SoundCloud, and verify a user attachment with a caption link is retained. A plain topic message must not accidentally reply to the topic-creation service message.

23. Send a public TikTok, Instagram Reel and YouTube Short. Check that the article plays the MP4 directly with the original sound and keeps its aspect ratio. Compare speech and music for a TikTok with a separate soundtrack. Repeat with a cached result and a short link. For a restricted Reel, check the guest-access notice and original link. For ordinary YouTube watch URLs, verify the thumbnail remains.
24. Try Spotify and SoundCloud with and without cached artwork. Verify that inline results and ordinary cards stay Rich Messages, including after an image rejection.
25. Exit cache binding using Cancel, then send a link. Verify the bot processes it normally. A public staging channel should be rejected.

## Expected Limitations

- Twitter fetches posts through FxTwitter's JSON endpoint with an HTML fallback. When FxTwitter has no usable translation, the MyMemory fallback is subject to its service quota, request time budget, and text length limit.
- Uncached inline attachments for all sources require a private technical cache channel. Staging messages are deleted immediately after Telegram returns reusable file identifiers; Twitter keeps a Rich Message with available media and an original-link button when an attachment cannot be prepared.
- Spotify duration and richer artist data require optional Spotify API credentials; basic cards do not.
- SoundCloud oEmbed does not always provide duration.
- Mobile downloads require a public HTTPS `WEB_BASE_URL`; `localhost` works only on the Docker host.
