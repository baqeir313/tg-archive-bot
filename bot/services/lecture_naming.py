import os
import re

from .import_engine.import_parser import DIGITS, describe, clean_text, normalize_digits

ARABIC_INDIC_DIGITS = DIGITS
KIND_LABELS_AR = {'lecture': 'المحاضرة', 'lab': 'المختبر', 'summary': 'ملخص المحاضرة', 'lab_summary': 'ملخص المختبر', 'guide': 'المصدر'}
KIND_TAGS_EN = {'lecture': 'Lec', 'lab': 'Lab', 'summary': 'Summary', 'lab_summary': 'LabSummary', 'guide': 'Guide'}
KIND_ICONS = {key: '' for key in KIND_LABELS_AR}


def clean_filename(filename):
    return clean_text(os.path.splitext(filename or '')[0].replace('_', ' '))


def sanitize_title(raw_title):
    return clean_text(raw_title)


def detect_content_kind(text, default='lecture'):
    return describe(text)['content_kind'] if text else default


def extract_number(text):
    return describe(text)['item_number'] or None


def extract_metadata_from_filename(filename):
    cleaned = clean_filename(filename)
    result = describe(cleaned)
    return dict(content_kind=result['content_kind'], item_number=result['item_number'] or None,
                number_end=result['number_end'] or None, part_number=result['part_number'],
                extracted_title=result['title'], raw_cleaned=cleaned)


def format_short_tag(content_kind, item_number):
    tag = KIND_TAGS_EN.get(content_kind, 'Item')
    return tag if content_kind == 'guide' else f'{tag} {item_number or "غير مرقّم"}'


def format_lecture_display_name(content_kind, item_number, title='', custom_symbol='',
                                 default_symbol='', include_title=False, include_en_tag=False):
    label = KIND_LABELS_AR.get(content_kind, 'المحاضرة')
    if content_kind != 'guide':
        label += ' ' + (str(item_number) if item_number else 'غير مرقّمة')
    if include_en_tag:
        label += ' (' + format_short_tag(content_kind, item_number) + ')'
    if include_title and title:
        label += ' — ' + sanitize_title(title)
    symbol = custom_symbol or default_symbol
    return (symbol + ' ' if symbol else '') + label


def academic_item_label(item):
    kind = item.get('content_kind', 'lecture')
    start = int(item.get('item_number') or 0)
    end = int(item.get('number_end') or start)
    label = KIND_LABELS_AR.get(kind, 'ملف')
    if start:
        label += ' ' + (f'{start}–{end} (دمج)' if end > start else str(start))
    elif kind != 'guide':
        label += ' غير مرقّم'
    title = clean_text(item.get('title') or '')
    part = int(item.get('part_number') or 0)
    if part and not re.search(r'(?:part|جزء)\s*' + str(part) + r'\b', title, re.I):
        title = f'Part {part}' + (' — ' + title if title else '')
    if item.get('attachment') == 'appendix' and not re.search('ملحق|مرفق|appendix|attachment', title, re.I):
        title = 'ملحق' + (' — ' + title if title else '')
    return label + (' — ' + title if title else '')


def format_academic_filename(subject_name, content_kind, item_number, title='', extension='pdf'):
    def safe(value):
        return re.sub(r'\s+', '_', re.sub(r'[^\w\s-]', '', str(value)).strip())
    label = safe(subject_name) + '_' + KIND_TAGS_EN.get(content_kind, 'Item')
    if content_kind != 'guide':
        label += '_' + (str(item_number).zfill(2) if item_number else 'unnumbered')
    if title:
        label += '_' + safe(title)[:30]
    return label + '.' + extension.lstrip('.')
