import asyncio
from collections import defaultdict

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import config
from database import db
from database.templates import get_resolved_template
from database.pinning import get_pinned_message, set_message_pinned
from bot.utils.telegram import build_post_url
from . import index_renderer
from .identity_hub import retry

_entity_locks = defaultdict(asyncio.Lock)


def _parse_channel_id(value):
    value = str(value or '').strip()
    return int(value) if value.lstrip('-').isdigit() else value


def get_main_channel():
    return _parse_channel_id(config.main_channel_id)


def get_index_channel():
    return _parse_channel_id(config.index_channel_id)


def _url(message_id, channel=None, username=None):
    channel = get_index_channel() if channel is None else channel
    if username is None:
        username = (
            config.main_channel_username
            if str(channel) == str(get_main_channel())
            else config.index_channel_username
        )
    return build_post_url(channel, username, message_id)


async def _upsert(bot, message_id, text, markup, save, force=False, channel=None):
    channel = get_index_channel() if channel is None else channel
    if not channel:
        raise ValueError('INDEX_CHANNEL_ID غير مضبوط.')
    if message_id and not force:
        try:
            await retry(lambda: bot.edit_message_text(chat_id=channel, message_id=message_id,
                text=text, reply_markup=markup, parse_mode='HTML', disable_web_page_preview=True))
            return message_id, False
        except TelegramBadRequest as error:
            detail = str(error).lower()
            if 'message is not modified' in detail:
                return message_id, False
            if 'message to edit not found' not in detail and 'message_id_invalid' not in detail:
                raise
    message = await retry(lambda: bot.send_message(chat_id=channel, text=text, reply_markup=markup,
        parse_mode='HTML', disable_web_page_preview=True, disable_notification=True))
    await save(message.message_id)
    return message.message_id, True


async def _restore_pin(bot, kind, ident, message_id, pinned, channel=None):
    channel = get_index_channel() if channel is None else channel
    if not await set_message_pinned(config.database_path, kind, ident, channel, message_id, is_pinned=0):
        raise RuntimeError('تعذر تسجيل حالة الفهرس الجديد.')
    if pinned and pinned.get('is_pinned'):
        await retry(lambda: bot.pin_chat_message(chat_id=channel, message_id=message_id, disable_notification=True))
        if not await set_message_pinned(config.database_path, kind, ident, channel, message_id, is_pinned=1):
            raise RuntimeError('تعذر تسجيل حالة تثبيت الفهرس.')


async def update_subject_index(bot, subject_id, force_recreate=False):
    async with _entity_locks[f'subject_{subject_id}']:
        subject = await db.get_subject_by_id(config.database_path, subject_id)
        if not subject:
            return None
        items = await db.get_lectures_for_subject(config.database_path, subject_id)
        template = await get_resolved_template(config.database_path, subject_id=subject_id)
        department_url = await get_department_index_url(bot, int(subject['department_id']))
        pages = index_renderer.render_subject_index_pages(
            subject,
            items,
            template,
            department_url=department_url,
        )
        pinned = await get_pinned_message(config.database_path, 'subject', subject_id, get_index_channel())
        page_ids = []
        for number, (text, markup) in enumerate(pages, 1):
            tag = f'subject_{subject_id}_page_{number}'
            if number == 1:
                previous = subject.get('index_message_id')
            else:
                record = await db.get_index_message(config.database_path, tag)
                previous = record['message_id'] if record and str(record['channel_id']) == str(get_index_channel()) else None
            async def save(message_id, n=number, key=tag):
                if n == 1:
                    await db.update_subject_index_message_id(config.database_path, subject_id, message_id)
                await db.save_index_message(config.database_path, key, str(get_index_channel()), message_id)
            message_id, created = await _upsert(bot, previous, text, markup, save, force_recreate)
            page_ids.append(message_id)
            if created and number == 1:
                await _restore_pin(bot, 'subject', subject_id, message_id, pinned)
            if force_recreate and previous and previous != message_id:
                try:
                    await bot.delete_message(chat_id=get_index_channel(), message_id=previous)
                except TelegramBadRequest:
                    pass
        # Navigation is attached after every destination message ID is persisted.
        if len(pages) > 1:
            for index, (_, markup) in enumerate(pages):
                controls = list(markup.inline_keyboard) if markup else []
                nav = []
                if index:
                    nav.append(InlineKeyboardButton(text='السابق', url=_url(page_ids[index - 1])))
                if index + 1 < len(pages):
                    nav.append(InlineKeyboardButton(text='التالي', url=_url(page_ids[index + 1])))
                controls.append(nav)
                try:
                    await retry(lambda i=index, k=controls: bot.edit_message_reply_markup(
                        chat_id=get_index_channel(), message_id=page_ids[i],
                        reply_markup=InlineKeyboardMarkup(inline_keyboard=k)))
                except TelegramBadRequest as error:
                    if 'message is not modified' not in str(error).lower():
                        raise
        async with db.get_db(config.database_path) as conn:
            async with conn.execute('SELECT * FROM index_messages WHERE index_tag LIKE ?', (f'subject_{subject_id}_page_%',)) as cursor:
                old_pages = [dict(row) for row in await cursor.fetchall()]
        for record in old_pages:
            page = int(record['index_tag'].rsplit('_', 1)[-1])
            if page > len(pages) and str(record['channel_id']) == str(get_index_channel()):
                try:
                    await retry(lambda r=record: bot.edit_message_text(chat_id=get_index_channel(),
                        message_id=r['message_id'], text='انتقل إلى الفهرس المحدث:',
                        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='فتح', url=_url(page_ids[0]))]])))
                except TelegramBadRequest as error:
                    if not any(s in str(error).lower() for s in ('message is not modified', 'message to edit not found')):
                        raise
        # The department page must immediately pick up the newly-created
        # subject index link (important on the first publication).
        await update_department_combined_index(bot, int(subject['department_id']))
        return _url(page_ids[0])


async def update_department_combined_index(bot, department_id, force_recreate=False):
    async with _entity_locks[f'dept_{department_id}']:
        dept = await db.get_department_by_id(config.database_path, department_id)
        if not dept:
            return None
        subjects = await db.get_all_subjects_for_department(config.database_path, department_id)
        stages = {}
        for subject in subjects:
            stages.setdefault(subject['academic_year'], {}).setdefault(subject['course'], []).append(subject)
        template = await get_resolved_template(config.database_path, department_id=department_id)
        from .main_index_manager import get_main_index_url, sync_main_index
        main_index_url = await get_main_index_url()
        if not main_index_url:
            main_index_url = await sync_main_index(bot, force_create=True)
        department_channel = get_main_channel()
        text = index_renderer.render_department_combined_index_text(
            dept['name'], stages, get_index_channel(), config.index_channel_username,
            template, main_index_url=main_index_url,
        )
        tag = f'dept_{department_id}'
        record = await db.get_index_message(config.database_path, tag)
        previous = record['message_id'] if record and str(record['channel_id']) == str(department_channel) else None
        pinned = await get_pinned_message(config.database_path, 'department', department_id, department_channel)
        async def save(message_id):
            await db.save_index_message(config.database_path, tag, str(department_channel), message_id)
        message_id, created = await _upsert(
            bot, previous, text, None, save, force_recreate, channel=department_channel,
        )
        if created:
            await _restore_pin(
                bot, 'department', department_id, message_id, pinned,
                channel=department_channel,
            )
        if force_recreate and previous and previous != message_id:
            try:
                await bot.delete_message(chat_id=department_channel, message_id=previous)
            except TelegramBadRequest:
                pass
        department_url = _url(
            message_id,
            channel=department_channel,
            username=config.main_channel_username,
        )
        await sync_main_index(bot, force_create=True)
        return department_url


async def get_department_index_url(bot, department_id):
    record = await db.get_index_message(config.database_path, f'dept_{department_id}')
    if record and str(record['channel_id']) == str(get_main_channel()):
        return _url(
            record['message_id'],
            channel=get_main_channel(),
            username=config.main_channel_username,
        )
    return await update_department_combined_index(bot, department_id)


async def verify_main_index_exists(bot):
    from .main_index_manager import get_main_index_message_id
    return await get_main_index_message_id()


async def update_main_index(bot, force_recreate=False):
    from .main_index_manager import sync_main_index
    return await sync_main_index(bot, force_recreate=force_recreate)


async def sync_template_cascade(bot, target_type, target_id=0):
    from .identity_hub import sync
    if target_type.startswith('caption_'):
        scope = target_type.removeprefix('caption_')
        report = await sync(bot, 'caption', scope, target_id)
    elif target_type == 'subject':
        report = await sync(bot, 'subject', 'subject', target_id)
    elif target_type == 'department':
        first = await sync(bot, 'subject', 'department', target_id)
        report = await sync(bot, 'department', 'department', target_id)
        report['ok'] += first['ok']
    else:
        report = await sync(bot)
    return report['ok']


async def update_subject_index_message(bot, subject_id):
    return await update_subject_index(bot, subject_id)


async def update_department_stage_index(bot, department_id, academic_year=1):
    return await update_department_combined_index(bot, department_id)


async def get_stage_index_url(bot, department_id, academic_year=1):
    return await get_department_index_url(bot, department_id)


async def update_main_index_message(bot):
    return await update_main_index(bot)
