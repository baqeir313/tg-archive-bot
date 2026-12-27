import html
import logging
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import config, is_admin
from database import exam_hub as hub_db
from bot.keyboards.exam_hub import (
    ExamHubNav, back_home_keyboard, bundle_menu_keyboard, bundles_keyboard,
    courses_keyboard, exam_type_keyboard, hub_home_keyboard, years_keyboard, _callback,
)
from bot.keyboards.navigation import AdminNav
from bot.services import exam_hub as hub_service
from bot.states.exam_hub_states import ExamHubStates

logger = logging.getLogger(__name__)
router = Router(name="admin_exam_hub_router")
_publishing_users: set[int] = set()

HUB_TITLE = (
    "• <b>إدارة حزم وملخصات المد والفاينل</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "• <b>كلية التميز (5 أقسام)</b> مستقلة تماماً عن <b>كلية الذكاء الاصطناعي (3 أقسام)</b>.\n"
    "• لا يتم نشر أي حزمة أو إضافة أي مادة إلا باختيارك وإذنك الصريح.\n"
    "• يمكنك مشاركة الملخص الشامل لأكثر من قسم، وإرفاق صورة واجهة، وتحديد إظهار الملخصات الفردية باقتباس مطوي."
)

async def initialize_exam_hub(bot: Bot | None = None) -> None:
    await hub_db.init_exam_hub_schema(config.database_path)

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
        await callback.message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True)
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e).lower():
            await callback.message.answer(text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True)

def _extract_media(message: Message) -> tuple[str, str]:
    if message.document: return message.document.file_id, "document"
    if message.photo: return message.photo[-1].file_id, "photo"
    if message.video: return message.video.file_id, "video"
    if message.audio: return message.audio.file_id, "audio"
    if message.voice: return message.voice.file_id, "voice"
    return "", ""

def _parse_eh(data: str) -> dict:
    parts = (data or "").split(":")
    def _int(idx: int) -> int:
        if len(parts) > idx and parts[idx].lstrip("-").isdigit():
            return int(parts[idx])
        return 0
    exam_t = parts[6] if len(parts) > 6 and parts[6] not in ("", "x", "0") else "mid"
    return {
        "action": parts[1] if len(parts) > 1 else "",
        "bundle_id": _int(2),
        "dept_id": _int(3),
        "year": _int(4),
        "course": _int(5),
        "subject_id": _int(6) if len(parts) <= 6 else _int(5),
        "exam_type": exam_t,
        "page": _int(7),
    }

@router.message(StateFilter("*"), Command("exam_hub", "summaries_hub", "hub"))
async def command_exam_hub(message: Message, state: FSMContext) -> None:
    if not _message_admin(message): return
    await hub_db.init_exam_hub_schema(config.database_path)
    await state.clear()
    await message.answer(HUB_TITLE, reply_markup=hub_home_keyboard(), parse_mode="HTML")

@router.callback_query(StateFilter("*"), AdminNav.filter(F.action == "exam_hub"))
async def exam_hub_from_admin_panel(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback): return
    await hub_db.init_exam_hub_schema(config.database_path)
    await state.clear()
    await callback.answer()
    await _show(callback, HUB_TITLE, hub_home_keyboard())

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
        await state.clear()
        await callback.answer()
        await _show(callback, HUB_TITLE, hub_home_keyboard())
        return

    if action == "new":
        await state.clear()
        await callback.answer()
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="• كلية التميز (5 أقسام)", callback_data="eh_col:excellence")],
            [InlineKeyboardButton(text="🤖 كلية الذكاء الاصطناعي (3 أقسام)", callback_data="eh_col:ai")],
            [InlineKeyboardButton(text="‹ رجوع", callback_data=_callback("home"))],
        ])
        await _show(callback, "➕ <b>إنشاء حزمة ملخصات جديدة:</b>\n\n1️⃣ اختر الكلية أولاً (كل كلية لها رسالتها وصورة جدولها المستقلة):", kb)
        return

    if action == "new_exam":
        data = await state.get_data()
        scope_mode = str(data.get("scope_mode") or "excellence")
        await state.update_data(exam_type=exam_type)
        await callback.answer()
        await _show(
            callback,
            f"• <b>{hub_service.college_label(scope_mode)} — {hub_service.short_exam_label(exam_type)}</b>\n\n3️⃣ اختر المرحلة الدراسية:",
            years_keyboard([1, 2, 3, 4], action="new_year", exam_type=exam_type),
        )
        return

    if action == "new_year":
        await state.update_data(academic_year=year, exam_type=exam_type)
        await callback.answer()
        await _show(
            callback,
            f"• <b>{hub_service.year_label(year)}</b>\n\n4️⃣ اختر الكورس الدراسي:",
            courses_keyboard([1, 2], action="new_course", year=year, exam_type=exam_type),
        )
        return

    if action == "new_course":
        data = await state.get_data()
        scope_mode = str(data.get("scope_mode") or "excellence")
        saved_exam = str(data.get("exam_type") or exam_type or "mid")
        existing = await hub_db.get_active_bundle_by_college(config.database_path, scope_mode, year, course, saved_exam)
        if existing:
            await state.clear()
            await callback.answer("هذه الحزمة موجودة بالفعل؛ تم فتح لوحة إدارتها.")
            await _show(callback, hub_service.render_bundle_admin_details(existing), bundle_menu_keyboard(existing))
            return
        await state.update_data(academic_year=year, course=course, exam_type=saved_exam, mode="create", bundle_id=0)
        await state.set_state(ExamHubStates.waiting_schedule_image)
        await callback.answer()
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⏭️ تخطي الصورة وإنشاء الحزمة كمسودة", callback_data="eh_create_nophoto")],
            [InlineKeyboardButton(text="❌ إلغاء", callback_data=_callback("home"))],
        ])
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
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="➕ إنشاء حزمة ملخصات جديدة", callback_data=_callback("new"))],
                [InlineKeyboardButton(text="‹ رجوع", callback_data=_callback("home"))],
            ])
            await _show(callback, "📦 <b>لا توجد حزم ملخصات مسجلة حالياً.</b>\nاضغط على الزر أدناه لإنشاء حزمة جديدة لكلية التميز أو كلية الذكاء الاصطناعي:", kb)
            return
        select_action = "del_bundle_ask" if action == "del_hub" else "bundle"
        title = "🗑️ <b>اختر الحزمة التي تريد حذفها نهائياً:</b>" if action == "del_hub" else "📦 <b>اختر الحزمة لإدارتها أو إضافة مواد وملخصات إليها:</b>"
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
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🚀 اعتماد ونشر / تحديث بالقناة الآن", callback_data=_callback("sync", bundle_id=bundle_id))],
            [InlineKeyboardButton(text="‹ رجوع للوحة الحزمة", callback_data=_callback("bundle", bundle_id=bundle_id))],
        ])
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
            res = await hub_service.sync_bundle_unified_post(bot, config.database_path, bundle_id, allow_initial_publish=True)
            bundle = await hub_db.get_bundle(config.database_path, bundle_id)
            if not bundle:
                return
            if res.caption_synced:
                msg = "✅ <b>تم نشر/تحديث رسالة الحزمة في القناة بنجاح وتحديث روابط الكابشنات!</b>\n\n" + hub_service.render_bundle_admin_details(bundle)
            else:
                msg = f"⚠️ <b>تعذر النشر:</b> {html.escape(res.warning)}\n\n" + hub_service.render_bundle_admin_details(bundle)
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
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🗑️ إزالة صورة الجدول الحالية", callback_data=f"eh_rm_sched:{bundle_id}")],
            [InlineKeyboardButton(text="‹ رجوع للحزمة", callback_data=_callback("bundle", bundle_id=bundle_id))],
        ])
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
        await state.update_data(bundle_id=bundle_id, scope_mode=scope_mode, year=int(bundle["academic_year"]), course=int(bundle["course"]))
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
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⚠️ نعم، احذف الحزمة ومنشوراتها نهائياً", callback_data=f"eh_delbundle_yes:{bundle_id}")],
            [InlineKeyboardButton(text="‹ تراجع والعودة", callback_data=_callback("bundle", bundle_id=bundle_id))],
        ])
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
    if not await _allow_callback(callback): return
    scope_mode = callback.data.split(":")[1]
    await state.clear()
    await state.update_data(scope_mode=scope_mode)
    await callback.answer()
    await _show(callback, f"• <b>{hub_service.college_label(scope_mode)}</b>\n\n2️⃣ اختر نوع الامتحان:", exam_type_keyboard())

@router.callback_query(StateFilter("*"), F.data == "eh_create_nophoto")
async def create_bundle_without_photo(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback): return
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
    if not await _allow_callback(callback): return
    bundle_id = int(callback.data.split(":")[1])
    await hub_db.update_bundle_schedule(config.database_path, bundle_id, "")
    await state.clear()
    bundle = await hub_db.get_bundle(config.database_path, bundle_id)
    await callback.answer("تمت إزالة صورة الجدول ✅")
    if bundle:
        await _show(callback, hub_service.render_bundle_admin_details(bundle), bundle_menu_keyboard(bundle))

@router.message(StateFilter(ExamHubStates.waiting_schedule_image))
async def receive_schedule_image(message: Message, state: FSMContext) -> None:
    if not _message_admin(message): return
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
    if not await _allow_callback(callback): return
    _, b_str, d_str = callback.data.split(":")
    bundle_id, dept_id = int(b_str), int(d_str)
    bundle = await hub_db.get_bundle(config.database_path, bundle_id)
    if not bundle:
        await callback.answer("الحزمة غير موجودة.", show_alert=True)
        return
    subjs = await hub_db.get_scope_subjects(config.database_path, dept_id, int(bundle["academic_year"]), int(bundle["course"]))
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
    if not await _allow_callback(callback): return
    _, b_str, d_str = callback.data.split(":")
    bundle_id, dept_id = int(b_str), int(d_str)
    await state.update_data(bundle_id=bundle_id, primary_dept_id=dept_id)
    await state.set_state(ExamHubStates.waiting_new_subject_name)
    await callback.answer()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="‹ إلغاء", callback_data=f"eh_pickdept:{bundle_id}:{dept_id}")],
    ])
    await _show(callback, "✍️ <b>أرسل الآن اسم المادة الجديدة لإضافتها:</b>", kb)

@router.message(StateFilter(ExamHubStates.waiting_new_subject_name))
async def save_new_subject_in_bundle(message: Message, state: FSMContext) -> None:
    if not _message_admin(message): return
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
    subj = await hub_db.get_or_create_subject_for_dept(config.database_path, dept_id, int(bundle["academic_year"]), int(bundle["course"]), subj_name)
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

async def _build_shared_depts_keyboard(bundle_id: int, primary_subj_id: int, primary_dept_id: int, selected_depts: list[int]) -> InlineKeyboardMarkup:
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
    if not await _allow_callback(callback): return
    _, b_str, s_str = callback.data.split(":")
    bundle_id, subj_id = int(b_str), int(s_str)
    subj = await hub_db.get_subject(config.database_path, subj_id)
    if not subj:
        await callback.answer("المادة غير موجودة.", show_alert=True)
        return
    dept_id = int(subj["department_id"])
    await state.set_state(None)
    await state.update_data(bundle_id=bundle_id, primary_subject_id=subj_id, primary_dept_id=dept_id, shared_dept_ids=[dept_id])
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
    if not await _allow_callback(callback): return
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
    if not await _allow_callback(callback): return
    data = await state.get_data()
    bundle_id = int(data.get("bundle_id") or 0)
    primary_subj_id = int(data.get("primary_subject_id") or 0)
    await state.set_state(None)
    await callback.answer()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📘 نظري (Theory)", callback_data="eh_br:theory"),
            InlineKeyboardButton(text="📗 عملي (Lab)", callback_data="eh_br:lab"),
        ],
        [InlineKeyboardButton(text="‹ رجوع", callback_data=f"eh_picksubj:{bundle_id}:{primary_subj_id}")],
    ])
    await _show(callback, "4️⃣ <b>اختر فرع الملخص (نظري أم عملي):</b>", kb)

@router.callback_query(StateFilter("*"), F.data.startswith("eh_br:"))
async def choose_summary_branch(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback): return
    branch = callback.data.split(":")[1]
    data = await state.get_data()
    primary_subj_id = int(data.get("primary_subject_id") or 0)
    await state.set_state(None)
    await state.update_data(branch=branch)
    indiv_list = await hub_db.get_branch_lecture_summaries(config.database_path, primary_subj_id, branch)
    indiv_cnt = len(indiv_list)
    await callback.answer()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"✅ نعم، أرفق الملخصات الفردية باقتباس مطوي ({indiv_cnt} ملخص)", callback_data="eh_indiv:1")],
        [InlineKeyboardButton(text="❌ لا، بدون ملخصات فردية (الملخص الشامل فقط)", callback_data="eh_indiv:0")],
        [InlineKeyboardButton(text="‹ رجوع", callback_data="eh_shdone")],
    ])
    await _show(
        callback,
        f"5️⃣ <b>إرفاق ملخصات المحاضرات الفردية (اقتباس مطوي):</b>\n"
        f"• تم العثور في الأرشيف على <b>{indiv_cnt}</b> ملخص فردي لهذا الفرع.\n"
        "• هل تريد إظهار روابط الملخصات الفردية داخل اقتباس مطوي تحت الملخص الشامل؟",
        kb,
    )

@router.callback_query(StateFilter("*"), F.data.startswith("eh_indiv:"))
async def choose_include_individual(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _allow_callback(callback): return
    inc = int(callback.data.split(":")[1])
    await state.update_data(include_individual=inc, cover_file_id="")
    await state.set_state(ExamHubStates.waiting_summary_cover)
    await callback.answer()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏭️ تخطي صورة الواجهة (بدون صورة)", callback_data="eh_skip_cover")],
        [InlineKeyboardButton(text="📂 الاكتفاء بالملخصات الفردية فقط (بدون ملف شامل)", callback_data="eh_only_indiv")],
        [InlineKeyboardButton(text="‹ رجوع", callback_data="eh_shdone")],
    ])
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
        peer = await hub_db.get_or_create_subject_for_dept(config.database_path, int(did), year_num, course_num, str(primary_subj["name"]))
        if peer and int(peer["id"]) not in sids:
            sids.append(int(peer["id"]))
    return sids

@router.callback_query(StateFilter("*"), F.data == "eh_only_indiv")
async def save_only_individual_summaries(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _allow_callback(callback): return
    data = await state.get_data()
    bundle_id = int(data.get("bundle_id") or 0)
    primary_subj_id = int(data.get("primary_subject_id") or 0)
    shared_depts = list(data.get("shared_dept_ids") or [])
    branch = str(data.get("branch") or "theory")
    target_sids = await _resolve_target_subject_ids(bundle_id, primary_subj_id, shared_depts)
    await hub_service.toggle_subject_individual_summaries(
        bot=bot, db_path=config.database_path, bundle_id=bundle_id,
        target_subject_ids=target_sids, branch=branch, enable=True,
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
    if not await _allow_callback(callback): return
    data = await state.get_data()
    bundle_id = int(data.get("bundle_id") or 0)
    await state.update_data(cover_file_id="")
    await state.set_state(ExamHubStates.waiting_exam_summary)
    await callback.answer()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📂 الاكتفاء بالملخصات الفردية فقط (بدون ملف شامل)", callback_data="eh_only_indiv")],
        [InlineKeyboardButton(text="‹ رجوع للحزمة", callback_data=_callback("bundle", bundle_id=bundle_id))],
    ])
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
    if not _message_admin(message): return
    if not message.photo:
        await message.answer("⚠️ يرجى إرسال صورة الواجهة كصورة (Photo)، أو اضغط «تخطي صورة الواجهة».")
        return
    data = await state.get_data()
    bundle_id = int(data.get("bundle_id") or 0)
    await state.update_data(cover_file_id=message.photo[-1].file_id)
    await state.set_state(ExamHubStates.waiting_exam_summary)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="‹ إلغاء والرجوع للحزمة", callback_data=_callback("bundle", bundle_id=bundle_id))],
    ])
    await message.answer(
        "✅ <b>تم استلام صورة الواجهة بنجاح!</b>\n\n"
        "7️⃣ <b>أرسل الآن ملف الملخص الشامل</b> (PDF أو مستند أو فيديو) ليتم نشره مع الواجهة:",
        reply_markup=kb,
        parse_mode="HTML",
    )

@router.message(StateFilter(ExamHubStates.waiting_exam_summary))
async def receive_comprehensive_summary_file(message: Message, state: FSMContext, bot: Bot) -> None:
    if not _message_admin(message): return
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

    # حفظ بيانات الملف المؤقتة في الـ State لعرض بطاقة التأكيد أولاً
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

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💾 حفظ كمسودة في الحزمة (نشر لاحقاً مع الحزمة)", callback_data="eh_file_act:draft")],
        [InlineKeyboardButton(text="🚀 نشر الملف في القناة فوراً الآن", callback_data="eh_file_act:publish")],
        [InlineKeyboardButton(text="❌ إلغاء وتراجع", callback_data=_callback("bundle", bundle_id=bundle_id))],
    ])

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
    if not await _allow_callback(callback): return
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
            from bot.services.import_engine.exam_hub import save_summary_as_draft_v2
            await state.clear()
            await save_summary_as_draft_v2(
                db_path=config.database_path, bundle_id=bundle_id, primary_subject_id=primary_subj_id,
                target_subject_ids=target_sids, branch=branch, file_id=fid, content_type=ctype,
                cover_file_id=cover_fid, ready_link=ready_url, include_individual=inc_indiv,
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
                    bot=bot, db_path=config.database_path, bundle_id=bundle_id,
                    primary_subject_id=primary_subj_id, target_subject_ids=target_sids,
                    branch=branch, files=files_list, cover_file_id=cover_fid,
                    ready_link=ready_url, include_individual=inc_indiv,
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
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="➕ إضافة مادة / ملخص للحزمة", callback_data=_callback("add_bundle", bundle_id=bundle_id))],
            [InlineKeyboardButton(text="‹ رجوع للحزمة", callback_data=_callback("bundle", bundle_id=bundle_id))],
        ])
        await _show(callback, "📭 <b>لا توجد مواد مضافة في هذه الحزمة حتى الآن.</b>", kb)
        return

    rows = []
    for s in sums:
        sid = int(s["id"])
        br_lbl = "عملي" if str(s.get("branch")) == "lab" else "نظري"
        indiv_on = int(s.get("include_individual") or 0) == 1
        indiv_icon = "📂 مطوي: مفعل" if indiv_on else "📂 مطوي: معطل"
        rows.append([
            InlineKeyboardButton(
                text=f"🗑️ حذف: {s['subject_name']} ({br_lbl}) - {s['department_name']}",
                callback_data=f"eh_delsum:{bundle_id}:{sid}",
            )
        ])
        rows.append([
            InlineKeyboardButton(
                text=f"🔄 تبديل ({indiv_icon}) — {s['subject_name']} ({br_lbl})",
                callback_data=f"eh_togindiv:{bundle_id}:{sid}",
            )
        ])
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
    if not await _allow_callback(callback): return
    _, b_str, s_str = callback.data.split(":")
    bundle_id, summary_id = int(b_str), int(s_str)
    rec = await hub_db.get_exam_summary_by_id(config.database_path, summary_id)
    if not rec:
        await callback.answer("السجل غير موجود.", show_alert=True)
        return
    new_val = 0 if int(rec.get("include_individual") or 0) else 1
    await hub_db.upsert_exam_summary_v2(
        db_path=config.database_path, bundle_id=bundle_id, subject_id=int(rec["subject_id"]),
        branch=str(rec.get("branch") or "theory"), title=str(rec.get("title") or ""),
        include_individual=new_val,
    )
    await callback.answer("تم تحديث حالة الملخصات الفردية ✅ (اضغط تحديث الحزمة لاعتمادها بالقناة)")
    await _render_manage_summaries_list(callback, bundle_id)

@router.callback_query(StateFilter("*"), F.data.startswith("eh_delsum:"))
async def delete_single_summary_from_bundle(callback: CallbackQuery, bot: Bot) -> None:
    if not await _allow_callback(callback): return
    _, b_str, s_str = callback.data.split(":")
    bundle_id, summary_id = int(b_str), int(s_str)
    await hub_service.delete_summary_and_sync(bot, config.database_path, summary_id, sync_after=False)
    await callback.answer("تم حذف الملخص نهائياً ✅")
    await _render_manage_summaries_list(callback, bundle_id)

@router.callback_query(StateFilter("*"), F.data.startswith("eh_delbundle_yes:"))
async def confirm_delete_bundle_permanently(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _allow_callback(callback): return
    await state.clear()
    bundle_id = int(callback.data.split(":")[1])
    await callback.answer("⏳ جاري الحذف النهائي...")
    await hub_service.delete_bundle_and_sync(bot, config.database_path, bundle_id)
    bundles = await hub_db.list_bundles(config.database_path, active_only=True)
    if bundles:
        await _show(callback, "✅ <b>تم حذف الحزمة نهائياً من القناة والنظام.</b>\n\n📦 الحزم المتبقية:", bundles_keyboard(bundles))
    else:
        await _show(callback, "✅ <b>تم حذف الحزمة نهائياً من القناة والنظام.</b>\n\n" + HUB_TITLE, hub_home_keyboard())




@router.callback_query(StateFilter("*"), F.data == "eh_bank:menu")
async def show_bank_hub_menu(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _allow_callback(callback): return
    await state.clear()
    await callback.answer()
    
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👁️ معاينة شكل رسالة البنك الآن", callback_data="eh_bank:preview")],
        [InlineKeyboardButton(text="🔄 تحديث الرسالة بالقناة الآن فوراً", callback_data="eh_bank:sync_now")],
        [InlineKeyboardButton(text="‹ رجوع للوحة الحزم", callback_data=_callback("home"))],
    ])

    await _show(
        callback,
        "📂 <b>إدارة بنك الملخصات الموحد (المد والفاينل):</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "• الرسالة المعتمدة: <b>1489</b> في القناة (لا تمس الفهرست الرئيسي).\n\n"
        "💡 <b>نظام المزامنة:</b>\n"
        "• يجمع كليتي <b>التميز</b> و<b>الذكاء الاصطناعي</b> بنمط مدمج ومضغوط.\n"
        "• تتحدث الرسالة 1489 بالقناة تلقائياً عند نشر أي حزمة جديدة بالبوت.",
        kb,
    )

@router.callback_query(StateFilter("*"), F.data == "eh_bank:preview")
async def preview_bank_hub_post(callback: CallbackQuery) -> None:
    if not await _allow_callback(callback): return
    await callback.answer()
    bundles = await hub_db.get_all_published_bundles(config.database_path)
    text = hub_service.render_unified_bank_post(bundles)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 تحديث الرسالة بالقناة الآن", callback_data="eh_bank:sync_now")],
        [InlineKeyboardButton(text="‹ رجوع", callback_data="eh_bank:menu")]
    ])
    await _show(callback, "📋 <b>معاينة رسالة بنك الملخصات الحالية:</b>\n━━━━━━━━━━━━━━━━━━━━\n\n" + text, kb)

@router.callback_query(StateFilter("*"), F.data == "eh_bank:sync_now")
async def force_sync_bank_post(callback: CallbackQuery, bot: Bot) -> None:
    if not await _allow_callback(callback): return
    user_id = callback.from_user.id if callback.from_user else 0
    if user_id in _publishing_users:
        await callback.answer("⏳ عملية تحديث جارية بالفعل...")
        return
    _publishing_users.add(user_id)
    try:
        success = await hub_service.sync_exam_bank_post(bot, config.database_path)
        if success:
            await callback.answer("✅ تم تحديث رسالة بنك الملخصات (1489) بالقناة بنجاح!", show_alert=True)
        else:
            await callback.answer("⚠️ حدث خطأ أثناء التحديث، تأكد من صلاحيات البوت في القناة.", show_alert=True)
    finally:
        _publishing_users.discard(user_id)
