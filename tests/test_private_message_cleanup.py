import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from aiogram.methods import DeleteMessage
from aiogram.types import Chat, Message, User

from private_message_cleanup import PrivateChatMessageCleanup


def private_message(message_id: int) -> Message:
    return Message(
        message_id=message_id,
        date=datetime.now(timezone.utc),
        chat=Chat(id=12345, type="private"),
        from_user=User(id=12345, is_bot=False, first_name="User"),
        text="Bot reply",
    )


class FakeBot:
    def __init__(self):
        self.deleted = []

    async def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))


class PrivateChatCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_private_reply_deletes_previous_bot_reply(self):
        middleware = PrivateChatMessageCleanup()
        bot = FakeBot()
        replies = iter([private_message(10), private_message(11)])

        async def make_request(_bot, _method):
            return next(replies)

        await middleware(make_request, bot, SimpleNamespace(chat_id=12345))
        await middleware(make_request, bot, SimpleNamespace(chat_id=12345))

        self.assertEqual(bot.deleted, [(12345, 10)])

    async def test_group_messages_are_not_tracked_or_deleted(self):
        middleware = PrivateChatMessageCleanup()
        bot = FakeBot()

        async def make_request(_bot, _method):
            return True

        await middleware(make_request, bot, SimpleNamespace(chat_id=-100123))
        self.assertEqual(bot.deleted, [])
        self.assertEqual(middleware._last_message_ids, {})

    async def test_delete_request_bypasses_cleanup_lock(self):
        middleware = PrivateChatMessageCleanup()
        bot = FakeBot()
        called = False

        async def make_request(_bot, method):
            nonlocal called
            called = True
            return True

        await middleware(make_request, bot, DeleteMessage(chat_id=12345, message_id=10))
        self.assertTrue(called)


if __name__ == "__main__":
    unittest.main()
