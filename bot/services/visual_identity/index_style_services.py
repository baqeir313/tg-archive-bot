import html
import json
import logging
from typing import Any, Dict, List, Optional, Union

from config import config
from database.db import get_db

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_INDEX_STYLE",
    "BUILTIN_THEME_PRESETS",
    "ensure_index_style_tables",
    "get_index_style",
    "set_index_style_property",
    "get_builtin_presets",
    "get_all_presets",
    "get_preset_by_id",
    "save_custom_preset",
    "delete_custom_preset",
    "apply_preset_to_scope",
    "reset_scope_style",
    "format_preset_summary",
]

DEFAULT_INDEX_STYLE: Dict[str, Any] = {
    "separator": "━━━━━━━━━━━━━━━━━━━━",
    "symbol": "",
    "bullet_point": "",
    "bullet": "",
    "dept_symbol": "",
    "button_text": "فتح",
    "open_link_text": "فتح",
    "open_label": "فتح",
    "link_style": "hyperlink",
    "font_style": "bold",
    "header_text": "",
    "header_prefix": "",
    "subject_layout": "standard",
    "dept_layout": "expandable",
}

BUILTIN_THEME_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "classic_academic",
        "name": "الأكاديمي النظيف المعتمد",
        "description": "تصميم رصين باقتباس مدمج وروابط واضحة بدون إيموجيات أو زيادات",
        "theme": {
            "separator": "━━━━━━━━━━━━━━━━━━━━",
            "symbol": "",
            "bullet_point": "",
            "dept_symbol": "",
            "button_text": "فتح",
            "open_link_text": "فتح",
            "link_style": "hyperlink",
            "font_style": "bold",
            "header_text": "",
            "subject_layout": "standard",
            "dept_layout": "expandable",
        },
    },
    {
        "id": "modern_tech",
        "name": "التقني العصري (Engineering & CS)",
        "description": "تصميم باقتباس موسع وفواصل هندسية ملائمة للجامعات",
        "theme": {
            "separator": "━━━━━━━━━━━━━━━━━━━━",
            "symbol": "",
            "bullet_point": "",
            "dept_symbol": "",
            "button_text": "فتح",
            "open_link_text": "فتح",
            "link_style": "hyperlink",
            "font_style": "bold",
            "header_text": "",
            "subject_layout": "standard",
            "dept_layout": "expandable",
        },
    },
    {
        "id": "minimal_clean",
        "name": "الموجز البسيط (Minimal Clean)",
        "description": "تصميم فائق البساطة بأزرار مدمجة واقتباس أنيق",
        "theme": {
            "separator": "────────────────────",
            "symbol": "",
            "bullet_point": "",
            "dept_symbol": "",
            "button_text": "فتح",
            "open_link_text": "فتح",
            "link_style": "hyperlink",
            "font_style": "bold",
            "header_text": "",
            "subject_layout": "standard",
            "dept_layout": "expandable",
        },
    },
    {
        "id": "interactive_buttons",
        "name": "الأزرار التفاعلية (Grid Buttons)",
        "description": "أزرار إنلاين تفاعلية واقتباس موسع للمراحل",
        "theme": {
            "separator": "━━━━━━━━━━━━━━━━━━━━",
            "symbol": "",
            "bullet_point": "",
            "dept_symbol": "",
            "button_text": "فتح",
            "open_link_text": "فتح",
            "link_style": "button",
            "font_style": "bold",
            "header_text": "",
            "subject_layout": "button_grid",
            "dept_layout": "expandable",
        },
    },
]


async def ensure_index_style_tables() -> None:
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
            CREATE TABLE IF NOT EXISTS visual_presets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                description TEXT DEFAULT '',
                theme_json TEXT NOT NULL,
                is_builtin INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        await conn.commit()


async def get_index_style(scope: str = "global", entity_id: int = 0) -> Dict[str, Any]:
    await ensure_index_style_tables()
    style = dict(DEFAULT_INDEX_STYLE)

    async with get_db(config.database_path) as conn:
        if scope != "global":
            async with conn.execute(
                "SELECT key, value FROM visual_identity_settings WHERE scope = 'global' AND entity_id = 0;"
            ) as cur:
                rows = await cur.fetchall()
                for r in rows:
                    style[r["key"]] = r["value"]

        async with conn.execute(
            "SELECT key, value FROM visual_identity_settings WHERE scope = ? AND entity_id = ?;",
            (scope, entity_id),
        ) as cur:
            rows = await cur.fetchall()
            for r in rows:
                style[r["key"]] = r["value"]

    clean_btn = style.get("button_text") or style.get("open_link_text") or "فتح"
    if clean_btn in ("فتح ↗️", "دخول ↗️", "تحميل ↗️", "تحميل"):
        clean_btn = "فتح"
    style["button_text"] = clean_btn
    style["open_link_text"] = clean_btn
    style["open_label"] = clean_btn

    clean_sym = style.get("symbol") or style.get("bullet_point") or ""
    if clean_sym in ("▫️", "▪️", "◼️", "■", "🔹", "🔸", "•", "★", "-"):
        clean_sym = ""
    style["symbol"] = clean_sym
    style["bullet_point"] = clean_sym
    style["bullet"] = clean_sym

    if style.get("dept_symbol") == "🏛":
        style["dept_symbol"] = ""
    if style.get("header_text") == "Lec Index":
        style["header_text"] = ""

    if not style.get("dept_layout") or style.get("dept_layout") in ("list", "standard"):
        style["dept_layout"] = "expandable"

    return style


async def set_index_style_property(
    key: str,
    value: Any,
    scope: str = "global",
    entity_id: int = 0,
) -> bool:
    if key not in DEFAULT_INDEX_STYLE:
        return False

    val_str = str(value).strip()
    if key in ("button_text", "open_link_text", "open_label") and val_str in ("فتح ↗️", "دخول ↗️", "تحميل ↗️", "تحميل"):
        val_str = "فتح"
    if key in ("symbol", "dept_symbol", "bullet", "bullet_point", "header_prefix", "header_text") and val_str.lower() in ("none", "بدون", "لا يوجد", "بدون رمز", "حذف", "-"):
        val_str = ""
    if key == "dept_layout" and not val_str:
        val_str = "expandable"

    await ensure_index_style_tables()

    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO visual_identity_settings (scope, entity_id, key, value, updated_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(scope, entity_id, key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (scope, entity_id, key, val_str),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to update index style property %s: %s", key, e)
            return False


def get_builtin_presets() -> List[Dict[str, Any]]:
    return list(BUILTIN_THEME_PRESETS)


async def get_all_presets() -> List[Dict[str, Any]]:
    await ensure_index_style_tables()
    results = [dict(p) for p in BUILTIN_THEME_PRESETS]

    async with get_db(config.database_path) as conn:
        async with conn.execute(
            "SELECT id, name, description, theme_json, created_at FROM visual_presets ORDER BY id DESC;"
        ) as cur:
            rows = await cur.fetchall()
            for r in rows:
                try:
                    theme_data = json.loads(r["theme_json"])
                except Exception:
                    theme_data = dict(DEFAULT_INDEX_STYLE)
                results.append(
                    {
                        "id": str(r["id"]),
                        "name": r["name"],
                        "description": r["description"] or "",
                        "theme": theme_data,
                        "is_custom": True,
                    }
                )

    return results


async def get_preset_by_id(preset_id: Union[int, str]) -> Optional[Dict[str, Any]]:
    clean_id = str(preset_id).strip()

    for p in BUILTIN_THEME_PRESETS:
        if p["id"] == clean_id:
            return p

    await ensure_index_style_tables()
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            "SELECT id, name, description, theme_json FROM visual_presets WHERE id = ? OR name = ? LIMIT 1;",
            (clean_id, clean_id),
        ) as cur:
            row = await cur.fetchone()
            if row:
                try:
                    t_data = json.loads(row["theme_json"])
                except Exception:
                    t_data = dict(DEFAULT_INDEX_STYLE)
                return {
                    "id": str(row["id"]),
                    "name": row["name"],
                    "description": row["description"] or "",
                    "theme": t_data,
                    "is_custom": True,
                }

    return None


async def save_custom_preset(
    name: str,
    description: str,
    theme_dict: Dict[str, Any],
) -> bool:
    clean_name = name.strip()
    if not clean_name:
        return False

    clean_desc = (description or "").strip()
    theme_clean = {k: v for k, v in theme_dict.items() if k in DEFAULT_INDEX_STYLE}
    theme_json_str = json.dumps(theme_clean, ensure_ascii=False)

    await ensure_index_style_tables()
    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO visual_presets (name, description, theme_json, is_builtin)
                VALUES (?, ?, ?, 0)
                ON CONFLICT(name) DO UPDATE SET
                    description = excluded.description,
                    theme_json = excluded.theme_json;
                """,
                (clean_name, clean_desc, theme_json_str),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to save custom visual preset: %s", e)
            return False


async def delete_custom_preset(preset_id: int) -> bool:
    await ensure_index_style_tables()
    async with get_db(config.database_path) as conn:
        try:
            cur = await conn.execute(
                "DELETE FROM visual_presets WHERE id = ? AND is_builtin = 0;",
                (preset_id,),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception as e:
            logger.error("Failed to delete custom preset %s: %s", preset_id, e)
            return False


async def apply_preset_to_scope(
    preset_id: Union[int, str],
    scope: str = "global",
    entity_id: int = 0,
) -> bool:
    preset = await get_preset_by_id(preset_id)
    if not preset or not preset.get("theme"):
        return False

    theme = preset["theme"]
    await ensure_index_style_tables()

    async with get_db(config.database_path) as conn:
        try:
            for key, val in theme.items():
                if key in DEFAULT_INDEX_STYLE:
                    await conn.execute(
                        """
                        INSERT INTO visual_identity_settings (scope, entity_id, key, value, updated_at)
                        VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                        ON CONFLICT(scope, entity_id, key) DO UPDATE SET
                            value = excluded.value,
                            updated_at = CURRENT_TIMESTAMP;
                        """,
                        (scope, entity_id, key, str(val)),
                    )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to apply visual preset to scope: %s", e)
            return False


async def reset_scope_style(scope: str, entity_id: int = 0) -> bool:
    await ensure_index_style_tables()
    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                "DELETE FROM visual_identity_settings WHERE scope = ? AND entity_id = ?;",
                (scope, entity_id),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to reset scope style in DB: %s", e)
            return False


def format_preset_summary(preset: Dict[str, Any]) -> str:
    theme = preset.get("theme", {})
    name = html.escape(preset.get("name", "ثيم مخصص"))
    desc = html.escape(preset.get("description", ""))

    btn_display = theme.get("button_text", "فتح")
    if btn_display in ("فتح ↗️", "دخول ↗️", "تحميل ↗️", "تحميل"):
        btn_display = "فتح"

    sym_display = theme.get("symbol", "") or "(بدون رمز)"
    dept_sym_display = theme.get("dept_symbol", "") or "(بدون رمز)"
    hdr_display = theme.get("header_text", "") or "(بدون ترويسة)"

    lines = [
        f"<b>حزمة الهوية البصرية: {name}</b>",
    ]
    if desc:
        lines.append(f"<i>{desc}</i>")

    lines.extend([
        "━━━━━━━━━━━━━━━━━━━━━",
        f"• الفاصل الهندسي: <code>{html.escape(theme.get('separator', '━━━━━━━━━━━━━━━━━━━━'))}</code>",
        f"• رمز العناصر: <b>{html.escape(sym_display)}</b>",
        f"• رمز الأقسام: <b>{html.escape(dept_sym_display)}</b>",
        f"• نص زر الفتح: <b>{html.escape(btn_display)}</b>",
        f"• نمط الروابط: <b>{html.escape(theme.get('link_style', 'hyperlink'))}</b>",
        f"• نمط الخط: <b>{html.escape(theme.get('font_style', 'bold'))}</b>",
        f"• ترويسة الفهرست: <b>{html.escape(hdr_display)}</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
    ])

    return "\n".join(lines)