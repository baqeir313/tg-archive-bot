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
    "main_index_hub_keyboard",
    "item_type_selection_keyboard",
    "channel_post_options_keyboard",
    "skip_or_cancel_caption_keyboard",
    "cancel_edit_caption_keyboard",
    "item_style_selection_keyboard",
    "item_link_mode_keyboard",
    "cancel_to_hub_keyboard",
    "main_index_preview_keyboard",
    "main_index_items_list_keyboard",
    "main_index_item_detail_keyboard",
    "main_index_theme_keyboard",
    "main_index_success_keyboard",
    "main_index_delete_confirm_keyboard",
]


def main_index_hub_keyboard(
    is_pinned: bool = False,
    index_url: str | None = None,
) -> InlineKeyboardMarkup:
    pin_text = "📌 التثبيت بالقناة: مفعل ✅" if is_pinned else "📌 التثبيت بالقناة: معطل ❌"

    buttons: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="👁️ معاينة الفهرست العام", callback_data="midx_preview"),
            InlineKeyboardButton(text="🔄 تحديث بالقناة", callback_data="midx_sync"),
        ],
        [
            InlineKeyboardButton(text="🚀 نشر كرسالة جديدة بالقناة", callback_data="midx_force_sync"),
        ],
        [
            InlineKeyboardButton(text="➕ إضافة بند جديد للفهرست", callback_data="midx_add_item"),
        ],
        [
            InlineKeyboardButton(text="🎨 تخصيص الهوية البصرية للفهرست", callback_data="midx_theme_dash"),
        ],
        [
            InlineKeyboardButton(text=pin_text, callback_data="midx_toggle_pin"),
        ],
        [
            InlineKeyboardButton(text="📑 استعراض وإدارة البنود الحالية", callback_data="midx_list_items"),
        ],
    ]

    if index_url:
        buttons.append([InlineKeyboardButton(text="🔗 فتح الفهرست في القناة", url=index_url)])

    buttons.append([back_to_panel_button()])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def item_type_selection_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📢 منشور للقناة (ملف / جدول / نص)",
                    callback_data="midx_type_channel_post",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔗 رابط خارجي (موقع / استمارة / قناة)",
                    callback_data="midx_type_external_url",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📝 نص وملاحظة فقط (بدون روابط)",
                    callback_data="midx_type_plain_text",
                )
            ],
            [
                InlineKeyboardButton(text="❌ إلغاء", callback_data="midx_hub")
            ],
        ]
    )


def channel_post_options_keyboard(
    is_silent: bool = False,
    is_pinned: bool = False,
) -> InlineKeyboardMarkup:
    sound_icon = "🔕" if is_silent else "🔔"
    sound_text = "الصوت: صامت" if is_silent else "الصوت: مع إشعار"
    pin_icon = "📌" if is_pinned else "📍"
    pin_text = "التثبيت: مفعل" if is_pinned else "التثبيت: معطل"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"{sound_icon} {sound_text}",
                    callback_data="midx_post_tog_sound",
                ),
                InlineKeyboardButton(
                    text=f"{pin_icon} {pin_text}",
                    callback_data="midx_post_tog_pin",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="➡️ متابعة وإرسال المحتوى",
                    callback_data="midx_post_ready_send",
                ),
            ],
            [
                InlineKeyboardButton(text="❌ إلغاء", callback_data="midx_hub"),
            ],
        ]
    )


def skip_or_cancel_caption_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="تخطي (بدون كابشن)",
                    callback_data="midx_skip_caption",
                )
            ],
            [
                InlineKeyboardButton(text="❌ إلغاء والعودة", callback_data="midx_hub")
            ],
        ]
    )


def cancel_edit_caption_keyboard(item_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❌ إلغاء التعديل",
                    callback_data=f"midx_view_{item_id}",
                )
            ]
        ]
    )


def item_style_selection_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="عريض (Bold)", callback_data="midx_style_bold"),
                InlineKeyboardButton(text="مائل (Italic)", callback_data="midx_style_italic"),
            ],
            [
                InlineKeyboardButton(text="تحته خط (Underline)", callback_data="midx_style_underline"),
                InlineKeyboardButton(text="مفسد محتوى (Spoiler)", callback_data="midx_style_spoiler"),
            ],
            [
                InlineKeyboardButton(text="داخل اقتباس (Quote)", callback_data="midx_style_quote"),
                InlineKeyboardButton(text="عادي بدون تأثير", callback_data="midx_style_normal"),
            ],
        ]
    )


def item_link_mode_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="النص نفسه هو الرابط (Hyperlink)",
                    callback_data="midx_lnk_hyperlink",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="كلمة 'فتح' بجانب النص هي الرابط",
                    callback_data="midx_lnk_open_label",
                ),
            ],
        ]
    )


def cancel_to_hub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ إلغاء والعودة", callback_data="midx_hub")]
        ]
    )


def main_index_preview_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 نشر هذا التنسيق بالقناة الآن",
                    callback_data="midx_sync",
                )
            ],
            [
                InlineKeyboardButton(text="‹ رجوع لإدارة الفهرست", callback_data="midx_hub")
            ],
        ]
    )


def main_index_items_list_keyboard(
    items: list[dict[str, Any]],
    page: int = 1,
    per_page: int = 6,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(items) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = items[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for it in current_items:
        status_icon = "🟢" if it.get("is_active") else "🔴"
        item_type = it.get("item_type")
        type_icon = "📢" if item_type == "channel_post" else "🔗" if item_type == "url" else "📝"
        title_display = str(it.get("title", ""))[:22]
        btn_text = f"{status_icon} {type_icon} {title_display}"

        buttons.append([
            InlineKeyboardButton(text=btn_text, callback_data=f"midx_view_{it['id']}")
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ السابق",
                    callback_data=f"midx_items_p{page - 1}",
                )
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=f"midx_items_p{page + 1}",
                )
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(text="➕ إضافة بند جديد", callback_data="midx_add_item"),
        InlineKeyboardButton(text="‹ رجوع للمركز", callback_data="midx_hub"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def main_index_item_detail_keyboard(
    item_id: int,
    is_active: bool = True,
    post_url: str | None = None,
    has_caption: bool = False,
) -> InlineKeyboardMarkup:
    toggle_btn_text = "🔴 تعطيل وإخفاء" if is_active else "🟢 تفعيل وإظهار"

    buttons: list[list[InlineKeyboardButton]] = []
    if post_url:
        buttons.append([InlineKeyboardButton(text="🔗 فتح الرابط في القناة", url=post_url)])

    buttons.append([
        InlineKeyboardButton(text=toggle_btn_text, callback_data=f"midx_toggle_{item_id}"),
        InlineKeyboardButton(text="🗑️ حذف نهائياً", callback_data=f"midx_del_{item_id}"),
    ])

    caption_row = [
        InlineKeyboardButton(text="✏️ تعديل الكابشن", callback_data=f"midx_edit_cap_{item_id}")
    ]
    if has_caption:
        caption_row.append(
            InlineKeyboardButton(text="🗑️ مسح الكابشن", callback_data=f"midx_clear_cap_{item_id}")
        )
    buttons.append(caption_row)

    buttons.append([
        InlineKeyboardButton(text="‹ رجوع لقائمة البنود", callback_data="midx_list_items")
    ])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def main_index_theme_keyboard(tmpl: dict[str, Any] | None = None) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✏️ تعديل الفاصل", callback_data="midx_set_sep"),
                InlineKeyboardButton(text="✏️ تعديل الرمز", callback_data="midx_set_sym"),
            ],
            [
                InlineKeyboardButton(text="✏️ تعديل الترويسة", callback_data="midx_set_hdr"),
                InlineKeyboardButton(text="✏️ تعديل كلمة 'فتح'", callback_data="midx_set_btn"),
            ],
            [
                InlineKeyboardButton(text="🔄 استعادة الافتراضي", callback_data="midx_reset_theme"),
                InlineKeyboardButton(text="‹ رجوع للمركز", callback_data="midx_hub"),
            ],
        ]
    )


def main_index_success_keyboard(post_url: str | None = None) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []

    if post_url:
        buttons.append([InlineKeyboardButton(text="🔗 فتح المنشور في القناة", url=post_url)])

    buttons.extend([
        [
            InlineKeyboardButton(text="➕ إضافة بند آخر", callback_data="midx_add_item"),
        ],
        [
            InlineKeyboardButton(
                text="📋 إدارة الفهرست الرئيسي",
                callback_data=AdminNav(action="main_index").pack(),
            ),
        ],
        [back_to_panel_button()],
    ])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def main_index_delete_confirm_keyboard(item_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔴 نعم، تأكيد الحذف النهائي",
                    callback_data=f"midx_del_confirm_{item_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ تراجع",
                    callback_data=f"midx_view_{item_id}",
                )
            ],
        ]
    )