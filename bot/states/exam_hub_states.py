from aiogram.fsm.state import State, StatesGroup


class ExamHubStates(StatesGroup):
    # Legacy / advanced bundle states
    waiting_custom_header = State()
    waiting_schedule_image = State()
    waiting_new_subject_name = State()
    waiting_summary_cover = State()
    waiting_exam_summary = State()
    waiting_individual_summary_file = State()
    waiting_batch_text = State()

    # 4-Step Exam Summaries Wizard states
    wizard_collecting_files = State()
    wizard_waiting_title = State()
    wizard_waiting_publisher = State()

    # Summary Management states (edit / replace)
    manage_edit_title = State()
    manage_edit_publisher = State()
    manage_replace_files = State()


__all__ = ["ExamHubStates"]
