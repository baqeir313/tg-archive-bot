import csv
import html
import io
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Union

from config import config

try:
    from database.connections import get_db
except ImportError:
    try:
        from database.db import get_db
    except ImportError:
        from database import get_db

try:
    from bot.services.import_engine.import_conflicts import ensure_conflicts_table
except ImportError:
    try:
        from .import_conflicts import ensure_conflicts_table
    except ImportError:
        try:
            from import_conflicts import ensure_conflicts_table
        except ImportError:
            async def ensure_conflicts_table() -> None:
                pass

logger = logging.getLogger(__name__)


@dataclass
class ImportJobReport:
    job_id: str
    department_id: int
    department_name: str
    academic_year: int
    course: int
    admin_id: int
    total_conflicts: int = 0
    conflicts_resolved: int = 0
    conflicts_pending: int = 0
    kinds_breakdown: Dict[str, int] = field(default_factory=dict)
    subjects_breakdown: Dict[str, int] = field(default_factory=dict)
    resolutions_breakdown: Dict[str, int] = field(default_factory=dict)
    created_at: str = ""
    latest_resolution_at: Optional[str] = None
    is_fully_resolved: bool = False


def _get_val(row: Any, key: str, fallback: Any = None) -> Any:
    """استخراج القيمة بأمان سواء كان الصف dict أو aiosqlite.Row."""
    try:
        if isinstance(row, dict):
            val = row.get(key)
        elif hasattr(row, "keys") and key in row.keys():
            val = row[key]
        else:
            val = None
        return fallback if val is None else val
    except Exception:
        return fallback


async def generate_job_report(job_id: str) -> Optional[ImportJobReport]:
    """
    توليد تقرير شامل لجلسة الاستيراد مع ربط مرن بين جدول التعارضات وجداول
    المواد والأقسام لمنع غياب البيانات أو ظهور أخطاء في الحقول الفارغة.
    """
    if not job_id:
        return None

    await ensure_conflicts_table()

    query_conflicts = """
    SELECT 
        c.*,
        COALESCE(NULLIF(d.name, ''), 'غير محدد') as dept_name,
        COALESCE(NULLIF(c.department_id, 0), s.department_id, 0) as resolved_department_id,
        COALESCE(NULLIF(c.subject_name, ''), s.name, 'المحتوى العام') as resolved_subject_name,
        COALESCE(NULLIF(c.academic_year, 0), s.academic_year, 1) as resolved_academic_year,
        COALESCE(NULLIF(c.course, 0), s.course, 1) as resolved_course
    FROM import_conflicts c
    LEFT JOIN subjects s ON s.id = c.subject_id
    LEFT JOIN departments d ON d.id = COALESCE(NULLIF(c.department_id, 0), s.department_id)
    WHERE c.job_id = ?;
    """

    async with get_db(config.database_path) as conn:
        async with conn.execute(query_conflicts, (job_id,)) as cur:
            rows = await cur.fetchall()

    if not rows:
        return None

    first = rows[0]
    report = ImportJobReport(
        job_id=str(job_id),
        department_id=int(_get_val(first, "resolved_department_id", 0)),
        department_name=str(_get_val(first, "dept_name", "غير محدد")),
        academic_year=int(_get_val(first, "resolved_academic_year", 1)),
        course=int(_get_val(first, "resolved_course", 1)),
        admin_id=int(_get_val(first, "admin_id", 0)),
        total_conflicts=len(rows),
        created_at=str(_get_val(first, "created_at", "")),
    )

    resolved_count = 0
    pending_count = 0
    latest_resolved = None

    for r in rows:
        st = str(_get_val(r, "status", "pending"))
        if st in ("resolved", "replaced", "kept_old", "kept_both"):
            resolved_count += 1
            action = _get_val(r, "resolution_action") or st
            report.resolutions_breakdown[action] = report.resolutions_breakdown.get(action, 0) + 1
            
            res_at = _get_val(r, "resolved_at")
            if res_at and (latest_resolved is None or str(res_at) > latest_resolved):
                latest_resolved = str(res_at)
        else:
            pending_count += 1

        k = str(_get_val(r, "content_kind", "lecture"))
        report.kinds_breakdown[k] = report.kinds_breakdown.get(k, 0) + 1

        s = str(_get_val(r, "resolved_subject_name", "المحتوى العام"))
        report.subjects_breakdown[s] = report.subjects_breakdown.get(s, 0) + 1

    report.conflicts_resolved = resolved_count
    report.conflicts_pending = pending_count
    report.latest_resolution_at = latest_resolved
    report.is_fully_resolved = pending_count == 0

    return report


async def get_recent_jobs(limit: int = 10, admin_id: Optional[int] = None) -> List[ImportJobReport]:
    """استرجاع تقارير الجلسات الأخيرة مع تصفية المعرفات الفارغة."""
    await ensure_conflicts_table()
    conditions = ["job_id IS NOT NULL", "job_id != ''"]
    params: List[Any] = []

    if admin_id is not None:
        conditions.append("admin_id = ?")
        params.append(admin_id)

    where_clause = f"WHERE {' AND '.join(conditions)}"

    query = f"""
    SELECT job_id, MAX(id) as max_id
    FROM import_conflicts
    {where_clause}
    GROUP BY job_id
    ORDER BY max_id DESC
    LIMIT ?;
    """
    params.append(limit)

    reports = []
    async with get_db(config.database_path) as conn:
        async with conn.execute(query, tuple(params)) as cur:
            rows = await cur.fetchall()
            job_ids = [_get_val(r, "job_id") for r in rows if _get_val(r, "job_id")]

    for jid in job_ids:
        rep = await generate_job_report(jid)
        if rep:
            reports.append(rep)

    return reports


async def get_overall_import_statistics() -> Dict[str, Any]:
    """إحصائيات مجمعة شاملة عن حالة الأرشفة واستقرار الروابط."""
    await ensure_conflicts_table()
    query = """
    SELECT
        COUNT(DISTINCT job_id) as total_jobs,
        COUNT(*) as total_conflicts_tracked,
        SUM(CASE WHEN status IN ('resolved', 'replaced', 'kept_old', 'kept_both') THEN 1 ELSE 0 END) as total_resolved,
        SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) as total_pending,
        COUNT(DISTINCT subject_name) as total_subjects_affected
    FROM import_conflicts;
    """

    async with get_db(config.database_path) as conn:
        async with conn.execute(query) as cur:
            row = await cur.fetchone()
            if not row:
                return {}
            return {
                "total_jobs": _get_val(row, "total_jobs", 0) or 0,
                "total_conflicts_tracked": _get_val(row, "total_conflicts_tracked", 0) or 0,
                "total_resolved": _get_val(row, "total_resolved", 0) or 0,
                "total_pending": _get_val(row, "total_pending", 0) or 0,
                "total_subjects_affected": _get_val(row, "total_subjects_affected", 0) or 0,
            }


def format_job_report_html(report: ImportJobReport, detailed: bool = False) -> str:
    status_icon = "🟢" if report.is_fully_resolved else "🟡"
    status_text = "مكتمل ومستقر" if report.is_fully_resolved else f"معلق ({report.conflicts_pending} بانتظار المراجعة)"

    created_display = report.created_at.split(".")[0] if report.created_at else "غير محدد"

    lines = [
        f"{status_icon} <b>تقرير جلسة الاستيراد الأرشيفي:</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
        f"• كود الجلسة (Job ID): <code>{report.job_id}</code>",
        f"🏛 القسم: <b>{html.escape(report.department_name)}</b>",
        f"📚 المرحلة والكورس: <b>المرحلة {report.academic_year} — الفصل {report.course}</b>",
        f"• حالة الفهرسة: <b>{status_text}</b>",
        f"• إجمالي المحاضرات: <b>{report.total_conflicts}</b> (محلول: {report.conflicts_resolved} | معلق: {report.conflicts_pending})",
        f"• تاريخ الجلسة: <code>{created_display}</code>",
    ]

    if report.latest_resolution_at:
        res_display = report.latest_resolution_at.split(".")[0]
        lines.append(f"• آخر تحديث: <code>{res_display}</code>")

    lines.append("━━━━━━━━━━━━━━━━━━━━━")

    if report.kinds_breakdown:
        kind_map = {"lecture": "محاضرات نظرية", "lab": "مختبرات عملية", "summary": "ملخصات", "guide": "أدلة دراسية"}
        lines.append("📊 <b>توزيع المحتوى حسب الصنف:</b>")
        for k, v in report.kinds_breakdown.items():
            k_name = kind_map.get(k, k)
            lines.append(f"  └── {k_name}: <b>{v}</b>")
        lines.append("━━━━━━━━━━━━━━━━━━━━━")

    if report.resolutions_breakdown:
        action_map = {
            "replaced": "استبدال بالرابط الجديد",
            "kept_old": "إبقاء الرابط القديم",
            "kept_both": "حفظ كلاهما برقم جديد",
            "skipped": "تخطي يدوي",
        }
        lines.append("⚖️ <b>إجراءات التسوية المتخذة:</b>")
        for action, count in report.resolutions_breakdown.items():
            act_name = action_map.get(action, action)
            lines.append(f"  └── {act_name}: <b>{count}</b>")
        lines.append("━━━━━━━━━━━━━━━━━━━━━")

    if detailed and report.subjects_breakdown:
        lines.append("📚 <b>المواد المفروزة بالجلسة:</b>")
        for subj, count in sorted(report.subjects_breakdown.items(), key=lambda x: x[1], reverse=True):
            lines.append(f"  └── <i>{html.escape(subj)}</i>: {count} ملف")

    return "\n".join(lines)


def format_overall_statistics_html(stats: Dict[str, Any]) -> str:
    if not stats:
        return "📊 <i>لا توجد بيانات إحصائية مسجلة في محرك الاستيراد حتى الآن.</i>"

    return (
        "📊 <b>الإحصائيات العامة لمحرك استيراد الأرشيف:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• إجمالي جلسات الاستيراد: <b>{stats.get('total_jobs', 0)}</b>\n"
        f"• إجمالي الروابط والمحاضرات المفحوصة: <b>{stats.get('total_conflicts_tracked', 0)}</b>\n"
        f"• عناصر تمت فهرستها بنجاح: <b>{stats.get('total_resolved', 0)}</b>\n"
        f"• عناصر معلقة: <b>{stats.get('total_pending', 0)}</b>\n"
        f"• عدد المواد الأكاديمية المفهرسة: <b>{stats.get('total_subjects_affected', 0)}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>يتم تحديث هذه الأرقام تلقائياً مع كل مسار أرشفة صامت أو فض تعارض.</i>"
    )


async def export_job_items_csv(job_id: str) -> str:
    """تصدير تقرير الجلسة كملف CSV مع دعم المخطط القديم والجديد ديناميكياً."""
    await ensure_conflicts_table()

    query = """
    SELECT 
        c.id, 
        COALESCE(NULLIF(c.subject_name, ''), s.name, 'المحتوى العام') as subject_name,
        c.content_kind, 
        COALESCE(NULLIF(c.item_number, 0), c.lecture_number, 1) as item_number,
        COALESCE(NULLIF(c.candidate_url, ''), c.new_post_url, '') as candidate_url,
        COALESCE(NULLIF(c.candidate_title, ''), c.title, '') as candidate_title,
        c.status, 
        COALESCE(c.resolution_action, c.status) as resolution_action, 
        c.created_at, 
        c.resolved_at
    FROM import_conflicts c
    LEFT JOIN subjects s ON s.id = c.subject_id
    WHERE c.job_id = ?
    ORDER BY c.id ASC;
    """

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, (job_id,)) as cur:
            rows = await cur.fetchall()

    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL)
    writer.writerow([
        "Conflict ID",
        "Subject Name",
        "Content Kind",
        "Item Number",
        "Candidate URL",
        "Candidate Title",
        "Status",
        "Resolution Action",
        "Created At",
        "Resolved At",
    ])

    for r in rows:
        created_val = str(_get_val(r, "created_at", "")).split(".")[0]
        resolved_raw = _get_val(r, "resolved_at")
        resolved_val = str(resolved_raw).split(".")[0] if resolved_raw else ""

        writer.writerow([
            _get_val(r, "id", 0),
            _get_val(r, "subject_name", "المحتوى العام"),
            _get_val(r, "content_kind", "lecture"),
            _get_val(r, "item_number", 1),
            _get_val(r, "candidate_url", ""),
            _get_val(r, "candidate_title", ""),
            _get_val(r, "status", "pending"),
            _get_val(r, "resolution_action", ""),
            created_val,
            resolved_val,
        ])

    return output.getvalue()


async def export_job_items_json(job_id: str) -> str:
    """تصدير سجلات الجلسة بصيغة JSON نظيفة ومرتبة."""
    await ensure_conflicts_table()

    query = """
    SELECT 
        c.*,
        COALESCE(NULLIF(c.subject_name, ''), s.name, 'المحتوى العام') as resolved_subject_name,
        COALESCE(NULLIF(d.name, ''), 'غير محدد') as department_name
    FROM import_conflicts c
    LEFT JOIN subjects s ON s.id = c.subject_id
    LEFT JOIN departments d ON d.id = COALESCE(NULLIF(c.department_id, 0), s.department_id)
    WHERE c.job_id = ?
    ORDER BY c.id ASC;
    """

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, (job_id,)) as cur:
            rows = await cur.fetchall()
            items = [dict(r) for r in rows]

    return json.dumps(items, ensure_ascii=False, indent=2, default=str)