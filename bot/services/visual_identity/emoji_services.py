import html
import logging
from typing import Any, Dict, List, Optional, Tuple

from config import config
from database.db import get_db

logger = logging.getLogger(__name__)

DEFAULT_ITEM_SYMBOL: str = ""
DEFAULT_DEPT_SYMBOL: str = ""

PRESET_ITEM_SYMBOLS: List[Dict[str, str]] = [
    {"id": "none", "name": "بدون رمز (افتراضي)", "value": "", "category": "clean"},
    {"id": "white_square", "name": "مربع أبيض مجوف", "value": "▫️", "category": "geometric"},
    {"id": "black_square", "name": "مربع أسود مصمت", "value": "▪️", "category": "geometric"},
    {"id": "small_square", "name": "مربع وسط", "value": "◽️", "category": "geometric"},
    {"id": "blue_diamond", "name": "ماسة زرقاء", "value": "🔹", "category": "diamonds"},
    {"id": "orange_diamond", "name": "ماسة برتقالية", "value": "🔸", "category": "diamonds"},
    {"id": "bullet_dot", "name": "نقطة دائرية", "value": "•", "category": "classic"},
    {"id": "circle_ring", "name": "دائرة بيضاء", "value": "⚪️", "category": "classic"},
    {"id": "blue_circle", "name": "دائرة زرقاء", "value": "🔵", "category": "classic"},
    {"id": "triangle_right", "name": "سهم مثلث مصمت", "value": "►", "category": "arrows"},
    {"id": "arrow_small", "name": "سهم دقيق", "value": "▸", "category": "arrows"},
    {"id": "check_mark", "name": "علامة صح", "value": "✓", "category": "academic"},
    {"id": "star_clean", "name": "نجمة كلاسيكية", "value": "★", "category": "academic"},
    {"id": "pin_round", "name": "دبوس تثبيت", "value": "📌", "category": "academic"},
    {"id": "bookmark", "name": "علامة مرجعية", "value": "🔖", "category": "academic"},
]

PRESET_DEPT_SYMBOLS: List[Dict[str, str]] = [
    {"id": "none", "name": "بدون رمز (افتراضي)", "value": "", "category": "clean"},
    {"id": "classical_building", "name": "مبنى كلاسيكي/جامعة", "value": "🏛", "category": "academic"},
    {"id": "office_building", "name": "مبنى إداري", "value": "🏢", "category": "academic"},
    {"id": "grad_cap", "name": "قبعة تخرج", "value": "🎓", "category": "academic"},
    {"id": "school", "name": "صرح أكاديمي", "value": "🏫", "category": "academic"},
    {"id": "books", "name": "حزمة كتب", "value": "📚", "category": "academic"},
    {"id": "microscope", "name": "مجهر علمي", "value": "🔬", "category": "science"},
    {"id": "laptop", "name": "حاسوب تخصصي", "value": "💻", "category": "technology"},
    {"id": "scales", "name": "ميزان العدالة", "value": "⚖️", "category": "law"},
    {"id": "stethoscope", "name": "سماعة طبية", "value": "🩺", "category": "medical"},
    {"id": "gear", "name": "ترس هندسي", "value": "⚙️", "category": "engineering"},
]

DEFAULT_KIND_SYMBOLS: Dict[str, str] = {
    "lecture": "",
    "lab": "",
    "summary": "",
    "guide": "",
}


async def ensure_emoji_tables() -> None:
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


def validate_symbol(symbol: Optional[str], allow_empty: bool = True) -> Tuple[bool, Optional[str]]:
    if symbol is None:
        return (True, None) if allow_empty else (False, "الرمز لا يمكن أن يكون فارغاً.")
    clean = symbol.strip()
    if not clean or clean.lower() in ("none", "بدون", "لا يوجد", "بدون رمز"):
        return (True, None) if allow_empty else (False, "الرمز لا يمكن أن يكون فارغاً.")
    if len(clean) > 8:
        return False, "الرمز طويل جداً (الحد الأقصى 8 محارف/إيموجي)."
    if "\n" in clean or "\r" in clean:
        return False, "الرمز يجب أن يكون رمزاً مفرداً بدون أسطر جديدة."
    return True, None


async def get_symbol(scope: str = "global", entity_id: int = 0, default: str = DEFAULT_ITEM_SYMBOL) -> str:
    await ensure_emoji_tables()
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT value FROM visual_identity_settings
            WHERE scope = ? AND entity_id = ? AND key = 'symbol'
            LIMIT 1;
            """,
            (scope, entity_id),
        ) as cur:
            row = await cur.fetchone()
            if row is not None and row["value"] is not None:
                val = str(row["value"]).strip()
                if val in ("▫️", "▪️", "◼️") and default == "":
                    return ""
                return val

        if scope != "global":
            async with conn.execute(
                """
                SELECT value FROM visual_identity_settings
                WHERE scope = 'global' AND entity_id = 0 AND key = 'symbol'
                LIMIT 1;
                """,
            ) as cur:
                row = await cur.fetchone()
                if row is not None and row["value"] is not None:
                    val = str(row["value"]).strip()
                    if val in ("▫️", "▪️", "◼️") and default == "":
                        return ""
                    return val

    return default


async def set_symbol(symbol: str, scope: str = "global", entity_id: int = 0) -> bool:
    is_valid, _ = validate_symbol(symbol, allow_empty=True)
    if not is_valid:
        return False

    clean_val = (symbol or "").strip()
    if clean_val.lower() in ("none", "بدون", "لا يوجد", "بدون رمز"):
        clean_val = ""

    await ensure_emoji_tables()

    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO visual_identity_settings (scope, entity_id, key, value, updated_at)
                VALUES (?, ?, 'symbol', ?, CURRENT_TIMESTAMP)
                ON CONFLICT(scope, entity_id, key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (scope, entity_id, clean_val),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to update symbol in DB: %s", e)
            return False


async def get_department_symbol(dept_id: int = 0) -> str:
    await ensure_emoji_tables()
    if dept_id > 0:
        async with get_db(config.database_path) as conn:
            async with conn.execute(
                "SELECT custom_symbol FROM departments WHERE id = ? LIMIT 1;",
                (dept_id,),
            ) as cur:
                row = await cur.fetchone()
                if row is not None and row["custom_symbol"] is not None:
                    val = str(row["custom_symbol"]).strip()
                    if val == "🏛" and DEFAULT_DEPT_SYMBOL == "":
                        return ""
                    return val

    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT value FROM visual_identity_settings
            WHERE scope = 'global' AND entity_id = 0 AND key = 'dept_symbol'
            LIMIT 1;
            """,
        ) as cur:
            row = await cur.fetchone()
            if row is not None and row["value"] is not None:
                val = str(row["value"]).strip()
                if val == "🏛" and DEFAULT_DEPT_SYMBOL == "":
                    return ""
                return val

    return DEFAULT_DEPT_SYMBOL


async def set_department_symbol(symbol: str, dept_id: int = 0) -> bool:
    is_valid, _ = validate_symbol(symbol, allow_empty=True)
    if not is_valid:
        return False

    clean_val = (symbol or "").strip()
    if clean_val.lower() in ("none", "بدون", "لا يوجد", "بدون رمز"):
        clean_val = ""

    await ensure_emoji_tables()

    async with get_db(config.database_path) as conn:
        try:
            if dept_id > 0:
                await conn.execute(
                    "UPDATE departments SET custom_symbol = ? WHERE id = ?;",
                    (clean_val, dept_id),
                )
            else:
                await conn.execute(
                    """
                    INSERT INTO visual_identity_settings (scope, entity_id, key, value, updated_at)
                    VALUES ('global', 0, 'dept_symbol', ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(scope, entity_id, key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = CURRENT_TIMESTAMP;
                    """,
                    (clean_val,),
                )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to set department symbol: %s", e)
            return False


async def get_kind_symbol(content_kind: str, default: Optional[str] = None) -> str:
    await ensure_emoji_tables()
    clean_kind = content_kind.lower().strip()
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT value FROM visual_identity_settings
            WHERE scope = 'global' AND entity_id = 0 AND key = ?
            LIMIT 1;
            """,
            (f"kind_symbol_{clean_kind}",),
        ) as cur:
            row = await cur.fetchone()
            if row is not None and row["value"] is not None:
                return str(row["value"]).strip()

    if default is not None:
        return default
    return DEFAULT_KIND_SYMBOLS.get(clean_kind, DEFAULT_ITEM_SYMBOL)


async def set_kind_symbol(content_kind: str, symbol: str) -> bool:
    is_valid, _ = validate_symbol(symbol, allow_empty=True)
    if not is_valid:
        return False

    clean_kind = content_kind.lower().strip()
    clean_val = (symbol or "").strip()
    if clean_val.lower() in ("none", "بدون", "لا يوجد", "بدون رمز"):
        clean_val = ""

    await ensure_emoji_tables()

    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO visual_identity_settings (scope, entity_id, key, value, updated_at)
                VALUES ('global', 0, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(scope, entity_id, key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (f"kind_symbol_{clean_kind}", clean_val),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to set kind symbol for %s: %s", clean_kind, e)
            return False


def get_preset_symbols() -> List[Dict[str, str]]:
    return list(PRESET_ITEM_SYMBOLS)


def get_preset_department_symbols() -> List[Dict[str, str]]:
    return list(PRESET_DEPT_SYMBOLS)


async def get_custom_symbols() -> List[Dict[str, Any]]:
    await ensure_emoji_tables()
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT id, name, value, created_at
            FROM visual_assets
            WHERE asset_type = 'symbol' AND is_preset = 0
            ORDER BY id DESC;
            """
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def add_custom_symbol(name: str, value: str) -> bool:
    is_valid, _ = validate_symbol(value, allow_empty=False)
    if not is_valid:
        return False

    clean_name = (name or "رمز مخصص").strip()[:30]
    clean_val = value.strip()
    await ensure_emoji_tables()

    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO visual_assets (asset_type, name, value, is_preset)
                VALUES ('symbol', ?, ?, 0)
                ON CONFLICT(asset_type, value) DO UPDATE SET
                    name = excluded.name;
                """,
                (clean_name, clean_val),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to save custom symbol: %s", e)
            return False


async def delete_custom_symbol(symbol_id: int) -> bool:
    await ensure_emoji_tables()
    async with get_db(config.database_path) as conn:
        try:
            cur = await conn.execute(
                "DELETE FROM visual_assets WHERE id = ? AND asset_type = 'symbol';",
                (symbol_id,),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception as e:
            logger.error("Failed to delete custom symbol %s: %s", symbol_id, e)
            return False


def generate_symbol_preview(symbol: str, sample_kind: str = "lecture") -> str:
    raw_sym = symbol.strip() if symbol else ""
    sym_prefix = f"{html.escape(raw_sym)} " if raw_sym else ""
    label = "المحاضرة 1" if sample_kind == "lecture" else ("المختبر 1" if sample_kind == "lab" else "ملخص شامل")
    return (
        "<b>معاينة شكل الرمز في رسائل القناة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<b>1. في رسالة الفهرست:</b>\n"
        f"{sym_prefix}{label} : <a href=\"https://t.me\">فتح</a>\n\n"
        "<b>2. في كابشن المنشور بالقناة:</b>\n"
        f"{sym_prefix}<b>هندسة البرمجيات</b>\n"
        f"{sym_prefix}{label}\n"
        f"{sym_prefix}قسم: هندسة تقنيات الحاسوب"
    )


def generate_symbols_catalog_preview() -> str:
    lines = ["<b>كتالوج الرموز المعتمدة:</b>\n━━━━━━━━━━━━━━━━━━━━━"]
    lines.append("<b>أولاً: رموز عناصر المحتوى (محاضرات / مختبرات):</b>")
    for item in PRESET_ITEM_SYMBOLS:
        display_val = item["value"] if item["value"] else "(بدون رمز)"
        lines.append(f"• {display_val} — {item['name']}")

    lines.append("\n<b>ثانياً: رموز الأقسام الأكاديمية:</b>")
    for item in PRESET_DEPT_SYMBOLS:
        display_val = item["value"] if item["value"] else "(بدون رمز)"
        lines.append(f"• {display_val} — {item['name']}")

    return "\n".join(lines)