import logging
from dataclasses import dataclass
from typing import Optional
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from config import config
from database import db
from bot.services import index_manager, index_renderer, main_index_manager, message_manager
from bot.utils.telegram import build_post_url

try:
    from database.templates import get_resolved_template
except ImportError:
    get_resolved_template = None

try:
    from database.message_registry import register_message
except ImportError:
    try:
        from database.db import register_message
    except ImportError:
        register_message = None

logger = logging.getLogger(__name__)


@dataclass
class PublishResult:
    success: bool
    error_message: str | None = None
    post_url: str | None = None
    subject_index_url: str | None = None
    message_id: int | None = None


async def get_next_number(subject_id: int, content_kind: str) -> int:
    if content_kind == "guide":
        return 1
    try:
        return await db.get_next_item_number(config.database_path, subject_id, content_kind)
    except Exception as e:
        logger.error("Failed to calculate next item number for subject %s: %s", subject_id, e)
        return 1


async def check_lecture_conflict(
    subject_id: int,
    content_kind: str,
    item_number: int,
) -> dict | None:
    try:
        return await db.get_lecture_by_kind_and_num(
            config.database_path,
            subject_id,
            content_kind,
            item_number,
        )
    except Exception as e:
        logger.error("Error while checking lecture conflict: %s", e)
        return None


async def publish_lecture(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    file_id: str,
    content_type: str,
    dept_id: int,
    dept_name: str,
    subject_id: int,
    subject_name: str,
    content_kind: str,
    item_number: int,
    silent: bool = False,
    replace_mode: bool = False,
    existing_message_id: int | None = None,
    item_title: str | None = None,
    custom_symbol: str | None = None,
) -> PublishResult:
    library_ch = index_manager.get_index_channel() or index_manager.get_main_channel()
    library_user = getattr(config, "index_channel_username", None)
    main_ch = index_manager.get_main_channel()

    if not library_ch:
        return PublishResult(
            success=False,
            error_message="لم يتم تحديد معرّف قناة المكتبة INDEX_CHANNEL_ID في الإعدادات.",
        )

    if replace_mode and existing_message_id:
        try:
            await message_manager.delete_message(bot, library_ch, existing_message_id)
            logger.info("Deleted previous lecture message %s for replacement.", existing_message_id)
        except Exception as e:
            logger.warning("Could not delete old message %s before replacing: %s", existing_message_id, e)

    try:
        dept_index_url = None
        if hasattr(index_manager, "get_department_index_url"):
            try:
                dept_index_url = await index_manager.get_department_index_url(bot, dept_id)
            except Exception:
                dept_index_url = None

        tmpl = None
        if get_resolved_template:
            try:
                tmpl = await get_resolved_template(config.database_path, target_type="subject", target_id=subject_id)
            except Exception:
                tmpl = None

        caption = index_renderer.render_lecture_caption(
            subject_name=subject_name,
            content_kind=content_kind,
            item_number=item_number,
            dept_name=dept_name,
            dept_index_url=dept_index_url,
            template=tmpl,
            item_title=item_title,
            custom_symbol=custom_symbol,
            include_title=False,
        )
    except Exception as e:
        logger.error("Failed to render caption for lecture publish: %s", e)
        return PublishResult(success=False, error_message="حدث خطأ أثناء بناء وتنسيق كابشن المنشور.")

    sent_msg = await message_manager.send_file(
        bot=bot,
        chat_id=library_ch,
        file_id=file_id,
        content_type=content_type,
        caption=caption,
        parse_mode="HTML",
        silent=silent,
    )

    if not sent_msg or not sent_msg.message_id:
        return PublishResult(
            success=False,
            error_message="فشل إرسال الملف إلى قناة المكتبة. تأكد من صلاحية النشر للبوت.",
        )

    post_url = build_post_url(library_ch, library_user, sent_msg.message_id)

    try:
        try:
            lecture_id = await db.add_or_replace_lecture(
                db_path=config.database_path,
                subject_id=subject_id,
                content_kind=content_kind,
                item_number=item_number,
                file_id=file_id,
                content_type=content_type,
                message_id=sent_msg.message_id,
                post_url=post_url,
                title=item_title or "",
            )
        except TypeError:
            lecture_id = await db.add_or_replace_lecture(
                db_path=config.database_path,
                subject_id=subject_id,
                content_kind=content_kind,
                item_number=item_number,
                file_id=file_id,
                content_type=content_type,
                message_id=sent_msg.message_id,
                post_url=post_url,
            )

        async with db.get_db(config.database_path) as conn:
            try:
                await conn.execute("ALTER TABLE lectures ADD COLUMN channel_id TEXT DEFAULT '';")
            except Exception:
                pass
            try:
                await conn.execute(
                    "UPDATE lectures SET channel_id = ? WHERE subject_id = ? AND item_number = ? AND content_kind = ?;",
                    (str(library_ch), subject_id, item_number, content_kind),
                )
                await conn.commit()
            except Exception:
                pass

    except Exception as e:
        logger.error("Failed to persist lecture in DB: %s", e)
        return PublishResult(
            success=True,
            post_url=post_url,
            message_id=sent_msg.message_id,
            error_message="تم نشر الملف ولكن تعذر حفظ بياناته في قاعدة البيانات.",
        )

    if register_message:
        try:
            await register_message(
                db_path=config.database_path,
                entity_type="lecture",
                entity_id=lecture_id,
                channel_id=str(library_ch),
                message_id=sent_msg.message_id,
                message_type="file",
            )
        except Exception:
            pass

    # Ordinary files remain canonical in the library.  Summaries are important
    # enough to be mirrored automatically in the main channel as well.
    mirrored_message_id = 0
    if (
        str(content_kind or "").lower() in ("summary", "lab_summary")
        and main_ch
        and str(main_ch) != str(library_ch)
    ):
        try:
            copied = await bot.copy_message(
                chat_id=main_ch,
                from_chat_id=library_ch,
                message_id=sent_msg.message_id,
                disable_notification=True,
            )
            mirrored_message_id = int(copied.message_id)
            if register_message:
                await register_message(
                    db_path=config.database_path,
                    entity_type="lecture",
                    entity_id=lecture_id,
                    channel_id=str(main_ch),
                    message_id=mirrored_message_id,
                    message_type="summary_copy",
                )
        except Exception as error:
            logger.warning("Summary saved in library but main-channel copy failed: %s", error)

    subject_index_url = None
    try:
        subject_index_url = await index_manager.update_subject_index(bot, subject_id)
        await index_manager.update_department_combined_index(bot, dept_id)
    except Exception as e:
        logger.warning("Non-critical: Failed to update secondary index messages: %s", e)

    try:
        await main_index_manager.sync_main_index(bot, force_recreate=False)
    except Exception as e:
        logger.warning("Non-critical: Main index sync skipped or failed: %s", e)

    action_type = "نشر ملف (صامت)" if silent else "نشر ملف (مع إشعار)"
    if replace_mode:
        action_type = f"استبدال ملف ({'صامت' if silent else 'مع إشعار'})"

    try:
        async with db.get_db(config.database_path) as conn:
            await conn.execute(
                """
                INSERT INTO admin_actions (admin_id, admin_name, action_type, details)
                VALUES (?, ?, ?, ?);
                """,
                (
                    admin_id,
                    admin_name,
                    action_type,
                    f"{subject_name} / {content_kind} #{item_number} [Msg: {sent_msg.message_id}]",
                ),
            )
            await conn.commit()
    except Exception as e:
        logger.warning("Could not log publish action to admin_actions: %s", e)

    return PublishResult(
        success=True,
        post_url=post_url,
        subject_index_url=subject_index_url,
        message_id=sent_msg.message_id,
    )
