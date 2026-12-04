import html
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from config import config

try:
    from database.connections import get_db
except ImportError:
    try:
        from database.db import get_db
    except ImportError:
        from database import get_db

logger = logging.getLogger(__name__)

VALID_CONTENT_KINDS: Set[str] = {"lecture", "lab", "summary", "lab_summary", "guide"}
MAX_BATCH_SIZE: int = 500
MAX_TITLE_LENGTH: int = 120
MAX_SUBJECT_LENGTH: int = 80
MIN_SUBJECT_LENGTH: int = 2


@dataclass
class ItemValidationResult:
    is_valid: bool
    error_reason: Optional[str] = None
    item: Any = None


@dataclass
class ValidationReport:
    is_valid: bool
    total_checked: int = 0
    passed_count: int = 0
    failed_count: int = 0
    conflicts_count: int = 0
    valid_items: List[Any] = field(default_factory=list)
    invalid_items: List[Dict[str, Any]] = field(default_factory=list)
    conflicts_preview: List[Dict[str, Any]] = field(default_factory=list)
    subjects_summary: Dict[str, int] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def _get_item_attr(item: Any, attr: str, fallback: Any = None) -> Any:
    """استخراج الخاصية بأمان سواء كان العنصر كائناً أو قاموساً."""
    if isinstance(item, dict):
        val = item.get(attr)
    else:
        val = getattr(item, attr, None)
    return fallback if val is None else val


def is_valid_telegram_url(url: str) -> bool:
    """
    التحقق المرن من روابط تيليجرام:
    يدعم القنوات العامة، القنوات الخاصة المغلقة (c/...)، والروابط المتضمنة وسوم مثل (?single).
    """
    if not url or not isinstance(url, str):
        return False
    clean = url.strip()
    pattern = r"^https?://(?:www\.)?t\.me/(?:c/\d+|[a-zA-Z0-9_]{3,64})/\d+(?:[/?][^\s]*)?$"
    return bool(re.match(pattern, clean, re.IGNORECASE))


def validate_candidate_fields(candidate: Any) -> ItemValidationResult:
    subj_name = _get_item_attr(candidate, "subject_name", "") or ""
    clean_subj = str(subj_name).strip()

    if len(clean_subj) < MIN_SUBJECT_LENGTH:
        return ItemValidationResult(
            is_valid=False,
            error_reason=f"اسم المادة قصير جداً (أقل من {MIN_SUBJECT_LENGTH} أحرف)",
            item=candidate,
        )
    if len(clean_subj) > MAX_SUBJECT_LENGTH:
        return ItemValidationResult(
            is_valid=False,
            error_reason=f"اسم المادة طويل جداً (يتجاوز {MAX_SUBJECT_LENGTH} حرفاً)",
            item=candidate,
        )

    kind = str(_get_item_attr(candidate, "content_kind", "")).strip().lower()
    if kind not in VALID_CONTENT_KINDS:
        return ItemValidationResult(
            is_valid=False,
            error_reason=f"نوع المحتوى '{kind}' غير مدعوم (المسموح: {', '.join(VALID_CONTENT_KINDS)})",
            item=candidate,
        )

    number = _get_item_attr(candidate, "item_number", None)
    if number is None:
        number = _get_item_attr(candidate, "lecture_number", None)

    try:
        num_int = int(number)
        if num_int <= 0 or num_int > 2000:
            raise ValueError
    except (TypeError, ValueError):
        return ItemValidationResult(
            is_valid=False,
            error_reason=f"رقم العنصر غير صالح: '{number}' (يجب أن يكون رقماً موجباً بين 1 و 2000)",
            item=candidate,
        )

    url = str(_get_item_attr(candidate, "url", "") or "").strip()
    file_id = _get_item_attr(candidate, "file_id", None)

    if not url and not file_id:
        return ItemValidationResult(
            is_valid=False,
            error_reason="يجب توفير رابط تيليجرام صالح أو معرف ملف مرفوع",
            item=candidate,
        )

    if url and not is_valid_telegram_url(url) and not file_id:
        return ItemValidationResult(
            is_valid=False,
            error_reason=f"رابط تيليجرام غير مطابق للصيغة: {url[:45]}",
            item=candidate,
        )

    title = str(_get_item_attr(candidate, "title", "") or "").strip()
    if title and len(title) > MAX_TITLE_LENGTH:
        if isinstance(candidate, dict):
            candidate["title"] = title[:MAX_TITLE_LENGTH].strip()
        else:
            setattr(candidate, "title", title[:MAX_TITLE_LENGTH].strip())

    return ItemValidationResult(is_valid=True, item=candidate)


async def validate_hierarchy(
    dept_id: int,
    stage: int,
    course: int,
    db_path: Optional[str] = None,
) -> Tuple[bool, Optional[str]]:
    if not isinstance(dept_id, int) or dept_id <= 0:
        return False, "معرف القسم الأكاديمي غير صالح."

    if not isinstance(stage, int) or stage < 1 or stage > 6:
        return False, "رقم المرحلة الدراسية يجب أن يكون بين 1 و 6."

    if not isinstance(course, int) or course not in (1, 2, 3):
        return False, "رقم الكورس/الفصل يجب أن يكون 1 أو 2 أو 3."

    database_path = db_path or config.database_path
    async with get_db(database_path) as conn:
        async with conn.execute(
            "SELECT id, name FROM departments WHERE id = ? LIMIT 1;",
            (dept_id,),
        ) as cur:
            row = await cur.fetchone()
            if not row:
                return False, f"القسم الأكاديمي برقم {dept_id} غير موجود بقاعدة البيانات."

    return True, None


def resolve_batch_duplicates(candidates: List[Any]) -> Tuple[List[Any], List[Dict[str, Any]]]:
    """تصفية التكرارات المتطابقة لنفس المحاضرة داخل الحزمة الواحدة واعتماد أحدث رابط."""
    seen: Dict[Tuple[str, str, int], Any] = {}
    valid: List[Any] = []
    internal_duplicates: List[Dict[str, Any]] = []

    for c in candidates:
        subj = str(_get_item_attr(c, "subject_name", "")).strip().lower()
        kind = str(_get_item_attr(c, "content_kind", "")).strip().lower()
        num = _get_item_attr(c, "item_number", 0) or _get_item_attr(c, "lecture_number", 0)

        key = (subj, kind, int(num))

        if key in seen:
            prior = seen[key]
            internal_duplicates.append(
                {
                    "subject": _get_item_attr(c, "subject_name"),
                    "kind": kind,
                    "number": num,
                    "url_first": _get_item_attr(prior, "url"),
                    "url_duplicate": _get_item_attr(c, "url"),
                    "reason": "تكرار نفس المحاضرة داخل الحزمة المستلمة (تم اعتماد أحدث رابط)",
                }
            )
            # استبدال العنصر القديم بالجديد داخل الدفعة
            seen[key] = c
        else:
            seen[key] = c

    valid = list(seen.values())
    return valid, internal_duplicates


async def preflight_import_check(
    dept_id: int,
    stage: int,
    course: int,
    candidates: List[Any],
    db_path: Optional[str] = None,
) -> ValidationReport:
    """
    فحص الجاهزية المسبقة للاستيراد:
    - التحقق الديناميكي من مخطط قاعدة البيانات (PRAGMA table_info).
    - إذا كان الرابط القديم هو ذاته الرابط الجديد المستورد، يُعتبر عنصراً سليماً وليس تعارضاً.
    - عزل التعارضات الحقيقية فقط لضمان سلامة الفهرسة.
    """
    report = ValidationReport(is_valid=True)
    report.total_checked = len(candidates)

    if not candidates:
        report.is_valid = False
        report.errors.append("حزمة الاستيراد فارغة ولا تحتوي على أي عناصر.")
        return report

    if len(candidates) > MAX_BATCH_SIZE:
        report.is_valid = False
        report.errors.append(f"حجم الدفعة يتجاوز الحد الأقصى المسموح ({MAX_BATCH_SIZE} عنصر). يرجى تجزئة الأرشيف.")
        return report

    database_path = db_path or config.database_path
    hier_valid, hier_err = await validate_hierarchy(dept_id, stage, course, db_path=database_path)
    if not hier_valid:
        report.is_valid = False
        report.errors.append(hier_err or "خطأ في تحديد القسم أو المرحلة أو الكورس.")
        return report

    deduped_candidates, intra_dups = resolve_batch_duplicates(candidates)
    for d in intra_dups:
        report.warnings.append(
            f"تم تحديث تكرار داخلي للمادة '{d['subject']}' ({d['kind']} #{d['number']})"
        )

    field_validated: List[Any] = []
    for item in deduped_candidates:
        check = validate_candidate_fields(item)
        if check.is_valid:
            field_validated.append(check.item)
        else:
            report.failed_count += 1
            report.invalid_items.append(
                {
                    "item": item,
                    "reason": check.error_reason or "فشل التحقق من الحقول",
                }
            )

    async with get_db(database_path) as conn:
        # فحص بنية الجداول ديناميكياً
        async with conn.execute("PRAGMA table_info(subjects);") as cur:
            s_cols = {r[1] if isinstance(r, tuple) else r["name"] for r in await cur.fetchall()}
        year_col = "academic_year" if "academic_year" in s_cols else "stage"

        async with conn.execute("PRAGMA table_info(lectures);") as cur:
            l_cols = {r[1] if isinstance(r, tuple) else r["name"] for r in await cur.fetchall()}
        col_kind = "content_kind" if "content_kind" in l_cols else ("content_type" if "content_type" in l_cols else "type")
        col_num = "item_number" if "item_number" in l_cols else ("lecture_number" if "lecture_number" in l_cols else "number")
        col_url = "post_url" if "post_url" in l_cols else ("message_url" if "message_url" in l_cols else "url")

        for it in field_validated:
            subj_name = str(_get_item_attr(it, "subject_name", "")).strip()
            report.subjects_summary[subj_name] = report.subjects_summary.get(subj_name, 0) + 1

            kind = str(_get_item_attr(it, "content_kind", "lecture"))
            num = int(_get_item_attr(it, "item_number", 0) or _get_item_attr(it, "lecture_number", 1))
            file_uid = _get_item_attr(it, "file_unique_id")
            cand_url = str(_get_item_attr(it, "url", "") or "").strip()

            # البحث عن معرف المادة
            async with conn.execute(
                f"""
                SELECT id FROM subjects
                WHERE department_id = ? AND {year_col} = ? AND course = ? AND name = ? COLLATE NOCASE
                LIMIT 1;
                """,
                (dept_id, stage, course, subj_name),
            ) as cur:
                sub_row = await cur.fetchone()

            existing = None
            if sub_row:
                subject_id = sub_row["id"]
                async with conn.execute(
                    f"""
                    SELECT id, {col_num} AS item_number, {col_url} AS post_url, title
                    FROM lectures
                    WHERE subject_id = ? AND {col_kind} = ? AND {col_num} = ?
                    LIMIT 1;
                    """,
                    (subject_id, kind, num),
                ) as cur_lec:
                    existing = await cur_lec.fetchone()

                if not existing and "file_unique_id" in l_cols and file_uid:
                    async with conn.execute(
                        f"""
                        SELECT id, {col_num} AS item_number, {col_url} AS post_url, title
                        FROM lectures
                        WHERE subject_id = ? AND file_unique_id = ?
                        LIMIT 1;
                        """,
                        (subject_id, file_uid),
                    ) as cur_f:
                        existing = await cur_f.fetchone()

            if existing:
                exist_url = str(existing["post_url"] or "").strip()

                # إذا كان الرابط المسجل هو نفسه الرابط المستورد، فهذا ليس تعارضاً بل تحديث مباشر
                if exist_url and cand_url and exist_url == cand_url:
                    report.valid_items.append(it)
                    report.passed_count += 1
                else:
                    report.conflicts_count += 1
                    report.conflicts_preview.append(
                        {
                            "candidate": it,
                            "existing_lecture_id": existing["id"],
                            "existing_number": existing["item_number"],
                            "existing_url": exist_url,
                            "existing_title": existing["title"] or "",
                        }
                    )
            else:
                report.valid_items.append(it)
                report.passed_count += 1

    if report.failed_count > 0 and report.passed_count == 0 and report.conflicts_count == 0:
        report.is_valid = False
        report.errors.append("كافة العناصر المرشحة غير صالحة ولا يمكن استيرادها.")

    return report


def format_validation_report_text(report: ValidationReport) -> str:
    status_emoji = "✅" if report.is_valid and report.conflicts_count == 0 else ("⚠️" if report.is_valid else "❌")

    lines = [
        f"{status_emoji} <b>تقرير فحص وتدقيق حزمة الاستيراد:</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
        f"• إجمالي العناصر المستلمة: <b>{report.total_checked}</b>",
        f"• عناصر جاهزة للاستيراد المباشر: <b>{report.passed_count}</b>",
        f"• تعارضات مكتشفة: <b>{report.conflicts_count}</b>",
        f"• عناصر غير صالحة تم استبعادها: <b>{report.failed_count}</b>",
        f"• عدد المواد الدراسية المكتشفة: <b>{len(report.subjects_summary)}</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
    ]

    if report.subjects_summary:
        lines.append("📚 <b>توزيع المواد المكتشفة:</b>")
        for subj, count in sorted(report.subjects_summary.items(), key=lambda x: x[1], reverse=True)[:6]:
            lines.append(f"  └── <i>{html.escape(subj)}</i>: <b>{count}</b> ملف")
        if len(report.subjects_summary) > 6:
            lines.append(f"  └── ... و {len(report.subjects_summary) - 6} مواد أخرى")
        lines.append("━━━━━━━━━━━━━━━━━━━━━")

    if report.conflicts_preview:
        lines.append("⚠️ <b>أول التعارضات المكتشفة:</b>")
        for c in report.conflicts_preview[:3]:
            cand = c["candidate"]
            s_name = _get_item_attr(cand, "subject_name", "")
            c_kind = _get_item_attr(cand, "content_kind", "")
            c_num = _get_item_attr(cand, "item_number", "")
            lines.append(
                f"  └── {html.escape(str(s_name))}: {c_kind} #{c_num}"
            )
        if len(report.conflicts_preview) > 3:
            lines.append(f"  └── ... و {len(report.conflicts_preview) - 3} تعارضات أخرى ستعالج تلقائياً أو عبر المشرف")
        lines.append("━━━━━━━━━━━━━━━━━━━━━")

    if report.errors:
        lines.append("❌ <b>أخطاء تمنع العملية:</b>")
        for err in report.errors:
            lines.append(f"• {html.escape(err)}")

    if report.warnings and not report.errors:
        lines.append("<i>💡 ملاحظة: العناصر النظيفة ستُنشر فوراً، مع تحديث فهارس القنوات تلقائياً.</i>")

    return "\n".join(lines)