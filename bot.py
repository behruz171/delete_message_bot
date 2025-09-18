import asyncio
import logging
import os
from typing import Iterable
import contextlib

from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ParseMode, ContentType, ChatType
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import CommandStart, Command
from aiogram.types import Message, ChatMemberUpdated
from dotenv import load_dotenv
import aiosqlite

# Load .env if present
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is not set. Create a .env file or set environment variable BOT_TOKEN.")

DB_PATH = os.getenv("DB_PATH", "bot.db")

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("join_cleaner_bot")

router = Router()

# Content types that are considered service messages we want to remove
SERVICE_CONTENT_TYPES: set[ContentType] = {
    ContentType.NEW_CHAT_MEMBERS,
    ContentType.LEFT_CHAT_MEMBER,
    ContentType.NEW_CHAT_TITLE,
    ContentType.NEW_CHAT_PHOTO,
    ContentType.DELETE_CHAT_PHOTO,
    ContentType.GROUP_CHAT_CREATED,
    ContentType.SUPERGROUP_CHAT_CREATED,
    ContentType.CHANNEL_CHAT_CREATED,
    ContentType.MESSAGE_AUTO_DELETE_TIMER_CHANGED,
    ContentType.SUCCESSFUL_PAYMENT,
    ContentType.INVOICE,
    ContentType.PINNED_MESSAGE,
}


def _is_service_message(msg: Message) -> bool:
    try:
        return msg.content_type in SERVICE_CONTENT_TYPES
    except Exception:
        return False


# -------------------- DB LAYER --------------------
async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS chats (
                chat_id INTEGER PRIMARY KEY,
                chat_type TEXT NOT NULL,
                title TEXT,
                enabled INTEGER NOT NULL DEFAULT 1,
                updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now'))
            )
            """
        )
        await db.commit()


async def upsert_chat(chat_id: int, chat_type: str, title: str | None) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO chats(chat_id, chat_type, title, enabled, updated_at)
            VALUES(?, ?, ?, COALESCE((SELECT enabled FROM chats WHERE chat_id = ?), 1), strftime('%s','now'))
            ON CONFLICT(chat_id) DO UPDATE SET
                chat_type=excluded.chat_type,
                title=excluded.title,
                updated_at=excluded.updated_at
            """,
            (chat_id, chat_type, title, chat_id),
        )
        await db.commit()


async def set_enabled(chat_id: int, enabled: bool) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE chats SET enabled = ?, updated_at = strftime('%s','now') WHERE chat_id = ?",
            (1 if enabled else 0, chat_id),
        )
        await db.commit()


async def is_enabled(chat_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT enabled FROM chats WHERE chat_id = ?", (chat_id,)) as cur:
            row = await cur.fetchone()
            if row is None:
                # default enabled if not registered yet
                return True
            return bool(row[0])


@router.message(CommandStart())
async def start_cmd(message: Message):
    # Respond in private chats only; in groups just delete the /start to keep chat clean if possible
    if message.chat.type in (ChatType.PRIVATE,):
        await message.answer(
            "Assalomu alaykum! Men guruh va kanallardagi xizmat (join/leave va hokazo) xabarlarini o'chirib turaman.\n\n"
            "Iltimos, meni guruhga/kanelga admin qilib qo'ying va Delete messages huquqini bering."
        )
    else:
        # Try to delete /start in groups to keep things clean
        with contextlib.suppress(Exception):
            await message.delete()


@router.my_chat_member()
async def on_my_chat_member(event: ChatMemberUpdated):
    # Register or update chat in DB whenever bot's rights change or it's added/removed
    chat = event.chat
    title = getattr(chat, "title", None)
    await upsert_chat(chat.id, chat.type, title)
    logger.info(f"Registered/updated chat {chat.id} ({chat.type}) in DB")

@router.message(F.content_type.in_(SERVICE_CONTENT_TYPES))
async def remove_service_messages(message: Message, bot: Bot):
    # Only act if enabled for this chat
    if not await is_enabled(message.chat.id):
        return
    # Optional: restrict to groups/supergroups where such messages appear
    if message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    # Try to delete the service message silently
    with contextlib.suppress(Exception):
        await message.delete()


@router.message(F.new_chat_members)
async def remove_join_messages_via_field(message: Message):
    if not await is_enabled(message.chat.id):
        return
    if message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    # Some clients mark joins via field rather than content type; handle as well
    with contextlib.suppress(Exception):
        await message.delete()


async def _is_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return member.status in {"creator", "administrator"}
    except Exception:
        return False


@router.message(Command("enable"))
async def enable_cmd(message: Message, bot: Bot):
    if message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        await message.answer("Bu buyruq faqat guruh/superguruhda ishlaydi.")
        return
    if not await _is_admin(bot, message.chat.id, message.from_user.id):
        await message.answer("Faqat admin ishlata oladi.")
        return
    await upsert_chat(message.chat.id, message.chat.type, getattr(message.chat, "title", None))
    await set_enabled(message.chat.id, True)
    with contextlib.suppress(Exception):
        await message.delete()
    await message.answer("Xizmat xabarlari o'chirish yoqildi ✅")


@router.message(Command("disable"))
async def disable_cmd(message: Message, bot: Bot):
    if message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        await message.answer("Bu buyruq faqat guruh/superguruhda ishlaydi.")
        return
    if not await _is_admin(bot, message.chat.id, message.from_user.id):
        await message.answer("Faqat admin ishlata oladi.")
        return
    await upsert_chat(message.chat.id, message.chat.type, getattr(message.chat, "title", None))
    await set_enabled(message.chat.id, False)
    with contextlib.suppress(Exception):
        await message.delete()
    await message.answer("Xizmat xabarlari o'chirish o'chirildi ⛔")


async def main() -> None:
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)

    await init_db()
    logger.info("Bot is starting. Make sure the bot is admin with Delete messages permission in the target chat.")
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped.")
