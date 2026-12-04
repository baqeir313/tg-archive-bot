from aiogram.fsm.state import State, StatesGroup

__all__ = [
    "VisualIdentityStates",
    "VisualIdentityState",
    "ThemePresetStates",
    "CustomAssetStates",
]


class VisualIdentityStates(StatesGroup):
    entering_custom_separator = State()
    entering_custom_symbol = State()
    entering_preset_name = State()
    entering_button_label = State()
    entering_header = State()
    entering_footer = State()
    selecting_text_style = State()
    selecting_link_mode = State()


VisualIdentityState = VisualIdentityStates


class ThemePresetStates(StatesGroup):
    entering_name = State()
    confirming_apply = State()
    confirming_delete = State()


class CustomAssetStates(StatesGroup):
    waiting_for_separator = State()
    waiting_for_symbol = State()
    waiting_for_label = State()