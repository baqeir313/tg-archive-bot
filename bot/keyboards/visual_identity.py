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
    "visual_identity_hub_keyboard",
    "text_styles_keyboard",
    "link_modes_keyboard",
    "separators_selection_keyboard",
    "emojis_selection_keyboard",
    "presets_management_keyboard",
    "preset_card_keyboard",
    "cancel_to_vi_hub_keyboard",
    "live_preview_keyboard",
    "confirm_preset_delete_keyboard",
]


def visual_identity_hub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="معاينة الهوية الحالية", callback_data="vi_live_preview"),
                InlineKeyboardButton(text="مكتبة القوالب الجاهزة", callback_data="vi_presets_menu"),
            ],
            [
                InlineKeyboardButton(text="نمط الخط (Bold / Quote...)", callback_data="vi_text_style_menu"),
                InlineKeyboardButton(text="طريقة عرض الرابط", callback_data="vi_link_mode_menu"),
            ],
            [
                InlineKeyboardButton(text="اختيار / تعديل الفاصل", callback_data="vi_separators_menu"),
                InlineKeyboardButton(text="اختيار / تعديل الرمز", callback_data="vi_emojis_menu"),
            ],
            [
                InlineKeyboardButton(text="حفظ التنسيق الحالي كقالب", callback_data="vi_save_as_preset"),
            ],
            [
                InlineKeyboardButton(text="مزامنة وتحديث كافة القنوات فوراً", callback_data="vi_sync_all_channels"),
            ],
            [
                InlineKeyboardButton(text="استعادة الضبط الافتراضي (تصفير)", callback_data="vi_reset_all_defaults"),
            ],
            [
                InlineKeyboardButton(text="‹ رجوع للمركز الرئيسي", callback_data="adm_manage_content"),
                InlineKeyboardButton(text="‹ لوحة التحكم", callback_data=AdminNav(action="panel").pack()),
            ],
        ]
    )


def text_styles_keyboard(current_style: str = "normal") -> InlineKeyboardMarkup:
    styles = [
        ("bold", "عريض (Bold)"),
        ("italic", "مائل (Italic)"),
        ("underline", "تحته خط (Underline)"),
        ("spoiler", "مفسد محتوى (Spoiler)"),
        ("quote", "داخل اقتباس (Quote)"),
        ("normal", "عادي بدون تأثير"),
    ]

    buttons: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []

    for key, label in styles:
        mark = "✓ " if key == current_style else ""
        row.append(
            InlineKeyboardButton(
                text=f"{mark}{label}",
                callback_data=f"vi_set_txt_{key}",
            )
        )
        if len(row) == 2:
            buttons.append(row)
            row = []

    if row:
        buttons.append(row)

    buttons.append([
        InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def link_modes_keyboard(current_mode: str = "hyperlink") -> InlineKeyboardMarkup:
    m1_mark = "✓ " if current_mode == "hyperlink" else ""
    m2_mark = "✓ " if current_mode == "open_label" else ""
    m3_mark = "✓ " if current_mode == "button" else ""

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"{m1_mark}النص نفسه هو الرابط (Hyperlink)",
                    callback_data="vi_set_lnk_hyperlink",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"{m2_mark}كلمة 'فتح' بجانب النص هي الرابط",
                    callback_data="vi_set_lnk_open_label",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"{m3_mark}أزرار إنلاين أسفل الرسالة (Buttons)",
                    callback_data="vi_set_lnk_button",
                ),
            ],
            [
                InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub"),
            ],
        ]
    )


def separators_selection_keyboard(assets: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    keyboard: list[list[InlineKeyboardButton]] = []

    for a in assets:
        lbl = a.get("label") or ""
        text_btn = f"{a['value']} ({lbl})" if lbl else a["value"]
        keyboard.append([
            InlineKeyboardButton(
                text=text_btn,
                callback_data=f"vi_pick_sep_{a['id']}",
            )
        ])

    keyboard.extend([
        [
            InlineKeyboardButton(text="كتابة فاصل مخصص يدوياً", callback_data="vi_custom_sep_prompt"),
        ],
        [
            InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub"),
        ],
    ])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def emojis_selection_keyboard(assets: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    keyboard: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []

    for a in assets:
        val = (a.get("value") or "").strip()
        name = a.get("name") or "رمز"
        btn_text = val if val else f"({name})"
        row.append(
            InlineKeyboardButton(
                text=btn_text,
                callback_data=f"vi_pick_sym_{a['id']}",
            )
        )
        if len(row) == 4:
            keyboard.append(row)
            row = []

    if row:
        keyboard.append(row)

    keyboard.extend([
        [
            InlineKeyboardButton(text="إلغاء الرمز (بدون رمز)", callback_data="vi_pick_sym_none"),
        ],
        [
            InlineKeyboardButton(text="إرسال رمز مخصص يدوياً", callback_data="vi_custom_sym_prompt"),
        ],
        [
            InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub"),
        ],
    ])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def presets_management_keyboard(presets: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    keyboard: list[list[InlineKeyboardButton]] = []

    for p in presets:
        keyboard.append([
            InlineKeyboardButton(
                text=f"{p['name']}",
                callback_data=f"vi_apply_preset_{p['id']}",
            ),
            InlineKeyboardButton(
                text="حذف 🗑️",
                callback_data=f"vi_del_preset_{p['id']}",
            ),
        ])

    keyboard.append([
        InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub")
    ])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def preset_card_keyboard(preset_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="تطبيق هذا القالب الآن",
                    callback_data=f"vi_apply_preset_{preset_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="حذف القالب",
                    callback_data=f"vi_del_preset_{preset_id}",
                ),
                InlineKeyboardButton(
                    text="‹ رجوع للقوالب",
                    callback_data="vi_presets_menu",
                ),
            ],
        ]
    )


def cancel_to_vi_hub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ إلغاء والعودة", callback_data="vi_hub")]
        ]
    )


def live_preview_keyboard(
    link_mode: str = "hyperlink",
    sample_url: str = "https://t.me",
) -> InlineKeyboardMarkup:
    kb_buttons: list[list[InlineKeyboardButton]] = []

    if link_mode == "button":
        kb_buttons.append([
            InlineKeyboardButton(text="المحاضرة 1", url=sample_url)
        ])
        kb_buttons.append([
            InlineKeyboardButton(text="المحاضرة 2", url=sample_url)
        ])

    kb_buttons.append([
        InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub")
    ])
    return InlineKeyboardMarkup(inline_keyboard=kb_buttons)


def confirm_preset_delete_keyboard(preset_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="نعم، تأكيد حذف القالب",
                    callback_data=f"vi_del_preset_do_{preset_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ تراجع",
                    callback_data="vi_presets_menu",
                )
            ],
        ]
    )