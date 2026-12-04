import html
import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger(__name__)

MAX_TELEGRAM_CAPTION_LENGTH: int = 1024
SUPPORTED_HTML_TAGS: Set[str] = {
    "b",
    "i",
    "u",
    "s",
    "a",
    "code",
    "pre",
    "blockquote",
    "tg-spoiler",
}

DEFAULT_CAPTION_PATTERN: str = (
    "{symbol_prefix}<b>{subject}</b>\n"
    "{item_symbol_prefix}{kind_label}\n"
    "{symbol_prefix}قسم: {dept_line}"
)


@dataclass
class CaptionContext:
    subject_name: str
    dept_name: str
    content_kind: str
    item_number: int
    item_title: Optional[str] = None
    dept_index_url: Optional[str] = None
    symbol: str = ""
    custom_symbol: Optional[str] = None
    symbol_scope: str = "both"
    academic_year: Optional[int] = None
    course: Optional[int] = None
    bilingual: bool = False
    include_title: bool = False


def balance_html_tags(text: str) -> str:
    open_tags: List[str] = []
    i = 0
    text_len = len(text)

    while i < text_len:
        if text[i] == "<":
            close_idx = text.find(">", i)
            if close_idx != -1:
                tag_content = text[i + 1 : close_idx].strip()
                if tag_content.startswith("/"):
                    tag_name = tag_content[1:].split()[0].lower()
                    if open_tags and open_tags[-1] == tag_name:
                        open_tags.pop()
                elif not tag_content.endswith("/"):
                    tag_name = tag_content.split()[0].lower()
                    if tag_name in SUPPORTED_HTML_TAGS:
                        open_tags.append(tag_name)
                i = close_idx
        i += 1

    repaired = text
    for tag in reversed(open_tags):
        repaired += f"</{tag}>"

    return repaired


def truncate_caption_html(caption: str, max_length: int = MAX_TELEGRAM_CAPTION_LENGTH) -> str:
    if len(caption) <= max_length:
        return balance_html_tags(caption)

    cutoff = max_length - 4
    truncated = caption[:cutoff]

    last_space = truncated.rfind(" ")
    last_newline = truncated.rfind("\n")
    safe_split = max(last_space, last_newline)

    if safe_split > cutoff // 2:
        truncated = truncated[:safe_split]

    truncated += "..."
    return balance_html_tags(truncated)


def get_localized_kind_label(
    content_kind: str,
    item_number: int,
    item_title: Optional[str] = None,
    bilingual: bool = False,
    include_title: bool = False,
) -> str:
    kind = (content_kind or "lecture").lower().strip()

    if kind == "guide":
        base_label = "المصدر (Course Guide)" if bilingual else "المصدر"
    elif kind == "lab":
        base_label = f"المختبر العملي {item_number} (Lab)" if bilingual else f"المختبر العملي {item_number}"
    elif kind == "summary":
        base_label = f"ملخص شامل (Lec 1 - {item_number})" if bilingual else f"ملخص شامل {item_number}"
    elif kind == "lab_summary":
        base_label = f"ملخص مختبر (Lab {item_number})" if bilingual else f"ملخص مختبر {item_number}"
    else:
        base_label = f"المحاضرة {item_number} (Lec {item_number})" if bilingual else f"المحاضرة {item_number}"

    if include_title and item_title and item_title.strip():
        clean_title = html.escape(item_title.strip())
        return f"{base_label} - <i>{clean_title}</i>"

    return base_label


def compile_template_map(ctx: CaptionContext) -> Dict[str, str]:
    s_clean = html.escape(ctx.subject_name.strip())
    d_clean = html.escape(ctx.dept_name.strip())

    base_sym = html.escape(ctx.symbol.strip()) if ctx.symbol else ""
    if ctx.custom_symbol and ctx.symbol_scope in ("caption", "both"):
        item_sym = html.escape(ctx.custom_symbol.strip())
    else:
        item_sym = base_sym

    sym_pfx = f"{base_sym} " if base_sym else ""
    item_sym_pfx = f"{item_sym} " if item_sym else ""

    kind_label = get_localized_kind_label(
        content_kind=ctx.content_kind,
        item_number=ctx.item_number,
        item_title=ctx.item_title,
        bilingual=ctx.bilingual,
        include_title=ctx.include_title,
    )

    clean_url = ""
    if ctx.dept_index_url and (ctx.dept_index_url.startswith("http") or ctx.dept_index_url.startswith("tg://")):
        clean_url = html.escape(ctx.dept_index_url.strip(), quote=True)

    if clean_url:
        dept_line = f'<a href="{clean_url}">{d_clean}</a>'
        dept_link = f'<a href="{clean_url}">فهرست القسم</a>'
    else:
        dept_line = d_clean
        dept_link = d_clean

    return {
        "subject": s_clean,
        "dept": d_clean,
        "dept_line": dept_line,
        "dept_link": dept_link,
        "dept_url": clean_url or "https://t.me",
        "kind": html.escape(ctx.content_kind),
        "kind_label": kind_label,
        "item_number": str(ctx.item_number),
        "item_title": html.escape(ctx.item_title.strip()) if ctx.item_title else "",
        "symbol": base_sym,
        "item_symbol": item_sym,
        "symbol_prefix": sym_pfx,
        "item_symbol_prefix": item_sym_pfx,
        "academic_year": str(ctx.academic_year) if ctx.academic_year else "",
        "course": str(ctx.course) if ctx.course else "",
    }


def render_caption(
    context: CaptionContext,
    template_pattern: Optional[str] = None,
) -> str:
    data_map = compile_template_map(context)
    pattern = template_pattern.strip() if template_pattern and template_pattern.strip() else DEFAULT_CAPTION_PATTERN

    try:
        raw_rendered = pattern.format(**data_map)
    except (KeyError, ValueError, IndexError) as e:
        logger.warning("Failed to format caption with pattern, using fallback: %s", e)
        raw_rendered = DEFAULT_CAPTION_PATTERN.format(**data_map)

    raw_rendered = re.sub(r"^[ \t]+", "", raw_rendered, flags=re.MULTILINE)
    raw_rendered = re.sub(r"\n{3,}", "\n\n", raw_rendered)
    return truncate_caption_html(raw_rendered)


def render_simple_caption(
    subject_name: str,
    content_kind: str,
    item_number: int,
    dept_name: str,
    dept_index_url: Optional[str] = None,
    template: Optional[Dict[str, Any]] = None,
    item_title: Optional[str] = None,
    custom_symbol: Optional[str] = None,
    symbol_scope: str = "both",
) -> str:
    tmpl = template or {}
    pattern = tmpl.get("pattern") or tmpl.get("caption_pattern")

    raw_symbol = (tmpl.get("symbol") or "").strip()
    if raw_symbol in ("▫️", "◼️"):
        raw_symbol = ""

    ctx = CaptionContext(
        subject_name=subject_name,
        dept_name=dept_name,
        content_kind=content_kind,
        item_number=item_number,
        item_title=item_title,
        dept_index_url=dept_index_url,
        symbol=raw_symbol,
        custom_symbol=custom_symbol,
        symbol_scope=symbol_scope,
        bilingual=bool(tmpl.get("bilingual", False)),
        include_title=bool(tmpl.get("include_title", False)),
    )

    return render_caption(context=ctx, template_pattern=pattern)