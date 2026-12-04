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

_dept_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


@dataclass
class DepartmentResult:
    success: bool
    dept_id: Optional[int] = None
    dept_name: Optional[str] = None
    error_message: Optional[str] = None
    index_url: Optional[str] = None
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


async def get_departments_list() -> List[Dict[str, Any]]:
    try:
        rows = await _safe_db_call(db.get_departments, config.database_path) or []
        return [dict(r) for r in rows]
    except Exception as e:
        logger.error("Failed to fetch departments: %s", e)
        return []


async def get_department_by_id(dept_id: int) -> Optional[Dict[str, Any]]:
    try:
        res = await _safe_db_call(db.get_department_by_id, config.database_path, dept_id)
        return dict(res) if res else None
    except Exception as e:
        logger.error("Failed to fetch department %s: %s", dept_id, e)
        return None


async def create_department(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    name: str,
    custom_symbol: Optional[str] = None,
    stages_count: int = 4,
) -> DepartmentResult:
    clean_name = name.strip()
    if len(clean_name) < 2 or len(clean_name) > 80:
        return DepartmentResult(
            success=False,
            error_message="اسم القسم يجب أن يكون بين حرفين و 80 حرفاً.",
        )

    dept_id = None
    try:
        if hasattr(db, "add_department"):
            dept_id = await _safe_db_call(db.add_department, config.database_path, clean_name)
        else:
            async with get_db(config.database_path) as conn:
                cur = await conn.execute(
                    "INSERT INTO departments (name, custom_symbol, stages_count) VALUES (?, ?, ?);",
                    (clean_name, custom_symbol, stages_count),
                )
                await conn.commit()
                dept_id = cur.lastrowid
    except Exception as e:
        logger.warning("Database error adding department: %s", e)
        dept_id = None

    if not dept_id:
        return DepartmentResult(
            success=False,
            error_message=f"القسم '{clean_name}' مسجل مسبقاً في النظام.",
        )

    if custom_symbol or stages_count != 4:
        try:
            async with get_db(config.database_path) as conn:
                await conn.execute(
                    "UPDATE departments SET custom_symbol = ?, stages_count = ? WHERE id = ?;",
                    (custom_symbol.strip() if custom_symbol else None, stages_count, dept_id),
                )
                await conn.commit()
        except Exception:
            pass

    index_url = None
    try:
        index_url = await index_manager.update_department_combined_index(
            bot=bot,
            department_id=dept_id,
            force_recreate=True,
        )
    except Exception as e:
        logger.warning("Could not create initial combined index for dept %s: %s", dept_id, e)

    try:
        await main_index_manager.sync_main_index(bot, force_recreate=False)
    except Exception as e:
        logger.warning("Main index sync skipped or failed after adding dept %s: %s", dept_id, e)

    await log_admin_action(
        admin_id=admin_id,
        action_type="إضافة قسم",
        target=f"Dept:{dept_id}",
        details=f"اسم القسم: {clean_name}",
    )

    return DepartmentResult(
        success=True,
        dept_id=dept_id,
        dept_name=clean_name,
        index_url=index_url,
        is_pinned=False,
    )


async def rename_department(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    dept_id: int,
    new_name: str,
) -> DepartmentResult:
    clean_name = new_name.strip()
    if len(clean_name) < 2 or len(clean_name) > 80:
        return DepartmentResult(
            success=False,
            error_message="اسم القسم يجب أن يكون بين حرفين و 80 حرفاً.",
        )

    async with _dept_locks[dept_id]:
        old_dept = await get_department_by_id(dept_id)
        if not old_dept:
            return DepartmentResult(success=False, error_message="القسم غير موجود.")

        async with get_db(config.database_path) as conn:
            async with conn.execute(
                "SELECT id FROM departments WHERE name = ? COLLATE NOCASE AND id != ?;",
                (clean_name, dept_id),
            ) as cur:
                duplicate = await cur.fetchone()

            if duplicate:
                return DepartmentResult(
                    success=False,
                    error_message=f"يوجد قسم آخر يحمل الاسم '{clean_name}'.",
                )

            try:
                await conn.execute("UPDATE departments SET name = ? WHERE id = ?;", (clean_name, dept_id))
                await conn.commit()
            except Exception as e:
                logger.error("Failed to update department name in DB: %s", e)
                return DepartmentResult(success=False, error_message="حدث خطأ أثناء تعديل الاسم في قاعدة البيانات.")

        index_url = None
        try:
            index_url = await index_manager.update_department_combined_index(bot, dept_id)
        except Exception as e:
            logger.error("Failed to update dept index on rename: %s", e)

        try:
            await main_index_manager.sync_main_index(bot, force_recreate=False)
        except Exception as e:
            logger.warning("Main index sync failed on dept rename: %s", e)

        await log_admin_action(
            admin_id=admin_id,
            action_type="تعديل اسم قسم",
            target=f"Dept:{dept_id}",
            details=f"من '{old_dept['name']}' إلى '{clean_name}'",
        )

        return DepartmentResult(
            success=True,
            dept_id=dept_id,
            dept_name=clean_name,
            index_url=index_url,
        )


async def update_department_symbol(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    dept_id: int,
    custom_symbol: Optional[str] = None,
) -> DepartmentResult:
    dept = await get_department_by_id(dept_id)
    if not dept:
        return DepartmentResult(success=False, error_message="القسم غير موجود.")

    clean_sym = custom_symbol.strip() if custom_symbol else None

    async with get_db(config.database_path) as conn:
        try:
            await conn.execute("UPDATE departments SET custom_symbol = ? WHERE id = ?;", (clean_sym, dept_id))
            await conn.commit()
        except Exception as e:
            logger.error("Failed to update custom symbol for dept %s: %s", dept_id, e)
            return DepartmentResult(success=False, error_message="فشل حفظ الرمز في قاعدة البيانات.")

    index_url = None
    try:
        index_url = await index_manager.update_department_combined_index(bot, dept_id)
        await main_index_manager.sync_main_index(bot, force_recreate=False)
    except Exception as e:
        logger.error("Failed to update indexes after dept symbol change: %s", e)

    await log_admin_action(
        admin_id=admin_id,
        action_type="تخصيص رمز قسم",
        target=f"Dept:{dept_id}",
        details=f"الرمز الجديد: '{clean_sym}'",
    )

    return DepartmentResult(
        success=True,
        dept_id=dept_id,
        dept_name=dept["name"],
        index_url=index_url,
    )


async def update_department_stages(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    dept_id: int,
    stages_count: int,
) -> DepartmentResult:
    if stages_count < 1 or stages_count > 6:
        return DepartmentResult(success=False, error_message="عدد المراحل يجب أن يكون بين 1 و 6 مراحل.")

    dept = await get_department_by_id(dept_id)
    if not dept:
        return DepartmentResult(success=False, error_message="القسم غير موجود.")

    async with get_db(config.database_path) as conn:
        try:
            await conn.execute("UPDATE departments SET stages_count = ? WHERE id = ?;", (stages_count, dept_id))
            await conn.commit()
        except Exception as e:
            logger.error("Failed to update stages count for dept %s: %s", dept_id, e)
            return DepartmentResult(success=False, error_message="فشل تعديل عدد المراحل في قاعدة البيانات.")

    index_url = None
    try:
        index_url = await index_manager.update_department_combined_index(bot, dept_id)
    except Exception as e:
        logger.error("Failed to refresh dept index after stages update: %s", e)

    await log_admin_action(
        admin_id=admin_id,
        action_type="تعديل مراحل قسم",
        target=f"Dept:{dept_id}",
        details=f"عدد المراحل الجديد: {stages_count}",
    )

    return DepartmentResult(
        success=True,
        dept_id=dept_id,
        dept_name=dept["name"],
        index_url=index_url,
    )


async def toggle_department_pin(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    dept_id: int,
) -> DepartmentResult:
    dept = await get_department_by_id(dept_id)
    if not dept:
        return DepartmentResult(success=False, error_message="القسم غير موجود.")

    target_channel = index_manager.get_index_channel()
    if not target_channel:
        return DepartmentResult(success=False, error_message="قناة الفهارس غير مهيأة.")

    index_tag = f"dept_{dept_id}"
    message_id = None

    if hasattr(db, "get_index_message"):
        saved = await _safe_db_call(db.get_index_message, config.database_path, index_tag)
        if saved and saved.get("message_id"):
            message_id = saved["message_id"]
    else:
        async with get_db(config.database_path) as conn:
            async with conn.execute("SELECT message_id FROM index_messages WHERE index_tag = ?;", (index_tag,)) as cur:
                row = await cur.fetchone()
                if row and row["message_id"]:
                    message_id = row["message_id"]

    if not message_id:
        return DepartmentResult(success=False, error_message="لا توجد رسالة فهرس منشورة لهذا القسم للتثبيت.")

    currently_pinned = False
    if get_pin_status:
        try:
            currently_pinned = await get_pin_status(entity_type="department", entity_id=dept_id)
        except Exception:
            currently_pinned = False

    new_pin_state = not currently_pinned

    try:
        if new_pin_state:
            await message_manager.pin_message(bot=bot, chat_id=target_channel, message_id=int(message_id), silent=True)
        else:
            await message_manager.unpin_message(bot=bot, chat_id=target_channel, message_id=int(message_id))

        if toggle_pin_status:
            await toggle_pin_status(entity_type="department", entity_id=dept_id, is_pinned=new_pin_state)

        if update_message_pin_state:
            await update_message_pin_state(channel_id=target_channel, message_id=int(message_id), is_pinned=new_pin_state)

        await log_admin_action(
            admin_id=admin_id,
            action_type="تثبيت قسم" if new_pin_state else "إلغاء تثبيت قسم",
            target=f"Dept:{dept_id}",
            details=f"رسالة الفهرست {message_id}",
        )

        return DepartmentResult(
            success=True,
            dept_id=dept_id,
            dept_name=dept["name"],
            is_pinned=new_pin_state,
        )

    except TelegramBadRequest as e:
        logger.error("Failed to toggle dept pin for %s: %s", dept_id, e)
        return DepartmentResult(success=False, error_message="تعذر تعديل التثبيت بالقناة. تأكد من صلاحيات المشرف.")


async def delete_department(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    dept_id: int,
    force: bool = False,
) -> DepartmentResult:
    async with _dept_locks[dept_id]:
        dept = await get_department_by_id(dept_id)
        if not dept:
            return DepartmentResult(success=False, error_message="القسم غير موجود.")

        subjects = await _safe_db_call(db.get_all_subjects_for_department, config.database_path, dept_id) or []
        if subjects and not force:
            return DepartmentResult(
                success=False,
                error_message=(
                    f"لا يمكن حذف قسم '{dept['name']}' لأنه يحتوي على {len(subjects)} مادة دراسية. "
                    "يرجى نقل أو حذف المواد التابعة له أولاً أو تفعيل الحذف الشامل."
                ),
            )

        index_channel = index_manager.get_index_channel()
        index_tag = f"dept_{dept_id}"
        message_id = None

        if hasattr(db, "get_index_message"):
            saved = await _safe_db_call(db.get_index_message, config.database_path, index_tag)
            if saved and saved.get("message_id"):
                message_id = saved["message_id"]
        else:
            async with get_db(config.database_path) as conn:
                async with conn.execute("SELECT message_id FROM index_messages WHERE index_tag = ?;", (index_tag,)) as cur:
                    row = await cur.fetchone()
                    if row and row["message_id"]:
                        message_id = row["message_id"]

        if message_id and index_channel:
            try:
                await message_manager.delete_message(bot=bot, chat_id=index_channel, message_id=int(message_id))
                if mark_message_deleted:
                    await mark_message_deleted(channel_id=index_channel, message_id=int(message_id))
            except Exception as e:
                logger.debug("Could not delete department index message during dept removal: %s", e)

        if toggle_pin_status:
            try:
                await toggle_pin_status(entity_type="department", entity_id=dept_id, is_pinned=False)
            except Exception:
                pass

        try:
            async with get_db(config.database_path) as conn:
                if force:
                    await conn.execute(
                        "DELETE FROM lectures WHERE subject_id IN (SELECT id FROM subjects WHERE department_id = ?);",
                        (dept_id,),
                    )
                    await conn.execute("DELETE FROM subjects WHERE department_id = ?;", (dept_id,))
                await conn.execute("DELETE FROM departments WHERE id = ?;", (dept_id,))
                await conn.execute("DELETE FROM index_messages WHERE index_tag = ?;", (index_tag,))
                await conn.commit()
        except Exception as e:
            logger.error("Failed to delete department %s from DB: %s", dept_id, e)
            return DepartmentResult(success=False, error_message="حدث خطأ أثناء حذف القسم من قاعدة البيانات.")

        try:
            await main_index_manager.sync_main_index(bot, force_recreate=False)
        except Exception as e:
            logger.warning("Main index sync failed after department deletion: %s", e)

        await log_admin_action(
            admin_id=admin_id,
            action_type="حذف قسم",
            target=f"Dept:{dept_id}",
            details=f"اسم القسم المحذوف: {dept['name']}",
        )

        return DepartmentResult(
            success=True,
            dept_id=dept_id,
            dept_name=dept["name"],
        )