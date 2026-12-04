from aiogram.fsm.state import State, StatesGroup

__all__ = [
    "ImportStates",
    "LegacyImportStates",
    "ImportConflictStates",
    "ConflictResolutionStates",
    "BatchImportStates",
]


class ImportStates(StatesGroup):
    """حالات معالج الاستيراد الرئيسي وتجميع الفهارس المتعددة."""
    selecting_department = State()
    selecting_year = State()
    selecting_stage = State()           # بديل متوافق مع المراحل
    selecting_course = State()
    selecting_subject = State()          # متوافق مع التحديد اليدوي للمواد
    selecting_mode = State()             # اختيار النمط (حرفي / ذكي)
    waiting_for_archive_data = State()   # استقبال نصوص وروابط الفهرست
    waiting_for_messages = State()       # سلة تجميع الرسائل المحولة المتعددة
    waiting_for_format_choice = State()
    confirming_import = State()


class LegacyImportStates(StatesGroup):
    """حالات المستورد المباشر للأرشيف وفهارس القنوات."""
    waiting_for_dept = State()
    waiting_for_stage = State()
    waiting_for_course = State()
    waiting_for_text = State()
    waiting_for_messages = State()       # متوافق مع دفعات الرسائل المتعددة
    confirming = State()


class ImportConflictStates(StatesGroup):
    """حالات إدارة وفض تعارضات المحاضرات والأرشيف."""
    reviewing_conflicts = State()
    entering_custom_number = State()
    entering_custom_title = State()
    batch_resolution = State()           # الفض الجماعي
    confirming_action = State()


# لضمان التوافق العكسي مع أي استدعاء قديم باسم ConflictResolutionStates
class ConflictResolutionStates(StatesGroup):
    reviewing_conflicts = State()
    entering_custom_number = State()
    entering_custom_title = State()
    batch_resolution = State()
    confirming_action = State()


class BatchImportStates(StatesGroup):
    """حالات خاصة بالمعالجة الخلفية للحزم الكبيرة."""
    collecting_items = State()
    validating = State()
    processing = State()
    completed = State()