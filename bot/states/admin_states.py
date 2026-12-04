from aiogram.fsm.state import State, StatesGroup

__all__ = [
    "PublishStates",
    "AddDepartmentState",
    "AddSubjectState",
    "RenameSubjectState",
    "ContentManagerStates",
    "EditLectureState",
    "BroadcastState",
    "BroadcastStates",
    "MainIndexStates",
    "MainIndexItemState",
    "VisualIdentityStates",
    "ImportStates",
    "LegacyImportStates",
    "CaptionStates",
    "BulkActionStates",
]


class PublishStates(StatesGroup):
    waiting_for_file = State()
    selecting_department = State()
    selecting_year = State()
    selecting_course = State()
    selecting_subject = State()
    adding_subject_on_fly = State()
    selecting_content_kind = State()
    selecting_number = State()
    handling_duplicate = State()
    confirming_publish = State()


class AddDepartmentState(StatesGroup):
    entering_name = State()
    renaming_name = State()


class AddSubjectState(StatesGroup):
    selecting_department = State()
    selecting_year = State()
    selecting_course = State()
    entering_name = State()
    renaming_name = State()


class RenameSubjectState(StatesGroup):
    entering_new_name = State()


class ContentManagerStates(StatesGroup):
    waiting_for_separator = State()
    waiting_for_symbol = State()
    waiting_for_button_text = State()
    waiting_for_header_text = State()
    waiting_for_custom_note = State()
    waiting_for_item_new_num = State()
    waiting_for_caption_template = State()


class EditLectureState(StatesGroup):
    entering_new_num = State()
    entering_new_title = State()
    entering_custom_symbol = State()
    selecting_symbol_scope = State()
    waiting_for_replacement_file = State()


class BroadcastState(StatesGroup):
    waiting_for_content = State()
    confirming_broadcast = State()
    confirm_publish = State()


BroadcastStates = BroadcastState


class MainIndexStates(StatesGroup):
    waiting_for_title = State()
    waiting_for_item_title = State()
    waiting_for_item_type = State()
    waiting_for_channel_post_options = State()
    waiting_for_channel_post_content = State()
    waiting_for_url = State()
    waiting_for_external_url = State()
    waiting_for_text_style = State()
    waiting_for_link_mode = State()
    waiting_for_theme_separator = State()
    waiting_for_theme_symbol = State()
    waiting_for_theme_header = State()
    waiting_for_theme_btn = State()
    waiting_for_position = State()
    waiting_for_content = State()


MainIndexItemState = MainIndexStates


class VisualIdentityStates(StatesGroup):
    entering_custom_separator = State()
    entering_custom_symbol = State()
    entering_preset_name = State()
    entering_button_label = State()


class ImportStates(StatesGroup):
    selecting_department = State()
    selecting_year = State()
    selecting_course = State()
    selecting_subject = State()
    waiting_for_archive_data = State()


class LegacyImportStates(StatesGroup):
    waiting_for_dept = State()
    waiting_for_stage = State()
    waiting_for_course = State()
    waiting_for_text = State()


class CaptionStates(StatesGroup):
    entering_global_template = State()
    entering_entity_template = State()
    entering_extra_footer = State()


class BulkActionStates(StatesGroup):
    selecting_depts = State()
    selecting_subjs = State()
    entering_bulk_symbol = State()
    entering_bulk_separator = State()