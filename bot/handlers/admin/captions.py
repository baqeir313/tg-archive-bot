import html
import secrets

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from config import config
from bot.keyboards.navigation import AdminNav
from bot.services import identity_hub as hub
from .content_manager import AdminGuard, keyboard, show, select, selection, dashboard, run_operation

router = Router(name='admin_captions_router')
router.callback_query.middleware(AdminGuard())
router.message.middleware(AdminGuard())


class CaptionStates(StatesGroup):
    editing = State()
    previewing = State()


async def editor(event, state):
    selected = await selection(state)
    if selected['target'] != 'caption':
        raise ValueError('اختر كابشن المنشورات من مركز الهوية أولاً.')
    template = hub.effective(await hub.template_for(**selected), 'caption')
    data = await state.get_data()
    draft = data.get('caption_draft')
    pattern = draft['pattern'] if draft else template.get('caption_template') or hub.DEFAULT_PATTERN
    await state.set_state(CaptionStates.editing)
    await state.update_data(caption_draft=None)
    text = 'أرسل نص القالب. ستظهر معاينة قبل حفظ أي تغيير.\n\n'
    text += 'المتغيرات: <code>{department}</code>، <code>{subject}</code>، <code>{lecture_number}</code>، <code>{channel}</code>.\n'
    text += 'اختيارياً: <code>{kind}</code>، <code>{lecture_title}</code>، <code>{stage}</code>، <code>{course}</code>، <code>{symbol}</code>، <code>{separator}</code>.\n'
    text += 'لإظهار قوس حرفي استخدم {{ أو }}. اختر تنسيق الخط من لوحة الهوية؛ وسوم HTML المكتوبة تعامل كنص.\n\n'
    text += '<b>القالب الحالي:</b>\n<pre>' + html.escape(pattern) + '</pre>'
    await show(event, text, keyboard([[('إلغاء والعودة', 'ih:dash')]]))


@router.callback_query(AdminNav.filter(F.action.in_({'captions', 'caption_manager'})))
@router.callback_query(F.data.in_({'adm_captions', 'cap_hub', 'manage_captions', 'cap_edit_global'}))
async def captions_home(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await select(state, 'caption')
    await dashboard(callback, state)


@router.callback_query(AdminNav.filter(F.action == 'subj_caption_ask'))
async def subject_caption(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext):
    await callback.answer()
    await select(state, 'caption', 'subject', callback_data.subject_id)
    await editor(callback, state)


@router.callback_query(F.data.in_({'cm_set_caption_text', 'cap:edit'}))
async def edit_caption(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await editor(callback, state)


@router.callback_query(F.data.in_({'cap:preview', 'cap_live_preview'}))
async def current_preview(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    selected = await selection(state)
    if selected['target'] != 'caption':
        raise ValueError('اختر نطاق الكابشن أولاً.')
    text = await hub.preview(**selected)
    await show(callback, '<b>معاينة توضيحية — المحاضرة رقم 3</b>\n\n' + text,
               keyboard([[('تعديل القالب', 'cm_set_caption_text'), ('رجوع', 'ih:dash')]]))


@router.message(CaptionStates.editing)
async def preview_draft(message: Message, state: FSMContext):
    if not message.text:
        raise ValueError('أرسل قالباً نصياً فقط.')
    selected = await selection(state)
    pattern = message.text.strip()
    hub.validate_pattern(pattern)
    rendered = await hub.preview(**selected, pattern=pattern)
    token = secrets.token_hex(5)
    await state.update_data(caption_draft={'pattern': pattern, 'token': token, 'selection': selected})
    await state.set_state(CaptionStates.previewing)
    await show(message, '<b>معاينة توضيحية — لم يُحفظ القالب بعد</b>\n\n' + rendered,
               keyboard([[('حفظ وتطبيق', 'cap:save:' + token), ('تعديل', 'cap:edit')],
                         [('إلغاء', 'ih:dash')]]))


@router.callback_query(F.data.startswith('cap:save:'))
async def save_caption(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    draft = (await state.get_data()).get('caption_draft')
    selected = await selection(state)
    if (await state.get_state()) != CaptionStates.previewing.state or not draft or draft['token'] != callback.data.split(':')[-1] or draft['selection'] != selected:
        raise ValueError('انتهت صلاحية هذه المعاينة؛ افتح المحرر من جديد.')
    await hub.preview(**selected, pattern=draft['pattern'])
    await hub.save_override(config.database_path, **selected, changes={'caption_template': draft['pattern']})
    await state.update_data(caption_draft=None)
    await dashboard(callback, state)
    await callback.message.answer('تم حفظ قالب الكابشن. يجري الآن تطبيقه على المنشورات.')
    await run_operation(callback, **selected)