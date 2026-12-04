import html
import math
import logging
from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import TelegramBadRequest
from config import config, is_admin, is_owner
from database import db
from bot.services import main_index_manager, index_manager
from bot.services.approval_services import delete_now, request_deletion
try:
    from bot.keyboards import AdminNav, cancel_admin_keyboard
except ImportError:
    from bot.keyboards.navigation import AdminNav
    from bot.keyboards.common import cancel_admin_keyboard
try:
    from bot.services.tracking_services import log_admin_action
except ImportError:

    async def log_admin_action(*args, **kwargs) -> None:
        pass
try:
    from database.pinning import set_message_pinned, is_message_pinned
except ImportError:

    async def set_message_pinned(*args, **kwargs) -> bool:
        return False

    async def is_message_pinned(*args, **kwargs) -> bool:
        return False
logger = logging.getLogger(__name__)
router = Router(name='admin_departments')

class DepartmentStates(StatesGroup):
    entering_name = State()
    renaming_dept = State()

def departments_pagination_keyboard(departments: list[dict], page: int=1, per_page: int=8) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(departments) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = departments[start_idx:start_idx + per_page]
    buttons: list[list[InlineKeyboardButton]] = []
    for d in current_items:
        buttons.append([InlineKeyboardButton(text=f"🏛️ {d['name']}", callback_data=AdminNav(action='dept_info', dept_id=d['id']).pack())])
    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(InlineKeyboardButton(text='‹ السابق', callback_data=AdminNav(action='depts', page=page - 1).pack()))
        nav_row.append(InlineKeyboardButton(text=f'{page} / {total_pages}', callback_data='noop'))
        if page < total_pages:
            nav_row.append(InlineKeyboardButton(text='التالي ›', callback_data=AdminNav(action='depts', page=page + 1).pack()))
        buttons.append(nav_row)
    buttons.append([InlineKeyboardButton(text='➕ إضافة قسم جديد', callback_data=AdminNav(action='add_dept').pack())])
    buttons.append([InlineKeyboardButton(text='‹ رجوع للوحة التحكم', callback_data=AdminNav(action='panel').pack())])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

@router.callback_query(AdminNav.filter(F.action.in_({'manage_depts', 'depts'})))
async def cb_manage_depts(callback: CallbackQuery, callback_data: AdminNav) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer('ليس لديك صلاحيات المشرف.', show_alert=True)
        return
    await callback.answer()
    departments = await db.get_departments(config.database_path)
    if not departments:
        empty_kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='➕ إضافة أول قسم', callback_data=AdminNav(action='add_dept').pack())], [InlineKeyboardButton(text='‹ رجوع للوحة التحكم', callback_data=AdminNav(action='panel').pack())]])
        if callback.message and isinstance(callback.message, Message):
            await callback.message.edit_text('📁 لا توجد أقسام مسجلة في النظام حتى الآن.', reply_markup=empty_kb)
        return
    text = f'🏛️ <b>قائمة الأقسام الأكاديمية:</b>\n━━━━━━━━━━━━━━━━━━━━━\nإجمالي الأقسام: <b>{len(departments)}</b>\nاضغط على أي قسم لإدارته واستعراض مواده وفهرسته:'
    kb = departments_pagination_keyboard(departments, page=callback_data.page, per_page=8)
    if callback.message and isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(text=text, reply_markup=kb, parse_mode='HTML')
        except TelegramBadRequest as e:
            if 'message is not modified' not in str(e).lower():
                logger.error('Error editing departments list: %s', e)

@router.callback_query(AdminNav.filter(F.action == 'add_dept'))
async def cb_add_dept_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer('ليس لديك صلاحيات المشرف.', show_alert=True)
        return
    await callback.answer()
    await state.set_state(DepartmentStates.entering_name)
    text = '<b>إضافة قسم أكاديمي جديد:</b>\n━━━━━━━━━━━━━━━━━━━━━\nأرسل الآن اسم القسم الجديد:\n<i>(مثال: نظم المعلومات التطبيقية)</i>'
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=cancel_admin_keyboard('depts'), parse_mode='HTML')

@router.message(DepartmentStates.entering_name, F.text)
async def msg_save_dept(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    name = message.text.strip()
    if len(name) < 2 or len(name) > 80:
        await message.answer('⚠️ اسم القسم يجب أن يكون بين 2 و 80 حرفاً. أعد كتابة الاسم:', reply_markup=cancel_admin_keyboard('depts'))
        return
    dept_id = await db.add_department(config.database_path, name)
    await state.clear()
    if not dept_id:
        await message.answer(f"⚠️ تعذر الحفظ: القسم <b>'{html.escape(name)}'</b> مسجل مسبقاً في النظام.", reply_markup=cancel_admin_keyboard('depts'), parse_mode='HTML')
        return
    await log_admin_action(admin_id=message.from_user.id, admin_name=message.from_user.full_name, action_type='إضافة قسم', details=f'إضافة قسم: {name} (ID: {dept_id})')
    try:
        await index_manager.update_department_combined_index(bot, dept_id)
    except Exception as e:
        logger.warning('Dept index update failed after add: %s', e)
    try:
        await main_index_manager.sync_main_index(bot, force_recreate=False)
    except Exception as e:
        logger.warning('Main index sync failed after adding dept: %s', e)
    success_kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='➕ إضافة قسم آخر', callback_data=AdminNav(action='add_dept').pack())], [InlineKeyboardButton(text='🏛️ استعراض الأقسام', callback_data=AdminNav(action='depts').pack())], [InlineKeyboardButton(text='‹ العودة للوحة التحكم', callback_data=AdminNav(action='panel').pack())]])
    await message.answer(text=f"✅ تم إضافة قسم <b>'{html.escape(name)}'</b> بنجاح إلى النظام وتجهيز فهرسه.", reply_markup=success_kb, parse_mode='HTML')

@router.callback_query(AdminNav.filter(F.action == 'dept_info'))
async def cb_dept_info(callback: CallbackQuery, callback_data: AdminNav) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer('ليس لديك صلاحيات المشرف.', show_alert=True)
        return
    await callback.answer()
    dept = await db.get_department_by_id(config.database_path, callback_data.dept_id)
    if not dept:
        await callback.answer('القسم غير موجود أو تم حذفه.', show_alert=True)
        return
    try:
        subjects = await db.get_all_subjects_for_department(config.database_path, dept['id'])
    except Exception:
        subjects = []
    department_ch = getattr(config, 'main_channel_id', '')
    pinned = await is_message_pinned(config.database_path, 'department', dept['id'], department_ch)
    pin_label = '📌 إلغاء تثبيت الفهرس' if pinned else '📌 تثبيت الفهرس بالقناة'
    from bot.services import identity_hub as hub
    theme = hub.effective(await hub.template_for('department', 'department', dept['id']), 'department')
    custom_sym = html.escape(theme.get('symbol') or 'بدون رمز')
    custom_sep = html.escape(theme.get('separator') or 'بدون فاصل')
    text = f"🏛️ <b>تفاصيل قسم: {html.escape(dept['name'])}</b>\n━━━━━━━━━━━━━━━━━━━━━\n• المعرف الرقمي: <code>{dept['id']}</code>\n• عدد المواد المسجلة: <b>{len(subjects)}</b>"
    if is_owner(callback.from_user.id):
        text += f"\n• الرمز المخصص: <code>{custom_sym}</code>\n• الفاصل المخصص: <code>{custom_sep}</code>\n• حالة التثبيت: <b>{('مثبت ✅' if pinned else 'غير مثبت ❌')}</b>"
    text += "\n━━━━━━━━━━━━━━━━━━━━━"
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='📚 استعراض وإدارة مواد القسم', callback_data=AdminNav(action='subjs_in_dept', dept_id=dept['id']).pack())], [InlineKeyboardButton(text='✏️ تعديل اسم القسم', callback_data=AdminNav(action='rename_dept_ask', dept_id=dept['id']).pack())], [InlineKeyboardButton(text='🔄 تحديث رسالة فهرس القسم بالقناة', callback_data=AdminNav(action='sync_dept', dept_id=dept['id']).pack())], [InlineKeyboardButton(text='🗑️ طلب حذف القسم/شامل', callback_data=AdminNav(action='del_dept_ask', dept_id=dept['id']).pack())], [InlineKeyboardButton(text='‹ رجوع لقائمة الأقسام', callback_data=AdminNav(action='depts').pack())]])
    if is_owner(callback.from_user.id):
        kb.inline_keyboard[1:1] = [
            [InlineKeyboardButton(text='🎨 هوية القسم', callback_data=f"ih:dept:{dept['id']}")],
            [InlineKeyboardButton(text='📌 تثبيت فهرس القسم', callback_data=f"ih:pin:department:department:{dept['id']}:1"),
             InlineKeyboardButton(text='إلغاء تثبيته', callback_data=f"ih:pin:department:department:{dept['id']}:0")],
            [InlineKeyboardButton(text='📌 تثبيت فهارس مواده', callback_data=f"ih:pin:subject:department:{dept['id']}:1"),
             InlineKeyboardButton(text='إلغاء تثبيتها', callback_data=f"ih:pin:subject:department:{dept['id']}:0")],
        ]
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode='HTML')


@router.callback_query(AdminNav.filter(F.action == 'rename_dept_ask'))
async def cb_rename_dept_ask(callback: CallbackQuery, callback_data: AdminNav, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        return
    await callback.answer()
    dept = await db.get_department_by_id(config.database_path, callback_data.dept_id)
    if not dept:
        await callback.answer('القسم غير متوفر.')
        return
    await state.update_data(edit_dept_id=dept['id'], old_dept_name=dept['name'])
    await state.set_state(DepartmentStates.renaming_dept)
    text = f"✏️ <b>تعديل اسم قسم: {html.escape(dept['name'])}</b>\n━━━━━━━━━━━━━━━━━━━━━\nأرسل الآن الاسم الجديد للقسم:"
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=cancel_admin_keyboard(f'dept_info'), parse_mode='HTML')

@router.message(DepartmentStates.renaming_dept, F.text)
async def msg_save_rename_dept(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    new_name = message.text.strip()
    if len(new_name) < 2 or len(new_name) > 80:
        await message.answer('⚠️ اسم القسم يجب أن يكون بين 2 و 80 حرفاً. أعد كتابة الاسم:')
        return
    data = await state.get_data()
    dept_id = data['edit_dept_id']
    old_name = data['old_dept_name']
    success = await db.rename_department(config.database_path, dept_id, new_name)
    await state.clear()
    if not success:
        await message.answer(f"⚠️ تعذر تعديل الاسم: قد يكون الاسم <b>'{html.escape(new_name)}'</b> مسجل مسبقاً.", reply_markup=cancel_admin_keyboard('depts'), parse_mode='HTML')
        return
    await log_admin_action(admin_id=message.from_user.id, admin_name=message.from_user.full_name, action_type='تعديل اسم قسم', details=f"تعديل اسم قسم من '{old_name}' إلى '{new_name}' (ID: {dept_id})")
    try:
        await index_manager.update_department_combined_index(bot, dept_id)
    except Exception:
        pass
    try:
        await main_index_manager.sync_main_index(bot, force_recreate=False)
    except Exception:
        pass
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='🏛️ العودة لبطاقة القسم', callback_data=AdminNav(action='dept_info', dept_id=dept_id).pack())], [InlineKeyboardButton(text='‹ رجوع لقائمة الأقسام', callback_data=AdminNav(action='depts').pack())]])
    await message.answer(f"✅ تم تعديل اسم القسم بنجاح إلى: <b>'{html.escape(new_name)}'</b> وتحديث الفهارس.", reply_markup=kb, parse_mode='HTML')

@router.callback_query(AdminNav.filter(F.action == 'toggle_dept_pin'))
async def cb_toggle_dept_pin(callback: CallbackQuery, callback_data: AdminNav, bot: Bot) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        return
    department_ch = getattr(config, 'main_channel_id', '')
    if not department_ch:
        await callback.answer('⚠️ القناة الرئيسية غير محددة في ملف الإعدادات.', show_alert=True)
        return
    dept_id = callback_data.dept_id
    dept_msg_tag = f'dept_{dept_id}'
    idx_rec = await db.get_index_message(config.database_path, dept_msg_tag)
    if not idx_rec or not idx_rec.get('message_id'):
        await callback.answer('⚠️ لا توجد رسالة فهرس منشورة لهذا القسم بعد لتثبيتها.', show_alert=True)
        return
    msg_id = int(idx_rec['message_id'])
    currently_pinned = await is_message_pinned(config.database_path, 'department', dept_id, department_ch)
    try:
        if currently_pinned:
            await bot.unpin_chat_message(chat_id=department_ch, message_id=msg_id)
            await set_message_pinned(config.database_path, 'department', dept_id, department_ch, msg_id, is_pinned=0)
            await callback.answer('تم إلغاء تثبيت فهرس القسم بالقناة.')
        else:
            await bot.pin_chat_message(chat_id=department_ch, message_id=msg_id, disable_notification=True)
            await set_message_pinned(config.database_path, 'department', dept_id, department_ch, msg_id, is_pinned=1)
            await callback.answer('تم تثبيت فهرس القسم بالقناة بنجاح.')
    except Exception as e:
        logger.error('Failed to toggle department pin: %s', e)
        await callback.answer(f'تعذر تبديل التثبيت: {e}', show_alert=True)
    await cb_dept_info(callback, callback_data)

@router.callback_query(AdminNav.filter(F.action == 'sync_dept'))
async def cb_sync_dept_index(callback: CallbackQuery, callback_data: AdminNav, bot: Bot) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        return
    await callback.answer('⏳ جاري تحديث فهرس القسم...')
    try:
        url = await index_manager.update_department_combined_index(bot, callback_data.dept_id)
        if url and isinstance(callback.message, Message):
            await callback.message.answer(f'✅ تم تحديث فهرس القسم بنجاح.\n🔗 الرابط:\n<code>{url}</code>', parse_mode='HTML')
        elif isinstance(callback.message, Message):
            await callback.message.answer('⚠️ تم التحديث ولكن تعذر الحصول على الرابط المباشر.')
    except Exception as e:
        logger.error('Failed to sync dept index: %s', e)
        if isinstance(callback.message, Message):
            await callback.message.answer(f'⚠️ فشل تحديث الفهرس: {e}')

@router.callback_query(AdminNav.filter(F.action == 'del_dept_ask'))
async def cb_del_dept_ask(callback: CallbackQuery, callback_data: AdminNav) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        return
    await callback.answer()
    dept = await db.get_department_by_id(config.database_path, callback_data.dept_id)
    if not dept:
        await callback.answer('القسم غير موجود.')
        return
    if not is_owner(callback.from_user.id):
        request, created = await request_deletion(
            callback.bot,
            request_type='delete_department',
            target_id=int(dept['id']),
            target_label=f"قسم {dept['name']}",
            requested_by=callback.from_user.id,
            requested_name=callback.from_user.full_name,
        )
        status = 'تم رفع طلب الحذف إلى المالك، وسيتم التنفيذ فور الموافقة.' if created else 'يوجد طلب حذف معلّق لهذا القسم بالفعل.'
        if callback.message:
            await callback.message.answer(f"✅ {status}\nرقم الطلب: <code>{request['id']}</code>", parse_mode='HTML')
        return
    text = f"⚠️ <b>تحذير: هل أنت متأكد من حذف قسم '{html.escape(dept['name'])}'؟</b>\n\nسيؤدي حذف القسم إلى مسح كافة مواده ومحاضراته وملفاته المسجلة وقوالبه بشكل نهائي!"
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='🔴 نعم، تأكيد الحذف النهائي', callback_data=AdminNav(action='del_dept_do', dept_id=dept['id']).pack())], [InlineKeyboardButton(text='‹ تراجع', callback_data=AdminNav(action='dept_info', dept_id=dept['id']).pack())]])
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode='HTML')

@router.callback_query(AdminNav.filter(F.action == 'del_dept_do'))
async def cb_del_dept_do(callback: CallbackQuery, callback_data: AdminNav, bot: Bot) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        await callback.answer('التنفيذ متاح للمالك فقط.', show_alert=True)
        return
    dept = await db.get_department_by_id(config.database_path, callback_data.dept_id)
    dept_name = dept['name'] if dept else str(callback_data.dept_id)
    await delete_now(bot, 'delete_department', callback_data.dept_id)
    await callback.answer('تم حذف القسم وكافة متعلقاته بنجاح.')
    await log_admin_action(admin_id=callback.from_user.id, admin_name=callback.from_user.full_name, action_type='حذف قسم', details=f'حذف قسم: {dept_name} (ID: {callback_data.dept_id})')
    departments = await db.get_departments(config.database_path)
    kb = departments_pagination_keyboard(departments, page=1, per_page=8)
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(f"✅ تم حذف قسم <b>'{html.escape(dept_name)}'</b> وجميع متعلقاته بنجاح.", reply_markup=kb, parse_mode='HTML')
