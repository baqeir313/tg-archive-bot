import asyncio
import logging
from typing import Any

try:
    from .connections import get_db, schema_cache_key
except ImportError:
    from database.connections import get_db, schema_cache_key

logger = logging.getLogger(__name__)
_schema_lock = asyncio.Lock()
_ready: set[Any] = set()

__all__ = [
    "DEFAULT_CAPTION_TEMPLATE",
    "ensure_captions_table",
    "get_caption_record",
    "get_resolved_caption",
    "upsert_caption_template",
    "reset_caption_template",
    "apply_bulk_caption_template",
    "get_all_caption_templates",
]

DEFAULT_CAPTION_TEMPLATE: str = (
    "🏛️ {department}\n"
    "📚 {subject} ({stage} - {course})\n"
    "━━━━━━━━━━━━━━━━━━━━━\n"
    "🔹 Lec {lecture_number}: {lecture_title}\n\n"
    "📢 {channel}"
)


async def ensure_captions_table(db_path: str, *, force: bool = False) -> None:
    cache_key = schema_cache_key(db_path)
    if not force and cache_key is not None and cache_key in _ready:
        return

    async with _schema_lock:
        cache_key = schema_cache_key(db_path)
        if not force and cache_key is not None and cache_key in _ready:
            return

        async with get_db(db_path) as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS caption_templates (
                    target_type TEXT NOT NULL DEFAULT 'global',
                    target_id INTEGER NOT NULL DEFAULT 0,
                    template_text TEXT NOT NULL,
                    extra_footer TEXT DEFAULT '',
                    is_enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (target_type, target_id)
                );
                """
            )
            await conn.execute(
                """
                INSERT OR IGNORE INTO caption_templates (
                    target_type, target_id, template_text, extra_footer, is_enabled
                ) VALUES ('global', 0, ?, '', 1);
                """,
                (DEFAULT_CAPTION_TEMPLATE,),
            )
            await conn.commit()

        final_key = schema_cache_key(db_path)
        if final_key is not None:
            _ready.add(final_key)


async def get_caption_record(
    db_path: str, target_type: str, target_id: int = 0
) -> dict[str, Any] | None:
    await ensure_captions_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                """
                SELECT target_type, target_id, template_text, extra_footer, is_enabled, updated_at
                FROM caption_templates
                WHERE target_type = ? AND target_id = ?;
                """,
                (target_type, target_id),
            ) as cur:
                row = await cur.fetchone()
                return dict(row) if row else None
        except Exception:
            return None


async def get_resolved_caption(
    db_path: str,
    lecture_id: int | None = None,
    subject_id: int | None = None,
    department_id: int | None = None,
    target_type: str | None = None,
    target_id: int | None = None,
) -> dict[str, Any]:
    await ensure_captions_table(db_path)
    base_res = {
        "template_text": DEFAULT_CAPTION_TEMPLATE,
        "extra_footer": "",
        "is_enabled": 1,
        "source": "default",
    }

    async with get_db(db_path) as conn:
        async with conn.execute(
            "SELECT * FROM caption_templates WHERE target_type = 'global' AND target_id = 0;"
        ) as cur:
            g_row = await cur.fetchone()
            if g_row and g_row["template_text"]:
                base_res["template_text"] = g_row["template_text"]
                base_res["extra_footer"] = g_row["extra_footer"] or ""
                base_res["is_enabled"] = g_row["is_enabled"]
                base_res["source"] = "global"

        eff_lect_id = lecture_id or (target_id if target_type == "lecture" else None)
        eff_subj_id = subject_id or (target_id if target_type == "subject" else None)
        eff_dept_id = department_id or (target_id if target_type == "department" else None)

        if eff_lect_id and not eff_subj_id:
            async with conn.execute(
                "SELECT subject_id FROM lectures WHERE id = ?;", (eff_lect_id,)
            ) as cur:
                l_row = await cur.fetchone()
                if l_row:
                    eff_subj_id = l_row["subject_id"]

        if eff_subj_id and not eff_dept_id:
            async with conn.execute(
                "SELECT department_id FROM subjects WHERE id = ?;", (eff_subj_id,)
            ) as cur:
                s_row = await cur.fetchone()
                if s_row:
                    eff_dept_id = s_row["department_id"]

        if eff_dept_id:
            async with conn.execute(
                "SELECT * FROM caption_templates WHERE target_type = 'department' AND target_id = ? AND is_enabled = 1;",
                (eff_dept_id,),
            ) as cur:
                d_row = await cur.fetchone()
                if d_row and d_row["template_text"]:
                    base_res["template_text"] = d_row["template_text"]
                    base_res["extra_footer"] = d_row["extra_footer"] or ""
                    base_res["source"] = "department"

        if eff_subj_id:
            async with conn.execute(
                "SELECT * FROM caption_templates WHERE target_type = 'subject' AND target_id = ? AND is_enabled = 1;",
                (eff_subj_id,),
            ) as cur:
                subj_row = await cur.fetchone()
                if subj_row and subj_row["template_text"]:
                    base_res["template_text"] = subj_row["template_text"]
                    base_res["extra_footer"] = subj_row["extra_footer"] or ""
                    base_res["source"] = "subject"

        if eff_lect_id:
            async with conn.execute(
                "SELECT * FROM caption_templates WHERE target_type = 'lecture' AND target_id = ? AND is_enabled = 1;",
                (eff_lect_id,),
            ) as cur:
                lect_row = await cur.fetchone()
                if lect_row and lect_row["template_text"]:
                    base_res["template_text"] = lect_row["template_text"]
                    base_res["extra_footer"] = lect_row["extra_footer"] or ""
                    base_res["source"] = "lecture"

    return base_res


async def upsert_caption_template(
    db_path: str,
    target_type: str,
    target_id: int = 0,
    template_text: str = "",
    extra_footer: str | None = None,
    is_enabled: int = 1,
) -> bool:
    clean_text = template_text.strip()
    if not clean_text:
        return False

    await ensure_captions_table(db_path)
    async with get_db(db_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO caption_templates (
                    target_type, target_id, template_text, extra_footer, is_enabled, updated_at
                ) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(target_type, target_id) DO UPDATE SET
                    template_text = excluded.template_text,
                    extra_footer = excluded.extra_footer,
                    is_enabled = excluded.is_enabled,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (
                    target_type,
                    target_id,
                    clean_text,
                    extra_footer.strip() if extra_footer is not None else "",
                    int(is_enabled),
                ),
            )
            await conn.commit()
            return True
        except Exception:
            return False


async def reset_caption_template(
    db_path: str, target_type: str, target_id: int
) -> bool:
    await ensure_captions_table(db_path)
    async with get_db(db_path) as conn:
        try:
            if target_type == "global" and target_id == 0:
                await conn.execute(
                    """
                    UPDATE caption_templates SET
                        template_text = ?,
                        extra_footer = '',
                        is_enabled = 1,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE target_type = 'global' AND target_id = 0;
                    """,
                    (DEFAULT_CAPTION_TEMPLATE,),
                )
            else:
                await conn.execute(
                    "DELETE FROM caption_templates WHERE target_type = ? AND target_id = ?;",
                    (target_type, target_id),
                )
            await conn.commit()
            return True
        except Exception:
            return False


async def apply_bulk_caption_template(
    db_path: str,
    target_type: str,
    target_ids: list[int],
    template_text: str,
    extra_footer: str = "",
) -> int:
    clean_text = template_text.strip()
    if not clean_text or not target_ids:
        return 0

    await ensure_captions_table(db_path)
    applied_count = 0
    async with get_db(db_path) as conn:
        try:
            for tid in target_ids:
                await conn.execute(
                    """
                    INSERT INTO caption_templates (
                        target_type, target_id, template_text, extra_footer, is_enabled, updated_at
                    ) VALUES (?, ?, ?, ?, 1, CURRENT_TIMESTAMP)
                    ON CONFLICT(target_type, target_id) DO UPDATE SET
                        template_text = excluded.template_text,
                        extra_footer = excluded.extra_footer,
                        is_enabled = 1,
                        updated_at = CURRENT_TIMESTAMP;
                    """,
                    (target_type, tid, clean_text, extra_footer.strip()),
                )
                applied_count += 1
            await conn.commit()
            return applied_count
        except Exception:
            return applied_count


async def get_all_caption_templates(db_path: str) -> list[dict[str, Any]]:
    await ensure_captions_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                """
                SELECT ct.*,
                       CASE 
                           WHEN ct.target_type = 'department' THEN d.name
                           WHEN ct.target_type = 'subject' THEN s.name
                           WHEN ct.target_type = 'lecture' THEN ('محاضرة ' || l.item_number || ' - ' || l.title)
                           ELSE 'النظام العام'
                       END AS target_name
                FROM caption_templates ct
                LEFT JOIN departments d ON ct.target_type = 'department' AND ct.target_id = d.id
                LEFT JOIN subjects s ON ct.target_type = 'subject' AND ct.target_id = s.id
                LEFT JOIN lectures l ON ct.target_type = 'lecture' AND ct.target_id = l.id
                ORDER BY ct.target_type ASC, ct.target_id ASC;
                """
            ) as cur:
                rows = await cur.fetchall()
                return [dict(r) for r in rows]
        except Exception:
            return []