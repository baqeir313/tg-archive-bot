from typing import Any, List, Optional
from aiogram import Router
from aiogram.types import CallbackQuery, Message
from config import is_admin
from . import approvals, broadcasts, captions, common, content_manager, departments, exam_hub, import_conflict, import_handler, lectures, legacy_import, main_index, panel, pinning, preference, publishing, subject, subject_edit, tracking
admin_router = Router(name='admin_master_router')


def _admin_message(event: Message) -> bool:
    if not event.chat or event.chat.type != 'private':
        return False
    if not event.from_user or not is_admin(event.from_user.id):
        return False
    # Public commands must reach student_router even during an admin FSM flow.
    parts = (event.text or '').split(maxsplit=1)
    command = parts[0].split('@', 1)[0].lower() if parts else ''
    return command not in {'/student', '/browse', '/settings'}


def _admin_callback(event: CallbackQuery) -> bool:
    return (
        bool(event.from_user)
        and is_admin(event.from_user.id)
        and not (event.data or '').startswith(('std:', 'cr:'))
    )


admin_router.message.filter(_admin_message)
admin_router.callback_query.filter(_admin_callback)
modules = [common, approvals, panel, exam_hub, import_handler, captions, content_manager, preference, subject, subject_edit, departments, lectures, publishing, pinning, main_index, import_conflict, legacy_import, broadcasts, tracking]
for mod in modules:
    mod_name = mod.__name__.split('.')[-1]
    r = getattr(mod, 'router', None) or getattr(mod, f'{mod_name}_router', None) or getattr(mod, 'admin_router', None)
    if isinstance(r, Router):
        admin_router.include_router(r)
router = admin_router
__all__ = ['admin_router', 'router']
