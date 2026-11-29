"""Replace the previous bot message in private chats only."""
import asyncio
import logging

from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.methods import DeleteMessage
from aiogram.types import Message

LOGGER = logging.getLogger(__name__)


class PrivateChatMessageCleanup(BaseRequestMiddleware):
    """Keep one latest bot-sent message per private chat during this process."""

    def __init__(self) -> None:
        self._last_message_ids: dict[int, int] = {}
        self._locks: dict[int, asyncio.Lock] = {}

    async def __call__(self, make_request, bot, method):
        if isinstance(method, DeleteMessage):
            return await make_request(bot, method)
        chat_id = getattr(method, "chat_id", None)
        if not isinstance(chat_id, int) or chat_id <= 0:
            return await make_request(bot, method)

        lock = self._locks.setdefault(chat_id, asyncio.Lock())
        async with lock:
            result = await make_request(bot, method)
            if not isinstance(result, Message) or result.chat.type != "private":
                return result

            previous_id = self._last_message_ids.get(chat_id)
            self._last_message_ids[chat_id] = result.message_id
            if previous_id and previous_id != result.message_id:
                try:
                    await bot.delete_message(chat_id, previous_id)
                except Exception:
                    LOGGER.debug(
                        "Could not delete previous private bot message %s in chat %s",
                        previous_id,
                        chat_id,
                        exc_info=True,
                    )
            return result
