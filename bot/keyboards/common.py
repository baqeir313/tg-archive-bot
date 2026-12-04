from typing import Any
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

try:
    from .navigation import AdminNav, PubNav, BroadcastNav, PrefNav
except ImportError:
    try:
        from bot.keyboards.navigation import AdminNav, PubNav, BroadcastNav, PrefNav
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

        class PubNav(CallbackData, prefix="pb"):
            action: str
            dept_id: int = 0
            year: int = 0
            course: int = 0
            subject_id: int = 0
            content_kind: str = ""
            item_number: int = 0
            page: int = 1

        class PrefNav(CallbackData, prefix="pr"):
            action: str
            dept_id: int = 0
            year: int = 0
            course: int = 0

        class BroadcastNav(CallbackData, prefix="bc"):
            action: str
            target: str = ""
            silent: int = 0

YEAR_LABELS: dict[int, str] = {
    1: "المرحلة الأولى",
    2: "المرحلة الثانية",
    3: "المرحلة الثالثة",
    4: "المرحلة الرابعة",
}

COURSE_LABELS: dict[int, str] = {
    1: "الكورس الأول",
    2: "الكورس الثاني",
}

KIND_LABELS: dict[str, str] = {
    "lecture": "محاضرة (Lec)",
    "lab": "مختبر (Lab)",
    "summary": "ملخص محاضرة (Lec)",
    "lab_summary": "ملخص مختبر (Lab)",
    "guide": "مصدر (Guide)",
}

KIND_ICONS: dict[str, str] = {
    "lecture": "📘",
    "lab": "📗",
    "summary": "📝",
    "lab_summary": "🧪",
    "guide": "📑",
}


def cancel_admin_keyboard(
    action_tag: str = "panel",
    text: str = "❌ إلغاء والعودة",
    **kwargs: Any,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=text,
                    callback_data=AdminNav(action=action_tag, **kwargs).pack(),
                )
            ]
        ]
    )


def cancel_keyboard(text: str = "❌ إلغاء") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=text,
                    callback_data=PubNav(action="cancel").pack(),
                )
            ]
        ]
    )


def back_to_panel_button(text: str = "‹ رجوع للوحة التحكم") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=AdminNav(action="panel").pack())


def close_panel_button(text: str = "❌ إغلاق اللوحة") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=AdminNav(action="close").pack())


def noop_button(text: str = "•") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data="noop")


def confirmation_keyboard(
    confirm_callback: str,
    cancel_action: str = "panel",
    confirm_text: str = "✅ تأكيد",
    cancel_text: str = "❌ تراجع",
    **cancel_kwargs: Any,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=confirm_text, callback_data=confirm_callback),
                InlineKeyboardButton(
                    text=cancel_text,
                    callback_data=AdminNav(action=cancel_action, **cancel_kwargs).pack(),
                ),
            ]
        ]
    )


__all__ = [
    "YEAR_LABELS",
    "COURSE_LABELS",
    "KIND_LABELS",
    "KIND_ICONS",
    "cancel_admin_keyboard",
    "cancel_keyboard",
    "back_to_panel_button",
    "close_panel_button",
    "noop_button",
    "confirmation_keyboard",
]