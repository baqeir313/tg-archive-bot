import asyncio
import html
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Coroutine, Dict, List, Optional, Set, Tuple, Union
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter

from config import config
from database.db import get_db
from bot.services import index_manager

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
    from bot.services.index_renderer import render_lecture_caption
except ImportError:
    try:
        from bot.services.captions.caption_renderer import render_simple_caption as render_lecture_caption
    except ImportError:
        render_lecture_caption = None

try:
    from database.message_registry import mark_message_deleted
except ImportError:
    mark_message_deleted = None

try:
    from database.audit_log import log_admin_action
except ImportError:
    async def log_admin_action(*args, **kwargs):
        pass

logger = logging.getLogger(__name__)


@dataclass
class PublishedSyncReport:
    total_checked: int = 0
    live_count: int = 0
    dead_count: int = 0
    repaired_urls_count: int = 0
    updated_captions_count: int = 0
    elapsed_seconds: float = 0.0
    dead_items: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


async def verify_message_alive_in_channel(
    bot: Bot,
    channel_id: Union[str, int],
    message_id: int,
) -> bool:
    retries = 0
    while retries < 3:
        try:
            await bot.edit_message_reply_markup(
                chat_id=channel_id,
                message_id=message_id,
                reply_markup=None,
            )
            return True
        except TelegramRetryAfter as e:
            retries += 1
            await asyncio.sleep(e.retry_after + 0.5)
        except TelegramBadRequest as e:
            err = str(e).lower()
            if "message is not modified" in err:
                return True
            if any(t in err for t in [
                "message to edit not found",
                "message not found",
                "message can't be edited",
                "message_id_invalid",
                "chat not found",
            ]):
                return False
            return True
        except Exception:
            return False
    return False


async def _safe_edit_caption(
    bot: Bot,
    chat_id: Union[str, int],
    message_id: int,
    new_caption: str,
) -> bool:
    for attempt in range(3):
        try:
            await bot.edit_message_caption(
                chat_id=chat_id,
                message_id=message_id,
                caption=new_caption,
                parse_mode="HTML",
            )
            return True
        except TelegramRetryAfter as e:
            wait_sec = int(e.retry_after) + 1
            logger.warning("Flood limit reached while updating caption, waiting %s seconds", wait_sec)
            await asyncio.sleep(wait_sec)
        except TelegramBadRequest as e:
            err = str(e).lower()
            if "message is not modified" in err:
                return True
            if any(t in err for t in ["message to edit not found", "message not found", "message can't be edited"]):
                return False
            return False
        except Exception as e:
            logger.error("Failed to edit caption for message %s: %s", message_id, e)
            return False
    return False


def build_canonical_post_url(
    channel_id: Union[str, int],
    message_id: int,
) -> str:
    main_user = getattr(config, "main_channel_username", None)
    return build_post_url(channel_id, main_user, message_id)


async def sync_subject_published_messages(
    bot: Bot,
    subject_id: int,
    mark_dead_as_deleted: bool = False,
    update_captions: bool = True,
) -> PublishedSyncReport:
    start_time = time.monotonic()
    report = PublishedSyncReport()

    query = """
    SELECT l.*, s.name as subject_name, d.name as department_name, d.id as department_id
    FROM lectures l
    JOIN subjects s ON s.id = l.subject_id
    LEFT JOIN departments d ON d.id = s.department_id
    WHERE l.subject_id = ?
    ORDER BY l.item_number ASC;
    """

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, (subject_id,)) as cur:
            rows = await cur.fetchall()
            lectures = [dict(r) for r in rows]

    report.total_checked = len(lectures)
    main_ch = index_manager.get_main_channel()

    for lec in lectures:
        lec_id = lec["id"]
        ch_id = lec.get("channel_id") or main_ch
        msg_id = lec.get("message_id") or 0

        if not ch_id or msg_id <= 0:
            report.dead_count += 1
            report.dead_items.append({
                "id": lec_id,
                "subject": lec["subject_name"],
                "kind": lec["content_kind"],
                "number": lec["item_number"],
                "reason": "بدون معرف رسالة مسجل",
            })
            continue

        is_alive = await verify_message_alive_in_channel(bot=bot, channel_id=ch_id, message_id=msg_id)

        if is_alive:
            report.live_count += 1
            canonical_url = build_canonical_post_url(ch_id, msg_id)
            if lec.get("post_url") != canonical_url:
                async with get_db(config.database_path) as conn:
                    await conn.execute(
                        "UPDATE lectures SET post_url = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?;",
                        (canonical_url, lec_id),
                    )
                    await conn.commit()
                report.repaired_urls_count += 1

            if update_captions and render_lecture_caption:
                new_caption = render_lecture_caption(
                    subject_name=lec.get("subject_name", ""),
                    content_kind=lec.get("content_kind", "lecture"),
                    item_number=lec.get("item_number", 1),
                    dept_name=lec.get("department_name") or "",
                    dept_index_url=None,
                    item_title=None,
                    custom_symbol=lec.get("custom_symbol"),
                    symbol_scope=lec.get("symbol_scope", "both"),
                    include_title=False,
                )
                edited = await _safe_edit_caption(
                    bot=bot,
                    chat_id=ch_id,
                    message_id=msg_id,
                    new_caption=new_caption,
                )
                if edited:
                    report.updated_captions_count += 1
        else:
            report.dead_count += 1
            report.dead_items.append({
                "id": lec_id,
                "subject": lec["subject_name"],
                "kind": lec["content_kind"],
                "number": lec["item_number"],
                "message_id": msg_id,
                "channel_id": ch_id,
                "reason": "الرسالة محذوفة من القناة",
            })

            if mark_dead_as_deleted:
                async with get_db(config.database_path) as conn:
                    await conn.execute("DELETE FROM lectures WHERE id = ?;", (lec_id,))
                    await conn.commit()
                if mark_message_deleted and ch_id and msg_id:
                    await mark_message_deleted(channel_id=ch_id, message_id=msg_id)

        await asyncio.sleep(0.35)

    report.elapsed_seconds = round(time.monotonic() - start_time, 2)
    return report


async def sync_department_published_messages(
    bot: Bot,
    department_id: int,
    mark_dead_as_deleted: bool = False,
    update_captions: bool = True,
    progress_callback: Optional[Callable[[int, int, str], Coroutine[Any, Any, None]]] = None,
) -> PublishedSyncReport:
    start_time = time.monotonic()
    total_report = PublishedSyncReport()

    async with get_db(config.database_path) as conn:
        async with conn.execute(
            "SELECT id, name FROM subjects WHERE department_id = ?;",
            (department_id,),
        ) as cur:
            subjects = await cur.fetchall()

    total_subs = len(subjects)
    for idx, s in enumerate(subjects, 1):
        sub_id = int(s["id"])
        sub_rep = await sync_subject_published_messages(
            bot=bot,
            subject_id=sub_id,
            mark_dead_as_deleted=mark_dead_as_deleted,
            update_captions=update_captions,
        )

        total_report.total_checked += sub_rep.total_checked
        total_report.live_count += sub_rep.live_count
        total_report.dead_count += sub_rep.dead_count
        total_report.repaired_urls_count += sub_rep.repaired_urls_count
        total_report.updated_captions_count += sub_rep.updated_captions_count
        total_report.dead_items.extend(sub_rep.dead_items)
        total_report.errors.extend(sub_rep.errors)

        if progress_callback:
            try:
                await progress_callback(idx, total_subs, s["name"])
            except Exception:
                pass

    total_report.elapsed_seconds = round(time.monotonic() - start_time, 2)
    return total_report


async def sync_all_channel_published_messages(
    bot: Bot,
    admin_id: Optional[int] = None,
    mark_dead_as_deleted: bool = False,
    update_captions: bool = True,
    progress_callback: Optional[Callable[[int, int, str], Coroutine[Any, Any, None]]] = None,
) -> PublishedSyncReport:
    start_time = time.monotonic()
    report = PublishedSyncReport()

    query = """
    SELECT l.*, s.name as subject_name, d.name as department_name, d.id as department_id
    FROM lectures l
    LEFT JOIN subjects s ON s.id = l.subject_id
    LEFT JOIN departments d ON d.id = s.department_id
    ORDER BY l.id ASC;
    """

    async with get_db(config.database_path) as conn:
        async with conn.execute(query) as cur:
            rows = await cur.fetchall()
            lectures = [dict(r) for r in rows]

    report.total_checked = len(lectures)
    main_ch = index_manager.get_main_channel()

    for idx, lec in enumerate(lectures, 1):
        lec_id = lec["id"]
        ch_id = lec.get("channel_id") or main_ch
        msg_id = lec.get("message_id") or 0
        subj_name = lec.get("subject_name") or "مادة غير محددة"

        if not ch_id or msg_id <= 0:
            report.dead_count += 1
            report.dead_items.append({
                "id": lec_id,
                "subject": subj_name,
                "kind": lec.get("content_kind", "ملف"),
                "number": lec.get("item_number", 0),
                "reason": "بدون معرف رسالة بالقناة",
            })
            continue

        is_alive = await verify_message_alive_in_channel(bot=bot, channel_id=ch_id, message_id=msg_id)

        if is_alive:
            report.live_count += 1
            canonical_url = build_canonical_post_url(ch_id, msg_id)
            if lec.get("post_url") != canonical_url:
                async with get_db(config.database_path) as conn:
                    await conn.execute(
                        "UPDATE lectures SET post_url = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?;",
                        (canonical_url, lec_id),
                    )
                    await conn.commit()
                report.repaired_urls_count += 1

            if update_captions and render_lecture_caption:
                new_caption = render_lecture_caption(
                    subject_name=subj_name,
                    content_kind=lec.get("content_kind", "lecture"),
                    item_number=lec.get("item_number", 1),
                    dept_name=lec.get("department_name") or "",
                    dept_index_url=None,
                    item_title=None,
                    custom_symbol=lec.get("custom_symbol"),
                    symbol_scope=lec.get("symbol_scope", "both"),
                    include_title=False,
                )
                edited = await _safe_edit_caption(
                    bot=bot,
                    chat_id=ch_id,
                    message_id=msg_id,
                    new_caption=new_caption,
                )
                if edited:
                    report.updated_captions_count += 1
        else:
            report.dead_count += 1
            report.dead_items.append({
                "id": lec_id,
                "subject": subj_name,
                "kind": lec.get("content_kind", "ملف"),
                "number": lec.get("item_number", 0),
                "message_id": msg_id,
                "channel_id": ch_id,
                "reason": "الرسالة محذوفة يدوياً من القناة",
            })

            if mark_dead_as_deleted:
                async with get_db(config.database_path) as conn:
                    await conn.execute("DELETE FROM lectures WHERE id = ?;", (lec_id,))
                    await conn.commit()
                if mark_message_deleted and ch_id and msg_id:
                    await mark_message_deleted(channel_id=ch_id, message_id=msg_id)

        if progress_callback and idx % 4 == 0:
            try:
                await progress_callback(idx, report.total_checked, subj_name)
            except Exception:
                pass

        await asyncio.sleep(0.35)

    report.elapsed_seconds = round(time.monotonic() - start_time, 2)

    if admin_id:
        await log_admin_action(
            admin_id=admin_id,
            action_type="مزامنة وتدقيق منشورات القناة",
            target="Channel Lectures",
            details=f"فحص: {report.total_checked}, سليم: {report.live_count}, مفقود: {report.dead_count}, نصوص محدثة: {report.updated_captions_count}, روابط مصلحة: {report.repaired_urls_count}",
        )

    return report


sync_all_published_messages = sync_all_channel_published_messages


async def clean_orphaned_lectures(
    bot: Bot,
    admin_id: Optional[int] = None,
) -> int:
    report = await sync_all_channel_published_messages(
        bot=bot,
        admin_id=admin_id,
        mark_dead_as_deleted=True,
        update_captions=False,
    )
    return report.dead_count


def format_published_sync_report_text(report: PublishedSyncReport) -> str:
    status_icon = "🟢" if report.dead_count == 0 else "⚠️"

    lines = [
        f"{status_icon} <b>تقرير فحص وتدقيق منشورات المحاضرات بالقناة:</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
        f"• إجمالي المنشورات المفحوصة: <b>{report.total_checked}</b>",
        f"• منشورات حية وسليمة: <b>{report.live_count}</b>",
        f"• نصوص منشورات تم تحديثها: <b>{report.updated_captions_count}</b>",
        f"• منشورات مفقودة أو محذوفة: <b>{report.dead_count}</b>",
        f"• روابط منشورات تم ترميمها: <b>{report.repaired_urls_count}</b>",
        f"• الوقت المستغرق: <b>{report.elapsed_seconds} ثانية</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
    ]

    if report.dead_items:
        lines.append("⚠️ <b>عينة من الملفات المحذوفة من القناة:</b>")
        for item in report.dead_items[:4]:
            lines.append(f"  └── {html.escape(item['subject'])}: {item['kind']} #{item['number']} (ID: {item['id']})")
        if len(report.dead_items) > 4:
            lines.append(f"  └── ... و {len(report.dead_items) - 4} ملفات مفقودة أخرى")
        lines.append("━━━━━━━━━━━━━━━━━━━━━")
        lines.append("<i>يمكنك استخدام خيار (تنظيف وحذف السجلات الميتة) لمزامنة الفهارس مع الحالة الحقيقية للقناة.</i>")
    else:
        lines.append("<i>كافة المحاضرات المسجلة في النظام متوفرة بروابطها ونصوصها المحدثة داخل القناة الرسمية.</i>")

    return "\n".join(lines)