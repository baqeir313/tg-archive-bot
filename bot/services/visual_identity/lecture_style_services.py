import html
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from config import config
from database.db import get_db

logger = logging.getLogger(__name__)

PRESET_CAPTION_TEMPLATES: List[Dict[str, Any]] = [
    {
        "id": "classic_standard",
        "name": "النمط الكلاسيكي القياسي",
        "pattern": "{symbol_prefix}<b>{subject}</b>\n{item_symbol_prefix}{kind_label}\n{symbol_prefix}قسم: {dept_line}",
        "description": "النمط المعتمد والأكثر انتشاراً مع خطوط واضحة وروابط سريعة",
    },
    {
        "id": "academic_formal",
        "name": "النمط الأكاديمي الرسمي",
        "pattern": "<b>{dept}</b>\n<b>مادة: {subject}</b>\n{item_symbol_prefix}{kind_label}\n<a href=\"{dept_url}\">فهرست القسم والمادة</a>",
        "description": "تصميم رسمي يتضمن الترويسة الجامعية ورابط الفهرست الكامل",
    },
    {
        "id": "modern_quote",
        "name": "نمط الاقتباس الحديث",
        "pattern": "<blockquote expandable><b>{subject}</b>\n{item_symbol_prefix}{kind_label}\nقسم: {dept_line}</blockquote>",
        "description": "تصميم أنيق مدمج داخل بطاقة اقتباس موسعة قابلة للطي",
    },
    {
        "id": "minimal_compact",
        "name": "النمط الموجز المضغوط",
        "pattern": "{symbol_prefix}<b>{subject}</b> — {kind_label}\n({dept_line})",
        "description": "نمط بسيط وموجز بسطرين يناسب القنوات التلخيصية والسريعة",
    },
    {
        "id": "detailed_card",
        "name": "البطاقة التفصيلية الشاملة",
        "pattern": "<b>━━━━━━━━━━━━━━━━━━━━</b>\n<b>{subject}</b>\n{item_symbol_prefix}{kind_label}\n{dept_line}\n<b>━━━━━━━━━━━━━━━━━━━━</b>",
        "description": "بطاقة مؤطرة بفواصل هندسية للمحاضرات المميزة والتفريغات الكبرى",
    },
]

DEFAULT_PATTERN = PRESET_CAPTION_TEMPLATES[0]["pattern"]


async def ensure_lecture_style_tables() -> None:
    async with get_db(config.database_path) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS caption_templates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                pattern TEXT NOT NULL,
                scope TEXT DEFAULT 'global',
                entity_id INTEGER DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(scope, entity_id)
            );
            """
        )
        await conn.commit()


def validate_template_pattern(pattern: str) -> Tuple[bool, Optional[str]]:
    if not pattern or not pattern.strip():
        return False, "قالب الكابشن لا يمكن أن يكون فارغاً."

    clean = pattern.strip()

    required_placeholders = ["{subject}"]
    for req in required_placeholders:
        if req not in clean:
            return False, f"القالب يجب أن يحتوي على الأقل على المتغير الأساسي: {req}"

    allowed_placeholders = {
        "{subject}",
        "{kind_label}",
        "{dept}",
        "{dept_line}",
        "{dept_url}",
        "{symbol}",
        "{item_symbol}",
        "{symbol_prefix}",
        "{item_symbol_prefix}",
        "{item_number}",
        "{title}",
    }

    found_placeholders = re.findall(r"\{[a-zA-Z0-9_]+\}", clean)
    for p in found_placeholders:
        if p not in allowed_placeholders:
            return False, f"المتغير {p} غير مدعوم في قوالب الكابشن."

    test_render = clean.format(
        subject="مادة تجريبية",
        kind_label="المحاضرة 1",
        dept="قسم تجريبي",
        dept_line="قسم تجريبي",
        dept_url="https://t.me",
        symbol="",
        item_symbol="",
        symbol_prefix="",
        item_symbol_prefix="",
        item_number="1",
        title="عنوان تجريبي",
    )

    open_tags = []
    i = 0
    while i < len(test_render):
        if test_render[i] == "<":
            close_idx = test_render.find(">", i)
            if close_idx != -1:
                tag_body = test_render[i + 1:close_idx].strip()
                if tag_body.startswith("/"):
                    tag_name = tag_body[1:].split()[0]
                    if open_tags and open_tags[-1] == tag_name:
                        open_tags.pop()
                    else:
                        return False, f"خطأ في إغلاق وسوم HTML: وسوم غير متطابقة </{tag_name}>"
                elif not tag_body.endswith("/"):
                    tag_name = tag_body.split()[0]
                    if tag_name in ("b", "i", "u", "s", "a", "code", "pre", "blockquote", "tg-spoiler"):
                        open_tags.append(tag_name)
                i = close_idx
        i += 1

    if open_tags:
        return False, f"يوجد وسوم HTML غير مغلقة: {', '.join(open_tags)}"

    return True, None


async def get_active_template(scope: str = "global", entity_id: int = 0) -> Dict[str, Any]:
    await ensure_lecture_style_tables()
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT name, pattern FROM caption_templates
            WHERE scope = ? AND entity_id = ?
            LIMIT 1;
            """,
            (scope, entity_id),
        ) as cur:
            row = await cur.fetchone()
            if row and row["pattern"]:
                return {"name": row["name"], "pattern": row["pattern"]}

        if scope != "global":
            async with conn.execute(
                """
                SELECT name, pattern FROM caption_templates
                WHERE scope = 'global' AND entity_id = 0
                LIMIT 1;
                """,
            ) as cur:
                row = await cur.fetchone()
                if row and row["pattern"]:
                    return {"name": row["name"], "pattern": row["pattern"]}

    return {"name": PRESET_CAPTION_TEMPLATES[0]["name"], "pattern": DEFAULT_PATTERN}


async def set_active_template_pattern(
    pattern: str,
    name: str = "قالب مخصص",
    scope: str = "global",
    entity_id: int = 0,
) -> Tuple[bool, Optional[str]]:
    is_valid, err = validate_template_pattern(pattern)
    if not is_valid:
        return False, err

    clean_pattern = pattern.strip()
    clean_name = (name or "قالب مخصص").strip()[:40]
    await ensure_lecture_style_tables()

    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO caption_templates (name, pattern, scope, entity_id, updated_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(scope, entity_id) DO UPDATE SET
                    name = excluded.name,
                    pattern = excluded.pattern,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (clean_name, clean_pattern, scope, entity_id),
            )
            await conn.commit()
            return True, None
        except Exception as e:
            logger.error("Failed to save caption template: %s", e)
            return False, "فشل حفظ القالب في قاعدة البيانات."


async def set_preset_template(
    preset_id: str,
    scope: str = "global",
    entity_id: int = 0,
) -> bool:
    target_preset = next((p for p in PRESET_CAPTION_TEMPLATES if p["id"] == preset_id), None)
    if not target_preset:
        return False

    success, _ = await set_active_template_pattern(
        pattern=target_preset["pattern"],
        name=target_preset["name"],
        scope=scope,
        entity_id=entity_id,
    )
    return success


async def reset_to_default_template(scope: str = "global", entity_id: int = 0) -> bool:
    await ensure_lecture_style_tables()
    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                "DELETE FROM caption_templates WHERE scope = ? AND entity_id = ?;",
                (scope, entity_id),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to reset caption template: %s", e)
            return False


def get_preset_templates() -> List[Dict[str, Any]]:
    return list(PRESET_CAPTION_TEMPLATES)


def render_caption_with_style(
    pattern: str,
    subject_name: str,
    content_kind: str,
    item_number: int,
    dept_name: str,
    dept_index_url: Optional[str] = None,
    item_title: Optional[str] = None,
    custom_symbol: Optional[str] = None,
    default_symbol: str = "",
    symbol_scope: str = "both",
    include_title: bool = False,
) -> str:
    s_clean = html.escape(subject_name.strip())
    d_clean = html.escape(dept_name.strip())

    if content_kind == "guide":
        kind_label = "المصدر"
    elif content_kind == "lab":
        kind_label = f"المختبر {item_number}"
    elif content_kind == "summary":
        kind_label = f"ملخص {item_number}" if item_number > 1 else "ملخص شامل"
    else:
        kind_label = f"المحاضرة {item_number}"

    if include_title and item_title and item_title.strip():
        kind_label = f"{kind_label} - {html.escape(item_title.strip())}"

    raw_sym = (default_symbol or "").strip()
    if raw_sym in ("▫️", "▪️", "◼️"):
        raw_sym = ""
    base_sym = raw_sym

    item_sym = (custom_symbol.strip() if (custom_symbol and symbol_scope in ("caption", "both")) else base_sym)

    sym_prefix = f"{base_sym} " if base_sym else ""
    item_sym_prefix = f"{item_sym} " if item_sym else ""

    valid_dept_url = dept_index_url if (dept_index_url and (dept_index_url.startswith("http") or dept_index_url.startswith("tg://"))) else ""
    if valid_dept_url:
        clean_url = html.escape(valid_dept_url, quote=True)
        dept_line = f'<a href="{clean_url}">{d_clean}</a>'
    else:
        dept_line = d_clean

    data_map = {
        "subject": s_clean,
        "kind_label": kind_label,
        "dept": d_clean,
        "dept_line": dept_line,
        "dept_url": valid_dept_url or "https://t.me",
        "symbol": base_sym,
        "item_symbol": item_sym,
        "symbol_prefix": sym_prefix,
        "item_symbol_prefix": item_sym_prefix,
        "item_number": str(item_number),
        "title": html.escape(item_title.strip()) if (item_title and include_title) else "",
    }

    try:
        rendered = pattern.format(**data_map)
    except Exception as e:
        logger.error("Error formatting custom caption pattern: %s", e)
        rendered = (
            f"{sym_prefix}<b>{s_clean}</b>\n"
            f"{item_sym_prefix}{kind_label}\n"
            f"{sym_prefix}قسم: {dept_line}"
        )

    rendered = re.sub(r"^[ \t]+", "", rendered, flags=re.MULTILINE)
    rendered = re.sub(r"\n{3,}", "\n\n", rendered).strip()
    return rendered


def generate_caption_preview(
    pattern_or_id: str,
    sample_data: Optional[Dict[str, Any]] = None,
) -> str:
    preset = next((p for p in PRESET_CAPTION_TEMPLATES if p["id"] == pattern_or_id), None)
    pattern = preset["pattern"] if preset else pattern_or_id

    data = sample_data or {
        "subject_name": "هندسة البرمجيات",
        "content_kind": "lecture",
        "item_number": 1,
        "dept_name": "هندسة تقنيات الحاسوب",
        "dept_index_url": "https://t.me",
        "item_title": "",
        "custom_symbol": "",
        "default_symbol": "",
        "symbol_scope": "both",
    }

    rendered = render_caption_with_style(
        pattern=pattern,
        subject_name=data["subject_name"],
        content_kind=data["content_kind"],
        item_number=data["item_number"],
        dept_name=data["dept_name"],
        dept_index_url=data.get("dept_index_url"),
        item_title=data.get("item_title"),
        custom_symbol=data.get("custom_symbol"),
        default_symbol=data.get("default_symbol", ""),
        symbol_scope=data.get("symbol_scope", "both"),
        include_title=False,
    )

    return (
        "<b>معاينة كابشن المنشور بالقناة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"{rendered}\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>(سيتم إرفاق هذا النص تلقائياً أسفل ملف الـ PDF عند النشر).</i>"
    )


def generate_all_templates_catalog_preview() -> str:
    lines = ["<b>كتالوج قوالب الكابشن الجاهزة:</b>\n━━━━━━━━━━━━━━━━━━━━━"]
    for idx, item in enumerate(PRESET_CAPTION_TEMPLATES, 1):
        lines.append(f"<b>{idx}. {item['name']}</b>\n<i>{item['description']}</i>\n")
    return "\n".join(lines)