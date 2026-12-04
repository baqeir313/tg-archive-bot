import asyncio
import html
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Coroutine, Dict, List, Optional, Set, Tuple, Union
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter

from config import config
from database import db
from database.db import get_db
from bot.services import index_manager, main_index_manager

try:
    from database.audit_log import log_admin_action
except ImportError:
    async def log_admin_action(*args, **kwargs):
        pass

try:
    from bot.services import published_message_sync
except ImportError:
    published_message_sync = None

logger = logging.getLogger(__name__)


@dataclass
class SyncReport:
    total_subjects: int = 0
    updated_subjects: int = 0
    failed_subjects: int = 0
    total_departments: int = 0
    updated_departments: int = 0
    failed_departments: int = 0
    main_index_updated: bool = False
    published_messages_updated: int = 0
    published_messages_failed: int = 0
    elapsed_seconds: float = 0.0
    errors: List[str] = field(default_factory=list)


@dataclass
class IndexHealthReport:
    healthy: bool = True
    total_subjects: int = 0
    subjects_with_index: int = 0
    subjects_missing_index: int = 0
    total_departments: int = 0
    departments_with_index: int = 0
    departments_missing_index: int = 0
    main_index_exists: bool = False
    broken_references: List[Dict[str, Any]] = field(default_factory=list)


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


async def _safe_sync_step(func: Callable[..., Coroutine[Any, Any, Any]], *args, **kwargs) -> Tuple[bool, Any, Optional[str]]:
    for attempt in range(3):
        try:
            res = await func(*args, **kwargs)
            return True, res, None
        except TelegramRetryAfter as e:
            wait_time = int(e.retry_after) + 1
            logger.warning("Flood control exceeded. Waiting %s seconds.", wait_time)
            await asyncio.sleep(wait_time)
        except TelegramBadRequest as e:
            err_msg = str(e).lower()
            if "message is not modified" in err_msg:
                return True, True, None
            return False, None, str(e)
        except Exception as e:
            logger.error("Sync operation encountered an error: %s", e)
            return False, None, str(e)
    return False, None, "تجاوز عدد المحاولات المسموح بها بسبب قيود تيليجرام."


async def sync_subject_hierarchy(
    bot: Bot,
    subject_id: int,
    force_recreate: bool = False,
) -> Dict[str, Any]:
    subject = await _safe_db_call(db.get_subject_by_id, config.database_path, subject_id)
    if not subject:
        return {"success": False, "error": "المادة غير موجودة."}

    subj_dict = dict(subject)
    dept_id = subj_dict.get("department_id")

    ok, subject_url, err = await _safe_sync_step(
        index_manager.update_subject_index,
        bot=bot,
        subject_id=subject_id,
        force_recreate=force_recreate,
    )

    dept_url = None
    if dept_id:
        _, dept_url, _ = await _safe_sync_step(
            index_manager.update_department_combined_index,
            bot=bot,
            department_id=dept_id,
            force_recreate=force_recreate,
        )

    _, main_url, _ = await _safe_sync_step(
        main_index_manager.sync_main_index,
        bot=bot,
        force_recreate=force_recreate,
    )

    return {
        "success": bool(ok and subject_url),
        "subject_id": subject_id,
        "subject_url": subject_url,
        "department_url": dept_url,
        "main_index_url": main_url,
        "error": err,
    }


async def sync_department_hierarchy(
    bot: Bot,
    department_id: int,
    sync_children_subjects: bool = False,
    force_recreate: bool = False,
    progress_callback: Optional[Callable[[int, int, str], Coroutine[Any, Any, None]]] = None,
) -> Dict[str, Any]:
    dept = await _safe_db_call(db.get_department_by_id, config.database_path, department_id)
    if not dept:
        return {"success": False, "error": "القسم غير موجود."}

    updated_subs = 0
    failed_subs = 0

    if sync_children_subjects:
        subjects = await _safe_db_call(db.get_all_subjects_for_department, config.database_path, department_id) or []
        total_subs = len(subjects)

        for idx, s in enumerate(subjects, 1):
            sub_id = int(s["id"])
            ok, res, _ = await _safe_sync_step(
                index_manager.update_subject_index,
                bot=bot,
                subject_id=sub_id,
                force_recreate=force_recreate,
            )
            if ok and res:
                updated_subs += 1
            else:
                failed_subs += 1

            if progress_callback:
                try:
                    await progress_callback(idx, total_subs, s.get("name", ""))
                except Exception:
                    pass

            await asyncio.sleep(0.35)

    ok_dept, dept_url, _ = await _safe_sync_step(
        index_manager.update_department_combined_index,
        bot=bot,
        department_id=department_id,
        force_recreate=force_recreate,
    )

    _, main_url, _ = await _safe_sync_step(
        main_index_manager.sync_main_index,
        bot=bot,
        force_recreate=force_recreate,
    )

    return {
        "success": bool(ok_dept and dept_url),
        "department_id": department_id,
        "department_url": dept_url,
        "main_index_url": main_url,
        "children_updated": updated_subs,
        "children_failed": failed_subs,
    }


async def sync_all_channel_indexes(
    bot: Bot,
    admin_id: Optional[int] = None,
    force_recreate: bool = False,
    progress_callback: Optional[Callable[[int, int, str], Coroutine[Any, Any, None]]] = None,
    sync_published_messages: bool = False,
) -> SyncReport:
    start_time = time.monotonic()
    report = SyncReport()

    depts = await _safe_db_call(db.get_departments, config.database_path) or []
    report.total_departments = len(depts)

    all_subjects: List[Dict[str, Any]] = []
    for d in depts:
        subs = await _safe_db_call(db.get_all_subjects_for_department, config.database_path, d["id"]) or []
        all_subjects.extend([dict(s) for s in subs])

    report.total_subjects = len(all_subjects)
    total_operations = report.total_subjects + report.total_departments + 1
    current_op = 0

    for s in all_subjects:
        current_op += 1
        sub_id = int(s["id"])
        sub_name = s.get("name", "")

        ok, res, err = await _safe_sync_step(
            index_manager.update_subject_index,
            bot=bot,
            subject_id=sub_id,
            force_recreate=force_recreate,
        )
        if ok and res:
            report.updated_subjects += 1
        else:
            report.failed_subjects += 1
            report.errors.append(f"تعذر تحديث فهرس مادة {sub_name}: {err or 'خطأ غير معروف'}")

        if progress_callback and current_op % 2 == 0:
            try:
                await progress_callback(current_op, total_operations, f"مادة: {sub_name}")
            except Exception:
                pass

        await asyncio.sleep(0.35)

    for d in depts:
        current_op += 1
        dept_id = int(d["id"])
        dept_name = d.get("name", "")

        ok, res, err = await _safe_sync_step(
            index_manager.update_department_combined_index,
            bot=bot,
            department_id=dept_id,
            force_recreate=force_recreate,
        )
        if ok and res:
            report.updated_departments += 1
        else:
            report.failed_departments += 1
            report.errors.append(f"تعذر تحديث فهرس قسم {dept_name}: {err or 'خطأ غير معروف'}")

        if progress_callback:
            try:
                await progress_callback(current_op, total_operations, f"قسم: {dept_name}")
            except Exception:
                pass

        await asyncio.sleep(0.35)

    current_op += 1
    ok_main, main_res, _ = await _safe_sync_step(
        main_index_manager.sync_main_index,
        bot=bot,
        force_recreate=force_recreate,
    )
    report.main_index_updated = bool(ok_main and main_res)

    if sync_published_messages and published_message_sync:
        try:
            if hasattr(published_message_sync, "sync_all_published_messages"):
                pub_res = await published_message_sync.sync_all_published_messages(bot=bot)
                if isinstance(pub_res, dict):
                    report.published_messages_updated = pub_res.get("updated", 0)
                    report.published_messages_failed = pub_res.get("failed", 0)
        except Exception as e:
            logger.error("Failed to sync published messages: %s", e)

    if progress_callback:
        try:
            await progress_callback(total_operations, total_operations, "اكتملت المزامنة")
        except Exception:
            pass

    report.elapsed_seconds = round(time.monotonic() - start_time, 2)

    if admin_id:
        await log_admin_action(
            admin_id=admin_id,
            action_type="مزامنة شاملة للفهارس",
            target="Channel Indexes",
            details=f"مواد: {report.updated_subjects}/{report.total_subjects}, أقسام: {report.updated_departments}/{report.total_departments}",
        )

    return report


async def diagnose_index_health(bot: Bot) -> IndexHealthReport:
    report = IndexHealthReport()

    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT id, name, index_message_id FROM subjects;") as cur:
            subjects = await cur.fetchall()

        async with conn.execute("SELECT id, name FROM departments;") as cur:
            depts = await cur.fetchall()

    report.total_subjects = len(subjects)
    report.total_departments = len(depts)

    for s in subjects:
        msg_id = s["index_message_id"]
        if msg_id and msg_id > 0:
            report.subjects_with_index += 1
        else:
            report.subjects_missing_index += 1
            report.healthy = False
            report.broken_references.append({
                "type": "subject_missing_index",
                "id": s["id"],
                "name": s["name"],
            })

    async with get_db(config.database_path) as conn:
        for d in depts:
            tag = f"dept_{d['id']}"
            async with conn.execute(
                "SELECT message_id FROM index_messages WHERE index_tag = ? LIMIT 1;",
                (tag,),
            ) as cur:
                row = await cur.fetchone()
                if row and row["message_id"]:
                    report.departments_with_index += 1
                else:
                    report.departments_missing_index += 1
                    report.healthy = False
                    report.broken_references.append({
                        "type": "dept_missing_index",
                        "id": d["id"],
                        "name": d["name"],
                    })

    try:
        main_msg_id = await main_index_manager.get_main_index_message_id()
        report.main_index_exists = bool(main_msg_id and main_msg_id > 0)
    except Exception:
        report.main_index_exists = False

    if not report.main_index_exists:
        report.healthy = False

    return report


async def repair_broken_indexes(
    bot: Bot,
    admin_id: Optional[int] = None,
) -> SyncReport:
    health = await diagnose_index_health(bot=bot)
    report = SyncReport()
    start_time = time.monotonic()

    for item in health.broken_references:
        item_type = item["type"]
        item_id = item["id"]

        if item_type == "subject_missing_index":
            report.total_subjects += 1
            ok, res, err = await _safe_sync_step(
                index_manager.update_subject_index,
                bot=bot,
                subject_id=item_id,
                force_recreate=True,
            )
            if ok and res:
                report.updated_subjects += 1
            else:
                report.failed_subjects += 1
                report.errors.append(f"تعذر إصلاح فهرس مادة {item['name']}: {err}")

        elif item_type == "dept_missing_index":
            report.total_departments += 1
            ok, res, err = await _safe_sync_step(
                index_manager.update_department_combined_index,
                bot=bot,
                department_id=item_id,
                force_recreate=True,
            )
            if ok and res:
                report.updated_departments += 1
            else:
                report.failed_departments += 1
                report.errors.append(f"تعذر إصلاح فهرس قسم {item['name']}: {err}")

        await asyncio.sleep(0.35)

    if not health.main_index_exists:
        ok_main, main_res, _ = await _safe_sync_step(
            main_index_manager.sync_main_index,
            bot=bot,
            force_recreate=True,
        )
        report.main_index_updated = bool(ok_main and main_res)

    report.elapsed_seconds = round(time.monotonic() - start_time, 2)

    if admin_id:
        await log_admin_action(
            admin_id=admin_id,
            action_type="إصلاح الفهارس التالفة",
            target="Broken Indexes",
            details=f"تم إصلاح {report.updated_subjects + report.updated_departments} فهرساً",
        )

    return report


def format_sync_report_text(report: SyncReport) -> str:
    status_emoji = "✅" if not report.errors else "⚠️"
    main_status = "تم التحديث 🟢" if report.main_index_updated else "لم يتغير ⚪"

    lines = [
        f"{status_emoji} <b>تقرير المزامنة الشاملة لفهارس القنوات:</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
        f"• فهارس المواد المحدثة: <b>{report.updated_subjects}</b> من أصل <b>{report.total_subjects}</b>",
        f"• فهارس الأقسام المحدثة: <b>{report.updated_departments}</b> من أصل <b>{report.total_departments}</b>",
        f"• الفهرست العام للقناة: <b>{main_status}</b>",
        f"• فهارس تعذر تحديثها: <b>{report.failed_subjects + report.failed_departments}</b>",
        f"• الوقت المستغرق: <b>{report.elapsed_seconds} ثانية</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
    ]

    if not report.errors:
        lines.append("<i>تمت مزامنة كافة الفهارس وتحديثها بنجاح تام.</i>")
    else:
        lines.append("❌ <b>الأخطاء التي تم رصدها أثناء المزامنة:</b>")
        for err in report.errors[:4]:
            lines.append(f"• {html.escape(err)}")

    return "\n".join(lines)


def format_health_report_text(report: IndexHealthReport) -> str:
    status_icon = "🟢 سليمة تماماً" if report.healthy else "🔴 تتطلب الصيانة والإصلاح"
    main_status = "منشور ومفهرس ✅" if report.main_index_exists else "مفقود أو غير منشأ ❌"

    lines = [
        f"🏥 <b>تقرير الفحص الصحي لفهارس القناة:</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
        f"• الحالة العامة للمنظومة: <b>{status_icon}</b>",
        f"• الفهرست العام للقناة: <b>{main_status}</b>",
        f"• فهارس الأقسام النشطة: <b>{report.departments_with_index}</b> من أصل <b>{report.total_departments}</b>",
        f"• فهارس المواد المنشورة: <b>{report.subjects_with_index}</b> من أصل <b>{report.total_subjects}</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
    ]

    if report.healthy:
        lines.append("<i>كافة رسائل الفهارس للأقسام والمواد مربوطة ومنشورة بشكل سليم في القنوات.</i>")
    else:
        lines.append("⚠️ <b>النواقص والمشاكل المرصودة:</b>")
        if report.departments_missing_index > 0:
            lines.append(f"• يوجد <b>{report.departments_missing_index}</b> قسماً بدون رسالة فهرس مجمعة.")
        if report.subjects_missing_index > 0:
            lines.append(f"• يوجد <b>{report.subjects_missing_index}</b> مادة بدون رسالة فهرس مستقلة.")
        lines.append("\n<i>يمكنك النقر على زر (إصلاح النواقص تلقائياً) لإعادة إنشائها فوراً.</i>")

    return "\n".join(lines)