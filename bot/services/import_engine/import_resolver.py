import asyncio
import html
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from aiogram import Bot

from config import config

try:
    from database.connections import get_db
except ImportError:
    try:
        from database.db import get_db
    except ImportError:
        from database import get_db

try:
    from bot.services import index_manager, main_index_manager
except ImportError:
    index_manager = None
    main_index_manager = None

try:
    from bot.services import message_manager
except ImportError:
    message_manager = None

try:
    from bot.services.tracking_services import log_admin_action
except ImportError:
    try:
        from database.audit_log import log_admin_action
    except ImportError:
        async def log_admin_action(*args, **kwargs):
            pass

try:
    from database.message_registry import register_message
except ImportError:
    register_message = None

logger = logging.getLogger(__name__)


@dataclass
class ConflictComparison:
    conflict_id: int
    job_id: str
    admin_id: int
    department_id: int
    academic_year: int
    course: int
    subject_id: int
    subject_name: str
    content_kind: str
    item_number: int
    proposed_number: int
    candidate_url: str
    candidate_title: str
    candidate_file_id: str
    candidate_channel_id: str
    candidate_message_id: int
    existing_lecture_id: int
    existing_url: str
    existing_title: str
    existing_message_id: int
    has_url_change: bool
    has_title_change: bool
    has_file_change: bool


@dataclass
class ResolutionOutcome:
    success: bool
    action: str
    conflict_id: int
    affected_subject_id: Optional[int] = None
    final_item_number: Optional[int] = None
    error: Optional[str] = None


@dataclass
class BulkResolutionSummary:
    total_conflicts: int = 0
    resolved_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    strategy_applied: str = ""
    affected_subjects_count: int = 0
    errors: List[str] = field(default_factory=list)


# ==========================================
# دالات مساعدة لقاعدة البيانات (Dynamic Columns)
# ==========================================

def _get_val(row: Any, key: str, fallback: Any = None) -> Any:
    """استخراج قيمة الحقل بأمان سواء كان السجل قاموساً أو كائن Row."""
    try:
        if isinstance(row, dict):
            val = row.get(key)
        elif hasattr(row, "keys") and key in row.keys():
            val = row[key]
        else:
            val = None
        return fallback if val is None else val
    except Exception:
        return fallback


async def get_lectures_columns(db_path: str) -> set[str]:
    async with get_db(db_path) as conn:
        async with conn.execute("PRAGMA table_info(lectures);") as cur:
            rows = await cur.fetchall()
            return {r[1] if isinstance(r, tuple) else r["name"] for r in rows}


async def get_raw_conflict(conflict_id: int) -> Optional[Dict[str, Any]]:
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            "SELECT * FROM import_conflicts WHERE id = ? LIMIT 1;",
            (conflict_id,),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def inspect_conflict(conflict_id: int) -> Optional[ConflictComparison]:
    c = await get_raw_conflict(conflict_id)
    if not c:
        return None

    cand_url = (_get_val(c, "candidate_url") or _get_val(c, "new_post_url", "")).strip()
    exist_url = (_get_val(c, "existing_url") or _get_val(c, "old_post_url", "")).strip()
    cand_title = (_get_val(c, "candidate_title") or _get_val(c, "title", "")).strip()
    exist_title = str(_get_val(c, "existing_title", "")).strip()
    cand_file = str(_get_val(c, "candidate_file_id", "")).strip()

    num = _get_val(c, "item_number")
    if num is None or num == 0:
        num = _get_val(c, "lecture_number", 1)

    return ConflictComparison(
        conflict_id=_get_val(c, "id", 0),
        job_id=str(_get_val(c, "job_id", "default_job")),
        admin_id=_get_val(c, "admin_id", 0),
        department_id=_get_val(c, "department_id", 0),
        academic_year=_get_val(c, "academic_year", 1),
        course=_get_val(c, "course", 1),
        subject_id=_get_val(c, "subject_id", 0),
        subject_name=str(_get_val(c, "subject_name", "المحتوى العام")),
        content_kind=str(_get_val(c, "content_kind", "lecture")),
        item_number=int(num),
        proposed_number=int(_get_val(c, "proposed_number", 0)),
        candidate_url=cand_url,
        candidate_title=cand_title,
        candidate_file_id=cand_file,
        candidate_channel_id=str(_get_val(c, "candidate_channel_id", "")),
        candidate_message_id=int(_get_val(c, "candidate_message_id", 0)),
        existing_lecture_id=int(_get_val(c, "existing_lecture_id", 0)),
        existing_url=exist_url,
        existing_title=exist_title,
        existing_message_id=int(_get_val(c, "existing_message_id", 0)),
        has_url_change=bool(cand_url and cand_url != exist_url),
        has_title_change=bool(cand_title and cand_title != exist_title),
        has_file_change=bool(cand_file),
    )


# ==========================================
# استراتيجيات فض التعارض
# ==========================================

async def resolve_replace(
    bot: Bot,
    conflict: Dict[str, Any],
    sync_telegram: bool = True,
) -> ResolutionOutcome:
    """استبدال المحاضرة المسجلة مسبقاً بالرابط والبيانات الجديدة المستوردة."""
    conflict_id = _get_val(conflict, "id")
    existing_id = _get_val(conflict, "existing_lecture_id", 0)
    subject_id = _get_val(conflict, "subject_id", 0)

    cand_url = (_get_val(conflict, "candidate_url") or _get_val(conflict, "new_post_url", "")).strip()
    cand_title = (_get_val(conflict, "candidate_title") or _get_val(conflict, "title", "")).strip()
    cand_file_id = str(_get_val(conflict, "candidate_file_id", "")).strip()
    cand_file_unique_id = str(_get_val(conflict, "candidate_file_unique_id", "")).strip()
    cand_channel_id = str(_get_val(conflict, "candidate_channel_id", "")).strip()
    cand_msg_id = int(_get_val(conflict, "candidate_message_id", 0) or 0)

    kind = str(_get_val(conflict, "content_kind", "lecture"))
    num = _get_val(conflict, "item_number") or _get_val(conflict, "lecture_number", 1)

    cols = await get_lectures_columns(config.database_path)
    col_kind = "content_kind" if "content_kind" in cols else ("content_type" if "content_type" in cols else "type")
    col_num = "item_number" if "item_number" in cols else ("lecture_number" if "lecture_number" in cols else "number")
    col_url = "post_url" if "post_url" in cols else ("message_url" if "message_url" in cols else "url")

    async with get_db(config.database_path) as conn:
        try:
            # إذا لم يكن معرف المحاضرة مسجلاً بدقة في التعارض، يتم البحث عنه بالرقم والنوع
            if not existing_id or existing_id <= 0:
                async with conn.execute(
                    f"SELECT id FROM lectures WHERE subject_id = ? AND {col_kind} = ? AND {col_num} = ? LIMIT 1;",
                    (subject_id, kind, num),
                ) as cur:
                    row = await cur.fetchone()
                    if row:
                        existing_id = row["id"]

            set_clauses = [f"{col_url} = ?", "title = CASE WHEN ? != '' THEN ? ELSE title END"]
            params = [cand_url, cand_title, cand_title]

            if "file_id" in cols and cand_file_id:
                set_clauses.append("file_id = ?")
                params.append(cand_file_id)

            if "file_unique_id" in cols and cand_file_unique_id:
                set_clauses.append("file_unique_id = ?")
                params.append(cand_file_unique_id)

            if "channel_id" in cols and cand_channel_id:
                set_clauses.append("channel_id = ?")
                params.append(cand_channel_id)

            if "message_id" in cols and cand_msg_id > 0:
                set_clauses.append("message_id = ?")
                params.append(cand_msg_id)

            if "updated_at" in cols:
                set_clauses.append("updated_at = CURRENT_TIMESTAMP")

            if existing_id and existing_id > 0:
                update_sql = f"UPDATE lectures SET {', '.join(set_clauses)} WHERE id = ?;"
                params.append(existing_id)
            else:
                update_sql = f"UPDATE lectures SET {', '.join(set_clauses)} WHERE subject_id = ? AND {col_kind} = ? AND {col_num} = ?;"
                params.extend([subject_id, kind, num])

            await conn.execute(update_sql, tuple(params))

            await conn.execute(
                """
                UPDATE import_conflicts
                SET status = 'resolved',
                    resolution_action = 'replace',
                    resolved_at = CURRENT_TIMESTAMP
                WHERE id = ?;
                """,
                (conflict_id,),
            )
            await conn.commit()
        except Exception as e:
            logger.error("Failed to execute replace resolution in DB: %s", e)
            return ResolutionOutcome(
                success=False,
                action="replace",
                conflict_id=conflict_id,
                error=f"خطأ قاعدة بيانات: {str(e)}",
            )

    if register_message and cand_channel_id and cand_msg_id > 0 and existing_id:
        try:
            await register_message(
                channel_id=cand_channel_id,
                message_id=cand_msg_id,
                message_type="lecture",
                entity_type="lecture",
                entity_id=existing_id,
                post_url=cand_url,
            )
        except Exception:
            pass

    return ResolutionOutcome(
        success=True,
        action="replace",
        conflict_id=conflict_id,
        affected_subject_id=subject_id,
        final_item_number=int(num),
    )


async def resolve_keep_both(
    bot: Bot,
    conflict: Dict[str, Any],
    custom_number: Optional[int] = None,
) -> ResolutionOutcome:
    """حفظ الرابط الجديد برقم تسلسلي تالٍ مع الإبقاء على الرابط القديم."""
    conflict_id = _get_val(conflict, "id")
    subject_id = _get_val(conflict, "subject_id", 0)
    kind = str(_get_val(conflict, "content_kind", "lecture"))

    cols = await get_lectures_columns(config.database_path)
    col_kind = "content_kind" if "content_kind" in cols else ("content_type" if "content_type" in cols else "type")
    col_num = "item_number" if "item_number" in cols else ("lecture_number" if "lecture_number" in cols else "number")
    col_url = "post_url" if "post_url" in cols else ("message_url" if "message_url" in cols else "url")

    chosen_number = custom_number if (custom_number and custom_number > 0) else _get_val(conflict, "proposed_number", 0)
    if not chosen_number:
        async with get_db(config.database_path) as conn:
            async with conn.execute(
                f"SELECT MAX({col_num}) as max_n FROM lectures WHERE subject_id = ? AND {col_kind} = ?;",
                (subject_id, kind),
            ) as cur:
                row = await cur.fetchone()
                chosen_number = (int(row["max_n"]) + 1) if (row and row["max_n"]) else 1

    cand_url = (_get_val(conflict, "candidate_url") or _get_val(conflict, "new_post_url", "")).strip()
    cand_title = (_get_val(conflict, "candidate_title") or _get_val(conflict, "title", "")).strip()
    cand_file_id = str(_get_val(conflict, "candidate_file_id", "")).strip()
    cand_file_unique_id = str(_get_val(conflict, "candidate_file_unique_id", "")).strip()
    cand_channel_id = str(_get_val(conflict, "candidate_channel_id", "")).strip()
    cand_msg_id = int(_get_val(conflict, "candidate_message_id", 0) or 0)

    insert_cols = ["subject_id", col_kind, col_num, col_url, "title"]
    insert_vals = [subject_id, kind, chosen_number, cand_url, cand_title]

    if "file_id" in cols:
        insert_cols.append("file_id")
        insert_vals.append(cand_file_id)

    if "file_unique_id" in cols:
        insert_cols.append("file_unique_id")
        insert_vals.append(cand_file_unique_id)

    if "channel_id" in cols:
        insert_cols.append("channel_id")
        insert_vals.append(cand_channel_id)

    if "message_id" in cols:
        insert_cols.append("message_id")
        insert_vals.append(cand_msg_id)

    placeholders = ", ".join(["?"] * len(insert_vals))
    new_lec_id = None

    async with get_db(config.database_path) as conn:
        try:
            insert_sql = f"INSERT INTO lectures ({', '.join(insert_cols)}) VALUES ({placeholders});"
            cur_ins = await conn.execute(insert_sql, tuple(insert_vals))
            new_lec_id = cur_ins.lastrowid

            await conn.execute(
                """
                UPDATE import_conflicts
                SET status = 'resolved',
                    resolution_action = ?,
                    resolved_at = CURRENT_TIMESTAMP
                WHERE id = ?;
                """,
                (f"keep_both_as_{chosen_number}", conflict_id),
            )
            await conn.commit()
        except Exception as e:
            logger.error("Failed to execute keep_both resolution: %s", e)
            return ResolutionOutcome(
                success=False,
                action="keep_both",
                conflict_id=conflict_id,
                error=f"خطأ أثناء حفظ العنصر الجديد: {str(e)}",
            )

    if register_message and cand_channel_id and cand_msg_id > 0 and new_lec_id:
        try:
            await register_message(
                channel_id=cand_channel_id,
                message_id=cand_msg_id,
                message_type="lecture",
                entity_type="lecture",
                entity_id=new_lec_id,
                post_url=cand_url,
            )
        except Exception:
            pass

    return ResolutionOutcome(
        success=True,
        action="keep_both",
        conflict_id=conflict_id,
        affected_subject_id=subject_id,
        final_item_number=chosen_number,
    )


async def resolve_skip(conflict: Dict[str, Any]) -> ResolutionOutcome:
    """تخطي التعارض مع الإبقاء على الرابط القديم دون أي تعديل."""
    conflict_id = _get_val(conflict, "id")
    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                UPDATE import_conflicts
                SET status = 'resolved',
                    resolution_action = 'skip',
                    resolved_at = CURRENT_TIMESTAMP
                WHERE id = ?;
                """,
                (conflict_id,),
            )
            await conn.commit()
            return ResolutionOutcome(
                success=True,
                action="skip",
                conflict_id=conflict_id,
                affected_subject_id=_get_val(conflict, "subject_id"),
                final_item_number=_get_val(conflict, "item_number") or _get_val(conflict, "lecture_number"),
            )
        except Exception as e:
            logger.error("Failed to skip conflict: %s", e)
            return ResolutionOutcome(
                success=False,
                action="skip",
                conflict_id=conflict_id,
                error=str(e),
            )


# ==========================================
# الموجه الرئيسي لفض التعارضات
# ==========================================

async def resolve_conflict_by_id(
    bot: Bot,
    conflict_id: int,
    action: str,
    custom_number: Optional[int] = None,
    sync_telegram: bool = True,
    admin_id: Optional[int] = None,
) -> ResolutionOutcome:
    conflict = await get_raw_conflict(conflict_id)
    if not conflict:
        return ResolutionOutcome(success=False, action=action, conflict_id=conflict_id, error="التعارض غير موجود.")

    if _get_val(conflict, "status") != "pending":
        return ResolutionOutcome(success=False, action=action, conflict_id=conflict_id, error="تم فض هذا التعارض مسبقاً.")

    act = action.lower().strip()
    if act in ("replace", "replaced"):
        outcome = await resolve_replace(bot=bot, conflict=conflict, sync_telegram=sync_telegram)
    elif act in ("keep_both", "both"):
        outcome = await resolve_keep_both(bot=bot, conflict=conflict, custom_number=custom_number)
    elif act in ("skip", "skipped", "keep_old", "old"):
        outcome = await resolve_skip(conflict=conflict)
    else:
        return ResolutionOutcome(success=False, action=action, conflict_id=conflict_id, error=f"إجراء غير معروف: {action}")

    if outcome.success and outcome.affected_subject_id and outcome.action != "skip" and sync_telegram:
        try:
            if index_manager and hasattr(index_manager, "update_subject_index"):
                await index_manager.update_subject_index(bot, outcome.affected_subject_id)
            dept_id = _get_val(conflict, "department_id")
            if dept_id and index_manager and hasattr(index_manager, "update_department_combined_index"):
                await index_manager.update_department_combined_index(bot, dept_id)
        except Exception as e:
            logger.warning("Index sync error after conflict resolution: %s", e)

    if admin_id and outcome.success:
        try:
            await log_admin_action(
                admin_id=admin_id,
                action_type="فض تعارض استيراد",
                details=f"Conflict:{conflict_id} | الإجراء: {outcome.action}, مادة: {_get_val(conflict, 'subject_name')}, رقم: {outcome.final_item_number}",
            )
        except Exception:
            pass

    return outcome


async def execute_bulk_resolution(
    bot: Bot,
    admin_id: int,
    strategy: str,
    job_id: Optional[str] = None,
    dept_id: Optional[int] = None,
) -> BulkResolutionSummary:
    """تنفيذ الفض الجماعي لكافة التعارضات المعلقة دفعة واحدة."""
    summary = BulkResolutionSummary(strategy_applied=strategy)
    strat = strategy.lower().strip()

    valid_strats = ("replace", "keep_both", "skip", "keep_old")
    if strat not in valid_strats:
        summary.errors.append(f"استراتيجية غير مدعومة: {strategy}")
        return summary

    conditions = ["status = 'pending'"]
    params: List[Any] = []

    if job_id:
        conditions.append("job_id = ?")
        params.append(job_id)

    if dept_id:
        conditions.append("department_id = ?")
        params.append(dept_id)

    query = f"SELECT * FROM import_conflicts WHERE {' AND '.join(conditions)} ORDER BY id ASC;"

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, tuple(params)) as cur:
            rows = await cur.fetchall()
            conflicts = [dict(r) for r in rows]

    summary.total_conflicts = len(conflicts)
    if not conflicts:
        return summary

    affected_subjects: Set[int] = set()
    affected_departments: Set[int] = set()

    for item in conflicts:
        res = await resolve_conflict_by_id(
            bot=bot,
            conflict_id=_get_val(item, "id"),
            action=strat,
            sync_telegram=False,
            admin_id=None,
        )

        if res.success:
            summary.resolved_count += 1
            if res.action in ("skip", "keep_old"):
                summary.skipped_count += 1
            if res.affected_subject_id and res.action not in ("skip", "keep_old"):
                affected_subjects.add(res.affected_subject_id)
            d_id = _get_val(item, "department_id")
            if d_id and res.action not in ("skip", "keep_old"):
                affected_departments.add(d_id)
        else:
            summary.failed_count += 1
            if res.error:
                summary.errors.append(f"تعارض #{_get_val(item, 'id')}: {res.error}")

    # تحديث الفهارس المتأثرة مرة واحدة لتفادي تكرار طلبات تيليجرام
    for sid in affected_subjects:
        if index_manager and hasattr(index_manager, "update_subject_index"):
            try:
                await index_manager.update_subject_index(bot, sid)
            except Exception:
                pass

    for did in affected_departments:
        if index_manager and hasattr(index_manager, "update_department_combined_index"):
            try:
                await index_manager.update_department_combined_index(bot, did)
            except Exception:
                pass

    if affected_departments and main_index_manager and hasattr(main_index_manager, "sync_main_index"):
        try:
            await main_index_manager.sync_main_index(bot, force_recreate=False)
        except Exception:
            pass

    summary.affected_subjects_count = len(affected_subjects)

    try:
        await log_admin_action(
            admin_id=admin_id,
            action_type="حل جماعي للتعارضات",
            details=f"استراتيجية: {strategy}, نجاح: {summary.resolved_count}, فشل: {summary.failed_count}",
        )
    except Exception:
        pass

    return summary


def format_conflict_card_text(comp: ConflictComparison) -> str:
    subj = html.escape(comp.subject_name)
    kind_str = "محاضرة" if comp.content_kind == "lecture" else ("مختبر" if comp.content_kind == "lab" else "ملخص")

    lines = [
        "⚠️ <b>بطاقة اتخاذ القرار في تعارض المحتوى:</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
        f"📚 <b>المادة:</b> {subj}",
        f"📌 <b>النوع والتسلسل:</b> {kind_str} #{comp.item_number}",
        "━━━━━━━━━━━━━━━━━━━━━",
        "<b>1. العنصر القديم الموجود مسبقاً:</b>",
        f"• الرابط: <a href=\"{html.escape(str(comp.existing_url or 'https://t.me'), quote=True)}\">فتح المنشور السابق ↗️</a>",
    ]

    if comp.existing_title:
        lines.append(f"• العنوان: <i>{html.escape(comp.existing_title)}</i>")

    lines.extend([
        "",
        "<b>2. العنصر الجديد الوارد في الأرشيف:</b>",
        f"• الرابط: <a href=\"{html.escape(str(comp.candidate_url or 'https://t.me'), quote=True)}\">فتح الرابط الوارد ↗️</a>",
    ])

    if comp.candidate_title:
        lines.append(f"• العنوان: <i>{html.escape(comp.candidate_title)}</i>")

    lines.extend([
        "━━━━━━━━━━━━━━━━━━━━━",
        "💡 <b>الخيارات المتاحة:</b>",
        "• <b>استبدال:</b> اعتماد الرابط الجديد وتحديث المنشور القديم.",
        f"• <b>حفظ الاثنين:</b> حفظ الجديد برقم مقترح <code>(#{comp.proposed_number})</code>.",
        "• <b>تخطي:</b> الإبقاء على القديم وتجاهل الوارد.",
    ])

    return "\n".join(lines)


def format_bulk_summary_text(summary: BulkResolutionSummary) -> str:
    lines = [
        "🎉 <b>اكتمل تنفيذ العملية الجماعية لفض التعارضات:</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
        f"• الاستراتيجية المطبقة: <b>{html.escape(summary.strategy_applied)}</b>",
        f"• إجمالي التعارضات المعالجة: <b>{summary.total_conflicts}</b>",
        f"• تم حلها بنجاح: <b>{summary.resolved_count}</b>",
        f"• تم تخطيها: <b>{summary.skipped_count}</b>",
        f"• تعذر حلها: <b>{summary.failed_count}</b>",
        f"• المواد المحدثة فهارسها: <b>{summary.affected_subjects_count}</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
    ]

    if summary.errors:
        lines.append("⚠️ <b>الأخطاء التي واجهت العملية:</b>")
        for err in summary.errors[:4]:
            lines.append(f"• {html.escape(err)}")

    return "\n".join(lines)