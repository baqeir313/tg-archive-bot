import asyncio
import html
import json
import uuid
from collections import defaultdict

from aiogram import BaseMiddleware, F, Router
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from config import config, is_admin
from database import db
from database.lectures import ensure_academic_schema
from bot.keyboards.navigation import AdminNav
from bot.services.import_engine.import_parser import clean_subject_header, parse_archive_text, parse_message
from bot.services.legacy_importer import execute_parsed
from .content_manager import keyboard, show

router = Router(name='universal_academic_importer')
_locks = defaultdict(asyncio.Lock)


class ImportStates(StatesGroup):
    selecting_department = State()
    selecting_year = State()
    selecting_course = State()
    selecting_subject = State()
    entering_subject = State()
    waiting_for_archive_data = State()


class ImportGuard(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if not event.from_user or not is_admin(event.from_user.id):
            if isinstance(event, CallbackQuery):
                await event.answer('هذه الأداة للمشرفين فقط.', show_alert=True)
            return
        # Queue forwarded messages; never discard one while the previous one is saving.
        async with _locks[event.from_user.id]:
            try:
                return await handler(event, data)
            except (ValueError, UnicodeError) as error:
                message = event.message if isinstance(event, CallbackQuery) else event
                await message.answer(html.escape(str(error)), parse_mode='HTML')


router.message.middleware(ImportGuard())
router.callback_query.middleware(ImportGuard())


def session_keyboard():
    return keyboard([[('إنهاء الجلسة', 'uimp:finish'), ('تصدير العناصر للمراجعة', 'uimp:review')],
                     [('اختيار مادة افتراضية', 'uimp:subjects:0'), ('تغيير القسم', 'uimp:start')]])


async def start_import_flow(event, state):
    if not event.from_user or not is_admin(event.from_user.id):
        return
    await ensure_academic_schema(config.database_path)
    await state.clear()
    await state.update_data(import_session=uuid.uuid4().hex)
    await show_departments(event, state, 0)


async def show_departments(event, state, page):
    records = await db.get_departments(config.database_path)
    rows = [[(d['name'][:50], f"uimp:dept:{d['id']}")] for d in records[page * 10:page * 10 + 10]]
    if page:
        rows.append([('السابق', f'uimp:depts:{page - 1}')])
    if (page + 1) * 10 < len(records):
        rows.append([('التالي', f'uimp:depts:{page + 1}')])
    rows.append([('لوحة التحكم', AdminNav(action='panel').pack())])
    await state.set_state(ImportStates.selecting_department)
    await show(event, '📥 اختر القسم لاستيراد الأرشيف:' if records else 'أضف قسماً من لوحة التحكم أولاً.', keyboard(rows))


async def show_subjects(event, state, page=0):
    data = await state.get_data()
    if not all(k in data for k in ('import_dept_id', 'import_year', 'import_course')):
        raise ValueError('ابدأ الاستيراد وحدد القسم والمرحلة والكورس أولاً.')
    records = await db.get_subjects_by_hierarchy(config.database_path, data['import_dept_id'], data['import_year'], data['import_course'])
    rows = [[('قراءة أسماء المواد من عناوين الفهرس', 'uimp:auto')], [('كتابة اسم مادة', 'uimp:new')]]
    rows += [[(s['name'][:50], f"uimp:subject:{s['id']}")] for s in records[page * 10:page * 10 + 10]]
    if page:
        rows.append([('السابق', f'uimp:subjects:{page - 1}')])
    if (page + 1) * 10 < len(records):
        rows.append([('التالي', f'uimp:subjects:{page + 1}')])
    await state.set_state(ImportStates.selecting_subject)
    await show(event, 'اختر مادة افتراضية للرسائل بلا عنوان، أو استخدم عناوين الفهرس:', keyboard(rows))


async def ready(event, state, subject=''):
    await state.update_data(import_subject=subject)
    await state.set_state(ImportStates.waiting_for_archive_data)
    text = 'أرسل الفهرس كنص أو حوّل رسائله الأصلية، ويمكنك إرسال عدة رسائل متتالية.\n'
    text += 'تقبل الأداة أيضاً ملفات TXT وMD بترميز UTF-8.\n'
    text += 'اكتب عنوان المادة هكذا: <code>مادة: الفيزياء</code>.\n'
    text += 'المادة الافتراضية: <b>' + html.escape(subject or 'تُقرأ من العناوين') + '</b>\n\n'
    text += 'الحفظ مباشر. الملفات المختلفة تبقى مستقلة، والمكرر يُتجاوز. العناصر بلا رقم تبقى غير مرقمة؛ والعناصر غير القابلة للربط بمادة تحفظ للمراجعة.'
    await show(event, text, session_keyboard())


@router.message(Command('import'))
async def command_import(message, state):
    await start_import_flow(message, state)


@router.callback_query(AdminNav.filter(F.action.in_({'import', 'import_archive'})))
@router.callback_query(F.data.in_({'admin_import', 'admin:import', 'panel:import', 'legacy_import', 'adm_import_archive', 'import_archive'}))
async def start_callback(callback, state):
    await callback.answer()
    await start_import_flow(callback, state)


@router.callback_query(F.data.startswith('uimp:'))
async def import_navigation(callback, state):
    await callback.answer()
    parts = callback.data.split(':')
    action = parts[1]
    data = await state.get_data()
    if action == 'start':
        await start_import_flow(callback, state)
    elif action == 'depts':
        await show_departments(callback, state, max(0, int(parts[2])))
    elif action == 'dept':
        dept = await db.get_department_by_id(config.database_path, int(parts[2]))
        if not dept:
            raise ValueError('القسم غير موجود.')
        await state.update_data(import_dept_id=dept['id'], import_subject='')
        await state.set_state(ImportStates.selecting_year)
        await show(callback, 'اختر المرحلة:', keyboard([[(f'المرحلة {n}', f'uimp:year:{n}')] for n in range(1, 7)]))
    elif action == 'year':
        year = int(parts[2])
        if not 1 <= year <= 6 or not data.get('import_dept_id'):
            raise ValueError('اختر القسم والمرحلة من الأزرار.')
        await state.update_data(import_year=year)
        await state.set_state(ImportStates.selecting_course)
        await show(callback, 'اختر الكورس:', keyboard([[(f'الكورس {n}', f'uimp:course:{n}')] for n in (1, 2, 3)]))
    elif action == 'course':
        course = int(parts[2])
        if course not in (1, 2, 3) or not data.get('import_year'):
            raise ValueError('اختر المرحلة والكورس أولاً.')
        await state.update_data(import_course=course)
        await show_subjects(callback, state)
    elif action == 'subjects':
        await show_subjects(callback, state, max(0, int(parts[2])))
    elif action == 'subject':
        subject = await db.get_subject_by_id(config.database_path, int(parts[2]))
        if not subject or (subject['department_id'], subject['academic_year'], subject['course']) != (data.get('import_dept_id'), data.get('import_year'), data.get('import_course')):
            raise ValueError('المادة لا تتبع النطاق المحدد.')
        await ready(callback, state, subject['name'])
    elif action == 'auto':
        await ready(callback, state)
    elif action == 'new':
        await state.set_state(ImportStates.entering_subject)
        await show(callback, 'أرسل اسم المادة الافتراضية:', keyboard([[('رجوع', 'uimp:subjects:0')]]))
    elif action == 'finish':
        await state.clear()
        await show(callback, 'انتهت جلسة الاستيراد. البيانات التي حُفظت باقية.', keyboard([[('لوحة التحكم', AdminNav(action='panel').pack())]]))
    elif action == 'review':
        await ensure_academic_schema(config.database_path)
        async with db.get_db(config.database_path) as conn:
            async with conn.execute('''SELECT raw_text,post_url,reason,created_at FROM academic_import_review
                WHERE admin_id=? ORDER BY id''', (callback.from_user.id,)) as cursor:
                records = [dict(row) for row in await cursor.fetchall()]
        if not records:
            await callback.message.answer('لا توجد عناصر محفوظة للمراجعة.')
            return
        payload = json.dumps(records, ensure_ascii=False, indent=2).encode('utf-8')
        await callback.message.answer_document(BufferedInputFile(payload, filename='import_review.json'), caption='صحح عنوان المادة أو الرابط ثم أعد إرسال النص. النسخ الأصلية محفوظة هنا.')


@router.message(ImportStates.entering_subject, F.text)
async def subject_name(message, state):
    name = clean_subject_header(message.text)
    if not name or len(message.text) > 150 or 'http' in name:
        raise ValueError('أرسل اسم مادة واضحاً دون روابط.')
    await ready(message, state, name)


@router.message(ImportStates.waiting_for_archive_data)
async def receive_archive(message, state, bot):
    # Re-read the state after acquiring the queue lock; /cancel may have run meanwhile.
    if await state.get_state() != ImportStates.waiting_for_archive_data.state:
        return
    data = await state.get_data()
    if not all(k in data for k in ('import_dept_id', 'import_year', 'import_course')):
        raise ValueError('ابدأ جلسة جديدة باستخدام /import.')
    subject = data.get('import_subject', '')
    document = message.document
    origin = getattr(message, 'forward_origin', None)
    if document and not getattr(origin, 'message_id', None) and (document.file_name or '').lower().endswith(('.txt', '.md')):
        if (document.file_size or 0) > 1024 * 1024:
            raise ValueError('قسّم الملف إلى ملفات نصية لا يتجاوز كل منها 1 MB.')
        buffer = await bot.download(document)
        raw = buffer.read().decode('utf-8-sig')
        parsed = parse_archive_text(raw, default_subject=subject)
    else:
        parsed = parse_message(message, subject)
    source = ':'.join(map(str, (message.from_user.id, message.chat.id, message.message_id,
                                data['import_dept_id'], data['import_year'], data['import_course'], subject)))
    report = await execute_parsed(bot, parsed, data['import_dept_id'], data['import_year'], data['import_course'], message.from_user.id, source)
    text = f"تم الحفظ: {report['added']} جديد، {report['duplicates']} مكرر، {report['review']} للمراجعة.\n"
    text += f"عناصر جديدة بلا رقم: {report['unnumbered']}.\n"
    if report.get('replayed'):
        text = 'هذه الرسالة عولجت سابقاً؛ لم تتكرر إضافتها.\n'
    if report['sync_errors']:
        text += 'حُفظت البيانات وتعذر تحديث بعض الفهارس. أعد المزامنة من مركز الهوية.\n'
        text += '\n'.join(html.escape(e[:180]) for e in report['sync_errors'][:3])
    else:
        text += 'اكتملت مزامنة الفهارس المطلوبة بصمت.\n'
    if report['errors']:
        text += '\n' + '\n'.join(html.escape(e[:180]) for e in report['errors'][:5])
    await message.answer(text, parse_mode='HTML', reply_markup=session_keyboard())
