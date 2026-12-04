import html
from typing import Any, Dict, List, Optional, Tuple, Union
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

# ثيم افتراضي نظيف وخالٍ تماماً من الإيموجيات والأسهم
DEFAULT_THEME: Dict[str, Any] = {
    "header_title": "الفهرست الأكاديمي العام والأرشيف الشامل",
    "header_subtitle": "",
    "separator": "━━━━━━━━━━━━━━━━━━━━",
    "item_symbol": "",
    "dept_symbol": "",
    "button_text": "فتح",
    "link_style": "hyperlink",
    "font_style": "bold",
    "dept_layout": "list",
    "show_counts": True,
}


def _safe_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    clean = url.strip()
    if clean.startswith("http://") or clean.startswith("https://") or clean.startswith("tg://"):
        return clean
    return None


def _safe_link(url: str, anchor_text: str = "فتح") -> str:
    valid_url = _safe_url(url)
    text = (anchor_text or "فتح").strip()
    if text in ("دخول ↗️", "فتح ↗️", "تحميل", "تحميل ↗️"):
        text = "فتح"
    if not valid_url:
        return html.escape(text or "رابط")
    clean_text = html.escape(text or "فتح")
    return f'<a href="{html.escape(valid_url, quote=True)}">{clean_text}</a>'


def apply_font_style(text: str, style: str) -> str:
    clean_style = (style or "").lower().strip()
    if clean_style == "bold":
        return f"<b>{text}</b>"
    if clean_style == "italic":
        return f"<i>{text}</i>"
    if clean_style == "code":
        return f"<code>{text}</code>"
    if clean_style == "spoiler":
        return f"<tg-spoiler>{text}</tg-spoiler>"
    if clean_style == "quote":
        return f"<blockquote>{text}</blockquote>"
    if clean_style == "expandable_quote":
        return f"<blockquote expandable>{text}</blockquote>"
    return text


def _truncate_html(text: str, max_len: int = 4050) -> str:
    if len(text) <= max_len:
        return text
    truncated = text[:max_len]
    last_nl = truncated.rfind("\n")
    if last_nl > max_len // 2:
        truncated = truncated[:last_nl]
    truncated += "\n...\n<i>(تم اختصار الفهرست لتجاوزه الحد الأقصى)</i>"
    open_tags: List[str] = []
    i = 0
    while i < len(truncated):
        if truncated[i] == "<":
            close_idx = truncated.find(">", i)
            if close_idx != -1:
                tag_body = truncated[i + 1:close_idx].strip()
                if tag_body.startswith("/"):
                    tag_name = tag_body[1:].split()[0]
                    if open_tags and open_tags[-1] == tag_name:
                        open_tags.pop()
                elif not tag_body.endswith("/"):
                    tag_name = tag_body.split()[0]
                    if tag_name in ("b", "i", "u", "s", "a", "code", "pre", "blockquote", "tg-spoiler"):
                        open_tags.append(tag_name)
                i = close_idx
        i += 1
    for tag in reversed(open_tags):
        truncated += f"</{tag}>"
    return truncated


def render_custom_item_line(
    item: Dict[str, Any],
    default_symbol: str = "",
    default_btn_text: str = "فتح",
    link_style: str = "hyperlink",
) -> Tuple[str, Optional[InlineKeyboardButton]]:
    raw_title = item.get("title", "").strip()
    title = html.escape(raw_title)
    url = _safe_url(item.get("url"))

    raw_symbol = (item.get("custom_symbol") or default_symbol or "").strip()
    sym_prefix = f"{html.escape(raw_symbol)} " if raw_symbol else ""

    item_type = item.get("item_type", "url")

    raw_btn_text = (item.get("button_text") or default_btn_text or "فتح").strip()
    if raw_btn_text in ("دخول ↗️", "فتح ↗️", "تحميل", "تحميل ↗️"):
        raw_btn_text = "فتح"
    item_btn_text = html.escape(raw_btn_text)

    caption = (item.get("caption") or "").strip()

    button = None
    if not url or item_type == "text" or (url and url.startswith("text://")):
        line = f"{sym_prefix}<b>{title}</b>"
    elif link_style == "button":
        line = f"{sym_prefix}{title}"
        button = InlineKeyboardButton(text=raw_title[:25], url=url)
    elif link_style == "compact":
        line = f"{sym_prefix}{_safe_link(url, title)}"
    else:
        line = f"{sym_prefix}{title} : {_safe_link(url, item_btn_text)}"

    # دعم الكابشن الاختياري للبند
    if caption:
        clean_caption = html.escape(caption)
        line = f"{line}\n<i>{clean_caption}</i>"

    return line, button


def render_department_line(
    dept: Dict[str, Any],
    url: Optional[str],
    dept_symbol: str = "",
    btn_text: str = "فتح",
    link_style: str = "hyperlink",
    font_style: str = "bold",
    show_counts: bool = True,
) -> Tuple[str, Optional[InlineKeyboardButton]]:
    d_name_raw = dept.get("name", "").strip()
    d_name_escaped = html.escape(d_name_raw)
    d_name = apply_font_style(d_name_escaped, font_style) if font_style != "bold" else f"<b>{d_name_escaped}</b>"

    sub_count = dept.get("subjects_count")
    count_badge = f" <i>({sub_count} مادة)</i>" if (show_counts and sub_count is not None) else ""

    valid_url = _safe_url(url)
    raw_sym = (dept.get("custom_symbol") or dept_symbol or "").strip()
    sym_prefix = f"{html.escape(raw_sym)} " if raw_sym else ""

    clean_btn_text = (btn_text or "فتح").strip()
    if clean_btn_text in ("دخول ↗️", "فتح ↗️", "تحميل", "تحميل ↗️"):
        clean_btn_text = "فتح"

    if not valid_url:
        return f"{sym_prefix}قسم {d_name}{count_badge} : <i>قريباً</i>", None

    if link_style == "button":
        line = f"{sym_prefix}قسم {d_name}{count_badge}"
        btn = InlineKeyboardButton(text=f"قسم {d_name_raw[:20]}", url=valid_url)
        return line, btn

    if link_style == "compact":
        line = f"{sym_prefix}<a href=\"{html.escape(valid_url, quote=True)}\">قسم {d_name_escaped}</a>{count_badge}"
        return line, None

    line = f"{sym_prefix}قسم {d_name}{count_badge} : {_safe_link(valid_url, clean_btn_text)}"
    return line, None


def render_main_index(
    departments: List[Dict[str, Any]],
    dept_urls: Dict[int, str],
    custom_items: Optional[List[Dict[str, Any]]] = None,
    template: Optional[Dict[str, Any]] = None,
    theme_settings: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    theme = {**DEFAULT_THEME, **(template or {}), **(theme_settings or {})}

    header_title = (theme.get("header_title") or DEFAULT_THEME["header_title"]).strip()
    if header_title.startswith("🏛 "):
        header_title = header_title[2:].strip()
    header_title = html.escape(header_title)

    header_subtitle = html.escape((theme.get("header_subtitle") or "").strip())
    separator = html.escape((theme.get("separator") or DEFAULT_THEME["separator"]).strip())

    item_symbol = (theme.get("item_symbol") or "").strip()
    if item_symbol == "▫️":
        item_symbol = ""

    dept_symbol = (theme.get("dept_symbol") or "").strip()
    if dept_symbol == "🏛":
        dept_symbol = ""

    btn_text = (theme.get("button_text") or "فتح").strip()
    if btn_text in ("دخول ↗️", "فتح ↗️", "تحميل", "تحميل ↗️"):
        btn_text = "فتح"

    link_style = (theme.get("link_style") or DEFAULT_THEME["link_style"]).lower()
    font_style = (theme.get("font_style") or DEFAULT_THEME["font_style"]).lower()
    show_counts = bool(theme.get("show_counts", True))

    lines: List[str] = [f"<b>{header_title}</b>"]
    if header_subtitle:
        lines.append(f"<i>{header_subtitle}</i>")
    lines.append(separator)

    top_lines: List[str] = []
    bottom_lines: List[str] = []
    inline_keyboard: List[List[InlineKeyboardButton]] = []
    btn_row: List[InlineKeyboardButton] = []

    if custom_items:
        sorted_items = sorted(custom_items, key=lambda x: (x.get("sort_order", 0), x.get("id", 0)))
        for item in sorted_items:
            if not item.get("is_active", 1):
                continue
            line, btn = render_custom_item_line(
                item=item,
                default_symbol=item_symbol,
                default_btn_text=btn_text,
                link_style=link_style,
            )
            sec = item.get("section", "top")
            if sec == "top" or item.get("sort_order", 0) < 0:
                top_lines.append(line)
            else:
                bottom_lines.append(line)

            if btn:
                btn_row.append(btn)
                if len(btn_row) == 2:
                    inline_keyboard.append(btn_row)
                    btn_row = []

    if top_lines:
        lines.extend(top_lines)
        lines.append(separator)

    if departments:
        dept_lines: List[str] = []
        for d in departments:
            d_id = d.get("id", 0)
            url = dept_urls.get(d_id)
            line, btn = render_department_line(
                dept=d,
                url=url,
                dept_symbol=dept_symbol,
                btn_text=btn_text,
                link_style=link_style,
                font_style=font_style,
                show_counts=show_counts,
            )
            dept_lines.append(line)
            if btn:
                btn_row.append(btn)
                if len(btn_row) == 2:
                    inline_keyboard.append(btn_row)
                    btn_row = []

        lines.extend(dept_lines)
    else:
        lines.append("<i>لا توجد أقسام دراسية مضافة حالياً.</i>")

    if bottom_lines:
        lines.append(separator)
        lines.extend(bottom_lines)

    if btn_row:
        inline_keyboard.append(btn_row)

    final_text = _truncate_html("\n".join(lines))
    reply_markup = InlineKeyboardMarkup(inline_keyboard=inline_keyboard) if inline_keyboard else None

    return final_text, reply_markup


def render_main_index_text(
    departments: List[Dict[str, Any]],
    dept_urls: Dict[int, str],
    custom_items: Optional[List[Dict[str, Any]]] = None,
    template: Optional[Dict[str, Any]] = None,
) -> str:
    text, _ = render_main_index(
        departments=departments,
        dept_urls=dept_urls,
        custom_items=custom_items,
        template=template,
    )
    return text