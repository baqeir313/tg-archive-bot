import asyncio
import html
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Union
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest

from config import config
from database import db
from database.db import get_db
from bot.services import index_manager, main_index_manager, message_manager

try:
    from bot.services.captions import caption_services
except ImportError:
    try:
        from bot.services import caption_services
    except ImportError:
        caption_services = None

try:
    from database.audit_log import log_admin_action
except ImportError:
    async def log_admin_action(*args, **kwargs):
        pass

try:
    from database.pinning import get_pin_status, set_pin_status
except ImportError:
    get_pin_status = None
    set_pin_status = None

try:
    from database.message_registry import update_message_pin_state
except ImportError:
    update_message_pin_state = None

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

logger = logging.getLogger(__name__)


@dataclass
class SubjectEditDetails:
    subject_id: int
    subject_name: str
    department_id: int
    department_name: str
    academic_year: int
    course: int
    custom_symbol: Optional[str]
    has_custom_template: bool
    custom_template_pattern: Optional[str]
    index_message_id: Optional[int]
    index_url: Optional[str]
    is_pinned: bool
    lectures_count: int
    labs_count: int
    summaries_count: int
    guides_count: int
    total_files: int


@dataclass
class SubjectEditResult:
    success: bool
    subject_id: int
    field_modified: str
    new_value: Any = None
    index_url: Optional[str] = None
    propagated_count: int = 0
    error: Optional[str] = None


async def get_subject_edit_details(subject_id: int) -> Optional[SubjectEditDetails]:
    query_subject = """
    SELECT 
        s.*,
        COALESCE(d.name, 'غير محدد') as department_name,
        t.template_pattern as custom_template
    FROM subjects s
    LEFT JOIN departments d ON d.id = s.department_id
    LEFT JOIN subject_custom_templates t ON t.subject_id = s.id
    WHERE s.id = ? LIMIT 1;
    """

    async with get_db(config.database_path) as conn:
        async with conn.execute(query_subject, (subject_id,)) as cur:
            row = await cur.fetchone()
            if not row:
                return None
            s_data = dict(row)

        async with conn.execute(
            """
            SELECT 
                COUNT(*) as total,
                SUM(CASE WHEN content_kind = 'lecture' THEN 1 ELSE 0 END) as lecs,
                SUM(CASE WHEN content_kind = 'lab' THEN 1 ELSE 0 END) as labs,
                SUM(CASE WHEN content_kind = 'summary' THEN 1 ELSE 0 END) as sums,
                SUM(CASE WHEN content_kind = 'guide' THEN 1 ELSE 0 END) as guides
            FROM lectures
            WHERE subject_id = ?;
            """,
            (subject_id,),
        ) as cur:
            stats = await cur.fetchone()

    is_pinned = False
    if get_pin_status:
        try:
            is_pinned = await get_pin_status(entity_type="subject", entity_id=subject_id)
        except Exception:
            is_pinned = False

    msg_id = s_data.get("index_message_id")
    idx_url = None
    if msg_id and msg_id > 0:
        idx_ch = index_manager.get_index_channel()
        idx_user = getattr(config, "index_channel_username", None) or getattr(config, "main_channel_username", None)
        idx_url = build_post_url(idx_ch, idx_user, msg_id)

    return SubjectEditDetails(
        subject_id=subject_id,
        subject_name=s_data["name"],
        department_id=s_data["department_id"],
        department_name=s_data["department_name"],
        academic_year=s_data["academic_year"],
        course=s_data["course"],
        custom_symbol=s_data.get("custom_symbol"),
        has_custom_template=bool(s_data.get("custom_template")),
        custom_template_pattern=s_data.get("custom_template"),
        index_message_id=msg_id,
        index_url=idx_url,
        is_pinned=is_pinned,
        lectures_count=int(stats["lecs"] or 0) if stats else 0,
        labs_count=int(stats["labs"] or 0) if stats else 0,
        summaries_count=int(stats["sums"] or 0) if stats else 0,
        guides_count=int(stats["guides"] or 0) if stats else 0,
        total_files=int(stats["total"] or 0) if stats else 0,
    )


async def execute_rename_subject(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    subject_id: int,
    new_name: str,
    propagate_captions: bool = True,
) -> SubjectEditResult:
    clean_name = new_name.strip()
    if len(clean_name) < 2 or len(clean_name) > 80:
        return SubjectEditResult(
            success=False,
            subject_id=subject_id,
            field_modified="name",
            error="اسم المادة يجب أن يكون بين حرفين و 80 حرفاً.",
        )

    details = await get_subject_edit_details(subject_id)
    if not details:
        return SubjectEditResult(success=False, subject_id=subject_id, field_modified="name", error="المادة غير موجودة.")

    old_name = details.subject_name
    dept_id = details.department_id

    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT id FROM subjects
            WHERE department_id = ? AND academic_year = ? AND course = ? AND name = ? COLLATE NOCASE AND id != ?
            LIMIT 1;
            """,
            (dept_id, details.academic_year, details.course, clean_name, subject_id),
        ) as cur:
            duplicate = await cur.fetchone()

        if duplicate:
            return SubjectEditResult(
                success=False,
                subject_id=subject_id,
                field_modified="name",
                error=f"توجد مادة أخرى بنفس الاسم '{clean_name}' لنفس المرحلة والكورس.",
            )

        try:
            await conn.execute("UPDATE subjects SET name = ? WHERE id = ?;", (clean_name, subject_id))
            await conn.commit()
        except Exception as e:
            logger.error("Failed to update subject name in DB: %s", e)
            return SubjectEditResult(success=False, subject_id=subject_id, field_modified="name", error=str(e))

    index_url = None
    try:
        index_url = await index_manager.update_subject_index(bot, subject_id)
        await index_manager.update_department_combined_index(bot, dept_id)
        await main_index_manager.sync_main_index(bot, force_recreate=False)
    except Exception as e:
        logger.warning("Index sync error after rename: %s", e)

    propagated_count = 0
    if propagate_captions and caption_services:
        try:
            summary = await caption_services.bulk_update_subject_captions(bot=bot, subject_id=subject_id, admin_id=admin_id)
            propagated_count = summary.updated_count
        except Exception as e:
            logger.warning("Background caption propagation warning: %s", e)

    await log_admin_action(
        admin_id=admin_id,
        action_type="تعديل اسم مادة",
        target=f"Subject:{subject_id}",
        details=f"من '{old_name}' إلى '{clean_name}' (تحديث كابشن: {propagated_count})",
        admin_name=admin_name,
    )

    return SubjectEditResult(
        success=True,
        subject_id=subject_id,
        field_modified="name",
        new_value=clean_name,
        index_url=index_url,
        propagated_count=propagated_count,
    )


async def execute_set_subject_symbol(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    subject_id: int,
    symbol: Optional[str],
    propagate_to_lectures: bool = True,
) -> SubjectEditResult:
    clean_sym = symbol.strip() if symbol else None

    async with get_db(config.database_path) as conn:
        try:
            await conn.execute("UPDATE subjects SET custom_symbol = ? WHERE id = ?;", (clean_sym, subject_id))
            if propagate_to_lectures:
                await conn.execute("UPDATE lectures SET custom_symbol = ? WHERE subject_id = ?;", (clean_sym, subject_id))
            await conn.commit()
        except Exception as e:
            logger.error("Failed to set subject symbol: %s", e)
            return SubjectEditResult(success=False, subject_id=subject_id, field_modified="symbol", error=str(e))

    index_url = None
    try:
        index_url = await index_manager.update_subject_index(bot, subject_id)
    except Exception as e:
        logger.warning("Index sync failed after symbol update: %s", e)

    propagated_count = 0
    if propagate_to_lectures and caption_services:
        try:
            summary = await caption_services.bulk_update_subject_captions(bot=bot, subject_id=subject_id, admin_id=admin_id)
            propagated_count = summary.updated_count
        except Exception as e:
            logger.warning("Caption update warning after symbol change: %s", e)

    await log_admin_action(
        admin_id=admin_id,
        action_type="تخصيص رمز مادة",
        target=f"Subject:{subject_id}",
        details=f"رمز: {clean_sym or 'ملغي'} (منشورات محدثة: {propagated_count})",
        admin_name=admin_name,
    )

    return SubjectEditResult(
        success=True,
        subject_id=subject_id,
        field_modified="symbol",
        new_value=clean_sym,
        index_url=index_url,
        propagated_count=propagated_count,
    )


async def execute_set_subject_caption_template(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    subject_id: int,
    template_pattern: str,
    propagate_to_channel: bool = False,
) -> SubjectEditResult:
    clean_pattern = template_pattern.strip()
    if not clean_pattern or "{subject}" not in clean_pattern:
        return SubjectEditResult(
            success=False,
            subject_id=subject_id,
            field_modified="template",
            error="قالب الكابشن غير صالح، يجب أن يحتوي على {subject} على الأقل.",
        )

    if caption_services:
        ok = await caption_services.set_subject_caption_template(subject_id, clean_pattern)
        if not ok:
            return SubjectEditResult(
                success=False,
                subject_id=subject_id,
                field_modified="template",
                error="فشل حفظ قالب الكابشن في قاعدة البيانات.",
            )

    propagated_count = 0
    if propagate_to_channel and caption_services:
        summary = await caption_services.bulk_update_subject_captions(bot=bot, subject_id=subject_id, admin_id=admin_id)
        propagated_count = summary.updated_count

    await log_admin_action(
        admin_id=admin_id,
        action_type="تخصيص قالب كابشن للمادة",
        target=f"Subject:{subject_id}",
        details=f"تحديث كابشن القناة: {propagated_count}",
        admin_name=admin_name,
    )

    return SubjectEditResult(
        success=True,
        subject_id=subject_id,
        field_modified="template",
        new_value=clean_pattern,
        propagated_count=propagated_count,
    )


async def execute_reset_subject_caption_template(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    subject_id: int,
    propagate_to_channel: bool = False,
) -> SubjectEditResult:
    if caption_services:
        await caption_services.reset_subject_caption_template(subject_id)

    propagated_count = 0
    if propagate_to_channel and caption_services:
        summary = await caption_services.bulk_update_subject_captions(bot=bot, subject_id=subject_id, admin_id=admin_id)
        propagated_count = summary.updated_count

    await log_admin_action(
        admin_id=admin_id,
        action_type="استعادة قالب كابشن المادة الافتراضي",
        target=f"Subject:{subject_id}",
        details=f"تحديث كابشن القناة: {propagated_count}",
        admin_name=admin_name,
    )

    return SubjectEditResult(
        success=True,
        subject_id=subject_id,
        field_modified="template_reset",
        propagated_count=propagated_count,
    )


async def execute_toggle_subject_pin(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    subject_id: int,
    silent: bool = True,
) -> SubjectEditResult:
    details = await get_subject_edit_details(subject_id)
    if not details or not details.index_message_id:
        return SubjectEditResult(
            success=False,
            subject_id=subject_id,
            field_modified="pin",
            error="لا توجد رسالة فهرس منشورة لهذه المادة للتثبيت.",
        )

    target_channel = index_manager.get_index_channel()
    msg_id = details.index_message_id
    new_state = not details.is_pinned

    try:
        if new_state:
            await message_manager.pin_message(bot=bot, chat_id=target_channel, message_id=msg_id, silent=silent)
        else:
            await message_manager.unpin_message(bot=bot, chat_id=target_channel, message_id=msg_id)

        if set_pin_status:
            await set_pin_status(entity_type="subject", entity_id=subject_id, is_pinned=new_state)

        if update_message_pin_state:
            await update_message_pin_state(channel_id=target_channel, message_id=msg_id, is_pinned=new_state)

        await log_admin_action(
            admin_id=admin_id,
            action_type="تثبيت فهرس مادة" if new_state else "إلغاء تثبيت فهرس مادة",
            target=f"Subject:{subject_id}",
            details=f"حالة: {new_state}, رسالة: {msg_id}",
            admin_name=admin_name,
        )

        return SubjectEditResult(
            success=True,
            subject_id=subject_id,
            field_modified="pin",
            new_value=new_state,
        )

    except TelegramBadRequest as e:
        logger.error("Telegram pin toggle failed: %s", e)
        return SubjectEditResult(
            success=False,
            subject_id=subject_id,
            field_modified="pin",
            error="تعذر تعديل التثبيت في القناة، تأكد من صلاحيات البوت.",
        )


async def execute_force_resync_index(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    subject_id: int,
    recreate: bool = False,
) -> SubjectEditResult:
    try:
        new_url = await index_manager.update_subject_index(bot=bot, subject_id=subject_id, force_recreate=recreate)
        details = await get_subject_edit_details(subject_id)
        if details and details.department_id:
            await index_manager.update_department_combined_index(bot, details.department_id)

        await log_admin_action(
            admin_id=admin_id,
            action_type="مزامنة قسرية لفهرس مادة",
            target=f"Subject:{subject_id}",
            details=f"إعادة إنشاء: {recreate}, رابط: {new_url}",
            admin_name=admin_name,
        )

        return SubjectEditResult(
            success=True,
            subject_id=subject_id,
            field_modified="resync",
            index_url=new_url,
        )
    except Exception as e:
        logger.error("Failed to force resync subject index: %s", e)
        return SubjectEditResult(
            success=False,
            subject_id=subject_id,
            field_modified="resync",
            error=str(e),
        )


def format_subject_edit_card_text(d: SubjectEditDetails) -> str:
    pin_badge = "مثبت في القناة 📌" if d.is_pinned else "غير مثبت ⚪"
    tmpl_badge = "قالب مخصص للمادة 🎨" if d.has_custom_template else "القالب الافتراضي الموحد ⚙️"
    sym_badge = f"<code>{html.escape(d.custom_symbol)}</code>" if d.custom_symbol else "الافتراضي ▫️"

    lines = [
        f"⚙️ <b>لوحة التحكم الشاملة بمادة: {html.escape(d.subject_name)}</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
        f"🏢 القسم: <b>{html.escape(d.department_name)}</b>",
        f"🎓 المرحلة والكورس: <b>المرحلة {d.academic_year} — الفصل {d.course}</b>",
        f"📌 حالة التثبيت: <b>{pin_badge}</b>",
        f"🔘 الرمز التعبيري: <b>{sym_badge}</b>",
        f"📝 قالب الكابشن: <b>{tmpl_badge}</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
        "📊 <b>إحصائيات الملفات المنشورة:</b>",
        f"• المحاضرات النظرية: <b>{d.lectures_count}</b>",
        f"• المختبرات العملية: <b>{d.labs_count}</b>",
        f"• الملخصات الدراسية: <b>{d.summaries_count}</b>",
        f"• الأدلة والكتب: <b>{d.guides_count}</b>",
        f"• إجمالي المحتوى: <b>{d.total_files} ملف</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
    ]

    if d.index_url:
        lines.append(f"🔗 <b>رابط الفهرست المباشر:</b> <a href=\"{d.index_url}\">فتح المنشور في القناة ↗️</a>")
    else:
        lines.append("⚠️ <i>لم يتم إنشاء رسالة الفهرست لهذه المادة بعد.</i>")

    return "\n".join(lines)