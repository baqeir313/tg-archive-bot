import html
import logging
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from config import config
from database.db import get_db

logger = logging.getLogger(__name__)

POLICY_MODES: Dict[str, Dict[str, str]] = {
    "unrestricted": {
        "name": "النمط الحر المفتوح (بدون قيود)",
        "description": "تثبيت أي عدد من الفهارس والمحاضرات وفق رغبة المشرف اليدوية",
    },
    "exclusive_main": {
        "name": "حصرية الفهرست العام",
        "description": "تثبيت الفهرست العام فقط وإلغاء تثبيت باقي الفهارس تلقائياً لتفادي تراكم الرسائل",
    },
    "departments_only": {
        "name": "الفهرست العام وفهارس الأقسام",
        "description": "السماح بتثبيت الفهرست العام وفهارس الأقسام فقط ومنع تثبيت المواد الفردية",
    },
    "active_course_only": {
        "name": "مواد الفصل النشط حصراً",
        "description": "تثبيت فهارس مواد الكورس الدراسي الفعال حالياً فقط وإلغاء مواد الكورس الآخر",
    },
    "auto_rotate": {
        "name": "التدوير الذكي التلقائي (FIFO)",
        "description": "عند بلوغ الحد الأقصى، يتم إلغاء تثبيت أقدم رسالة تلقائياً لإفساح المجال للجديدة",
    },
}


@dataclass
class PinPolicyConfig:
    mode: str = "unrestricted"
    max_pinned_subjects: int = 8
    max_pinned_departments: int = 5
    max_total_pins: int = 15
    enforce_silent: bool = True
    auto_unpin_old: bool = True


@dataclass
class PinEvaluationResult:
    allowed: bool
    reason: Optional[str] = None
    requires_unpin: bool = False
    unpin_targets: List[Tuple[str, int]] = field(default_factory=list)
    suggested_action: str = "proceed"


async def ensure_policy_tables() -> None:
    async with get_db(config.database_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );
            """
        )
        await conn.commit()


async def get_pin_policy() -> PinPolicyConfig:
    await ensure_policy_tables()
    policy = PinPolicyConfig()

    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT key, value FROM bot_settings 
            WHERE key IN (
                'pin_policy_mode', 
                'pin_max_subjects', 
                'pin_max_depts', 
                'pin_max_total', 
                'pin_enforce_silent', 
                'pin_auto_unpin_old'
            );
            """
        ) as cur:
            rows = await cur.fetchall()
            for r in rows:
                k = r["key"]
                v = r["value"]
                if k == "pin_policy_mode" and v in POLICY_MODES:
                    policy.mode = str(v)
                elif k == "pin_max_subjects":
                    try:
                        policy.max_pinned_subjects = int(v)
                    except ValueError:
                        pass
                elif k == "pin_max_depts":
                    try:
                        policy.max_pinned_departments = int(v)
                    except ValueError:
                        pass
                elif k == "pin_max_total":
                    try:
                        policy.max_total_pins = int(v)
                    except ValueError:
                        pass
                elif k == "pin_enforce_silent":
                    policy.enforce_silent = str(v) == "1"
                elif k == "pin_auto_unpin_old":
                    policy.auto_unpin_old = str(v) == "1"

    return policy


async def set_policy_mode(mode: str) -> bool:
    if mode not in POLICY_MODES:
        return False

    await ensure_policy_tables()
    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO bot_settings (key, value) VALUES ('pin_policy_mode', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value;
                """,
                (mode,),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to set pin policy mode: %s", e)
            return False


async def set_pin_limit(limit_key: str, value: int) -> bool:
    valid_keys = {
        "max_subjects": "pin_max_subjects",
        "max_departments": "pin_max_depts",
        "max_total": "pin_max_total",
    }
    db_key = valid_keys.get(limit_key)
    if not db_key or value < 1 or value > 50:
        return False

    await ensure_policy_tables()
    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO bot_settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value;
                """,
                (db_key, str(value)),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to set pin limit %s: %s", limit_key, e)
            return False


async def evaluate_pin_request(
    entity_type: str,
    entity_id: int,
) -> PinEvaluationResult:
    policy = await get_pin_policy()
    ent = entity_type.lower().strip()

    if policy.mode == "exclusive_main":
        if ent == "main_index":
            return PinEvaluationResult(allowed=True, suggested_action="proceed")
        return PinEvaluationResult(
            allowed=False,
            reason="سياسة التثبيت المعتمدة حالياً تحصر التثبيت بالفهرست العام فقط منعاً لتراكم الرسائل المثبتة.",
            suggested_action="block",
        )

    if policy.mode == "departments_only":
        if ent in ("main_index", "department"):
            return PinEvaluationResult(allowed=True, suggested_action="proceed")
        return PinEvaluationResult(
            allowed=False,
            reason="سياسة التثبيت المعتمدة تحصر التثبيت في فهارس الأقسام والفهرست العام فقط.",
            suggested_action="block",
        )

    async with get_db(config.database_path) as conn:
        async with conn.execute(
            "SELECT COUNT(*) as cnt FROM pinned_messages WHERE is_pinned = 1;"
        ) as cur:
            total_active = int((await cur.fetchone())["cnt"])

        async with conn.execute(
            "SELECT COUNT(*) as cnt FROM pinned_messages WHERE entity_type = ? AND is_pinned = 1;",
            (ent,),
        ) as cur:
            type_active = int((await cur.fetchone())["cnt"])

    type_limit = (
        policy.max_pinned_departments
        if ent == "department"
        else (policy.max_pinned_subjects if ent == "subject" else policy.max_total_pins)
    )

    limit_exceeded = total_active >= policy.max_total_pins or type_active >= type_limit

    if limit_exceeded:
        if policy.mode == "auto_rotate" or policy.auto_unpin_old:
            unpin_list: List[Tuple[str, int]] = []
            async with get_db(config.database_path) as conn:
                async with conn.execute(
                    """
                    SELECT entity_type, entity_id FROM pinned_messages
                    WHERE is_pinned = 1 AND entity_type = ?
                    ORDER BY pinned_at ASC LIMIT 1;
                    """,
                    (ent,),
                ) as cur:
                    oldest = await cur.fetchone()
                    if oldest:
                        unpin_list.append((oldest["entity_type"], oldest["entity_id"]))

            return PinEvaluationResult(
                allowed=True,
                requires_unpin=True,
                unpin_targets=unpin_list,
                suggested_action="unpin_and_proceed",
            )
        else:
            return PinEvaluationResult(
                allowed=False,
                reason=f"تم بلوغ الحد الأقصى المسموح به للتثبيت ({type_limit} رسائل لهذا النوع).",
                suggested_action="block",
            )

    return PinEvaluationResult(allowed=True, suggested_action="proceed")


def get_available_policy_modes() -> List[Dict[str, Any]]:
    return [
        {
            "id": k,
            "name": v["name"],
            "description": v["description"],
        }
        for k, v in POLICY_MODES.items()
    ]


def format_policy_summary_text(policy: PinPolicyConfig) -> str:
    mode_info = POLICY_MODES.get(policy.mode, {"name": policy.mode, "description": ""})
    mode_name = mode_info["name"]
    mode_desc = mode_info["description"]

    silent_text = "مفعل 🔕 (تثبيت هادئ)" if policy.enforce_silent else "معطل 🔔 (إشعار صوتي)"
    rotation_text = "مفعل 🔄 (إلغاء الأقدم عند الامتلاء)" if policy.auto_unpin_old else "معطل ⛔ (حظر عند الامتلاء)"

    return (
        "📜 <b>سياسة وقواعد تثبيت الرسائل بالقناة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• النمط المطبق: <b>{html.escape(mode_name)}</b>\n"
        f"• الوصف: <i>{html.escape(mode_desc)}</i>\n\n"
        "<b>الحدود والقيود المفروضة:</b>\n"
        f"• الحد الأقصى لفهارس الأقسام: <b>{policy.max_pinned_departments}</b>\n"
        f"• الحد الأقصى لفهارس المواد: <b>{policy.max_pinned_subjects}</b>\n"
        f"• إجمالي التثبيت المسموح بالقناة: <b>{policy.max_total_pins}</b>\n"
        f"• التثبيت الصامت: <b>{silent_text}</b>\n"
        f"• التدوير التلقائي: <b>{rotation_text}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>تساعد هذه السياسة في الحفاظ على شريط التثبيت منظماً ومنع تراكم عشرات الرسائل أعلى القناة.</i>"
    )