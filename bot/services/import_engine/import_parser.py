import html
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urlsplit

DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')
URL_RE = re.compile(r'(?:https?://|(?:t|telegram)\.me/)[^\s<>"\]\)]+', re.I)
WORDS = {
    'lab': r'labs?|laborator(?:y|ies)|practical|practicals|prac|experiments?|(?:ال)?مختبر(?:ات)?|(?:ال)?تجرب[ةه]|تجارب|(?:ال)?عملي',
    'summary': r'summar(?:y|ies)|summery|summeries|sumary|summry|recap|revision|review|notes?|(?:ال)?ملخص(?:ات)?|تلخيص|خلاص[ةه]|مراجع[ةه]',
    'guide': r'guides?|syllabus|textbooks?|text\s+books?|books?|references?|refs?|resources?|sources?|(?:ال)?دليل|(?:ال)?كتاب|منهج|(?:ال)?مرجع|مراجع|(?:ال)?مصدر|مصادر',
    'lecture': r'lectures?|lecs?|lect|lecutre|lectuer|lectrue|lcture|(?:ال)?محا[ضظ]ر(?:[ةه]|ات)|محاضره|محاظره|(?:ال)?درس|نظري',
}
PATTERNS = {k: re.compile(r'(?<![^\W\d_])(?:' + v + r')(?![^\W\d_])', re.I) for k, v in WORDS.items()}
NUMBER_WORDS = {
    'one': 1, 'first': 1, 'واحد': 1, 'واحدة': 1, 'اول': 1, 'أول': 1,
    'الاول': 1, 'الأول': 1, 'الاولى': 1, 'الأولى': 1,
    'two': 2, 'تو': 2, 'ون': 1, 'ثري': 3, 'second': 2, 'اثنين': 2, 'اثنان': 2, 'ثاني': 2,
    'الثاني': 2, 'الثانية': 2,
    'three': 3, 'third': 3, 'ثلاثة': 3, 'ثلاث': 3, 'الثالث': 3, 'الثالثة': 3,
    'four': 4, 'fourth': 4, 'اربعة': 4, 'أربعة': 4, 'الرابع': 4, 'الرابعة': 4,
    'five': 5, 'fifth': 5, 'خمسة': 5, 'الخامس': 5, 'الخامسة': 5,
    'six': 6, 'sixth': 6, 'ستة': 6, 'السادس': 6, 'السادسة': 6,
    'seven': 7, 'seventh': 7, 'سبعة': 7, 'السابع': 7, 'السابعة': 7,
    'eight': 8, 'eighth': 8, 'ثمانية': 8, 'الثامن': 8, 'الثامنة': 8,
    'nine': 9, 'ninth': 9, 'تسعة': 9, 'التاسع': 9, 'التاسعة': 9,
    'ten': 10, 'tenth': 10, 'عشرة': 10, 'العاشر': 10, 'العاشرة': 10,
}
NUMBER_TOKEN = r'(?:\d{1,4}|' + '|'.join(sorted((re.escape(k) for k in NUMBER_WORDS), key=len, reverse=True)) + r')'
LETTER = r'A-Za-z\u0600-\u06ff'
NUMBER = (r'\s*(?:(?:[-.:#_]|no\.?|number|رقم)\s*)?[\[(]?\s*(' + NUMBER_TOKEN +
          r')(?![' + LETTER + r'])(?:\s*(?:[-–—−]|الى|الي|إلى|to|through)\s*(' +
          NUMBER_TOKEN + r')(?![' + LETTER + r']))?')
PART = re.compile(r'(?<![' + LETTER + r'])(?:parts?|pts?|p|بارت|(?:ال)?جزء|ج)\s*'
                  r'(?:(?:no\.?|رقم)\s*)?[.:#_\-/()]?\s*(' + NUMBER_TOKEN +
                  r')(?![' + LETTER + r'])', re.I)
ATTACHMENTS = {
    'mindmap': re.compile(
        r'(?<!\w)(?:mind[\s_-]*maps?|concept[\s_-]*maps?|'
        r'مخطط(?:ات)?\s*ذهن[يى](?:ة|ه)?|'
        r'(?:خريط|خارط)[ةه]\s*ذهن[يى](?:ة|ه)?|'
        r'(?:خرائط|خارطات)\s*ذهن[يى](?:ة|ه)?|'
        r'(?:خريط|خارط)[ةه]\s*مفاهيم|(?:خرائط|خارطات)\s*مفاهيم)(?!\w)',
        re.I,
    ),
    'appendix': re.compile(r'(?<!\w)(?:appendix|attachment|supplement|ملحق|مرفق|تكمل[ةه])(?!\w)', re.I),
    'merged': re.compile(r'(?<!\w)(?:merged|combined|merge|دمج|مدمج|مجمع)(?!\w)', re.I),
    'slides': re.compile(r'(?<!\w)(?:slides?|presentation|pptx?|سلايدات?|شرائح)(?!\w)', re.I),
    'questions': re.compile(r'(?<!\w)(?:questions?|quiz|mcq|اسئل[ةه]|أسئل[ةه]|كويز)(?!\w)', re.I),
    'solutions': re.compile(r'(?<!\w)(?:solutions?|answers?|حلول|اجوب[ةه]|أجوب[ةه])(?!\w)', re.I),
}
OPEN = re.compile(r'(?<!\w)(?:فتح|دوس هنا|اضغط هنا|اضغط|هنا|الرابط|رابط|تحميل|مشاهدة|open|download|click here|click|link|view)(?!\w)', re.I)


@dataclass
class ParsedImportItem:
    subject_name: str
    content_kind: str
    item_number: int
    url: str
    title: str = ''
    number_end: int = 0
    part_number: int = 0
    attachment: str = ''
    channel_id: str = ''
    message_id: int = 0
    file_id: str = ''
    file_unique_id: str = ''
    source_type: str = 'text'
    raw_line: str = ''


@dataclass
class ParseResult:
    items: list = field(default_factory=list)
    subjects_found: list = field(default_factory=list)
    total_lines_processed: int = 0
    errors: list = field(default_factory=list)
    unresolved: list = field(default_factory=list)


def normalize_digits(text):
    return str(text or '').translate(DIGITS)


def clean_text(text):
    text = str(text or '')
    # Repair common UTF-8 decoded as Windows-1252/Latin-1, never discard valid Arabic.
    if any(c in text for c in 'ÃÂØÙÐð'):
        try:
            raw = b''.join(bytes([ord(c)]) if c in '\x81\x8d\x8f\x90\x9d' else c.encode('cp1252') for c in text)
            text = raw.decode('utf-8')
        except (UnicodeError, ValueError):
            pass
    text = normalize_digits(unicodedata.normalize('NFKC', html.unescape(text)))
    text = re.sub(r'[\u064b-\u065f\u0670\u0640\u200b-\u200f\u202a-\u202e\ufeff]', '', text)
    text = re.sub(r'[\u2190-\u21ff\u2500-\u27ff\u2900-\u297f\u2b00-\u2bff\ufffd\ufe0f]|[\U0001f000-\U0001faff]', ' ', text)
    text = re.sub(r'</?(?:b|i|u|s|blockquote|code|pre|span)[^>]*>', '', text, flags=re.I)
    return re.sub(r'\s+', ' ', text).strip(' \t:|•*_`~')


def _number_value(value):
    value = normalize_digits(value).strip()
    if value.isdecimal():
        return int(value)
    return NUMBER_WORDS.get(value.lower(), 0)


def post_meta(url):
    value = html.unescape(str(url or '').strip())
    if value.startswith(('t.me/', 'telegram.me/')):
        value = 'https://' + value
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {'http', 'https'} or parsed.hostname not in {'t.me', 'telegram.me', 'www.t.me'}:
            return None
        if parsed.username or parsed.password or parsed.port or any(c.isspace() for c in value):
            return None
        match = re.fullmatch(r'/(?:s/)?([A-Za-z][A-Za-z0-9_]{2,})/(\d+)/?', parsed.path)
        private = re.fullmatch(r'/c/(\d+)/(\d+)(?:/(\d+))?/?', parsed.path)
        if private:
            channel, message = '-100' + private[1], int(private[3] or private[2])
        elif match:
            channel, message = '@' + match[1], int(match[2])
        else:
            return None
        if message <= 0:
            return None
        return value, channel, message, f'{channel.lower()}/{message}'
    except ValueError:
        return None


def clean_subject_header(line):
    value = clean_text(line)
    value = re.sub(r'^(?:فهرس(?:ت)?\s+)?(?:المادة|مادة|subject)\s*[:：-]\s*', '', value, flags=re.I)
    return value.split('|', 1)[0].strip(' #*:—-')[:120]


def is_subject_header_candidate(line):
    value = clean_text(line)
    explicit = re.match(r'^(?:فهرس(?:ت)?\s+)?(?:المادة|مادة|subject)\s*[:：-]', value, re.I)
    if explicit:
        return True
    if (not value or len(value) > 140 or URL_RE.search(value)
            or any(p.search(value) for p in PATTERNS.values())
            or any(p.search(value) for p in ATTACHMENTS.values())):
        return False
    if PART.search(value) or re.search(r'(?<!\w)(?:ملحق|مرفق|دمج|appendix)(?!\w)', value, re.I):
        return False
    if value.startswith(('قسم', 'القسم', 'مرحلة', 'المرحلة', 'ملاحظة', 'تنبيه', 'الفصل', 'الكورس')):
        return False
    return '|' in value or bool(re.match(r'\s*[📚📖📗📘📙📌📑]', line))


def describe(raw):
    text = clean_text(URL_RE.sub('', raw)).replace('_', ' ')
    text = re.sub(r'\.(?:pdf|docx?|pptx?|zip|rar)\b', '', text, flags=re.I)
    text = OPEN.sub('', text).strip(' :|[]{}*-')
    part_match = PART.search(text)
    part = _number_value(part_match[1]) if part_match else 0
    masked = PART.sub(' ', text)
    kind = next((k for k in ('lab', 'summary', 'guide', 'lecture') if PATTERNS[k].search(masked)), 'lecture')
    match = None
    marker = None
    for candidate in dict.fromkeys((kind, 'lecture', 'lab', 'summary')):
        for token in PATTERNS[candidate].finditer(masked):
            found = re.match(NUMBER, masked[token.end():], re.I)
            if found:
                match, marker = found, token
                break
        if match:
            break
    bare = re.fullmatch(r'\s*(?:دمج\s*)?' + NUMBER + r'\s*[:|.\-]*', masked, re.I)
    if not match and bare:
        match = bare
    start = _number_value(match[1]) if match else 0
    end = _number_value(match[2]) if match and match[2] else start
    issue = ''
    if match and (not 1 <= start <= end <= 9999):
        issue, start, end = 'مدى أرقام غير صالح؛ حُفظ النص دون تخمين.', 0, 0
    if marker and re.match(r'\s*[/,&+]\s*\d', masked[marker.end() + match.end():]):
        issue, start, end = 'تسلسل أرقام ملتبس؛ حُفظ النص دون تخمين.', 0, 0
    attachment = next((name for name, pattern in ATTACHMENTS.items() if pattern.search(text)), '')
    # Remove only the recognized academic number, never Part/chapter/title numbers.
    title = text
    if start and marker:
        title = re.sub(r'(?:' + WORDS[marker_kind(masked, marker)] + r')' + NUMBER, '', title, count=1, flags=re.I)
    elif start and bare:
        title = ''
    if part_match:
        title = PART.sub(f'Part {part}', title)
    if kind in {'lab', 'summary'}:
        title = PATTERNS[kind].sub('', title)
    elif kind == 'guide':
        title = PATTERNS['guide'].sub('', title, count=1)
    title = clean_text(title).strip(' :|[]{}*-')
    if title.startswith('(') and title.endswith(')'):
        title = title[1:-1].strip()
    if PATTERNS[kind].fullmatch(title):
        title = ''
    if not title and attachment == 'merged':
        title = 'دمج'
    if not start and kind != 'guide' and not issue:
        issue = 'بلا رقم صريح؛ حُفظ كعنصر غير مرقّم.'
    return dict(content_kind=kind, item_number=start, number_end=end, part_number=part,
                attachment=attachment, title=title[:300], issue=issue)


def marker_kind(text, marker):
    return next(k for k, pattern in PATTERNS.items() if pattern.fullmatch(marker.group(0)))


def _get(entity, key, default=None):
    return entity.get(key, default) if isinstance(entity, dict) else getattr(entity, key, default)


def extract_links(text, entities=None):
    spans = []
    units, positions = 0, {0: 0}
    for index, character in enumerate(text):
        units += len(character.encode('utf-16-le')) // 2
        positions[units] = index + 1
    for entity in entities or []:
        kind = str(_get(entity, 'type', ''))
        if kind not in {'text_link', 'url'}:
            continue
        start = positions.get(_get(entity, 'offset', -1))
        end = positions.get(_get(entity, 'offset', -1) + _get(entity, 'length', 0))
        if start is None or end is None or end <= start:
            continue
        url = _get(entity, 'url', '') if kind == 'text_link' else text[start:end]
        spans.append((start, end, url))
    patterns = [re.compile(r'<a\s+[^>]*href=[\"\']([^\"\']+)[\"\'][^>]*>.*?</a>', re.I | re.S),
                re.compile(r'\[[^\]\n]*\]\((https?://[^\s)]+)\)', re.I)]
    for pattern in patterns:
        for match in pattern.finditer(text):
            if not any(a < match.end() and b > match.start() for a, b, _ in spans):
                spans.append((match.start(), match.end(), match[1]))
    for match in URL_RE.finditer(text):
        if not any(a < match.end() and b > match.start() for a, b, _ in spans):
            spans.append((match.start(), match.end(), match[0].rstrip('.,;،؛!')))
    return sorted(spans)


def _academic_context(description):
    start = int(description.get('item_number') or 0)
    if not start:
        return ''
    end = int(description.get('number_end') or start)
    prefix = 'Lab' if description.get('content_kind') == 'lab' else 'Lec'
    return f'{prefix} {start}' + (f'-{end}' if end > start else '')


def _is_continuation(description):
    return not description.get('item_number') and bool(
        description.get('part_number')
        or description.get('attachment')
        or description.get('content_kind') in {'lab', 'summary'}
    )


def _has_academic_signal(value, description=None):
    description = description or describe(value)
    return bool(
        description.get('item_number')
        or description.get('part_number')
        or description.get('attachment')
        or any(pattern.search(clean_text(value)) for pattern in PATTERNS.values())
    )


def _combine_with_context(value, context):
    value = clean_text(value).strip(' :|[]{}*-')
    description = describe(value)
    if context and _is_continuation(description):
        return f'{context} {value}'.strip()
    return value


def _media_label(caption, filename):
    caption = clean_text(caption)
    filename = clean_text(filename)
    caption_info = describe(caption)
    filename_info = describe(filename)
    if caption_info['item_number']:
        label = caption
        if _is_continuation(filename_info):
            label += ' ' + filename
        return label.strip()
    if filename_info['item_number']:
        label = filename
        if _is_continuation(caption_info):
            label += ' ' + caption
        return label.strip()
    return (caption or filename).strip()


def parse_archive_text(raw_text, entities=None, default_subject=''):
    result = ParseResult()
    spans = extract_links(raw_text, entities)
    subject = clean_subject_header(default_subject)
    pending = ''
    context = ''
    offset = 0
    for line_number, line in enumerate(raw_text.splitlines(keepends=True), 1):
        start, stop = offset, offset + len(line)
        offset = stop
        result.total_lines_processed += 1
        links = [(a, b, u) for a, b, u in spans if start <= a < stop]
        if not links:
            if is_subject_header_candidate(line):
                subject, pending, context = clean_subject_header(line), '', ''
            else:
                cleaned = clean_text(line)
                ignored = re.match(r'^(?:قسم|القسم|مرحلة|المرحلة|الفصل|ملاحظة|Forwarded|Pinned)', cleaned, re.I)
                if cleaned and not ignored:
                    description = describe(cleaned)
                    if _has_academic_signal(cleaned, description):
                        if description['item_number']:
                            pending = cleaned
                            context = _academic_context(description) or context
                        elif _is_continuation(description):
                            pending = _combine_with_context(cleaned, context)
                        else:
                            pending = cleaned
            continue
        cursor, inherited = start, pending
        for link_index, (a, b, url) in enumerate(links):
            label = raw_text[cursor:a]
            anchor = raw_text[a:b]
            cursor = b
            if not URL_RE.search(anchor) and not anchor.lstrip().startswith('<a'):
                label += ' ' + anchor
            if link_index == len(links) - 1:
                label += ' ' + raw_text[b:stop]
            label = OPEN.sub('', clean_text(label)).strip(' :|[]{}*-')
            if not label:
                label = inherited
            label = _combine_with_context(label, context)
            inherited = label or inherited
            meta = post_meta(url)
            if not meta or not subject:
                reason = 'رابط منشور تيليجرام غير صالح' if not meta else 'اسم المادة غير محدد'
                result.unresolved.append({'line': line_number, 'raw': line.strip(), 'url': str(url), 'reason': reason})
                result.errors.append(f'السطر {line_number}: {reason}')
                continue
            description = describe(label)
            issue = description.pop('issue')
            context = _academic_context(description) or context
            if issue:
                result.errors.append(f'السطر {line_number}: {issue}')
            item = ParsedImportItem(subject_name=subject, url=meta[0], channel_id=meta[1],
                                    message_id=meta[2], raw_line=line.strip(), **description)
            result.items.append(item)
            if subject not in result.subjects_found:
                result.subjects_found.append(subject)
        pending = context or inherited
    return result


def parse_message(message, default_subject=''):
    text = message.text or message.caption or ''
    entities = message.entities if message.text else message.caption_entities
    media = next((getattr(message, k, None) for k in ('document', 'video', 'audio', 'voice', 'animation', 'photo') if getattr(message, k, None)), None)
    origin = getattr(message, 'forward_origin', None)
    origin_chat = getattr(origin, 'chat', None)
    original_id = getattr(origin, 'message_id', None)
    if origin_chat and original_id and (media or not extract_links(text, entities)):
        name = origin_chat.username
        base = f'https://t.me/{name}' if name else f'https://t.me/c/{str(origin_chat.id).removeprefix("-100")}'
        # A file caption may contain a department-index link; use the original file post.
        spans = extract_links(text, entities)
        for start, end, _ in reversed(spans):
            text = text[:start] + ' ' + text[end:]
        filename = getattr(media, 'file_name', '') or ''
        label = _media_label(text, filename)
        subject = clean_subject_header(default_subject)
        for line in text.splitlines():
            if is_subject_header_candidate(line):
                subject = clean_subject_header(line)
        description = describe(label)
        issue = description.pop('issue')
        result = ParseResult(total_lines_processed=len(text.splitlines()))
        url = base + '/' + str(original_id)
        if subject:
            result.items.append(ParsedImportItem(subject, url=url, channel_id=str(origin_chat.id),
                message_id=original_id, raw_line=text or filename, **description))
            result.subjects_found.append(subject)
            if issue:
                result.errors.append(issue)
        else:
            result.unresolved.append({'line': 0, 'raw': text or filename, 'url': url, 'reason': 'اسم المادة غير محدد'})
            result.errors.append('اسم المادة غير محدد.')
        for item in result.items:
            item.source_type = 'forward'
            if media and not isinstance(media, list):
                item.file_id = getattr(media, 'file_id', '')
                item.file_unique_id = getattr(media, 'file_unique_id', '')
        return result
    result = parse_archive_text(text, entities, default_subject)
    if not result.items and not result.unresolved:
        result.unresolved.append({'line': 0, 'raw': text, 'url': '', 'reason': 'لم يوجد رابط أصلي قابل للاستخراج'})
        result.errors.append('لم يوجد رابط أصلي قابل للاستخراج.')
    return result


def parse_forwarded_message(message, default_subject=''):
    return parse_message(message, default_subject).items


def parse_forwarded_messages_batch(messages, default_subject=''):
    combined = ParseResult()
    for message in messages:
        result = parse_message(message, default_subject)
        combined.items.extend(result.items)
        combined.errors.extend(result.errors)
        combined.unresolved.extend(result.unresolved)
        combined.total_lines_processed += result.total_lines_processed
    combined.subjects_found = list(dict.fromkeys(i.subject_name for i in combined.items))
    return combined


def convert_to_candidates(parsed_items):
    return list(parsed_items)