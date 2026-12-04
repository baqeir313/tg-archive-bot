import asyncio
import html
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Coroutine, Dict, List, Optional, Tuple, Union
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter

from config import config
from database import db
from database.db import get_db
from database.templates import get_resolved_template
from bot.services import index_manager, index_renderer, message_manager

try:
    from database.audit_log import log_admin_action
except ImportError:
    async def log_admin_action(*args, **kwargs):
        pass

logger = logging.getLogger(__name__)


@dataclass
class CaptionUpdateSummary:
    total_found: int = 0
    updated_count: int = 0
    failed_count: int = 0
    unchanged_count: int = 0
    elapsed_seconds: float = 0.0
    errors: List[str] = field(default_factory=list)


async def ensure_caption_tables() -> None:
    async with get_db(config.database_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS subject_custom_templates (
                subject_id INTEGER PRIMARY KEY,
                template_pattern TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        await conn.commit()


async def get_subject_caption_template(subject_id: int) -> Optional[str]:
    await ensure_caption_tables()
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            "SELECT template_pattern FROM subject_custom_templates WHERE subject_id = ? LIMIT 1;",
            (subject_id,),
        ) as cur:
            row = await cur.fetchone()
            if row and row["template_pattern"]:
                return str(row["template_pattern"])
    return None


async def set_subject_caption_template(subject_id: int, template_pattern: str) -> bool:
    await ensure_caption_tables()
    clean_pattern = template_pattern.strip()
    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO subject_custom_templates (subject_id, template_pattern, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(subject_id) DO UPDATE SET
                    template_pattern = excluded.template_pattern,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (subject_id, clean_pattern),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to set subject caption template: %s", e)
            return False


async def reset_subject_caption_template(subject_id: int) -> bool:
    await ensure_caption_tables()
    async with get_db(config.database_path) as conn:
        try:
            await conn.execute("DELETE FROM subject_custom_templates WHERE subject_id = ?;", (subject_id,))
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to reset subject caption template: %s", e)
            return False


async def build_lecture_caption(
    bot: Bot,
    lecture_data: Dict[str, Any],
    custom_template_override: Optional[Dict[str, Any]] = None,
) -> str:
    subject_id = lecture_data.get("subject_id", 0)
    dept_id = lecture_data.get("department_id", 0)

    dept_url = await index_manager.get_department_index_url(bot, dept_id) if dept_id else None

    tmpl = custom_template_override
    if tmpl is None:
        tmpl = await get_resolved_template(
            config.database_path,
            subject_id=subject_id,
            department_id=dept_id,
        )

    return index_renderer.render_lecture_caption(
        subject_name=lecture_data.get("subject_name", ""),
        content_kind=lecture_data.get("content_kind", "lecture"),
        item_number=lecture_data.get("item_number", 1),
        dept_name=lecture_data.get("department_name", ""),
        dept_index_url=dept_url,
        template=tmpl,
        item_title=lecture_data.get("title"),
        custom_symbol=lecture_data.get("custom_symbol"),
        symbol_scope=lecture_data.get("symbol_scope", "both"),
    )


async def update_lecture_caption_in_channel(bot: Bot, lecture_id: int) -> bool:
    query = """
    SELECT l.*, s.name as subject_name, d.name as department_name, s.department_id
    FROM lectures l
    JOIN subjects s ON s.id = l.subject_id
    JOIN departments d ON d.id = s.department_id
    WHERE l.id = ? LIMIT 1;
    """
    async with get_db(config.database_path) as conn:
        async with conn.execute(query, (lecture_id,)) as cur:
            row = await cur.fetchone()
            if not row:
                return False
            lec = dict(row)

    channel_id = lec.get("channel_id") or index_manager.get_main_channel()
    msg_id = lec.get("message_id")

    if not channel_id or not msg_id or msg_id <= 0:
        return False

    new_caption = await build_lecture_caption(bot=bot, lecture_data=lec)

    return await message_manager.edit_caption(
        bot=bot,
        chat_id=channel_id,
        message_id=msg_id,
        caption=new_caption,
        parse_mode="HTML",
    )


async def bulk_update_subject_captions(
    bot: Bot,
    subject_id: int,
    admin_id: Optional[int] = None,
    progress_callback: Optional[Callable[[int, int, str], Coroutine[Any, Any, None]]] = None,
) -> CaptionUpdateSummary:
    start_time = time.monotonic()
    summary = CaptionUpdateSummary()

    query = """
    SELECT l.*, s.name as subject_name, d.name as department_name, s.department_id
    FROM lectures l
    JOIN subjects s ON s.id = l.subject_id
    JOIN departments d ON d.id = s.department_id
    WHERE l.subject_id = ? AND l.message_id > 0
    ORDER BY l.item_number ASC;
    """

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, (subject_id,)) as cur:
            rows = await cur.fetchall()
            lectures = [dict(r) for r in rows]

    summary.total_found = len(lectures)
    if not lectures:
        summary.elapsed_seconds = round(time.monotonic() - start_time, 2)
        return summary

    dept_id = lectures[0]["department_id"]
    dept_url = await index_manager.get_department_index_url(bot, dept_id) if dept_id else None
    resolved_tmpl = await get_resolved_template(config.database_path, subject_id=subject_id, department_id=dept_id)

    main_ch = index_manager.get_main_channel()

    for idx, lec in enumerate(lectures, 1):
        ch_id = lec.get("channel_id") or main_ch
        msg_id = lec.get("message_id")

        if not ch_id or not msg_id:
            summary.failed_count += 1
            continue

        new_caption = index_renderer.render_lecture_caption(
            subject_name=lec.get("subject_name", ""),
            content_kind=lec.get("content_kind", "lecture"),
            item_number=lec.get("item_number", 1),
            dept_name=lec.get("department_name", ""),
            dept_index_url=dept_url,
            template=resolved_tmpl,
            item_title=lec.get("title"),
            custom_symbol=lec.get("custom_symbol"),
            symbol_scope=lec.get("symbol_scope", "both"),
        )

        success = await message_manager.edit_caption(
            bot=bot,
            chat_id=ch_id,
            message_id=msg_id,
            caption=new_caption,
            parse_mode="HTML",
        )

        if success:
            summary.updated_count += 1
        else:
            summary.failed_count += 1
            summary.errors.append(f"فشل تعديل المنشور #{msg_id} لمادة {lec.get('subject_name')}")

        if progress_callback and idx % 3 == 0:
            try:
                await progress_callback(idx, summary.total_found, f"{lec.get('content_kind')} #{lec.get('item_number')}")
            except Exception:
                pass

        await asyncio.sleep(0.3)

    summary.elapsed_seconds = round(time.monotonic() - start_time, 2)

    if admin_id:
        await log_admin_action(
            admin_id=admin_id,
            action_type="تحديث كابشن جماعي للمادة",
            target=f"Subject:{subject_id}",
            details=f"تم تحديث {summary.updated_count} كابشن من أصل {summary.total_found}",
        )

    return summary


async def bulk_update_department_captions(
    bot: Bot,
    department_id: int,
    admin_id: Optional[int] = None,
    progress_callback: Optional[Callable[[int, int, str], Coroutine[Any, Any, None]]] = None,
) -> CaptionUpdateSummary:
    start_time = time.monotonic()
    total_summary = CaptionUpdateSummary()

    async with get_db(config.database_path) as conn:
        async with conn.execute(
            "SELECT id, name FROM subjects WHERE department_id = ?;",
            (department_id,),
        ) as cur:
            subjects = await cur.fetchall()

    if not subjects:
        total_summary.elapsed_seconds = round(time.monotonic() - start_time, 2)
        return total_summary

    for sub in subjects:
        sub_id = int(sub["id"])
        sub_summary = await bulk_update_subject_captions(
            bot=bot,
            subject_id=sub_id,
            admin_id=None,
            progress_callback=progress_callback,
        )
        total_summary.total_found += sub_summary.total_found
        total_summary.updated_count += sub_summary.updated_count
        total_summary.failed_count += sub_summary.failed_count
        total_summary.errors.extend(sub_summary.errors)

    total_summary.elapsed_seconds = round(time.monotonic() - start_time, 2)

    if admin_id:
        await log_admin_action(
            admin_id=admin_id,
            action_type="تحديث كابشن جماعي للقسم",
            target=f"Dept:{department_id}",
            details=f"تم تحديث {total_summary.updated_count} كابشن في {len(subjects)} مواد",
        )

    return total_summary


async def preview_caption_diff(
    subject_id: int,
    new_template_pattern: Optional[str] = None,
    new_subject_name: Optional[str] = None,
    new_symbol: Optional[str] = None,
) -> Dict[str, str]:
    query = """
    SELECT l.*, s.name as subject_name, d.name as department_name, s.department_id
    FROM lectures l
    JOIN subjects s ON s.id = l.subject_id
    JOIN departments d ON d.id = s.department_id
    WHERE l.subject_id = ?
    ORDER BY l.item_number ASC LIMIT 1;
    """

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, (subject_id,)) as cur:
            row = await cur.fetchone()
            sample = dict(row) if row else None

    if not sample:
        sample = {
            "subject_id": subject_id,
            "subject_name": new_subject_name or "المادة الدراسية",
            "department_name": "القسم الأكاديمي",
            "department_id": 0,
            "content_kind": "lecture",
            "item_number": 1,
            "title": "مقدمة عامة وتعاريف",
            "custom_symbol": new_symbol or "▫️",
            "symbol_scope": "both",
        }

    dept_id = sample.get("department_id", 0)
    current_tmpl = await get_resolved_template(config.database_path, subject_id=subject_id, department_id=dept_id)

    old_caption = index_renderer.render_lecture_caption(
        subject_name=sample.get("subject_name", ""),
        content_kind=sample.get("content_kind", "lecture"),
        item_number=sample.get("item_number", 1),
        dept_name=sample.get("department_name", ""),
        dept_index_url="https://t.me",
        template=current_tmpl,
        item_title=sample.get("title"),
        custom_symbol=sample.get("custom_symbol"),
        symbol_scope=sample.get("symbol_scope", "both"),
    )

    future_tmpl = dict(current_tmpl) if current_tmpl else {}
    if new_template_pattern:
        future_tmpl["pattern"] = new_template_pattern
    if new_symbol:
        future_tmpl["symbol"] = new_symbol

    future_subject = new_subject_name if new_subject_name else sample.get("subject_name", "")
    future_symbol = new_symbol if new_symbol else sample.get("custom_symbol")

    new_caption = index_renderer.render_lecture_caption(
        subject_name=future_subject,
        content_kind=sample.get("content_kind", "lecture"),
        item_number=sample.get("item_number", 1),
        dept_name=sample.get("department_name", ""),
        dept_index_url="https://t.me",
        template=future_tmpl,
        item_title=sample.get("title"),
        custom_symbol=future_symbol,
        symbol_scope=sample.get("symbol_scope", "both"),
    )

    return {
        "old_caption": old_caption,
        "new_caption": new_caption,
    }


def format_caption_update_summary_text(summary: CaptionUpdateSummary) -> str:
    lines = [
        "📝 <b>تقرير تحديث كابشن المنشورات بالقناة:</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
        f"• إجمالي المنشورات المستهدفة: <b>{summary.total_found}</b>",
        f"• تم تعديلها بنجاح: <b>{summary.updated_count}</b>",
        f"• منشورات تعذر تعديلها: <b>{summary.failed_count}</b>",
        f"• الوقت المستغرق: <b>{summary.elapsed_seconds} ثانية</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
    ]

    if summary.updated_count > 0:
        lines.append("<i>✅ تم تعميم قالب ونصوص الكابشن الجديدة على كافة رسائل القناة بأمان.</i>")
    else:
        lines.append("<i>ℹ️ لم يتم تعديل أي منشور؛ تأكد من وجود محاضرات منشورة سابقاً لهذه المادة.</i>")

    if summary.errors:
        lines.append("\n⚠️ <b>الأخطاء التي تم رصدها:</b>")
        for err in summary.errors[:3]:
            lines.append(f"• {html.escape(err)}")

    return "\n".join(lines)