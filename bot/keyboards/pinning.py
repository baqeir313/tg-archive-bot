import math
from typing import Any
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

try:
    from .navigation import AdminNav
    from .common import back_to_panel_button, noop_button
except ImportError:
    try:
        from bot.keyboards.navigation import AdminNav
        from bot.keyboards.common import back_to_panel_button, noop_button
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

        def back_to_panel_button(text: str = "‹ رجوع للوحة التحكم") -> InlineKeyboardButton:
            return InlineKeyboardButton(text=text, callback_data=AdminNav(action="panel").pack())

        def noop_button(text: str = "•") -> InlineKeyboardButton:
            return InlineKeyboardButton(text=text, callback_data="noop")

__all__ = [
    "pinning_hub_keyboard",
    "departments_pin_keyboard",
    "subjects_pin_keyboard",
    "item_pin_toggle_button",
    "confirm_bulk_pin_keyboard",
    "all_pinned_view_keyboard",
]


def pinning_hub_keyboard(
    main_index_pinned: bool = False,
    pinned_count: int = 0,
) -> InlineKeyboardMarkup:
    main_pin_text = "📌 إلغاء تثبيت الفهرست العام" if main_index_pinned else "📌 تثبيت الفهرست العام بالقناة"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=main_pin_text, callback_data="pin_toggle_main_index"),
            ],
            [
                InlineKeyboardButton(
                    text="🏛️ إدارة تثبيت فهارس الأقسام",
                    callback_data="pin_list_depts_p1",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📚 إدارة تثبيت فهارس المواد",
                    callback_data="pin_list_subjs_p1",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"📑 عرض كافة الرسائل المثبتة ({pinned_count})",
                    callback_data="pin_view_all_pinned",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="⚡ تثبيت كافة فهارس الأقسام دفعة واحدة",
                    callback_data="pin_bulk_all_depts",
                ),
            ],
            [
                back_to_panel_button(),
            ],
        ]
    )


def departments_pin_keyboard(
    departments: list[dict[str, Any]],
    pinned_map: dict[int, bool],
    page: int = 1,
    per_page: int = 6,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(departments) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = departments[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for d in current_items:
        is_pin = pinned_map.get(d["id"], False)
        status_icon = "📌 مثبت" if is_pin else "📍 غير مثبت"
        buttons.append([
            InlineKeyboardButton(
                text=f"{status_icon} | {d['name']}",
                callback_data=f"pin_tog_dept_{d['id']}_{page}",
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(text="‹ السابق", callback_data=f"pin_list_depts_p{page - 1}")
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(text="التالي ›", callback_data=f"pin_list_depts_p{page + 1}")
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(text="‹ رجوع لمركز التثبيت", callback_data="pin_hub")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def subjects_pin_keyboard(
    subjects: list[dict[str, Any]],
    pinned_map: dict[int, bool],
    page: int = 1,
    per_page: int = 6,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(subjects) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = subjects[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for s in current_items:
        is_pin = pinned_map.get(s["id"], False)
        status_icon = "📌 مثبت" if is_pin else "📍 غير مثبت"
        subj_title = str(s.get("name", ""))[:22]
        buttons.append([
            InlineKeyboardButton(
                text=f"{status_icon} | {subj_title}",
                callback_data=f"pin_tog_subj_{s['id']}_{page}",
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(text="‹ السابق", callback_data=f"pin_list_subjs_p{page - 1}")
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(text="التالي ›", callback_data=f"pin_list_subjs_p{page + 1}")
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(text="‹ رجوع لمركز التثبيت", callback_data="pin_hub")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def item_pin_toggle_button(
    is_pinned: bool,
    target_type: str,
    target_id: int,
) -> InlineKeyboardButton:
    pin_text = "📌 إلغاء تثبيت المنشور" if is_pinned else "📌 تثبيت المنشور بالقناة"
    return InlineKeyboardButton(
        text=pin_text,
        callback_data=f"pin_toggle_entity_{target_type}_{target_id}",
    )


def confirm_bulk_pin_keyboard(action: str = "pin_all_depts") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔴 نعم، تأكيد التنفيذ الجماعي",
                    callback_data=f"pin_do_bulk_{action}",
                )
            ],
            [
                InlineKeyboardButton(text="‹ تراجع", callback_data="pin_hub")
            ],
        ]
    )


def all_pinned_view_keyboard(
    page: int = 1,
    total_pages: int = 1,
) -> InlineKeyboardMarkup:
    total_pages = max(1, total_pages)
    page = max(1, min(page, total_pages))
    buttons: list[list[InlineKeyboardButton]] = []

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(text="‹ السابق", callback_data=f"pin_view_all_p{page - 1}")
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(text="التالي ›", callback_data=f"pin_view_all_p{page + 1}")
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(text="‹ رجوع لمركز التثبيت", callback_data="pin_hub")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)