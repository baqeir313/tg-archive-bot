import html
import logging
from typing import Any
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramBadRequest
from config import config, is_admin, is_owner
try:
    from database.connections import get_db
except ImportError:
    from database.db import get_db
try:
    from bot.keyboards.navigation import PubNav, AdminNav, PrefNav, BroadcastNav
except ImportError:
    from aiogram.filters.callback_data import CallbackData

    class PubNav(CallbackData, prefix='pb'):
        action: str
        dept_id: int = 0
        year: int = 0
        course: int = 0
        subject_id: int = 0
        content_kind: str = ''
        item_number: int = 0
        page: int = 1

    class AdminNav(CallbackData, prefix='adm'):
        action: str
        dept_id: int = 0
        year: int = 0
        course: int = 0
        subject_id: int = 0
        lecture_id: int = 0
        page: int = 1

    class PrefNav(CallbackData, prefix='pr'):
        action: str
        dept_id: int = 0
        year: int = 0
        course: int = 0

    class BroadcastNav(CallbackData, prefix='bc'):
        action: str
        target: str = ''
        silent: int = 0
try:
    from bot.keyboards.common import YEAR_LABELS, COURSE_LABELS, KIND_LABELS, KIND_ICONS
except ImportError:
    YEAR_LABELS: dict[int, str] = {1: 'المرحلة الأولى', 2: 'المرحلة الثانية', 3: 'المرحلة الثالثة', 4: 'المرحلة الرابعة'}
    COURSE_LABELS: dict[int, str] = {1: 'الكورس الأول', 2: 'الكورس الثاني'}
    KIND_LABELS: dict[str, str] = {'lecture': 'محاضرة (Lec)', 'lab': 'مختبر (Lab)', 'summary': 'ملخص محاضرة (Lec)', 'lab_summary': 'ملخص مختبر (Lab)', 'guide': 'دليل مادة (Guide)'}
    KIND_ICONS: dict[str, str] = {'lecture': '📘', 'lab': '📗', 'summary': '📝', 'lab_summary': '🧪', 'guide': '📑'}
logger = logging.getLogger(__name__)
router = Router(name='admin_common_router')

def cancel_admin_keyboard(action_tag: str='panel', text: str='❌ إلغاء والعودة', **kwargs: Any) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=text, callback_data=AdminNav(action=action_tag, **kwargs).pack())]])

def admin_panel_keyboard(pending_conflicts: int=0, owner: bool=False):
    from bot.keyboards.admin import admin_panel_keyboard as build
    return build(pending_conflicts, owner=owner)


async def ensure_pref_and_log_tables() -> None:
    async with get_db(config.database_path) as conn:
        await conn.execute("\n            CREATE TABLE IF NOT EXISTS admin_preferences (\n                admin_id INTEGER PRIMARY KEY,\n                department_id INTEGER DEFAULT 0,\n                selected_stages TEXT DEFAULT '',\n                current_course INTEGER DEFAULT 0,\n                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP\n            );\n            ")
        await conn.execute('\n            CREATE TABLE IF NOT EXISTS admin_actions (\n                id INTEGER PRIMARY KEY AUTOINCREMENT,\n                admin_id INTEGER NOT NULL,\n                admin_name TEXT NOT NULL,\n                action_type TEXT NOT NULL,\n                details TEXT NOT NULL,\n                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP\n            );\n            ')
        await conn.commit()

async def get_admin_pref(admin_id: int) -> dict:
    await ensure_pref_and_log_tables()
    async with get_db(config.database_path) as conn:
        async with conn.execute('SELECT department_id, selected_stages, current_course FROM admin_preferences WHERE admin_id = ?;', (admin_id,)) as cur:
            row = await cur.fetchone()
            if row:
                stages_raw = row['selected_stages'] or ''
                stages = [int(x) for x in stages_raw.split(',') if x.strip().isdigit()]
                return {'department_id': row['department_id'] or 0, 'selected_stages': stages, 'current_course': row['current_course'] or 0}
    return {'department_id': 0, 'selected_stages': [], 'current_course': 0}

async def save_admin_pref(admin_id: int, department_id: int, stages: list[int], course: int) -> None:
    await ensure_pref_and_log_tables()
    stages_str = ','.join((str(s) for s in sorted(set(stages))))
    async with get_db(config.database_path) as conn:
        await conn.execute('\n            INSERT INTO admin_preferences (admin_id, department_id, selected_stages, current_course)\n            VALUES (?, ?, ?, ?)\n            ON CONFLICT(admin_id) DO UPDATE SET\n                department_id = excluded.department_id,\n                selected_stages = excluded.selected_stages,\n                current_course = excluded.current_course,\n                updated_at = CURRENT_TIMESTAMP;\n            ', (admin_id, department_id, stages_str, course))
        await conn.commit()

async def log_admin_action(admin_id: int, admin_name: str, action_type: str, details: str) -> None:
    try:
        await ensure_pref_and_log_tables()
        async with get_db(config.database_path) as conn:
            await conn.execute('\n                INSERT INTO admin_actions (admin_id, admin_name, action_type, details)\n                VALUES (?, ?, ?, ?);\n                ', (admin_id, admin_name, action_type, details))
            await conn.commit()
    except Exception as e:
        logger.error('Failed to log admin action: %s', e)

@router.message(Command('cancel'))
async def cmd_cancel_global(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    await state.clear()
    await message.answer(
        '❌ تم إلغاء العملية الجارية والعودة للوحة التحكم.',
        reply_markup=admin_panel_keyboard(owner=is_owner(message.from_user.id)),
    )

@router.callback_query(AdminNav.filter(F.action == 'cancel'))
@router.callback_query(PubNav.filter(F.action == 'cancel'))
@router.callback_query(PrefNav.filter(F.action == 'cancel'))
@router.callback_query(BroadcastNav.filter(F.action == 'cancel'))
@router.callback_query(F.data.in_({'cancel_action', 'cancel'}))
async def cb_cancel_global_flow(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer('ليس لديك صلاحيات المشرف.', show_alert=True)
        return
    await callback.answer('تم الإلغاء.')
    await state.clear()
    if callback.message and isinstance(callback.message, Message):
        try:
            await callback.message.edit_text('❌ تم إلغاء العملية.', reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='‹ العودة للوحة التحكم', callback_data=AdminNav(action='panel').pack())]]))
        except TelegramBadRequest:
            pass

@router.callback_query(AdminNav.filter(F.action == 'close'))
@router.callback_query(F.data.in_({'close_panel', 'adm_close'}))
async def cb_close_admin_panel(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await callback.answer('ليس لديك صلاحيات المشرف.', show_alert=True)
        return
    await state.clear()
    await callback.answer('تم إغلاق لوحة التحكم.')
    if callback.message and isinstance(callback.message, Message):
        try:
            await callback.message.delete()
        except TelegramBadRequest:
            try:
                await callback.message.edit_text('🔒 تم إغلاق لوحة التحكم.')
            except TelegramBadRequest:
                pass
__all__ = ['router', 'PubNav', 'AdminNav', 'PrefNav', 'BroadcastNav', 'YEAR_LABELS', 'COURSE_LABELS', 'KIND_LABELS', 'KIND_ICONS', 'cancel_admin_keyboard', 'admin_panel_keyboard', 'ensure_pref_and_log_tables', 'get_admin_pref', 'save_admin_pref', 'log_admin_action']
