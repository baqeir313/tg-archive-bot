"""Public, private-chat browsing. Navigation does not use or clear admin FSM."""

import html
import logging
import re
import time
from contextlib import suppress
from urllib.parse import urlsplit

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.keyboards.common import COURSE_LABELS, YEAR_LABELS
from bot.keyboards.student import (
    StudentNav, clean_label, courses_keyboard, departments_keyboard, lecture_label,
    lectures_keyboard, safe_url, stages_keyboard, subjects_keyboard,
)
from bot.utils.telegram import build_post_url, clean_channel_id
from config import config, is_admin
from database import db, student_catalog as catalog, student_profiles as profiles

logger = logging.getLogger(__name__)
router = Router(name="student_router")
router.message.filter(F.chat.type == "private", F.from_user)
_sending: set[tuple[int, int]] = set()
_last_user_ping: dict[int, float] = {}


async def _ping_student_activity(event: Message | CallbackQuery, download: bool = False, blocked: bool = False) -> None:
    user = event.from_user
    if not user or user.is_bot:
        return
    now = time.monotonic()
    if not download and not blocked and (now - _last_user_ping.get(user.id, 0.0) < 600.0):
        return
    _last_user_ping[user.id] = now
    if hasattr(profiles, 'touch_bot_user'):
        await profiles.touch_bot_user(
            config.database_path,
            user.id,
            user.full_name or '',
            user.username or '',
            increment_download=download,
            is_blocked=blocked,
        )


def _actor_id(event: Message | CallbackQuery) -> int:
    return event.from_user.id


async def _render(event: Message | CallbackQuery, text: str, markup: InlineKeyboardMarkup) -> None:
    kwargs = dict(text=text, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=True)
    if isinstance(event, CallbackQuery):
        if not isinstance(event.message, Message):
            return
        try:
            await event.message.edit_text(**kwargs)
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
        await event.message.answer(**kwargs)
    else:
        await event.answer(**kwargs)


async def _departments(event: Message | CallbackQuery, page: int = 1) -> None:
    items = await db.get_departments(config.database_path)
    text = "🎓 <b>تصفّح المحاضرات</b>\nاختر قسمك، بعدها المرحلة والكورس:"
    if not items:
        text = "📚 لا توجد أقسام متاحة حالياً. جرّب مرة ثانية لاحقاً."
    await _render(event, text, departments_keyboard(items, page, is_admin(_actor_id(event))))


async def show_student_home(event: Message | CallbackQuery) -> None:
    await _ping_student_activity(event)
    profile = await profiles.get_student_profile(config.database_path, _actor_id(event))
    if not profile or profile["stage"] not in YEAR_LABELS or profile["course"] not in COURSE_LABELS:
        await _departments(event)
        return
    await _subjects(event, profile["dept_id"], profile["stage"], profile["course"])


async def _subjects(event: Message | CallbackQuery, dept_id: int, stage: int, course: int, page: int = 1) -> None:
    department = await db.get_department_by_id(config.database_path, dept_id)
    if not department or stage not in YEAR_LABELS or course not in COURSE_LABELS:
        await _departments(event)
        return
    items, page, pages = await catalog.get_subjects_page(config.database_path, dept_id, stage, course, page)
    text = (
        "🎓 <b>أهلاً بك في مكتبة المحاضرات</b>\n"
        f"🏛️ {html.escape(clean_label(department['name'], 160))}\n"
        f"{YEAR_LABELS[stage]} | {COURSE_LABELS[course]}\n\n"
        + ("اختر المادة:" if items else "لا توجد مواد مضافة لهذا الكورس حالياً.")
    )
    await _render(event, text, subjects_keyboard(items, dept_id, stage, course, page, pages, is_admin(_actor_id(event))))


async def _subject_index_url(subject: dict) -> str:
    if url := safe_url(subject.get("post_url")):
        return url
    record = await catalog.get_subject_index_record(config.database_path, subject["id"])
    if record and record["channel_id"] and record["message_id"]:
        # Use the recorded channel; the configured channel may have changed.
        username = config.index_channel_username if str(record["channel_id"]) == str(config.index_channel_id) else None
        return build_post_url(record["channel_id"], username, record["message_id"])
    return build_post_url(config.index_channel_id, config.index_channel_username, subject.get("index_message_id"))


async def _subject(event: CallbackQuery, subject_id: int, page: int = 1) -> None:
    subject = await catalog.get_subject(config.database_path, subject_id)
    if not subject:
        await _notice(event, "هذه المادة لم تعد متاحة. ارجع إلى موادي لتحديث القائمة.")
        return
    items, page, pages = await catalog.get_lectures_page(config.database_path, subject_id, page)
    text = (
        f"📚 <b>{html.escape(clean_label(subject['name'], 200))}</b>\n"
        f"🏛️ {html.escape(clean_label(subject['department_name'], 160))}\n"
        f"{YEAR_LABELS.get(subject['academic_year'], 'المرحلة')} | {COURSE_LABELS.get(subject['course'], 'الكورس')}\n\n"
        + ("اضغط على المحاضرة لاستلامها هنا:" if items else "لا توجد ملفات لهذه المادة حالياً.")
    )
    await _render(event, text, lectures_keyboard(subject, items, await _subject_index_url(subject), page, pages, is_admin(_actor_id(event))))


async def _notice(event: CallbackQuery, text: str) -> None:
    if isinstance(event.message, Message):
        await event.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="‹ موادي", callback_data=StudentNav(action="home").pack()),
        ]]))


def _post_location(url: str) -> tuple[str | int, int] | None:
    """Resolve Telegram post links imported without channel_id/file_id."""
    try:
        parsed = urlsplit(url)
        if parsed.hostname not in {"t.me", "www.t.me", "telegram.me", "www.telegram.me"}:
            return None
        path = parsed.path.strip("/")
        if path.startswith("s/"):
            path = path[2:]
        if match := re.fullmatch(r"c/(\d+)/(\d+)", path):
            return int("-100" + match[1]), int(match[2])
        if match := re.fullmatch(r"([A-Za-z][A-Za-z0-9_]{3,})/(\d+)", path):
            return "@" + match[1], int(match[2])
    except (ValueError, TypeError):
        pass
    return None


async def deliver_lecture(bot: Bot, user_id: int, lecture: dict) -> bool:
    channel = clean_channel_id(lecture.get("channel_id"))
    message_id = int(lecture.get("message_id") or 0)
    source = (channel, message_id) if channel and message_id > 0 else _post_location(lecture.get("post_url") or "")
    if not source and lecture.get("source_channel") and lecture.get("source_message_id"):
        source = (clean_channel_id(lecture["source_channel"]), int(lecture["source_message_id"]))
    if source:
        try:
            await bot.forward_message(chat_id=user_id, from_chat_id=source[0], message_id=source[1])
            return True
        except TelegramRetryAfter:
            raise  # A rate limit is not a missing source; do not immediately retry.
        except Exception as exc:
            logger.info("Student forward fallback: lecture=%s error=%s", lecture["id"], type(exc).__name__)

    file_id = lecture.get("file_id")
    if file_id and str(file_id).upper() != "LEGACY_LINK":
        content_type = lecture.get("content_type") or "document"
        senders = {
            "document": (bot.send_document, "document"),
            "photo": (bot.send_photo, "photo"),
            "video": (bot.send_video, "video"),
            "audio": (bot.send_audio, "audio"),
            "voice": (bot.send_voice, "voice"),
            "animation": (bot.send_animation, "animation"),
            "video_note": (bot.send_video_note, "video_note"),
            "sticker": (bot.send_sticker, "sticker"),
        }
        sender, parameter = senders.get(content_type, senders["document"])
        kwargs = {"chat_id": user_id, parameter: file_id}
        if content_type not in {"video_note", "sticker"}:
            kwargs.update(caption=html.escape(clean_label(lecture.get("subject_name"), 200)) + "\n" + html.escape(lecture_label(lecture)), parse_mode="HTML")
        try:
            await sender(**kwargs)
            return True
        except TelegramRetryAfter:
            raise
        except Exception as exc:
            logger.warning("Student file unavailable: lecture=%s error=%s", lecture["id"], type(exc).__name__)

    url = safe_url(lecture.get("post_url"))
    if not url and source:
        url = safe_url(build_post_url(source[0], None, source[1]))
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔗 فتح المنشور الأصلي", url=url),
    ]]) if url else None
    await bot.send_message(
        chat_id=user_id,
        text=("تعذّر إرسال الملف مباشرة. تقدر تجرّب فتح منشوره الأصلي:" if url else "هذا الملف غير متاح حالياً. يرجى إبلاغ إدارة المكتبة."),
        reply_markup=markup,
    )
    return False


@router.message(Command("start", "student", "browse"))
async def student_start(message: Message) -> None:
    await show_student_home(message)


@router.message(Command("settings"))
async def student_settings(message: Message) -> None:
    await _departments(message)


@router.message(Command("cancel"))
async def student_cancel(message: Message) -> None:
    await show_student_home(message)


@router.callback_query(StudentNav.filter())
async def student_navigation(callback: CallbackQuery, callback_data: StudentNav, bot: Bot) -> None:
    if not isinstance(callback.message, Message) or callback.message.chat.type != "private" or callback.message.chat.id != callback.from_user.id:
        with suppress(TelegramBadRequest):
            await callback.answer("افتح البوت بالخاص وأرسل /start.", show_alert=True)
        return
    nav = callback_data
    numbers = (nav.dept_id, nav.stage, nav.course, nav.subject_id, nav.lecture_id, nav.page)
    if any(value < 0 or value > 2**63 - 1 for value in numbers):
        await callback.answer("اختيار غير صالح. افتح /start من جديد.", show_alert=True)
        return
    with suppress(TelegramBadRequest):
        await callback.answer()
    admin = is_admin(callback.from_user.id)
    if nav.action == "noop":
        return
    await _ping_student_activity(callback)
    if nav.action == "home":
        await show_student_home(callback)
    elif nav.action == "change_settings":
        await _departments(callback, nav.page)
    elif nav.action in {"pick_dept", "pick_stage", "pick_course"}:
        department = await db.get_department_by_id(config.database_path, nav.dept_id)
        if not department:
            await _departments(callback)
            return
        name = html.escape(clean_label(department["name"], 160))
        if nav.action == "pick_dept" or nav.stage not in YEAR_LABELS:
            await _render(callback, f"🏛️ <b>{name}</b>\nاختر المرحلة:", stages_keyboard(nav.dept_id, admin))
        elif nav.action == "pick_stage" or nav.course not in COURSE_LABELS:
            await _render(callback, f"🏛️ <b>{name}</b>\n{YEAR_LABELS[nav.stage]}\nاختر الكورس:", courses_keyboard(nav.dept_id, nav.stage, admin))
        else:
            try:
                await profiles.upsert_student_profile(config.database_path, callback.from_user.id, nav.dept_id, nav.stage, nav.course)
            except ValueError:
                await _departments(callback)
                return
            await _subjects(callback, nav.dept_id, nav.stage, nav.course)
    elif nav.action == "subjects":
        await _subjects(callback, nav.dept_id, nav.stage, nav.course, nav.page)
    elif nav.action == "open_subj":
        await _subject(callback, nav.subject_id, nav.page)
    elif nav.action == "get_lec":
        key = (callback.from_user.id, nav.lecture_id)
        if key in _sending:
            return
        _sending.add(key)
        try:
            lecture = await catalog.get_lecture(config.database_path, nav.lecture_id)
            if not lecture:
                await _notice(callback, "هذه المحاضرة لم تعد متاحة. حدّث قائمة المادة.")
                return
            delivered = await deliver_lecture(bot, callback.from_user.id, lecture)
            if delivered:
                await _ping_student_activity(callback, download=True)
        except TelegramRetryAfter as exc:
            # Respect Telegram's retry interval instead of blocking the bot.
            with suppress(TelegramRetryAfter, TelegramForbiddenError):
                await _notice(callback, f"طلبات كثيرة حالياً. جرّب بعد {exc.retry_after} ثانية.")
        except TelegramForbiddenError:
            logger.info("Student delivery forbidden: user=%s", callback.from_user.id)
            await _ping_student_activity(callback, blocked=True)
        finally:
            _sending.discard(key)
    else:
        await _notice(callback, "هذا الزر قديم. ارجع إلى موادي لتحديث الواجهة.")


@router.message()
async def student_help(message: Message) -> None:
    if not is_admin(message.from_user.id):
        await message.answer("لتصفّح المواد والمحاضرات اضغط /start. لتغيير قسمك أو مرحلتك اضغط /settings.")
