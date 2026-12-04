import asyncio
import html
import logging
from typing import Any, Dict, List, Optional, Tuple, Union
from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from config import config
from database.db import get_db

logger = logging.getLogger(__name__)


async def ensure_notification_tables() -> None:
    async with get_db(config.database_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS notification_settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        await conn.commit()


async def get_notification_target_chats() -> List[Union[str, int]]:
    await ensure_notification_tables()
    targets: List[Union[str, int]] = []

    disc_group = getattr(config, "discussion_group_id", None) or getattr(config, "group_id", None)
    if disc_group:
        targets.append(disc_group)

    async with get_db(config.database_path) as conn:
        async with conn.execute(
            "SELECT value FROM notification_settings WHERE key = 'alert_chat_ids' LIMIT 1;"
        ) as cur:
            row = await cur.fetchone()
            if row and row["value"]:
                for c in str(row["value"]).split(","):
                    c_clean = c.strip()
                    if c_clean:
                        if (c_clean.startswith("-") and c_clean[1:].isdigit()) or c_clean.isdigit():
                            targets.append(int(c_clean))
                        else:
                            targets.append(c_clean)

    return list(dict.fromkeys(targets))


def format_lecture_alert_card(
    subject_name: str,
    content_kind: str,
    item_number: int,
    post_url: str,
    dept_name: str = "",
    item_title: Optional[str] = None,
    subject_index_url: Optional[str] = None,
) -> Tuple[str, InlineKeyboardMarkup]:
    s_clean = html.escape(subject_name.strip())
    d_clean = html.escape(dept_name.strip())

    if content_kind == "guide":
        kind_label = "المصدر (Course Guide)"
    elif content_kind == "lab":
        kind_label = f"المختبر العملي {item_number} (Lab)"
    elif content_kind == "summary":
        kind_label = f"ملخص شامل (Lec 1 - {item_number})"
    elif content_kind == "lab_summary":
        kind_label = f"ملخص مختبر (Lab {item_number})"
    else:
        kind_label = f"المحاضرة {item_number}"

    if item_title and item_title.strip():
        kind_label = f"{kind_label} - <i>{html.escape(item_title.strip())}</i>"

    dept_line = f"\n🏛 قسم: <b>{d_clean}</b>" if d_clean else ""

    text = (
        "📢 <b>تنبيه أكاديمي — نشر محتوى جديد:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"📚 المادة: <b>{s_clean}</b>\n"
        f"📌 الصنف: <b>{kind_label}</b>"
        f"{dept_line}\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>الملف متاح الآن للتحميل والمشاهدة داخل القناة الرسمية.</i>"
    )

    buttons: List[List[InlineKeyboardButton]] = []
    if post_url and (post_url.startswith("http") or post_url.startswith("tg://")):
        buttons.append([InlineKeyboardButton(text="📥 فتح المنشور بالقناة ↗️", url=post_url)])

    if subject_index_url and (subject_index_url.startswith("http") or subject_index_url.startswith("tg://")):
        buttons.append([InlineKeyboardButton(text="📚 فهرست المادة الكامل ↗️", url=subject_index_url)])

    return text, InlineKeyboardMarkup(inline_keyboard=buttons)


async def notify_lecture_published(
    bot: Bot,
    subject_name: str,
    content_kind: str,
    item_number: int,
    post_url: str,
    dept_name: str = "",
    item_title: Optional[str] = None,
    subject_index_url: Optional[str] = None,
    target_chat_ids: Optional[List[Union[str, int]]] = None,
    silent: bool = True,
) -> int:
    chats = target_chat_ids or await get_notification_target_chats()
    if not chats:
        return 0

    text, markup = format_lecture_alert_card(
        subject_name=subject_name,
        content_kind=content_kind,
        item_number=item_number,
        post_url=post_url,
        dept_name=dept_name,
        item_title=item_title,
        subject_index_url=subject_index_url,
    )

    sent_count = 0
    for chat_id in chats:
        retries = 0
        while retries < 3:
            try:
                await bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode="HTML",
                    reply_markup=markup,
                    disable_notification=silent,
                    disable_web_page_preview=True,
                )
                sent_count += 1
                break
            except TelegramRetryAfter as e:
                retries += 1
                await asyncio.sleep(e.retry_after + 0.5)
            except (TelegramForbiddenError, TelegramBadRequest) as e:
                logger.warning("Could not send publication alert to chat %s: %s", chat_id, e)
                break
            except Exception as e:
                logger.error("Unexpected error sending publication alert: %s", e)
                break

    return sent_count


async def notify_lecture_replaced(
    bot: Bot,
    subject_name: str,
    content_kind: str,
    item_number: int,
    post_url: str,
    admin_name: str = "",
    target_chat_ids: Optional[List[Union[str, int]]] = None,
) -> int:
    chats = target_chat_ids or await get_notification_target_chats()
    if not chats:
        return 0

    s_clean = html.escape(subject_name.strip())
    admin_clean = html.escape(admin_name.strip()) if admin_name else "المشرف الأكاديمي"

    text = (
        "🔄 <b>تحديث ملف أكاديمي بالقناة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"📚 المادة: <b>{s_clean}</b>\n"
        f"📌 تم استبدال وتحديث ملف: <b>المحاضرة #{item_number} ({content_kind})</b>\n"
        f"👤 بواسطة: <i>{admin_clean}</i>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>تم تحديث الملف داخل نفس المنشور السابق، يرجى إعادة التحميل.</i>"
    )

    markup = None
    if post_url and (post_url.startswith("http") or post_url.startswith("tg://")):
        markup = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="📥 الانتقال للملف المحدث ↗️", url=post_url)]]
        )

    sent_count = 0
    for chat_id in chats:
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode="HTML",
                reply_markup=markup,
                disable_notification=True,
                disable_web_page_preview=True,
            )
            sent_count += 1
        except Exception as e:
            logger.warning("Failed to dispatch replace alert to %s: %s", chat_id, e)

    return sent_count


async def notify_batch_published(
    bot: Bot,
    subject_name: str,
    total_items: int,
    kinds_summary: Dict[str, int],
    subject_index_url: Optional[str] = None,
    target_chat_ids: Optional[List[Union[str, int]]] = None,
    silent: bool = True,
) -> int:
    chats = target_chat_ids or await get_notification_target_chats()
    if not chats:
        return 0

    s_clean = html.escape(subject_name.strip())
    lines = [
        "📦 <b>تنبيه رفع دفعة محاضرات جديدة:</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
        f"📚 المادة: <b>{s_clean}</b>",
        f"• إجمالي الملفات المنشورة: <b>{total_items}</b> ملف",
    ]

    for kind, count in kinds_summary.items():
        k_name = "محاضرات" if kind == "lecture" else ("مختبرات" if kind == "lab" else "ملخصات")
        lines.append(f"  └── {k_name}: <b>{count}</b>")

    lines.extend([
        "━━━━━━━━━━━━━━━━━━━━━",
        "<i>كافة الملفات تم تصنيفها وفهرستها في قناة الفهارس الرسمية.</i>",
    ])

    markup = None
    if subject_index_url and (subject_index_url.startswith("http") or subject_index_url.startswith("tg://")):
        markup = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="📚 فتح فهرست المادة المحدث ↗️", url=subject_index_url)]]
        )

    text = "\n".join(lines)
    sent_count = 0

    for chat_id in chats:
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode="HTML",
                reply_markup=markup,
                disable_notification=silent,
                disable_web_page_preview=True,
            )
            sent_count += 1
        except Exception as e:
            logger.warning("Failed sending batch notification to %s: %s", chat_id, e)

    return sent_count


async def broadcast_academic_announcement(
    bot: Bot,
    text: str,
    target_chat_ids: List[Union[str, int]],
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    silent: bool = False,
) -> Dict[str, int]:
    success_count = 0
    failed_count = 0

    for chat_id in target_chat_ids:
        retries = 0
        while retries < 3:
            try:
                await bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode="HTML",
                    reply_markup=reply_markup,
                    disable_notification=silent,
                    disable_web_page_preview=True,
                )
                success_count += 1
                await asyncio.sleep(0.05)
                break
            except TelegramRetryAfter as e:
                retries += 1
                await asyncio.sleep(e.retry_after + 0.5)
            except Exception as e:
                logger.warning("Broadcast failed for chat %s: %s", chat_id, e)
                failed_count += 1
                break

    return {"success": success_count, "failed": failed_count}