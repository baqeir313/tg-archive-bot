import asyncio
import html
import logging
from collections import defaultdict

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import config, is_owner
from database import db
from bot.keyboards.navigation import AdminNav
from bot.services import identity_hub as hub, index_manager, main_index_manager

logger = logging.getLogger(__name__)
router = Router(name='admin_content_manager_router')
_user_locks = defaultdict(asyncio.Lock)
_last_status_messages: dict[int, int] = {}

TARGET_LABELS = {
    'main': 'الفهرست العام',
    'department': 'فهارس الأقسام',
    'subject': 'فهارس المواد',
    'caption': 'كابشن المنشورات'
}
STYLE_LABELS = {
    'normal': 'عادي',
    'bold': 'عريض',
    'italic': 'مائل',
    'underline': 'تحته خط',
    'spoiler': 'مفسد',
    'quote': 'اقتباس'
}
FIELD_LABELS = {
    'symbol': 'الرمز',
    'separator': 'الفاصل',
    'header_text': 'الترويسة',
    'button_text': 'نص الرابط'
}


class ContentManagerStates(StatesGroup):
    field = State()
    waiting_for_custom_note = State()
    waiting_for_item_new_num = State()


class AdminGuard(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if not event.from_user or not is_owner(event.from_user.id):
            if isinstance(event, CallbackQuery):
                await event.answer('هذه اللوحة متاحة للمالك فقط.', show_alert=True)
            return
        lock = _user_locks[event.from_user.id]
        if lock.locked():
            if isinstance(event, CallbackQuery):
                await event.answer('انتظر اكتمال العملية الحالية.')
            return
        async with lock:
            try:
                return await handler(event, data)
            except ValueError as error:
                message = event.message if isinstance(event, CallbackQuery) else event
                if isinstance(message, Message):
                    await message.answer(html.escape(str(error)), parse_mode='HTML')


router.callback_query.middleware(AdminGuard())
router.message.middleware(AdminGuard())


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=text, callback_data=value) for text, value in row]
        for row in rows
    ])


def cancel_fsm_kb(return_cb):
    return keyboard([[('رجوع / إلغاء', return_cb)]])


def back_to_panel_kb():
    return cancel_fsm_kb(AdminNav(action='panel').pack())


async def show(event, text, markup=None):
    message = event.message if isinstance(event, CallbackQuery) else event
    if not isinstance(message, Message):
        return
    if isinstance(event, CallbackQuery):
        try:
            return await message.edit_text(text, reply_markup=markup, parse_mode='HTML', disable_web_page_preview=True)
        except TelegramBadRequest as error:
            if 'message is not modified' not in str(error).lower():
                raise
    else:
        return await message.answer(text, reply_markup=markup, parse_mode='HTML', disable_web_page_preview=True)


async def select(state, target, scope='global', entity_id=0):
    if target != 'main':
        await hub.check_scope(config.database_path, target, scope, entity_id)
    elif scope != 'global' or entity_id:
        raise ValueError('الفهرست العام له نطاق عام واحد.')
    await state.clear()
    await state.update_data(identity={'target': target, 'scope': scope, 'entity_id': entity_id})


async def selection(state):
    selected = (await state.get_data()).get('identity')
    if not selected:
        raise ValueError('افتح مركز الهوية وحدد الهدف والنطاق أولاً.')
    return selected


async def dashboard(event, state):
    selected = await selection(state)
    target, scope, ident = selected['target'], selected['scope'], selected['entity_id']
    await state.set_state(None)
    await state.update_data(caption_draft=None)
    if target == 'main':
        theme = await main_index_manager.get_main_index_template()
    else:
        theme = hub.effective(await hub.template_for(target, scope, ident), target)
    label = 'تعميم شامل'
    if scope != 'global':
        entity = await (db.get_subject_by_id(config.database_path, ident) if scope == 'subject' else db.get_department_by_id(config.database_path, ident))
        label = ('مادة: ' if scope == 'subject' else 'قسم: ') + entity['name']
    text = f"🎨 <b>{TARGET_LABELS[target]}</b>\nالنطاق: {html.escape(label)}\n"
    text += '\n'.join(f'{title}: <code>{html.escape(str(theme.get(field, "")))}</code>' for field, title in FIELD_LABELS.items() if target != 'caption' or field in {'symbol', 'separator'})
    text += '\nالنمط: ' + STYLE_LABELS.get(theme.get('text_style'), 'عادي')
    text += '\n\nالأولوية: تخصيص المادة، ثم القسم، ثم العام. الإلغاء يعيد توريث إعدادات النطاق الأعلى.'
    buttons = [
        [('تعديل الرمز', 'ih:field:symbol'), ('تعديل الفاصل', 'ih:field:separator')],
        [('نمط الخط', 'ih:styles')]
    ]
    if target == 'caption':
        buttons += [[('تخصيص نص قالب الكابشن', 'cm_set_caption_text'), ('معاينة القالب', 'cap:preview')]]
    else:
        buttons += [[('الترويسة', 'ih:field:header_text')]]
        if target != 'department':
            buttons[-1].append(('نص الرابط', 'ih:field:button_text'))
    buttons += [[('🔄 مزامنة هذا النطاق', 'ih:sync')], [('إلغاء تخصيص هذا النطاق', 'ih:reset')]]
    if target in {'department', 'subject'}:
        stem = f'ih:pin:{target}:{scope}:{ident}:'
        buttons += [[('📌 تثبيت الفهارس', stem + '1'), ('إلغاء تثبيتها', stem + '0')]]
    buttons += [[('تغيير الهدف والنطاق', 'ih:home')]]
    await show(event, text, keyboard(buttons))


async def home(event, state):
    await state.clear()
    buttons = [[(label, 'ih:target:' + target)] for target, label in TARGET_LABELS.items()]
    buttons += [
        [('🔄 مزامنة كافة القنوات والكابشن', 'ih:all')],
        [('📌 تثبيت فهارس الأقسام', 'ih:pin:department:global:0:1'), ('إلغاء تثبيتها', 'ih:pin:department:global:0:0')],
        [('📌 تثبيت فهارس المواد', 'ih:pin:subject:global:0:1'), ('إلغاء تثبيتها', 'ih:pin:subject:global:0:0')],
        [('إدارة ملفات المواد', 'cm_browse_depts')],
        [('لوحة التحكم', AdminNav(action='panel').pack())]
    ]
    await show(event, '🎨 <b>مركز الهوية البصرية</b>\nاختر الهدف، ثم نطاق تطبيقه.', keyboard(buttons))


async def run_operation(event, **options):
    message = event.message if isinstance(event, CallbackQuery) else event
    chat_id = message.chat.id

    # حذف رسالة الإنجاز السابقة لتفادي تراكم الرسائل
    old_msg_id = _last_status_messages.get(chat_id)
    if old_msg_id:
        try:
            await event.bot.delete_message(chat_id=chat_id, message_id=old_msg_id)
        except Exception:
            pass
        _last_status_messages.pop(chat_id, None)

    status = await message.answer('⏳ جارٍ تنفيذ العملية...')
    _last_status_messages[chat_id] = status.message_id

    async def progress(report):
        try:
            await status.edit_text(hub.report_text(report), parse_mode='HTML')
        except TelegramBadRequest as error:
            if 'message is not modified' not in str(error).lower():
                logger.warning('Progress message failed: %s', error)

    try:
        report = await hub.sync(event.bot, progress=progress, **options)
        await status.edit_text(hub.report_text(report), parse_mode='HTML', reply_markup=cancel_fsm_kb('ih:home'))
    except Exception as error:
        logger.exception('Identity operation failed')
        await status.edit_text('تعذّر إكمال العملية: ' + html.escape(str(error)), parse_mode='HTML', reply_markup=cancel_fsm_kb('ih:home'))


async def save_changes(event, state, changes):
    selected = await selection(state)
    if selected['target'] == 'main':
        await main_index_manager.save_main_index_template(**changes)
    else:
        await hub.save_override(config.database_path, **selected, changes=changes)
    await dashboard(event, state)
    await run_operation(event, **selected)


@router.callback_query(AdminNav.filter(F.action.in_({'content_mgr', 'bulk_actions', 'bulk_hub', 'visual_identity', 'vis_id'})))
@router.callback_query(F.data.in_({'adm_manage_content', 'adm_bulk_actions', 'bulk_hub', 'bulk_actions', 'ba_hub', 'adm_visual_identity', 'vi_hub'}))
async def cb_content_start(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await home(callback, state)


@router.callback_query(F.data == 'midx_theme_dash')
async def main_theme(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await select(state, 'main')
    await dashboard(callback, state)


@router.callback_query(F.data.startswith('ih:'))
async def identity_callback(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    parts = callback.data.split(':')
    action = parts[1]
    if action == 'home':
        await home(callback, state)
    elif action == 'target':
        target = parts[2]
        if target not in TARGET_LABELS:
            raise ValueError('هدف غير صالح.')
        if target == 'main':
            await select(state, target)
            await dashboard(callback, state)
            return
        await state.clear()
        buttons = [
            [('تعميم شامل', f'ih:scope:{target}:global:0')],
            [('قسم محدد', f'ih:pick:{target}:department:0:0')]
        ]
        if target in {'subject', 'caption'}:
            buttons += [[('مادة معينة', f'ih:pick:{target}:subject:0:0')]]
        buttons += [[('رجوع', 'ih:home')]]
        await show(callback, 'اختر نطاق تطبيق ' + TARGET_LABELS[target], keyboard(buttons))
    elif action == 'pick':
        target, scope, dept_id, page = parts[2], parts[3], int(parts[4]), int(parts[5])
        if scope == 'subject' and dept_id:
            entries = await db.get_all_subjects_for_department(config.database_path, dept_id)
        else:
            entries = await db.get_departments(config.database_path)
        page = max(0, min(page, max(0, (len(entries) - 1) // 8)))
        buttons = []
        for entry in entries[page * 8:page * 8 + 8]:
            value = f"ih:pick:{target}:subject:{entry['id']}:0" if scope == 'subject' and not dept_id else f"ih:scope:{target}:{scope}:{entry['id']}"
            buttons.append([(entry['name'][:50], value)])
        navigation = []
        if page:
            navigation.append(('السابق', f'ih:pick:{target}:{scope}:{dept_id}:{page - 1}'))
        if (page + 1) * 8 < len(entries):
            navigation.append(('التالي', f'ih:pick:{target}:{scope}:{dept_id}:{page + 1}'))
        if navigation:
            buttons.append(navigation)
        buttons += [[('رجوع للنطاقات', f'ih:target:{target}')]]
        await show(callback, 'اختر القسم أو المادة:' if entries else 'لا توجد عناصر في هذا النطاق.', keyboard(buttons))
    elif action == 'scope':
        await select(state, parts[2], parts[3], int(parts[4]))
        await dashboard(callback, state)
    elif action == 'dept':
        ident = int(parts[2])
        buttons = [[(TARGET_LABELS[target], f'ih:scope:{target}:department:{ident}')] for target in ('department', 'subject', 'caption')]
        buttons += [[('بطاقة القسم', AdminNav(action='dept_info', dept_id=ident).pack())]]
        await state.clear()
        await show(callback, 'اختر هدف الهوية داخل هذا القسم:', keyboard(buttons))
    elif action == 'dash':
        await dashboard(callback, state)
    elif action == 'field':
        await selection(state)
        if parts[2] not in FIELD_LABELS:
            raise ValueError('حقل غير صالح.')
        await state.update_data(identity_field=parts[2])
        await state.set_state(ContentManagerStates.field)
        await show(callback, 'أرسل النص الجديد. أرسل - لمسحه. النص يعامل كنص عادي آمن.', cancel_fsm_kb('ih:dash'))
    elif action == 'styles':
        await selection(state)
        await show(callback, 'اختر نمط الخط:', keyboard([[(label, 'ih:style:' + style)] for style, label in STYLE_LABELS.items()] + [[('رجوع', 'ih:dash')]]))
    elif action == 'style':
        if parts[2] not in STYLE_LABELS:
            raise ValueError('نمط غير صالح.')
        await save_changes(callback, state, {'text_style': parts[2]})
    elif action == 'reset':
        await selection(state)
        await show(callback, 'إلغاء تخصيص النطاق الحالي والعودة إلى القيم الموروثة؟', keyboard([[('تأكيد', 'ih:reset_yes'), ('تراجع', 'ih:dash')]]))
    elif action == 'reset_yes':
        selected = await selection(state)
        if selected['target'] == 'main':
            await main_index_manager.save_main_index_template(**main_index_manager.THEME)
        else:
            await hub.reset_override(config.database_path, **selected)
        await dashboard(callback, state)
        await run_operation(callback, **selected)
    elif action == 'sync':
        await run_operation(callback, **await selection(state))
    elif action == 'all':
        await run_operation(callback)
    elif action == 'pin':
        if parts[5] not in {'0', '1'}:
            raise ValueError('إجراء تثبيت غير صالح.')
        await run_operation(callback, target=parts[2], scope=parts[3], entity_id=int(parts[4]), pin=parts[5] == '1')


@router.message(ContentManagerStates.field)
async def save_field(message: Message, state: FSMContext):
    if message.text is None:
        raise ValueError('أرسل نصاً فقط.')
    value = message.text.strip()
    field = (await state.get_data())['identity_field']
    if len(value) > (300 if field == 'header_text' else 50):
        raise ValueError('النص طويل؛ اختصره ثم أعد الإرسال.')
    await save_changes(message, state, {field: '' if value == '-' else value})


async def _render_items_list(target_message: Message, subj_id: int) -> None:
    items = await db.get_lectures_for_subject(config.database_path, subj_id)
    if not items:
        text = '📭 <b>لا توجد أي محاضرات أو ملفات مسجلة لهذه المادة بعد.</b>'
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text='➕ إضافة عنصر الآن', callback_data=f'cm_addnote_{subj_id}')],
            [InlineKeyboardButton(text='‹ رجوع للمادة', callback_data=f'cm_subj_{subj_id}')]
        ])
        await target_message.edit_text(text=text, reply_markup=kb, parse_mode='HTML')
        return

    text = '📂 <b>قائمة عناصر ومحاضرات المادة:</b>\n<i>اضغط على أي عنصر لإدارته أو حذفه أو تعديل ترقيمه:</i>\n━━━━━━━━━━━━━━━━━━━━━'
    kind_icons = {'lecture': '📘', 'lab': '📗', 'guide': '📑', 'summary': '📝', 'lab_summary': '🧪'}
    kind_labels = {'lecture': 'محاضرة', 'lab': 'مختبر', 'guide': 'دليل', 'summary': 'ملخص محاضرة', 'lab_summary': 'ملخص مختبر'}
    keyboard_items = []
    for it in items:
        icon = kind_icons.get(it['content_kind'], '📄')
        lbl = kind_labels.get(it['content_kind'], it['content_kind'])
        num_str = f" #{it['item_number']}" if it['content_kind'] != 'guide' else ''
        btn_caption = f'{icon} {lbl}{num_str}'
        if it.get('custom_symbol'):
            btn_caption = f"{it['custom_symbol']} {btn_caption}"
        if it.get('title'):
            btn_caption += f" : {it['title'][:16]}"
        keyboard_items.append([InlineKeyboardButton(text=btn_caption, callback_data=f"cm_itview_{it['id']}")])

    keyboard_items.append([
        InlineKeyboardButton(text='➕ إضافة رابط / محاضرة', callback_data=f'cm_addnote_{subj_id}'),
        InlineKeyboardButton(text='‹ رجوع للمادة', callback_data=f'cm_subj_{subj_id}')
    ])
    await target_message.edit_text(text=text, reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard_items), parse_mode='HTML')


@router.callback_query(F.data == 'cm_browse_depts')
async def cb_browse_depts(callback: CallbackQuery) -> None:
    await callback.answer()
    departments = await db.get_departments(config.database_path)
    if not departments:
        if isinstance(callback.message, Message):
            await callback.message.edit_text('⚠️ لا توجد أقسام مسجلة بالنظام حالياً.', reply_markup=back_to_panel_kb())
        return
    keyboard_items = []
    for d in departments:
        keyboard_items.append([InlineKeyboardButton(text=f"🏛️ {d['name']}", callback_data=f"cm_dept_{d['id']}")])
    keyboard_items.append([InlineKeyboardButton(text='‹ رجوع للمركز الرئيسي', callback_data='adm_manage_content')])
    text = '📂 <b>إدارة ملفات المواد:</b>\n━━━━━━━━━━━━━━━━━━━━━\nاختر القسم المطلوب للوصول لمواده ومحاضراته:'
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard_items), parse_mode='HTML')


@router.callback_query(F.data.startswith('cm_dept_'))
async def cb_pick_stage_and_course(callback: CallbackQuery) -> None:
    dept_id = int(callback.data.split('_')[-1])
    dept = await db.get_department_by_id(config.database_path, dept_id)
    if not dept:
        await callback.answer('القسم غير موجود.', show_alert=True)
        return
    await callback.answer()
    keyboard_items = [
        [InlineKeyboardButton(text='المرحلة 1 - كورس 1', callback_data=f'cm_stg_{dept_id}_1_1'), InlineKeyboardButton(text='المرحلة 1 - كورس 2', callback_data=f'cm_stg_{dept_id}_1_2')],
        [InlineKeyboardButton(text='المرحلة 2 - كورس 1', callback_data=f'cm_stg_{dept_id}_2_1'), InlineKeyboardButton(text='المرحلة 2 - كورس 2', callback_data=f'cm_stg_{dept_id}_2_2')],
        [InlineKeyboardButton(text='المرحلة 3 - كورس 1', callback_data=f'cm_stg_{dept_id}_3_1'), InlineKeyboardButton(text='المرحلة 3 - كورس 2', callback_data=f'cm_stg_{dept_id}_3_2')],
        [InlineKeyboardButton(text='المرحلة 4 - كورس 1', callback_data=f'cm_stg_{dept_id}_4_1'), InlineKeyboardButton(text='المرحلة 4 - كورس 2', callback_data=f'cm_stg_{dept_id}_4_2')],
        [InlineKeyboardButton(text='‹ رجوع للأقسام', callback_data='cm_browse_depts')]
    ]
    text = f"🏛️ القسم: <b>{html.escape(dept['name'])}</b>\n━━━━━━━━━━━━━━━━━━━━━\nحدد المرحلة والكورس الدراسي:"
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard_items), parse_mode='HTML')


@router.callback_query(F.data.startswith('cm_stg_'))
async def cb_list_subjects(callback: CallbackQuery) -> None:
    parts = callback.data.split('_')
    dept_id = int(parts[2])
    stage = int(parts[3])
    course = int(parts[4])
    subjects = await db.get_subjects_by_hierarchy(config.database_path, dept_id, stage, course)
    await callback.answer()
    keyboard_items = []
    if subjects:
        for s in subjects:
            keyboard_items.append([InlineKeyboardButton(text=f"📚 {s['name']}", callback_data=f"cm_subj_{s['id']}")])
    else:
        keyboard_items.append([InlineKeyboardButton(text='⚠️ لا توجد مواد مسجلة هنا', callback_data='noop')])
    keyboard_items.append([InlineKeyboardButton(text='‹ رجوع للمراحل', callback_data=f'cm_dept_{dept_id}')])
    text = f'📚 <b>المواد الدراسية (المرحلة {stage} | الكورس {course}):</b>\n━━━━━━━━━━━━━━━━━━━━━\nاختر المادة لفتح عناصرها وملفاتها:'
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard_items), parse_mode='HTML')


@router.callback_query(F.data.startswith('cm_subj_'))
async def cb_subject_dashboard(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    subj_id = int(callback.data.split('_')[-1])
    subj = await db.get_subject_by_id(config.database_path, subj_id)
    if not subj:
        await callback.answer('المادة غير موجودة.', show_alert=True)
        return
    await callback.answer()
    items = await db.get_lectures_for_subject(config.database_path, subj_id)
    text = f"📖 <b>لوحة إدارة مادة: {html.escape(subj['name'])}</b>\n🏛️ القسم: {html.escape(subj.get('department_name', ''))} | المرحلة: {subj['academic_year']} | الكورس: {subj['course']}\n━━━━━━━━━━━━━━━━━━━━━\n📊 إجمالي الملفات المسجلة: <b>{len(items)}</b>\n📑 حالة الفهرس بالقناة: {('✅ مثبت ونشط' if subj.get('index_message_id') else '⚠️ غير منشأ بعد')}"
    keyboard_items = [
        [InlineKeyboardButton(text=f'📂 استعراض العناصر ({len(items)})', callback_data=f'cm_items_{subj_id}'), InlineKeyboardButton(text='➕ إضافة رابط / محاضرة', callback_data=f'cm_addnote_{subj_id}')],
        [InlineKeyboardButton(text='🎨 تخصيص هذه المادة منفردة', callback_data=f'cm_fmt_single_{subj_id}'), InlineKeyboardButton(text='🔄 مزامنة الفهرس بالقناة', callback_data=f'cm_syncch_{subj_id}')],
        [InlineKeyboardButton(text='‹ رجوع لقائمة المواد', callback_data=f"cm_stg_{subj['department_id']}_{subj['academic_year']}_{subj['course']}")]
    ]
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard_items), parse_mode='HTML')


@router.callback_query(F.data.startswith('cm_fmt_single_'))
async def cb_fmt_single(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await select(state, 'subject', 'subject', int(callback.data.split('_')[-1]))
    await dashboard(callback, state)


@router.callback_query(F.data.startswith('cm_items_'))
async def cb_list_subject_items(callback: CallbackQuery) -> None:
    subj_id = int(callback.data.split('_')[-1])
    await callback.answer()
    if isinstance(callback.message, Message):
        await _render_items_list(callback.message, subj_id)


@router.callback_query(F.data.startswith('cm_itview_'))
async def cb_view_single_item(callback: CallbackQuery) -> None:
    item_id = int(callback.data.split('_')[-1])
    item = await db.get_lecture_by_id(config.database_path, item_id)
    if not item:
        await callback.answer('العنصر غير متوفر أو تم حذفه.', show_alert=True)
        return
    await callback.answer()
    text = f"📄 <b>تفاصيل العنصر:</b>\n━━━━━━━━━━━━━━━━━━━━━\n• النوع: <b>{html.escape(str(item['content_kind']))}</b> | التسلسل: <b>#{html.escape(str(item['item_number']))}</b>\n• العنوان: <b>{(html.escape(str(item['title'])) if item.get('title') else 'بدون عنوان إضافي')}</b>\n• الرابط: <code>{html.escape(str(item.get('post_url') or 'غير متوفر'))}</code>\n• الرمز المميز: <b>{html.escape(str(item.get('custom_symbol') or 'افتراضي'))}</b>\n• المعرف بالقناة: <code>{html.escape(str(item.get('message_id', 'يدوي/أرشيفي')))}</code>\n━━━━━━━━━━━━━━━━━━━━━"
    keyboard_items = [
        [InlineKeyboardButton(text='✏️ تعديل الرقم التسلسلي', callback_data=f'cm_iteditnum_{item_id}'), InlineKeyboardButton(text='🗑️ حذف نهائياً', callback_data=f'cm_itdel_{item_id}')],
        [InlineKeyboardButton(text='‹ رجوع لقائمة العناصر', callback_data=f"cm_items_{item['subject_id']}")]
    ]
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard_items), parse_mode='HTML')


@router.callback_query(F.data.startswith('cm_iteditnum_'))
async def cb_start_edit_item_number(callback: CallbackQuery, state: FSMContext) -> None:
    item_id = int(callback.data.split('_')[-1])
    item = await db.get_lecture_by_id(config.database_path, item_id)
    if not item:
        await callback.answer('العنصر غير متوفر.', show_alert=True)
        return
    await state.update_data(target_item_id=item_id, target_subj_id=item['subject_id'])
    await state.set_state(ContentManagerStates.waiting_for_item_new_num)
    await callback.answer()
    text = f"✏️ <b>تعديل الرقم التسلسلي:</b>\n━━━━━━━━━━━━━━━━━━━━━\nالرقم الحالي: <b>{item['item_number']}</b>\n\nأرسل الرقم التسلسلي الجديد (مثال: 4):"
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=cancel_fsm_kb(f'cm_itview_{item_id}'), parse_mode='HTML')


@router.message(ContentManagerStates.waiting_for_item_new_num)
async def process_item_new_num(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    raw_text = message.text.strip() if message.text else ''
    if not raw_text.isdigit() or int(raw_text) <= 0:
        await message.answer('⚠️ يرجى إرسال رقم تسلسلي صحيح أكبر من صفر:')
        return
    new_num = int(raw_text)
    data = await state.get_data()
    item_id = data.get('target_item_id')
    subj_id = data.get('target_subj_id')
    if not item_id or not subj_id:
        await state.clear()
        return
    await db.update_lecture_number(config.database_path, item_id, new_num)
    await state.clear()
    try:
        await index_manager.update_subject_index(bot, subj_id)
    except Exception as e:
        logger.error('Error updating index: %s', e)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='📂 استعراض العناصر', callback_data=f'cm_items_{subj_id}')],
        [InlineKeyboardButton(text='‹ رجوع للمادة', callback_data=f'cm_subj_{subj_id}')]
    ])
    await message.answer(f'✅ تم تعديل الرقم إلى <b>{new_num}</b> وتحديث رسالة الفهرس بنجاح.', reply_markup=kb, parse_mode='HTML')


@router.callback_query(F.data.startswith('cm_itdel_'))
async def cb_delete_item(callback: CallbackQuery, bot: Bot) -> None:
    item_id = int(callback.data.split('_')[-1])
    deleted = await db.delete_lecture(config.database_path, item_id)
    if not deleted:
        await callback.answer('تعذر حذف العنصر أو تم حذفه مسبقاً.', show_alert=True)
        return
    subj_id = deleted['subject_id']
    await callback.answer('تم حذف العنصر بنجاح!')
    try:
        await index_manager.update_subject_index(bot, subj_id)
    except Exception as e:
        logger.error('Error updating index after delete: %s', e)
    if isinstance(callback.message, Message):
        await _render_items_list(callback.message, subj_id)


@router.callback_query(F.data.startswith('cm_addnote_'))
async def cb_start_add_custom_item(callback: CallbackQuery, state: FSMContext) -> None:
    subj_id = int(callback.data.split('_')[-1])
    await state.update_data(current_subj_id=subj_id)
    await state.set_state(ContentManagerStates.waiting_for_custom_note)
    await callback.answer()
    text = '➕ <b>إضافة رابط أو محاضرة يدوياً:</b>\n━━━━━━━━━━━━━━━━━━━━━\nأرسل البيانات بالصيغة التالية:\n\n<code>النوع | الرقم | الرابط | العنوان (اختياري)</code>\n\n📌 <b>أمثلة:</b>\n• <code>lecture | 5 | https://t.me/c/123/500 | الانحدار الخطي</code>\n• <code>lab | 2 | https://t.me/c/123/505 | تجربة 2</code>\n• <code>guide | 1 | https://t.me/c/123/450 | الكتاب المنهجي</code>'
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=cancel_fsm_kb(f'cm_subj_{subj_id}'), parse_mode='HTML')


@router.message(ContentManagerStates.waiting_for_custom_note)
async def process_custom_note_input(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    raw = message.text.strip() if message.text else ''
    parts = [p.strip() for p in raw.split('|')]
    data = await state.get_data()
    subj_id = data.get('current_subj_id')
    if len(parts) < 3 or not subj_id:
        await message.answer('⚠️ صيغة غير صحيحة! يرجى إرسال (النوع | الرقم | الرابط):\nمثال: <code>lecture | 3 | https://t.me/c/123/45</code>', reply_markup=cancel_fsm_kb(f'cm_subj_{subj_id or 0}'), parse_mode='HTML')
        return
    kind = parts[0].lower()
    if kind not in ['lecture', 'lab', 'guide', 'summary', 'lab_summary']:
        kind = 'lecture'
    try:
        num = int(parts[1])
    except ValueError:
        num = 1
    post_url = parts[2]
    title = parts[3] if len(parts) > 3 else ''
    await db.add_legacy_lecture(db_path=config.database_path, subject_id=subj_id, content_kind=kind, item_number=num, post_url=post_url, title=title)
    await state.clear()
    await message.answer('✅ تمت إضافة العنصر بنجاح.\n⏳ جاري تحديث الفهرس بالقناة تلقائياً...')
    try:
        await index_manager.update_subject_index(bot, subj_id)
    except Exception as e:
        logger.error('Error updating index: %s', e)
    subj = await db.get_subject_by_id(config.database_path, subj_id)
    name_display = subj['name'] if subj else 'المادة'
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='‹ رجوع للوحة المادة', callback_data=f'cm_subj_{subj_id}')]])
    await message.answer(f'🎉 تم تحديث فهرس مادة <b>{html.escape(name_display)}</b> بنجاح.', reply_markup=kb, parse_mode='HTML')


@router.callback_query(F.data.startswith('cm_syncch_'))
async def cb_force_sync_channel(callback: CallbackQuery, bot: Bot) -> None:
    subj_id = int(callback.data.split('_')[-1])
    await callback.answer('⏳ جاري مزامنة القناة...')
    try:
        url = await index_manager.update_subject_index(bot, subj_id, force_recreate=False)
        if url and isinstance(callback.message, Message):
            await callback.message.answer(f'✅ <b>تمت مزامنة الفهرس بالقناة بنجاح!</b>\n🔗 رابط الرسالة:\n<code>{html.escape(str(url))}</code>', parse_mode='HTML')
        elif isinstance(callback.message, Message):
            await callback.message.answer('⚠️ تعذر تحديث الفهرس، تأكد من صلاحيات المشرف بالقناة.', parse_mode='HTML')
    except Exception as e:
        logger.error('Error syncing index: %s', e)
        if isinstance(callback.message, Message):
            await callback.message.answer(f'⚠️ حدث خطأ أثناء المزامنة: {html.escape(str(e))}', parse_mode='HTML')


@router.callback_query(AdminNav.filter(F.action == 'bulk_sym_ask'))
async def subject_identity(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext):
    await callback.answer()
    await state.clear()
    sid = callback_data.subject_id
    await show(callback, 'اختر هدف التخصيص لهذه المادة:', keyboard([
        [('هوية فهرس المادة', f'ih:scope:subject:subject:{sid}')],
        [('هوية كابشن ملفات المادة', f'ih:scope:caption:subject:{sid}')],
        [('مركز الهوية', 'ih:home')],
    ]))
