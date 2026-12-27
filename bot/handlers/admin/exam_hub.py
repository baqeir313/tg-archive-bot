import asyncio
from collections import defaultdict
import html
import logging
from pathlib import Path
import re
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import config, is_admin
from database import exam_hub as hub_db
from database import stats as stats_db
from bot.keyboards.exam_hub import (
    ExamHubNav,
    back_home_keyboard,
    bundle_menu_keyboard,
    bundles_keyboard,
    courses_keyboard,
    exam_type_keyboard,
    hub_home_keyboard,
    years_keyboard,
    _callback,
)
from bot.keyboards.navigation import AdminNav
from bot.services import exam_hub as hub_service
from bot.states.exam_hub_states import ExamHubStates

logger = logging.getLogger(__name__)
router = Router(name="admin_exam_hub_router")

_publishing_users: set[int] = set()
_collector_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
_collector_debounce_tasks: dict[int, asyncio.Task] = {}
_bg_tasks: set[asyncio.Task] = set()
_DEBOUNCE_SECONDS = 0.6

HUB_TITLE = (
    "📚 <b>إدارة الملخصات الامتحانية</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "• <b>نشر ملخص جديد:</b> معالج سريع من 4 خطوات مع ذاكرة ذكية ودعم الألبومات (حتى 10 ملفات PDF/مستندات).\n"
    "• <b>إدارة الملخصات:</b> تعديل العنوان أو اسم الناشر، استبدال الملفات، أو الحذف النظيف بدون بقايا.\n"
    "• <b>أدوات متقدمة:</b> إدارة الحزم، صور الجداول، وبنك الملخصات الموحد."
)

ADV_TITLE = (
    "⚙️ <b>الأدوات المتقدمة (الحزم والفهارس)</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "• <b>كلية التميز (5 أقسام)</b> مستقلة تماماً عن <b>كلية الذكاء الاصطناعي (3 أقسام)</b>.\n"
    "• يمكنك إنشاء وإدارة الحزم اليدوية، تحديث صور الجداول، ومزامنة بنك الملخصات الموحد."
)


async def initialize_exam_hub(bot: Bot | None = None) -> None:
    await hub_db.init_exam_hub_schema(config.database_path)


def _main_exam_hub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📝 نشر ملخص جديد", callback_data="ehw:start")],
            [InlineKeyboardButton(text="📂 إدارة الملخصات (تعديل / استبدال / حذف)", callback_data="ehm:menu")],
            [InlineKeyboardButton(text="⚙️ أدوات متقدمة (الحزم والفهارس)", callback_data=_callback("adv"))],
            [InlineKeyboardButton(text="‹ الرجوع إلى لوحة التحكم", callback_data=AdminNav(action="panel").pack())],
        ]
    )


def _advanced_hub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ إنشاء حزمة ملخصات جديدة (التميز / الذكاء)", callback_data=_callback("new"))],
            [InlineKeyboardButton(text="📦 إدارة الحزم وإضافة المواد والملخصات", callback_data=_callback("list"))],
            [InlineKeyboardButton(text="📂 بنك الملخصات (الموحد للكليتين)", callback_data="eh_bank:menu")],
            [InlineKeyboardButton(text="🗑️ حذف حزمة أو ملخص نهائياً", callback_data=_callback("del_hub"))],
            [InlineKeyboardButton(text="‹ رجوع لإدارة الملخصات", callback_data=_callback("home"))],
        ]
    )


def _wizard_exam_types_keyboard(subject_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🟢 ميد (Mid)", callback_data="ehw:etype:mid"),
                InlineKeyboardButton(text="🔴 فاينل (Final)", callback_data="ehw:etype:final"),
            ],
            [
                InlineKeyboardButton(text="🟣 كويز (Quiz)", callback_data="ehw:etype:quiz"),
                InlineKeyboardButton(text="🔵 مراجعة (Review)", callback_data="ehw:etype:review"),
            ],
            [InlineKeyboardButton(text="‹ رجوع للمواد", callback_data="ehw:back_subjs")],
        ]
    )


def _wizard_branch_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📘 نظري (Theory)", callback_data="ehw:br:theory"),
                InlineKeyboardButton(text="📗 عملي (Lab)", callback_data="ehw:br:lab"),
            ],
            [InlineKeyboardButton(text="‹ رجوع لنوع الامتحان", callback_data="ehw:back_etype")],
        ]
    )


def _collector_status_keyboard(mode: str = "wizard", summary_id: int = 0) -> InlineKeyboardMarkup:
    done_cb = "ehw:files_done" if mode == "wizard" else f"ehm:rep_done:{summary_id}"
    clear_cb = "ehw:files_clear" if mode == "wizard" else f"ehm:rep_clear:{summary_id}"
    cancel_cb = _callback("home") if mode == "wizard" else f"ehm:view:{summary_id}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ انتهيت — معاينة", callback_data=done_cb)],
            [
                InlineKeyboardButton(text="🗑️ تفريغ الملفات", callback_data=clear_cb),
                InlineKeyboardButton(text="❌ إلغاء", callback_data=cancel_cb),
            ],
        ]
    )


def _suggest_title_from_filename(file_name: str, fallback_subject: str) -> str:
    raw = str(file_name or "").strip()
    if not raw:
        return f"ملخص {fallback_subject}".strip()
    stem = Path(raw).stem
    cleaned = re.sub(r"[_\-]+", " ", stem)
    cleaned = " ".join(cleaned.split()).strip()
    if len(cleaned) < 2:
        return f"ملخص {fallback_subject}".strip()
    return cleaned[:90]


def _cancel_debounce_task(user_id: int) -> None:
    task = _collector_debounce_tasks.pop(user_id, None)
    if task and not task.done():
        task.cancel()


def _message_admin(message: Message) -> bool:
    return bool(message.from_user and is_admin(message.from_user.id))


async def _allow_callback(callback: CallbackQuery) -> bool:
    if callback.from_user and is_admin(callback.from_user.id):
        return True
    await callback.answer("للمشرفين فقط.", show_alert=True)
    return False


async def _show(callback: CallbackQuery, text: str, reply_markup=None) -> None:
    if not callback.message:
        return
    try:
        await callback.message.edit_text(
            text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True
        )
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e).lower():
            await callback.message.answer(
                text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True
            )


def _extract_media(message: Message) -> tuple[str, str]:
    if message.document:
        return message.document.file_id, "document"
    if message.photo:
        return message.photo[-1].file_id, "photo"
    if message.video:
        return message.video.file_id, "video"
    if message.audio:
        return message.audio.file_id, "audio"
    if message.voice:
        return message.voice.file_id, "voice"
    return "", ""


def _parse_eh(data: str) -> dict:
    raw = str(data or "")
    try:
        unpacked = ExamHubNav.unpack(raw)
        exam_raw = str(unpacked.exam_type or "").strip().lower()
        return {
            "action": str(unpacked.action or ""),
            "bundle_id": int(unpacked.bundle_id or 0),
            "dept_id": int(unpacked.dept_id or 0),
            "year": int(unpacked.year or 0),
            "course": int(unpacked.course or 0),
            "subject_id": int(unpacked.subject_id or 0),
            "exam_type": exam_raw if exam_raw in hub_db.EXAM_TYPES else "",
            "page": int(unpacked.page or 0),
        }
    except Exception:
        pass

    parts = raw.split(":")

    def _int(idx: int) -> int:
        if len(parts) > idx and parts[idx].lstrip("-").isdigit():
            return int(parts[idx])
        return 0

    exam_raw = str(parts[7] if len(parts) > 7 else "").strip().lower()
    return {
        "action": parts[1] if len(parts) > 1 else "",
        "bundle_id": _int(2),
        "dept_id": _int(3),
        "year": _int(4),
        "course": _int(5),
        "subject_id": _int(6),
        "exam_type": exam_raw if exam_raw in hub_db.EXAM_TYPES else "",
        "page": _int(8),
    }


# =====================================================================
# ENTRY POINTS
# =====================================================================
@router.message(StateFilter("*"), Command("exam_hub", "summaries_hub", "hub"))
async def command_exam_hub(message: Message, state: FSMContext) -> None:
    if not _message_admin(message):
        return
    await hub_db.init_exam_hub_schema(config.database_path)
    if message.from_user:
        _cancel_debounce_task(message.from_user.id)
    await state.clear()
    await message.answer(HUB_TITLE, reply_markup=_main_exam_hub_keyboard(), parse_mode="HTML")


@router.callback_query(StateFilter("*"), AdminNav.filter(F.action == "exam_hub"))
async def exam_hub_from_admin_panel(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    await hub_db.init_exam_hub_schema(config.database_path)
    if callback.from_user:
        _cancel_debounce_task(callback.from_user.id)
    await state.clear()
    await callback.answer()
    await _show(callback, HUB_TITLE, _main_exam_hub_keyboard())


# =====================================================================
# 4-STEP LINEAR EXAM SUMMARIES WIZARD (prefix: ehw:)
# =====================================================================
async def _show_wizard_scope_colleges(callback: CallbackQuery) -> None:
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🏛️ كلية التميز (5 أقسام)", callback_data="ehw:col:excellence")],
            [InlineKeyboardButton(text="🤖 كلية الذكاء الاصطناعي (3 أقسام)", callback_data="ehw:col:ai")],
            [InlineKeyboardButton(text="‹ رجوع", callback_data=_callback("home"))],
        ]
    )
    await _show(
        callback,
        "📝 <b>الخطوة 1/4 — اختيار الكلية والقسم والمرحلة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "اختر الكلية أولاً:",
        kb,
    )


async def _show_wizard_subjects_step2(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    college_scope = str(data.get("wiz_college") or "excellence")
    dept_id = int(data.get("wiz_dept_id") or 0)
    year = int(data.get("wiz_year") or 1)
    course = int(data.get("wiz_course") or 1)
    dept_name = str(data.get("wiz_dept_name") or "")

    subjects = await hub_db.get_scope_subjects(
        config.database_path,
        dept_id,
        year,
        course,
        college_scope=college_scope,
    )
    rows: list[list[InlineKeyboardButton]] = []
    for s in subjects:
        rows.append([InlineKeyboardButton(text=f"📘 {s['name']}", callback_data=f"ehw:subj:{s['id']}")])
    rows.append([InlineKeyboardButton(text="🔄 تغيير الكلية / القسم / المرحلة", callback_data="ehw:change_scope")])
    rows.append([InlineKeyboardButton(text="‹ إلغاء والعودة", callback_data=_callback("home"))])

    header = (
        f"📝 <b>الخطوة 2/4 — اختيار المادة ونوع الامتحان:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"• النطاق: <b>{html.escape(hub_service.college_label(college_scope))}</b> › "
        f"<b>{html.escape(dept_name)}</b>\n"
        f"• المرحلة والكورس: <b>{hub_service.year_label(year)} — {hub_service.course_label(course)}</b>\n\n"
    )
    if subjects:
        header += "اختر المادة الدراسية:"
    else:
        header += "⚠️ <i>لا توجد مواد مسجلة لهذا القسم والمرحلة والكورس حالياً.</i>"
    await _show(callback, header, InlineKeyboardMarkup(inline_keyboard=rows))


async def _enter_collector_step3(
    callback: CallbackQuery,
    state: FSMContext,
    *,
    mode: str = "wizard",
    summary_id: int = 0,
) -> None:
    if callback.from_user:
        _cancel_debounce_task(callback.from_user.id)
    await state.update_data(
        collected_files=[],
        collector_mode=mode,
        collector_summary_id=summary_id,
        collector_status_msg_id=0,
        collector_chat_id=callback.message.chat.id if callback.message else 0,
    )
    if mode == "wizard":
        await state.set_state(ExamHubStates.wizard_collecting_files)
        title_line = "📝 <b>الخطوة 3/4 — إرسال ملفات الملخص:</b>"
        cancel_cb = _callback("home")
    else:
        await state.set_state(ExamHubStates.manage_replace_files)
        title_line = "🔄 <b>استبدال ملفات الملخص:</b>"
        cancel_cb = f"ehm:view:{summary_id}"

    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ إلغاء والعودة", callback_data=cancel_cb)]]
    )
    await _show(
        callback,
        f"{title_line}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "• أرسل الآن ملفاً واحداً أو عدة ملفات (حتى <b>10 ملفات Document / PDF</b>).\n"
        "• <i>ملاحظة:</i> أرسلها كمستندات (File) وليس كصور مضغوطة.\n"
        "• بعد إرسال ملفاتك، اضغط زر <b>«✅ انتهيت — معاينة»</b>.",
        kb,
    )


async def _render_wizard_preview_step4(
    target: CallbackQuery | Message,
    state: FSMContext,
    from_user_full_name: str = "",
) -> None:
    data = await state.get_data()
    bundle_id = int(data.get("wiz_bundle_id") or 0)
    subject_id = int(data.get("wiz_subject_id") or 0)
    branch = str(data.get("wiz_branch") or "theory")
    title = str(data.get("wiz_title") or "").strip()
    files = list(data.get("collected_files") or [])
    replace_sid = data.get("wiz_replace_summary_id")

    if "wiz_publisher_initialized" not in data:
        # NEVER read username — ONLY sanitize display name (full_name)!
        detected_pub = hub_service.sanitize_publisher_name(from_user_full_name)
        await state.update_data(wiz_publisher_name=detected_pub, wiz_publisher_initialized=True)
    else:
        detected_pub = data.get("wiz_publisher_name")

    bundle = await hub_db.get_bundle(config.database_path, bundle_id)
    subj = await hub_db.get_subject(config.database_path, subject_id)
    if not bundle or not subj:
        msg_text = "⚠️ انتهت جلسة المعالج، يرجى البدء من جديد."
        await state.clear()
        if isinstance(target, CallbackQuery):
            await _show(target, msg_text, _main_exam_hub_keyboard())
        else:
            await target.answer(msg_text, reply_markup=_main_exam_hub_keyboard(), parse_mode="HTML")
        return

    caption_preview = hub_service.render_exam_summary_caption_v2(
        bundle,
        subj,
        branch=branch,
        department_names=[str(subj["department_name"])] if subj.get("department_name") else None,
        publisher_name=detected_pub,
    )
    pub_disp = html.escape(detected_pub) if detected_pub else "بدون اسم"
    mode_disp = f"🔄 استبدال الملخص #{replace_sid}" if replace_sid else "➕ نشر ملخص جديد"
    target_ch = getattr(config, "main_channel_username", None) or str(config.main_channel_id or "القناة الرئيسية")

    preview_text = (
        "👁️ <b>الخطوة 4/4 — المعاينة النهائية قبل النشر:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"• العنوان المحفوظ: <b>{html.escape(title)}</b>\n"
        f"• عدد الملفات: <b>{len(files)}</b> (Document)\n"
        f"• وضع النشر: <b>{mode_disp}</b>\n"
        f"• اسم الناشر: <b>{pub_disp}</b>\n"
        f"• القناة المستهدفة: <code>{html.escape(str(target_ch))}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "<b>معاينة الكابشن الفعلي:</b>\n\n"
        f"{caption_preview}"
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚀 نشر الآن", callback_data="ehw:pub_now")],
            [
                InlineKeyboardButton(text="✏️ تعديل العنوان", callback_data="ehw:edit_title"),
                InlineKeyboardButton(text="✏️ تعديل اسم الناشر", callback_data="ehw:edit_pub"),
            ],
            [
                InlineKeyboardButton(text="🙈 بدون اسم", callback_data="ehw:no_pub"),
                InlineKeyboardButton(text="❌ إلغاء", callback_data=_callback("home")),
            ],
        ]
    )
    await state.set_state(None)
    if isinstance(target, CallbackQuery):
        await _show(target, preview_text, kb)
    else:
        await target.answer(preview_text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)


@router.callback_query(StateFilter("*"), F.data == "ehw:start")
async def wizard_start_step1(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    await hub_db.init_exam_hub_schema(config.database_path)
    user_id = callback.from_user.id if callback.from_user else 0
    _cancel_debounce_task(user_id)
    await state.clear()
    await callback.answer()

    mem = await stats_db.get_admin_summary_scope(config.database_path, user_id)
    col = str(mem.get("college_scope") or "").strip().lower()
    did = int(mem.get("department_id") or 0)
    yr = int(mem.get("academic_year") or 0)
    crs = int(mem.get("course") or 0)

    if col in ("ai", "excellence") and did > 0 and yr in (1, 2, 3, 4) and crs in (1, 2):
        depts = await hub_db.get_college_departments(config.database_path, col)
        matched_dept = next((d for d in depts if int(d["id"]) == did), None)
        if matched_dept:
            d_name = str(matched_dept["name"])
            await state.update_data(
                wiz_college=col,
                wiz_dept_id=did,
                wiz_dept_name=d_name,
                wiz_year=yr,
                wiz_course=crs,
            )
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=f"⚡ نشر سريع في: {d_name} - م{yr} (ك{crs})",
                            callback_data="ehw:quick",
                        )
                    ],
                    [InlineKeyboardButton(text="🔄 تغيير الكلية / القسم / المرحلة", callback_data="ehw:change_scope")],
                    [InlineKeyboardButton(text="‹ رجوع", callback_data=_callback("home"))],
                ]
            )
            await _show(
                callback,
                "📝 <b>الخطوة 1/4 — النطاق الذكي (Smart Memory):</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"• آخر نطاق استخدمته: <b>{html.escape(hub_service.college_label(col))}</b> › "
                f"<b>{html.escape(d_name)}</b> — {hub_service.year_label(yr)} ({hub_service.course_label(crs)})\n\n"
                "اضغط <b>«نشر سريع»</b> للمتابعة فوراً أو غيّر النطاق:",
                kb,
            )
            return

    await _show_wizard_scope_colleges(callback)


@router.callback_query(StateFilter("*"), F.data == "ehw:quick")
async def wizard_quick_scope(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    await callback.answer()
    data = await state.get_data()
    if not data.get("wiz_dept_id"):
        await _show_wizard_scope_colleges(callback)
        return
    await _show_wizard_subjects_step2(callback, state)


@router.callback_query(StateFilter("*"), F.data == "ehw:change_scope")
async def wizard_change_scope(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    await callback.answer()
    await _show_wizard_scope_colleges(callback)


@router.callback_query(StateFilter("*"), F.data.startswith("ehw:col:"))
async def wizard_pick_college(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    college_scope = callback.data.split(":")[2]
    if college_scope not in ("ai", "excellence"):
        await callback.answer("كلية غير صالحة.", show_alert=True)
        return
    await state.update_data(wiz_college=college_scope)
    depts = await hub_db.get_college_departments(config.database_path, college_scope)
    await callback.answer()
    rows = [[InlineKeyboardButton(text=f"🏛️ {d['name']}", callback_data=f"ehw:dept:{d['id']}")] for d in depts]
    rows.append([InlineKeyboardButton(text="‹ رجوع للكليات", callback_data="ehw:change_scope")])
    await _show(
        callback,
        f"📝 <b>{html.escape(hub_service.college_label(college_scope))}</b>\n\nاختر القسم:",
        InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(StateFilter("*"), F.data.startswith("ehw:dept:"))
async def wizard_pick_dept(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    dept_id = int(callback.data.split(":")[2])
    data = await state.get_data()
    college_scope = str(data.get("wiz_college") or "excellence")
    depts = await hub_db.get_college_departments(config.database_path, college_scope)
    matched = next((d for d in depts if int(d["id"]) == dept_id), None)
    if not matched:
        await callback.answer("القسم غير تابع لهذه الكلية.", show_alert=True)
        return
    await state.update_data(wiz_dept_id=dept_id, wiz_dept_name=str(matched["name"]))
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=hub_service.year_label(1), callback_data="ehw:year:1"),
                InlineKeyboardButton(text=hub_service.year_label(2), callback_data="ehw:year:2"),
            ],
            [
                InlineKeyboardButton(text=hub_service.year_label(3), callback_data="ehw:year:3"),
                InlineKeyboardButton(text=hub_service.year_label(4), callback_data="ehw:year:4"),
            ],
            [InlineKeyboardButton(text="‹ رجوع للأقسام", callback_data=f"ehw:col:{college_scope}")],
        ]
    )
    await _show(callback, f"🏛️ <b>{html.escape(matched['name'])}</b>\n\nاختر المرحلة الدراسية:", kb)


@router.callback_query(StateFilter("*"), F.data.startswith("ehw:year:"))
async def wizard_pick_year(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    year = int(callback.data.split(":")[2])
    data = await state.get_data()
    dept_id = int(data.get("wiz_dept_id") or 0)
    await state.update_data(wiz_year=year)
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=hub_service.course_label(1), callback_data="ehw:course:1"),
                InlineKeyboardButton(text=hub_service.course_label(2), callback_data="ehw:course:2"),
            ],
            [InlineKeyboardButton(text="‹ رجوع للمراحل", callback_data=f"ehw:dept:{dept_id}")],
        ]
    )
    await _show(callback, f"🎓 <b>{hub_service.year_label(year)}</b>\n\nاختر الكورس الدراسي:", kb)


@router.callback_query(StateFilter("*"), F.data.startswith("ehw:course:"))
async def wizard_pick_course(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    course = int(callback.data.split(":")[2])
    data = await state.get_data()
    college_scope = str(data.get("wiz_college") or "excellence")
    dept_id = int(data.get("wiz_dept_id") or 0)
    year = int(data.get("wiz_year") or 1)
    await state.update_data(wiz_course=course)
    if callback.from_user:
        await stats_db.save_admin_summary_scope(
            config.database_path, callback.from_user.id, college_scope, dept_id, year, course
        )
    await callback.answer()
    await _show_wizard_subjects_step2(callback, state)


@router.callback_query(StateFilter("*"), F.data == "ehw:back_subjs")
async def wizard_back_to_subjects(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    await callback.answer()
    await _show_wizard_subjects_step2(callback, state)


@router.callback_query(StateFilter("*"), F.data.startswith("ehw:subj:"))
async def wizard_pick_subject(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    subj_id = int(callback.data.split(":")[2])
    subj = await hub_db.get_subject(config.database_path, subj_id)
    if not subj:
        await callback.answer("المادة غير موجودة.", show_alert=True)
        return
    await state.update_data(wiz_subject_id=subj_id, wiz_subject_name=str(subj["name"]))
    await callback.answer()
    await _show(
        callback,
        f"📘 المادة: <b>{html.escape(subj['name'])}</b>\n\nاختر نوع الامتحان:",
        _wizard_exam_types_keyboard(subj_id),
    )


@router.callback_query(StateFilter("*"), F.data == "ehw:back_etype")
async def wizard_back_to_exam_type(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    data = await state.get_data()
    subj_id = int(data.get("wiz_subject_id") or 0)
    subj_name = str(data.get("wiz_subject_name") or "المادة")
    await callback.answer()
    await _show(
        callback,
        f"📘 المادة: <b>{html.escape(subj_name)}</b>\n\nاختر نوع الامتحان:",
        _wizard_exam_types_keyboard(subj_id),
    )


@router.callback_query(StateFilter("*"), F.data.startswith("ehw:etype:"))
async def wizard_pick_exam_type(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    etype = callback.data.split(":")[2]
    if etype not in hub_db.EXAM_TYPES:
        await callback.answer("نوع امتحان غير صالح.", show_alert=True)
        return
    await state.update_data(wiz_exam_type=etype)
    await callback.answer()
    await _show(
        callback,
        f"🏷️ نوع الامتحان: <b>{hub_service.exam_label(etype)}</b>\n\nاختر الفرع (نظري أم عملي):",
        _wizard_branch_keyboard(),
    )


@router.callback_query(StateFilter("*"), F.data.startswith("ehw:br:"))
async def wizard_pick_branch_and_dup_check(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    branch = "lab" if callback.data.split(":")[2] == "lab" else "theory"
    data = await state.get_data()
    college_scope = str(data.get("wiz_college") or "excellence")
    year = int(data.get("wiz_year") or 1)
    course = int(data.get("wiz_course") or 1)
    etype = str(data.get("wiz_exam_type") or "mid")
    subj_id = int(data.get("wiz_subject_id") or 0)
    subj_name = str(data.get("wiz_subject_name") or "المادة")
    user_id = callback.from_user.id if callback.from_user else 0

    # Silent atomic bundle creation/lookup
    bundle = await hub_db.get_or_create_bundle(
        db_path=config.database_path,
        college_scope=college_scope,
        academic_year=year,
        course=course,
        exam_type=etype,
        created_by=user_id,
    )
    await state.update_data(
        wiz_branch=branch,
        wiz_bundle_id=int(bundle["id"]),
        wiz_replace_summary_id=None,
    )

    existing = await hub_db.find_existing_summaries(
        db_path=config.database_path,
        college_scope=college_scope,
        subject_id=subj_id,
        exam_type=etype,
        academic_year=year,
        course=course,
        branch=branch,
    )
    await callback.answer()
    if existing:
        lines = [
            f"⚠️ <b>يوجد بالفعل {len(existing)} ملخص مسجّل لـ {html.escape(subj_name)} "
            f"({hub_service.branch_label(branch)} — {hub_service.short_exam_label(etype)}):</b>",
            "━━━━━━━━━━━━━━━━━━━━",
        ]
        for idx, ex in enumerate(existing[:5], 1):
            t_lbl = html.escape(str(ex.get("title") or f"ملخص #{ex['id']}"))
            lines.append(f"{idx}. {t_lbl}")
        lines.append("\nماذا تريد أن تفعل؟")

        latest_id = int(existing[-1]["id"])
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="➕ نشر كملخص إضافي", callback_data="ehw:dup:add")],
                [InlineKeyboardButton(text="🔄 استبدال الملخص السابق", callback_data=f"ehw:dup:rep:{latest_id}")],
                [InlineKeyboardButton(text="‹ رجوع", callback_data=f"ehw:subj:{subj_id}")],
            ]
        )
        await _show(callback, "\n".join(lines), kb)
        return

    await _enter_collector_step3(callback, state, mode="wizard")


@router.callback_query(StateFilter("*"), F.data == "ehw:dup:add")
async def wizard_dup_add_new(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    await state.update_data(wiz_replace_summary_id=None)
    await callback.answer()
    await _enter_collector_step3(callback, state, mode="wizard")


@router.callback_query(StateFilter("*"), F.data.startswith("ehw:dup:rep:"))
async def wizard_dup_replace_existing(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    rep_id = int(callback.data.split(":")[3])
    await state.update_data(wiz_replace_summary_id=rep_id)
    await callback.answer()
    await _enter_collector_step3(callback, state, mode="wizard")


# =====================================================================
# RACE-SAFE MULTI-FILE COLLECTOR (shared by Wizard Step 3 & Manage Replace)
# =====================================================================
async def _debounced_update_collector_status(
    bot: Bot,
    user_id: int,
    chat_id: int,
    state: FSMContext,
) -> None:
    try:
        await asyncio.sleep(_DEBOUNCE_SECONDS)
        async with _collector_locks[user_id]:
            cur_state = await state.get_state()
            if cur_state not in (
                ExamHubStates.wizard_collecting_files.state,
                ExamHubStates.manage_replace_files.state,
            ):
                return
            data = await state.get_data()
            files = list(data.get("collected_files") or [])
            if not files:
                return
            mode = str(data.get("collector_mode") or "wizard")
            summary_id = int(data.get("collector_summary_id") or 0)
            status_msg_id = int(data.get("collector_status_msg_id") or 0)

            file_preview_lines = [
                f"• {idx}. <code>{html.escape((f.get('file_name') or 'Document')[:45])}</code>"
                for idx, f in enumerate(files, 1)
            ]
            text = (
                f"📎 <b>تم استلام {len(files)} ملفات</b> (الحد الأقصى {hub_service.MAX_ALBUM_FILES})\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                + "\n".join(file_preview_lines)
                + "\n\nأرسل المزيد من الملفات أو اضغط <b>«✅ انتهيت — معاينة»</b>:"
            )
            kb = _collector_status_keyboard(mode=mode, summary_id=summary_id)

            if status_msg_id > 0:
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id,
                        message_id=status_msg_id,
                        text=text,
                        reply_markup=kb,
                        parse_mode="HTML",
                    )
                    return
                except TelegramBadRequest as err:
                    if "message is not modified" in str(err).lower():
                        return
                except Exception:
                    pass

            sent = await bot.send_message(
                chat_id=chat_id,
                text=text,
                reply_markup=kb,
                parse_mode="HTML",
            )
            await state.update_data(collector_status_msg_id=int(sent.message_id))
    except asyncio.CancelledError:
        return
    except Exception as exc:
        logger.warning("Debounced collector status update warning: %s", exc)


@router.message(StateFilter(ExamHubStates.wizard_collecting_files, ExamHubStates.manage_replace_files))
async def handle_collector_incoming_message(message: Message, state: FSMContext, bot: Bot) -> None:
    if not _message_admin(message) or not message.from_user:
        return
    user_id = message.from_user.id

    if message.photo and not message.document:
        await message.answer(
            "⚠️ <b>لا يُقبل إرسال الصور المضغوطة (Photo) هنا.</b>\n"
            "يرجى إرسال الملفات كمستند (<b>File / Document</b>) لضمان أعلى جودة وإمكانية جمعها في ألبوم واحد.",
            parse_mode="HTML",
        )
        return

    if not message.document:
        await message.answer(
            "⚠️ يرجى إرسال ملف مستند (PDF / Document) فقط، أو اضغط <b>«✅ انتهيت — معاينة»</b>.",
            parse_mode="HTML",
        )
        return

    async with _collector_locks[user_id]:
        data = await state.get_data()
        files = list(data.get("collected_files") or [])
        if len(files) >= hub_service.MAX_ALBUM_FILES:
            mode = str(data.get("collector_mode") or "wizard")
            summary_id = int(data.get("collector_summary_id") or 0)
            await message.answer(
                f"⚠️ تم الوصول للحد الأقصى ({hub_service.MAX_ALBUM_FILES} ملفات). "
                "اضغط <b>«✅ انتهيت — معاينة»</b> للمتابعة:",
                reply_markup=_collector_status_keyboard(mode=mode, summary_id=summary_id),
                parse_mode="HTML",
            )
            return

        files.append(
            {
                "file_id": message.document.file_id,
                "content_type": "document",
                "file_name": str(message.document.file_name or ""),
            }
        )
        await state.update_data(collected_files=files, collector_chat_id=message.chat.id)

        _cancel_debounce_task(user_id)
        task = asyncio.create_task(
            _debounced_update_collector_status(bot, user_id, message.chat.id, state)
        )
        _collector_debounce_tasks[user_id] = task
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)


@router.callback_query(StateFilter("*"), F.data == "ehw:files_clear")
async def wizard_clear_collected_files(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    if callback.from_user:
        _cancel_debounce_task(callback.from_user.id)
    await state.update_data(collected_files=[], collector_status_msg_id=0)
    await state.set_state(ExamHubStates.wizard_collecting_files)
    await callback.answer("تم تفريغ القائمة 🗑️")
    await _show(
        callback,
        "🗑️ تم تفريغ الملفات المستلمة. أرسل ملفات المستندات (Document) من جديد:",
        InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ إلغاء", callback_data=_callback("home"))]]
        ),
    )


@router.callback_query(StateFilter("*"), F.data == "ehw:files_done")
async def wizard_files_done_prompt_title(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    user_id = callback.from_user.id if callback.from_user else 0
    _cancel_debounce_task(user_id)
    async with _collector_locks[user_id]:
        data = await state.get_data()
        files = list(data.get("collected_files") or [])
    if not files:
        await callback.answer("⚠️ لم ترسل أي ملفات بعد!", show_alert=True)
        return

    subj_name = str(data.get("wiz_subject_name") or "المادة")
    suggested = _suggest_title_from_filename(str(files[0].get("file_name") or ""), subj_name)
    await state.update_data(wiz_suggested_title=suggested)
    await state.set_state(ExamHubStates.wizard_waiting_title)
    await callback.answer()

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ اعتماد الاسم", callback_data="ehw:title_ok")],
            [InlineKeyboardButton(text="❌ إلغاء", callback_data=_callback("home"))],
        ]
    )
    await _show(
        callback,
        f"🏷️ <b>عنوان الملخص ({len(files)} ملفات):</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"• العنوان المقترح: <b>{html.escape(suggested)}</b>\n\n"
        "اضغط <b>«✅ اعتماد الاسم»</b> أو أرسل الآن عنواناً مخصصاً كنص:",
        kb,
    )


@router.callback_query(StateFilter("*"), F.data == "ehw:title_ok")
async def wizard_accept_suggested_title(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    data = await state.get_data()
    suggested = str(data.get("wiz_suggested_title") or data.get("wiz_title") or "ملخص شامل").strip()
    await state.update_data(wiz_title=suggested)
    await callback.answer()
    full_name = callback.from_user.full_name if callback.from_user else ""
    await _render_wizard_preview_step4(callback, state, from_user_full_name=full_name)


@router.message(StateFilter(ExamHubStates.wizard_waiting_title), F.text)
async def wizard_receive_custom_title(message: Message, state: FSMContext) -> None:
    if not _message_admin(message):
        return
    clean_title = " ".join((message.text or "").split()).strip()
    if len(clean_title) < 2:
        await message.answer("⚠️ يرجى إدخال عنوان واضح (حرفين على الأقل).")
        return
    await state.update_data(wiz_title=clean_title[:120])
    full_name = message.from_user.full_name if message.from_user else ""
    await _render_wizard_preview_step4(message, state, from_user_full_name=full_name)


@router.callback_query(StateFilter("*"), F.data == "ehw:edit_title")
async def wizard_edit_title_from_preview(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    await state.set_state(ExamHubStates.wizard_waiting_title)
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="‹ رجوع للمعاينة", callback_data="ehw:title_ok")]]
    )
    await _show(callback, "✏️ أرسل الآن العنوان الجديد للملخص:", kb)


@router.callback_query(StateFilter("*"), F.data == "ehw:edit_pub")
async def wizard_edit_publisher_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    await state.set_state(ExamHubStates.wizard_waiting_publisher)
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🙈 بدون اسم", callback_data="ehw:no_pub")],
            [InlineKeyboardButton(text="‹ رجوع للمعاينة", callback_data="ehw:back_prev")],
        ]
    )
    await _show(
        callback,
        "✍️ <b>تعديل اسم الناشر:</b>\n"
        "أرسل الاسم الظاهر المطلوب (يُزال أي معرف @ أو رابط تلقائياً):",
        kb,
    )


@router.message(StateFilter(ExamHubStates.wizard_waiting_publisher), F.text)
async def wizard_receive_custom_publisher(message: Message, state: FSMContext) -> None:
    if not _message_admin(message):
        return
    sanitized = hub_service.sanitize_publisher_name(message.text or "")
    await state.update_data(wiz_publisher_name=sanitized, wiz_publisher_initialized=True)
    await _render_wizard_preview_step4(message, state)


@router.callback_query(StateFilter("*"), F.data == "ehw:no_pub")
async def wizard_clear_publisher(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    await state.update_data(wiz_publisher_name=None, wiz_publisher_initialized=True)
    await callback.answer("تم اختيار النشر بدون اسم ناشر 🙈")
    await _render_wizard_preview_step4(callback, state)


@router.callback_query(StateFilter("*"), F.data == "ehw:back_prev")
async def wizard_back_to_preview(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    await callback.answer()
    await _render_wizard_preview_step4(callback, state)


@router.callback_query(StateFilter("*"), F.data == "ehw:pub_now")
async def wizard_execute_publish(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _allow_callback(callback):
        return
    user_id = callback.from_user.id if callback.from_user else 0
    if user_id in _publishing_users:
        await callback.answer("⏳ عملية نشر جارية بالفعل...")
        return
    _publishing_users.add(user_id)
    try:
        data = await state.get_data()
        files = list(data.get("collected_files") or [])
        bundle_id = int(data.get("wiz_bundle_id") or 0)
        subject_id = int(data.get("wiz_subject_id") or 0)
        branch = str(data.get("wiz_branch") or "theory")
        title = str(data.get("wiz_title") or "").strip()
        pub_name = data.get("wiz_publisher_name")
        replace_sid = data.get("wiz_replace_summary_id")
        college_scope = str(data.get("wiz_college") or "excellence")
        dept_id = int(data.get("wiz_dept_id") or 0)
        year = int(data.get("wiz_year") or 1)
        course = int(data.get("wiz_course") or 1)

        if not files or not bundle_id or not subject_id:
            await state.clear()
            await callback.answer("انتهت جلسة النشر أو تم التنفيذ مسبقاً.", show_alert=True)
            return

        # Early state clear prevents double-publish even on rapid retries
        _cancel_debounce_task(user_id)
        await state.clear()
        await callback.answer("⏳ جاري النشر في القناة...")

        res = await hub_service.publish_summary_album(
            bot=bot,
            db_path=config.database_path,
            bundle_id=bundle_id,
            subject_id=subject_id,
            files=files,
            branch=branch,
            title=title,
            publisher_name=pub_name,
            replace_summary_id=int(replace_sid) if replace_sid else None,
            created_by=user_id,
            sync_posts=True,
        )
        if dept_id > 0:
            await stats_db.save_admin_summary_scope(
                config.database_path, user_id, college_scope, dept_id, year, course
            )

        rows: list[list[InlineKeyboardButton]] = []
        if res.post_url and hub_service.valid_http_url(res.post_url):
            rows.append([InlineKeyboardButton(text="🔗 فتح الملخص في القناة", url=res.post_url)])
        rows.append([InlineKeyboardButton(text="📝 نشر ملخص آخر", callback_data="ehw:start")])
        rows.append([InlineKeyboardButton(text="🏠 القائمة الرئيسية للملخصات", callback_data=_callback("home"))])

        action_txt = (
            "تم استبدال الملخص في نفس الرسائل بنجاح 🔄"
            if res.replaced_in_place
            else ("تم استبدال الملخص وإعادة نشره بنجاح 🔄" if replace_sid else "تم نشر الملخص في القناة بنجاح 🚀")
        )
        await _show(
            callback,
            f"✅ <b>{action_txt}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"• العنوان: <b>{html.escape(title)}</b>\n"
            f"• عدد الملفات: <b>{len(files)}</b>\n"
            f"• معرف السجل: <code>#{res.summary_id}</code>",
            InlineKeyboardMarkup(inline_keyboard=rows),
        )
    except Exception as exc:
        logger.exception("Wizard publish error: %s", exc)
        await _show(
            callback,
            f"❌ <b>تعذر النشر:</b> {html.escape(str(exc))}",
            _main_exam_hub_keyboard(),
        )
    finally:
        _publishing_users.discard(user_id)


# =====================================================================
# MANAGE SUMMARIES FLOW (prefix: ehm:)
# =====================================================================
async def _render_manage_summary_detail(target: CallbackQuery | Message, summary_id: int) -> None:
    rec = await hub_db.get_exam_summary_by_id(config.database_path, summary_id)
    if not rec:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="‹ رجوع لإدارة الملخصات", callback_data="ehm:menu")]]
        )
        txt = "⚠️ الملخص غير موجود أو تم حذفه."
        if isinstance(target, CallbackQuery):
            await _show(target, txt, kb)
        else:
            await target.answer(txt, reply_markup=kb, parse_mode="HTML")
        return

    files = await hub_db.get_summary_files(config.database_path, summary_id)
    f_count = len(files) if files else (1 if str(rec.get("file_id") or "").strip() else 0)
    pub_disp = html.escape(str(rec.get("publisher_name"))) if rec.get("publisher_name") else "بدون اسم"
    etype = str(rec.get("exam_type") or "mid")
    br_lbl = hub_service.branch_label(str(rec.get("branch") or "theory"))
    col_scope = str(rec.get("college_scope") or rec.get("bundle_scope_mode") or "excellence")

    text = (
        "📄 <b>بطاقة إدارة الملخص:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"• الكلية: <b>{html.escape(hub_service.college_label(col_scope))}</b>\n"
        f"• القسم: <b>{html.escape(str(rec.get('department_name') or ''))}</b>\n"
        f"• المادة: <b>{html.escape(str(rec.get('subject_name') or ''))} ({br_lbl})</b>\n"
        f"• النوع: <b>{hub_service.exam_label(etype)}</b>\n"
        f"• العنوان: <b>{html.escape(str(rec.get('title') or ''))}</b>\n"
        f"• عدد الملفات: <b>{f_count}</b>\n"
        f"• اسم الناشر: <b>{pub_disp}</b>\n"
        f"• معرف السجل: <code>#{summary_id}</code>"
    )

    rows: list[list[InlineKeyboardButton]] = []
    post_url = str(rec.get("post_url") or "").strip()
    if hub_service.valid_http_url(post_url):
        rows.append([InlineKeyboardButton(text="🔗 فتح الملخص في القناة", url=post_url)])
    rows.extend(
        [
            [InlineKeyboardButton(text="✏️ تعديل العنوان / الكابشن", callback_data=f"ehm:ed_title:{summary_id}")],
            [InlineKeyboardButton(text="✍️ تعديل اسم الناشر", callback_data=f"ehm:ed_pub:{summary_id}")],
            [InlineKeyboardButton(text="🔄 استبدال الملفات", callback_data=f"ehm:rep_files:{summary_id}")],
            [InlineKeyboardButton(text="🗑️ حذف الملخص نهائياً", callback_data=f"ehm:del_ask:{summary_id}")],
            [
                InlineKeyboardButton(
                    text="‹ رجوع لملخصات المادة",
                    callback_data=f"ehm:subj:{int(rec['subject_id'])}",
                )
            ],
            [InlineKeyboardButton(text="🏠 الرئيسية", callback_data=_callback("home"))],
        ]
    )
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    if isinstance(target, CallbackQuery):
        await _show(target, text, kb)
    else:
        await target.answer(text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)


@router.callback_query(StateFilter("*"), F.data == "ehm:menu")
async def manage_summaries_menu(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    await state.clear()
    await callback.answer()
    colleges = await hub_db.get_colleges_with_published_summaries(config.database_path)
    if not colleges:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📝 نشر ملخص جديد", callback_data="ehw:start")],
                [InlineKeyboardButton(text="‹ رجوع", callback_data=_callback("home"))],
            ]
        )
        await _show(callback, "📭 <b>لا توجد ملخصات منشورة حالياً.</b>", kb)
        return

    rows = [
        [
            InlineKeyboardButton(
                text=f"🏛️ {c['label']} ({c['count']})",
                callback_data=f"ehm:col:{c['college_scope']}",
            )
        ]
        for c in colleges
    ]
    rows.append([InlineKeyboardButton(text="‹ رجوع", callback_data=_callback("home"))])
    await _show(
        callback,
        "📂 <b>إدارة الملخصات المنشورة:</b>\nاختر الكلية:",
        InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(StateFilter("*"), F.data.startswith("ehm:col:"))
async def manage_pick_college(callback: CallbackQuery) -> None:
    if not await _allow_callback(callback):
        return
    col = callback.data.split(":")[2]
    depts = await hub_db.get_departments_with_published_summaries(config.database_path, col)
    await callback.answer()
    rows = [
        [InlineKeyboardButton(text=f"🏛️ {d['name']} ({d['count']})", callback_data=f"ehm:dept:{d['id']}")]
        for d in depts
    ]
    rows.append([InlineKeyboardButton(text="‹ رجوع للكليات", callback_data="ehm:menu")])
    await _show(
        callback,
        f"📂 <b>{html.escape(hub_service.college_label(col))}</b>\nاختر القسم:",
        InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(StateFilter("*"), F.data.startswith("ehm:dept:"))
async def manage_pick_dept(callback: CallbackQuery) -> None:
    if not await _allow_callback(callback):
        return
    dept_id = int(callback.data.split(":")[2])
    sums = await hub_db.list_published_summaries(config.database_path, department_id=dept_id)
    await callback.answer()
    by_subj: dict[int, dict] = {}
    for s in sums:
        sid = int(s["subject_id"])
        if sid not in by_subj:
            by_subj[sid] = {"id": sid, "name": str(s["subject_name"]), "count": 0}
        by_subj[sid]["count"] += 1

    rows = [
        [InlineKeyboardButton(text=f"📘 {item['name']} ({item['count']})", callback_data=f"ehm:subj:{item['id']}")]
        for item in sorted(by_subj.values(), key=lambda x: x["name"].lower())
    ]
    rows.append([InlineKeyboardButton(text="‹ رجوع", callback_data="ehm:menu")])
    await _show(
        callback,
        "📂 <b>اختر المادة لعرض وإدارة ملخصاتها:</b>",
        InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(StateFilter("*"), F.data.startswith("ehm:subj:"))
async def manage_pick_subject(callback: CallbackQuery) -> None:
    if not await _allow_callback(callback):
        return
    subj_id = int(callback.data.split(":")[2])
    sums = await hub_db.list_published_summaries(config.database_path, subject_id=subj_id)
    await callback.answer()
    if not sums:
        await _show(
            callback,
            "📭 لا توجد ملخصات منشورة لهذه المادة.",
            InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="‹ رجوع", callback_data="ehm:menu")]]
            ),
        )
        return
    rows = []
    for s in sums:
        br_lbl = hub_service.branch_label(str(s.get("branch") or "theory"))
        et_lbl = hub_service.short_exam_label(str(s.get("exam_type") or "mid"))
        t_lbl = str(s.get("title") or f"ملخص #{s['id']}")[:32]
        rows.append(
            [InlineKeyboardButton(text=f"📄 [{et_lbl}|{br_lbl}] {t_lbl}", callback_data=f"ehm:view:{s['id']}")]
        )
    rows.append([InlineKeyboardButton(text="‹ رجوع للمواد", callback_data=f"ehm:dept:{int(sums[0]['department_id'])}")])
    await _show(
        callback,
        f"📂 <b>ملخصات {html.escape(str(sums[0]['subject_name']))}:</b>\nاختر ملخصاً لإدارته:",
        InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(StateFilter("*"), F.data.startswith("ehm:view:"))
async def manage_view_summary(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    if callback.from_user:
        _cancel_debounce_task(callback.from_user.id)
    await state.clear()
    summary_id = int(callback.data.split(":")[2])
    await callback.answer()
    await _render_manage_summary_detail(callback, summary_id)


@router.callback_query(StateFilter("*"), F.data.startswith("ehm:ed_title:"))
async def manage_edit_title_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    summary_id = int(callback.data.split(":")[2])
    await state.set_state(ExamHubStates.manage_edit_title)
    await state.update_data(manage_summary_id=summary_id)
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ إلغاء", callback_data=f"ehm:view:{summary_id}")]]
    )
    await _show(
        callback,
        "✏️ <b>تعديل العنوان / الكابشن:</b>\n"
        "أرسل العنوان الجديد للملخص (سيُحدَّث الكابشن في القناة مع الحفاظ على اسم الناشر كما هو):",
        kb,
    )


@router.message(StateFilter(ExamHubStates.manage_edit_title), F.text)
async def manage_edit_title_save(message: Message, state: FSMContext, bot: Bot) -> None:
    if not _message_admin(message):
        return
    data = await state.get_data()
    summary_id = int(data.get("manage_summary_id") or 0)
    new_title = " ".join((message.text or "").split()).strip()
    if not summary_id or len(new_title) < 2:
        await message.answer("⚠️ يرجى إدخال عنوان واضح (حرفين على الأقل).")
        return
    await state.clear()
    await hub_service.edit_summary_caption_and_sync(
        bot=bot,
        db_path=config.database_path,
        summary_id=summary_id,
        new_title=new_title[:120],
    )
    await message.answer("✅ <b>تم تحديث العنوان ومزامنة الكابشن بنجاح!</b>", parse_mode="HTML")
    await _render_manage_summary_detail(message, summary_id)


@router.callback_query(StateFilter("*"), F.data.startswith("ehm:ed_pub:"))
async def manage_edit_publisher_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    summary_id = int(callback.data.split(":")[2])
    await state.set_state(ExamHubStates.manage_edit_publisher)
    await state.update_data(manage_summary_id=summary_id)
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🙈 إزالة اسم الناشر", callback_data=f"ehm:clr_pub:{summary_id}")],
            [InlineKeyboardButton(text="❌ إلغاء", callback_data=f"ehm:view:{summary_id}")],
        ]
    )
    await _show(
        callback,
        "✍️ <b>تعديل اسم الناشر:</b>\n"
        "أرسل الاسم الجديد (أو اضغط «إزالة اسم الناشر»):",
        kb,
    )


@router.callback_query(StateFilter("*"), F.data.startswith("ehm:clr_pub:"))
async def manage_clear_publisher(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _allow_callback(callback):
        return
    summary_id = int(callback.data.split(":")[2])
    await state.clear()
    await callback.answer("تمت إزالة اسم الناشر 🙈")
    await hub_service.edit_summary_caption_and_sync(
        bot=bot,
        db_path=config.database_path,
        summary_id=summary_id,
        publisher_name=None,
    )
    await _render_manage_summary_detail(callback, summary_id)


@router.message(StateFilter(ExamHubStates.manage_edit_publisher), F.text)
async def manage_edit_publisher_save(message: Message, state: FSMContext, bot: Bot) -> None:
    if not _message_admin(message):
        return
    data = await state.get_data()
    summary_id = int(data.get("manage_summary_id") or 0)
    if not summary_id:
        await state.clear()
        return
    await state.clear()
    await hub_service.edit_summary_caption_and_sync(
        bot=bot,
        db_path=config.database_path,
        summary_id=summary_id,
        publisher_name=message.text or "",
    )
    await message.answer("✅ <b>تم تحديث اسم الناشر ومزامنة الكابشن بنجاح!</b>", parse_mode="HTML")
    await _render_manage_summary_detail(message, summary_id)


@router.callback_query(StateFilter("*"), F.data.startswith("ehm:rep_files:"))
async def manage_replace_files_start(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    summary_id = int(callback.data.split(":")[2])
    await callback.answer()
    await _enter_collector_step3(callback, state, mode="manage_replace", summary_id=summary_id)


@router.callback_query(StateFilter("*"), F.data.startswith("ehm:rep_clear:"))
async def manage_replace_files_clear(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    summary_id = int(callback.data.split(":")[2])
    if callback.from_user:
        _cancel_debounce_task(callback.from_user.id)
    await state.update_data(collected_files=[], collector_status_msg_id=0)
    await state.set_state(ExamHubStates.manage_replace_files)
    await callback.answer("تم تفريغ القائمة 🗑️")
    await _show(
        callback,
        "🗑️ تم تفريغ الملفات. أرسل ملفات المستندات الجديدة:",
        InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ إلغاء", callback_data=f"ehm:view:{summary_id}")]]
        ),
    )


@router.callback_query(StateFilter("*"), F.data.startswith("ehm:rep_done:"))
async def manage_replace_files_execute(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _allow_callback(callback):
        return
    user_id = callback.from_user.id if callback.from_user else 0
    if user_id in _publishing_users:
        await callback.answer("⏳ عملية استبدال جارية بالفعل...")
        return
    _publishing_users.add(user_id)
    try:
        summary_id = int(callback.data.split(":")[2])
        _cancel_debounce_task(user_id)
        async with _collector_locks[user_id]:
            data = await state.get_data()
            files = list(data.get("collected_files") or [])
        if not files:
            await callback.answer("⚠️ لم ترسل أي ملفات بعد!", show_alert=True)
            return
        rec = await hub_db.get_exam_summary_by_id(config.database_path, summary_id)
        if not rec:
            await state.clear()
            await callback.answer("الملخص غير موجود.", show_alert=True)
            return
        await state.clear()
        await callback.answer("⏳ جاري استبدال الملفات في القناة...")
        res = await hub_service.publish_summary_album(
            bot=bot,
            db_path=config.database_path,
            bundle_id=int(rec["bundle_id"]),
            subject_id=int(rec["subject_id"]),
            files=files,
            branch=str(rec.get("branch") or "theory"),
            title=str(rec.get("title") or ""),
            publisher_name=hub_db._UNSET,
            replace_summary_id=summary_id,
            created_by=user_id,
            sync_posts=True,
        )
        mode_note = "بنفس الرسائل (تم حفظ الرابط)" if res.replaced_in_place else "بحذف القديم وإعادة النشر"
        if callback.message:
            await callback.message.answer(
                f"✅ <b>تم استبدال ملفات الملخص بنجاح ({mode_note})!</b>",
                parse_mode="HTML",
            )
        await _render_manage_summary_detail(callback, summary_id)
    except Exception as exc:
        logger.exception("Manage replace files error: %s", exc)
        await _show(callback, f"❌ <b>تعذر الاستبدال:</b> {html.escape(str(exc))}", _main_exam_hub_keyboard())
    finally:
        _publishing_users.discard(user_id)


@router.callback_query(StateFilter("*"), F.data.startswith("ehm:del_ask:"))
async def manage_delete_summary_ask(callback: CallbackQuery) -> None:
    if not await _allow_callback(callback):
        return
    summary_id = int(callback.data.split(":")[2])
    rec = await hub_db.get_exam_summary_by_id(config.database_path, summary_id)
    if not rec:
        await callback.answer("الملخص غير موجود.", show_alert=True)
        return
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⚠️ نعم، احذف الملخص وكل ملفاته نهائياً", callback_data=f"ehm:del_yes:{summary_id}")],
            [InlineKeyboardButton(text="‹ تراجع", callback_data=f"ehm:view:{summary_id}")],
        ]
    )
    await _show(
        callback,
        "⚠️ <b>تأكيد حذف الملخص نهائياً:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"• العنوان: <b>{html.escape(str(rec.get('title') or ''))}</b>\n"
        "• سيتم حذف جميع رسائل الألبوم من القناة الرئيسية وقناة المكتبة وتحديث الفهارس.",
        kb,
    )


@router.callback_query(StateFilter("*"), F.data.startswith("ehm:del_yes:"))
async def manage_delete_summary_confirm(callback: CallbackQuery, bot: Bot) -> None:
    if not await _allow_callback(callback):
        return
    summary_id = int(callback.data.split(":")[2])
    await callback.answer("⏳ جاري الحذف النظيف...")
    await hub_service.delete_summary_and_sync(bot, config.database_path, summary_id, sync_after=True)
    await _show(
        callback,
        "✅ <b>تم حذف الملخص وجميع ملفاته من القنوات والنظام بنجاح.</b>",
        _main_exam_hub_keyboard(),
    )


# =====================================================================
# ADVANCED / LEGACY BUNDLE & BANK HANDLERS (preserved cleanly)
# =====================================================================
@router.callback_query(StateFilter("*"), F.data.startswith("eh:"))
async def handle_all_eh_nav_callbacks(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _allow_callback(callback):
        return
    await hub_db.init_exam_hub_schema(config.database_path)
    nav = _parse_eh(callback.data or "")
    action = nav["action"]
    bundle_id = nav["bundle_id"]
    year = nav["year"]
    course = nav["course"]
    exam_type = nav["exam_type"]

    if action == "noop":
        await callback.answer()
        return

    if action == "home":
        if callback.from_user:
            _cancel_debounce_task(callback.from_user.id)
        await state.clear()
        await callback.answer()
        await _show(callback, HUB_TITLE, _main_exam_hub_keyboard())
        return

    if action == "adv":
        if callback.from_user:
            _cancel_debounce_task(callback.from_user.id)
        await state.clear()
        await callback.answer()
        await _show(callback, ADV_TITLE, _advanced_hub_keyboard())
        return

    if action == "new":
        await state.clear()
        await callback.answer()
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="• كلية التميز (5 أقسام)", callback_data="eh_col:excellence")],
                [InlineKeyboardButton(text="🤖 كلية الذكاء الاصطناعي (3 أقسام)", callback_data="eh_col:ai")],
                [InlineKeyboardButton(text="‹ رجوع", callback_data=_callback("adv"))],
            ]
        )
        await _show(
            callback,
            "➕ <b>إنشاء حزمة ملخصات جديدة:</b>\n\n1️⃣ اختر الكلية أولاً (كل كلية لها رسالتها وصورة جدولها المستقلة):",
            kb,
        )
        return

    if action == "new_exam":
        data = await state.get_data()
        scope_mode = str(data.get("scope_mode") or "excellence")
        chosen_exam = exam_type if exam_type in hub_db.EXAM_TYPES else "mid"
        await state.update_data(exam_type=chosen_exam)
        await callback.answer()
        await _show(
            callback,
            f"• <b>{hub_service.college_label(scope_mode)} — {hub_service.short_exam_label(chosen_exam)}</b>\n\n3️⃣ اختر المرحلة الدراسية:",
            years_keyboard([1, 2, 3, 4], action="new_year", exam_type=chosen_exam),
        )
        return

    if action == "new_year":
        data = await state.get_data()
        chosen_exam = exam_type if exam_type in hub_db.EXAM_TYPES else str(data.get("exam_type") or "mid")
        if chosen_exam not in hub_db.EXAM_TYPES:
            chosen_exam = "mid"
        await state.update_data(academic_year=year, exam_type=chosen_exam)
        await callback.answer()
        await _show(
            callback,
            f"• <b>{hub_service.year_label(year)}</b>\n\n4️⃣ اختر الكورس الدراسي:",
            courses_keyboard([1, 2], action="new_course", year=year, exam_type=chosen_exam),
        )
        return

    if action == "new_course":
        data = await state.get_data()
        scope_mode = str(data.get("scope_mode") or "excellence")
        saved_exam = exam_type if exam_type in hub_db.EXAM_TYPES else str(data.get("exam_type") or "mid")
        if saved_exam not in hub_db.EXAM_TYPES:
            saved_exam = "mid"
        existing = await hub_db.get_active_bundle_by_college(
            config.database_path, scope_mode, year, course, saved_exam
        )
        if existing:
            await state.clear()
            await callback.answer("هذه الحزمة موجودة بالفعل؛ تم فتح لوحة إدارتها.")
            await _show(callback, hub_service.render_bundle_admin_details(existing), bundle_menu_keyboard(existing))
            return
        await state.update_data(
            academic_year=year, course=course, exam_type=saved_exam, mode="create", bundle_id=0
        )
        await state.set_state(ExamHubStates.waiting_schedule_image)
        await callback.answer()
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="⏭️ تخطي الصورة وإنشاء الحزمة كمسودة", callback_data="eh_create_nophoto")],
                [InlineKeyboardButton(text="❌ إلغاء", callback_data=_callback("adv"))],
            ]
        )
        await _show(
            callback,
            f"🖼️ <b>5️⃣ إرفاق صورة جدول {hub_service.short_exam_label(saved_exam)} — {hub_service.college_label(scope_mode)}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "• <b>أرسل الآن صورة جدول الامتحانات</b> الخاصة بهذه الكلية.\n"
            "• أو اضغط <b>«تخطي الصورة»</b> لإضافتها لاحقاً.\n"
            "<i>(ملاحظة: ستُحفظ الحزمة كمسودة ولن تُنشر في القناة إلا عندما تضغط بنفسك على زر النشر).</i>",
            kb,
        )
        return

    if action in {"list", "del_hub"}:
        await state.clear()
        bundles = await hub_db.list_bundles(config.database_path, active_only=True)
        await callback.answer()
        if not bundles:
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="➕ إنشاء حزمة ملخصات جديدة", callback_data=_callback("new"))],
                    [InlineKeyboardButton(text="‹ رجوع", callback_data=_callback("adv"))],
                ]
            )
            await _show(
                callback,
                "📦 <b>لا توجد حزم ملخصات مسجلة حالياً.</b>\nاضغط على الزر أدناه لإنشاء حزمة جديدة لكلية التميز أو كلية الذكاء الاصطناعي:",
                kb,
            )
            return
        select_action = "del_bundle_ask" if action == "del_hub" else "bundle"
        title = (
            "🗑️ <b>اختر الحزمة التي تريد حذفها نهائياً:</b>"
            if action == "del_hub"
            else "📦 <b>اختر الحزمة لإدارتها أو إضافة مواد وملخصات إليها:</b>"
        )
        await _show(callback, title, bundles_keyboard(bundles, select_action=select_action))
        return

    if action == "bundle":
        await state.clear()
        bundle = await hub_db.get_bundle(config.database_path, bundle_id)
        if not bundle:
            await callback.answer("الحزمة غير موجودة.", show_alert=True)
            return
        await callback.answer()
        await _show(callback, hub_service.render_bundle_admin_details(bundle), bundle_menu_keyboard(bundle))
        return

    if action == "preview":
        await state.clear()
        bundle = await hub_db.get_bundle(config.database_path, bundle_id)
        if not bundle:
            await callback.answer("الحزمة غير موجودة.", show_alert=True)
            return
        structured = await hub_db.get_bundle_structured_data(config.database_path, bundle_id)
        preview_html = hub_service.render_bundle_structured_post(bundle, structured)
        await callback.answer("تم عرض المعاينة 👁️")
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🚀 اعتماد ونشر / تحديث بالقناة الآن", callback_data=_callback("sync", bundle_id=bundle_id))],
                [InlineKeyboardButton(text="‹ رجوع للوحة الحزمة", callback_data=_callback("bundle", bundle_id=bundle_id))],
            ]
        )
        await _show(
            callback,
            "👁️ <b>معاينة رسالة الحزمة كما ستظهر في القناة:</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n\n" + preview_html,
            kb,
        )
        return

    if action == "sync":
        user_id = callback.from_user.id if callback.from_user else 0
        if user_id in _publishing_users:
            await callback.answer("⏳ عملية نشر/تحديث جارية بالفعل...")
            return
        _publishing_users.add(user_id)
        try:
            await state.clear()
            await callback.answer("⏳ جاري النشر والتحديث في القناة...")
            res = await hub_service.sync_bundle_unified_post(
                bot, config.database_path, bundle_id, allow_initial_publish=True
            )
            bundle = await hub_db.get_bundle(config.database_path, bundle_id)
            if not bundle:
                return
            if res.caption_synced:
                await hub_service.sync_exam_bank_post(bot, config.database_path)
                msg = (
                    "✅ <b>تم نشر/تحديث رسالة الحزمة في القناة بنجاح وتحديث روابط الكابشنات!</b>\n\n"
                    + hub_service.render_bundle_admin_details(bundle)
                )
            else:
                msg = f"⚠️ <b>تعذر النشر:</b> {html.escape(res.warning)}\n\n" + hub_service.render_bundle_admin_details(
                    bundle
                )
            await _show(callback, msg, bundle_menu_keyboard(bundle))
        finally:
            _publishing_users.discard(user_id)
        return

    if action == "replace":
        bundle = await hub_db.get_bundle(config.database_path, bundle_id)
        if not bundle:
            await callback.answer("الحزمة غير موجودة.", show_alert=True)
            return
        await state.clear()
        await state.update_data(mode="replace", bundle_id=bundle_id)
        await state.set_state(ExamHubStates.waiting_schedule_image)
        await callback.answer()
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🗑️ إزالة صورة الجدول الحالية", callback_data=f"eh_rm_sched:{bundle_id}")],
                [InlineKeyboardButton(text="‹ رجوع للحزمة", callback_data=_callback("bundle", bundle_id=bundle_id))],
            ]
        )
        await _show(
            callback,
            "🖼️ <b>إرفاق / تحديث صورة جدول الامتحان:</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "أرسل الآن صورة الجدول الجديدة (كصورة Photo أو مستند):",
            kb,
        )
        return

    if action == "add_bundle":
        bundle = await hub_db.get_bundle(config.database_path, bundle_id)
        if not bundle:
            await callback.answer("الحزمة غير موجودة.", show_alert=True)
            return
        scope_mode = str(bundle.get("scope_mode") or "excellence")
        depts = await hub_db.get_college_departments(config.database_path, scope_mode)
        await state.clear()
        await state.update_data(
            bundle_id=bundle_id,
            scope_mode=scope_mode,
            year=int(bundle["academic_year"]),
            course=int(bundle["course"]),
        )
        await callback.answer()
        rows = []
        for d in depts:
            rows.append([InlineKeyboardButton(text=f"• {d['name']}", callback_data=f"eh_pickdept:{bundle_id}:{d['id']}")])
        rows.append([InlineKeyboardButton(text="‹ رجوع للحزمة", callback_data=_callback("bundle", bundle_id=bundle_id))])
        await _show(
            callback,
            f"➕ <b>إضافة مادة / ملخص في حزمة ({hub_service.college_label(scope_mode)}):</b>\n\n"
            "1️⃣ اختر القسم الأساسي للمادة (ستتمكن في الخطوة التالية من مشاركتها مع أقسام أخرى إن كانت مشتركة):",
            InlineKeyboardMarkup(inline_keyboard=rows),
        )
        return

    if action == "del_sum_list":
        await state.clear()
        await _render_manage_summaries_list(callback, bundle_id)
        return

    if action == "del_bundle_ask":
        await state.clear()
        bundle = await hub_db.get_bundle(config.database_path, bundle_id)
        if not bundle:
            await callback.answer("الحزمة غير موجودة.", show_alert=True)
            return
        await callback.answer()
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="⚠️ نعم، احذف الحزمة ومنشوراتها نهائياً", callback_data=f"eh_delbundle_yes:{bundle_id}")],
                [InlineKeyboardButton(text="‹ تراجع والعودة", callback_data=_callback("bundle", bundle_id=bundle_id))],
            ]
        )
        await _show(
            callback,
            "⚠️ <b>تأكيد الحذف النهائي للحزمة:</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"هل أنت متأكد من حذف <b>{html.escape(bundle['title'])}</b>؟\n"
            "• سيتم مسح رسالة الحزمة وصورة الجدول وملخصاتها من القناة ومن قاعدة البيانات نهائياً دون نشر أي رسالة بعدها.",
            kb,
        )
        return

    await callback.answer()


@router.callback_query(StateFilter("*"), F.data.startswith("eh_col:"))
async def choose_college_for_bundle(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    scope_mode = callback.data.split(":")[1]
    await state.clear()
    await state.update_data(scope_mode=scope_mode)
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🟢 امتحان المد (Mid)", callback_data=_callback("new_exam", exam_type="mid")),
                InlineKeyboardButton(text="🔴 امتحان الفاينل (Final)", callback_data=_callback("new_exam", exam_type="final")),
            ],
            [
                InlineKeyboardButton(text="🟣 امتحان كويز (Quiz)", callback_data=_callback("new_exam", exam_type="quiz")),
                InlineKeyboardButton(text="🔵 ملخص مراجعة (Review)", callback_data=_callback("new_exam", exam_type="review")),
            ],
            [InlineKeyboardButton(text="‹ رجوع", callback_data=_callback("new"))],
        ]
    )
    await _show(callback, f"• <b>{hub_service.college_label(scope_mode)}</b>\n\n2️⃣ اختر نوع الامتحان:", kb)


@router.callback_query(StateFilter("*"), F.data == "eh_create_nophoto")
async def create_bundle_without_photo(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    data = await state.get_data()
    bundle = await hub_service.create_draft_college_bundle(
        db_path=config.database_path,
        scope_mode=str(data.get("scope_mode") or "excellence"),
        academic_year=int(data.get("academic_year") or 1),
        course=int(data.get("course") or 1),
        exam_type=str(data.get("exam_type") or "mid"),
        photo_file_id="",
        created_by=callback.from_user.id if callback.from_user else 0,
    )
    await state.clear()
    await callback.answer("تم إنشاء الحزمة كمسودة ✅")
    await _show(
        callback,
        "✅ <b>تم إنشاء الحزمة كمسودة (لم تُنشر بالقناة بعد).</b>\n"
        "أضف المواد والملخصات التي تريدها ثم اضغط <b>«🚀 اعتماد ونشر الحزمة في القناة الآن»</b>:\n\n"
        + hub_service.render_bundle_admin_details(bundle),
        bundle_menu_keyboard(bundle),
    )


@router.callback_query(StateFilter("*"), F.data.startswith("eh_rm_sched:"))
async def remove_schedule_photo(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    bundle_id = int(callback.data.split(":")[1])
    await hub_db.update_bundle_schedule(config.database_path, bundle_id, "")
    await state.clear()
    bundle = await hub_db.get_bundle(config.database_path, bundle_id)
    await callback.answer("تمت إزالة صورة الجدول ✅")
    if bundle:
        await _show(callback, hub_service.render_bundle_admin_details(bundle), bundle_menu_keyboard(bundle))


@router.message(StateFilter(ExamHubStates.waiting_schedule_image))
async def receive_schedule_image(message: Message, state: FSMContext) -> None:
    if not _message_admin(message):
        return
    fid, ctype = _extract_media(message)
    if not fid or ctype not in {"photo", "document"}:
        await message.answer("⚠️ يرجى إرسال صورة جدول الامتحانات (صورة أو ملف)، أو اضغط زر التخطي/الرجوع.")
        return
    data = await state.get_data()
    mode = str(data.get("mode") or "create")
    if mode == "replace":
        bundle_id = int(data.get("bundle_id") or 0)
        await hub_db.update_bundle_schedule(config.database_path, bundle_id, fid)
        bundle = await hub_db.get_bundle(config.database_path, bundle_id)
        await state.clear()
        if bundle:
            await message.answer(
                "✅ <b>تم حفظ صورة جدول الامتحان في الحزمة بنجاح!</b>\n"
                "اضغط على زر النشر/التحديث لاعتمادها في القناة:\n\n"
                + hub_service.render_bundle_admin_details(bundle),
                reply_markup=bundle_menu_keyboard(bundle),
                parse_mode="HTML",
            )
        return

    bundle = await hub_service.create_draft_college_bundle(
        db_path=config.database_path,
        scope_mode=str(data.get("scope_mode") or "excellence"),
        academic_year=int(data.get("academic_year") or 1),
        course=int(data.get("course") or 1),
        exam_type=str(data.get("exam_type") or "mid"),
        photo_file_id=fid,
        created_by=message.from_user.id if message.from_user else 0,
    )
    await state.clear()
    await message.answer(
        "✅ <b>تم حفظ صورة الجدول وإنشاء الحزمة كمسودة!</b>\n"
        "أضف المواد والملخصات الآن، وعند الانتهاء اضغط <b>«🚀 اعتماد ونشر الحزمة في القناة الآن»</b>:\n\n"
        + hub_service.render_bundle_admin_details(bundle),
        reply_markup=bundle_menu_keyboard(bundle),
        parse_mode="HTML",
    )


@router.callback_query(StateFilter("*"), F.data.startswith("eh_pickdept:"))
async def pick_dept_for_summary(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    _, b_str, d_str = callback.data.split(":")
    bundle_id, dept_id = int(b_str), int(d_str)
    bundle = await hub_db.get_bundle(config.database_path, bundle_id)
    if not bundle:
        await callback.answer("الحزمة غير موجودة.", show_alert=True)
        return
    scope_mode = str(bundle.get("scope_mode") or "excellence")
    subjs = await hub_db.get_scope_subjects(
        config.database_path, dept_id, int(bundle["academic_year"]), int(bundle["course"]), college_scope=scope_mode
    )
    await state.set_state(None)
    await state.update_data(bundle_id=bundle_id, primary_dept_id=dept_id)
    await callback.answer()
    rows = []
    for s in subjs:
        rows.append([InlineKeyboardButton(text=f"• {s['name']}", callback_data=f"eh_picksubj:{bundle_id}:{s['id']}")])
    rows.append([InlineKeyboardButton(text="➕ إضافة مادة جديدة لهذا القسم", callback_data=f"eh_newsubj:{bundle_id}:{dept_id}")])
    rows.append([InlineKeyboardButton(text="‹ رجوع للأقسام", callback_data=_callback("add_bundle", bundle_id=bundle_id))])
    await _show(
        callback,
        "2️⃣ <b>اختر المادة الدراسية المراد إضافتها للحزمة:</b>",
        InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(StateFilter("*"), F.data.startswith("eh_newsubj:"))
async def prompt_new_subject_in_bundle(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    _, b_str, d_str = callback.data.split(":")
    bundle_id, dept_id = int(b_str), int(d_str)
    await state.update_data(bundle_id=bundle_id, primary_dept_id=dept_id)
    await state.set_state(ExamHubStates.waiting_new_subject_name)
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="‹ إلغاء", callback_data=f"eh_pickdept:{bundle_id}:{dept_id}")]]
    )
    await _show(callback, "✍️ <b>أرسل الآن اسم المادة الجديدة لإضافتها:</b>", kb)


@router.message(StateFilter(ExamHubStates.waiting_new_subject_name))
async def save_new_subject_in_bundle(message: Message, state: FSMContext) -> None:
    if not _message_admin(message):
        return
    subj_name = (message.text or "").strip()
    if not subj_name:
        await message.answer("⚠️ يرجى إرسال اسم المادة كنص.")
        return
    data = await state.get_data()
    bundle_id = int(data.get("bundle_id") or 0)
    dept_id = int(data.get("primary_dept_id") or 0)
    bundle = await hub_db.get_bundle(config.database_path, bundle_id)
    if not bundle:
        await state.clear()
        return
    subj = await hub_db.get_or_create_subject_for_dept(
        config.database_path, dept_id, int(bundle["academic_year"]), int(bundle["course"]), subj_name
    )
    if not subj:
        await message.answer("⚠️ تعذر إنشاء المادة.")
        return
    await state.set_state(None)
    await state.update_data(primary_subject_id=int(subj["id"]), shared_dept_ids=[dept_id])
    kb = await _build_shared_depts_keyboard(bundle_id, int(subj["id"]), dept_id, [dept_id])
    await message.answer(
        f"✅ تم اختيار المادة: <b>{html.escape(subj['name'])}</b>\n\n"
        "3️⃣ <b>هل هذه المادة مشتركة مع أقسام أخرى في نفس الكلية؟</b>\n"
        "• اضغط على الأقسام المشتركة لتحديدها (☑️)، أو اضغط <b>«متابعة»</b> مباشرة إذا كانت لقسم واحد:",
        reply_markup=kb,
        parse_mode="HTML",
    )


async def _build_shared_depts_keyboard(
    bundle_id: int, primary_subj_id: int, primary_dept_id: int, selected_depts: list[int]
) -> InlineKeyboardMarkup:
    bundle = await hub_db.get_bundle(config.database_path, bundle_id)
    scope_mode = str((bundle or {}).get("scope_mode") or "excellence")
    depts = await hub_db.get_college_departments(config.database_path, scope_mode)
    sel_set = set(selected_depts)
    rows = []
    for d in depts:
        did = int(d["id"])
        if did == primary_dept_id:
            rows.append([InlineKeyboardButton(text=f"• {d['name']} (القسم الأساسي)", callback_data=_callback("noop"))])
        else:
            mark = "☑️" if did in sel_set else "⬜"
            rows.append([InlineKeyboardButton(text=f"{mark} {d['name']}", callback_data=f"eh_shdept:{did}")])
    rows.append([InlineKeyboardButton(text=f"✅ متابعة ({len(sel_set)} قسم محدد)", callback_data="eh_shdone")])
    rows.append([InlineKeyboardButton(text="‹ رجوع للمواد", callback_data=f"eh_pickdept:{bundle_id}:{primary_dept_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(StateFilter("*"), F.data.startswith("eh_picksubj:"))
async def pick_subject_for_summary(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    _, b_str, s_str = callback.data.split(":")
    bundle_id, subj_id = int(b_str), int(s_str)
    subj = await hub_db.get_subject(config.database_path, subj_id)
    if not subj:
        await callback.answer("المادة غير موجودة.", show_alert=True)
        return
    dept_id = int(subj["department_id"])
    await state.set_state(None)
    await state.update_data(
        bundle_id=bundle_id, primary_subject_id=subj_id, primary_dept_id=dept_id, shared_dept_ids=[dept_id]
    )
    await callback.answer()
    kb = await _build_shared_depts_keyboard(bundle_id, subj_id, dept_id, [dept_id])
    await _show(
        callback,
        f"• المادة: <b>{html.escape(subj['name'])}</b>\n\n"
        "3️⃣ <b>مشاركة الملخص لأكثر من قسم (اختياري):</b>\n"
        "إذا كانت هذه المادة مشتركة مع أقسام أخرى في نفس الكلية، حددها الآن ليتم إدراج الملخص تحتها جميعاً وذكر الأقسام في الكابشن:",
        kb,
    )


@router.callback_query(StateFilter("*"), F.data.startswith("eh_shdept:"))
async def toggle_shared_dept_for_summary(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    did = int(callback.data.split(":")[1])
    data = await state.get_data()
    bundle_id = int(data.get("bundle_id") or 0)
    primary_subj_id = int(data.get("primary_subject_id") or 0)
    primary_dept_id = int(data.get("primary_dept_id") or 0)
    selected = list(data.get("shared_dept_ids") or [primary_dept_id])
    if did in selected and did != primary_dept_id:
        selected.remove(did)
    elif did not in selected:
        selected.append(did)
    await state.update_data(shared_dept_ids=selected)
    await callback.answer()
    kb = await _build_shared_depts_keyboard(bundle_id, primary_subj_id, primary_dept_id, selected)
    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=kb)
        except Exception:
            pass


@router.callback_query(StateFilter("*"), F.data == "eh_shdone")
async def confirm_shared_depts_choose_branch(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    data = await state.get_data()
    bundle_id = int(data.get("bundle_id") or 0)
    primary_subj_id = int(data.get("primary_subject_id") or 0)
    await state.set_state(None)
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📘 نظري (Theory)", callback_data="eh_br:theory"),
                InlineKeyboardButton(text="📗 عملي (Lab)", callback_data="eh_br:lab"),
            ],
            [InlineKeyboardButton(text="‹ رجوع", callback_data=f"eh_picksubj:{bundle_id}:{primary_subj_id}")],
        ]
    )
    await _show(callback, "4️⃣ <b>اختر فرع الملخص (نظري أم عملي):</b>", kb)


@router.callback_query(StateFilter("*"), F.data.startswith("eh_br:"))
async def choose_summary_branch(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    branch = callback.data.split(":")[1]
    data = await state.get_data()
    primary_subj_id = int(data.get("primary_subject_id") or 0)
    await state.set_state(None)
    await state.update_data(branch=branch)
    indiv_list = await hub_db.get_branch_lecture_summaries(config.database_path, primary_subj_id, branch)
    indiv_cnt = len(indiv_list)
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"✅ نعم، أرفق الملخصات الفردية باقتباس مطوي ({indiv_cnt} ملخص)", callback_data="eh_indiv:1")],
            [InlineKeyboardButton(text="❌ لا، بدون ملخصات فردية (الملخص الشامل فقط)", callback_data="eh_indiv:0")],
            [InlineKeyboardButton(text="‹ رجوع", callback_data="eh_shdone")],
        ]
    )
    await _show(
        callback,
        f"5️⃣ <b>إرفاق ملخصات المحاضرات الفردية (اقتباس مطوي):</b>\n"
        f"• تم العثور في الأرشيف على <b>{indiv_cnt}</b> ملخص فردي لهذا الفرع.\n"
        "• هل تريد إظهار روابط الملخصات الفردية داخل اقتباس مطوي تحت الملخص الشامل؟",
        kb,
    )


@router.callback_query(StateFilter("*"), F.data.startswith("eh_indiv:"))
async def choose_include_individual(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    inc = int(callback.data.split(":")[1])
    await state.update_data(include_individual=inc, cover_file_id="")
    await state.set_state(ExamHubStates.waiting_summary_cover)
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⏭️ تخطي صورة الواجهة (بدون صورة)", callback_data="eh_skip_cover")],
            [InlineKeyboardButton(text="📂 الاكتفاء بالملخصات الفردية فقط (بدون ملف شامل)", callback_data="eh_only_indiv")],
            [InlineKeyboardButton(text="‹ رجوع", callback_data="eh_shdone")],
        ]
    )
    await _show(
        callback,
        "6️⃣ <b>صورة واجهة الملخص الشامل (اختياري):</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "• إذا كان لديك <b>صورة واجهة (Cover)</b> لملف الملخص الشامل، أرسلها الآن.\n"
        "• أو اضغط <b>«⏭️ تخطي صورة الواجهة»</b> لرفع ملف الملخص الشامل مباشرة.\n"
        "• أو اضغط <b>«📂 الاكتفاء بالملخصات الفردية فقط»</b> إذا لم يكن هناك ملف شامل.",
        kb,
    )


async def _resolve_target_subject_ids(bundle_id: int, primary_subj_id: int, shared_dept_ids: list[int]) -> list[int]:
    bundle = await hub_db.get_bundle(config.database_path, bundle_id)
    primary_subj = await hub_db.get_subject(config.database_path, primary_subj_id)
    if not bundle or not primary_subj:
        return [primary_subj_id]
    year_num, course_num = int(bundle["academic_year"]), int(bundle["course"])
    sids = [primary_subj_id]
    for did in shared_dept_ids:
        if int(did) == int(primary_subj["department_id"]):
            continue
        peer = await hub_db.get_or_create_subject_for_dept(
            config.database_path, int(did), year_num, course_num, str(primary_subj["name"])
        )
        if peer and int(peer["id"]) not in sids:
            sids.append(int(peer["id"]))
    return sids


@router.callback_query(StateFilter("*"), F.data == "eh_only_indiv")
async def save_only_individual_summaries(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _allow_callback(callback):
        return
    data = await state.get_data()
    bundle_id = int(data.get("bundle_id") or 0)
    primary_subj_id = int(data.get("primary_subject_id") or 0)
    shared_depts = list(data.get("shared_dept_ids") or [])
    branch = str(data.get("branch") or "theory")
    target_sids = await _resolve_target_subject_ids(bundle_id, primary_subj_id, shared_depts)
    await hub_service.toggle_subject_individual_summaries(
        bot=bot,
        db_path=config.database_path,
        bundle_id=bundle_id,
        target_subject_ids=target_sids,
        branch=branch,
        enable=True,
        created_by=callback.from_user.id if callback.from_user else 0,
    )
    await state.clear()
    bundle = await hub_db.get_bundle(config.database_path, bundle_id)
    await callback.answer("تمت إضافة المادة وملخصاتها الفردية للحزمة ✅")
    if bundle:
        await _show(
            callback,
            "✅ <b>تمت إضافة المادة مع ملخصاتها الفردية المطوية في الحزمة!</b>\n"
            "عندما تنتهي من ترتيب جميع المواد، اضغط <b>«🚀 اعتماد ونشر / تحديث الحزمة بالقناة»</b>:\n\n"
            + hub_service.render_bundle_admin_details(bundle),
            bundle_menu_keyboard(bundle),
        )


@router.callback_query(StateFilter("*"), F.data == "eh_skip_cover")
async def skip_summary_cover(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback):
        return
    data = await state.get_data()
    bundle_id = int(data.get("bundle_id") or 0)
    await state.update_data(cover_file_id="")
    await state.set_state(ExamHubStates.waiting_exam_summary)
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📂 الاكتفاء بالملخصات الفردية فقط (بدون ملف شامل)", callback_data="eh_only_indiv")],
            [InlineKeyboardButton(text="‹ رجوع للحزمة", callback_data=_callback("bundle", bundle_id=bundle_id))],
        ]
    )
    await _show(
        callback,
        "7️⃣ <b>أرسل الآن ملف الملخص الشامل:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "• أرسل الملف مباشرة (PDF، مستند، صورة، فيديو، صوت).\n"
        "• أو أرسل رابط منشور جاهز في القناة (<code>https://t.me/...</code>).",
        kb,
    )


@router.message(StateFilter(ExamHubStates.waiting_summary_cover))
async def receive_summary_cover(message: Message, state: FSMContext) -> None:
    if not _message_admin(message):
        return
    if not message.photo:
        await message.answer("⚠️ يرجى إرسال صورة الواجهة كصورة (Photo)، أو اضغط «تخطي صورة الواجهة».")
        return
    data = await state.get_data()
    bundle_id = int(data.get("bundle_id") or 0)
    await state.update_data(cover_file_id=message.photo[-1].file_id)
    await state.set_state(ExamHubStates.waiting_exam_summary)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="‹ إلغاء والرجوع للحزمة", callback_data=_callback("bundle", bundle_id=bundle_id))],
        ]
    )
    await message.answer(
        "✅ <b>تم استلام صورة الواجهة بنجاح!</b>\n\n"
        "7️⃣ <b>أرسل الآن ملف الملخص الشامل</b> (PDF أو مستند أو فيديو) ليتم نشره مع الواجهة:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.message(StateFilter(ExamHubStates.waiting_exam_summary))
async def receive_comprehensive_summary_file(message: Message, state: FSMContext, bot: Bot) -> None:
    if not _message_admin(message):
        return
    data = await state.get_data()
    bundle_id = int(data.get("bundle_id") or 0)
    primary_subj_id = int(data.get("primary_subject_id") or 0)
    shared_depts = list(data.get("shared_dept_ids") or [])
    branch = str(data.get("branch") or "theory")
    inc_indiv = int(data.get("include_individual") or 0)
    cover_fid = str(data.get("cover_file_id") or "")

    fid, ctype = _extract_media(message)
    ready_url = hub_service.extract_first_url(message.text or "") if not fid else ""
    if not fid and not ready_url:
        await message.answer("⚠️ يرجى إرسال ملف الملخص الشامل أو رابط منشور صحيح من تيليجرام.")
        return

    await state.update_data(
        temp_file_id=fid,
        temp_content_type=ctype,
        temp_ready_url=ready_url,
    )

    subj = await hub_db.get_subject(config.database_path, primary_subj_id)
    s_name = str(subj.get("name") or "المادة") if subj else "المادة"
    br_lbl = "عملي" if branch == "lab" else "نظري"
    has_cov = "مرفقة 🖼️" if cover_fid else "بدون واجهة"
    ind_lbl = "مفعلة (اقتباس مطوي) 📂" if inc_indiv else "معطلة ❌"

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💾 حفظ كمسودة في الحزمة (نشر لاحقاً مع الحزمة)", callback_data="eh_file_act:draft")],
            [InlineKeyboardButton(text="🚀 نشر الملف في القناة فوراً الآن", callback_data="eh_file_act:publish")],
            [InlineKeyboardButton(text="❌ إلغاء وتراجع", callback_data=_callback("bundle", bundle_id=bundle_id))],
        ]
    )

    await message.answer(
        "📋 <b>مراجعة وتأكيد إضافة الملخص الشامل:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"• المادة: <b>{html.escape(s_name)} ({br_lbl})</b>\n"
        f"• الأقسام المحددة: <b>{len(shared_depts)} قسم</b>\n"
        f"• صورة الواجهة: <b>{has_cov}</b>\n"
        f"• الملخصات الفردية: <b>{ind_lbl}</b>\n\n"
        "⚠️ <b>اختر الإجراء الذي تريده:</b>\n"
        "• <b>حفظ كمسودة:</b> يُحفظ الملف بالحزمة دون إرسال أي رسالة للقناة الآن (يُنشر بالقناة فقط عندما تضغط بنفسك على نشر الحزمة).\n"
        "• <b>نشر فوراً:</b> يتم إرسال الملف للقناة بالحال وتثبيت رابطه.",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(StateFilter("*"), F.data.startswith("eh_file_act:"))
async def process_comprehensive_file_action(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _allow_callback(callback):
        return
    user_id = callback.from_user.id if callback.from_user else 0
    if user_id in _publishing_users:
        await callback.answer("⏳ عملية نشر جارية بالفعل...")
        return
    _publishing_users.add(user_id)
    try:
        action_type = callback.data.split(":")[1]
        data = await state.get_data()
        bundle_id = int(data.get("bundle_id") or 0)
        primary_subj_id = int(data.get("primary_subject_id") or 0)
        shared_depts = list(data.get("shared_dept_ids") or [])
        branch = str(data.get("branch") or "theory")
        inc_indiv = int(data.get("include_individual") or 0)
        cover_fid = str(data.get("cover_file_id") or "")
        fid = str(data.get("temp_file_id") or "")
        ctype = str(data.get("temp_content_type") or "document")
        ready_url = str(data.get("temp_ready_url") or "")

        if not bundle_id or not primary_subj_id or (not fid and not ready_url):
            await state.clear()
            await callback.answer("انتهت جلسة الملف أو تم تنفيذه مسبقاً.", show_alert=True)
            return

        target_sids = await _resolve_target_subject_ids(bundle_id, primary_subj_id, shared_depts)

        if action_type == "draft":
            await state.clear()
            await hub_service.save_summary_as_draft_v2(
                db_path=config.database_path,
                bundle_id=bundle_id,
                primary_subject_id=primary_subj_id,
                target_subject_ids=target_sids,
                branch=branch,
                file_id=fid,
                content_type=ctype,
                cover_file_id=cover_fid,
                ready_link=ready_url,
                include_individual=inc_indiv,
                created_by=user_id,
            )
            bundle = await hub_db.get_bundle(config.database_path, bundle_id)
            await callback.answer("تم الحفظ كمسودة بنجاح ✅")
            if bundle:
                await _show(
                    callback,
                    "✅ <b>تم حفظ الملخص كمسودة داخل الحزمة بنجاح!</b>\n"
                    "• <b>لم يتم نشر أي شيء في القناة.</b>\n"
                    "• سيتم نشر ملف الملخص بالقناة تلقائياً فور ضغطك على <b>«🚀 اعتماد ونشر / تحديث رسالة الحزمة بالقناة الآن»</b>:\n\n"
                    + hub_service.render_bundle_admin_details(bundle),
                    bundle_menu_keyboard(bundle),
                )
            return

        if action_type == "publish":
            await state.clear()
            await callback.answer("⏳ جاري النشر في القناة الآن...")
            files_list = [{"file_id": fid, "content_type": ctype}] if fid else []
            try:
                await hub_service.publish_comprehensive_summary_v2(
                    bot=bot,
                    db_path=config.database_path,
                    bundle_id=bundle_id,
                    primary_subject_id=primary_subj_id,
                    target_subject_ids=target_sids,
                    branch=branch,
                    files=files_list,
                    cover_file_id=cover_fid,
                    ready_link=ready_url,
                    include_individual=inc_indiv,
                    created_by=user_id,
                )
            except Exception as e:
                if callback.message:
                    await callback.message.answer(f"❌ حدث خطأ أثناء النشر: {html.escape(str(e))}")
                return
            bundle = await hub_db.get_bundle(config.database_path, bundle_id)
            if bundle:
                await _show(
                    callback,
                    "🚀 <b>تم نشر ملف الملخص الشامل في القناة وتثبيته بالحزمة بنجاح!</b>\n\n"
                    + hub_service.render_bundle_admin_details(bundle),
                    bundle_menu_keyboard(bundle),
                )
            return
    finally:
        _publishing_users.discard(user_id)


async def _render_manage_summaries_list(callback: CallbackQuery, bundle_id: int) -> None:
    sums = await hub_db.get_bundle_summaries(config.database_path, bundle_id)
    if not sums:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="➕ إضافة مادة / ملخص للحزمة", callback_data=_callback("add_bundle", bundle_id=bundle_id))],
                [InlineKeyboardButton(text="‹ رجوع للحزمة", callback_data=_callback("bundle", bundle_id=bundle_id))],
            ]
        )
        await _show(callback, "📭 <b>لا توجد مواد مضافة في هذه الحزمة حتى الآن.</b>", kb)
        return

    rows = []
    for s in sums:
        sid = int(s["id"])
        br_lbl = "عملي" if str(s.get("branch")) == "lab" else "نظري"
        indiv_on = int(s.get("include_individual") or 0) == 1
        indiv_icon = "📂 مطوي: مفعل" if indiv_on else "📂 مطوي: معطل"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🗑️ حذف: {s['subject_name']} ({br_lbl}) - {s['department_name']}",
                    callback_data=f"eh_delsum:{bundle_id}:{sid}",
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🔄 تبديل ({indiv_icon}) — {s['subject_name']} ({br_lbl})",
                    callback_data=f"eh_togindiv:{bundle_id}:{sid}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="‹ رجوع للوحة الحزمة", callback_data=_callback("bundle", bundle_id=bundle_id))])
    await _show(
        callback,
        "📋 <b>إدارة المواد والملخصات المضافة في هذه الحزمة:</b>\n"
        "• اضغط <b>🗑️ حذف</b> لمسح الملخص من الحزمة والقناة نهائياً.\n"
        "• اضغط <b>🔄 تبديل</b> لتفعيل أو إخفاء الاقتباس المطوي للملخصات الفردية:",
        InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(StateFilter("*"), F.data.startswith("eh_togindiv:"))
async def toggle_existing_summary_indiv(callback: CallbackQuery) -> None:
    if not await _allow_callback(callback):
        return
    _, b_str, s_str = callback.data.split(":")
    bundle_id, summary_id = int(b_str), int(s_str)
    rec = await hub_db.get_exam_summary_by_id(config.database_path, summary_id)
    if not rec:
        await callback.answer("السجل غير موجود.", show_alert=True)
        return
    new_val = 0 if int(rec.get("include_individual") or 0) else 1
    await hub_db.update_exam_summary(config.database_path, summary_id, include_individual=new_val)
    await callback.answer("تم تحديث حالة الملخصات الفردية ✅ (اضغط تحديث الحزمة لاعتمادها بالقناة)")
    await _render_manage_summaries_list(callback, bundle_id)


@router.callback_query(StateFilter("*"), F.data.startswith("eh_delsum:"))
async def delete_single_summary_from_bundle(callback: CallbackQuery, bot: Bot) -> None:
    if not await _allow_callback(callback):
        return
    _, b_str, s_str = callback.data.split(":")
    bundle_id, summary_id = int(b_str), int(s_str)
    await hub_service.delete_summary_and_sync(bot, config.database_path, summary_id, sync_after=False)
    await callback.answer("تم حذف الملخص نهائياً ✅")
    await _render_manage_summaries_list(callback, bundle_id)


@router.callback_query(StateFilter("*"), F.data.startswith("eh_delbundle_yes:"))
async def confirm_delete_bundle_permanently(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _allow_callback(callback):
        return
    await state.clear()
    bundle_id = int(callback.data.split(":")[1])
    await callback.answer("⏳ جاري الحذف النهائي...")
    await hub_service.delete_bundle_and_sync(bot, config.database_path, bundle_id)
    bundles = await hub_db.list_bundles(config.database_path, active_only=True)
    if bundles:
        await _show(
            callback,
            "✅ <b>تم حذف الحزمة نهائياً من القناة والنظام.</b>\n\n📦 الحزم المتبقية:",
            bundles_keyboard(bundles),
        )
    else:
        await _show(
            callback,
            "✅ <b>تم حذف الحزمة نهائياً من القناة والنظام.</b>\n\n" + HUB_TITLE,
            _main_exam_hub_keyboard(),
        )


@router.callback_query(StateFilter("*"), F.data == "eh_bank:menu")
async def show_bank_hub_menu(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _allow_callback(callback):
        return
    await state.clear()
    await callback.answer()

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="👁️ معاينة شكل رسالة البنك الآن", callback_data="eh_bank:preview")],
            [InlineKeyboardButton(text="🔄 تحديث الرسالة بالقناة الآن فوراً", callback_data="eh_bank:sync_now")],
            [InlineKeyboardButton(text="‹ رجوع للأدوات المتقدمة", callback_data=_callback("adv"))],
        ]
    )

    await _show(
        callback,
        "📂 <b>إدارة بنك الملخصات الموحد:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "• يعرض الكليات والمراحل والكورسات التي تحتوي على ملخصات منشورة فقط (Zero-Empty-State).\n"
        "• كلية التميز معزولة تماماً عن كلية الذكاء الاصطناعي.",
        kb,
    )


@router.callback_query(StateFilter("*"), F.data == "eh_bank:preview")
async def preview_bank_hub_post(callback: CallbackQuery) -> None:
    if not await _allow_callback(callback):
        return
    await callback.answer()
    bundles = await hub_db.get_all_published_bundles(config.database_path, only_with_summaries=True)
    text = hub_service.render_unified_bank_post(bundles)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔄 تحديث الرسالة بالقناة الآن", callback_data="eh_bank:sync_now")],
            [InlineKeyboardButton(text="‹ رجوع", callback_data="eh_bank:menu")],
        ]
    )
    await _show(callback, "📋 <b>معاينة رسالة بنك الملخصات الحالية:</b>\n━━━━━━━━━━━━━━━━━━━━\n\n" + text, kb)


@router.callback_query(StateFilter("*"), F.data == "eh_bank:sync_now")
async def force_sync_bank_post(callback: CallbackQuery, bot: Bot) -> None:
    if not await _allow_callback(callback):
        return
    user_id = callback.from_user.id if callback.from_user else 0
    if user_id in _publishing_users:
        await callback.answer("⏳ عملية تحديث جارية بالفعل...")
        return
    _publishing_users.add(user_id)
    try:
        success = await hub_service.sync_exam_bank_post(bot, config.database_path)
        if success:
            await callback.answer("✅ تم تحديث رسالة بنك الملخصات بالقناة بنجاح!", show_alert=True)
        else:
            await callback.answer("⚠️ حدث خطأ أثناء التحديث، تأكد من صلاحيات البوت في القناة.", show_alert=True)
    finally:
        _publishing_users.discard(user_id)
