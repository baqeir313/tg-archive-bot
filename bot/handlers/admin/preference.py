import html
import logging
from aiogram import BaseMiddleware, Router, F
from aiogram.types import CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramBadRequest

from config import config, is_admin, is_owner
from database import db

try:
    from bot.keyboards.navigation import AdminNav, PrefNav
except ImportError:
    from aiogram.filters.callback_data import CallbackData

    class AdminNav(CallbackData, prefix="adm"):
        action: str
        dept_id: int = 0
        year: int = 0
        course: int = 0
        subject_id: int = 0
        lecture_id: int = 0
        page: int = 1

    class PrefNav(CallbackData, prefix="pr"):
        action: str
        dept_id: int = 0
        year: int = 0
        course: int = 0

try:
    from bot.keyboards.common import cancel_admin_keyboard, YEAR_LABELS, COURSE_LABELS
except ImportError:
    def cancel_admin_keyboard(action_tag: str = "panel") -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="‹ رجوع", callback_data=AdminNav(action=action_tag).pack())]
            ]
        )
    YEAR_LABELS = {1: "المرحلة الأولى", 2: "المرحلة الثانية", 3: "المرحلة الثالثة", 4: "المرحلة الرابعة"}
    COURSE_LABELS = {1: "الكورس الأول", 2: "الكورس الثاني"}

try:
    from bot.services import setting_services
except ImportError:
    setting_services = None

logger = logging.getLogger(__name__)
router = Router(name="admin_preference_router")


class OwnerPreferencesGuard(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if not event.from_user or not is_owner(event.from_user.id):
            if isinstance(event, CallbackQuery):
                await event.answer("الإعدادات متاحة للمالك فقط.", show_alert=True)
            return None
        return await handler(event, data)


router.callback_query.middleware(OwnerPreferencesGuard())
router.message.middleware(OwnerPreferencesGuard())


def admin_pref_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🏛️ تحديد القسم الافتراضي",
                    callback_data=PrefNav(action="pick_dept").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="📚 تحديد المراحل المسندة لك",
                    callback_data=PrefNav(action="pick_stages").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="⏱ تحديد الكورس الافتراضي",
                    callback_data=PrefNav(action="pick_course").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ رجوع للوحة التحكم",
                    callback_data=AdminNav(action="panel").pack(),
                )
            ],
        ]
    )


def admin_pref_stages_keyboard(selected_stages: list[int]) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    stages_set = set(selected_stages)

    for y in [1, 2, 3, 4]:
        mark = "✓ " if y in stages_set else ""
        label = f"{mark}{YEAR_LABELS.get(y, f'المرحلة {y}')}"
        row.append(
            InlineKeyboardButton(
                text=label,
                callback_data=PrefNav(action="toggle_stage", year=y).pack(),
            )
        )
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    buttons.append([
        InlineKeyboardButton(
            text="‹ حفظ ورجوع للإعدادات",
            callback_data=AdminNav(action="pref").pack(),
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_pref_courses_keyboard(current_course: int = 0) -> InlineKeyboardMarkup:
    c1_mark = "✓ " if current_course == 1 else ""
    c2_mark = "✓ " if current_course == 2 else ""

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"{c1_mark}الكورس الأول",
                    callback_data=PrefNav(action="set_course", course=1).pack(),
                ),
                InlineKeyboardButton(
                    text=f"{c2_mark}الكورس الثاني",
                    callback_data=PrefNav(action="set_course", course=2).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="❌ بدون كورس افتراضي (السؤال دائماً)",
                    callback_data=PrefNav(action="set_course", course=0).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ رجوع للإعدادات",
                    callback_data=AdminNav(action="pref").pack(),
                )
            ],
        ]
    )


def preference_departments_keyboard(departments: list[dict], current_dept_id: int = 0) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    for d in departments:
        mark = "✓ " if d["id"] == current_dept_id else ""
        buttons.append([
            InlineKeyboardButton(
                text=f"{mark}🏛️ {d['name']}",
                callback_data=PrefNav(action="set_dept", dept_id=d["id"]).pack(),
            )
        ])
    buttons.append([
        InlineKeyboardButton(
            text="❌ بدون قسم افتراضي (السؤال دائماً)",
            callback_data=PrefNav(action="set_dept", dept_id=0).pack(),
        )
    ])
    buttons.append([
        InlineKeyboardButton(text="‹ رجوع للإعدادات", callback_data=AdminNav(action="pref").pack())
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def _resolve_prefs(admin_id: int) -> dict:
    if setting_services and hasattr(setting_services, "get_admin_preferences"):
        try:
            res = await setting_services.get_admin_preferences(admin_id)
            if isinstance(res, dict):
                return res
            if hasattr(res, "__dict__"):
                return res.__dict__
        except Exception:
            pass
    return await db.get_admin_preferences(config.database_path, admin_id)


async def _render_prefs_display(admin_id: int) -> str:
    prefs = await _resolve_prefs(admin_id)
    dept_id = prefs.get("department_id", 0)
    stages = prefs.get("selected_stages", [])
    course = prefs.get("current_course", 0)

    dept_name = "غير محدد (السؤال دائماً)"
    if dept_id > 0:
        dept = await db.get_department_by_id(config.database_path, dept_id)
        if dept:
            dept_name = dept["name"]

    if stages:
        stages_str = "، ".join(YEAR_LABELS.get(s, f"المرحلة {s}") for s in sorted(stages))
    else:
        stages_str = "كافة المراحل (بدون استثناء)"

    if course in (1, 2):
        course_str = COURSE_LABELS.get(course, f"الكورس {course}")
    else:
        course_str = "غير محدد (السؤال دائماً)"

    return (
        "⚙️ <b>تفضيلات النشر السريع الخاصة بك:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• القسم الافتراضي: <b>{html.escape(dept_name)}</b>\n"
        f"• المراحل المسندة: <b>{html.escape(stages_str)}</b>\n"
        f"• الكورس الافتراضي: <b>{html.escape(course_str)}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>💡 تساعدك هذه الخيارات في تجاوز خطوات التحديد الروتينية أثناء رفع الملفات لتسريع النشر.</i>"
    )


@router.callback_query(AdminNav.filter(F.action.in_({"pref", "pref_menu"})))
@router.callback_query(F.data.in_({"adm_pref", "pref_menu", "preferences"}))
async def cb_show_pref_menu(callback: CallbackQuery, state: FSMContext) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    await state.clear()

    text = await _render_prefs_display(user.id)

    if callback.message and isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(
                text=text,
                reply_markup=admin_pref_menu_keyboard(),
                parse_mode="HTML",
            )
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e).lower():
                logger.error("Failed to edit preferences text: %s", e)


@router.callback_query(PrefNav.filter(F.action == "pick_dept"))
async def cb_pick_default_department(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        await callback.answer("غير مصرح.", show_alert=True)
        return

    await callback.answer()
    departments = await db.get_departments(config.database_path)

    if not departments:
        await callback.answer("لا توجد أقسام مسجلة في النظام بعد.", show_alert=True)
        return

    prefs = await _resolve_prefs(user.id)
    current_dept_id = prefs.get("department_id", 0)

    text = (
        "🏛️ <b>اختر قسمك الافتراضي:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>عند تحديد قسمك، سيتخطى البوت خطوة اختيار القسم تلقائياً عند رفع أي محاضرة لتسريع النشر.</i>"
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=preference_departments_keyboard(departments, current_dept_id),
            parse_mode="HTML",
        )


@router.callback_query(PrefNav.filter(F.action == "set_dept"))
async def cb_set_default_department(callback: CallbackQuery, callback_data: PrefNav) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    dept_id = callback_data.dept_id

    if setting_services and hasattr(setting_services, "set_default_department"):
        try:
            await setting_services.set_default_department(user.id, dept_id)
        except Exception:
            prefs = await _resolve_prefs(user.id)
            await db.save_admin_preferences(
                config.database_path,
                user.id,
                dept_id,
                prefs.get("selected_stages", []),
                prefs.get("current_course", 0),
            )
    else:
        prefs = await _resolve_prefs(user.id)
        await db.save_admin_preferences(
            config.database_path,
            user.id,
            dept_id,
            prefs.get("selected_stages", []),
            prefs.get("current_course", 0),
        )

    await callback.answer("تم تحديث القسم الافتراضي بنجاح ✅")
    text = await _render_prefs_display(user.id)

    if callback.message and isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(
                text=text,
                reply_markup=admin_pref_menu_keyboard(),
                parse_mode="HTML",
            )
        except TelegramBadRequest:
            pass


@router.callback_query(PrefNav.filter(F.action == "pick_stages"))
async def cb_pick_stages(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    await callback.answer()
    prefs = await _resolve_prefs(user.id)
    stages = prefs.get("selected_stages", [])

    text = (
        "📚 <b>تحديد المراحل الدراسية المسندة لك:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اضغط على المرحلة لتحديدها أو إلغاء تحديدها (✓):\n"
        "<i>(إذا حددت مرحلة واحدة فقط، سيتخطى البوت خطوة اختيار المرحلة أثناء النشر).</i>"
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=admin_pref_stages_keyboard(stages),
            parse_mode="HTML",
        )


@router.callback_query(PrefNav.filter(F.action == "toggle_stage"))
async def cb_toggle_stage(callback: CallbackQuery, callback_data: PrefNav) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    stage = callback_data.year

    if setting_services and hasattr(setting_services, "toggle_admin_stage"):
        try:
            await setting_services.toggle_admin_stage(user.id, stage)
            prefs = await _resolve_prefs(user.id)
            updated_stages = prefs.get("selected_stages", [])
        except Exception:
            prefs = await _resolve_prefs(user.id)
            stages = set(prefs.get("selected_stages", []))
            if stage in stages:
                stages.remove(stage)
            else:
                stages.add(stage)
            updated_stages = sorted(stages)
            await db.save_admin_preferences(
                config.database_path,
                user.id,
                prefs.get("department_id", 0),
                updated_stages,
                prefs.get("current_course", 0),
            )
    else:
        prefs = await _resolve_prefs(user.id)
        stages = set(prefs.get("selected_stages", []))
        if stage in stages:
            stages.remove(stage)
        else:
            stages.add(stage)
        updated_stages = sorted(stages)
        await db.save_admin_preferences(
            config.database_path,
            user.id,
            prefs.get("department_id", 0),
            updated_stages,
            prefs.get("current_course", 0),
        )

    await callback.answer()
    if callback.message and isinstance(callback.message, Message):
        try:
            await callback.message.edit_reply_markup(
                reply_markup=admin_pref_stages_keyboard(updated_stages)
            )
        except TelegramBadRequest:
            pass


@router.callback_query(PrefNav.filter(F.action == "pick_course"))
async def cb_pick_course(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    await callback.answer()
    prefs = await _resolve_prefs(user.id)
    curr_course = prefs.get("current_course", 0)

    text = (
        "⏱ <b>تحديد الكورس الافتراضي:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اختر الكورس النشط حالياً لتجاوز سؤاله أثناء رفع الملفات:"
    )

    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=admin_pref_courses_keyboard(curr_course),
            parse_mode="HTML",
        )


@router.callback_query(PrefNav.filter(F.action == "set_course"))
async def cb_set_course(callback: CallbackQuery, callback_data: PrefNav) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    course = callback_data.course

    if setting_services and hasattr(setting_services, "set_default_course"):
        try:
            await setting_services.set_default_course(user.id, course)
        except Exception:
            prefs = await _resolve_prefs(user.id)
            await db.save_admin_preferences(
                config.database_path,
                user.id,
                prefs.get("department_id", 0),
                prefs.get("selected_stages", []),
                course,
            )
    else:
        prefs = await _resolve_prefs(user.id)
        await db.save_admin_preferences(
            config.database_path,
            user.id,
            prefs.get("department_id", 0),
            prefs.get("selected_stages", []),
            course,
        )

    await callback.answer("تم حفظ الكورس الافتراضي ✅")
    text = await _render_prefs_display(user.id)

    if callback.message and isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(
                text=text,
                reply_markup=admin_pref_menu_keyboard(),
                parse_mode="HTML",
            )
        except TelegramBadRequest:
            pass


__all__ = [
    "router",
    "admin_pref_menu_keyboard",
    "admin_pref_stages_keyboard",
    "admin_pref_courses_keyboard",
    "preference_departments_keyboard",
]
