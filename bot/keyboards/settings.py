import math
from typing import Any
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

try:
    from .navigation import AdminNav, PrefNav
except ImportError:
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
    from .common import YEAR_LABELS, COURSE_LABELS, back_to_panel_button, noop_button
except ImportError:
    try:
        from bot.keyboards.common import YEAR_LABELS, COURSE_LABELS, back_to_panel_button, noop_button
    except ImportError:
        YEAR_LABELS = {
            1: "المرحلة الأولى",
            2: "المرحلة الثانية",
            3: "المرحلة الثالثة",
            4: "المرحلة الرابعة",
        }
        COURSE_LABELS = {
            1: "الكورس الأول",
            2: "الكورس الثاني",
        }

        def back_to_panel_button(text: str = "‹ رجوع للوحة التحكم") -> InlineKeyboardButton:
            return InlineKeyboardButton(text=text, callback_data=AdminNav(action="panel").pack())

        def noop_button(text: str = "•") -> InlineKeyboardButton:
            return InlineKeyboardButton(text=text, callback_data="noop")

__all__ = [
    "admin_pref_menu_keyboard",
    "admin_pref_departments_keyboard",
    "preference_departments_keyboard",
    "admin_pref_stages_keyboard",
    "admin_pref_courses_keyboard",
]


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
                    text="🎓 تحديد المراحل المسندة",
                    callback_data=PrefNav(action="pick_stages").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="📖 تحديد الكورس الافتراضي",
                    callback_data=PrefNav(action="pick_course").pack(),
                )
            ],
            [back_to_panel_button(text="‹ رجوع للوحة التحكم")],
        ]
    )


def admin_pref_departments_keyboard(
    departments: list[dict[str, Any]],
    current_dept_id: int = 0,
    page: int = 1,
    per_page: int = 8,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(departments) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = departments[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for d in current_items:
        check = "✓ " if d["id"] == current_dept_id else ""
        buttons.append([
            InlineKeyboardButton(
                text=f"{check}🏛️ {d['name']}",
                callback_data=PrefNav(action="set_dept", dept_id=d["id"]).pack(),
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ السابق",
                    callback_data=PrefNav(action="pick_dept", dept_id=page - 1).pack(),
                )
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=PrefNav(action="pick_dept", dept_id=page + 1).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text="❌ بدون قسم افتراضي (السؤال كل مرة)",
            callback_data=PrefNav(action="set_dept", dept_id=0).pack(),
        )
    ])
    buttons.append([
        InlineKeyboardButton(
            text="‹ رجوع للإعدادات",
            callback_data=AdminNav(action="pref").pack(),
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def preference_departments_keyboard(
    departments: list[dict[str, Any]],
    current_dept_id: int = 0,
) -> InlineKeyboardMarkup:
    return admin_pref_departments_keyboard(
        departments=departments,
        current_dept_id=current_dept_id,
        page=1,
        per_page=len(departments) if departments else 8,
    )


def admin_pref_stages_keyboard(
    current_stages: set[int] | list[int],
) -> InlineKeyboardMarkup:
    stages_set = set(current_stages)
    buttons: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []

    for y in [1, 2, 3, 4]:
        check = "✓ " if y in stages_set else ""
        label = f"{check}{YEAR_LABELS.get(y, f'المرحلة {y}')}"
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
            text="💾 تم الحفظ والعودة للإعدادات",
            callback_data=AdminNav(action="pref").pack(),
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_pref_courses_keyboard(
    current_course: int = 0,
) -> InlineKeyboardMarkup:
    c1_check = "✓ " if current_course == 1 else ""
    c2_check = "✓ " if current_course == 2 else ""
    c0_check = "✓ " if current_course == 0 else ""

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"{c1_check}الكورس الأول",
                    callback_data=PrefNav(action="set_course", course=1).pack(),
                ),
                InlineKeyboardButton(
                    text=f"{c2_check}الكورس الثاني",
                    callback_data=PrefNav(action="set_course", course=2).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"{c0_check}❌ بدون كورس افتراضي (السؤال كل مرة)",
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