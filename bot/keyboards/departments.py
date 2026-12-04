import math
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

try:
    from .navigation import AdminNav
    from .common import back_to_panel_button, noop_button
except ImportError:
    from bot.keyboards.navigation import AdminNav
    from bot.keyboards.common import back_to_panel_button, noop_button

__all__ = [
    "admin_departments_list_keyboard",
    "department_detail_keyboard",
    "department_actions_keyboard",
    "department_delete_confirm_keyboard",
]


def admin_departments_list_keyboard(
    departments: list[dict],
    action_target: str = "dept_info",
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
                callback_data=AdminNav(action=action_target, dept_id=d["id"]).pack(),
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ السابق",
                    callback_data=AdminNav(action="depts", page=page - 1).pack(),
                )
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=AdminNav(action="depts", page=page + 1).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text="➕ إضافة قسم جديد",
            callback_data=AdminNav(action="add_dept").pack(),
        )
    ])
    buttons.append([back_to_panel_button()])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def department_detail_keyboard(dept_id: int, is_pinned: bool = False) -> InlineKeyboardMarkup:
    pin_label = "📌 إلغاء تثبيت الفهرس" if is_pinned else "📌 تثبيت الفهرس بالقناة"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📚 استعراض وإدارة مواد القسم",
                    callback_data=AdminNav(action="subjs_in_dept", dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="✏️ تعديل اسم القسم",
                    callback_data=AdminNav(action="rename_dept_ask", dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=pin_label,
                    callback_data=AdminNav(action="toggle_dept_pin", dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔄 تحديث رسالة فهرس القسم بالقناة",
                    callback_data=AdminNav(action="sync_dept", dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🗑️ طلب حذف القسم/شامل",
                    callback_data=AdminNav(action="del_dept_ask", dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ رجوع لقائمة الأقسام",
                    callback_data=AdminNav(action="depts").pack(),
                )
            ],
        ]
    )


def department_actions_keyboard(dept_id: int) -> InlineKeyboardMarkup:
    return department_detail_keyboard(dept_id=dept_id, is_pinned=False)


def department_delete_confirm_keyboard(dept_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔴 نعم، تأكيد الحذف النهائي",
                    callback_data=AdminNav(action="del_dept_do", dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ تراجع",
                    callback_data=AdminNav(action="dept_info", dept_id=dept_id).pack(),
                )
            ],
        ]
    )
