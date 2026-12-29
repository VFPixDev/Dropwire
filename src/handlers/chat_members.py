"""Handlers for bot membership changes in chats."""

import logging

from src.telegram_runtime import ContextTypes, Update

from src.services.database import Database

logger = logging.getLogger(__name__)

ACTIVE_BOT_STATUSES = {"member", "administrator"}


def _active(member) -> bool:
    return member.status in ACTIVE_BOT_STATUSES or (member.status == "restricted" and member.is_member)


async def handle_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Remember which user added Dropwire to which group."""
    event = update.my_chat_member
    if event is None or event.chat.type not in {"group", "supergroup"}:
        return

    database = context.application.bot_data.get("database")
    if not isinstance(database, Database):
        return

    was_active = _active(event.old_chat_member)
    chat = event.chat

    if _active(event.new_chat_member):
        await database.upsert_group(chat.id, chat.title or str(chat.id), chat.type)
        if not was_active:
            await database.link_user_group(event.from_user.id, chat.id, "adder")
            logger.info("Группа %s привязана к пользователю %s", chat.id, event.from_user.id)
        return

    if was_active:
        await database.unlink_group_users(chat.id)
        logger.info("Группа %s отвязана: бот удален из чата", chat.id)
