from aiogram.filters.callback_data import CallbackData

__all__ = [
    "PubNav",
    "AdminNav",
    "PrefNav",
    "BroadcastNav",
]


class PubNav(CallbackData, prefix="pb"):
    action: str
    dept_id: int = 0
    year: int = 0
    course: int = 0
    subject_id: int = 0
    content_kind: str = ""
    item_number: int = 0
    page: int = 1


class AdminNav(CallbackData, prefix="adm"):
    action: str
    dept_id: int = 0
    year: int = 0
    course: int = 0
    subject_id: int = 0
    lecture_id: int = 0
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