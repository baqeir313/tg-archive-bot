import html
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit
from typing import Any, Dict, List, Optional, Tuple, Union

from bot.utils.telegram import build_post_url


YEAR_LABELS: Dict[int, str] = {1: 'المرحلة الأولى', 2: 'المرحلة الثانية', 3: 'المرحلة الثالثة', 4: 'المرحلة الرابعة', 5: 'المرحلة الخامسة', 6: 'المرحلة السادسة'}
COURSE_LABELS: Dict[int, str] = {1: 'الفصل الدراسي الأول', 2: 'الفصل الدراسي الثاني', 3: 'الفصل الصيفي'}
DEFAULT_FALLBACK_TEMPLATE = {
    "separator": "────────────────────",
    "button_text": "فتح",
    "symbol": "",
    "symbol_position": "item",
    "header_text": "",
    "text_style": "normal",
    "link_style": "hyperlink",
}
STYLES = {
    "normal": "", "bold": "b", "italic": "i", "underline": "u",
    "spoiler": "tg-spoiler", "quote": "blockquote", "blockquote": "blockquote",
}


def esc(value):
    return html.escape(str(value or ""), quote=True)


def valid_url(value):
    value = str(value or "").strip()
    if not value or any(c.isspace() or ord(c) < 32 for c in value):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme.lower() in {"http", "https", "tg"} and bool(parsed.netloc)
    except ValueError:
        return False


def _safe_link(url, anchor_text="فتح"):
    label = esc(anchor_text or "فتح")
    return f'<a href="{esc(str(url).strip())}">{label}</a>' if valid_url(url) else label


def apply_style(safe_html, style):
    tag = STYLES.get(str(style or "normal").lower(), "")
    return f"<{tag}>{safe_html}</{tag}>" if tag else safe_html


class _TextLength(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.units = 0

    def handle_data(self, data):
        self.units += len(data.encode("utf-16-le")) // 2


def html_length(text):
    parser = _TextLength()
    parser.feed(text)
    parser.close()
    return parser.units


def _truncate_telegram_html(text, max_len=4050):
    """Keep tags/entities whole, then close all open tags at the boundary."""
    if html_length(text) <= max_len:
        return text
    suffix = "\n… (تم اختصار القائمة)"
    budget = max_len - len(suffix.encode("utf-16-le")) // 2
    output, stack, used = [], [], 0
    tokens = re.findall(r"<[^>]*>|&(?:#\d+|#x[0-9a-fA-F]+|\w+);|[^<&]+|[<&]", text)
    for token in tokens:
        if token.startswith("<") and token.endswith(">"):
            match = re.match(r"</?([\w-]+)", token)
            if match:
                tag = match.group(1)
                if token.startswith("</"):
                    if stack and stack[-1] == tag:
                        stack.pop()
                else:
                    stack.append(tag)
            output.append(token)
            continue
        if token.startswith("&") and token.endswith(";"):
            size = len(html.unescape(token).encode("utf-16-le")) // 2
            if used + size > budget:
                break
            output.append(token)
            used += size
            continue
        for char in token:
            size = len(char.encode("utf-16-le")) // 2
            if used + size > budget:
                break
            output.append(char)
            used += size
        else:
            continue
        break
    return "".join(output) + "".join(f"</{tag}>" for tag in reversed(stack)) + esc(suffix)


def render_lecture_caption(subject_name: str, content_kind: str, item_number: int, dept_name: str, dept_index_url=None, template=None, item_title=None, custom_symbol=None, symbol_scope='both', include_title=False, part_number: int = 0, **kwargs) -> str:
    from bot.services.identity_hub import render_caption
    return render_caption(subject_name, content_kind, item_number, dept_name,
                          part_number=part_number or kwargs.get('part_number', 0),
                          template=template, item_title=item_title or kwargs.get('title'), custom_symbol=custom_symbol,
                          symbol_scope=symbol_scope, dept_index_url=dept_index_url, **kwargs)


def _subject_index_number(item):
    start = int(item.get('item_number') or 0)
    end = int(item.get('number_end') or start)
    if start <= 0:
        return '--'
    if end > start:
        return f'{start:02d}–{end:02d}'
    return f'{start:02d}'


def _normalized_subject_item(item):
    normalized = dict(item)
    kind = str(normalized.get('content_kind') or 'lecture').lower()
    title = str(normalized.get('title') or '').strip()
    start = int(normalized.get('item_number') or 0)
    if title:
        from bot.services.import_engine.import_parser import describe
        if kind == 'guide':
            probe = f'Reference {title}'
        else:
            prefix = 'Lab' if kind in ('lab', 'lab_summary') else 'Lec'
            probe = f'{prefix} {start or ""} {title}'
        detected = describe(probe)
        if kind == 'lecture' and detected['content_kind'] in {'lab', 'summary', 'guide'}:
            normalized['content_kind'] = detected['content_kind']
        if not int(normalized.get('part_number') or 0) and detected['part_number']:
            normalized['part_number'] = detected['part_number']
        if not normalized.get('attachment') and detected['attachment']:
            normalized['attachment'] = detected['attachment']
        if normalized.get('content_kind') == 'guide':
            guide_data = describe(title)
            normalized['title'] = guide_data['title'] or detected['title'] or title
    return normalized


def _subject_index_variant(item):
    part = int(item.get('part_number') or 0)
    attachment = str(item.get('attachment') or '').strip().lower()
    labels = []
    if part:
        labels.append(f'Part {part}')
    attachment_labels = {
        'mindmap': 'مخطط ذهني',
        'appendix': 'ملحق',
        'merged': 'دمج',
        'slides': 'Slides',
        'questions': 'Questions',
        'solutions': 'Solutions',
    }
    if attachment in attachment_labels:
        if attachment != 'merged' or not int(item.get('number_end') or 0):
            labels.append(attachment_labels[attachment])
    return ''.join(f' — {label}' for label in labels)


def _subject_index_line(item):
    kind = str(item.get('content_kind') or 'lecture').lower()
    number = _subject_index_number(item)
    if kind == 'lab':
        label = f'📗 Lab {number}'
    elif kind == 'summary':
        label = f'📝 Lec {number} — Summary'
    elif kind == 'lab_summary':
        label = f'🧪 Lab {number} — Summary'
    elif kind == 'guide':
        title = str(item.get('title') or '').strip()
        label = '📚 Reference' + (f' ( {esc(title)} )' if title else '')
    elif str(item.get('attachment') or '').strip().lower() == 'mindmap':
        label = f'🧠 Lec {number}'
    else:
        label = f'📘 Lec {number}'
    if kind != 'guide':
        label += _subject_index_variant(item)
    url = item.get('post_url') or ''
    link = _safe_link(url, 'دوس هنا') if valid_url(url) else '<i>رابط غير صالح</i>'
    return f'{label} \u200e➔\u200e {link}'


def render_subject_index_pages(subject, items, template=None, department_url=None):
    from bot.services.identity_hub import effective
    t = effective(template or DEFAULT_FALLBACK_TEMPLATE, 'subject')
    title = esc(subject.get('name'))
    if subject.get('department_name'):
        title += ' | ' + esc(subject['department_name'])
    header_lines = []
    if valid_url(department_url):
        department_name = str(subject.get('department_name') or 'القسم')
        header_lines.append(
            '↶ ' + _safe_link(department_url, f'الرجوع إلى فهرست {department_name}')
        )
    header_lines.append('<b>' + title + '</b>')
    header = '\n'.join(header_lines)
    if t.get('header_text') and t['header_text'] != 'Lec Index':
        header += '\n' + esc(t['header_text'])
    if t.get('separator'):
        header += '\n' + esc(t['separator'])
    order = {'guide': 0, 'lecture': 1, 'summary': 2, 'lab': 3, 'lab_summary': 4}
    normalized_items = [_normalized_subject_item(item) for item in items]
    sorted_items = sorted(normalized_items, key=lambda i: (order.get(i.get('content_kind'), 4),
        not bool(i.get('item_number')), i.get('item_number') or 0,
        i.get('part_number') or 0, i.get('id') or 0))
    chunks, rows = [], []
    for item in sorted_items:
        line = apply_style(_subject_index_line(item), t.get('text_style'))
        if html_length(header + '\n' + line) > 3700:
            raise ValueError('عنوان المادة أو أحد عناوين الملفات طويل جداً للفهرسة.')
        if rows and (len(rows) >= 45 or html_length(header + '\n' + '\n'.join(rows + [line])) > 3700):
            chunks.append(rows)
            rows = []
        rows.append(line)
    if rows or not chunks:
        chunks.append(rows or ['<i>لا توجد ملفات منشورة لهذه المادة بعد.</i>'])
    pages = []
    for number, lines in enumerate(chunks, 1):
        heading = header + (f'\nالصفحة {number}/{len(chunks)}' if len(chunks) > 1 else '')
        pages.append((heading + '\n' + '\n'.join(lines), None))
    return pages


def render_subject_index_text(subject, items, template=None):
    return render_subject_index_pages(subject, items, template)[0]


def render_department_combined_index_text(dept_name: str, stages_data: Dict[int, Dict[int, List[Dict[str, Any]]]], index_channel_id: Union[str, int], index_channel_username: Optional[str], template: Optional[Dict[str, Any]]=None, main_index_url: Optional[str]=None) -> str:
    from bot.services.identity_hub import effective
    tmpl = effective(template or DEFAULT_FALLBACK_TEMPLATE, 'department')
    separator = esc(tmpl.get('separator', '━━━━━━━━━━━━━━━━━━━━'))
    symbol = (tmpl.get('symbol') or '').strip()
    sym_prefix = esc(symbol) + ' ' if symbol else ''
    d_clean = html.escape(dept_name.strip())
    lines = []
    if valid_url(main_index_url):
        lines.append('↶ ' + _safe_link(main_index_url, 'الرجوع إلى الفهرست الرئيسي'))
    lines.append(f'<b>{d_clean}</b>')
    if tmpl.get('header_text'):
        lines.append(esc(tmpl['header_text']))
    lines.append(separator)
    valid_years = []
    if stages_data:
        for y in sorted(stages_data.keys()):
            courses_dict = stages_data.get(y, {})
            has_subjs = any((bool(subjs) for subjs in courses_dict.values()))
            if has_subjs:
                valid_years.append(y)
    if not valid_years:
        lines.append('<i>لا توجد مواد مضافة لهذا القسم بعد.</i>')
        return _truncate_telegram_html('\n'.join(lines))
    rendered_stages: List[str] = []
    for year in valid_years:
        courses_subjects = stages_data.get(year, {})
        year_str = YEAR_LABELS.get(year, f'المرحلة {year}')
        stage_block = [f'<b>{year_str} :</b>']
        if tmpl.get('text_style') not in ('quote', 'blockquote'):
            stage_block.append('<blockquote expandable>')
        has_subjects_in_stage = False
        course_keys = sorted(courses_subjects.keys())
        for course_num in course_keys:
            subjs = courses_subjects.get(course_num, [])
            if not subjs:
                continue
            has_subjects_in_stage = True
            course_title = COURSE_LABELS.get(course_num, f'الفصل {course_num}')
            stage_block.append(f'<b>{course_title}</b>')
            for s in subjs:
                s_name = html.escape(s.get('name', '').strip())
                msg_id = s.get('index_message_id')
                if msg_id:
                    url = build_post_url(index_channel_id, index_channel_username, msg_id)
                    stage_block.append(apply_style(f'{sym_prefix}<a href="{html.escape(url, quote=True)}">{s_name}</a>', tmpl.get('text_style')))
                else:
                    stage_block.append(apply_style(f'{sym_prefix}{s_name}', tmpl.get('text_style')))
            stage_block.append('')
        if stage_block and stage_block[-1] == '':
            stage_block.pop()
        if tmpl.get('text_style') not in ('quote', 'blockquote'):
            stage_block.append('</blockquote>')
        if has_subjects_in_stage:
            rendered_stages.append('\n'.join(stage_block))
    if rendered_stages:
        stage_sep = f'\n\n{separator}\n\n'
        lines.append(stage_sep.join(rendered_stages))
    else:
        lines.append('<i>لا توجد مواد مضافة لهذا القسم بعد.</i>')
    return _truncate_telegram_html('\n'.join(lines))


def render_main_index_text(departments, dept_urls, custom_items=None, template=None):
    """Render only the supplied main_index template; never read global defaults from DB."""
    t = dict(DEFAULT_FALLBACK_TEMPLATE, **(template or {}))
    header = t.get("header_text") or "— فهرست التدحرج الشامل —"
    separator = esc(t.get("separator"))
    prefix = esc(t.get("symbol")) + " " if t.get("symbol") else ""
    button = t.get("button_text") or "فتح"
    lines = []

    active_items = [item for item in (custom_items or []) if item.get("is_active", 1)]
    top_items = sorted(
        (item for item in active_items if item.get("section", "top") == "top"),
        key=lambda item: (item.get("display_order") is None, item.get("display_order") or item.get("sort_order") or 0, item.get("id") or 0),
    )
    bottom_items = sorted(
        (item for item in active_items if item.get("section", "top") != "top"),
        key=lambda item: (item.get("display_order") is None, item.get("display_order") or item.get("sort_order") or 0, item.get("id") or 0),
    )

    def append_item(item):
        title, url = str(item.get("title") or ""), item.get("url", "")
        if item.get("item_type") == "text" or not valid_url(url):
            body = esc(title)
        elif item.get("link_mode") == "hyperlink":
            body = _safe_link(url, title)
        else:
            body = esc(title) + " : " + _safe_link(url, button)
        style = item.get("text_style") or t.get("text_style", "normal")
        lines.append(apply_style(prefix + body, style))
        if item.get("caption"):
            lines.append(f"<i>{esc(item['caption'])}</i>")

    preamble_items = [
        item for item in top_items
        if "حساب فريق" in str(item.get("title") or "")
    ]
    body_top_items = [item for item in top_items if item not in preamble_items]
    for item in preamble_items:
        append_item(item)
    if preamble_items and separator:
        lines.append(separator)
    lines.append(f"<b>{esc(header)}</b>")
    if separator:
        lines.append(separator)
    for item in body_top_items:
        append_item(item)
    if body_top_items and separator:
        lines.append(separator)

    def is_ai_department(department):
        name = re.sub(r"\s+", " ", str(department.get("name") or "")).strip()
        return any(
            marker in name
            for marker in (
                "الذكاء الاصطناعي",
                "البيانات الضخمة",
                "التطبيقات الطبية الحيوية",
                "التطبيقات الهندسية",
            )
        )

    excellence = [department for department in departments if not is_ai_department(department)]
    ai_departments = [department for department in departments if is_ai_department(department)]

    def append_department_group(title, group):
        if not group:
            return
        lines.append(f"<b>{esc(title)} :</b>")
        for department in group:
            name = str(department.get("name") or "")
            label = name if name.startswith("قسم") else "قسم " + name
            url = dept_urls.get(department["id"], "")
            link = _safe_link(url, button) if valid_url(url) else "<i>قيد التجهيز</i>"
            lines.append(f"• {esc(label)} : {link}")

    append_department_group("كلية التميز", excellence)
    if excellence and ai_departments:
        lines.append("")
    append_department_group("كلية الذكاء الاصطناعي", ai_departments)

    if bottom_items and separator:
        lines.append(separator)
    for item in bottom_items:
        append_item(item)
    result = "\n".join(lines)
    if html_length(result) > 4096:
        raise ValueError("الفهرست يتجاوز 4096 وحدة نصية. اختصر الترويسة أو الأوصاف أو أخفِ بعض البنود، ثم أعد التحديث.")
    return result
