from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from .student import StudentNav
try:
    from .navigation import AdminNav, PubNav
except ImportError:
    try:
        from bot.keyboards.navigation import AdminNav, PubNav
    except ImportError:
        from aiogram.filters.callback_data import CallbackData

        class AdminNav(CallbackData, prefix='adm'):
            action: str
            dept_id: int = 0
            year: int = 0
            course: int = 0
            subject_id: int = 0
            lecture_id: int = 0
            page: int = 1

        class PubNav(CallbackData, prefix='pb'):
            action: str
            dept_id: int = 0
            year: int = 0
            course: int = 0
            subject_id: int = 0
            content_kind: str = ''
            item_number: int = 0
            page: int = 1
try:
    from .common import back_to_panel_button
except ImportError:
    try:
        from bot.keyboards.common import back_to_panel_button
    except ImportError:

        def back_to_panel_button(text: str='‹ رجوع للوحة التحكم') -> InlineKeyboardButton:
            return InlineKeyboardButton(text=text, callback_data=AdminNav(action='panel').pack())

def admin_panel_keyboard(pending_conflicts: int=0, owner: bool=False) -> InlineKeyboardMarkup:
    rows = []
    if pending_conflicts > 0:
        rows.append([InlineKeyboardButton(text=f'⚠️ فض تعارضات الاستيراد ({pending_conflicts})', callback_data=AdminNav(action='conflicts_queue').pack())])
    rows.extend([[InlineKeyboardButton(text='🚀 نشر ملف جديد', callback_data=PubNav(action='start').pack()), InlineKeyboardButton(text='📢 نشر تبليغ للقناة', callback_data=AdminNav(action='broadcast').pack())], [InlineKeyboardButton(text='🎓 حزم وبنك الملخصات والامتحانات', callback_data=AdminNav(action='exam_hub').pack())], [InlineKeyboardButton(text='🏛️ إدارة الأقسام', callback_data=AdminNav(action='depts').pack()), InlineKeyboardButton(text='📚 إدارة المواد الدراسية', callback_data=AdminNav(action='subjs').pack())], [InlineKeyboardButton(text='📥 استيراد أرشيف سابق', callback_data=AdminNav(action='import_archive').pack())]])
    if owner:
        rows.extend([[InlineKeyboardButton(text='⚙️ تفضيلات النشر', callback_data=AdminNav(action='pref').pack())], [InlineKeyboardButton(text='🎨 مركز الهوية وإدارة المحتوى', callback_data=AdminNav(action='content_mgr').pack())], [InlineKeyboardButton(text='📋 إدارة الفهرست الرئيسي للقناة', callback_data=AdminNav(action='main_index').pack())], [InlineKeyboardButton(text='💾 نسخة احتياطية للقاعدة', callback_data=AdminNav(action='backup').pack()), InlineKeyboardButton(text='📊 الإحصائيات', callback_data=AdminNav(action='stats').pack())], [InlineKeyboardButton(text='📝 سجل العمليات', callback_data=AdminNav(action='audit_log').pack()), InlineKeyboardButton(text='👥 تتبع استخدام البوت', callback_data=AdminNav(action='bot_usage').pack())]])
    rows.append([InlineKeyboardButton(text='🎓 واجهة تصفح الطلاب', callback_data=StudentNav(action='home').pack())])
    rows.append([InlineKeyboardButton(text='❌ إغلاق اللوحة', callback_data=AdminNav(action='close').pack())])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def main_index_hub_keyboard(index_url: str | None=None) -> InlineKeyboardMarkup:
    buttons = [[InlineKeyboardButton(text='👁️ معاينة الفهرست العام', callback_data='midx_preview'), InlineKeyboardButton(text='🔄 نشر / تحديث بالقناة', callback_data='midx_sync')], [InlineKeyboardButton(text='➕ إضافة بند جديد للفهرست', callback_data='midx_add_item')], [InlineKeyboardButton(text='📑 استعراض وإدارة البنود الحالية', callback_data='midx_list_items')]]
    if index_url:
        buttons.append([InlineKeyboardButton(text='🔗 فتح الفهرست في القناة', url=index_url)])
    buttons.append([back_to_panel_button()])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def main_index_success_keyboard(post_url: str | None=None) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    if post_url:
        buttons.append([InlineKeyboardButton(text='🔗 فتح المنشور في القناة', url=post_url)])
    buttons.extend([[InlineKeyboardButton(text='➕ إضافة بند آخر', callback_data='midx_add_item')], [InlineKeyboardButton(text='📋 إدارة الفهرست الرئيسي', callback_data=AdminNav(action='main_index').pack())], [back_to_panel_button()]])
    return InlineKeyboardMarkup(inline_keyboard=buttons)
__all__ = ['admin_panel_keyboard', 'main_index_hub_keyboard', 'main_index_success_keyboard']
