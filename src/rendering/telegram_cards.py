from __future__ import annotations

from src.telegram_ui import InlineKeyboardButton, InlineKeyboardMarkup

from src.models.media_card import Button, MediaCard


def build_card_keyboard(card: MediaCard) -> InlineKeyboardMarkup | None:
    buttons = [telegram_button for button in card.buttons if (telegram_button := _build_button(button))]
    if not buttons:
        return None
    if card.source == "youtube":
        return InlineKeyboardMarkup([buttons])
    return InlineKeyboardMarkup([[button] for button in buttons])


def _build_button(button: Button) -> InlineKeyboardButton | None:
    if button.url:
        return InlineKeyboardButton(button.text, url=button.url)
    if button.callback_data:
        return InlineKeyboardButton(button.text, callback_data=button.callback_data)
    return None
