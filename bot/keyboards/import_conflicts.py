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
    "conflicts_hub_keyboard",
    "conflict_card_keyboard",
    "conflict_resolution_card_keyboard",
    "conflicts_list_keyboard",
    "batch_actions_keyboard",
    "confirm_batch_action_keyboard",
    "confirm_clear_conflicts_keyboard",
]


def conflicts_hub_keyboard(total_conflicts: int) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    if total_conflicts > 0:
        buttons.extend([
            [
                InlineKeyboardButton(
                    text=f"🚀 بدء الفض خطوة بخطوة ({total_conflicts})",
                    callback_data="conf_queue_step",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📑 استعراض قائمة التعارضات",
                    callback_data="conf_list_p1",
                ),
                InlineKeyboardButton(
                    text="⚡ فض جماعي فوري",
                    callback_data="conf_batch_menu",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🗑️ تفريغ وتجاهل كافة التعارضات",
                    callback_data="conf_clear_ask",
                )
            ],
        ])

    buttons.append([back_to_panel_button()])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def conflict_card_keyboard(conflict_id: int, from_list: bool = False) -> InlineKeyboardMarkup:
    back_target = "conf_list_p1" if from_list else "conf_hub"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 استبدال بالرابط الجديد",
                    callback_data=f"cact_rep_{conflict_id}_{int(from_list)}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🛡️ إبقاء الرابط القديم",
                    callback_data=f"cact_old_{conflict_id}_{int(from_list)}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="➕ حفظ الاثنين (رقم جديد)",
                    callback_data=f"cact_both_{conflict_id}_{int(from_list)}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="⏭️ تخطي",
                    callback_data=f"cact_skip_{conflict_id}_{int(from_list)}",
                ),
                InlineKeyboardButton(
                    text="‹ رجوع",
                    callback_data=back_target,
                ),
            ],
        ]
    )


def conflict_resolution_card_keyboard(conflict_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 استبدال بالرابط الجديد",
                    callback_data=f"cres_new_{conflict_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🛡️ إبقاء الرابط القديم",
                    callback_data=f"cres_old_{conflict_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="➕ إضافة برقم جديد (حفظ الاثنين)",
                    callback_data=f"cres_both_{conflict_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="⏭️ تخطي حالياً",
                    callback_data=f"cres_skip_{conflict_id}",
                ),
                InlineKeyboardButton(
                    text="❌ إلغاء وفض لاحقاً",
                    callback_data="cres_exit",
                ),
            ],
        ]
    )


def conflicts_list_keyboard(
    conflicts: list[dict[str, Any]],
    page: int = 1,
    per_page: int = 6,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(conflicts) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = conflicts[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for c in current_items:
        num = c["lecture_number"]
        subj = c.get("subject_name") or "المادة"
        buttons.append([
            InlineKeyboardButton(
                text=f"⚠️ #{num} - {subj[:20]}",
                callback_data=f"conf_view_{c['id']}",
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(text="‹ السابق", callback_data=f"conf_list_p{page - 1}")
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(text="التالي ›", callback_data=f"conf_list_p{page + 1}")
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(text="‹ رجوع لمركز التعارضات", callback_data="conf_hub")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def batch_actions_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 استبدال الكل بالروابط الجديدة",
                    callback_data="cbatch_ask_replace_all",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🛡️ إبقاء كافة الروابط القديمة",
                    callback_data="cbatch_ask_keep_old_all",
                )
            ],
            [
                InlineKeyboardButton(
                    text="➕ حفظ كافة الروابط كجديدة (Keep Both)",
                    callback_data="cbatch_ask_keep_both_all",
                )
            ],
            [
                InlineKeyboardButton(text="‹ إلغاء ورجوع", callback_data="conf_hub")
            ],
        ]
    )


def confirm_batch_action_keyboard(batch_action: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔴 نعم، تنفيذ الفض الجماعي الآن",
                    callback_data=f"cbatch_do_{batch_action}",
                )
            ],
            [
                InlineKeyboardButton(text="‹ تراجع", callback_data="conf_batch_menu")
            ],
        ]
    )


def confirm_clear_conflicts_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🗑️ نعم، تفريغ الطابور نهائياً",
                    callback_data="conf_clear_do",
                )
            ],
            [
                InlineKeyboardButton(text="‹ تراجع", callback_data="conf_hub")
            ],
        ]
    )