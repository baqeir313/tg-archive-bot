from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

try:
    from .navigation import AdminNav
except ImportError:
    try:
        from bot.keyboards.navigation import AdminNav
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

try:
    from .common import back_to_panel_button, noop_button
except ImportError:
    try:
        from bot.keyboards.common import back_to_panel_button, noop_button
    except ImportError:
        def back_to_panel_button(text: str = "‹ رجوع للوحة التحكم") -> InlineKeyboardButton:
            return InlineKeyboardButton(text=text, callback_data=AdminNav(action="panel").pack())

        def noop_button(text: str = "•") -> InlineKeyboardButton:
            return InlineKeyboardButton(text=text, callback_data="noop")


def tracking_pagination_keyboard(
    action_type: str,
    page: int,
    total_pages: int,
    switch_label: str,
    switch_action: str,
) -> InlineKeyboardMarkup:
    total_pages = max(1, total_pages)
    page = max(1, min(page, total_pages))
    buttons: list[list[InlineKeyboardButton]] = []

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ الأحدث",
                    callback_data=AdminNav(action=action_type, page=page - 1).pack(),
                )
            )
        nav_row.append(noop_button(f"{page} / {total_pages}"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="الأقدم ›",
                    callback_data=AdminNav(action=action_type, page=page + 1).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text=switch_label,
            callback_data=AdminNav(action=switch_action, page=1).pack(),
        )
    ])
    buttons.append([back_to_panel_button()])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def audit_log_keyboard(page: int = 1, total_pages: int = 1) -> InlineKeyboardMarkup:
    return tracking_pagination_keyboard(
        action_type="audit_log",
        page=page,
        total_pages=total_pages,
        switch_label="👥 عرض سجل استخدام البوت",
        switch_action="bot_usage",
    )


def bot_usage_keyboard(page: int = 1, total_pages: int = 1) -> InlineKeyboardMarkup:
    return tracking_pagination_keyboard(
        action_type="bot_usage",
        page=page,
        total_pages=total_pages,
        switch_label="📝 عرض سجل العمليات الإدارية",
        switch_action="audit_log",
    )


__all__ = [
    "tracking_pagination_keyboard",
    "audit_log_keyboard",
    "bot_usage_keyboard",
]