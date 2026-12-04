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
from bot.services import index_manager, main_index_manager, message_manager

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
    from database.pinning import toggle_pin_status, get_pin_status
except ImportError:
    toggle_pin_status = None
    get_pin_status = None

try:
    from database.message_registry import mark_message_deleted, update_message_pin_state
except ImportError:
    mark_message_deleted = None
    update_message_pin_state = None

logger = logging.getLogger(__name__)

_subject_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


@dataclass
class SubjectResult:
    success: bool
    subject_id: Optional[int] = None
    subject_name: Optional[str] = None
    error_message: Optional[str] = None
    index_url: Optional[str] = None
    is_new: bool = True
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


async def get_subject_by_id(subject_id: int) -> Optional[Dict[str, Any]]:
    try:
        res = await _safe_db_call(db.get_subject_by_id, config.database_path, subject_id)
        return dict(res) if res else None
    except Exception as e:
        logger.error("Failed to fetch subject %s: %s", subject_id, e)
        return None


async def get_subjects_by_hierarchy(dept_id: int, year: int, course: int) -> List[Dict[str, Any]]:
    try:
        rows = await _safe_db_call(db.get_subjects_by_hierarchy, config.database_path, dept_id, year, course) or []
        return [dict(r) for r in rows]
    except Exception as e:
        logger.error("Failed to get subjects hierarchy (%s, %s, %s): %s", dept_id, year, course, e)
        return []


async def get_department_subjects(dept_id: int) -> List[Dict[str, Any]]:
    try:
        rows = await _safe_db_call(db.get_all_subjects_for_department, config.database_path, dept_id) or []
        return [dict(r) for r in rows]
    except Exception as e:
        logger.error("Failed to get department subjects for dept %s: %s", dept_id, e)
        return []


async def add_subject(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    dept_id: int,
    year: int,
    course: int,
    name: str,
    custom_symbol: Optional[str] = None,
) -> SubjectResult:
    clean_name = name.strip()
    if len(clean_name) < 2 or len(clean_name) > 80:
        return SubjectResult(
            success=False,
            error_message="اسم المادة يجب أن يكون بين حرفين و 80 حرفاً.",
        )

    dept = await _safe_db_call(db.get_department_by_id, config.database_path, dept_id)
    if not dept:
        return SubjectResult(success=False, error_message="القسم الأكاديمي المحدد غير موجود.")

    dept_dict = dict(dept)
    subj_id = None

    try:
        if hasattr(db, "add_subject"):
            subj_id = await _safe_db_call(db.add_subject, config.database_path, dept_id, year, course, clean_name)
        else:
            async with get_db(config.database_path) as conn:
                cur = await conn.execute(
                    """
                    INSERT INTO subjects (department_id, academic_year, course, name, custom_symbol)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (dept_id, year, course, clean_name, custom_symbol),
                )
                await conn.commit()
                subj_id = cur.lastrowid
    except Exception as e:
        logger.warning("Database duplicate or constraint error on subject add: %s", e)
        subj_id = None

    if not subj_id:
        return SubjectResult(
            success=False,
            error_message=f"المادة '{clean_name}' مسجلة مسبقاً في هذا الكورس وهذه المرحلة.",
        )

    if custom_symbol:
        try:
            async with get_db(config.database_path) as conn:
                await conn.execute("UPDATE subjects SET custom_symbol = ? WHERE id = ?;", (custom_symbol.strip(), subj_id))
                await conn.commit()
        except Exception:
            pass

    index_url = None
    try:
        index_url = await index_manager.update_subject_index(bot, subj_id, force_recreate=True)
    except Exception as e:
        logger.warning("Could not create initial subject index message for subject %s: %s", subj_id, e)

    try:
        await index_manager.update_department_combined_index(bot, dept_id)
    except Exception as e:
        logger.warning("Could not update department combined index for dept %s: %s", dept_id, e)

    try:
        await main_index_manager.sync_main_index(bot, force_recreate=False)
    except Exception as e:
        logger.warning("Main index sync skipped or failed: %s", e)

    await log_admin_action(
        admin_id=admin_id,
        action_type="إضافة مادة",
        target=f"Subject:{subj_id}",
        details=f"{clean_name} (قسم {dept_dict.get('name')} - مرحلة {year} - كورس {course})",
    )

    return SubjectResult(
        success=True,
        subject_id=subj_id,
        subject_name=clean_name,
        index_url=index_url,
        is_new=True,
    )


async def get_or_create_subject_on_fly(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    dept_id: int,
    year: int,
    course: int,
    name: str,
) -> SubjectResult:
    clean_name = name.strip()
    existing_subjects = await get_subjects_by_hierarchy(dept_id, year, course)
    for s in existing_subjects:
        if s["name"].lower() == clean_name.lower():
            index_url = None
            if s.get("index_message_id"):
                target_channel = index_manager.get_index_channel()
                username = getattr(config, "index_channel_username", None) or getattr(config, "main_channel_username", None)
                index_url = build_post_url(target_channel, username, s["index_message_id"])

            return SubjectResult(
                success=True,
                subject_id=s["id"],
                subject_name=s["name"],
                index_url=index_url,
                is_new=False,
            )

    return await add_subject(
        bot=bot,
        admin_id=admin_id,
        admin_name=admin_name,
        dept_id=dept_id,
        year=year,
        course=course,
        name=clean_name,
    )


async def rename_subject(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    subject_id: int,
    new_name: str,
    sync_captions: bool = True,
) -> SubjectResult:
    clean_name = new_name.strip()
    if len(clean_name) < 2 or len(clean_name) > 80:
        return SubjectResult(
            success=False,
            error_message="اسم المادة يجب أن يكون بين حرفين و 80 حرفاً.",
        )

    async with _subject_locks[subject_id]:
        subject = await get_subject_by_id(subject_id)
        if not subject:
            return SubjectResult(success=False, error_message="المادة المحددة غير موجودة.")

        dept_id = subject["department_id"]
        academic_year = subject["academic_year"]
        course = subject["course"]
        old_name = subject["name"]

        async with get_db(config.database_path) as conn:
            async with conn.execute(
                """
                SELECT id FROM subjects
                WHERE department_id = ? AND academic_year = ? AND course = ? AND name = ? COLLATE NOCASE AND id != ?;
                """,
                (dept_id, academic_year, course, clean_name, subject_id),
            ) as cur:
                duplicate = await cur.fetchone()

            if duplicate:
                return SubjectResult(
                    success=False,
                    error_message=f"يوجد مادة أخرى باسم '{clean_name}' مسجلة لنفس المرحلة والكورس.",
                )

            try:
                await conn.execute("UPDATE subjects SET name = ? WHERE id = ?;", (clean_name, subject_id))
                await conn.commit()
            except Exception as e:
                logger.error("Failed to rename subject %s in DB: %s", subject_id, e)
                return SubjectResult(success=False, error_message="حدث خطأ أثناء تعديل الاسم في قاعدة البيانات.")

        index_url = None
        try:
            index_url = await index_manager.update_subject_index(bot, subject_id)
        except Exception as e:
            logger.error("Failed to update subject index after rename: %s", e)

        try:
            await index_manager.update_department_combined_index(bot, dept_id)
        except Exception as e:
            logger.error("Failed to update dept combined index after rename: %s", e)

        try:
            await main_index_manager.sync_main_index(bot, force_recreate=False)
        except Exception as e:
            logger.warning("Main index sync after subject rename failed: %s", e)

        if sync_captions:
            try:
                from bot.services.bulk_actions import update_subject_captions_bulk
                asyncio.create_task(update_subject_captions_bulk(bot=bot, subject_id=subject_id))
            except Exception as e:
                logger.warning("Async caption sync trigger failed for subject %s: %s", subject_id, e)

        await log_admin_action(
            admin_id=admin_id,
            action_type="تعديل اسم مادة",
            target=f"Subject:{subject_id}",
            details=f"من '{old_name}' إلى '{clean_name}'",
        )

        return SubjectResult(
            success=True,
            subject_id=subject_id,
            subject_name=clean_name,
            index_url=index_url,
            is_new=False,
        )


async def update_subject_symbol(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    subject_id: int,
    custom_symbol: Optional[str] = None,
) -> SubjectResult:
    subject = await get_subject_by_id(subject_id)
    if not subject:
        return SubjectResult(success=False, error_message="المادة المحددة غير موجودة.")

    clean_sym = custom_symbol.strip() if custom_symbol else None

    async with get_db(config.database_path) as conn:
        try:
            await conn.execute("UPDATE subjects SET custom_symbol = ? WHERE id = ?;", (clean_sym, subject_id))
            await conn.commit()
        except Exception as e:
            logger.error("Failed to update custom symbol for subject %s: %s", subject_id, e)
            return SubjectResult(success=False, error_message="فشل حفظ الرمز في قاعدة البيانات.")

    index_url = None
    try:
        index_url = await index_manager.update_subject_index(bot, subject_id)
    except Exception as e:
        logger.error("Failed to update subject index after symbol change: %s", e)

    await log_admin_action(
        admin_id=admin_id,
        action_type="تخصيص رمز مادة",
        target=f"Subject:{subject_id}",
        details=f"الرمز الجديد: '{clean_sym}'",
    )

    return SubjectResult(
        success=True,
        subject_id=subject_id,
        subject_name=subject["name"],
        index_url=index_url,
        is_new=False,
    )


async def toggle_subject_pin(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    subject_id: int,
) -> SubjectResult:
    subject = await get_subject_by_id(subject_id)
    if not subject:
        return SubjectResult(success=False, error_message="المادة المحددة غير موجودة.")

    msg_id = subject.get("index_message_id")
    target_channel = index_manager.get_index_channel()

    if not msg_id or not target_channel:
        return SubjectResult(success=False, error_message="لا توجد رسالة فهرس منشورة لهذه المادة للتثبيت.")

    currently_pinned = False
    if get_pin_status:
        try:
            currently_pinned = await get_pin_status(entity_type="subject", entity_id=subject_id)
        except Exception:
            currently_pinned = False

    new_pin_state = not currently_pinned

    try:
        if new_pin_state:
            await message_manager.pin_message(bot=bot, chat_id=target_channel, message_id=int(msg_id), silent=True)
        else:
            await message_manager.unpin_message(bot=bot, chat_id=target_channel, message_id=int(msg_id))

        if toggle_pin_status:
            await toggle_pin_status(entity_type="subject", entity_id=subject_id, is_pinned=new_pin_state)

        if update_message_pin_state:
            await update_message_pin_state(channel_id=target_channel, message_id=int(msg_id), is_pinned=new_pin_state)

        await log_admin_action(
            admin_id=admin_id,
            action_type="تثبيت مادة" if new_pin_state else "إلغاء تثبيت مادة",
            target=f"Subject:{subject_id}",
            details=f"رسالة الفهرست {msg_id}",
        )

        return SubjectResult(
            success=True,
            subject_id=subject_id,
            subject_name=subject["name"],
            is_new=False,
            is_pinned=new_pin_state,
        )

    except TelegramBadRequest as e:
        logger.error("Failed to toggle subject pin for %s: %s", subject_id, e)
        return SubjectResult(success=False, error_message="تعذر تعديل التثبيت بالقناة. تحقق من صلاحيات المشرف.")


async def delete_subject(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    subject_id: int,
    force: bool = False,
) -> SubjectResult:
    async with _subject_locks[subject_id]:
        subject = await get_subject_by_id(subject_id)
        if not subject:
            return SubjectResult(success=False, error_message="المادة الدراسية غير موجودة.")

        lectures = await _safe_db_call(db.get_lectures_for_subject, config.database_path, subject_id) or []
        if lectures and not force:
            return SubjectResult(
                success=False,
                error_message=(
                    f"لا يمكن حذف مادة '{subject['name']}' لأنها تحتوي على {len(lectures)} ملفات منشورة في القناة. "
                    "يرجى حذف ملفاتها أولاً أو تفعيل الحذف الشامل."
                ),
            )

        index_channel = index_manager.get_index_channel()
        msg_id = subject.get("index_message_id")

        if msg_id and index_channel:
            try:
                await message_manager.delete_message(bot=bot, chat_id=index_channel, message_id=int(msg_id))
                if mark_message_deleted:
                    await mark_message_deleted(channel_id=index_channel, message_id=int(msg_id))
            except Exception as e:
                logger.debug("Could not delete subject index message from channel: %s", e)

        if toggle_pin_status:
            try:
                await toggle_pin_status(entity_type="subject", entity_id=subject_id, is_pinned=False)
            except Exception:
                pass

        try:
            async with get_db(config.database_path) as conn:
                if force:
                    await conn.execute("DELETE FROM lectures WHERE subject_id = ?;", (subject_id,))
                await conn.execute("DELETE FROM subjects WHERE id = ?;", (subject_id,))
                await conn.commit()
        except Exception as e:
            logger.error("Failed to delete subject %s from DB: %s", subject_id, e)
            return SubjectResult(success=False, error_message="حدث خطأ أثناء حذف المادة من قاعدة البيانات.")

        dept_id = subject.get("department_id")
        if dept_id:
            try:
                await index_manager.update_department_combined_index(bot, dept_id)
            except Exception as e:
                logger.warning("Failed to update department index after deletion: %s", e)

        try:
            await main_index_manager.sync_main_index(bot, force_recreate=False)
        except Exception as e:
            logger.warning("Failed to sync main index after deletion: %s", e)

        await log_admin_action(
            admin_id=admin_id,
            action_type="حذف مادة",
            target=f"Subject:{subject_id}",
            details=f"{subject['name']} (سنة {subject.get('academic_year')} - كورس {subject.get('course')})",
        )

        return SubjectResult(
            success=True,
            subject_id=subject_id,
            subject_name=subject["name"],
            is_new=False,
        )