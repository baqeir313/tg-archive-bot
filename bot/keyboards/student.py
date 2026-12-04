"""Stateless student buttons; callbacks contain identifiers, never file IDs."""

import re
from urllib.parse import urlsplit

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.keyboards.common import COURSE_LABELS, YEAR_LABELS
from bot.keyboards.navigation import AdminNav
from database.student_catalog import PAGE_SIZE, page_bounds


class StudentNav(CallbackData, prefix="std"):
    action: str
    dept_id: int = 0
    stage: int = 0
    course: int = 0
    subject_id: int = 0
    lecture_id: int = 0
    page: int = 1


def clean_label(value: object, limit: int = 80) -> str:
    text = re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", str(value or ""))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def safe_url(value: object) -> str:
    text = str(value or "").strip()
    try:
        parsed = urlsplit(text)
        if parsed.scheme in {"http", "https"} and parsed.hostname and not re.search(r"\s", text):
            return text
    except ValueError:
        pass
    return ""


def button(text: str, action: str, **kwargs: int) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=StudentNav(action=action, **kwargs).pack())


def _pager(action: str, page: int, pages: int, **kwargs: int) -> list[InlineKeyboardButton]:
    if pages <= 1:
        return []
    row = []
    if page > 1:
        row.append(button("‹ السابق", action, page=page - 1, **kwargs))
    row.append(button(f"{page} / {pages}", "noop"))
    if page < pages:
        row.append(button("التالي ›", action, page=page + 1, **kwargs))
    return row


def _finish(rows: list, admin: bool) -> InlineKeyboardMarkup:
    if admin:
        rows.append([InlineKeyboardButton(
            text="‹ لوحة الإدارة", callback_data=AdminNav(action="panel").pack(),
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def departments_keyboard(departments: list[dict], page: int = 1, admin: bool = False) -> InlineKeyboardMarkup:
    page, pages = page_bounds(len(departments), page)
    items = departments[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
    rows = [[button("🏛️ " + clean_label(item["name"]), "pick_dept", dept_id=item["id"])] for item in items]
    if nav := _pager("change_settings", page, pages):
        rows.append(nav)
    rows.append([button("‹ الرجوع لموادي", "home")])
    return _finish(rows, admin)


def stages_keyboard(dept_id: int, admin: bool = False) -> InlineKeyboardMarkup:
    rows = [[button(YEAR_LABELS[stage], "pick_stage", dept_id=dept_id, stage=stage)] for stage in (1, 2, 3, 4)]
    rows.append([button("‹ رجوع للأقسام", "change_settings")])
    return _finish(rows, admin)


def courses_keyboard(dept_id: int, stage: int, admin: bool = False) -> InlineKeyboardMarkup:
    rows = [[button(COURSE_LABELS[course], "pick_course", dept_id=dept_id, stage=stage, course=course)] for course in (1, 2)]
    rows.append([button("‹ رجوع للمراحل", "pick_dept", dept_id=dept_id)])
    return _finish(rows, admin)


def subjects_keyboard(
    subjects: list[dict], dept_id: int, stage: int, course: int,
    page: int = 1, pages: int = 1, admin: bool = False,
) -> InlineKeyboardMarkup:
    rows = [[button("📚 " + clean_label(item["name"]), "open_subj", subject_id=item["id"])] for item in subjects]
    if nav := _pager("subjects", page, pages, dept_id=dept_id, stage=stage, course=course):
        rows.append(nav)
    rows.append([button("🔄 تحديث المواد", "subjects", dept_id=dept_id, stage=stage, course=course, page=page)])
    rows.append([button("🔁 تغيير الكورس", "pick_stage", dept_id=dept_id, stage=stage)])
    rows.append([button("⚙️ تغيير القسم والمرحلة", "change_settings")])
    return _finish(rows, admin)


def lecture_label(item: dict) -> str:
    kind = item.get("content_kind") or "lecture"
    number = int(item.get("item_number") or 0)
    end = int(item.get("number_end") or 0)
    part = int(item.get("part_number") or 0)
    title = clean_label(item.get("title"), 55)
    if kind == "guide":
        label = "📑 المصدر" + (f" {number}" if number else "")
        if part:
            label += f" — الجزء {part}"
    else:
        icon, tag = {"lecture": ("📘", "Lec"), "lab": ("📗", "Lab"), "summary": ("📝", "Lec Sum"), "lab_summary": ("🧪", "Lab Sum")}.get(kind, ("📄", "File"))
        value = f"{number:02d}" if number else "—"
        if end > number > 0:
            value += f"–{end:02d}"
        english = f"{tag} {value}" + (f" — Part {part}" if part else "")
        label = f"{icon} \u2066{english}\u2069"
    if item.get("attachment") == "appendix":
        label += " — ملحق"
    if title and not re.fullmatch(r"(?:part|الجزء|جزء)\s*" + str(part), title, re.I):
        label += f" — \u2068{title}\u2069"
    return label


def lectures_keyboard(
    subject: dict, lectures: list[dict], index_url: str = "",
    page: int = 1, pages: int = 1, admin: bool = False,
) -> InlineKeyboardMarkup:
    rows = []
    if url := safe_url(index_url):
        rows.append([InlineKeyboardButton(text="🔗 فتح فهرس المادة بالقناة", url=url)])
    rows.extend([[button(lecture_label(item), "get_lec", lecture_id=item["id"])] for item in lectures])
    if nav := _pager("open_subj", page, pages, subject_id=subject["id"]):
        rows.append(nav)
    rows.append([button("🔄 تحديث المحاضرات", "open_subj", subject_id=subject["id"], page=page)])
    rows.append([button("‹ رجوع للمواد", "subjects", dept_id=subject["department_id"], stage=subject["academic_year"], course=subject["course"])])
    return _finish(rows, admin)
