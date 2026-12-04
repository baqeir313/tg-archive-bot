from aiogram.fsm.state import State, StatesGroup

__all__ = [
    "MainIndexStates",
    "MainIndexItemState",
    "MainIndexItemStates",
    "MainIndexThemeStates",
]


class MainIndexStates(StatesGroup):
    waiting_for_title = State()
    waiting_for_item_title = State()
    waiting_for_item_type = State()
    waiting_for_channel_post_options = State()
    waiting_for_channel_post_content = State()
    waiting_for_channel_post_caption = State()
    waiting_for_edit_caption = State()
    waiting_for_caption = State()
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


class MainIndexItemStates(StatesGroup):
    waiting_for_title = State()
    waiting_for_type = State()
    waiting_for_url = State()
    waiting_for_caption = State()
    waiting_for_edit_caption = State()
    waiting_for_style = State()
    waiting_for_link_mode = State()
    waiting_for_content = State()


MainIndexItemState = MainIndexStates


class MainIndexThemeStates(StatesGroup):
    waiting_for_separator = State()
    waiting_for_symbol = State()
    waiting_for_header = State()
    waiting_for_button_text = State()