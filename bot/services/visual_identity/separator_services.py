import html
import logging
from typing import Any, Dict, List, Optional, Tuple

from config import config
from database.db import get_db

logger = logging.getLogger(__name__)

DEFAULT_SEPARATOR: str = "━━━━━━━━━━━━━━━━━━━━"

PRESET_SEPARATORS: List[Dict[str, str]] = [
    {"id": "thick_solid", "name": "خط عريض صلب", "value": "━━━━━━━━━━━━━━━━━━━━", "category": "solid"},
    {"id": "thin_solid", "name": "خط رفيع ناعم", "value": "────────────────────", "category": "solid"},
    {"id": "double_line", "name": "خط مزدوج", "value": "════════════════════", "category": "double"},
    {"id": "dashed_line", "name": "خط متقطع ناعم", "value": "┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄", "category": "dashed"},
    {"id": "dotted_line", "name": "خط منقط", "value": "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈", "category": "dashed"},
    {"id": "heavy_dashed", "name": "خط متقطع عريض", "value": "┅┅┅┅┅┅┅┅┅┅┅┅┅┅┅┅┅┅┅┅", "category": "dashed"},
    {"id": "blocks", "name": "مربعات هندسية مصمتة", "value": "▰▰▰▰▰▰▰▰▰▰▰▰▰▰▰▰▰▰▰▰", "category": "geometric"},
    {"id": "diamonds_center", "name": "ماسي متباعد", "value": "◆ ━━━━━ ◆ ━━━━━ ◆", "category": "ornamental"},
    {"id": "stars_center", "name": "نجوم متناظرة", "value": "✦ ━━━━━━━━━━━━ ✦", "category": "ornamental"},
    {"id": "circles_line", "name": "دوائر هندسية", "value": "● ──────────── ●", "category": "geometric"},
    {"id": "waves_line", "name": "تموج كلاسيكي", "value": "〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️", "category": "waves"},
    {"id": "minimal_dots", "name": "نقاط متباعدة أنيقة", "value": "• • • • • • • • • • • •", "category": "minimal"},
]


async def ensure_separator_tables() -> None:
    async with get_db(config.database_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS visual_identity_settings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope TEXT DEFAULT 'global',
                entity_id INTEGER DEFAULT 0,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(scope, entity_id, key)
            );
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS visual_assets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                asset_type TEXT NOT NULL,
                name TEXT NOT NULL,
                value TEXT NOT NULL,
                is_preset INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(asset_type, value)
            );
            """
        )
        await conn.commit()


def validate_separator(separator: str) -> Tuple[bool, Optional[str]]:
    if not separator:
        return False, "الفاصل لا يمكن أن يكون فارغاً."
    clean = separator.strip()
    if len(clean) < 3:
        return False, "الفاصل قصير جداً (أقل من 3 محارف)."
    if len(clean) > 40:
        return False, "الفاصل طويل جداً وقد يسبب تشوهاً على شاشات الهواتف (الحد الأقصى 40 محرفاً)."
    if "\n" in clean or "\r" in clean:
        return False, "الفاصل يجب أن يكون في سطر واحد فقط دون أسطر جديدة."
    return True, None


async def get_separator(scope: str = "global", entity_id: int = 0) -> str:
    await ensure_separator_tables()
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT value FROM visual_identity_settings
            WHERE scope = ? AND entity_id = ? AND key = 'separator'
            LIMIT 1;
            """,
            (scope, entity_id),
        ) as cur:
            row = await cur.fetchone()
            if row and row["value"]:
                return str(row["value"])

        if scope != "global":
            async with conn.execute(
                """
                SELECT value FROM visual_identity_settings
                WHERE scope = 'global' AND entity_id = 0 AND key = 'separator'
                LIMIT 1;
                """,
            ) as cur:
                row = await cur.fetchone()
                if row and row["value"]:
                    return str(row["value"])

    return DEFAULT_SEPARATOR


async def set_separator(separator: str, scope: str = "global", entity_id: int = 0) -> bool:
    is_valid, _ = validate_separator(separator)
    if not is_valid:
        return False

    clean_val = separator.strip()
    await ensure_separator_tables()

    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO visual_identity_settings (scope, entity_id, key, value, updated_at)
                VALUES (?, ?, 'separator', ?, CURRENT_TIMESTAMP)
                ON CONFLICT(scope, entity_id, key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (scope, entity_id, clean_val),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to update separator in DB: %s", e)
            return False


def get_preset_separators() -> List[Dict[str, str]]:
    return list(PRESET_SEPARATORS)


async def get_custom_separators() -> List[Dict[str, Any]]:
    await ensure_separator_tables()
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT id, name, value, created_at
            FROM visual_assets
            WHERE asset_type = 'separator' AND is_preset = 0
            ORDER BY id DESC;
            """
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def add_custom_separator(name: str, value: str) -> bool:
    is_valid, _ = validate_separator(value)
    if not is_valid:
        return False

    clean_name = (name or "فاصل مخصص").strip()[:40]
    clean_val = value.strip()
    await ensure_separator_tables()

    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO visual_assets (asset_type, name, value, is_preset)
                VALUES ('separator', ?, ?, 0)
                ON CONFLICT(asset_type, value) DO UPDATE SET
                    name = excluded.name;
                """,
                (clean_name, clean_val),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to add custom separator asset: %s", e)
            return False


async def delete_custom_separator(separator_id: int) -> bool:
    await ensure_separator_tables()
    async with get_db(config.database_path) as conn:
        try:
            cur = await conn.execute(
                "DELETE FROM visual_assets WHERE id = ? AND asset_type = 'separator';",
                (separator_id,),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception as e:
            logger.error("Failed to delete custom separator asset %s: %s", separator_id, e)
            return False


def generate_separator_preview(separator: str) -> str:
    clean_sep = html.escape(separator.strip())
    return (
        "📚 <b>معاينة الفاصل في رسالة الفهرست:</b>\n"
        f"{clean_sep}\n"
        "▫️ المحاضرة 1 : <a href=\"https://t.me\">فتح ↗️</a>\n"
        "▫️ المحاضرة 2 : <a href=\"https://t.me\">فتح ↗️</a>\n"
        f"{clean_sep}\n"
        "🏛 <i>قسم هندسة تقنيات الحاسوب</i>"
    )


def generate_separator_catalog_preview() -> str:
    lines = ["📐 <b>كتالوج الفواصل الهندسية الجاهزة:</b>\n━━━━━━━━━━━━━━━━━━━━━"]
    for idx, item in enumerate(PRESET_SEPARATORS, 1):
        name = html.escape(item["name"])
        sep = html.escape(item["value"])
        lines.append(f"{idx}. <b>{name}</b>\n<code>{sep}</code>")
    return "\n\n".join(lines)