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
    "bulk_hub_keyboard",
    "bulk_depts_selection_keyboard",
    "bulk_subjs_selection_keyboard",
    "confirm_bulk_action_keyboard",
    "cancel_to_bulk_hub_keyboard",
]


def bulk_hub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 مزامنة كافة الفهارس بالقنوات", callback_data="ba_sync_all_indexes"),
            ],
            [
                InlineKeyboardButton(text="📌 تثبيت كافة فهارس الأقسام", callback_data="ba_pin_all_depts"),
                InlineKeyboardButton(text="📌 تثبيت كافة فهارس المواد", callback_data="ba_pin_all_subjs"),
            ],
            [
                InlineKeyboardButton(text="📍 إلغاء تثبيت فهارس الأقسام", callback_data="ba_unpin_all_depts"),
                InlineKeyboardButton(text="📍 إلغاء تثبيت فهارس المواد", callback_data="ba_unpin_all_subjs"),
            ],
            [
                InlineKeyboardButton(text="🎨 تعميم رمز / إيموجي جماعي", callback_data="ba_bulk_symbol_start"),
                InlineKeyboardButton(text="➖ تعميم فاصل جماعي", callback_data="ba_bulk_separator_start"),
            ],
            [
                InlineKeyboardButton(text="📢 تحديث كابشن رسائل القناة بأثر رجعي", callback_data="ba_mass_caption_sync"),
            ],
            [
                back_to_panel_button(),
            ],
        ]
    )


def bulk_depts_selection_keyboard(
    departments: list[dict[str, Any]],
    selected_ids: set[int] | list[int],
    page: int = 1,
    per_page: int = 6,
) -> InlineKeyboardMarkup:
    selected_set = set(selected_ids)
    total_pages = max(1, math.ceil(len(departments) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = departments[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for d in current_items:
        check = "✓ " if d["id"] in selected_set else "◻️ "
        buttons.append([
            InlineKeyboardButton(
                text=f"{check}{d['name']}",
                callback_data=f"ba_tgdept_{d['id']}_{page}",
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(text="‹ السابق", callback_data=f"ba_depts_p{page - 1}")
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(text="التالي ›", callback_data=f"ba_depts_p{page + 1}")
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text=f"✅ اعتماد الأقسام المحددة ({len(selected_set)})",
            callback_data="ba_confirm_depts",
        )
    ])
    buttons.append([
        InlineKeyboardButton(text="‹ رجوع للمركز الجماعي", callback_data="ba_hub")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def bulk_subjs_selection_keyboard(
    subjects: list[dict[str, Any]],
    selected_ids: set[int] | list[int],
    page: int = 1,
    per_page: int = 6,
) -> InlineKeyboardMarkup:
    selected_set = set(selected_ids)
    total_pages = max(1, math.ceil(len(subjects) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = subjects[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for s in current_items:
        check = "✓ " if s["id"] in selected_set else "◻️ "
        subj_name = str(s.get("name", ""))[:22]
        buttons.append([
            InlineKeyboardButton(
                text=f"{check}{subj_name}",
                callback_data=f"ba_tgsubj_{s['id']}_{page}",
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(text="‹ السابق", callback_data=f"ba_subjs_p{page - 1}")
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(text="التالي ›", callback_data=f"ba_subjs_p{page + 1}")
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text=f"✅ اعتماد المواد المحددة ({len(selected_set)})",
            callback_data="ba_confirm_subjs",
        )
    ])
    buttons.append([
        InlineKeyboardButton(text="‹ رجوع للمركز الجماعي", callback_data="ba_hub")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def confirm_bulk_action_keyboard(
    action_name: str,
    cancel_target: str = "ba_hub",
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔴 نعم، تأكيد التنفيذ الجماعي",
                    callback_data=f"ba_do_{action_name}",
                )
            ],
            [
                InlineKeyboardButton(text="‹ تراجع", callback_data=cancel_target)
            ],
        ]
    )


def cancel_to_bulk_hub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ إلغاء والعودة", callback_data="ba_hub")]
        ]
    )