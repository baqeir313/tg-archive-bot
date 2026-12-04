import html
import logging
from pathlib import Path
from typing import Any
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message
from config import config, is_admin, is_owner
from database import db
try:
    from bot.keyboards import AdminNav, PubNav, cancel_admin_keyboard
except ImportError:
    from bot.keyboards.common import cancel_admin_keyboard
    from bot.keyboards.navigation import AdminNav, PubNav
try:
    from bot.keyboards.tracking import audit_log_keyboard, bot_usage_keyboard
except ImportError:

    def audit_log_keyboard(page: int=1, total_pages: int=1) -> InlineKeyboardMarkup:
        return cancel_admin_keyboard('panel')

    def bot_usage_keyboard(page: int=1, total_pages: int=1) -> InlineKeyboardMarkup:
        return cancel_admin_keyboard('panel')
try:
    from bot.services.tracking_services import get_admin_actions, get_bot_usage_log, log_admin_action, notify_super_admin_entry, render_admin_actions_text, render_bot_usage_text
except ImportError:

    async def log_admin_action(*args, **kwargs) -> None:
        pass

    async def notify_super_admin_entry(*args, **kwargs) -> None:
        pass

    async def get_admin_actions(*args, **kwargs):
        return None

    async def get_bot_usage_log(*args, **kwargs):
        return None

    def render_admin_actions_text(*args, **kwargs) -> str:
        return 'سجل العمليات الإدارية فارغ حالياً.'

    def render_bot_usage_text(*args, **kwargs) -> str:
        return 'سجل استخدام البوت فارغ حالياً.'
logger = logging.getLogger(__name__)
router = Router(name='admin_panel_router')

async def get_safe_pending_conflicts_count(admin_id: int) -> int:
    """استعلام آمن لعدد التعارضات المعلقة دون التسبب بأي استثناءات."""
    try:
        from database.import_conflicts import count_pending_conflicts
        return await count_pending_conflicts(config.database_path, admin_id)
    except Exception:
        pass
    try:
        if hasattr(db, 'get_pending_conflicts'):
            conflicts = await db.get_pending_conflicts(config.database_path, admin_id)
            return len(conflicts)
    except Exception:
        pass
    try:
        async with db.get_db(config.database_path) as conn:
            async with conn.execute("SELECT COUNT(*) as cnt FROM import_conflicts WHERE admin_id = ? AND status = 'pending';", (admin_id,)) as cur:
                row = await cur.fetchone()
                return int(row['cnt']) if row and row['cnt'] is not None else 0
    except Exception:
        pass
    return 0

def default_admin_panel_keyboard(pending_conflicts: int=0, owner: bool=False):
    from bot.keyboards.admin import admin_panel_keyboard
    return admin_panel_keyboard(pending_conflicts, owner=owner)


async def build_dynamic_panel_keyboard(admin_id: int) -> InlineKeyboardMarkup:
    pending_count = await get_safe_pending_conflicts_count(admin_id)
    try:
        import inspect
        from bot.keyboards.admin import admin_panel_keyboard
        sig = inspect.signature(admin_panel_keyboard)
        if 'pending_conflicts' in sig.parameters:
            return admin_panel_keyboard(pending_conflicts=pending_count, owner=is_owner(admin_id))
        kb = admin_panel_keyboard()
        if pending_count > 0:
            conflict_btn = InlineKeyboardButton(text=f'⚠️ فض تعارضات الاستيراد ({pending_count})', callback_data=AdminNav(action='conflicts_queue').pack())
            new_rows = [[conflict_btn]] + list(kb.inline_keyboard)
            return InlineKeyboardMarkup(inline_keyboard=new_rows)
        return kb
    except Exception:
        return default_admin_panel_keyboard(
            pending_conflicts=pending_count,
            owner=is_owner(admin_id),
        )

def get_panel_text(pending_conflicts: int=0) -> str:
    base = '👑 <b>لوحة تحكم المشرف — نظام الفهرسة وإدارة القنوات</b>\n━━━━━━━━━━━━━━━━━━━━━\n'
    if pending_conflicts > 0:
        base += f'⚠️ <b>تنبيه:</b> يوجد <b>{pending_conflicts}</b> تعارضات استيراد معلقة بحاجة للحل!\n━━━━━━━━━━━━━━━━━━━━━\n'
    base += 'مرحباً بك، اختر العملية المطلوبة من القائمة أدناه:'
    return base

@router.message(Command('start'), F.chat.type == 'private')
async def cmd_start(message: Message, state: FSMContext, bot: Bot) -> None:
    user = message.from_user
    if not user or not is_admin(user.id):
        return
    await state.clear()
    await log_admin_action(admin_id=user.id, admin_name=user.full_name, action_type='دخول المشرف', details='فتح البوت عبر أمر /start')
    try:
        await notify_super_admin_entry(bot, user.id, user.full_name, user.username)
    except Exception:
        pass
    pending_count = await get_safe_pending_conflicts_count(user.id)
    markup = await build_dynamic_panel_keyboard(user.id)
    await message.answer(text=get_panel_text(pending_count), reply_markup=markup, parse_mode='HTML')

@router.message(Command('admin', 'panel'))
async def cmd_admin_panel(message: Message, state: FSMContext) -> None:
    user = message.from_user
    if not user or not is_admin(user.id):
        return
    await state.clear()
    pending_count = await get_safe_pending_conflicts_count(user.id)
    markup = await build_dynamic_panel_keyboard(user.id)
    await message.answer(text=get_panel_text(pending_count), reply_markup=markup, parse_mode='HTML')

@router.callback_query(AdminNav.filter(F.action.in_({'panel', 'back_to_panel'})))
@router.callback_query(F.data.in_({'adm_back_to_panel', 'panel'}))
async def cb_back_to_panel(callback: CallbackQuery, state: FSMContext) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        await callback.answer('ليس لديك صلاحيات المشرف.', show_alert=True)
        return
    await callback.answer()
    await state.clear()
    if callback.message and isinstance(callback.message, Message):
        pending_count = await get_safe_pending_conflicts_count(user.id)
        markup = await build_dynamic_panel_keyboard(user.id)
        try:
            await callback.message.edit_text(text=get_panel_text(pending_count), reply_markup=markup, parse_mode='HTML')
        except TelegramBadRequest as e:
            if 'message is not modified' not in str(e).lower():
                logger.error('Failed to edit message to panel: %s', e)

@router.callback_query(AdminNav.filter(F.action.in_({'import_archive', 'import'})))
@router.callback_query(F.data.in_({'adm_import_archive', 'import_archive', 'admin_import', 'admin:import', 'panel:import', 'legacy_import'}))
async def cb_panel_import_archive(callback: CallbackQuery, state: FSMContext) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        await callback.answer('ليس لديك صلاحيات المشرف.', show_alert=True)
        return
    await callback.answer()
    try:
        from bot.handlers.admin.legacy_import import start_legacy_import_flow
        await start_legacy_import_flow(callback, state)
        return
    except (ImportError, AttributeError):
        pass
    try:
        from bot.handlers.admin.import_handler import cb_import_select_dept, ImportStates
        departments = await db.get_departments(config.database_path)
        from bot.handlers.admin.import_handler import import_departments_keyboard
        await state.set_state(ImportStates.selecting_department)
        if callback.message and isinstance(callback.message, Message):
            await callback.message.edit_text('📥 <b>استيراد الأرشيف الأكاديمي:</b>\nاختر القسم التابع له الأرشيف:', reply_markup=import_departments_keyboard(departments), parse_mode='HTML')
        return
    except Exception as e:
        logger.error('Failed to route to import flow: %s', e)
        if callback.message and isinstance(callback.message, Message):
            await callback.message.answer(f'❌ تعذر فتح نافذة الاستيراد: {e}')

@router.callback_query(AdminNav.filter(F.action.in_({'backup', 'backup_db'})))
@router.callback_query(F.data.in_({'adm_backup_db', 'backup_db'}))
async def cb_backup_database(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await callback.answer('⏳ جاري استخراج النسخة الاحتياطية...')
    db_path = Path(config.database_path)
    if not db_path.exists():
        if callback.message and isinstance(callback.message, Message):
            await callback.message.answer('⚠️ ملف قاعدة البيانات غير موجود على هذا المسار حالياً.')
        return
    try:
        async with db.get_db(config.database_path) as conn:
            await conn.execute('PRAGMA wal_checkpoint(TRUNCATE);')
    except Exception:
        pass
    try:
        db_file = FSInputFile(str(db_path), filename='college_archive_backup.db')
        if callback.message and isinstance(callback.message, Message):
            await callback.message.answer_document(document=db_file, caption='💾 <b>نسخة احتياطية فورية لقاعدة البيانات (SQLite)</b>\n━━━━━━━━━━━━━━━━━━━━━\nتحتوي على كافة الأقسام، المواد، المحاضرات، القوالب، وسجلات المشرفين.', parse_mode='HTML')
    except Exception as e:
        logger.error('Failed to backup database: %s', e)
        if callback.message and isinstance(callback.message, Message):
            await callback.message.answer(f'❌ تعذر استخراج النسخة الاحتياطية: {e}')

@router.callback_query(AdminNav.filter(F.action == 'stats'))
@router.callback_query(F.data == 'adm_stats')
async def cb_show_stats(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        await callback.answer('ليس لديك صلاحيات المشرف.', show_alert=True)
        return
    await callback.answer()
    stats = await db.get_system_stats(config.database_path)
    main_items = []
    try:
        main_items = await db.get_main_index_items(config.database_path, only_active=False)
    except Exception:
        pass
    main_ch = getattr(config, 'main_channel_id', 'غير محدد')
    index_ch = getattr(config, 'index_channel_id', 'غير محدد')
    text = f"📊 <b>إحصائيات النظام والقنوات:</b>\n━━━━━━━━━━━━━━━━━━━━━\n• عدد الأقسام المسجلة: <b>{stats.get('departments', 0)}</b>\n• عدد المواد الدراسية: <b>{stats.get('subjects', 0)}</b>\n• إجمالي المحاضرات والملفات: <b>{stats.get('lectures', 0)}</b>\n• بنود الفهرست العام: <b>{len(main_items)}</b>\n━━━━━━━━━━━━━━━━━━━━━\n📢 القناة الرئيسية للنشر:\n<code>{html.escape(str(main_ch))}</code>\n\n📑 قناة الفهارس الأكاديمية:\n<code>{html.escape(str(index_ch))}</code>\n━━━━━━━━━━━━━━━━━━━━━"
    if callback.message and isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=cancel_admin_keyboard('panel'), parse_mode='HTML')

@router.callback_query(AdminNav.filter(F.action == 'audit_log'))
@router.callback_query(F.data == 'adm_audit_log')
async def cb_show_audit_log(callback: CallbackQuery, **kwargs: Any) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        await callback.answer('ليس لديك صلاحية.', show_alert=True)
        return
    await callback.answer()
    cb_data = kwargs.get('callback_data')
    page = getattr(cb_data, 'page', 1) if cb_data else 1
    res = await get_admin_actions(page=page, per_page=8)
    if not res:
        if callback.message and isinstance(callback.message, Message):
            await callback.message.edit_text('<i>سجل العمليات الإدارية غير متوفر حالياً.</i>', reply_markup=cancel_admin_keyboard('panel'), parse_mode='HTML')
        return
    text = render_admin_actions_text(res)
    cur_page = getattr(res, 'current_page', 1) if hasattr(res, 'current_page') else 1
    tot_pages = getattr(res, 'total_pages', 1) if hasattr(res, 'total_pages') else 1
    kb = audit_log_keyboard(page=cur_page, total_pages=tot_pages)
    if callback.message and isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(text=text, reply_markup=kb, parse_mode='HTML')
        except TelegramBadRequest as e:
            if 'message is not modified' not in str(e).lower():
                logger.error('Failed to render audit log: %s', e)

@router.callback_query(AdminNav.filter(F.action == 'bot_usage'))
@router.callback_query(F.data == 'adm_bot_usage')
async def cb_show_bot_usage(callback: CallbackQuery, **kwargs: Any) -> None:
    user = callback.from_user
    if not user or not is_owner(user.id):
        await callback.answer('ليس لديك صلاحية.', show_alert=True)
        return
    await callback.answer()
    cb_data = kwargs.get('callback_data')
    page = getattr(cb_data, 'page', 1) if cb_data else 1
    res = await get_bot_usage_log(page=page, per_page=8)
    if not res:
        if callback.message and isinstance(callback.message, Message):
            await callback.message.edit_text('<i>سجل استخدام البوت غير متوفر حالياً.</i>', reply_markup=cancel_admin_keyboard('panel'), parse_mode='HTML')
        return
    text = render_bot_usage_text(res)
    cur_page = getattr(res, 'current_page', 1) if hasattr(res, 'current_page') else 1
    tot_pages = getattr(res, 'total_pages', 1) if hasattr(res, 'total_pages') else 1
    kb = bot_usage_keyboard(page=cur_page, total_pages=tot_pages)
    if callback.message and isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(text=text, reply_markup=kb, parse_mode='HTML')
        except TelegramBadRequest as e:
            if 'message is not modified' not in str(e).lower():
                logger.error('Failed to render bot usage log: %s', e)

@router.callback_query(AdminNav.filter(F.action == 'close'))
@router.callback_query(F.data == 'adm_close')
async def cb_close_panel(callback: CallbackQuery, state: FSMContext) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        await callback.answer('ليس لديك صلاحية.', show_alert=True)
        return
    await callback.answer()
    await state.clear()
    if callback.message and isinstance(callback.message, Message):
        try:
            await callback.message.delete()
        except TelegramBadRequest:
            try:
                await callback.message.edit_text('🔒 تم إغلاق لوحة التحكم بنجاح.')
            except TelegramBadRequest:
                pass
