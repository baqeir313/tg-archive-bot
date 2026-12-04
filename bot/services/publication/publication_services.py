import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple, Union
from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, Message

from config import config
from database import db
from database.db import get_db
from database.templates import get_resolved_template
from bot.services import index_manager, index_renderer, message_manager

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
    from database.message_registry import register_message
except ImportError:
    register_message = None

try:
    from database.audit_log import log_admin_action
except ImportError:
    async def log_admin_action(*args, **kwargs):
        pass

logger = logging.getLogger(__name__)


@dataclass
class PublishResult:
    success: bool
    lecture_id: Optional[int] = None
    message_id: Optional[int] = None
    post_url: Optional[str] = None
    subject_index_url: Optional[str] = None
    is_duplicate: bool = False
    duplicate_info: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None


async def ensure_publication_tables() -> None:
    async with get_db(config.database_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lectures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject_id INTEGER NOT NULL,
                content_kind TEXT NOT NULL,
                item_number INTEGER NOT NULL,
                post_url TEXT DEFAULT '',
                title TEXT DEFAULT '',
                content_type TEXT DEFAULT 'document',
                file_id TEXT DEFAULT '',
                file_unique_id TEXT DEFAULT '',
                channel_id TEXT DEFAULT '',
                message_id INTEGER DEFAULT 0,
                custom_symbol TEXT DEFAULT NULL,
                symbol_scope TEXT DEFAULT 'both',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS publications_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lecture_id INTEGER NOT NULL,
                action_type TEXT NOT NULL,
                old_file_id TEXT DEFAULT '',
                new_file_id TEXT DEFAULT '',
                admin_id INTEGER NOT NULL,
                post_url TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_lectures_subject ON lectures(subject_id, content_kind);")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_lectures_unique ON lectures(file_unique_id);")
        await conn.commit()


async def suggest_next_number(subject_id: int, content_kind: str) -> int:
    await ensure_publication_tables()
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT MAX(item_number) as max_num FROM lectures
            WHERE subject_id = ? AND content_kind = ?;
            """,
            (subject_id, content_kind),
        ) as cur:
            row = await cur.fetchone()
            if row and row["max_num"] is not None:
                return int(row["max_num"]) + 1
    return 1


async def check_file_duplicate(file_unique_id: str) -> Optional[Dict[str, Any]]:
    if not file_unique_id:
        return None

    await ensure_publication_tables()
    query = """
    SELECT l.*, s.name as subject_name, d.name as department_name
    FROM lectures l
    LEFT JOIN subjects s ON s.id = l.subject_id
    LEFT JOIN departments d ON d.id = s.department_id
    WHERE l.file_unique_id = ?
    LIMIT 1;
    """
    async with get_db(config.database_path) as conn:
        async with conn.execute(query, (file_unique_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def check_number_collision(
    subject_id: int,
    content_kind: str,
    item_number: int,
) -> Optional[Dict[str, Any]]:
    await ensure_publication_tables()
    query = """
    SELECT * FROM lectures
    WHERE subject_id = ? AND content_kind = ? AND item_number = ?
    LIMIT 1;
    """
    async with get_db(config.database_path) as conn:
        async with conn.execute(query, (subject_id, content_kind, item_number)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def publish_lecture_file(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    subject_id: int,
    content_kind: str,
    file_id: str,
    file_unique_id: str,
    content_type: str = "document",
    item_number: Optional[int] = None,
    item_title: Optional[str] = None,
    custom_symbol: Optional[str] = None,
    symbol_scope: str = "both",
    silent: bool = True,
    pin: bool = False,
    override_channel_id: Optional[Union[str, int]] = None,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    force_number: bool = False,
) -> PublishResult:
    await ensure_publication_tables()

    subject = await db.get_subject_by_id(config.database_path, subject_id)
    if not subject:
        return PublishResult(success=False, error_message="المادة الأكاديمية المحددة غير موجودة.")

    dept_id = subject.get("department_id")
    dept = await db.get_department_by_id(config.database_path, dept_id) if dept_id else None
    dept_name = dept.get("name", "") if dept else ""

    existing_file = await check_file_duplicate(file_unique_id)
    if existing_file:
        return PublishResult(
            success=False,
            is_duplicate=True,
            duplicate_info=existing_file,
            error_message="هذا الملف منشور مسبقاً في القناة لنفس المادة أو مادة أخرى.",
        )

    allocated_number = item_number if (item_number and item_number > 0) else await suggest_next_number(subject_id, content_kind)

    if not force_number:
        collision = await check_number_collision(subject_id, content_kind, allocated_number)
        if collision:
            return PublishResult(
                success=False,
                is_duplicate=True,
                duplicate_info=collision,
                error_message=f"يوجد عنصر منشور مسبقاً بنفس الرقم (#{allocated_number}) لهذا التصنيف.",
            )

    target_channel = override_channel_id or index_manager.get_main_channel()
    if not target_channel:
        return PublishResult(success=False, error_message="القناة المستهدفة للنشر غير محددة أو غير مهيأة.")

    dept_combined_url = await index_manager.get_department_index_url(bot, dept_id) if dept_id else None

    tmpl = await get_resolved_template(
        config.database_path,
        subject_id=subject_id,
        department_id=dept_id,
    )

    caption = index_renderer.render_lecture_caption(
        subject_name=subject.get("name", ""),
        content_kind=content_kind,
        item_number=allocated_number,
        dept_name=dept_name,
        dept_index_url=dept_combined_url,
        template=tmpl,
        item_title=item_title,
        custom_symbol=custom_symbol or subject.get("custom_symbol"),
        symbol_scope=symbol_scope,
    )

    sent_msg = await message_manager.send_file(
        bot=bot,
        chat_id=target_channel,
        file_id=file_id,
        content_type=content_type,
        caption=caption,
        parse_mode="HTML",
        reply_markup=reply_markup,
        silent=silent,
    )

    if not sent_msg:
        return PublishResult(success=False, error_message="تعذر إرسال الملف إلى القناة. تحقق من صلاحيات المشرف.")

    msg_id = sent_msg.message_id
    main_user = getattr(config, "main_channel_username", None)
    post_url = build_post_url(target_channel, main_user, msg_id)

    if pin:
        await message_manager.pin_message(bot=bot, chat_id=target_channel, message_id=msg_id, silent=silent)

    new_lec_id = None
    async with get_db(config.database_path) as conn:
        cur = await conn.execute(
            """
            INSERT INTO lectures (
                subject_id, content_kind, item_number, post_url,
                title, content_type, file_id, file_unique_id,
                channel_id, message_id, custom_symbol, symbol_scope
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                subject_id,
                content_kind,
                allocated_number,
                post_url,
                item_title or "",
                content_type,
                file_id,
                file_unique_id,
                str(target_channel),
                msg_id,
                custom_symbol,
                symbol_scope,
            ),
        )
        new_lec_id = cur.lastrowid

        await conn.execute(
            """
            INSERT INTO publications_history (
                lecture_id, action_type, new_file_id, admin_id, post_url
            )
            VALUES (?, 'initial_publish', ?, ?, ?);
            """,
            (new_lec_id, file_id, admin_id, post_url),
        )
        await conn.commit()

    if register_message and new_lec_id:
        await register_message(
            channel_id=str(target_channel),
            message_id=msg_id,
            message_type="lecture",
            entity_type="lecture",
            entity_id=new_lec_id,
            file_unique_id=file_unique_id,
            post_url=post_url,
            is_pinned=pin,
        )

    subject_index_url = None
    try:
        subject_index_url = await index_manager.update_subject_index(bot, subject_id)
        if dept_id:
            await index_manager.update_department_combined_index(bot, dept_id)
    except Exception as e:
        logger.error("Failed to sync index messages post publication: %s", e)

    await log_admin_action(
        admin_id=admin_id,
        action_type="نشر محاضرة",
        target=f"Lecture:{new_lec_id}",
        details=f"{subject.get('name')} / {content_kind} #{allocated_number} (Msg ID: {msg_id})",
        admin_name=admin_name,
    )

    return PublishResult(
        success=True,
        lecture_id=new_lec_id,
        message_id=msg_id,
        post_url=post_url,
        subject_index_url=subject_index_url,
    )


async def replace_published_file(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    lecture_id: int,
    new_file_id: str,
    new_file_unique_id: str,
    new_content_type: str = "document",
    new_title: Optional[str] = None,
) -> PublishResult:
    await ensure_publication_tables()

    lecture = None
    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT * FROM lectures WHERE id = ? LIMIT 1;", (lecture_id,)) as cur:
            row = await cur.fetchone()
            if row:
                lecture = dict(row)

    if not lecture:
        return PublishResult(success=False, error_message="المحاضرة المراد استبدالها غير موجودة.")

    subject_id = lecture["subject_id"]
    subject = await db.get_subject_by_id(config.database_path, subject_id)
    dept_id = subject.get("department_id") if subject else None
    dept = await db.get_department_by_id(config.database_path, dept_id) if dept_id else None
    dept_name = dept.get("name", "") if dept else ""

    dept_combined_url = await index_manager.get_department_index_url(bot, dept_id) if dept_id else None
    tmpl = await get_resolved_template(config.database_path, subject_id=subject_id, department_id=dept_id)

    target_channel = lecture.get("channel_id") or index_manager.get_main_channel()
    msg_id = lecture.get("message_id")

    final_title = new_title if new_title is not None else lecture.get("title")

    caption = index_renderer.render_lecture_caption(
        subject_name=subject.get("name", "") if subject else "",
        content_kind=lecture["content_kind"],
        item_number=lecture["item_number"],
        dept_name=dept_name,
        dept_index_url=dept_combined_url,
        template=tmpl,
        item_title=final_title,
        custom_symbol=lecture.get("custom_symbol"),
        symbol_scope=lecture.get("symbol_scope", "both"),
    )

    replaced = await message_manager.replace_media(
        bot=bot,
        chat_id=target_channel,
        message_id=msg_id,
        file_id=new_file_id,
        content_type=new_content_type,
        caption=caption,
        parse_mode="HTML",
    )

    if not replaced:
        return PublishResult(
            success=False,
            error_message="فشل استبدال الوسائط في تيليجرام. قد تكون الرسالة الأصلية محذوفة من القناة.",
        )

    old_file_id = lecture.get("file_id", "")

    async with get_db(config.database_path) as conn:
        await conn.execute(
            """
            UPDATE lectures
            SET file_id = ?, file_unique_id = ?, content_type = ?, title = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?;
            """,
            (new_file_id, new_file_unique_id, new_content_type, final_title, lecture_id),
        )
        await conn.execute(
            """
            INSERT INTO publications_history (
                lecture_id, action_type, old_file_id, new_file_id, admin_id, post_url
            )
            VALUES (?, 'media_replacement', ?, ?, ?, ?);
            """,
            (lecture_id, old_file_id, new_file_id, admin_id, lecture.get("post_url", "")),
        )
        await conn.commit()

    subject_index_url = await index_manager.update_subject_index(bot, subject_id)

    await log_admin_action(
        admin_id=admin_id,
        action_type="استبدال ملف منشور",
        target=f"Lecture:{lecture_id}",
        details=f"استبدال ملف المحاضرة #{lecture['item_number']} في مادة {subject.get('name') if subject else ''}",
        admin_name=admin_name,
    )

    return PublishResult(
        success=True,
        lecture_id=lecture_id,
        message_id=msg_id,
        post_url=lecture.get("post_url"),
        subject_index_url=subject_index_url,
    )