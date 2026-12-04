import logging
from dataclasses import dataclass
from aiogram import Bot
from aiogram.types import Message
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from config import config
from database import db
from bot.services import index_manager, message_manager
from bot.utils.telegram import build_post_url

logger = logging.getLogger(__name__)


# ==================== كائن النتيجة ====================


@dataclass
class AnnouncementResult:
    """كائن يحمل نتيجة نشر أو إدارة التبليغ لتسهيل قراءته في الـ Handlers."""
    success: bool
    message_id: int | None = None
    post_url: str | None = None
    error_message: str | None = None
    content_summary: str | None = None


# ==================== دوال مساعدة لاستخراج الوصف ====================


def extract_content_summary(message: Message) -> str:
    """
    استخراج وصف مختصر لنوع ومحتوى الرسالة لأغراض التوثيق في سجل العمليات.
    """
    if message.text:
        text_snippet = message.text.strip().replace("\n", " ")
        return f"نص: {text_snippet[:40]}..." if len(text_snippet) > 40 else f"نص: {text_snippet}"
    elif message.caption:
        caption_snippet = message.caption.strip().replace("\n", " ")
        prefix = "وسائط مع شرح"
        return f"{prefix}: {caption_snippet[:35]}..." if len(caption_snippet) > 35 else f"{prefix}: {caption_snippet}"
    elif message.photo:
        return "صورة فوتوغرافية"
    elif message.video:
        return "مقطع فيديو"
    elif message.document:
        doc_name = message.document.file_name or "ملف بدون اسم"
        return f"مستند ({doc_name})"
    elif message.audio:
        audio_name = message.audio.title or "مقطع صوتي"
        return f"صوتيات ({audio_name})"
    elif message.voice:
        return "رسالة صوتية (Voice)"
    elif message.forward_origin or message.forward_from or message.forward_from_chat:
        return "رسالة محوّلة (Forward)"
    return "تبليغ عام"


# ==================== خدمة نشر التبليغ للقناة ====================


async def publish_announcement(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    message: Message,
    silent: bool = False,
) -> AnnouncementResult:
    """
    نشر تبليغ للقناة الرئيسية:
    1. التحقق من القناة وصلاحيات المشرف.
    2. نسخ الرسالة عبر message_manager.broadcast_announcement لضمان بقاء نصوصها،
       وسائطها، وروابطها، ومصدر تحويلها (Forward) كما هي تماماً دون أي تعديل أو نصوص إضافية.
    3. تطبيق خيار الصمت أو النشر مع إشعار وفق اختيار المشرف.
    4. بناء رابط المنشور.
    5. توثيق العملية في جدول سجل عمليات المشرفين.
    """
    main_ch = index_manager.get_main_channel()
    main_user = getattr(config, "main_channel_username", None)

    if not main_ch:
        return AnnouncementResult(
            success=False,
            error_message="لم يتم تحديد معرّف القناة الرئيسية في ملف الإعدادات (config).",
        )

    summary = extract_content_summary(message)

    # إرسال ونسخ الرسالة كما هي بنقائها الأصلي
    sent_msg = await message_manager.broadcast_announcement(
        bot=bot,
        chat_id=main_ch,
        message=message,
        silent=silent,
    )

    if not sent_msg or not sent_msg.message_id:
        return AnnouncementResult(
            success=False,
            error_message="فشل إرسال التبليغ للقناة. تحقق من رفع البوت مشرفاً بصلاحيات النشر.",
            content_summary=summary,
        )

    post_url = build_post_url(main_ch, main_user, sent_msg.message_id)
    action_type = "نشر تبليغ (صامت)" if silent else "نشر تبليغ (مع إشعار)"

    # توثيق النشر في سجل العمليات
    try:
        async with db.get_db(config.database_path) as conn:
            await conn.execute(
                """
                INSERT INTO admin_actions (admin_id, admin_name, action_type, details)
                VALUES (?, ?, ?, ?);
                """,
                (
                    admin_id,
                    admin_name,
                    action_type,
                    f"القناة: {main_ch} | المحتوى: {summary} [Msg: {sent_msg.message_id}]",
                ),
            )
            await conn.commit()
    except Exception as e:
        logger.warning("Could not log announcement to admin_actions: %s", e)

    return AnnouncementResult(
        success=True,
        message_id=sent_msg.message_id,
        post_url=post_url,
        content_summary=summary,
    )


# ==================== إدارة التبليغات المنشورة ====================


async def pin_announcement(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    message_id: int,
    silent: bool = True,
) -> AnnouncementResult:
    """تثبيت رسالة التبليغ في القناة الرئيسية."""
    main_ch = index_manager.get_main_channel()
    main_user = getattr(config, "main_channel_username", None)

    success = await message_manager.pin_message(
        bot=bot,
        chat_id=main_ch,
        message_id=message_id,
        silent=silent,
    )

    if not success:
        return AnnouncementResult(
            success=False,
            message_id=message_id,
            error_message="تعذر تثبيت التبليغ في القناة. تحقق من صلاحية التثبيت للبوت.",
        )

    post_url = build_post_url(main_ch, main_user, message_id)

    try:
        async with db.get_db(config.database_path) as conn:
            await conn.execute(
                """
                INSERT INTO admin_actions (admin_id, admin_name, action_type, details)
                VALUES (?, ?, ?, ?);
                """,
                (
                    admin_id,
                    admin_name,
                    "تثبيت تبليغ",
                    f"القناة: {main_ch} | رسالة رقم: #{message_id}",
                ),
            )
            await conn.commit()
    except Exception as e:
        logger.warning("Failed to log announcement pin action: %s", e)

    return AnnouncementResult(
        success=True,
        message_id=message_id,
        post_url=post_url,
    )


async def delete_announcement(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    message_id: int,
) -> AnnouncementResult:
    """حذف رسالة التبليغ نهائياً من القناة الرئيسية."""
    main_ch = index_manager.get_main_channel()

    deleted = await message_manager.delete_message(
        bot=bot,
        chat_id=main_ch,
        message_id=message_id,
    )

    if not deleted:
        return AnnouncementResult(
            success=False,
            message_id=message_id,
            error_message="تعذر حذف الرسالة من القناة (قد تكون محذوفة مسبقاً أو تنقص البوت الصلاحيات).",
        )

    try:
        async with db.get_db(config.database_path) as conn:
            await conn.execute(
                """
                INSERT INTO admin_actions (admin_id, admin_name, action_type, details)
                VALUES (?, ?, ?, ?);
                """,
                (
                    admin_id,
                    admin_name,
                    "حذف تبليغ",
                    f"حذف رسالة تبليغ من {main_ch} [Msg: {message_id}]",
                ),
            )
            await conn.commit()
    except Exception as e:
        logger.warning("Failed to log announcement deletion: %s", e)

    return AnnouncementResult(
        success=True,
        message_id=message_id,
    )