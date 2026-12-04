import asyncio
from collections import defaultdict
from dataclasses import dataclass
import logging
from typing import Any, Dict, List, Optional, Union
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest

from config import config
from database import db
from database.db import get_db
from database.templates import get_resolved_template
from bot.services import index_manager, index_renderer, main_index_manager, message_manager

try:
    from bot.utils.telegram import build_post_url
except ImportError:
    def build_post_url(channel_id: Union[str, int], username: Optional[str], message_id: int) -> str:
        if username:
            clean_u = str(username).lstrip("@")
            return f"https://t.me/{clean_u}/{message_id}"
        ch_str = str(channel_id).strip()
        if ch_str.startswith("-100"):
            return f"https://t.me/c/{ch_str[4:]}/{message_id}"
        return f"https://t.me/{ch_str}/{message_id}"

try:
    from database.audit_log import log_admin_action
except ImportError:
    async def log_admin_action(*args, **kwargs):
        pass

try:
    from database.message_registry import mark_message_deleted, update_message_pin_state
except ImportError:
    mark_message_deleted = None
    update_message_pin_state = None

try:
    from database.message_registry import get_registered_messages, delete_entity_messages
except ImportError:
    get_registered_messages = None
    delete_entity_messages = None

logger = logging.getLogger(__name__)

_lecture_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


@dataclass
class LectureResult:
    success: bool
    lecture_id: Optional[int] = None
    error_message: Optional[str] = None
    post_url: Optional[str] = None
    subject_index_url: Optional[str] = None
    message_id: Optional[int] = None
    is_pinned: Optional[bool] = None


async def _safe_db_call(func, *args, **kwargs) -> Any:
    if not func:
        return None
    try:
        return await func(*args, **kwargs)
    except TypeError:
        db_path = getattr(config, "database_path", None)
        if args and args[0] == db_path:
            return await func(*args[1:], **kwargs)
        raise


async def get_lecture_by_id(lecture_id: int) -> Optional[Dict[str, Any]]:
    try:
        res = await _safe_db_call(db.get_lecture_by_id, config.database_path, lecture_id)
        return dict(res) if res else None
    except Exception as e:
        logger.error("Failed to fetch lecture %s: %s", lecture_id, e)
        return None


async def get_lectures_by_subject(subject_id: int) -> List[Dict[str, Any]]:
    try:
        rows = await _safe_db_call(db.get_lectures_for_subject, config.database_path, subject_id) or []
        return [dict(r) for r in rows]
    except Exception as e:
        logger.error("Failed to fetch lectures for subject %s: %s", subject_id, e)
        return []


async def _rebuild_and_edit_caption(
    bot: Bot,
    lecture: Dict[str, Any],
    new_number: Optional[int] = None,
    new_title: Optional[str] = None,
    new_symbol: Optional[str] = None,
    new_scope: Optional[str] = None,
) -> bool:
    dept_id = lecture.get("department_id")
    subject_id = lecture.get("subject_id")

    dept_combined_url = await index_manager.get_department_index_url(bot, dept_id) if dept_id else None

    tmpl = await get_resolved_template(
        config.database_path,
        subject_id=subject_id,
        department_id=dept_id,
    )

    item_number = new_number if new_number is not None else lecture.get("item_number", 1)
    item_title = new_title if new_title is not None else lecture.get("title")
    custom_symbol = new_symbol if new_symbol is not None else lecture.get("custom_symbol")
    symbol_scope = new_scope if new_scope is not None else lecture.get("symbol_scope", "both")

    new_caption = index_renderer.render_lecture_caption(
        subject_name=lecture.get("subject_name", ""),
        content_kind=lecture.get("content_kind", "lecture"),
        item_number=item_number,
        dept_name=lecture.get("department_name", ""),
        dept_index_url=dept_combined_url,
        template=tmpl,
        item_title=item_title,
        custom_symbol=custom_symbol,
        symbol_scope=symbol_scope,
    )

    channel_id = lecture.get("channel_id") or index_manager.get_index_channel()
    msg_id = lecture.get("message_id")

    if not channel_id or not msg_id:
        return False

    return await message_manager.edit_caption(
        bot=bot,
        chat_id=channel_id,
        message_id=msg_id,
        caption=new_caption,
        parse_mode="HTML",
    )


async def update_lecture_number(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    lecture_id: int,
    new_number: int,
) -> LectureResult:
    if new_number <= 0:
        return LectureResult(
            success=False,
            error_message="يجب أن يكون رقم المحاضرة رقماً صحيحاً وموجباً.",
        )

    async with _lecture_locks[lecture_id]:
        lecture = await get_lecture_by_id(lecture_id)
        if not lecture:
            return LectureResult(success=False, error_message="الملف المطلوب غير متوفر.")

        subject_id = lecture["subject_id"]
        content_kind = lecture["content_kind"]
        old_number = lecture["item_number"]

        if old_number != new_number:
            conflict = None
            if hasattr(db, "get_lecture_by_kind_and_num"):
                conflict = await _safe_db_call(
                    db.get_lecture_by_kind_and_num,
                    config.database_path,
                    subject_id,
                    content_kind,
                    new_number,
                )
            else:
                async with get_db(config.database_path) as conn:
                    async with conn.execute(
                        "SELECT id FROM lectures WHERE subject_id = ? AND content_kind = ? AND item_number = ? AND id != ? LIMIT 1;",
                        (subject_id, content_kind, new_number, lecture_id),
                    ) as cur:
                        conflict = await cur.fetchone()

            if conflict:
                return LectureResult(
                    success=False,
                    error_message=f"يوجد عنصر بالفعل بنفس الرقم ({new_number}) لهذا التصنيف في هذه المادة.",
                )

        updated = False
        if hasattr(db, "update_lecture_num"):
            updated = await _safe_db_call(db.update_lecture_num, config.database_path, lecture_id, new_number)
        else:
            async with get_db(config.database_path) as conn:
                cur = await conn.execute(
                    "UPDATE lectures SET item_number = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?;",
                    (new_number, lecture_id),
                )
                await conn.commit()
                updated = cur.rowcount > 0

        if not updated:
            return LectureResult(
                success=False,
                error_message="تعذر تحديث رقم المحاضرة في قاعدة البيانات.",
            )

        await _rebuild_and_edit_caption(bot, lecture, new_number=new_number)

        subject_index_url = await index_manager.update_subject_index(bot, subject_id)
        if lecture.get("department_id"):
            await index_manager.update_department_combined_index(bot, lecture["department_id"])

        await log_admin_action(
            admin_id=admin_id,
            action_type="تعديل رقم محاضرة",
            target=f"Lecture:{lecture_id}",
            details=f"{lecture.get('subject_name')} / {content_kind} #{old_number} -> #{new_number}",
        )

        return LectureResult(
            success=True,
            lecture_id=lecture_id,
            post_url=lecture.get("post_url"),
            subject_index_url=subject_index_url,
            message_id=lecture.get("message_id"),
        )


async def update_lecture_title(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    lecture_id: int,
    title: Optional[str] = None,
) -> LectureResult:
    clean_title = title.strip() if title else None

    async with _lecture_locks[lecture_id]:
        lecture = await get_lecture_by_id(lecture_id)
        if not lecture:
            return LectureResult(success=False, error_message="الملف المطلوب غير متوفر.")

        async with get_db(config.database_path) as conn:
            try:
                await conn.execute(
                    "UPDATE lectures SET title = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?;",
                    (clean_title, lecture_id),
                )
                await conn.commit()
            except Exception as e:
                logger.error("Failed to update lecture title in DB: %s", e)
                return LectureResult(success=False, error_message="فشل تحديث عنوان المحاضرة بقاعدة البيانات.")

        await _rebuild_and_edit_caption(bot, lecture, new_title=clean_title)

        subject_index_url = await index_manager.update_subject_index(bot, lecture["subject_id"])

        await log_admin_action(
            admin_id=admin_id,
            action_type="تعديل عنوان محاضرة",
            target=f"Lecture:{lecture_id}",
            details=f"العنوان: {clean_title or 'بدون عنوان'}",
        )

        return LectureResult(
            success=True,
            lecture_id=lecture_id,
            post_url=lecture.get("post_url"),
            subject_index_url=subject_index_url,
            message_id=lecture.get("message_id"),
        )


async def update_lecture_symbol(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    lecture_id: int,
    custom_symbol: Optional[str] = None,
    symbol_scope: str = "both",
) -> LectureResult:
    clean_symbol = custom_symbol.strip() if custom_symbol else None
    valid_scope = symbol_scope if symbol_scope in ("index", "caption", "both") else "both"

    async with _lecture_locks[lecture_id]:
        lecture = await get_lecture_by_id(lecture_id)
        if not lecture:
            return LectureResult(success=False, error_message="الملف المطلوب غير متوفر.")

        async with get_db(config.database_path) as conn:
            try:
                await conn.execute(
                    "UPDATE lectures SET custom_symbol = ?, symbol_scope = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?;",
                    (clean_symbol, valid_scope, lecture_id),
                )
                await conn.commit()
            except Exception as e:
                logger.error("Failed to update lecture symbol in DB: %s", e)
                return LectureResult(success=False, error_message="فشل تحديث الرمز بقاعدة البيانات.")

        await _rebuild_and_edit_caption(bot, lecture, new_symbol=clean_symbol, new_scope=valid_scope)

        subject_index_url = await index_manager.update_subject_index(bot, lecture["subject_id"])

        await log_admin_action(
            admin_id=admin_id,
            action_type="تخصيص رمز محاضرة",
            target=f"Lecture:{lecture_id}",
            details=f"رمز: {clean_symbol}, نطاق: {valid_scope}",
        )

        return LectureResult(
            success=True,
            lecture_id=lecture_id,
            post_url=lecture.get("post_url"),
            subject_index_url=subject_index_url,
            message_id=lecture.get("message_id"),
        )


async def replace_lecture_file(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    lecture_id: int,
    new_file_id: str,
    new_content_type: str,
    new_file_unique_id: Optional[str] = None,
) -> LectureResult:
    async with _lecture_locks[lecture_id]:
        lecture = await get_lecture_by_id(lecture_id)
        if not lecture:
            return LectureResult(success=False, error_message="الملف المطلوب غير متوفر.")

        channel_id = lecture.get("channel_id") or index_manager.get_index_channel()
        dept_id = lecture.get("department_id")
        dept_combined_url = await index_manager.get_department_index_url(bot, dept_id) if dept_id else None

        tmpl = await get_resolved_template(
            config.database_path,
            subject_id=lecture.get("subject_id"),
            department_id=dept_id,
        )

        caption = index_renderer.render_lecture_caption(
            subject_name=lecture.get("subject_name", ""),
            content_kind=lecture.get("content_kind", "lecture"),
            item_number=lecture.get("item_number", 1),
            dept_name=lecture.get("department_name", ""),
            dept_index_url=dept_combined_url,
            template=tmpl,
            item_title=lecture.get("title"),
            custom_symbol=lecture.get("custom_symbol"),
            symbol_scope=lecture.get("symbol_scope", "both"),
        )

        replaced = await message_manager.replace_media(
            bot=bot,
            chat_id=channel_id,
            message_id=lecture["message_id"],
            file_id=new_file_id,
            content_type=new_content_type,
            caption=caption,
            parse_mode="HTML",
        )

        if not replaced:
            return LectureResult(
                success=False,
                error_message="فشل استبدال الملف في تليجرام. قد تكون الرسالة محذوفة من القناة.",
            )

        old_file_id = lecture.get("file_id")

        async with get_db(config.database_path) as conn:
            try:
                await conn.execute(
                    """
                    UPDATE lectures 
                    SET file_id = ?, content_type = ?, file_unique_id = COALESCE(?, file_unique_id), updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?;
                    """,
                    (new_file_id, new_content_type, new_file_unique_id, lecture_id),
                )
                await conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS publications_history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        lecture_id INTEGER,
                        old_file_id TEXT,
                        new_file_id TEXT,
                        admin_id INTEGER,
                        replaced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
                await conn.execute(
                    """
                    INSERT INTO publications_history (lecture_id, old_file_id, new_file_id, admin_id)
                    VALUES (?, ?, ?, ?);
                    """,
                    (lecture_id, old_file_id, new_file_id, admin_id),
                )
                await conn.commit()
            except Exception as e:
                logger.error("Failed to update lecture file in DB or log history: %s", e)

        await log_admin_action(
            admin_id=admin_id,
            action_type="استبدال ملف محاضرة",
            target=f"Lecture:{lecture_id}",
            details=f"{lecture.get('subject_name')} / {lecture.get('content_kind')} #{lecture.get('item_number')}",
        )

        return LectureResult(
            success=True,
            lecture_id=lecture_id,
            post_url=lecture.get("post_url"),
            message_id=lecture.get("message_id"),
        )


async def delete_lecture(db_path: str, lecture_id: int, admin_id: int = 0, bot = None, *args, **kwargs) -> bool:
    """حذف ذري فوري ومؤكد للمحاضرة من قاعدة البيانات."""
    import aiosqlite
    chan_id, msg_id, title = None, None, ""
    try:
        async with aiosqlite.connect(db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT * FROM lectures WHERE id = ?", (lecture_id,)) as cur:
                row = await cur.fetchone()
                if row:
                    col_keys = row.keys()
                    msg_id = row["message_id"] if "message_id" in col_keys else None
                    chan_id = row["channel_id"] if "channel_id" in col_keys else None
                    title = str(row["title"] or "")

            for tbl, col in [("exam_summaries", "lecture_id"), ("bundle_items", "lecture_id")]:
                try:
                    await conn.execute(f"DELETE FROM {tbl} WHERE {col} = ?", (lecture_id,))
                except Exception:
                    pass

            cur = await conn.execute("DELETE FROM lectures WHERE id = ?", (lecture_id,))
            await conn.commit()
            if cur.rowcount == 0:
                return False
    except Exception as e:
        return False

    if bot and chan_id and msg_id:
        try:
            await bot.delete_message(chat_id=chan_id, message_id=msg_id)
        except Exception:
            pass

    try:
        from database.stats import log_admin_action
        await log_admin_action(
            db_path=db_path,
            admin_id=admin_id,
            admin_name=str(admin_id),
            action_type="delete_lecture",
            details=f"حذف المحاضرة {lecture_id}: {title}",
            target=str(lecture_id)
        )
    except Exception:
        pass

    return True


async def pin_lecture(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    lecture_id: int,
    silent: bool = True,
) -> LectureResult:
    lecture = await get_lecture_by_id(lecture_id)
    if not lecture:
        return LectureResult(success=False, error_message="الملف غير متوفر.")

    channel_id = lecture.get("channel_id") or index_manager.get_index_channel()
    msg_id = lecture.get("message_id")

    if not channel_id or not msg_id:
        return LectureResult(success=False, error_message="بيانات الرسالة بالقناة غير مكتملة.")

    success = await message_manager.pin_message(
        bot=bot,
        chat_id=channel_id,
        message_id=msg_id,
        silent=silent,
    )

    if not success:
        return LectureResult(success=False, error_message="تعذر تثبيت الرسالة في القناة.")

    if update_message_pin_state:
        await update_message_pin_state(channel_id=channel_id, message_id=msg_id, is_pinned=True)

    await log_admin_action(
        admin_id=admin_id,
        action_type="تثبيت منشور محاضرة",
        target=f"Lecture:{lecture_id}",
        details=f"رسالة رقم {msg_id}",
    )

    return LectureResult(
        success=True,
        lecture_id=lecture_id,
        post_url=lecture.get("post_url"),
        message_id=msg_id,
        is_pinned=True,
    )


async def unpin_lecture(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    lecture_id: int,
) -> LectureResult:
    lecture = await get_lecture_by_id(lecture_id)
    if not lecture:
        return LectureResult(success=False, error_message="الملف غير متوفر.")

    channel_id = lecture.get("channel_id") or index_manager.get_index_channel()
    msg_id = lecture.get("message_id")

    if not channel_id or not msg_id:
        return LectureResult(success=False, error_message="بيانات الرسالة بالقناة غير مكتملة.")

    success = await message_manager.unpin_message(
        bot=bot,
        chat_id=channel_id,
        message_id=msg_id,
    )

    if not success:
        return LectureResult(success=False, error_message="تعذر إلغاء تثبيت الرسالة في القناة.")

    if update_message_pin_state:
        await update_message_pin_state(channel_id=channel_id, message_id=msg_id, is_pinned=False)

    await log_admin_action(
        admin_id=admin_id,
        action_type="إلغاء تثبيت منشور محاضرة",
        target=f"Lecture:{lecture_id}",
        details=f"رسالة رقم {msg_id}",
    )

    return LectureResult(
        success=True,
        lecture_id=lecture_id,
        post_url=lecture.get("post_url"),
        message_id=msg_id,
        is_pinned=False,
    )
