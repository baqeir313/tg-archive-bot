import html
import logging
from typing import Any, Dict, List, Optional, Tuple

from config import config
from database.db import get_db

logger = logging.getLogger(__name__)

AVAILABLE_FONT_STYLES: Dict[str, str] = {
    "bold": "عريض (Bold)",
    "italic": "مائل (Italic)",
    "code": "أحادي المسافة (Monospace/Code)",
    "underline": "تسطير سفلي (Underline)",
    "strikethrough": "نص مشطوب (Strikethrough)",
    "spoiler": "نص مخفي (Spoiler)",
    "quote": "اقتباس قياسي (Quote)",
    "expandable_quote": "اقتباس موسع (Expandable Quote)",
    "regular": "نص عادي (Regular)",
}

AVAILABLE_LINK_STYLES: Dict[str, str] = {
    "text_link": "رابط نصي مباشر (اسم المادة هو الرابط)",
    "hyperlink": "رابط تشعبي منفصل (اسم المادة : فتح ↗️)",
    "inline_code_link": "رمز كودي مع زر (Code : فتح)",
    "compact": "مضغوط وموجز [↗️]",
    "button": "أزرار تفاعلية أسفل الرسالة (Inline Buttons)",
}

FRAME_STYLES: Dict[str, Tuple[str, str]] = {
    "brackets": ("【 ", " 】"),
    "square": ("⟦ ", " ⟧"),
    "chevrons": ("⟨ ", " ⟩"),
    "bars": ("| ", " |"),
    "stars": ("✦ ", " ✦"),
    "diamonds": ("❖ ", " ❖"),
    "simple": ("[ ", " ]"),
}


async def ensure_text_style_tables() -> None:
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
        await conn.commit()


def sanitize_text(text: str) -> str:
    if not text:
        return ""
    return html.escape(str(text).strip())


def sanitize_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    clean = url.strip()
    if clean.startswith("http://") or clean.startswith("https://") or clean.startswith("tg://"):
        return clean
    return None


def apply_font_style(text: str, style: str = "bold", sanitize: bool = True) -> str:
    base_text = sanitize_text(text) if sanitize else text
    st = (style or "").lower().strip()

    if st == "bold":
        return f"<b>{base_text}</b>"
    if st == "italic":
        return f"<i>{base_text}</i>"
    if st == "code":
        return f"<code>{base_text}</code>"
    if st == "underline":
        return f"<u>{base_text}</u>"
    if st == "strikethrough":
        return f"<s>{base_text}</s>"
    if st == "spoiler":
        return f"<tg-spoiler>{base_text}</tg-spoiler>"
    if st == "quote":
        return f"<blockquote>{base_text}</blockquote>"
    if st == "expandable_quote":
        return f"<blockquote expandable>{base_text}</blockquote>"
    return base_text


def apply_frame(title: str, frame_type: str = "brackets", sanitize: bool = True) -> str:
    base = sanitize_text(title) if sanitize else title
    left, right = FRAME_STYLES.get(frame_type, ("", ""))
    return f"{left}{base}{right}"


def format_link_entry(
    url: str,
    text: str,
    link_style: str = "text_link",
    button_label: str = "فتح ↗️",
    symbol: str = "▫️",
) -> str:
    clean_url = sanitize_url(url)
    clean_text = sanitize_text(text)
    clean_btn = sanitize_text(button_label)
    clean_sym = sanitize_text(symbol)

    if not clean_url:
        return f"{clean_sym} {clean_text}"

    style = (link_style or "text_link").lower().strip()

    if style == "hyperlink":
        return f'{clean_sym} {clean_text} : <a href="{html.escape(clean_url, quote=True)}">{clean_btn}</a>'

    if style == "inline_code_link":
        return f'{clean_sym} <code>{clean_text}</code> : <a href="{html.escape(clean_url, quote=True)}">{clean_btn}</a>'

    if style == "compact":
        return f'{clean_sym} <a href="{html.escape(clean_url, quote=True)}">{clean_text} [↗️]</a>'

    return f'{clean_sym} <a href="{html.escape(clean_url, quote=True)}">{clean_text}</a>'


async def get_text_style(scope: str = "global", entity_id: int = 0) -> str:
    await ensure_text_style_tables()
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT value FROM visual_identity_settings
            WHERE scope = ? AND entity_id = ? AND key = 'font_style'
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
                WHERE scope = 'global' AND entity_id = 0 AND key = 'font_style'
                LIMIT 1;
                """,
            ) as cur:
                row = await cur.fetchone()
                if row and row["value"]:
                    return str(row["value"])

    return "bold"


async def set_text_style(style: str, scope: str = "global", entity_id: int = 0) -> bool:
    if style not in AVAILABLE_FONT_STYLES:
        return False

    await ensure_text_style_tables()
    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO visual_identity_settings (scope, entity_id, key, value, updated_at)
                VALUES (?, ?, 'font_style', ?, CURRENT_TIMESTAMP)
                ON CONFLICT(scope, entity_id, key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (scope, entity_id, style),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to set text style in DB: %s", e)
            return False


async def get_link_style(scope: str = "global", entity_id: int = 0) -> str:
    await ensure_text_style_tables()
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT value FROM visual_identity_settings
            WHERE scope = ? AND entity_id = ? AND key = 'link_style'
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
                WHERE scope = 'global' AND entity_id = 0 AND key = 'link_style'
                LIMIT 1;
                """,
            ) as cur:
                row = await cur.fetchone()
                if row and row["value"]:
                    return str(row["value"])

    return "text_link"


async def set_link_style(link_style: str, scope: str = "global", entity_id: int = 0) -> bool:
    if link_style not in AVAILABLE_LINK_STYLES:
        return False

    await ensure_text_style_tables()
    async with get_db(config.database_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO visual_identity_settings (scope, entity_id, key, value, updated_at)
                VALUES (?, ?, 'link_style', ?, CURRENT_TIMESTAMP)
                ON CONFLICT(scope, entity_id, key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (scope, entity_id, link_style),
            )
            await conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to set link style in DB: %s", e)
            return False


def generate_font_preview(style_key: str, sample_text: Optional[str] = None) -> str:
    sample = sample_text or "هندسة البرمجيات والنظم الذكية"
    formatted = apply_font_style(sample, style=style_key, sanitize=True)
    label = AVAILABLE_FONT_STYLES.get(style_key, style_key)
    return f"• <b>{label}:</b>\n  └── {formatted}"


def generate_link_preview(style_key: str, sample_title: Optional[str] = None) -> str:
    title = sample_title or "المحاضرة 1: مقدمة عامة"
    sample_url = "https://t.me/telegram"
    formatted = format_link_entry(url=sample_url, text=title, link_style=style_key, button_label="فتح ↗️", symbol="▫️")
    label = AVAILABLE_LINK_STYLES.get(style_key, style_key)
    return f"• <b>{label}:</b>\n  └── {formatted}"


def generate_all_styles_comparison(sample_text: Optional[str] = None) -> str:
    lines = ["🎨 <b>معاينة مقارنة أنماط الخطوط المتاحة:</b>\n━━━━━━━━━━━━━━━━━━━━━"]
    for key in AVAILABLE_FONT_STYLES:
        lines.append(generate_font_preview(key, sample_text))
    return "\n\n".join(lines)


def generate_all_links_comparison(sample_title: Optional[str] = None) -> str:
    lines = ["🔗 <b>معاينة مقارنة أنماط الروابط المتاحة:</b>\n━━━━━━━━━━━━━━━━━━━━━"]
    for key in AVAILABLE_LINK_STYLES:
        lines.append(generate_link_preview(key, sample_title))
    return "\n\n".join(lines)