import math
from typing import Any
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

try:
    from .navigation import PubNav, AdminNav, BroadcastNav
except ImportError:
    try:
        from bot.keyboards.navigation import PubNav, AdminNav, BroadcastNav
    except ImportError:
        from aiogram.filters.callback_data import CallbackData

        class PubNav(CallbackData, prefix="pb"):
            action: str
            dept_id: int = 0
            year: int = 0
            course: int = 0
            subject_id: int = 0
            content_kind: str = ""
            item_number: int = 0
            page: int = 1

        class AdminNav(CallbackData, prefix="adm"):
            action: str
            dept_id: int = 0
            year: int = 0
            course: int = 0
            subject_id: int = 0
            lecture_id: int = 0
            page: int = 1

        class BroadcastNav(CallbackData, prefix="bc"):
            action: str
            target: str = ""
            silent: int = 0

try:
    from .common import YEAR_LABELS, COURSE_LABELS
except ImportError:
    try:
        from bot.keyboards.common import YEAR_LABELS, COURSE_LABELS
    except ImportError:
        YEAR_LABELS: dict[int, str] = {
            1: "المرحلة الأولى",
            2: "المرحلة الثانية",
            3: "المرحلة الثالثة",
            4: "المرحلة الرابعة",
        }
        COURSE_LABELS: dict[int, str] = {
            1: "الكورس الأول",
            2: "الكورس الثاني",
        }


def publish_departments_keyboard(
    departments: list[dict[str, Any]],
    page: int = 1,
    per_page: int = 8,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(departments) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = departments[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for d in current_items:
        buttons.append([
            InlineKeyboardButton(
                text=f"🏛️ {d['name']}",
                callback_data=PubNav(action="dept", dept_id=d["id"]).pack(),
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ السابق",
                    callback_data=PubNav(action="start", page=page - 1).pack(),
                )
            )
        nav_row.append(InlineKeyboardButton(text=f"{page} / {total_pages}", callback_data="noop"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=PubNav(action="start", page=page + 1).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text="إلغاء",
            callback_data=PubNav(action="cancel").pack(),
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def years_keyboard(
    dept_id: int,
    allowed_years: list[int] | None = None,
) -> InlineKeyboardMarkup:
    years_to_show = allowed_years if allowed_years else [1, 2, 3, 4]
    buttons: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []

    for y in years_to_show:
        row.append(
            InlineKeyboardButton(
                text=YEAR_LABELS.get(y, f"المرحلة {y}"),
                callback_data=PubNav(action="year", dept_id=dept_id, year=y).pack(),
            )
        )
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    buttons.append([
        InlineKeyboardButton(
            text="‹ رجوع للأقسام",
            callback_data=PubNav(action="start").pack(),
        )
    ])
    buttons.append([
        InlineKeyboardButton(
            text="إلغاء",
            callback_data=PubNav(action="cancel").pack(),
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def courses_keyboard(dept_id: int, year: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=COURSE_LABELS.get(1, "الكورس الأول"),
                    callback_data=PubNav(
                        action="course", dept_id=dept_id, year=year, course=1
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text=COURSE_LABELS.get(2, "الكورس الثاني"),
                    callback_data=PubNav(
                        action="course", dept_id=dept_id, year=year, course=2
                    ).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="‹ رجوع للمراحل",
                    callback_data=PubNav(action="dept", dept_id=dept_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="إلغاء",
                    callback_data=PubNav(action="cancel").pack(),
                )
            ],
        ]
    )


def subjects_keyboard(
    subjects: list[dict[str, Any]],
    dept_id: int,
    year: int,
    course: int,
    page: int = 1,
    per_page: int = 8,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(subjects) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = subjects[start_idx : start_idx + per_page]

    buttons: list[list[InlineKeyboardButton]] = []
    for s in current_items:
        buttons.append([
            InlineKeyboardButton(
                text=f"📚 {s['name']}",
                callback_data=PubNav(
                    action="subj",
                    dept_id=dept_id,
                    year=year,
                    course=course,
                    subject_id=s["id"],
                ).pack(),
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ السابق",
                    callback_data=PubNav(
                        action="page_subj",
                        dept_id=dept_id,
                        year=year,
                        course=course,
                        page=page - 1,
                    ).pack(),
                )
            )
        nav_row.append(InlineKeyboardButton(text=f"{page} / {total_pages}", callback_data="noop"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="التالي ›",
                    callback_data=PubNav(
                        action="page_subj",
                        dept_id=dept_id,
                        year=year,
                        course=course,
                        page=page + 1,
                    ).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text="➕ إضافة مادة لهذا الكورس",
            callback_data=PubNav(
                action="add_subj_on_fly",
                dept_id=dept_id,
                year=year,
                course=course,
            ).pack(),
        )
    ])
    buttons.append([
        InlineKeyboardButton(
            text="‹ رجوع للكورسات",
            callback_data=PubNav(action="year", dept_id=dept_id, year=year).pack(),
        ),
        InlineKeyboardButton(
            text="إلغاء",
            callback_data=PubNav(action="cancel").pack(),
        ),
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def content_kinds_keyboard(
    dept_id: int, year: int, course: int, subject_id: int
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📘 محاضرة (Lec)",
                    callback_data=PubNav(
                        action="kind", subject_id=subject_id, content_kind="lecture"
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text="📗 مختبر (Lab)",
                    callback_data=PubNav(
                        action="kind", subject_id=subject_id, content_kind="lab"
                    ).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📝 ملخص محاضرة",
                    callback_data=PubNav(
                        action="kind", subject_id=subject_id, content_kind="summary"
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text="🧪 ملخص مختبر",
                    callback_data=PubNav(
                        action="kind", subject_id=subject_id, content_kind="lab_summary"
                    ).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📑 مصدر (Guide)",
                    callback_data=PubNav(
                        action="kind", subject_id=subject_id, content_kind="guide"
                    ).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="‹ رجوع للمواد",
                    callback_data=PubNav(
                        action="back_to_subjs",
                        dept_id=dept_id,
                        year=year,
                        course=course,
                    ).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="إلغاء",
                    callback_data=PubNav(action="cancel").pack(),
                )
            ],
        ]
    )


def number_selection_keyboard(
    suggested_num: int, content_kind: str = "lecture"
) -> InlineKeyboardMarkup:
    kind_title = "Lec" if content_kind == "lecture" else "Lab" if content_kind == "lab" else "ملخص مختبر" if content_kind == "lab_summary" else "ملخص"
    label = f"{kind_title} {suggested_num}" if content_kind != "guide" else str(suggested_num)

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"اعتماد الرقم المقترح ({label})",
                    callback_data=PubNav(action="pick_num", item_number=suggested_num).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="اختيار رقم يدوي (1 - 30)",
                    callback_data=PubNav(action="show_grid").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="إلغاء",
                    callback_data=PubNav(action="cancel").pack(),
                )
            ],
        ]
    )


def numbers_grid_keyboard(max_num: int = 30) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []

    for i in range(1, max_num + 1):
        row.append(
            InlineKeyboardButton(
                text=str(i),
                callback_data=PubNav(action="pick_num", item_number=i).pack(),
            )
        )
        if len(row) == 5:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    buttons.append([
        InlineKeyboardButton(
            text="إلغاء",
            callback_data=PubNav(action="cancel").pack(),
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def duplicate_conflict_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 استبدال وتحديث الملف القديم",
                    callback_data=PubNav(action="confirm_replace").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔢 اختيار رقم آخر",
                    callback_data=PubNav(action="show_grid").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="❌ إلغاء النشر",
                    callback_data=PubNav(action="cancel").pack(),
                )
            ],
        ]
    )


def replace_mode_keyboard(back_callback: str | None = None) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text="🔄 استبدال بنفس الرسالة (حفظ الرابط والترتيب)",
                callback_data=PubNav(action="replace_in_place").pack(),
            )
        ],
        [
            InlineKeyboardButton(
                text="🗑 حذف وإعادة نشر برسالة جديدة",
                callback_data=PubNav(action="replace_repost").pack(),
            )
        ],
    ]
    if back_callback:
        rows.append([InlineKeyboardButton(text="‹ رجوع", callback_data=back_callback)])
    rows.append([InlineKeyboardButton(text="❌ إلغاء", callback_data=PubNav(action="cancel").pack())])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def replace_fallback_repost_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🗑 حذف وإعادة نشر برسالة جديدة",
                    callback_data=PubNav(action="replace_repost").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="❌ إلغاء",
                    callback_data=PubNav(action="cancel").pack(),
                )
            ],
        ]
    )


def confirmation_publish_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔔 نشر مع إشعار",
                    callback_data=PubNav(action="do_publish", item_number=0).pack(),
                ),
                InlineKeyboardButton(
                    text="🔕 نشر صامت",
                    callback_data=PubNav(action="do_publish", item_number=1).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="❌ إلغاء النشر",
                    callback_data=PubNav(action="cancel").pack(),
                )
            ],
        ]
    )


def publish_success_keyboard(post_url: str, subject_index_url: str | None = None) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="🔗 فتح المنشور في القناة", url=post_url)]
    ]
    if subject_index_url:
        buttons.append([InlineKeyboardButton(text="📑 فتح فهرس المادة", url=subject_index_url)])

    buttons.extend([
        [
            InlineKeyboardButton(
                text="🚀 نشر ملف آخر",
                callback_data=PubNav(action="start").pack(),
            )
        ],
        [
            InlineKeyboardButton(
                text="‹ رجوع للوحة التحكم",
                callback_data=AdminNav(action="panel").pack(),
            )
        ],
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def build_broadcast_toggles_keyboard(
    is_silent: bool,
    is_pinned: bool,
    is_forwarded: bool,
    use_forward_mode: bool,
) -> InlineKeyboardMarkup:
    sound_icon = "🔕" if is_silent else "🔔"
    sound_text = "الصوت: صامت" if is_silent else "الصوت: مع إشعار"
    sound_btn = InlineKeyboardButton(
        text=f"{sound_icon} {sound_text}",
        callback_data=BroadcastNav(action="toggle_sound", silent=int(is_silent), target="sound").pack(),
    )

    pin_icon = "📌" if is_pinned else "📍"
    pin_text = "التثبيت: مفعل" if is_pinned else "التثبيت: معطل"
    pin_btn = InlineKeyboardButton(
        text=f"{pin_icon} {pin_text}",
        callback_data=BroadcastNav(action="toggle_pin", silent=0, target="pin").pack(),
    )

    keyboard: list[list[InlineKeyboardButton]] = [
        [sound_btn, pin_btn],
    ]

    if is_forwarded:
        mode_icon = "🔄" if use_forward_mode else "📋"
        mode_text = "النمط: تحويل رسمي" if use_forward_mode else "النمط: نسخ نظيف"
        keyboard.append([
            InlineKeyboardButton(
                text=f"{mode_icon} {mode_text}",
                callback_data=BroadcastNav(action="toggle_mode", silent=0, target="mode").pack(),
            )
        ])

    keyboard.append([
        InlineKeyboardButton(
            text="🚀 إرسال التبليغ للقناة الآن",
            callback_data=BroadcastNav(action="send", silent=int(is_silent), target="send").pack(),
        )
    ])
    keyboard.append([
        InlineKeyboardButton(
            text="❌ إلغاء التبليغ",
            callback_data=BroadcastNav(action="cancel", silent=0, target="cancel").pack(),
        )
    ])

    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def broadcast_decision_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔔 نشر مع إشعار",
                    callback_data=BroadcastNav(action="send", silent=0).pack(),
                ),
                InlineKeyboardButton(
                    text="🔕 نشر صامت",
                    callback_data=BroadcastNav(action="send", silent=1).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="❌ إلغاء التبليغ",
                    callback_data=BroadcastNav(action="cancel").pack(),
                )
            ],
        ]
    )


def broadcast_success_keyboard(post_url: str | None = None) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []

    if post_url:
        buttons.append([
            InlineKeyboardButton(text="🔗 فتح التبليغ في القناة", url=post_url)
        ])

    buttons.extend([
        [
            InlineKeyboardButton(
                text="📢 نشر تبليغ آخر",
                callback_data=AdminNav(action="broadcast").pack(),
            )
        ],
        [
            InlineKeyboardButton(
                text="‹ رجوع للوحة التحكم",
                callback_data=AdminNav(action="panel").pack(),
            )
        ],
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


__all__ = [
    "publish_departments_keyboard",
    "years_keyboard",
    "courses_keyboard",
    "subjects_keyboard",
    "content_kinds_keyboard",
    "number_selection_keyboard",
    "numbers_grid_keyboard",
    "duplicate_conflict_keyboard",
    "replace_mode_keyboard",
    "replace_fallback_repost_keyboard",
    "confirmation_publish_keyboard",
    "publish_success_keyboard",
    "build_broadcast_toggles_keyboard",
    "broadcast_decision_keyboard",
    "broadcast_success_keyboard",
]