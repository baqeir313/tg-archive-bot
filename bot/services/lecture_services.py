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
    from database.message_registry import get_registered_messages, delete_entity_messages, register_message
except ImportError:
    get_registered_messages = None
    delete_entity_messages = None
    register_message = None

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


def _format_replace_error_ar(err_detail: str) -> str:
    low = str(err_detail or "").lower()
    if any(
        tok in low
        for tok in (
            "can't be used",
            "media_invalid",
            "wrong type",
            "photo",
            "document",
            "type of media",
            "cannot edit",
            "message media type",
        )
    ):
        return (
            "لا يسمح تيليجرام باستبدال نوع وسائط مختلف داخل نفس الرسالة "
            "(مثل استبدال صورة بمستند أو العكس). يمكنك استخدام خيار «حذف وإعادة نشر برسالة جديدة»."
        )
    if any(tok in low for tok in ("message to edit not found", "message not found", "message_id_invalid")):
        return (
            "تعذر العثور على الرسالة الأصلية في القناة (قد تكون محذوفة). "
            "يمكنك استخدام خيار «حذف وإعادة نشر برسالة جديدة»."
        )
    if "not enough rights" in low or "forbidden" in low:
        return "لا يمتلك البوت صلاحية تعديل الرسائل في القناة."
    if err_detail:
        return f"تعذر الاستبدال في نفس الرسالة ({err_detail}). يمكنك استخدام خيار «حذف وإعادة نشر برسالة جديدة»."
    return "تعذر الاستبدال في نفس الرسالة. يمكنك استخدام خيار «حذف وإعادة نشر برسالة جديدة»."


async def _resolve_dept_index_url_for_db(
    bot: Bot, db_path: str, dept_id: Optional[int]
) -> Optional[str]:
    if not dept_id:
        return None
    from pathlib import Path
    from database import stats as stats_db

    try:
        saved = await stats_db.get_index_message(db_path, f"dept_{int(dept_id)}")
        if saved and saved.get("message_id") and saved.get("channel_id"):
            main_ch = getattr(config, "main_channel_id", None)
            main_user = getattr(config, "main_channel_username", None)
            saved_ch = str(saved["channel_id"])
            username = main_user if (main_ch and saved_ch == str(main_ch)) else None
            return build_post_url(saved_ch, username, int(saved["message_id"]))
    except Exception:
        pass

    try:
        if Path(db_path).resolve() == Path(config.database_path).resolve():
            return await index_manager.get_department_index_url(bot, int(dept_id))
    except Exception:
        pass
    return None


async def _render_lecture_caption_for_record(
    bot: Bot, db_path: str, lecture: Dict[str, Any]
) -> str:
    dept_id = lecture.get("department_id")
    dept_combined_url = await _resolve_dept_index_url_for_db(bot, db_path, dept_id)
    tmpl = await get_resolved_template(
        db_path,
        subject_id=lecture.get("subject_id"),
        department_id=dept_id,
    )
    return index_renderer.render_lecture_caption(
        subject_name=lecture.get("subject_name", ""),
        content_kind=lecture.get("content_kind", "lecture"),
        item_number=lecture.get("item_number", 1),
        dept_name=lecture.get("department_name", ""),
        dept_index_url=dept_combined_url,
        template=tmpl,
        item_title=lecture.get("title"),
        custom_symbol=lecture.get("custom_symbol"),
        symbol_scope=lecture.get("symbol_scope", "both"),
        part_number=int(lecture.get("part_number") or 0),
    )


async def replace_lecture_in_place(
    bot: Bot,
    db_path: str,
    lecture_id: int,
    new_file_id: str,
    new_content_type: str,
    admin_id: int,
    admin_name: str,
) -> LectureResult:
    """Mode 1: Replace lecture media in-place via edit_message_media, preserving message_id & post_url."""
    async with _lecture_locks[lecture_id]:
        lecture_row = await _safe_db_call(db.get_lecture_by_id, db_path, lecture_id)
        lecture = dict(lecture_row) if lecture_row else None
        if not lecture:
            return LectureResult(success=False, error_message="الملف المطلوب غير متوفر.")

        msg_id = int(lecture.get("message_id") or 0)
        channel_id = lecture.get("channel_id") or index_manager.get_index_channel()
        if not channel_id or msg_id <= 0:
            return LectureResult(
                success=False,
                lecture_id=lecture_id,
                error_message="لا يوجد رقم رسالة مسجل لهذا الملف للاستبدال في نفس الرسالة. يمكنك استخدام خيار «حذف وإعادة نشر برسالة جديدة».",
            )

        caption = await _render_lecture_caption_for_record(bot, db_path, lecture)
        replaced, err_detail = await message_manager.replace_media_detailed(
            bot=bot,
            chat_id=channel_id,
            message_id=msg_id,
            file_id=new_file_id,
            content_type=new_content_type,
            caption=caption,
            parse_mode="HTML",
        )
        if not replaced:
            return LectureResult(
                success=False,
                lecture_id=lecture_id,
                message_id=msg_id,
                post_url=lecture.get("post_url"),
                error_message=_format_replace_error_ar(err_detail),
            )

        # Best-effort update any mirrored message copy (e.g., summary copy in main channel)
        if get_registered_messages:
            try:
                reg_rows = await get_registered_messages(db_path, "lecture", int(lecture_id))
                for rec in reg_rows:
                    r_ch = str(rec.get("channel_id") or "")
                    r_mid = int(rec.get("message_id") or 0)
                    if r_ch and r_mid > 0 and (str(r_ch) != str(channel_id) or r_mid != msg_id):
                        await message_manager.replace_media_detailed(
                            bot=bot,
                            chat_id=r_ch,
                            message_id=r_mid,
                            file_id=new_file_id,
                            content_type=new_content_type,
                            caption=caption,
                            parse_mode="HTML",
                        )
            except Exception as exc:
                logger.warning("Best-effort mirrored copy replace warning for lecture %s: %s", lecture_id, exc)

        old_file_id = lecture.get("file_id")
        async with get_db(db_path) as conn:
            await conn.execute(
                "UPDATE lectures SET file_id = ?, content_type = ? WHERE id = ?;",
                (new_file_id, new_content_type, int(lecture_id)),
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
                (int(lecture_id), old_file_id, new_file_id, int(admin_id or 0)),
            )
            await conn.commit()

        try:
            await log_admin_action(
                db_path=db_path,
                admin_id=admin_id,
                admin_name=admin_name,
                action_type="استبدال ملف بنفس الرسالة",
                target_type="lecture",
                target_id=int(lecture_id),
                details=f"{lecture.get('subject_name')} / {lecture.get('content_kind')} #{lecture.get('item_number')}",
            )
        except Exception:
            pass

        return LectureResult(
            success=True,
            lecture_id=lecture_id,
            post_url=lecture.get("post_url"),
            message_id=msg_id,
        )


async def replace_lecture_delete_repost(
    bot: Bot,
    db_path: str,
    lecture_id: int,
    new_file_id: str,
    new_content_type: str,
    admin_id: int,
    admin_name: str,
    is_silent: bool = False,
) -> LectureResult:
    """Mode 2: Publish new message, update lectures + message_registry, delete old channel messages, refresh indexes."""
    async with _lecture_locks[lecture_id]:
        lecture_row = await _safe_db_call(db.get_lecture_by_id, db_path, lecture_id)
        lecture = dict(lecture_row) if lecture_row else None
        if not lecture:
            return LectureResult(success=False, error_message="الملف المطلوب غير متوفر.")

        library_ch = lecture.get("channel_id") or getattr(config, "index_channel_id", None) or index_manager.get_index_channel()
        main_ch = getattr(config, "main_channel_id", None)
        if not library_ch:
            return LectureResult(success=False, error_message="قناة المكتبة غير مضبوطة في الإعدادات.")

        old_locations: set[tuple[str, int]] = set()
        if get_registered_messages:
            try:
                for rec in await get_registered_messages(db_path, "lecture", int(lecture_id)):
                    if int(rec.get("message_id") or 0) > 0:
                        old_locations.add((str(rec.get("channel_id") or ""), int(rec["message_id"])))
            except Exception:
                pass
        if int(lecture.get("message_id") or 0) > 0:
            old_locations.add((str(lecture.get("channel_id") or library_ch), int(lecture["message_id"])))

        caption = await _render_lecture_caption_for_record(bot, db_path, lecture)
        sent_msg = await message_manager.send_file(
            bot=bot,
            chat_id=library_ch,
            file_id=new_file_id,
            content_type=new_content_type,
            caption=caption,
            parse_mode="HTML",
            silent=is_silent,
        )
        if not sent_msg:
            return LectureResult(
                success=False,
                lecture_id=lecture_id,
                error_message="فشل إرسال الملف الجديد إلى القناة؛ تم الإبقاء على الملف القديم كما هو.",
            )

        library_user = getattr(config, "index_channel_username", None)
        new_msg_id = int(sent_msg.message_id)
        new_post_url = build_post_url(library_ch, library_user, new_msg_id)
        old_file_id = lecture.get("file_id")

        async with get_db(db_path) as conn:
            await conn.execute(
                """
                UPDATE lectures
                SET file_id = ?, content_type = ?, message_id = ?, post_url = ?, channel_id = ?
                WHERE id = ?;
                """,
                (new_file_id, new_content_type, new_msg_id, new_post_url, str(library_ch), int(lecture_id)),
            )
            await conn.execute(
                "DELETE FROM message_registry WHERE entity_type = 'lecture' AND entity_id = ?;",
                (int(lecture_id),),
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
                (int(lecture_id), old_file_id, new_file_id, int(admin_id or 0)),
            )
            await conn.commit()

        if register_message:
            try:
                await register_message(
                    db_path=db_path,
                    entity_type="lecture",
                    entity_id=int(lecture_id),
                    channel_id=library_ch,
                    message_id=new_msg_id,
                    message_type=new_content_type,
                )
            except Exception:
                pass

        # Mirror summary copy if applicable
        content_kind = str(lecture.get("content_kind") or "lecture")
        if content_kind in ("summary", "lab_summary") and main_ch and str(main_ch) != str(library_ch):
            try:
                copied = await bot.copy_message(
                    chat_id=main_ch,
                    from_chat_id=library_ch,
                    message_id=new_msg_id,
                    disable_notification=True,
                )
                if register_message:
                    await register_message(
                        db_path=db_path,
                        entity_type="lecture",
                        entity_id=int(lecture_id),
                        channel_id=main_ch,
                        message_id=int(copied.message_id),
                        message_type="summary_copy",
                    )
            except Exception as err:
                logger.warning("Mirrored summary copy during repost failed: %s", err)

        # Delete old channel messages safely after new post + DB update succeeded
        for old_ch, old_mid in old_locations:
            if not old_ch or old_mid <= 0:
                continue
            if str(old_ch) == str(library_ch) and old_mid == new_msg_id:
                continue
            parsed_ch: str | int = int(old_ch) if old_ch.lstrip("-").isdigit() else old_ch
            try:
                await bot.unpin_chat_message(chat_id=parsed_ch, message_id=old_mid)
            except Exception:
                pass
            try:
                await message_manager.delete_message(bot, parsed_ch, old_mid)
            except Exception:
                pass

        subject_index_url = None
        try:
            from pathlib import Path
            if Path(db_path).resolve() == Path(config.database_path).resolve():
                if lecture.get("subject_id"):
                    subject_index_url = await index_manager.update_subject_index(bot, int(lecture["subject_id"]))
                if lecture.get("department_id"):
                    await index_manager.update_department_combined_index(bot, int(lecture["department_id"]))
        except Exception as err:
            logger.warning("Index refresh after lecture repost warning: %s", err)

        try:
            await log_admin_action(
                db_path=db_path,
                admin_id=admin_id,
                admin_name=admin_name,
                action_type="حذف وإعادة نشر محاضرة",
                target_type="lecture",
                target_id=int(lecture_id),
                details=f"{lecture.get('subject_name')} / {content_kind} #{lecture.get('item_number')}",
            )
        except Exception:
            pass

        return LectureResult(
            success=True,
            lecture_id=lecture_id,
            post_url=new_post_url,
            subject_index_url=subject_index_url,
            message_id=new_msg_id,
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
    return await replace_lecture_in_place(
        bot=bot,
        db_path=config.database_path,
        lecture_id=lecture_id,
        new_file_id=new_file_id,
        new_content_type=new_content_type,
        admin_id=admin_id,
        admin_name=admin_name,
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
