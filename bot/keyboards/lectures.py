import math
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

try:
    from .navigation import AdminNav, PubNav
    from .common import (
        YEAR_LABELS,
        COURSE_LABELS,
        KIND_LABELS,
        KIND_ICONS,
        back_to_panel_button,
        noop_button,
    )
except ImportError:
    from bot.keyboards.navigation import AdminNav, PubNav
    from bot.keyboards.common import (
        YEAR_LABELS,
        COURSE_LABELS,
        KIND_LABELS,
        KIND_ICONS,
        back_to_panel_button,
        noop_button,
    )

__all__ = [
    "lectures_departments_keyboard",
    "lectures_subjects_keyboard",
    "lectures_list_keyboard",
    "lecture_detail_keyboard",
    "symbol_selection_keyboard",
    "symbol_scope_keyboard",
    "delete_lecture_confirm_keyboard",
]


def lectures_departments_keyboard(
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
                callback_data=AdminNav(action="pick_dept_lects", dept_id=d["id"]).pack(),
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ السابق",
                    callback_data=AdminNav(action="manage_hierarchy", page=page - 1).pack(),
                )
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=AdminNav(action="manage_hierarchy", page=page + 1).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([back_to_panel_button()])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def lectures_subjects_keyboard(
    subjects: list[dict],
    dept_id: int,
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
        year_str = YEAR_LABELS.get(year_val, f"المرحلة {year_val}")
        course_str = COURSE_LABELS.get(course_val, f"كورس {course_val}")
        buttons.append([
            InlineKeyboardButton(
                text=f"📚 {s['name']} ({year_str} - {course_str})",
                callback_data=AdminNav(
                    action="pick_subj_lects",
                    dept_id=dept_id,
                    subject_id=s["id"],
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
                        action="pick_dept_lects",
                        dept_id=dept_id,
                        page=page - 1,
                    ).pack(),
                )
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=AdminNav(
                        action="pick_dept_lects",
                        dept_id=dept_id,
                        page=page + 1,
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


def lectures_list_keyboard(
    lectures: list[dict],
    dept_id: int,
    subject_id: int,
    page: int = 1,
    per_page: int = 8,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(lectures) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = lectures[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for l in current_items:
        kind = l.get("content_kind", "lecture")
        prefix = "Lec" if kind == "lecture" else "Lab" if kind == "lab" else "ملخص مختبر" if kind == "lab_summary" else "ملخص" if kind == "summary" else "مصدر"
        item_label = f"📄 {prefix} #{l['item_number']}" if kind != "guide" else f"📄 {prefix}"

        if l.get("title"):
            item_label += f" - {l['title'][:18]}"
        if l.get("custom_symbol"):
            item_label = f"{l['custom_symbol']} {item_label}"

        buttons.append([
            InlineKeyboardButton(
                text=item_label,
                callback_data=AdminNav(action="lect_detail", lecture_id=l["id"]).pack(),
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ السابق",
                    callback_data=AdminNav(
                        action="pick_subj_lects",
                        dept_id=dept_id,
                        subject_id=subject_id,
                        page=page - 1,
                    ).pack(),
                )
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=AdminNav(
                        action="pick_subj_lects",
                        dept_id=dept_id,
                        subject_id=subject_id,
                        page=page + 1,
                    ).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text="‹ رجوع للمواد",
            callback_data=AdminNav(action="pick_dept_lects", dept_id=dept_id).pack(),
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def lecture_detail_keyboard(
    lecture_id: int,
    dept_id: int,
    subject_id: int,
    post_url: str = "",
    has_custom_symbol: bool = False,
    is_pinned: bool = False,
    owner: bool = False,
) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    if post_url:
        buttons.append([InlineKeyboardButton(text="🔗 فتح المنشور في القناة", url=post_url)])

    row_custom = [
        InlineKeyboardButton(
            text="🎨 تخصيص الرمز (Emoji)",
            callback_data=AdminNav(action="edit_sym", lecture_id=lecture_id).pack(),
        )
    ]
    if has_custom_symbol:
        row_custom.append(
            InlineKeyboardButton(
                text="🔄 إعادة الرمز للافتراضي",
                callback_data=AdminNav(action="reset_sym", lecture_id=lecture_id).pack(),
            )
        )
    if owner:
        buttons.append(row_custom)

    pin_label = "📌 إلغاء تثبيت المنشور" if is_pinned else "📌 تثبيت المنشور بالقناة"

    buttons.extend([
        [
            InlineKeyboardButton(
                text="✏️ تعديل عنوان الملف",
                callback_data=AdminNav(action="edit_title", lecture_id=lecture_id).pack(),
            ),
            InlineKeyboardButton(
                text="🔢 تعديل الرقم",
                callback_data=AdminNav(action="edit_num", lecture_id=lecture_id).pack(),
            ),
        ],
        [
            InlineKeyboardButton(
                text=pin_label,
                callback_data=AdminNav(action="toggle_lect_pin", lecture_id=lecture_id).pack(),
            )
        ],
        [
            InlineKeyboardButton(
                text="🗑️ طلب حذف الملف",
                callback_data=AdminNav(action="del_ask", lecture_id=lecture_id).pack(),
            )
        ],
        [
            InlineKeyboardButton(
                text="‹ رجوع لقائمة الملفات",
                callback_data=AdminNav(
                    action="pick_subj_lects",
                    dept_id=dept_id,
                    subject_id=subject_id,
                ).pack(),
            )
        ],
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def symbol_selection_keyboard(lecture_id: int) -> InlineKeyboardMarkup:
    quick_emojis = ["⭐", "🔥", "📌", "⚡", "⚠️", "💡"]
    emoji_row = [
        InlineKeyboardButton(text=em, callback_data=f"set_sym_val:{lecture_id}:{em}")
        for em in quick_emojis
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            emoji_row,
            [
                InlineKeyboardButton(
                    text="❌ إلغاء والعودة للبطاقة",
                    callback_data=AdminNav(action="lect_detail", lecture_id=lecture_id).pack(),
                )
            ],
        ]
    )


def symbol_scope_keyboard(lecture_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📑 في الفهرست فقط", callback_data=f"set_scope_val:{lecture_id}:index"),
                InlineKeyboardButton(text="📢 في كابشن القناة فقط", callback_data=f"set_scope_val:{lecture_id}:caption"),
            ],
            [
                InlineKeyboardButton(text="✨ في الفهرست وكابشن القناة معاً", callback_data=f"set_scope_val:{lecture_id}:both"),
            ],
            [
                InlineKeyboardButton(
                    text="❌ إلغاء",
                    callback_data=AdminNav(action="lect_detail", lecture_id=lecture_id).pack(),
                )
            ],
        ]
    )


def delete_lecture_confirm_keyboard(lecture_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🗑️ نعم، حذف نهائي الآن",
                    callback_data=AdminNav(action="del_confirm", lecture_id=lecture_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ تراجع وإلغاء",
                    callback_data=AdminNav(action="lect_detail", lecture_id=lecture_id).pack(),
                )
            ],
        ]
    )
