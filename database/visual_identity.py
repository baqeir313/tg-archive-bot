import asyncio
import logging
import re
from typing import Any, Dict, List, Optional, Set

try:
    from .connections import get_db, schema_cache_key
except ImportError:
    try:
        from database.connections import get_db, schema_cache_key
    except ImportError:
        from database.db import get_db
        schema_cache_key = lambda _p: None

logger = logging.getLogger(__name__)
_schema_lock = asyncio.Lock()
_ready: set[Any] = set()

__all__ = [
    "ensure_visual_identity_tables",
    "create_preset",
    "get_preset_by_id",
    "get_preset_by_name",
    "get_all_presets",
    "update_preset",
    "delete_preset",
    "apply_preset_to_entity",
    "apply_bulk_visuals",
    "get_visual_assets",
    "add_visual_asset",
    "delete_visual_asset",
]


def _clean_btn_text(val: Optional[str]) -> str:
    if not val:
        return "فتح"
    cleaned = re.sub(r"[↗️🔗📥📁]", "", str(val)).strip()
    if not cleaned or cleaned in ("تحميل", "تحميل ↗️", "فتح ↗️", "دخول", "دخول ↗️"):
        return "فتح"
    return cleaned


def _clean_symbol(val: Optional[str]) -> str:
    if not val:
        return ""
    cleaned = str(val).strip()
    if cleaned.lower() in ("none", "بدون", "لا يوجد", "بدون رمز", "حذف", "-"):
        return ""
    if cleaned in ("■", "▫️", "🔹", "🔸", "•", "★", "◼️", "▪️"):
        return ""
    return cleaned


async def _get_table_columns(conn: Any, table_name: str) -> Set[str]:
    try:
        async with conn.execute(f"PRAGMA table_info({table_name});") as cur:
            rows = await cur.fetchall()
            return {r[1] if isinstance(r, tuple) else r["name"] for r in rows}
    except Exception:
        return set()


async def ensure_visual_identity_tables(db_path: str, *, force: bool = False) -> None:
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
                CREATE TABLE IF NOT EXISTS visual_presets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    separator TEXT NOT NULL DEFAULT '─────────────────────────',
                    button_text TEXT NOT NULL DEFAULT 'فتح',
                    link_style TEXT NOT NULL DEFAULT 'hyperlink',
                    symbol TEXT NOT NULL DEFAULT '',
                    symbol_position TEXT NOT NULL DEFAULT 'item',
                    header_text TEXT NOT NULL DEFAULT '',
                    text_style TEXT NOT NULL DEFAULT 'normal',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )

            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS visual_assets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    asset_type TEXT NOT NULL,
                    value TEXT NOT NULL,
                    label TEXT DEFAULT '',
                    category TEXT DEFAULT 'general',
                    UNIQUE(asset_type, value)
                );
                """
            )

            await conn.execute(
                """
                UPDATE visual_presets
                SET button_text = 'فتح'
                WHERE button_text IN ('فتح ↗️', 'تحميل', 'تحميل ↗️', 'دخول ↗️');
                """
            )

            await conn.execute(
                """
                UPDATE visual_presets
                SET symbol = ''
                WHERE symbol IN ('-', '■', '▫️', '🔹', '🔸', '•', '★', '◼️', '▪️');
                """
            )

            default_presets = [
                ("قياسي بسيط (الافتراضي)", "─────────────────────────", "فتح", "hyperlink", "", "item", "", "normal"),
                ("أكاديمي رسمي", "─────────────────────────", "فتح", "hyperlink", "", "item", "", "bold"),
                ("نمط مقتبس (Quote)", "─────────────────────────", "فتح", "hyperlink", "", "item", "", "quote"),
                ("فاصل متقطع (Dotted)", "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈", "فتح", "hyperlink", "", "item", "", "normal"),
            ]

            for p_name, p_sep, p_btn, p_lnk, p_sym, p_pos, p_hdr, p_txt in default_presets:
                await conn.execute(
                    """
                    INSERT INTO visual_presets (
                        name, separator, button_text, link_style, symbol, symbol_position, header_text, text_style
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                        separator = excluded.separator,
                        button_text = excluded.button_text,
                        symbol = excluded.symbol;
                    """,
                    (p_name, p_sep, p_btn, p_lnk, p_sym, p_pos, p_hdr, p_txt),
                )

            default_assets = [
                ("separator", "─────────────────────────", "خط متقطع قياسي (افتراضي)", "lines"),
                ("separator", "━━━━━━━━━━━━━━━━━━━━━", "خط عريض", "lines"),
                ("separator", "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈", "خط نقطي", "lines"),
                ("separator", "═════════════════════", "خط مزدوج", "lines"),
                ("separator", "---------------------", "شرطات متصلة", "lines"),
                ("symbol", "", "بدون رمز (افتراضي)", "symbols"),
                ("symbol", "•", "نقطة دائرية", "symbols"),
                ("symbol", "▫️", "مربع صغير", "symbols"),
                ("symbol", "🔹", "معين أزرق", "symbols"),
            ]

            for a_type, a_val, a_lbl, a_cat in default_assets:
                await conn.execute(
                    """
                    INSERT OR IGNORE INTO visual_assets (asset_type, value, label, category)
                    VALUES (?, ?, ?, ?);
                    """,
                    (a_type, a_val, a_lbl, a_cat),
                )

            await conn.commit()

        final_key = schema_cache_key(db_path)
        if final_key is not None:
            _ready.add(final_key)


async def create_preset(
    db_path: str,
    name: str,
    separator: str = "─────────────────────────",
    button_text: str = "فتح",
    link_style: str = "hyperlink",
    symbol: str = "",
    symbol_position: str = "item",
    header_text: str = "",
    text_style: str = "normal",
) -> int | None:
    cleaned_name = name.strip()
    if not cleaned_name:
        return None

    await ensure_visual_identity_tables(db_path)
    async with get_db(db_path) as conn:
        try:
            cursor = await conn.execute(
                """
                INSERT INTO visual_presets (
                    name, separator, button_text, link_style, symbol, symbol_position, header_text, text_style
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    cleaned_name,
                    separator.strip() or "─────────────────────────",
                    _clean_btn_text(button_text),
                    link_style.strip() or "hyperlink",
                    _clean_symbol(symbol),
                    symbol_position.strip() or "item",
                    header_text.strip(),
                    text_style.strip() or "normal",
                ),
            )
            await conn.commit()
            return cursor.lastrowid
        except Exception as e:
            logger.error("Error creating visual preset: %s", e)
            return None


async def get_preset_by_id(db_path: str, preset_id: int) -> dict[str, Any] | None:
    await ensure_visual_identity_tables(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                "SELECT * FROM visual_presets WHERE id = ?;", (preset_id,)
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                d = dict(row)
                d["button_text"] = _clean_btn_text(d.get("button_text"))
                d["symbol"] = _clean_symbol(d.get("symbol"))
                return d
        except Exception as e:
            logger.error("Error fetching preset %s: %s", preset_id, e)
            return None


async def get_preset_by_name(db_path: str, name: str) -> dict[str, Any] | None:
    await ensure_visual_identity_tables(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                "SELECT * FROM visual_presets WHERE name = ? COLLATE NOCASE;", (name.strip(),)
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                d = dict(row)
                d["button_text"] = _clean_btn_text(d.get("button_text"))
                d["symbol"] = _clean_symbol(d.get("symbol"))
                return d
        except Exception as e:
            logger.error("Error fetching preset by name: %s", e)
            return None


async def get_all_presets(db_path: str) -> list[dict[str, Any]]:
    await ensure_visual_identity_tables(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute("SELECT * FROM visual_presets ORDER BY id ASC;") as cur:
                rows = await cur.fetchall()
                results = []
                for r in rows:
                    d = dict(r)
                    d["button_text"] = _clean_btn_text(d.get("button_text"))
                    d["symbol"] = _clean_symbol(d.get("symbol"))
                    results.append(d)
                return results
        except Exception as e:
            logger.error("Error fetching presets: %s", e)
            return []


async def update_preset(
    db_path: str,
    preset_id: int,
    name: str | None = None,
    separator: str | None = None,
    button_text: str | None = None,
    link_style: str | None = None,
    symbol: str | None = None,
    symbol_position: str | None = None,
    header_text: str | None = None,
    text_style: str | None = None,
) -> bool:
    await ensure_visual_identity_tables(db_path)
    fields, values = [], []

    if name is not None:
        fields.append("name = ?")
        values.append(name.strip())
    if separator is not None:
        fields.append("separator = ?")
        values.append(separator.strip())
    if button_text is not None:
        fields.append("button_text = ?")
        values.append(_clean_btn_text(button_text))
    if link_style is not None:
        fields.append("link_style = ?")
        values.append(link_style.strip())
    if symbol is not None:
        fields.append("symbol = ?")
        values.append(_clean_symbol(symbol))
    if symbol_position is not None:
        fields.append("symbol_position = ?")
        values.append(symbol_position.strip())
    if header_text is not None:
        fields.append("header_text = ?")
        values.append(header_text.strip())
    if text_style is not None:
        fields.append("text_style = ?")
        values.append(text_style.strip())

    if not fields:
        return False

    values.append(preset_id)
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute(
                f"UPDATE visual_presets SET {', '.join(fields)} WHERE id = ?;",
                tuple(values),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception as e:
            logger.error("Error updating preset %s: %s", preset_id, e)
            return False


async def delete_preset(db_path: str, preset_id: int) -> bool:
    await ensure_visual_identity_tables(db_path)
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute("DELETE FROM visual_presets WHERE id = ?;", (preset_id,))
            await conn.commit()
            return cur.rowcount > 0
        except Exception as e:
            logger.error("Error deleting preset %s: %s", preset_id, e)
            return False


async def apply_preset_to_entity(
    db_path: str,
    preset_id: int,
    target_type: str,
    target_id: int,
) -> bool:
    preset = await get_preset_by_id(db_path, preset_id)
    if not preset:
        return False

    btn_text = _clean_btn_text(preset["button_text"])
    sym_text = _clean_symbol(preset["symbol"])
    sep_text = preset["separator"]
    lnk_text = preset["link_style"]
    hdr_text = preset["header_text"]
    txt_style = preset["text_style"]

    async with get_db(db_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO format_templates (
                    target_type, target_id, separator, button_text, link_style,
                    symbol, symbol_position, header_text, text_style, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(target_type, target_id) DO UPDATE SET
                    separator = excluded.separator,
                    button_text = excluded.button_text,
                    link_style = excluded.link_style,
                    symbol = excluded.symbol,
                    symbol_position = excluded.symbol_position,
                    header_text = excluded.header_text,
                    text_style = excluded.text_style,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (
                    target_type,
                    target_id,
                    sep_text,
                    btn_text,
                    lnk_text,
                    sym_text,
                    preset.get("symbol_position", "item"),
                    hdr_text,
                    txt_style,
                ),
            )

            if target_type in ("department", "caption_department") and target_id > 0:
                dept_cols = await _get_table_columns(conn, "departments")
                dept_updates, dept_vals = [], []
                if "custom_symbol" in dept_cols:
                    dept_updates.append("custom_symbol = ?")
                    dept_vals.append(sym_text)
                if "custom_separator" in dept_cols:
                    dept_updates.append("custom_separator = ?")
                    dept_vals.append(sep_text)
                if dept_updates:
                    dept_vals.append(target_id)
                    await conn.execute(
                        f"UPDATE departments SET {', '.join(dept_updates)} WHERE id = ?;",
                        tuple(dept_vals),
                    )

            elif target_type in ("subject", "caption_subject") and target_id > 0:
                subj_cols = await _get_table_columns(conn, "subjects")
                subj_updates, subj_vals = [], []
                if "custom_symbol" in subj_cols:
                    subj_updates.append("custom_symbol = ?")
                    subj_vals.append(sym_text)
                if "custom_separator" in subj_cols:
                    subj_updates.append("custom_separator = ?")
                    subj_vals.append(sep_text)
                if "link_style" in subj_cols:
                    subj_updates.append("link_style = ?")
                    subj_vals.append(lnk_text)
                if "header_text" in subj_cols:
                    subj_updates.append("header_text = ?")
                    subj_vals.append(hdr_text)
                if subj_updates:
                    subj_vals.append(target_id)
                    await conn.execute(
                        f"UPDATE subjects SET {', '.join(subj_updates)} WHERE id = ?;",
                        tuple(subj_vals),
                    )

            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to apply preset to %s (%s): %s", target_type, target_id, e)
            return False


async def apply_bulk_visuals(
    db_path: str,
    target_type: str,
    target_ids: list[int],
    symbol: str | None = None,
    separator: str | None = None,
    text_style: str | None = None,
    link_style: str | None = None,
) -> int:
    if not target_ids:
        return 0

    updated_count = 0
    clean_sym = _clean_symbol(symbol) if symbol is not None else None

    async with get_db(db_path) as conn:
        try:
            dept_cols = await _get_table_columns(conn, "departments")
            subj_cols = await _get_table_columns(conn, "subjects")
            lect_cols = await _get_table_columns(conn, "lectures")

            for tid in target_ids:
                tmpl_fields = ["updated_at = CURRENT_TIMESTAMP"]
                tmpl_values = []

                if clean_sym is not None:
                    tmpl_fields.append("symbol = ?")
                    tmpl_values.append(clean_sym)
                if separator is not None:
                    tmpl_fields.append("separator = ?")
                    tmpl_values.append(separator.strip())
                if text_style is not None:
                    tmpl_fields.append("text_style = ?")
                    tmpl_values.append(text_style.strip())
                if link_style is not None:
                    tmpl_fields.append("link_style = ?")
                    tmpl_values.append(link_style.strip())

                await conn.execute(
                    """
                    INSERT INTO format_templates (target_type, target_id, updated_at)
                    VALUES (?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(target_type, target_id) DO NOTHING;
                    """,
                    (target_type, tid),
                )

                tmpl_values.extend([target_type, tid])
                await conn.execute(
                    f"UPDATE format_templates SET {', '.join(tmpl_fields)} WHERE target_type = ? AND target_id = ?;",
                    tuple(tmpl_values),
                )

                if target_type == "department":
                    dept_fields, dept_values = [], []
                    if clean_sym is not None and "custom_symbol" in dept_cols:
                        dept_fields.append("custom_symbol = ?")
                        dept_values.append(clean_sym)
                    if separator is not None and "custom_separator" in dept_cols:
                        dept_fields.append("custom_separator = ?")
                        dept_values.append(separator.strip())
                    if dept_fields:
                        dept_values.append(tid)
                        await conn.execute(
                            f"UPDATE departments SET {', '.join(dept_fields)} WHERE id = ?;",
                            tuple(dept_values),
                        )

                elif target_type == "subject":
                    subj_fields, subj_values = [], []
                    if clean_sym is not None and "custom_symbol" in subj_cols:
                        subj_fields.append("custom_symbol = ?")
                        subj_values.append(clean_sym)
                    if separator is not None and "custom_separator" in subj_cols:
                        subj_fields.append("custom_separator = ?")
                        subj_values.append(separator.strip())
                    if link_style is not None and "link_style" in subj_cols:
                        subj_fields.append("link_style = ?")
                        subj_values.append(link_style.strip())
                    if subj_fields:
                        subj_values.append(tid)
                        await conn.execute(
                            f"UPDATE subjects SET {', '.join(subj_fields)} WHERE id = ?;",
                            tuple(subj_values),
                        )

                elif target_type == "lecture":
                    lect_fields, lect_values = [], []
                    if clean_sym is not None and "custom_symbol" in lect_cols:
                        lect_fields.append("custom_symbol = ?")
                        lect_values.append(clean_sym)
                    if link_style is not None and "link_style" in lect_cols:
                        lect_fields.append("link_style = ?")
                        lect_values.append(link_style.strip())
                    if lect_fields:
                        lect_values.append(tid)
                        await conn.execute(
                            f"UPDATE lectures SET {', '.join(lect_fields)} WHERE id = ?;",
                            tuple(lect_values),
                        )

                updated_count += 1

            await conn.commit()
            return updated_count
        except Exception as e:
            logger.error("Error applying bulk visuals: %s", e)
            return updated_count


async def get_visual_assets(
    db_path: str,
    asset_type: str,
    category: str | None = None,
) -> list[dict[str, Any]]:
    await ensure_visual_identity_tables(db_path)
    async with get_db(db_path) as conn:
        try:
            if category:
                async with conn.execute(
                    "SELECT * FROM visual_assets WHERE asset_type = ? AND category = ? ORDER BY id ASC;",
                    (asset_type, category),
                ) as cur:
                    rows = await cur.fetchall()
                    return [dict(r) for r in rows]
            else:
                async with conn.execute(
                    "SELECT * FROM visual_assets WHERE asset_type = ? ORDER BY id ASC;",
                    (asset_type,),
                ) as cur:
                    rows = await cur.fetchall()
                    return [dict(r) for r in rows]
        except Exception as e:
            logger.error("Error getting visual assets: %s", e)
            return []


async def add_visual_asset(
    db_path: str,
    asset_type: str,
    value: str,
    label: str = "",
    category: str = "general",
) -> int | None:
    await ensure_visual_identity_tables(db_path)
    val_clean = value.strip()
    if not val_clean:
        return None

    async with get_db(db_path) as conn:
        try:
            cursor = await conn.execute(
                """
                INSERT INTO visual_assets (asset_type, value, label, category)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(asset_type, value) DO UPDATE SET
                    label = excluded.label,
                    category = excluded.category;
                """,
                (asset_type, val_clean, label.strip(), category.strip()),
            )
            await conn.commit()
            return cursor.lastrowid
        except Exception as e:
            logger.error("Error adding visual asset: %s", e)
            return None


async def delete_visual_asset(db_path: str, asset_id: int) -> bool:
    await ensure_visual_identity_tables(db_path)
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute("DELETE FROM visual_assets WHERE id = ?;", (asset_id,))
            await conn.commit()
            return cur.rowcount > 0
        except Exception as e:
            logger.error("Error deleting visual asset: %s", e)
            return False