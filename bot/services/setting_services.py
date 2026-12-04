import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from config import config
from database import db

try:
    from database.audit_log import log_admin_action
except ImportError:
    async def log_admin_action(*args, **kwargs):
        pass

logger = logging.getLogger(__name__)

YEAR_LABELS: Dict[int, str] = {
    1: "المرحلة الأولى",
    2: "المرحلة الثانية",
    3: "المرحلة الثالثة",
    4: "المرحلة الرابعة",
    5: "المرحلة الخامسة",
    6: "المرحلة السادسة",
}

COURSE_LABELS: Dict[int, str] = {
    0: "غير محدد (السؤال عند كل نشر)",
    1: "الفصل الدراسي الأول",
    2: "الفصل الدراسي الثاني",
    3: "الفصل الصيفي",
}


@dataclass
class AdminPreferences:
    admin_id: int
    department_id: int = 0
    department_name: str = "غير محدد"
    selected_stages: List[int] = field(default_factory=list)
    current_course: int = 0
    quick_publish: bool = False
    silent_mode: bool = True

    @property
    def stages_display(self) -> str:
        if not self.selected_stages:
            return "كافة المراحل (الكل)"
        return ", ".join(YEAR_LABELS.get(s, f"المرحلة {s}") for s in sorted(self.selected_stages))

    @property
    def course_display(self) -> str:
        return COURSE_LABELS.get(self.current_course, "غير محدد")


@dataclass
class SettingResult:
    success: bool
    preferences: Optional[AdminPreferences] = None
    error_message: Optional[str] = None


async def _safe_db_call(func, *args, **kwargs) -> Any:
    if not func:
        return None
    try:
        return await func(*args, **kwargs)
    except TypeError:
        db_path = getattr(config, "database_path", None)
        if args and args[0] == db_path:
            return await func(*args[1:], **kwargs)
        raise


async def ensure_preferences_table() -> None:
    async with db.get_db(config.database_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_preferences (
                admin_id INTEGER PRIMARY KEY,
                department_id INTEGER DEFAULT 0,
                selected_stages TEXT DEFAULT '',
                current_course INTEGER DEFAULT 0,
                quick_publish INTEGER DEFAULT 0,
                silent_mode INTEGER DEFAULT 1,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        try:
            await conn.execute("ALTER TABLE admin_preferences ADD COLUMN quick_publish INTEGER DEFAULT 0;")
        except Exception:
            pass
        try:
            await conn.execute("ALTER TABLE admin_preferences ADD COLUMN silent_mode INTEGER DEFAULT 1;")
        except Exception:
            pass
        await conn.commit()


async def get_admin_preferences(admin_id: int) -> AdminPreferences:
    await ensure_preferences_table()
    dept_id = 0
    stages: List[int] = []
    course = 0
    quick_publish = False
    silent_mode = True

    try:
        async with db.get_db(config.database_path) as conn:
            async with conn.execute(
                """
                SELECT department_id, selected_stages, current_course, quick_publish, silent_mode
                FROM admin_preferences
                WHERE admin_id = ?;
                """,
                (admin_id,),
            ) as cur:
                row = await cur.fetchone()
                if row:
                    dept_id = row["department_id"] or 0
                    raw_stages = row["selected_stages"] or ""
                    stages = [int(s) for s in raw_stages.split(",") if s.strip().isdigit()]
                    course = row["current_course"] or 0
                    quick_publish = bool(row["quick_publish"]) if "quick_publish" in row.keys() else False
                    silent_mode = bool(row["silent_mode"]) if "silent_mode" in row.keys() else True
    except Exception as e:
        logger.error("Failed to fetch admin preferences for %s: %s", admin_id, e)

    dept_name = "غير محدد"
    if dept_id > 0:
        try:
            dept = await _safe_db_call(db.get_department_by_id, config.database_path, dept_id)
            if dept:
                dept_dict = dict(dept)
                dept_name = dept_dict.get("name", "غير محدد")
        except Exception as e:
            logger.warning("Could not fetch department name for id %s: %s", dept_id, e)

    return AdminPreferences(
        admin_id=admin_id,
        department_id=dept_id,
        department_name=dept_name,
        selected_stages=sorted([s for s in stages if 1 <= s <= 6]),
        current_course=course,
        quick_publish=quick_publish,
        silent_mode=silent_mode,
    )


async def save_admin_preferences(
    admin_id: int,
    department_id: int,
    selected_stages: List[int],
    current_course: int,
    quick_publish: bool = False,
    silent_mode: bool = True,
) -> SettingResult:
    await ensure_preferences_table()
    clean_stages = sorted(set(int(s) for s in selected_stages if 1 <= s <= 6))
    stages_str = ",".join(str(s) for s in clean_stages)

    try:
        async with db.get_db(config.database_path) as conn:
            await conn.execute(
                """
                INSERT INTO admin_preferences (
                    admin_id, department_id, selected_stages, current_course, quick_publish, silent_mode, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(admin_id) DO UPDATE SET
                    department_id = excluded.department_id,
                    selected_stages = excluded.selected_stages,
                    current_course = excluded.current_course,
                    quick_publish = excluded.quick_publish,
                    silent_mode = excluded.silent_mode,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (admin_id, department_id, stages_str, current_course, 1 if quick_publish else 0, 1 if silent_mode else 0),
            )
            await conn.commit()

        updated_prefs = await get_admin_preferences(admin_id)

        await log_admin_action(
            admin_id=admin_id,
            action_type="تعديل تفضيلات النشر",
            target=f"Admin:{admin_id}",
            details=f"قسم:{department_id}, مراحل:{clean_stages}, كورس:{current_course}",
        )

        return SettingResult(success=True, preferences=updated_prefs)

    except Exception as e:
        logger.error("Failed to save admin preferences for %s: %s", admin_id, e)
        return SettingResult(success=False, error_message="حدث خطأ أثناء حفظ الإعدادات في قاعدة البيانات.")


async def set_default_department(admin_id: int, department_id: int) -> SettingResult:
    current = await get_admin_preferences(admin_id)
    return await save_admin_preferences(
        admin_id=admin_id,
        department_id=department_id,
        selected_stages=current.selected_stages,
        current_course=current.current_course,
        quick_publish=current.quick_publish,
        silent_mode=current.silent_mode,
    )


async def toggle_admin_stage(admin_id: int, stage: int) -> SettingResult:
    if stage < 1 or stage > 6:
        return SettingResult(success=False, error_message="رقم المرحلة يجب أن يكون بين 1 و 6.")

    current = await get_admin_preferences(admin_id)
    stages_set = set(current.selected_stages)

    if stage in stages_set:
        stages_set.remove(stage)
    else:
        stages_set.add(stage)

    return await save_admin_preferences(
        admin_id=admin_id,
        department_id=current.department_id,
        selected_stages=list(stages_set),
        current_course=current.current_course,
        quick_publish=current.quick_publish,
        silent_mode=current.silent_mode,
    )


async def set_default_course(admin_id: int, course: int) -> SettingResult:
    if course not in [0, 1, 2, 3]:
        return SettingResult(success=False, error_message="رقم الكورس غير صالح.")

    current = await get_admin_preferences(admin_id)
    return await save_admin_preferences(
        admin_id=admin_id,
        department_id=current.department_id,
        selected_stages=current.selected_stages,
        current_course=course,
        quick_publish=current.quick_publish,
        silent_mode=current.silent_mode,
    )


async def toggle_quick_publish(admin_id: int) -> SettingResult:
    current = await get_admin_preferences(admin_id)
    return await save_admin_preferences(
        admin_id=admin_id,
        department_id=current.department_id,
        selected_stages=current.selected_stages,
        current_course=current.current_course,
        quick_publish=not current.quick_publish,
        silent_mode=current.silent_mode,
    )


async def toggle_silent_mode(admin_id: int) -> SettingResult:
    current = await get_admin_preferences(admin_id)
    return await save_admin_preferences(
        admin_id=admin_id,
        department_id=current.department_id,
        selected_stages=current.selected_stages,
        current_course=current.current_course,
        quick_publish=current.quick_publish,
        silent_mode=not current.silent_mode,
    )


async def reset_admin_preferences(admin_id: int) -> SettingResult:
    return await save_admin_preferences(
        admin_id=admin_id,
        department_id=0,
        selected_stages=[],
        current_course=0,
        quick_publish=False,
        silent_mode=True,
    )


def render_preferences_text(prefs: AdminPreferences) -> str:
    quick_status = "مفعل ⚡" if prefs.quick_publish else "معطل ⚪"
    silent_status = "صامت 🔕" if prefs.silent_mode else "مع إشعار 🔔"
    return (
        "⚙️ <b>إعدادات النشر الشخصية الخاصة بك:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>هذه الإعدادات لتسريع رفع المحاضرات وتخطي الخطوات المكررة تلقائياً:</i>\n\n"
        f"• القسم الافتراضي: <b>{prefs.department_name}</b>\n"
        f"• المراحل المسندة لك: <b>{prefs.stages_display}</b>\n"
        f"• الكورس الافتراضي: <b>{prefs.course_display}</b>\n"
        f"• النشر السريع: <b>{quick_status}</b>\n"
        f"• نمط الإشعار: <b>{silent_status}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>(إذا قمت بتحديد مرحلة واحدة وكورس افتراضي، سيتخطى البوت سؤالهما أثناء رفع المحاضرة).</i>"
    )