import asyncio
import html
import json
import logging
from string import Formatter
from urllib.parse import urlsplit

from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from config import config
from database import db
from database.connections import get_db
from database.message_registry import get_registered_messages
from database.pinning import set_message_pinned

logger = logging.getLogger(__name__)
operation_lock = asyncio.Lock()
DEFAULT_PATTERN = '{subject}\n{kind} {lecture_number}\nقسم: {department}\n{channel}'
FIELDS = {'department', 'subject', 'lecture_number', 'channel', 'kind',
          'lecture_title', 'stage', 'course', 'symbol', 'separator', 'part'}
STYLES = {'normal': '', 'bold': 'b', 'italic': 'i', 'underline': 'u',
          'spoiler': 'tg-spoiler', 'quote': 'blockquote'}
TARGETS = {'department', 'subject', 'caption'}
SETTINGS = {'symbol', 'separator', 'text_style', 'header_text', 'button_text', 'caption_template'}


async def rows(path, sql, params=()):
    async with get_db(path) as conn:
        async with conn.execute(sql, params) as cursor:
            return [dict(row) for row in await cursor.fetchall()]


async def ensure_table(path):
    async with get_db(path) as conn:
        await conn.execute('''CREATE TABLE IF NOT EXISTS identity_overrides (
            target TEXT NOT NULL, scope TEXT NOT NULL, entity_id INTEGER NOT NULL,
            settings TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY(target, scope, entity_id))''')
        await conn.commit()


async def check_scope(path, target, scope, entity_id):
    if target not in TARGETS or scope not in {'global', 'department', 'subject'}:
        raise ValueError('الهدف أو النطاق غير صالح.')
    if target == 'department' and scope == 'subject':
        raise ValueError('فهرس القسم لا يخصص على مستوى مادة.')
    if scope == 'global':
        if entity_id != 0:
            raise ValueError('معرف النطاق العام يجب أن يكون صفراً.')
        return
    table = 'subjects' if scope == 'subject' else 'departments'
    if not await rows(path, f'SELECT id FROM {table} WHERE id=?', (entity_id,)):
        raise ValueError('القسم أو المادة لم يعد موجوداً.')


async def save_override(path, target, scope, entity_id, changes):
    await check_scope(path, target, scope, entity_id)
    if not changes or not set(changes) <= SETTINGS:
        raise ValueError('حقول الهوية غير صالحة.')
    if 'caption_template' in changes:
        if target != 'caption':
            raise ValueError('القالب مخصص للكابشن فقط.')
        validate_pattern(changes['caption_template'])
    if 'text_style' in changes and changes['text_style'] not in STYLES:
        raise ValueError('نمط الخط غير صالح.')
    await ensure_table(path)
    async with get_db(path) as conn:
        await conn.execute('BEGIN IMMEDIATE')
        async with conn.execute('SELECT settings FROM identity_overrides WHERE target=? AND scope=? AND entity_id=?', (target, scope, entity_id)) as cursor:
            row = await cursor.fetchone()
        values = json.loads(row['settings']) if row else {}
        values.update(changes)
        await conn.execute('''INSERT INTO identity_overrides VALUES (?,?,?,?)
            ON CONFLICT(target,scope,entity_id) DO UPDATE SET settings=excluded.settings''',
            (target, scope, entity_id, json.dumps(values, ensure_ascii=False)))
        await conn.commit()


async def reset_override(path, target, scope, entity_id):
    await check_scope(path, target, scope, entity_id)
    await ensure_table(path)
    async with get_db(path) as conn:
        await conn.execute('DELETE FROM identity_overrides WHERE target=? AND scope=? AND entity_id=?', (target, scope, entity_id))
        await conn.commit()


async def overrides(path, target, department_id=None, subject_id=None):
    await ensure_table(path)
    records = await rows(path, '''SELECT scope,settings FROM identity_overrides
        WHERE target=? AND ((scope='global' AND entity_id=0)
        OR (scope='department' AND entity_id=?) OR (scope='subject' AND entity_id=?))''',
        (target, department_id or 0, subject_id or 0))
    order = {'global': 0, 'department': 1, 'subject': 2}
    result = {}
    for row in sorted(records, key=lambda r: order[r['scope']]):
        result.update(json.loads(row['settings']))
    return result


def effective(template, target):
    result = dict(template or {})
    result.update(result.get('_identity', {}).get(target, {}))
    return result


def validate_pattern(pattern):
    if not isinstance(pattern, str) or not pattern.strip() or len(pattern) > 2000:
        raise ValueError('أرسل قالباً نصياً غير فارغ؛ الحد الأقصى 2000 حرف قبل التعويض.')
    try:
        fields = set()
        for _, field, spec, conversion in Formatter().parse(pattern):
            if field is not None:
                if field not in FIELDS or spec or conversion:
                    raise ValueError('متغير غير مدعوم: {' + str(field) + '}')
                fields.add(field)
        return fields
    except ValueError as error:
        raise ValueError('القالب غير صالح: ' + str(error)) from error


def render_caption(subject_name, content_kind, item_number, dept_name,
                   part_number=0,
                   template=None, item_title=None, custom_symbol=None,
                   symbol_scope='both', dept_index_url=None, **unused):
    from bot.services.index_renderer import html_length, valid_url, _safe_link
    t = effective(template, 'caption')
    pattern = t.get('caption_template') or DEFAULT_PATTERN
    fields = validate_pattern(pattern)
    symbol = t.get('symbol', '')
    if custom_symbol is not None and symbol_scope in {'both', 'caption'}:
        symbol = custom_symbol
    username = getattr(config, 'index_channel_username', None)
    channel = '@' + str(username).lstrip('@') if username else str(config.index_channel_id)
    values = dict(t.get('_context', {}), department=dept_name, subject=subject_name,
                  lecture_number=(f'{item_number} (بارت {part_number})' if int(part_number or 0) > 0 else item_number), part=(f'بارت {part_number}' if int(part_number or 0) > 0 else ''), channel=channel,
                  kind={'lecture': 'المحاضرة', 'lab': 'المختبر', 'guide': 'المصدر', 'summary': 'ملخص المحاضرة', 'lab_summary': 'ملخص المختبر'}.get(content_kind, content_kind),
                  lecture_title=item_title or '', symbol=symbol, separator=t.get('separator', ''))
    safe_values = {key: html.escape(str(values.get(key, '')), quote=True) for key in FIELDS}
    dept_links = unused.get('dept_links')
    dept_url = dept_index_url or t.get('_context', {}).get('dept_index_url')
    if dept_links and isinstance(dept_links, list):
        parts = [_safe_link(u, n) if valid_url(u) else html.escape(str(n), quote=True) for n, u in dept_links if n]
        if parts: safe_values['department'] = ' • '.join(parts)
    elif valid_url(dept_url):
        safe_values['department'] = _safe_link(dept_url, dept_name)
    text = html.escape(pattern, quote=True).format_map(safe_values)
    lines = text.splitlines()
    if symbol and 'symbol' not in fields:
        lines[0] = html.escape(str(symbol), quote=True) + ' ' + lines[0]
    if t.get('separator') and 'separator' not in fields:
        lines.insert(1, html.escape(str(t['separator']), quote=True))
    text = '\n'.join(lines)
    tag = STYLES.get(t.get('text_style', 'normal'), '')
    if tag:
        text = f'<{tag}>{text}</{tag}>'
    # Also respect the existing send_file helper's source-length guard.
    if not text.strip() or html_length(text) > 1024 or len(text) > 1024:
        raise ValueError('الكابشن الناتج طويل؛ اختصر القالب أو الرمز أو الفاصل (حد الإرسال 1024).')
    return text


async def template_for(target, scope, entity_id):
    from database.templates import get_resolved_template
    await check_scope(config.database_path, target, scope, entity_id)
    return await get_resolved_template(config.database_path,
        department_id=entity_id if scope == 'department' else None,
        subject_id=entity_id if scope == 'subject' else None)


async def preview(target, scope, entity_id, pattern=None):
    template = await template_for(target, scope, entity_id)
    if pattern is not None:
        template['_identity']['caption']['caption_template'] = pattern
    subject_name, dept_name = 'مادة تجريبية', 'قسم تجريبي'
    if scope == 'subject':
        subject = await db.get_subject_by_id(config.database_path, entity_id)
        subject_name = subject['name']
        dept_name = subject.get('department_name', dept_name)
    elif scope == 'department':
        dept_name = (await db.get_department_by_id(config.database_path, entity_id))['name']
    return render_caption(subject_name, 'lecture', 3, dept_name, template=template,
                          item_title='عنوان توضيحي')


async def retry(factory):
    for attempt in range(3):
        try:
            return await factory()
        except TelegramRetryAfter as error:
            if attempt == 2 or error.retry_after > 45:
                raise
            await asyncio.sleep(error.retry_after + 0.2)


def owned_message(item):
    if not item.get('message_id') or item.get('content_type') not in {'document', 'photo', 'video', 'audio', 'voice', 'animation'}:
        return False
    url = urlsplit(item.get('post_url') or '')
    if url.hostname not in {'t.me', 'telegram.me'}:
        return False
    pieces = url.path.strip('/').split('/')
    message_id = str(item['message_id'])
    username = str(getattr(config, 'main_channel_username', '') or '').lstrip('@').lower()
    channel = str(config.main_channel_id)
    return (len(pieces) == 2 and pieces[1] == message_id and pieces[0].lower() in {username, channel.lstrip('@').lower()}) or (
        len(pieces) == 3 and pieces[0] == 'c' and pieces[2] == message_id and channel == '-100' + pieces[1])


async def sync(bot, target='all', scope='global', entity_id=0, pin=None, progress=None):
    from database.templates import get_resolved_template
    from bot.services import index_manager, main_index_manager
    if operation_lock.locked():
        raise ValueError('توجد عملية مزامنة أو تثبيت جارية؛ انتظر اكتمالها.')
    if target not in {'all', 'main'}:
        await check_scope(config.database_path, target, scope, entity_id)
    if pin is not None and target not in {'department', 'subject'}:
        raise ValueError('التثبيت مخصص لفهارس الأقسام والمواد.')
    report = {'ok': 0, 'failed': 0, 'skipped': 0, 'errors': []}
    async with operation_lock:
        subjects = await rows(config.database_path, 'SELECT * FROM subjects ORDER BY id')
        departments = await db.get_departments(config.database_path)
        if scope == 'department':
            subjects = [s for s in subjects if s['department_id'] == entity_id]
            departments = [d for d in departments if d['id'] == entity_id]
        elif scope == 'subject':
            subjects = [s for s in subjects if s['id'] == entity_id]
            departments = [d for d in departments if any(s['department_id'] == d['id'] for s in subjects)]

        async def run(label, factory):
            try:
                result = await retry(factory)
                if result is None or result is False:
                    raise ValueError('لم يُرجع تيليجرام أو مدير الفهرس تأكيد نجاح.')
                report['ok'] += 1
            except TelegramBadRequest as error:
                if 'message is not modified' in str(error).lower():
                    report['ok'] += 1
                else:
                    failed(label, error)
            except Exception as error:
                failed(label, error)
            if progress and (report['ok'] + report['failed']) % 10 == 0:
                await progress(report)

        def failed(label, error):
            report['failed'] += 1
            logger.warning('Identity operation %s: %s', label, error)
            if len(report['errors']) < 3:
                report['errors'].append(f'{label}: {error}')

        async def pin_one(kind, ident, message_id, channel):
            if pin:
                await bot.pin_chat_message(chat_id=channel, message_id=message_id, disable_notification=True)
            else:
                await bot.unpin_chat_message(chat_id=channel, message_id=message_id)
            saved = await set_message_pinned(config.database_path, kind, ident, channel, message_id, is_pinned=int(pin))
            if not saved:
                raise RuntimeError('نجح التثبيت في القناة وتعذر حفظ حالته في القاعدة.')
            return True

        if target in {'subject', 'all'}:
            for subject in subjects:
                ident = subject['id']
                if pin is None:
                    await run(f'مادة {ident}', lambda i=ident: index_manager.update_subject_index(bot, i))
                elif subject.get('index_message_id'):
                    await run(
                        f'مادة {ident}',
                        lambda s=subject: pin_one(
                            'subject',
                            s['id'],
                            int(s['index_message_id']),
                            index_manager.get_index_channel(),
                        ),
                    )
                else:
                    report['skipped'] += 1
        if target in {'department', 'all'}:
            for dept in departments:
                ident = dept['id']
                record = await db.get_index_message(config.database_path, f'dept_{ident}')
                if pin is None:
                    await run(f'قسم {ident}', lambda i=ident: index_manager.update_department_combined_index(bot, i))
                elif record and record.get('message_id') and str(record.get('channel_id')) == str(index_manager.get_main_channel()):
                    await run(
                        f'قسم {ident}',
                        lambda i=ident, m=int(record['message_id']): pin_one(
                            'department',
                            i,
                            m,
                            index_manager.get_main_channel(),
                        ),
                    )
                else:
                    report['skipped'] += 1
        if target in {'all', 'main'} and pin is None:
            await run('الفهرست العام', lambda: main_index_manager.sync_main_index(bot, force_create=True))
        if target in {'caption', 'all'} and pin is None:
            for subject in subjects:
                items = await db.get_lectures_for_subject(config.database_path, subject['id'])
                template = await get_resolved_template(config.database_path, subject_id=subject['id'])
                dept = next((d for d in departments if d['id'] == subject['department_id']), {})
                for item in items:
                    async def edit(s=subject, i=item, t=template, d=dept):
                        caption = render_caption(
                            s['name'],
                            i['content_kind'],
                            i['item_number'],
                            d.get('name', ''),
                            template=t,
                            item_title=i.get('title'),
                            custom_symbol=i.get('custom_symbol'),
                            symbol_scope=i.get('symbol_scope', 'both'),
                        )
                        allowed_channels = {
                            str(config.main_channel_id),
                            str(config.index_channel_id),
                        }
                        for username in (
                            getattr(config, 'main_channel_username', None),
                            getattr(config, 'index_channel_username', None),
                        ):
                            if username:
                                allowed_channels.add(
                                    '@' + str(username).lstrip('@')
                                )
                        locations = {
                            (
                                str(record.get('channel_id') or ''),
                                int(record.get('message_id') or 0),
                            )
                            for record in await get_registered_messages(
                                config.database_path,
                                'lecture',
                                int(i['id']),
                            )
                            if str(record.get('channel_id') or '') in allowed_channels
                            and int(record.get('message_id') or 0) > 0
                        }
                        fallback_channel = str(i.get('channel_id') or '')
                        if (
                            fallback_channel in allowed_channels
                            and int(i.get('message_id') or 0) > 0
                        ):
                            locations.add(
                                (fallback_channel, int(i['message_id']))
                            )
                        elif not locations and owned_message(i):
                            locations.add(
                                (
                                    str(config.main_channel_id),
                                    int(i['message_id']),
                                )
                            )
                        if not locations:
                            return False
                        edited = 0
                        for channel_id, message_id in locations:
                            chat_id = (
                                int(channel_id)
                                if channel_id.lstrip('-').isdigit()
                                else channel_id
                            )
                            try:
                                await bot.edit_message_caption(
                                    chat_id=chat_id,
                                    message_id=message_id,
                                    caption=caption,
                                    parse_mode='HTML',
                                )
                                edited += 1
                            except TelegramBadRequest as error:
                                if 'message is not modified' in str(error).lower():
                                    edited += 1
                                else:
                                    logger.warning(
                                        'Could not update caption %s/%s: %s',
                                        channel_id,
                                        message_id,
                                        error,
                                    )
                        return edited > 0
                    await run(f"كابشن {item['id']}", edit)
    return report


def report_text(report):
    result = f"اكتملت العملية: نجح {report['ok']}، تعذّر {report['failed']}، تم تجاوز {report['skipped']}."
    if report['errors']:
        result += '\n' + '\n'.join(html.escape(e[:250]) for e in report['errors'])
    return result
