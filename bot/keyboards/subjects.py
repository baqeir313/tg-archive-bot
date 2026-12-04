import math
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

try:
    from .navigation import AdminNav
    from .common import YEAR_LABELS, COURSE_LABELS, back_to_panel_button, noop_button
except ImportError:
    from bot.keyboards.navigation import AdminNav
    from bot.keyboards.common import YEAR_LABELS, COURSE_LABELS, back_to_panel_button, noop_button

__all__ = [
    "subject_departments_keyboard",
    "subject_years_keyboard",
    "subject_courses_keyboard",
    "subjects_by_dept_keyboard",
    "admin_subjects_list_keyboard",
    "subject_detail_keyboard",
    "subject_quick_actions_keyboard",
    "subject_delete_confirm_keyboard",
]


def subject_departments_keyboard(
    departments: list[dict],
    page: int = 1,
    per_page: int = 8,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(departments) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = departments[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for d in current_items:
        buttons.append([
            InlineKeyboardButton(
                text=f"🏛️ {d['name']}",
                callback_data=AdminNav(action="subjs_in_dept", dept_id=d["id"]).pack(),
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ السابق",
                    callback_data=AdminNav(action="subjs", page=page - 1).pack(),
                )
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=AdminNav(action="subjs", page=page + 1).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text="➕ إضافة مادة جديدة",
            callback_data=AdminNav(action="pick_dept_for_subj").pack(),
        )
    ])
    buttons.append([back_to_panel_button()])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def subject_years_keyboard(dept_id: int) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []

    for y in [1, 2, 3, 4]:
        row.append(
            InlineKeyboardButton(
                text=YEAR_LABELS.get(y, f"المرحلة {y}"),
                callback_data=AdminNav(action="subj_pick_year", dept_id=dept_id, year=y).pack(),
            )
        )
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    buttons.append([
        InlineKeyboardButton(
            text="‹ رجوع للأقسام",
            callback_data=AdminNav(action="pick_dept_for_subj").pack(),
        )
    ])
    buttons.append([back_to_panel_button(text="إلغاء والعودة للوحة")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def subject_courses_keyboard(dept_id: int, year: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=COURSE_LABELS.get(1, "الكورس الأول"),
                    callback_data=AdminNav(
                        action="subj_pick_course", dept_id=dept_id, year=year, course=1
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text=COURSE_LABELS.get(2, "الكورس الثاني"),
                    callback_data=AdminNav(
                        action="subj_pick_course", dept_id=dept_id, year=year, course=2
                    ).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="‹ رجوع للمراحل",
                    callback_data=AdminNav(action="adm_pick_dept", dept_id=dept_id).pack(),
                )
            ],
            [back_to_panel_button(text="إلغاء والعودة للوحة")],
        ]
    )


def subjects_by_dept_keyboard(subjects: list[dict], dept_id: int) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    for s in subjects:
        y_str = YEAR_LABELS.get(s.get("academic_year", 1), f"سنة {s.get('academic_year', 1)}")
        c_str = COURSE_LABELS.get(s.get("course", 1), f"كورس {s.get('course', 1)}")
        buttons.append([
            InlineKeyboardButton(
                text=f"📚 {s['name']} ({y_str} - {c_str})",
                callback_data=AdminNav(action="subj_detail", subject_id=s["id"], dept_id=dept_id).pack(),
            )
        ])
    buttons.append([
        InlineKeyboardButton(
            text="➕ إضافة مادة لهذا القسم",
            callback_data=AdminNav(action="adm_pick_dept", dept_id=dept_id).pack(),
        )
    ])
    buttons.append([
        InlineKeyboardButton(
            text="‹ رجوع لقائمة الأقسام",
            callback_data=AdminNav(action="subjs").pack(),
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_subjects_list_keyboard(
    subjects: list[dict],
    dept_id: int,
    action_target: str = "subj_detail",
    page: int = 1,
    per_page: int = 8,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(subjects) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = subjects[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for s in current_items:
        year_val = s.get("academic_year", 1)
        course_val = s.get("course", 1)
        buttons.append([
            InlineKeyboardButton(
                text=f"📚 {s['name']} (سنة {year_val} - كورس {course_val})",
                callback_data=AdminNav(
                    action=action_target, dept_id=dept_id, subject_id=s["id"]
                ).pack(),
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ السابق",
                    callback_data=AdminNav(
                        action=action_target, dept_id=dept_id, page=page - 1
                    ).pack(),
                )
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=AdminNav(
                        action=action_target, dept_id=dept_id, page=page + 1
                    ).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text="‹ رجوع للأقسام",
            callback_data=AdminNav(action="manage_hierarchy").pack(),
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def subject_detail_keyboard(
    subject_id: int, dept_id: int, is_pinned: bool = False, owner: bool = False
) -> InlineKeyboardMarkup:
    pin_text = "📌 إلغاء تثبيت الفهرس" if is_pinned else "📌 تثبيت الفهرس بالقناة"
    rows = [
            [
                InlineKeyboardButton(
                    text="✏️ تعديل اسم المادة ومزامنة القناة",
                    callback_data=AdminNav(action="rename_subj_ask", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ],
        ]
    if owner:
        rows.extend([
            [
                InlineKeyboardButton(
                    text="🎨 تخصيص رمز جماعي لمحاضرات المادة",
                    callback_data=AdminNav(action="bulk_sym_ask", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="📝 تخصيص كابشن ملفات المادة",
                    callback_data=AdminNav(action="subj_caption_ask", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ],
        ])
    rows.extend([
            [
                InlineKeyboardButton(
                    text=pin_text,
                    callback_data=AdminNav(action="toggle_subj_pin", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="📂 استعراض وإدارة المحاضرات",
                    callback_data=AdminNav(action="pick_subj_lects", dept_id=dept_id, subject_id=subject_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔄 تحديث رسالة الفهرس بالقناة",
                    callback_data=AdminNav(action="sync_subj_idx", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🗑️ طلب حذف مادة/شامل",
                    callback_data=AdminNav(action="del_subj_ask", subject_id=subject_id, dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ رجوع لمواد القسم",
                    callback_data=AdminNav(action="subjs_in_dept", dept_id=dept_id).pack(),
                )
            ],
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def subject_quick_actions_keyboard(dept_id: int, subject_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📂 استعراض وإدارة المحاضرات",
                    callback_data=AdminNav(
                        action="pick_subj_lects", dept_id=dept_id, subject_id=subject_id
                    ).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ رجوع لقائمة المواد",
                    callback_data=AdminNav(
                        action="adm_pick_dept", dept_id=dept_id
                    ).pack(),
                )
            ],
        ]
    )


def subject_delete_confirm_keyboard(subject_id: int, dept_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔴 نعم، تأكيد الحذف النهائي",
                    callback_data=AdminNav(
                        action="del_subj_do", subject_id=subject_id, dept_id=dept_id
                    ).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ تراجع",
                    callback_data=AdminNav(
                        action="subj_detail", subject_id=subject_id, dept_id=dept_id
                    ).pack(),
                )
            ],
        ]
    )
