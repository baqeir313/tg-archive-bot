import html
import logging
from typing import Any, Dict, List, Optional, Tuple
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from config import config
from database import db
from database.db import get_db

try:
    from bot.services.visual_identity import (
        text_style_services,
        separator_services,
        emoji_services,
        lecture_style_services,
    )
except ImportError:
    from . import (
        text_style_services,
        separator_services,
        emoji_services,
        lecture_style_services,
    )

logger = logging.getLogger(__name__)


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


async def get_effective_identity(scope: str = "global", entity_id: int = 0) -> Dict[str, Any]:
    font_style = await text_style_services.get_text_style(scope=scope, entity_id=entity_id)
    link_style = await text_style_services.get_link_style(scope=scope, entity_id=entity_id)
    separator = await separator_services.get_separator(scope=scope, entity_id=entity_id)
    symbol = await emoji_services.get_symbol(scope=scope, entity_id=entity_id)
    dept_symbol = await emoji_services.get_department_symbol(dept_id=entity_id if scope == "department" else 0)
    caption_template = await lecture_style_services.get_active_template(scope=scope, entity_id=entity_id)

    return {
        "font_style": font_style,
        "link_style": link_style,
        "separator": separator,
        "symbol": symbol,
        "dept_symbol": dept_symbol,
        "caption_template": caption_template.get("pattern"),
        "template_name": caption_template.get("name"),
    }


async def preview_subject_index(
    subject_id: Optional[int] = None,
    overrides: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    identity = await get_effective_identity(scope="subject", entity_id=subject_id or 0)
    if overrides:
        identity.update({k: v for k, v in overrides.items() if v is not None})

    font_style = identity["font_style"]
    link_style = identity["link_style"]
    separator = identity["separator"]
    symbol = identity["symbol"]

    subject_name = "الذكاء الاصطناعي والتعلم العميق"
    dept_name = "علوم الحاسوب"

    if subject_id:
        real_sub = await _safe_db_call(db.get_subject_by_id, config.database_path, subject_id)
        if real_sub:
            subject_name = real_sub.get("name", subject_name)
            dept_name = real_sub.get("department_name", dept_name)

    s_name_escaped = html.escape(subject_name)
    d_name_escaped = html.escape(dept_name)

    header_styled = text_style_services.apply_font_style(f"{s_name_escaped} | {d_name_escaped}", style=font_style, sanitize=False)

    lines = [
        f"📚 {header_styled}",
        separator,
    ]

    mock_items = [
        {"kind": "guide", "label": "المصدر والمراجع", "num": None, "url": "https://t.me"},
        {"kind": "lecture", "label": "المحاضرة 1: مقدمة في الشبكات العصبية", "num": 1, "url": "https://t.me"},
        {"kind": "lecture", "label": "المحاضرة 2: خوارزميات التدرج والتحسين", "num": 2, "url": "https://t.me"},
        {"kind": "lab", "label": "المختبر 1 (Lab): بيئة PyTorch و CUDA", "num": 1, "url": "https://t.me"},
        {"kind": "summary", "label": "ملخص شامل (Lec 1 - 2)", "num": 1, "url": "https://t.me"},
    ]

    inline_keyboard: List[List[InlineKeyboardButton]] = []
    btn_row: List[InlineKeyboardButton] = []

    for item in mock_items:
        if link_style == "button":
            lines.append(f"{symbol} {item['label']}")
            btn = InlineKeyboardButton(text=f"{item['label'][:22]} ↗️", url=item["url"])
            btn_row.append(btn)
            if len(btn_row) == 2:
                inline_keyboard.append(btn_row)
                btn_row = []
        else:
            entry = text_style_services.format_link_entry(
                url=item["url"],
                text=item["label"],
                link_style=link_style,
                button_label="فتح ↗️",
                symbol=symbol,
            )
            lines.append(entry)

    if btn_row:
        inline_keyboard.append(btn_row)

    final_text = "\n".join(lines)
    reply_markup = InlineKeyboardMarkup(inline_keyboard=inline_keyboard) if inline_keyboard else None

    return final_text, reply_markup


async def preview_department_index(
    dept_id: Optional[int] = None,
    overrides: Optional[Dict[str, Any]] = None,
) -> str:
    identity = await get_effective_identity(scope="department", entity_id=dept_id or 0)
    if overrides:
        identity.update({k: v for k, v in overrides.items() if v is not None})

    font_style = identity["font_style"]
    link_style = identity["link_style"]
    separator = identity["separator"]
    symbol = identity["symbol"]
    dept_symbol = identity["dept_symbol"]

    dept_name = "هندسة تقنيات الحاسوب"
    if dept_id:
        real_dept = await _safe_db_call(db.get_department_by_id, config.database_path, dept_id)
        if real_dept:
            dept_name = real_dept.get("name", dept_name)

    d_name_styled = text_style_services.apply_font_style(f"فهرست قسم {html.escape(dept_name)}", style=font_style, sanitize=False)

    lines = [
        f"{dept_symbol} <b>{d_name_styled}</b>",
        separator,
        "📌 <b>المرحلة الأولى :</b>",
        "<blockquote expandable>",
        "<b>•1• الفصل الدراسي الأول</b>",
    ]

    mock_subjects_c1 = ["البرمجة المهيكلة والمنطق البرمجي", "الرياضيات المتقدمة 1"]
    for s in mock_subjects_c1:
        entry = text_style_services.format_link_entry(
            url="https://t.me",
            text=s,
            link_style=link_style,
            button_label="فهرست المادة ↗️",
            symbol=symbol,
        )
        lines.append(entry)

    lines.extend([
        "",
        "<b>•2• الفصل الدراسي الثاني</b>",
    ])

    mock_subjects_c2 = ["تراكيب البيانات والخوارزميات", "معمارية الحاسوب الرقمية"]
    for s in mock_subjects_c2:
        entry = text_style_services.format_link_entry(
            url="https://t.me",
            text=s,
            link_style=link_style,
            button_label="فهرست المادة ↗️",
            symbol=symbol,
        )
        lines.append(entry)

    lines.extend([
        "</blockquote>",
        "",
        separator,
        "📌 <b>المرحلة الثانية :</b>",
        "<blockquote expandable>",
        "<b>•1• الفصل الدراسي الأول</b>",
    ])

    lines.append(
        text_style_services.format_link_entry(
            url="https://t.me",
            text="نظم التشغيل والشبكات السلكية",
            link_style=link_style,
            button_label="فهرست المادة ↗️",
            symbol=symbol,
        )
    )
    lines.append("</blockquote>")

    return "\n".join(lines)


async def preview_main_index(
    overrides: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    identity = await get_effective_identity(scope="global", entity_id=0)
    if overrides:
        identity.update({k: v for k, v in overrides.items() if v is not None})

    font_style = identity["font_style"]
    link_style = identity["link_style"]
    separator = identity["separator"]
    dept_symbol = identity["dept_symbol"]
    item_symbol = identity["symbol"]

    header_text = text_style_services.apply_font_style("الفهرست الأكاديمي العام والأرشيف الشامل", style=font_style, sanitize=False)

    lines = [
        f"🏛 <b>{header_text}</b>",
        separator,
        f"{item_symbol} <b>التقويم الجامعي وجداول الامتحانات الرسمية</b>",
        f"{item_symbol} {text_style_services.format_link_entry('https://t.me', 'دليل الاستخدام وبوت التواصل مع المشرفين', link_style=link_style, symbol=item_symbol)}",
        separator,
    ]

    mock_depts = [
        "قسم الأمن السيبراني والتحقيق الرقمي",
        "قسم هندسة تقنيات الذكاء الاصطناعي",
        "قسم علوم الحاسوب ونظم المعلومات",
    ]

    inline_keyboard: List[List[InlineKeyboardButton]] = []
    btn_row: List[InlineKeyboardButton] = []

    for d in mock_depts:
        if link_style == "button":
            lines.append(f"{dept_symbol} {d}")
            btn = InlineKeyboardButton(text=f"{d[:20]} ↗️", url="https://t.me")
            btn_row.append(btn)
            if len(btn_row) == 2:
                inline_keyboard.append(btn_row)
                btn_row = []
        else:
            entry = text_style_services.format_link_entry(
                url="https://t.me",
                text=d,
                link_style=link_style,
                button_label="دخول ↗️",
                symbol=dept_symbol,
            )
            lines.append(entry)

    lines.extend([
        separator,
        "<i>💡 هذا الفهرست مثبت ومحدث تلقائياً مع كل رفع للمحاضرات.</i>",
    ])

    if btn_row:
        inline_keyboard.append(btn_row)

    final_text = "\n".join(lines)
    reply_markup = InlineKeyboardMarkup(inline_keyboard=inline_keyboard) if inline_keyboard else None

    return final_text, reply_markup


async def preview_lecture_caption(
    subject_id: Optional[int] = None,
    overrides: Optional[Dict[str, Any]] = None,
) -> str:
    identity = await get_effective_identity(scope="subject", entity_id=subject_id or 0)
    if overrides:
        identity.update({k: v for k, v in overrides.items() if v is not None})

    pattern = identity.get("caption_template") or lecture_style_services.DEFAULT_PATTERN
    symbol = identity.get("symbol", "▫️")

    sample_subject = "الأمن السيبراني والتحقيق الجنائي"
    sample_dept = "هندسة تقنيات الحاسوب"

    if subject_id:
        real_sub = await _safe_db_call(db.get_subject_by_id, config.database_path, subject_id)
        if real_sub:
            sample_subject = real_sub.get("name", sample_subject)
            sample_dept = real_sub.get("department_name", sample_dept)

    rendered = lecture_style_services.render_caption_with_style(
        pattern=pattern,
        subject_name=sample_subject,
        content_kind="lecture",
        item_number=1,
        dept_name=sample_dept,
        dept_index_url="https://t.me",
        item_title="المفاهيم الأساسية والتشفير المتناظر",
        custom_symbol=symbol,
        default_symbol=symbol,
        symbol_scope="both",
    )

    return (
        "📄 <b>معاينة كابشن المحاضرة بالقناة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"{rendered}\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>(هكذا سيظهر الكابشن أسفل ملف PDF فور نشره بالقناة).</i>"
    )


async def preview_theme_summary(theme_data: Optional[Dict[str, Any]] = None) -> str:
    identity = theme_data if theme_data else await get_effective_identity(scope="global", entity_id=0)

    font_style = identity.get("font_style", "bold")
    link_style = identity.get("link_style", "text_link")
    separator = identity.get("separator", "━━━━━━━━━━━━━━━━━━━━")
    symbol = identity.get("symbol", "▫️")
    dept_symbol = identity.get("dept_symbol", "🏛")
    template_name = identity.get("template_name", "النمط الكلاسيكي")

    font_name = text_style_services.AVAILABLE_FONT_STYLES.get(font_style, font_style)
    link_name = text_style_services.AVAILABLE_LINK_STYLES.get(link_style, link_style)

    return (
        "🎨 <b>ملخص حزمة الهوية البصرية الحالية:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• نمط الخط: <b>{font_name}</b>\n"
        f"• نمط الروابط: <b>{link_name}</b>\n"
        f"• الفاصل الهندسي: <code>{html.escape(separator)}</code>\n"
        f"• رمز العناصر: <b>{html.escape(symbol)}</b>\n"
        f"• رمز الأقسام: <b>{html.escape(dept_symbol)}</b>\n"
        f"• قالب الكابشن: <b>{html.escape(template_name)}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>يمكنك النقر على أي عنصر لتعديله ومعاينته حياً.</i>"
    )