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


EXAM_TYPE_LABELS: dict[str, str] = {
    "mid": "🟡 ميد (Mid)",
    "final": "🔴 فاينل (Final)",
    "quiz": "🟣 كويز (Quiz)",
    "review": "🔵 مراجعة (Review)",
}
EXAM_TYPE_SHORT: dict[str, str] = {
    "mid": "ميد",
    "final": "فاينل",
    "quiz": "كويز",
    "review": "مراجعة",
}
COLLEGE_LABELS: dict[str, str] = {
    "excellence": "كلية التميز",
    "ai": "كلية الذكاء الاصطناعي",
}


def encode_college_scope(scope: str) -> str:
    return "ai" if str(scope or "").strip().lower() == "ai" else "ex"


def decode_college_scope(code: str) -> str | None:
    raw = str(code or "").strip().lower()
    if raw == "ai":
        return "ai"
    if raw in ("ex", "excellence"):
        return "excellence"
    return None


def exam_college_cb(college_scope: str) -> str:
    return f"std:exc:{encode_college_scope(college_scope)}"


def exam_years_cb(college_scope: str, dept_id: int, stage: int) -> str:
    return f"std:exy:{encode_college_scope(college_scope)}:{int(dept_id)}:{int(stage)}"


def exam_list_cb(college_scope: str, dept_id: int, stage: int, exam_type: str, page: int = 1) -> str:
    return f"std:exl:{encode_college_scope(college_scope)}:{int(dept_id)}:{int(stage)}:{exam_type}:{max(1, int(page))}"


def exam_get_cb(summary_id: int) -> str:
    return f"std:exg:{int(summary_id)}"


def subjects_keyboard(
    subjects: list[dict], dept_id: int, stage: int, course: int,
    page: int = 1, pages: int = 1, admin: bool = False,
    has_exam_summaries: bool = False,
) -> InlineKeyboardMarkup:
    rows = [[button("📚 " + clean_label(item["name"]), "open_subj", subject_id=item["id"])] for item in subjects]
    if nav := _pager("subjects", page, pages, dept_id=dept_id, stage=stage, course=course):
        rows.append(nav)
    if has_exam_summaries:
        rows.append([button("📝 ملخصات الامتحانات", "exam_types", dept_id=dept_id, stage=stage, course=course)])
    rows.append([button("🔄 تحديث المواد", "subjects", dept_id=dept_id, stage=stage, course=course, page=page)])
    rows.append([button("🔁 تغيير الكورس", "pick_stage", dept_id=dept_id, stage=stage)])
    rows.append([button("⚙️ تغيير القسم والمرحلة", "change_settings")])
    return _finish(rows, admin)


def _exam_pager(
    college_scope: str, dept_id: int, stage: int, exam_type: str, page: int, pages: int,
) -> list[InlineKeyboardButton]:
    if pages <= 1:
        return []
    row: list[InlineKeyboardButton] = []
    if page > 1:
        row.append(InlineKeyboardButton(
            text="‹ السابق",
            callback_data=exam_list_cb(college_scope, dept_id, stage, exam_type, page - 1),
        ))
    row.append(button(f"{page} / {pages}", "noop"))
    if page < pages:
        row.append(InlineKeyboardButton(
            text="التالي ›",
            callback_data=exam_list_cb(college_scope, dept_id, stage, exam_type, page + 1),
        ))
    return row


def exam_colleges_keyboard(colleges: list[dict], admin: bool = False) -> InlineKeyboardMarkup:
    rows = []
    for item in colleges:
        scope = str(item.get("college_scope") or "")
        if scope not in COLLEGE_LABELS:
            continue
        icon = "🤖" if scope == "ai" else "🏛️"
        cnt = int(item.get("count") or 0)
        label = clean_label(item.get("label") or COLLEGE_LABELS[scope], 45)
        rows.append([InlineKeyboardButton(
            text=f"{icon} {label} ({cnt})",
            callback_data=exam_college_cb(scope),
        )])
    rows.append([button("‹ الرجوع لموادي", "home")])
    return _finish(rows, admin)


def exam_years_keyboard(
    years: list[int], college_scope: str, dept_id: int = 0, admin: bool = False,
) -> InlineKeyboardMarkup:
    rows = []
    for yr in years:
        y = int(yr)
        if y in YEAR_LABELS:
            rows.append([InlineKeyboardButton(
                text=YEAR_LABELS[y],
                callback_data=exam_years_cb(college_scope, dept_id, y),
            )])
    rows.append([button("‹ رجوع للكليات", "exam_colleges")])
    rows.append([button("‹ الرجوع لموادي", "home")])
    return _finish(rows, admin)


def exam_types_keyboard(
    exam_types: list[str], college_scope: str, stage: int,
    dept_id: int = 0, course: int = 0, admin: bool = False,
    has_other_colleges: bool = False,
) -> InlineKeyboardMarkup:
    rows = []
    for et in exam_types:
        key = str(et or "").lower()
        if key not in EXAM_TYPE_LABELS:
            continue
        rows.append([InlineKeyboardButton(
            text=EXAM_TYPE_LABELS[key],
            callback_data=exam_list_cb(college_scope, dept_id, stage, key, 1),
        )])
    if has_other_colleges:
        rows.append([button("🏛️ تصفّح ملخصات الكليات", "exam_colleges")])
    if dept_id > 0 and course in COURSE_LABELS:
        rows.append([button("‹ رجوع للمواد", "subjects", dept_id=dept_id, stage=stage, course=course)])
    else:
        rows.append([InlineKeyboardButton(text="‹ رجوع للمراحل", callback_data=exam_college_cb(college_scope))])
    return _finish(rows, admin)


def exam_summary_label(item: dict) -> str:
    subj = clean_label(item.get("subject_name") or "مادة", 34)
    branch = "عملي" if str(item.get("branch") or "").lower() == "lab" else "نظري"
    title = clean_label(item.get("title") or "", 28)
    file_count = int(item.get("file_count") or 0)
    parts = [f"📝 {subj} ({branch})"]
    if title and title != subj:
        parts.append(title)
    if file_count > 1:
        parts.append(f"[{file_count} ملفات]")
    return clean_label(" — ".join(parts), 64)


def exam_summaries_keyboard(
    summaries: list[dict], college_scope: str, dept_id: int, stage: int,
    exam_type: str, page: int = 1, pages: int = 1, admin: bool = False,
) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(
        text=exam_summary_label(item),
        callback_data=exam_get_cb(int(item["id"])),
    )] for item in summaries]
    if nav := _exam_pager(college_scope, dept_id, stage, exam_type, page, pages):
        rows.append(nav)
    rows.append([InlineKeyboardButton(
        text="‹ رجوع لأنواع الملخصات",
        callback_data=exam_years_cb(college_scope, dept_id, stage),
    )])
    rows.append([button("‹ الرجوع لموادي", "home")])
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
