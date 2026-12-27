from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from bot.keyboards.navigation import AdminNav
from bot.services.exam_hub import course_label, short_exam_label, year_label

class ExamHubNav(CallbackData, prefix="eh"):
    action: str
    bundle_id: int = 0
    dept_id: int = 0
    year: int = 0
    course: int = 0
    subject_id: int = 0
    exam_type: str = "x"
    page: int = 0

def _callback(action: str, **kwargs) -> str:
    values = {
        "action": str(action or "noop"),
        "bundle_id": int(kwargs.get("bundle_id") or 0),
        "dept_id": int(kwargs.get("dept_id") or 0),
        "year": int(kwargs.get("year") or 0),
        "course": int(kwargs.get("course") or 0),
        "subject_id": int(kwargs.get("subject_id") or 0),
        "exam_type": str(kwargs.get("exam_type") or "x"),
        "page": int(kwargs.get("page") or 0),
    }
    return ExamHubNav(**values).pack()

def hub_home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 نشر ملخص جديد", callback_data="ehw:start")],
        [InlineKeyboardButton(text="📂 إدارة الملخصات (تعديل / استبدال / حذف)", callback_data="ehm:menu")],
        [InlineKeyboardButton(text="⚙️ أدوات متقدمة (الحزم والفهارس)", callback_data=_callback("adv"))],
        [InlineKeyboardButton(text="‹ الرجوع إلى لوحة التحكم", callback_data=AdminNav(action="panel").pack())],
    ])

def advanced_tools_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ إنشاء حزمة ملخصات جديدة (التميز / الذكاء)", callback_data=_callback("new"))],
        [InlineKeyboardButton(text="📦 إدارة الحزم وإضافة المواد والملخصات", callback_data=_callback("list"))],
        [InlineKeyboardButton(text="📂 بنك الملخصات (الموحد للكليتين)", callback_data="eh_bank:menu")],
        [InlineKeyboardButton(text="🗑️ حذف حزمة أو ملخص نهائياً", callback_data=_callback("del_hub"))],
        [InlineKeyboardButton(text="‹ رجوع لإدارة الملخصات", callback_data=_callback("home"))],
    ])

def exam_type_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🟢 ميد (Mid)", callback_data=_callback("new_exam", exam_type="mid")),
            InlineKeyboardButton(text="🔴 فاينل (Final)", callback_data=_callback("new_exam", exam_type="final")),
        ],
        [
            InlineKeyboardButton(text="🟣 كويز (Quiz)", callback_data=_callback("new_exam", exam_type="quiz")),
            InlineKeyboardButton(text="🔵 مراجعة (Review)", callback_data=_callback("new_exam", exam_type="review")),
        ],
        [InlineKeyboardButton(text="‹ رجوع", callback_data=_callback("new"))],
    ])

def years_keyboard(years: list[int], action: str, dept_id: int = 0, exam_type: str = "x") -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text=year_label(1), callback_data=_callback(action, year=1, exam_type=exam_type)),
            InlineKeyboardButton(text=year_label(2), callback_data=_callback(action, year=2, exam_type=exam_type)),
        ],
        [
            InlineKeyboardButton(text=year_label(3), callback_data=_callback(action, year=3, exam_type=exam_type)),
            InlineKeyboardButton(text=year_label(4), callback_data=_callback(action, year=4, exam_type=exam_type)),
        ],
        [InlineKeyboardButton(text="‹ رجوع", callback_data=_callback("home"))],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)

def courses_keyboard(courses: list[int], action: str, dept_id: int = 0, year: int = 1, exam_type: str = "x") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=course_label(1), callback_data=_callback(action, year=year, course=1, exam_type=exam_type)),
            InlineKeyboardButton(text=course_label(2), callback_data=_callback(action, year=year, course=2, exam_type=exam_type)),
        ],
        [InlineKeyboardButton(text="‹ رجوع", callback_data=_callback("home"))],
    ])

def bundles_keyboard(bundles: list[dict], select_action: str = "bundle") -> InlineKeyboardMarkup:
    rows = []
    for b in bundles:
        short = short_exam_label(str(b.get("exam_type") or "mid"))
        col = b.get("department_name") or "الكلية"
        pub = "✅" if int(b.get("schedule_message_id") or 0) > 0 else "📝"
        lbl = f"{pub} {col} | ملخصات {short} | {year_label(int(b['academic_year']))} ({course_label(int(b['course']))})"
        rows.append([InlineKeyboardButton(text=lbl, callback_data=_callback(select_action, bundle_id=int(b["id"])))])
    rows.append([InlineKeyboardButton(text="➕ إنشاء حزمة جديدة", callback_data=_callback("new"))])
    rows.append([InlineKeyboardButton(text="‹ رجوع", callback_data=_callback("home"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def bundle_menu_keyboard(bundle: dict) -> InlineKeyboardMarkup:
    bundle_id = int(bundle["id"])
    is_published = int(bundle.get("schedule_message_id") or 0) > 0
    has_photo = bool(str(bundle.get("schedule_file_id") or "").strip())
    rows = [
        [InlineKeyboardButton(text="🔄 تحديث رسالة الحزمة بالقناة الآن" if is_published else "🚀 اعتماد ونشر الحزمة في القناة الآن", callback_data=_callback("sync", bundle_id=bundle_id))],
        [InlineKeyboardButton(text="👁️ معاينة شكل الرسالة قبل النشر", callback_data=_callback("preview", bundle_id=bundle_id))],
        [InlineKeyboardButton(text="➕ إضافة مادة / نشر ملخص في الحزمة", callback_data=_callback("add_bundle", bundle_id=bundle_id))],
        [InlineKeyboardButton(text="🖼️ تغيير صورة جدول الامتحان" if has_photo else "🖼️ إرفاق صورة جدول الامتحان للحزمة", callback_data=_callback("replace", bundle_id=bundle_id))],
        [InlineKeyboardButton(text="📋 إدارة / حذف المواد المضافة بالحزمة", callback_data=_callback("del_sum_list", bundle_id=bundle_id))],
    ]
    post_url = str(bundle.get("post_url") or "").strip()
    if post_url.startswith(("https://", "http://")):
        rows.append([InlineKeyboardButton(text="🔗 فتح رسالة الحزمة في القناة", url=post_url)])
    rows.extend([
        [InlineKeyboardButton(text="🗑️ حذف الحزمة نهائياً من القناة والنظام", callback_data=_callback("del_bundle_ask", bundle_id=bundle_id))],
        [InlineKeyboardButton(text="‹ قائمة الحزم", callback_data=_callback("list")), InlineKeyboardButton(text="🏠 الرئيسية", callback_data=_callback("home"))],
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def back_home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="‹ إلغاء والعودة", callback_data=_callback("home"))]])
