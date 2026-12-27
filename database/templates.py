import asyncio
import logging
import re
from typing import Any, Dict, List, Optional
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
DEFAULT_TEMPLATE: dict[str, str] = {
    'separator': '─────────────────────────',
    'button_text': 'فتح',
    'open_link_text': 'فتح',
    'link_style': 'hyperlink',
    'symbol': '',
    'bullet_point': '',
    'symbol_position': 'item',
    'header_text': '',
    'text_style': 'normal',
    'font_style': 'normal',
    'caption_template': ''
}

__all__ = [
    'DEFAULT_TEMPLATE', 'ensure_templates_table', 'ensure_templates_tables',
    'get_template_record', 'get_resolved_template', 'upsert_template',
    'reset_template_to_default', 'copy_template', 'get_all_custom_templates',
    'get_affected_subject_messages', 'set_subject_template', 'get_subject_template',
    'set_department_template', 'get_department_template', 'set_default_template',
    'get_default_template'
]

def _clean_btn_text(val: Optional[str]) -> str:
    if not val:
        return 'فتح'
    cleaned = re.sub('[↗️🔗📥📁]', '', str(val)).strip()
    if not cleaned or cleaned in ('تحميل', 'تحميل ↗️', 'فتح ↗️', 'دخول', 'دخول ↗️'):
        return 'فتح'
    return cleaned

def _clean_symbol(val: Optional[str]) -> str:
    if not val:
        return ''
    cleaned = str(val).strip()
    if cleaned.lower() in ('none', 'بدون', 'لا يوجد', 'بدون رمز', 'حذف', '-'):
        return ''
    if cleaned in ('■', '▫️', '🔹', '🔸', '•', '★', '◼️', '▪️'):
        return ''
    return cleaned

async def ensure_templates_table(db_path: str, *, force: bool = False) -> None:
    cache_key = schema_cache_key(db_path)
    if not force and cache_key is not None and cache_key in _ready:
        return

    async with _schema_lock:
        cache_key = schema_cache_key(db_path)
        if not force and cache_key is not None and cache_key in _ready:
            return

        async with get_db(db_path) as conn:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS format_templates (
                    target_type TEXT NOT NULL DEFAULT 'global',
                    target_id INTEGER NOT NULL DEFAULT 0,
                    separator TEXT NOT NULL DEFAULT '─────────────────────────',
                    button_text TEXT NOT NULL DEFAULT 'فتح',
                    link_style TEXT NOT NULL DEFAULT 'hyperlink',
                    symbol TEXT NOT NULL DEFAULT '',
                    symbol_position TEXT NOT NULL DEFAULT 'item',
                    header_text TEXT NOT NULL DEFAULT '',
                    text_style TEXT NOT NULL DEFAULT 'normal',
                    caption_template TEXT NOT NULL DEFAULT '',
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (target_type, target_id)
                );
            """)
            async with conn.execute('PRAGMA table_info(format_templates);') as cur:
                rows = await cur.fetchall()
                cols = [r[1] if isinstance(r, tuple) else r['name'] for r in rows]
            if 'text_style' not in cols:
                try:
                    await conn.execute("ALTER TABLE format_templates ADD COLUMN text_style TEXT NOT NULL DEFAULT 'normal';")
                except Exception:
                    pass
            if 'caption_template' not in cols:
                try:
                    await conn.execute("ALTER TABLE format_templates ADD COLUMN caption_template TEXT NOT NULL DEFAULT '';")
                except Exception:
                    pass
            await conn.execute("""
                INSERT OR IGNORE INTO format_templates (
                    target_type, target_id, separator, button_text,
                    link_style, symbol, symbol_position, header_text, text_style, caption_template
                ) VALUES ('global', 0, '─────────────────────────', 'فتح', 'hyperlink', '', 'item', '', 'normal', '');
            """)
            await conn.commit()

        final_key = schema_cache_key(db_path)
        if final_key is not None:
            _ready.add(final_key)

ensure_templates_tables = ensure_templates_table

async def get_template_record(db_path: str, target_type: str, target_id: int = 0) -> dict[str, Any] | None:
    await ensure_templates_table(db_path)
    async with get_db(db_path) as conn:
        async with conn.execute("""
            SELECT target_type, target_id, separator, button_text,
                   link_style, symbol, symbol_position, header_text, text_style,
                   caption_template, updated_at
            FROM format_templates
            WHERE target_type = ? AND target_id = ?;
        """, (target_type, target_id)) as cur:
            row = await cur.fetchone()
            if not row:
                return None
            d = dict(row)
            d['button_text'] = _clean_btn_text(d.get('button_text'))
            d['open_link_text'] = d['button_text']
            d['symbol'] = _clean_symbol(d.get('symbol'))
            d['bullet_point'] = d['symbol']
            d['font_style'] = d.get('text_style', 'normal')
            return d

async def _legacy_resolved_template(db_path: str, subject_id: int | None = None, department_id: int | None = None, target_type: str | None = None, target_id: int | None = None) -> dict[str, str]:
    await ensure_templates_table(db_path)
    resolved = dict(DEFAULT_TEMPLATE)
    is_caption = bool(target_type and target_type.startswith('caption_'))
    is_main = bool(target_type and 'main_index' in target_type)
    if is_caption:
        g_type = 'caption_global'
        d_type = 'caption_department'
        s_type = 'caption_subject'
    elif is_main:
        g_type = 'main_index_global'
        d_type = 'main_index_department'
        s_type = 'main_index_subject'
    else:
        g_type = 'global'
        d_type = 'department'
        s_type = 'subject'

    async with get_db(db_path) as conn:
        async with conn.execute("SELECT * FROM format_templates WHERE target_type = 'global' AND target_id = 0;") as cur:
            base_global_row = await cur.fetchone()
            if base_global_row:
                for key in DEFAULT_TEMPLATE:
                    if key in base_global_row.keys() and base_global_row[key]:
                        resolved[key] = str(base_global_row[key])
        if g_type != 'global':
            async with conn.execute('SELECT * FROM format_templates WHERE target_type = ? AND target_id = 0;', (g_type,)) as cur:
                special_global_row = await cur.fetchone()
                if special_global_row:
                    for key in DEFAULT_TEMPLATE:
                        if key in special_global_row.keys() and special_global_row[key]:
                            resolved[key] = str(special_global_row[key])

        effective_subj_id = subject_id or (target_id if target_type in (s_type, 'subject') else None)
        effective_dept_id = department_id or (target_id if target_type in (d_type, 'department') else None)

        if effective_subj_id and (not effective_dept_id):
            async with conn.execute('SELECT department_id FROM subjects WHERE id = ?;', (effective_subj_id,)) as cur:
                subj_row = await cur.fetchone()
                if subj_row:
                    effective_dept_id = subj_row['department_id']

        if effective_dept_id:
            async with conn.execute('SELECT * FROM format_templates WHERE target_type = ? AND target_id = ?;', (d_type, effective_dept_id)) as cur:
                dept_row = await cur.fetchone()
                if dept_row:
                    for key in DEFAULT_TEMPLATE:
                        if key in dept_row.keys() and dept_row[key]:
                            resolved[key] = str(dept_row[key])

        if effective_subj_id:
            async with conn.execute('SELECT * FROM format_templates WHERE target_type = ? AND target_id = ?;', (s_type, effective_subj_id)) as cur:
                subj_row = await cur.fetchone()
                if subj_row:
                    for key in DEFAULT_TEMPLATE:
                        if key in subj_row.keys() and subj_row[key]:
                            resolved[key] = str(subj_row[key])

    resolved['open_link_text'] = _clean_btn_text(resolved.get('button_text'))
    resolved['button_text'] = resolved['open_link_text']
    resolved['bullet_point'] = _clean_symbol(resolved.get('symbol'))
    resolved['symbol'] = resolved['bullet_point']
    resolved['font_style'] = resolved.get('text_style', 'normal')
    if resolved.get('header_text') == 'Lec Index':
        resolved['header_text'] = ''
    return resolved

async def get_resolved_template(db_path: str, subject_id: int | None = None, department_id: int | None = None, target_type: str | None = None, target_id: int | None = None) -> dict[str, Any]:
    from bot.services.identity_hub import overrides, rows
    if target_type in {'main_index', 'main_index_global'}:
        from bot.services.main_index_manager import get_main_index_template
        return await get_main_index_template(db_path)

    if target_type in {'subject', 'caption_subject'} and target_id:
        subject_id = target_id
    if target_type in {'department', 'caption_department'} and target_id:
        department_id = target_id

    context = {}
    if subject_id:
        found = await rows(db_path, 'SELECT * FROM subjects WHERE id=?', (subject_id,))
        if found:
            department_id = found[0]['department_id']
            context = {'stage': found[0]['academic_year'], 'course': found[0]['course']}

    base = await _legacy_resolved_template(db_path, subject_id, department_id)
    caption = await _legacy_resolved_template(db_path, subject_id, department_id, 'caption_subject' if subject_id else 'caption_global')

    columns = {r['name'] for r in await rows(db_path, 'PRAGMA table_info(caption_templates)')}
    if {'target_type', 'target_id', 'template_text', 'is_enabled'} <= columns:
        for kind, ident in [('global', 0), ('department', department_id), ('subject', subject_id)]:
            if ident is None:
                continue
            old = await rows(db_path, 'SELECT * FROM caption_templates WHERE target_type=? AND target_id=?', (kind, ident))
            if old and old[0]['is_enabled'] and old[0]['template_text']:
                caption['caption_template'] = old[0]['template_text']
                if old[0].get('extra_footer'):
                    caption['caption_template'] += '\n' + old[0]['extra_footer']

    department_base = await _legacy_resolved_template(db_path, department_id=department_id)
    base['_identity'] = {}
    for kind, defaults in [('department', department_base), ('subject', dict(base)), ('caption', caption)]:
        defaults.pop('_identity', None)
        defaults.update(await overrides(db_path, kind, department_id, subject_id if kind != 'department' else None))
        base['_identity'][kind] = defaults

    if department_id:
        from config import config
        from bot.utils.telegram import build_post_url
        index = await rows(db_path, 'SELECT * FROM index_messages WHERE index_tag=?', (f'dept_{department_id}',))
        if index:
            stored_channel = index[0]['channel_id']
            stored_username = (
                config.main_channel_username
                if str(stored_channel) == str(config.main_channel_id)
                else config.index_channel_username
            )
            context['dept_index_url'] = build_post_url(
                stored_channel,
                stored_username,
                index[0]['message_id'],
            )
    base['_context'] = context

    # دمج التخصيص في الجذر مباشرة حتى تعتمده دوال الرندرة وفهارس الأقسام والمواد
    if target_type in {'department', 'caption_department'}:
        base.update(base['_identity']['department'])
    elif target_type in {'subject', 'caption_subject'}:
        base.update(base['_identity']['subject'])
    elif target_type and target_type.startswith('caption_'):
        base.update(base['_identity']['caption'])
    elif subject_id:
        base.update(base['_identity']['subject'])
    elif department_id:
        base.update(base['_identity']['department'])

    return base

async def upsert_template(db_path: str, target_type: str, target_id: int = 0, separator: str | None = None, button_text: str | None = None, link_style: str | None = None, symbol: str | None = None, symbol_position: str | None = None, header_text: str | None = None, text_style: str | None = None, caption_template: str | None = None, open_link_text: str | None = None, bullet_point: str | None = None, font_style: str | None = None) -> bool:
    await ensure_templates_table(db_path)
    existing = await get_template_record(db_path, target_type, target_id)
    base_data = existing if existing else dict(DEFAULT_TEMPLATE)
    effective_btn = open_link_text if open_link_text is not None else button_text
    effective_symbol = bullet_point if bullet_point is not None else symbol
    effective_font = font_style if font_style is not None else text_style
    final_separator = separator.strip() if separator is not None else base_data.get('separator') or DEFAULT_TEMPLATE['separator']
    final_btn = _clean_btn_text(effective_btn if effective_btn is not None else base_data.get('button_text'))
    final_style = link_style.strip() if link_style is not None else base_data.get('link_style') or DEFAULT_TEMPLATE['link_style']
    final_symbol = _clean_symbol(effective_symbol if effective_symbol is not None else base_data.get('symbol'))
    final_pos = symbol_position.strip() if symbol_position is not None else base_data.get('symbol_position') or DEFAULT_TEMPLATE['symbol_position']
    final_hdr = header_text.strip() if header_text is not None else base_data.get('header_text') or ''
    final_txt_style = effective_font.strip() if effective_font is not None else base_data.get('text_style') or DEFAULT_TEMPLATE['text_style']
    final_caption = caption_template.strip() if caption_template is not None else base_data.get('caption_template') or ''

    async with get_db(db_path) as conn:
        await conn.execute("""
            INSERT INTO format_templates (
                target_type, target_id, separator, button_text,
                link_style, symbol, symbol_position, header_text, text_style,
                caption_template, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(target_type, target_id) DO UPDATE SET
                separator = excluded.separator,
                button_text = excluded.button_text,
                link_style = excluded.link_style,
                symbol = excluded.symbol,
                symbol_position = excluded.symbol_position,
                header_text = excluded.header_text,
                text_style = excluded.text_style,
                caption_template = excluded.caption_template,
                updated_at = CURRENT_TIMESTAMP;
        """, (target_type, target_id, final_separator, final_btn, final_style, final_symbol, final_pos, final_hdr, final_txt_style, final_caption))
        await conn.commit()
        return True

async def reset_template_to_default(db_path: str, target_type: str, target_id: int) -> bool:
    await ensure_templates_table(db_path)
    async with get_db(db_path) as conn:
        if target_type in ('global', 'caption_global', 'main_index_global'):
            await conn.execute("""
                UPDATE format_templates SET
                    separator = '─────────────────────────',
                    button_text = 'فتح',
                    link_style = 'hyperlink',
                    symbol = '',
                    symbol_position = 'item',
                    header_text = '',
                    text_style = 'normal',
                    caption_template = '',
                    updated_at = CURRENT_TIMESTAMP
                WHERE target_type = ? AND target_id = 0;
            """, (target_type,))
        else:
            await conn.execute('DELETE FROM format_templates WHERE target_type = ? AND target_id = ?;', (target_type, target_id))
        await conn.commit()
        return True

async def copy_template(db_path: str, from_type: str, from_id: int, to_type: str, to_id: int) -> bool:
    await ensure_templates_table(db_path)
    src = await get_template_record(db_path, from_type, from_id)
    if not src:
        src = await get_resolved_template(db_path, target_type=from_type, target_id=from_id)
    return await upsert_template(db_path=db_path, target_type=to_type, target_id=to_id, separator=src.get('separator'), button_text=src.get('button_text'), link_style=src.get('link_style'), symbol=src.get('symbol'), symbol_position=src.get('symbol_position'), header_text=src.get('header_text'), text_style=src.get('text_style'), caption_template=src.get('caption_template'))

async def get_all_custom_templates(db_path: str) -> list[dict[str, Any]]:
    await ensure_templates_table(db_path)
    async with get_db(db_path) as conn:
        async with conn.execute("""
            SELECT ft.*, 
                   CASE 
                       WHEN ft.target_type IN ('department', 'caption_department') THEN d.name 
                       WHEN ft.target_type IN ('subject', 'caption_subject') THEN s.name 
                       WHEN ft.target_type IN ('main_index', 'main_index_global') THEN 'الفهرست الرئيسي'
                       ELSE 'النظام العام' 
                   END AS target_name
            FROM format_templates ft
            LEFT JOIN departments d ON ft.target_type IN ('department', 'caption_department') AND ft.target_id = d.id
            LEFT JOIN subjects s ON ft.target_type IN ('subject', 'caption_subject') AND ft.target_id = s.id
            ORDER BY ft.target_type ASC, ft.target_id ASC;
        """) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

async def get_affected_subject_messages(db_path: str, target_type: str, target_id: int) -> list[int]:
    await ensure_templates_table(db_path)
    async with get_db(db_path) as conn:
        if target_type in ('subject', 'caption_subject'):
            async with conn.execute('SELECT DISTINCT index_message_id FROM subjects WHERE id = ? AND index_message_id IS NOT NULL;', (target_id,)) as cur:
                rows = await cur.fetchall()
                return [int(r['index_message_id']) for r in rows if r['index_message_id']]
        elif target_type in ('department', 'caption_department'):
            async with conn.execute('SELECT DISTINCT index_message_id FROM subjects WHERE department_id = ? AND index_message_id IS NOT NULL;', (target_id,)) as cur:
                rows = await cur.fetchall()
                return [int(r['index_message_id']) for r in rows if r['index_message_id']]
        else:
            async with conn.execute('SELECT DISTINCT index_message_id FROM subjects WHERE index_message_id IS NOT NULL;') as cur:
                rows = await cur.fetchall()
                return [int(r['index_message_id']) for r in rows if r['index_message_id']]

async def set_subject_template(db_path: str, subject_id: int, template_text: str) -> bool:
    await ensure_templates_table(db_path)
    clean_txt = template_text.strip() if template_text else ''
    if not clean_txt:
        return await reset_template_to_default(db_path, target_type='caption_subject', target_id=subject_id)
    return await upsert_template(db_path=db_path, target_type='caption_subject', target_id=subject_id, header_text=clean_txt, caption_template=clean_txt)

async def get_subject_template(db_path: str, subject_id: int) -> str | None:
    await ensure_templates_table(db_path)
    rec = await get_template_record(db_path, 'caption_subject', subject_id)
    if rec:
        return rec.get('caption_template') or rec.get('header_text') or None
    return None

async def set_department_template(db_path: str, department_id: int, template_text: str) -> bool:
    await ensure_templates_table(db_path)
    clean_txt = template_text.strip() if template_text else ''
    if not clean_txt:
        return await reset_template_to_default(db_path, target_type='caption_department', target_id=department_id)
    return await upsert_template(db_path=db_path, target_type='caption_department', target_id=department_id, header_text=clean_txt, caption_template=clean_txt)

async def get_department_template(db_path: str, department_id: int) -> str | None:
    await ensure_templates_table(db_path)
    rec = await get_template_record(db_path, 'caption_department', department_id)
    if rec:
        return rec.get('caption_template') or rec.get('header_text') or None
    return None

async def set_default_template(db_path: str, template_text: str) -> bool:
    await ensure_templates_table(db_path)
    clean_txt = template_text.strip() if template_text else ''
    return await upsert_template(db_path=db_path, target_type='caption_global', target_id=0, header_text=clean_txt, caption_template=clean_txt)

async def get_default_template(db_path: str) -> str:
    await ensure_templates_table(db_path)
    rec = await get_template_record(db_path, 'caption_global', 0)
    if rec:
        return rec.get('caption_template') or rec.get('header_text') or ''
    return ''
