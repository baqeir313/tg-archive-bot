import asyncio
import logging
import re
import sys
import unicodedata
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChat

from config import config

try:
    from database.connections import init_db
except ImportError:
    from database.db import init_db

try:
    from database.migrations import migrate_schema
except ImportError:
    async def migrate_schema(db_path: str) -> bool:
        return True

from bot.errors import register_error_handlers
from bot.middlewares import register_middlewares

# الراوتر الأم الحقيقي والجامع لكافة ملفات المشرفين
from bot.handlers import router as root_handlers_router


DEFAULT_DEPARTMENTS = (
    "نظم المعلومات التطبيقية",
    "علم البيانات",
    "الفلسفة وعلم الاجتماع",
    "المحاسبة والمصارف",
    'إدارة الأعمال والتجارة الإلكترونية',
    "البيانات الضخمة",
    "التطبيقات الطبية الحيوية",
    "التطبيقات الهندسية",
)


def _department_key(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = re.sub(r"[\u064b-\u065f\u0670\u0640]", "", text)
    text = text.translate(str.maketrans("أإآٱىة", "اااايه"))
    text = re.sub(r"^\s*قسم\s+", "", text)
    return " ".join(text.casefold().split())


async def ensure_default_departments() -> None:
    from database import db

    existing = await db.get_departments(config.database_path)
    keys = {_department_key(item["name"]) for item in existing}
    for name in DEFAULT_DEPARTMENTS:
        if _department_key(name) not in keys:
            created = await db.add_department(config.database_path, name)
            if created:
                keys.add(_department_key(name))


def setup_logging() -> None:
    log_dir = Path(__file__).resolve().parent / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            RotatingFileHandler(
                log_dir / "bot.log",
                maxBytes=5 * 1024 * 1024,
                backupCount=5,
                encoding="utf-8",
            ),
        ],
    )
    logging.getLogger("aiosqlite").setLevel(logging.WARNING)
    logging.getLogger("aiogram.event").setLevel(logging.INFO)


def setup_routers(dp: Dispatcher) -> None:
    logger = logging.getLogger("setup_routers")

    # ربط الراوتر الجامع فقط ومنع أي تكرار
    if root_handlers_router and root_handlers_router.parent_router is None:
        dp.include_router(root_handlers_router)
        logger.info("Successfully mounted root_handlers_router to Dispatcher.")


async def verify_channel_access(bot: Bot, bot_id: int) -> None:
    logger = logging.getLogger("startup_check")
    channels = [
        ("Main Channel", getattr(config, "main_channel_id", None)),
        ("Index Channel", getattr(config, "index_channel_id", None)),
    ]

    for title, ch_id in channels:
        if not ch_id:
            continue
        try:
            chat = await bot.get_chat(ch_id)
            member = await bot.get_chat_member(chat_id=chat.id, user_id=bot_id)
            if getattr(member, "status", "") in ("administrator", "creator"):
                logger.info("%s ready: '%s' (ID: %s)", title, chat.title, chat.id)
            else:
                logger.warning("Bot lacks administrative privileges in %s (%s).", title, ch_id)
        except Exception as e:
            logger.warning("Could not verify %s (%s): %s", title, ch_id, e)


async def setup_admin_commands(bot: Bot) -> None:
    student_commands = [
        BotCommand(command="start", description="فتح البوت وعرض موادي"),
        BotCommand(command="student", description="تصفّح المواد والمحاضرات"),
        BotCommand(command="settings", description="تغيير القسم والمرحلة والكورس"),
    ]
    try:
        await bot.set_my_commands(commands=student_commands, scope=BotCommandScopeAllPrivateChats())
    except Exception as e:
        logging.getLogger("startup_check").warning("Could not set student commands: %s", e)
    commands = [
        BotCommand(command="admin", description="لوحة تحكم المشرف الشاملة"),
        BotCommand(command="import", description="استيراد أرشيف وروابط الفهارس"),
        BotCommand(command="upload", description="رفع ونشر ملف محاضرة"),
        BotCommand(command="broadcast", description="نشر تبليغ للقناة"),
        BotCommand(command="cancel", description="إلغاء العملية الجارية والعودة"),
    ] + student_commands
    admin_ids = getattr(config, "admin_ids", [])
    for admin_id in admin_ids:
        try:
            await bot.set_my_commands(
                commands=commands,
                scope=BotCommandScopeChat(chat_id=admin_id),
            )
        except Exception as e:
            logging.getLogger("startup_check").debug(
                "Could not set commands for admin %s: %s", admin_id, e
            )


async def synchronize_managed_indexes(bot: Bot) -> None:
    """Silently migrate/update managed index posts after an upgrade."""
    logger = logging.getLogger("startup_sync")
    try:
        from database import db
        from bot.services import exam_hub, index_manager, main_index_manager

        await main_index_manager.sync_main_index(bot, force_create=True)
        departments = await db.get_departments(config.database_path)
        for department in departments:
            try:
                await index_manager.update_department_combined_index(
                    bot,
                    int(department["id"]),
                )
            except Exception:
                logger.exception(
                    "Could not synchronize department index %s",
                    department["id"],
                )
        await main_index_manager.sync_main_index(bot, force_create=True)
        await exam_hub.sync_exam_bank(bot, config.database_path)
        logger.info("Managed main, department and exam-bank indexes synchronized.")
    except Exception:
        logger.exception("Managed index startup synchronization was not completed.")


async def on_startup(bot: Bot, dispatcher: Dispatcher) -> None:
    logger = logging.getLogger("startup")
    logger.info("Starting initialization sequences...")

    try:
        await init_db(config.database_path)
        logger.info("Database connection verified at: %s", config.database_path)
    except Exception as e:
        logger.critical("Database initialization failed: %s", e, exc_info=True)
        sys.exit(1)

    try:
        migration_ok = await migrate_schema(config.database_path)
        if migration_ok:
            logger.info("Database schema and performance indexes verified.")
        else:
            logger.warning("Database schema migration reported warnings.")
    except Exception as e:
        logger.error("Error during schema migration: %s", e)

    await ensure_default_departments()

    # Initialize the feature schemas at startup so legacy databases are
    # upgraded before an administrator presses any Exam Hub or approval button.
    from database import approvals as approvals_db
    from database import audit_log as audit_log_db
    from database import classroom_inbox as classroom_inbox_db
    from database import exam_hub as exam_hub_db
    from database.student_profiles import init_student_profiles_schema

    await approvals_db.ensure_approval_schema(config.database_path)
    await audit_log_db.ensure_audit_tables(config.database_path)
    await exam_hub_db.init_exam_hub_schema(config.database_path)
    await init_student_profiles_schema(config.database_path)
    await classroom_inbox_db.init_classroom_inbox_schema(config.database_path)

    bot_user = await bot.get_me()
    logger.info("Bot authenticated: @%s (ID: %s)", bot_user.username, bot_user.id)

    await verify_channel_access(bot, bot_user.id)
    await setup_admin_commands(bot)
    # await synchronize_managed_indexes(bot) # تم تعطيل النشر التلقائي عند الإقلاع
    logger.info("Startup sequences successfully finished.")


async def on_shutdown(bot: Bot, dispatcher: Dispatcher) -> None:
    logger = logging.getLogger("shutdown")
    logger.info("Shutting down bot session...")
    if dispatcher.storage:
        await dispatcher.storage.close()
    await bot.session.close()
    logger.info("Sessions and connection pools closed cleanly.")


def _mask_proxy_url(proxy_url: str) -> str:
    from urllib.parse import urlsplit
    parsed = urlsplit(proxy_url)
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    scheme = parsed.scheme or "proxy"
    return f"{scheme}://{host}{port}"


async def main() -> None:
    setup_logging()
    logger = logging.getLogger("main")
    logger.info("Booting Academic Archiving System...")

    import os
    proxy_url = os.getenv('TG_PROXY', '').strip()
    bot_kwargs = {'token': config.bot_token, 'default': DefaultBotProperties(parse_mode=ParseMode.HTML)}
    if proxy_url:
        from aiogram.client.session.aiohttp import AiohttpSession
        bot_kwargs['session'] = AiohttpSession(proxy=proxy_url)
        logger.info('Using Telegram proxy: %s', _mask_proxy_url(proxy_url))
    bot = Bot(**bot_kwargs)
    storage = MemoryStorage()
    dp = Dispatcher(storage=storage)

    register_error_handlers(dp)
    register_middlewares(dp)
    setup_routers(dp)

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

    drop_pending = os.getenv("DROP_PENDING_UPDATES", "").strip().lower() in ("1", "true", "yes")
    try:
        await bot.delete_webhook(drop_pending_updates=drop_pending)
        logger.info("Webhook cleared (drop_pending_updates=%s). Starting long polling...", drop_pending)
        await dp.start_polling(
            bot,
            allowed_updates=dp.resolve_used_update_types(),
        )
    except Exception as e:
        logger.critical("Fatal runtime exception: %s", e, exc_info=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logging.info("Bot execution terminated gracefully.")
