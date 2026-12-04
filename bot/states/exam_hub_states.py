from aiogram.fsm.state import State, StatesGroup

class ExamHubStates(StatesGroup):
    waiting_custom_header = State()
    waiting_schedule_image = State()
    waiting_new_subject_name = State()
    waiting_summary_cover = State()
    waiting_exam_summary = State()
    waiting_individual_summary_file = State()
    waiting_batch_text = State()

__all__ = ["ExamHubStates"]
