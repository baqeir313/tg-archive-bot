import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple, Union
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from config import config
from database import db
from database.db import get_db
from bot.services import index_manager, message_manager

try:
    from database.pinning import (
        get_pin_status,
        set_pin_status,
        toggle_pin_status,
        get_pinning_overview,
        get_all_pinned_items,
        set_bulk_pin_status,
    )
except ImportError:
    get_pin_status = None
    set_pin_status = None
    toggle_pin_status = None
    get_pinning_overview = None
    get_all_pinned_items = None
    set_bulk_pin_status = None

try:
    from database.message_registry import update_message_pin_state
except ImportError:
    update_message_pin_state = None

try:
    from database.audit_log import log_admin_action
except ImportError:
    async def log_admin_action(*args, **kwargs):
        pass

logger = logging.getLogger(__name__)


@dataclass
class PinOperationResult:
    success: bool
    entity_type: str
    entity_id: int
    channel_id: Union[str, int] = ""
    message_id: int = 0
    is_pinned: bool = False
    error: Optional[str] = None


@dataclass
class BatchPinOperationResult:
    action: str
    entity_type: str
    total_target: int = 0
    success_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    elapsed_seconds: float = 0.0
    errors: List[str] = field(default_factory=list)


@dataclass
class PinningDashboard:
    main_index_pinned: bool = False
    total_departments: int = 0
    pinned_departments: int = 0
    total_subjects: int = 0
    pinned_subjects: int = 0
    total_active_pins: int = 0


async def ensure_pinning_tables() -> None:
    async with get_db(config.database_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pinned_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_type TEXT NOT NULL,
                entity_id INTEGER NOT NULL,
                channel_id TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                is_pinned INTEGER DEFAULT 1,
                pinned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(entity_type, entity_id)
            );
            """
        )
        await conn.commit()


async def check_channel_pin_permission(bot: Bot, channel_id: Union[str, int]) -> bool:
    try:
        member = await bot.get_chat_member(chat_id=channel_id, user_id=bot.id)
        if member.status == "creator":
            return True
        if member.status == "administrator":
            return bool(getattr(member, "can_pin_messages", False))
    except Exception as e:
        logger.warning("Could not check pin permission for channel %s: %s", channel_id, e)
    return False


async def locate_entity_message(
    entity_type: str,
    entity_id: int,
) -> Tuple[Optional[Union[str, int]], Optional[int]]:
    ent = entity_type.lower().strip()

    if ent == "main_index":
        main_ch = index_manager.get_main_channel()
        async with get_db(config.database_path) as conn:
            async with conn.execute(
                "SELECT value FROM bot_settings WHERE key = 'main_index_message_id' LIMIT 1;"
            ) as cur:
                row = await cur.fetchone()
                if row and row["value"]:
                    try:
                        return main_ch, int(row["value"])
                    except (ValueError, TypeError):
                        pass

            async with conn.execute(
                "SELECT message_id FROM index_messages WHERE index_tag IN ('main', 'main_index') LIMIT 1;"
            ) as cur:
                row = await cur.fetchone()
                if row and row["message_id"]:
                    return main_ch, int(row["message_id"])

        return main_ch, None

    if ent == "department":
        idx_ch = index_manager.get_index_channel()
        tag = f"dept_{entity_id}"
        async with get_db(config.database_path) as conn:
            async with conn.execute(
                "SELECT message_id FROM index_messages WHERE index_tag = ? LIMIT 1;",
                (tag,),
            ) as cur:
                row = await cur.fetchone()
                if row and row["message_id"]:
                    return idx_ch, int(row["message_id"])
        return idx_ch, None

    if ent == "subject":
        idx_ch = index_manager.get_index_channel()
        async with get_db(config.database_path) as conn:
            async with conn.execute(
                "SELECT index_message_id FROM subjects WHERE id = ? LIMIT 1;",
                (entity_id,),
            ) as cur:
                row = await cur.fetchone()
                if row and row["index_message_id"]:
                    return idx_ch, int(row["index_message_id"])
        return idx_ch, None

    if ent == "lecture":
        async with get_db(config.database_path) as conn:
            async with conn.execute(
                "SELECT channel_id, message_id FROM lectures WHERE id = ? LIMIT 1;",
                (entity_id,),
            ) as cur:
                row = await cur.fetchone()
                if row and row["message_id"]:
                    ch = row["channel_id"] or index_manager.get_main_channel()
                    return ch, int(row["message_id"])
        return None, None

    return None, None


async def pin_entity(
    bot: Bot,
    entity_type: str,
    entity_id: int,
    silent: bool = True,
    admin_id: Optional[int] = None,
) -> PinOperationResult:
    await ensure_pinning_tables()
    ch_id, msg_id = await locate_entity_message(entity_type, entity_id)

    if not ch_id or not msg_id or msg_id <= 0:
        return PinOperationResult(
            success=False,
            entity_type=entity_type,
            entity_id=entity_id,
            error="لم يتم العثور على رسالة منشورة لهذا الكيان للتثبيت.",
        )

    success = await message_manager.pin_message(bot=bot, chat_id=ch_id, message_id=msg_id, silent=silent)
    if not success:
        return PinOperationResult(
            success=False,
            entity_type=entity_type,
            entity_id=entity_id,
            channel_id=ch_id,
            message_id=msg_id,
            error="فشل تثبيت الرسالة بالقناة. تأكد من منح البوت صلاحية التثبيت.",
        )

    if set_pin_status:
        await set_pin_status(entity_type=entity_type, entity_id=entity_id, is_pinned=True)
    else:
        async with get_db(config.database_path) as conn:
            await conn.execute(
                """
                INSERT INTO pinned_messages (entity_type, entity_id, channel_id, message_id, is_pinned, pinned_at)
                VALUES (?, ?, ?, ?, 1, CURRENT_TIMESTAMP)
                ON CONFLICT(entity_type, entity_id) DO UPDATE SET
                    channel_id = excluded.channel_id,
                    message_id = excluded.message_id,
                    is_pinned = 1,
                    pinned_at = CURRENT_TIMESTAMP;
                """,
                (entity_type, entity_id, str(ch_id), msg_id),
            )
            await conn.commit()

    if update_message_pin_state:
        await update_message_pin_state(channel_id=ch_id, message_id=msg_id, is_pinned=True)

    if admin_id:
        await log_admin_action(
            admin_id=admin_id,
            action_type="تثبيت رسالة بالقناة",
            target=f"{entity_type}:{entity_id}",
            details=f"قناة: {ch_id}, رسالة: {msg_id}",
        )

    return PinOperationResult(
        success=True,
        entity_type=entity_type,
        entity_id=entity_id,
        channel_id=ch_id,
        message_id=msg_id,
        is_pinned=True,
    )


async def unpin_entity(
    bot: Bot,
    entity_type: str,
    entity_id: int,
    admin_id: Optional[int] = None,
) -> PinOperationResult:
    await ensure_pinning_tables()
    ch_id, msg_id = await locate_entity_message(entity_type, entity_id)

    if not ch_id or not msg_id or msg_id <= 0:
        return PinOperationResult(
            success=False,
            entity_type=entity_type,
            entity_id=entity_id,
            error="لم يتم العثور على رسالة منشورة لهذا الكيان لإلغاء التثبيت.",
        )

    success = await message_manager.unpin_message(bot=bot, chat_id=ch_id, message_id=msg_id)

    if set_pin_status:
        await set_pin_status(entity_type=entity_type, entity_id=entity_id, is_pinned=False)
    else:
        async with get_db(config.database_path) as conn:
            await conn.execute(
                "UPDATE pinned_messages SET is_pinned = 0 WHERE entity_type = ? AND entity_id = ?;",
                (entity_type, entity_id),
            )
            await conn.commit()

    if update_message_pin_state:
        await update_message_pin_state(channel_id=ch_id, message_id=msg_id, is_pinned=False)

    if admin_id:
        await log_admin_action(
            admin_id=admin_id,
            action_type="إلغاء تثبيت رسالة",
            target=f"{entity_type}:{entity_id}",
            details=f"قناة: {ch_id}, رسالة: {msg_id}",
        )

    return PinOperationResult(
        success=success,
        entity_type=entity_type,
        entity_id=entity_id,
        channel_id=ch_id,
        message_id=msg_id,
        is_pinned=False,
    )


async def toggle_entity(
    bot: Bot,
    entity_type: str,
    entity_id: int,
    silent: bool = True,
    admin_id: Optional[int] = None,
) -> PinOperationResult:
    is_currently_pinned = False

    if get_pin_status:
        is_currently_pinned = await get_pin_status(entity_type=entity_type, entity_id=entity_id)
    else:
        async with get_db(config.database_path) as conn:
            async with conn.execute(
                "SELECT is_pinned FROM pinned_messages WHERE entity_type = ? AND entity_id = ? LIMIT 1;",
                (entity_type, entity_id),
            ) as cur:
                row = await cur.fetchone()
                if row:
                    is_currently_pinned = bool(row["is_pinned"])

    if is_currently_pinned:
        return await unpin_entity(bot=bot, entity_type=entity_type, entity_id=entity_id, admin_id=admin_id)

    return await pin_entity(bot=bot, entity_type=entity_type, entity_id=entity_id, silent=silent, admin_id=admin_id)


async def pin_all_departments(
    bot: Bot,
    silent: bool = True,
    admin_id: Optional[int] = None,
) -> BatchPinOperationResult:
    start_time = time.monotonic()
    result = BatchPinOperationResult(action="pin", entity_type="department")

    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT id, name FROM departments;") as cur:
            depts = await cur.fetchall()

    result.total_target = len(depts)
    for d in depts:
        dept_id = int(d["id"])
        res = await pin_entity(bot=bot, entity_type="department", entity_id=dept_id, silent=silent)
        if res.success:
            result.success_count += 1
        else:
            result.failed_count += 1
            if res.error:
                result.errors.append(f"قسم {d['name']}: {res.error}")

        await asyncio.sleep(0.3)

    result.elapsed_seconds = round(time.monotonic() - start_time, 2)

    if admin_id:
        await log_admin_action(
            admin_id=admin_id,
            action_type="تثبيت جماعي لفهارس الأقسام",
            target="Departments",
            details=f"ناجح: {result.success_count}, فاشل: {result.failed_count}",
        )

    return result


async def unpin_all_departments(
    bot: Bot,
    admin_id: Optional[int] = None,
) -> BatchPinOperationResult:
    start_time = time.monotonic()
    result = BatchPinOperationResult(action="unpin", entity_type="department")

    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT id, name FROM departments;") as cur:
            depts = await cur.fetchall()

    result.total_target = len(depts)
    for d in depts:
        dept_id = int(d["id"])
        res = await unpin_entity(bot=bot, entity_type="department", entity_id=dept_id)
        if res.success:
            result.success_count += 1
        else:
            result.failed_count += 1

        await asyncio.sleep(0.3)

    result.elapsed_seconds = round(time.monotonic() - start_time, 2)

    if admin_id:
        await log_admin_action(
            admin_id=admin_id,
            action_type="إلغاء تثبيت جماعي لفهارس الأقسام",
            target="Departments",
            details=f"ناجح: {result.success_count}, فاشل: {result.failed_count}",
        )

    return result


async def pin_all_subjects(
    bot: Bot,
    department_id: Optional[int] = None,
    silent: bool = True,
    admin_id: Optional[int] = None,
) -> BatchPinOperationResult:
    start_time = time.monotonic()
    result = BatchPinOperationResult(action="pin", entity_type="subject")

    conditions = ["index_message_id IS NOT NULL", "index_message_id > 0"]
    params: List[Any] = []

    if department_id is not None:
        conditions.append("department_id = ?")
        params.append(department_id)

    query = f"SELECT id, name FROM subjects WHERE {' AND '.join(conditions)};"

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, tuple(params)) as cur:
            subjects = await cur.fetchall()

    result.total_target = len(subjects)
    for s in subjects:
        subj_id = int(s["id"])
        res = await pin_entity(bot=bot, entity_type="subject", entity_id=subj_id, silent=silent)
        if res.success:
            result.success_count += 1
        else:
            result.failed_count += 1
            if res.error:
                result.errors.append(f"مادة {s['name']}: {res.error}")

        await asyncio.sleep(0.3)

    result.elapsed_seconds = round(time.monotonic() - start_time, 2)

    if admin_id:
        await log_admin_action(
            admin_id=admin_id,
            action_type="تثبيت جماعي لفهارس المواد",
            target=f"Dept:{department_id or 'All'}",
            details=f"ناجح: {result.success_count}, فاشل: {result.failed_count}",
        )

    return result


async def unpin_all_subjects(
    bot: Bot,
    department_id: Optional[int] = None,
    admin_id: Optional[int] = None,
) -> BatchPinOperationResult:
    start_time = time.monotonic()
    result = BatchPinOperationResult(action="unpin", entity_type="subject")

    conditions = ["index_message_id IS NOT NULL", "index_message_id > 0"]
    params: List[Any] = []

    if department_id is not None:
        conditions.append("department_id = ?")
        params.append(department_id)

    query = f"SELECT id, name FROM subjects WHERE {' AND '.join(conditions)};"

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, tuple(params)) as cur:
            subjects = await cur.fetchall()

    result.total_target = len(subjects)
    for s in subjects:
        subj_id = int(s["id"])
        res = await unpin_entity(bot=bot, entity_type="subject", entity_id=subj_id)
        if res.success:
            result.success_count += 1
        else:
            result.failed_count += 1

        await asyncio.sleep(0.3)

    result.elapsed_seconds = round(time.monotonic() - start_time, 2)

    if admin_id:
        await log_admin_action(
            admin_id=admin_id,
            action_type="إلغاء تثبيت جماعي لفهارس المواد",
            target=f"Dept:{department_id or 'All'}",
            details=f"ناجح: {result.success_count}, فاشل: {result.failed_count}",
        )

    return result


async def unpin_everything_in_channels(
    bot: Bot,
    admin_id: Optional[int] = None,
) -> BatchPinOperationResult:
    start_time = time.monotonic()
    result = BatchPinOperationResult(action="unpin_everything", entity_type="all")

    pinned_records: List[Dict[str, Any]] = []
    if get_all_pinned_items:
        pinned_records = await get_all_pinned_items()
    else:
        async with get_db(config.database_path) as conn:
            async with conn.execute("SELECT * FROM pinned_messages WHERE is_pinned = 1;") as cur:
                rows = await cur.fetchall()
                pinned_records = [dict(r) for r in rows]

    result.total_target = len(pinned_records)

    for item in pinned_records:
        ch = item["channel_id"]
        msg = item["message_id"]
        ok = await message_manager.unpin_message(bot=bot, chat_id=ch, message_id=msg)
        if ok:
            result.success_count += 1
        else:
            result.failed_count += 1

        await asyncio.sleep(0.25)

    if set_bulk_pin_status:
        await set_bulk_pin_status(is_pinned=False)
    else:
        async with get_db(config.database_path) as conn:
            await conn.execute("UPDATE pinned_messages SET is_pinned = 0;")
            await conn.commit()

    result.elapsed_seconds = round(time.monotonic() - start_time, 2)

    if admin_id:
        await log_admin_action(
            admin_id=admin_id,
            action_type="إلغاء تثبيت شامل لكافة الرسائل",
            target="Channel Messages",
            details=f"تم إزالة التثبيت عن {result.success_count} رسالة",
        )

    return result


async def get_pinning_dashboard() -> PinningDashboard:
    dashboard = PinningDashboard()
    await ensure_pinning_tables()

    async with get_db(config.database_path) as conn:
        async with conn.execute(
            "SELECT is_pinned FROM pinned_messages WHERE entity_type = 'main_index' LIMIT 1;"
        ) as cur:
            row = await cur.fetchone()
            if row:
                dashboard.main_index_pinned = bool(row["is_pinned"])

        async with conn.execute("SELECT COUNT(*) FROM departments;") as cur:
            dashboard.total_departments = int((await cur.fetchone())[0])

        async with conn.execute(
            "SELECT COUNT(*) FROM pinned_messages WHERE entity_type = 'department' AND is_pinned = 1;"
        ) as cur:
            dashboard.pinned_departments = int((await cur.fetchone())[0])

        async with conn.execute("SELECT COUNT(*) FROM subjects WHERE index_message_id > 0;") as cur:
            dashboard.total_subjects = int((await cur.fetchone())[0])

        async with conn.execute(
            "SELECT COUNT(*) FROM pinned_messages WHERE entity_type = 'subject' AND is_pinned = 1;"
        ) as cur:
            dashboard.pinned_subjects = int((await cur.fetchone())[0])

        async with conn.execute("SELECT COUNT(*) FROM pinned_messages WHERE is_pinned = 1;") as cur:
            dashboard.total_active_pins = int((await cur.fetchone())[0])

    return dashboard