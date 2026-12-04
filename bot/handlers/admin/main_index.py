import asyncio
import html
import logging
from collections import defaultdict

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import config, is_owner
from database.pinning import is_message_pinned, set_message_pinned
from bot.keyboards.navigation import AdminNav
from bot.services import main_index_manager as manager
from bot.services.index_renderer import STYLES, valid_url
from bot.utils.telegram import build_post_url


logger = logging.getLogger(__name__)
router = Router(name="admin_main_index_router")

_user_locks = defaultdict(asyncio.Lock)

THEME_FIELDS = {
    "sep": "separator",
    "sym": "symbol",
    "hdr": "header_text",
    "btn": "button_text",
}

FIELD_LABELS = {
    "separator": "الفاصل",
    "symbol": "الرمز",
    "header_text": "الترويسة",
    "button_text": "نص الرابط",
}

STYLE_LABELS = {
    "normal": "عادي",
    "bold": "عريض",
    "italic": "مائل",
    "underline": "تحته خط",
    "spoiler": "مفسد",
    "quote": "اقتباس",
}


class MainIndexStates(StatesGroup):
    theme = State()
    title = State()
    item_type = State()
    post_options = State()
    post_content = State()
    url = State()
    caption = State()
    style = State()
    link = State()
    edit_caption = State()


def keyboard(rows):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=label, callback_data=data)
                for label, data in row
            ]
            for row in rows
        ]
    )


def back(target="midx_hub"):
    return keyboard([[("رجوع / إلغاء", target)]])


async def show(event, text, markup=None):
    message = event.message if isinstance(event, CallbackQuery) else event

    if not isinstance(message, Message):
        return

    if isinstance(event, CallbackQuery):
        try:
            await message.edit_text(
                text,
                reply_markup=markup,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        except TelegramBadRequest as error:
            if "message is not modified" not in str(error).lower():
                raise
    else:
        await message.answer(
            text,
            reply_markup=markup,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )


class MainIndexGuard(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if not event.from_user or not is_owner(event.from_user.id):
            if isinstance(event, CallbackQuery):
                await event.answer(
                    "هذه اللوحة متاحة للمالك فقط.",
                    show_alert=True,
                )
            return

        if isinstance(event, CallbackQuery):
            await event.answer()

        async with _user_locks[event.from_user.id]:
            try:
                return await handler(event, data)
            except Exception as error:
                logger.exception("Main index operation failed")

                message = (
                    event.message
                    if isinstance(event, CallbackQuery)
                    else event
                )

                if isinstance(message, Message):
                    await message.answer(
                        "تعذر إكمال العملية:\n"
                        + html.escape(str(error)[:700]),
                        reply_markup=back(),
                        parse_mode="HTML",
                    )


router.message.middleware(MainIndexGuard())
router.callback_query.middleware(MainIndexGuard())


async def sync_note(bot):
    try:
        url = await manager.sync_main_index(bot)

        if url:
            return "تم الحفظ وتحديث الفهرست في القناة."

        return (
            "تم الحفظ. اضغط «تحديث / إنشاء الفهرست» "
            "لنشره لأول مرة."
        )
    except Exception as error:
        logger.exception(
            "Saved main index data but channel sync failed"
        )
        return (
            "تم الحفظ، لكن تحديث القناة لم ينجح. "
            "أعد التحديث بعد معالجة السبب:\n"
            + html.escape(str(error)[:500])
        )


def main_index_hub_keyboard(is_pinned=False):
    return keyboard([
        [
            ("معاينة", "midx_preview"),
            ("تحديث / إنشاء الفهرست", "midx_sync"),
        ],
        [("نشر كرسالة جديدة", "midx_force_sync")],
        [
            ("إضافة بند", "midx_add_item"),
            ("الهوية البصرية", "midx_theme_dash"),
        ],
        [("ترتيب الأقسام والبنود وإدارتها", "midx_list_items")],
        [
            (
                "إلغاء التثبيت" if is_pinned else "تثبيت الفهرست",
                "midx_toggle_pin",
            )
        ],
        [
            (
                "لوحة الإدارة",
                AdminNav(action="panel").pack(),
            )
        ],
    ])


@router.callback_query(AdminNav.filter(F.action == "main_index"))
@router.callback_query(
    F.data.in_({"adm_main_index", "manage_main_index", "midx_hub"})
)
async def cb_main_index_hub(
    callback: CallbackQuery,
    state: FSMContext,
):
    await state.clear()
    await manager.ensure_main_index_tables()

    pinned = await is_message_pinned(
        config.database_path,
        "main_index",
        0,
        config.main_channel_id,
    )

    await show(
        callback,
        "<b>إدارة الفهرست الرئيسي</b>\nاختر الإجراء المطلوب.",
        main_index_hub_keyboard(pinned),
    )


@router.callback_query(F.data == "midx_preview")
async def preview(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    text, _ = await manager.build_main_index_message()

    await show(
        callback,
        text,
        keyboard([
            [
                ("تحديث القناة", "midx_sync"),
                ("رجوع", "midx_hub"),
            ]
        ]),
    )


@router.callback_query(
    F.data.in_({"midx_sync", "midx_force_sync"})
)
async def sync(callback: CallbackQuery, bot: Bot):
    url = await manager.sync_main_index(
        bot,
        force_recreate=callback.data == "midx_force_sync",
        force_create=True,
    )

    await show(
        callback,
        "تم تحديث الفهرست.\n"
        f'<a href="{html.escape(url, quote=True)}">'
        "عرض الفهرست</a>",
        back(),
    )


@router.callback_query(F.data == "midx_toggle_pin")
async def toggle_pin(callback: CallbackQuery, bot: Bot):
    mid = await manager.get_main_index_message_id()

    if not mid:
        await show(
            callback,
            "أنشئ الفهرست أولاً من زر التحديث.",
            back(),
        )
        return

    channel = config.main_channel_id

    pinned = await is_message_pinned(
        config.database_path,
        "main_index",
        0,
        channel,
    )

    if pinned:
        await bot.unpin_chat_message(
            chat_id=channel,
            message_id=mid,
        )
    else:
        await bot.pin_chat_message(
            chat_id=channel,
            message_id=mid,
            disable_notification=True,
        )

    await set_message_pinned(
        config.database_path,
        "main_index",
        0,
        channel,
        mid,
        int(not pinned),
    )

    await show(
        callback,
        "تم تحديث حالة التثبيت.",
        main_index_hub_keyboard(not pinned),
    )


@router.callback_query(F.data == "midx_theme_dash")
async def theme_dashboard(
    callback: CallbackQuery,
    state: FSMContext,
):
    await state.clear()
    template = await manager.get_main_index_template()

    text = "<b>هوية الفهرست الرئيسي</b>\n" + "\n".join(
        f"{label}: "
        f"<code>{html.escape(str(template.get(key) or '(بدون)'))}</code>"
        for key, label in FIELD_LABELS.items()
    )

    rows = [
        [(FIELD_LABELS[field], f"midx_set_{short}")]
        for short, field in THEME_FIELDS.items()
    ]

    rows += [[
        ("استعادة الافتراضي", "midx_reset_theme"),
        ("رجوع", "midx_hub"),
    ]]

    await show(callback, text, keyboard(rows))


@router.callback_query(
    F.data.in_({
        "midx_set_sep",
        "midx_set_sym",
        "midx_set_hdr",
        "midx_set_btn",
    })
)
async def theme_prompt(
    callback: CallbackQuery,
    state: FSMContext,
):
    field = THEME_FIELDS[callback.data.rsplit("_", 1)[1]]

    await state.clear()
    await state.update_data(theme_field=field)
    await state.set_state(MainIndexStates.theme)

    await show(
        callback,
        f"أرسل {FIELD_LABELS[field]} الجديد.\n"
        "اكتب «بدون» للمسح؛ نص الرابط لا يُترك فارغاً.",
        back("midx_theme_dash"),
    )


@router.message(MainIndexStates.theme, F.text)
async def save_theme(
    message: Message,
    state: FSMContext,
    bot: Bot,
):
    field = (await state.get_data())["theme_field"]
    value = message.text.strip()

    if value.lower() in {"بدون", "حذف", "none"}:
        value = ""

    limits = {
        "separator": 80,
        "symbol": 32,
        "header_text": 256,
        "button_text": 64,
    }

    if (
        len(value) > limits[field]
        or (field == "button_text" and not value)
    ):
        await show(
            message,
            f"القيمة غير صالحة. الحد الأقصى {limits[field]} حرفاً.",
            back("midx_theme_dash"),
        )
        return

    await manager.save_main_index_template(**{field: value})
    await state.clear()

    await show(
        message,
        await sync_note(bot),
        back("midx_theme_dash"),
    )


@router.callback_query(F.data == "midx_reset_theme")
async def reset_theme(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await manager.save_main_index_template(**manager.THEME)
    await state.clear()

    await show(
        callback,
        await sync_note(bot),
        back("midx_theme_dash"),
    )


async def list_entries(callback, page=0, notice=""):
    entries = await manager.get_layout()
    pages = max(1, (len(entries) + 7) // 8)
    page = max(0, min(page, pages - 1))
    rows = []

    for position, entry in enumerate(
        entries[page * 8:page * 8 + 8],
        start=page * 8,
    ):
        dept = entry["entity"] == "department"
        name = entry["name"] if dept else entry["title"]

        label = ("قسم: " if dept else "بند: ") + name[:35]

        if not dept and not entry["is_active"]:
            label = "مخفي | " + label

        token = f"{entry['entity']}:{entry['id']}"

        row = [(
            f"{position + 1}. {label}",
            "midx_noop" if dept else f"midx_view_{entry['id']}",
        )]

        if position:
            row.append((
                "⬆️",
                f"midx_move:{token}:-1:{page}",
            ))

        if position + 1 < len(entries):
            row.append((
                "⬇️",
                f"midx_move:{token}:1:{page}",
            ))

        rows.append(row)

    nav = []

    if page:
        nav.append(("السابق", f"midx_page:{page - 1}"))

    if page + 1 < pages:
        nav.append(("التالي", f"midx_page:{page + 1}"))

    if nav:
        rows.append(nav)

    rows.append([
        ("إضافة بند", "midx_add_item"),
        ("رجوع", "midx_hub"),
    ])

    await show(
        callback,
        f"<b>ترتيب الأقسام والبنود — {page + 1}/{pages}</b>\n"
        "استخدم الأسهم لتغيير ترتيب الظهور.\n"
        f"{notice}",
        keyboard(rows),
    )


@router.callback_query(F.data == "midx_noop")
async def noop(callback: CallbackQuery):
    return


@router.callback_query(F.data == "midx_list_items")
@router.callback_query(F.data.startswith("midx_page:"))
async def list_items(
    callback: CallbackQuery,
    state: FSMContext,
):
    await state.clear()

    page = (
        int(callback.data.split(":")[1])
        if ":" in callback.data
        else 0
    )

    await list_entries(callback, page)


@router.callback_query(F.data.startswith("midx_move:"))
async def move(callback: CallbackQuery, bot: Bot):
    _, entity, item_id, direction, page = callback.data.split(":")

    moved = await manager.move_entry(
        entity,
        int(item_id),
        int(direction),
    )

    notice = (
        await sync_note(bot)
        if moved
        else "العنصر عند حد القائمة أو لم يعد موجوداً."
    )

    await list_entries(callback, int(page), notice)


@router.callback_query(F.data.regexp(r"^midx_view_\d+$"))
async def view_item(
    callback: CallbackQuery,
    state: FSMContext,
):
    await state.clear()

    item = await manager.get_custom_item_by_id(
        int(callback.data.rsplit("_", 1)[1])
    )

    if not item:
        await show(
            callback,
            "البند غير موجود.",
            back("midx_list_items"),
        )
        return

    item_id = item["id"]

    text = (
        f"<b>{html.escape(item['title'])}</b>\n"
        f"النمط: {html.escape(item['text_style'])}\n"
        + html.escape(str(item.get("caption") or ""))
    )

    await show(
        callback,
        text,
        keyboard([
            [
                ("⬆️", f"midx_move:item:{item_id}:-1:0"),
                ("⬇️", f"midx_move:item:{item_id}:1:0"),
            ],
            [
                ("تعديل الوصف", f"midx_edit_cap_{item_id}"),
                ("مسح الوصف", f"midx_clear_cap_{item_id}"),
            ],
            [
                ("تعديل الخط", f"midx_edit_style_{item_id}"),
                ("تبديل شكل الرابط", f"midx_link_{item_id}"),
            ],
            [
                (
                    "إخفاء" if item["is_active"] else "إظهار",
                    f"midx_toggle_{item_id}",
                ),
                ("حذف البند", f"midx_del_{item_id}"),
            ],
            [("رجوع", "midx_list_items")],
        ]),
    )


@router.callback_query(
    F.data.regexp(
        r"^midx_(clear_cap|toggle|link|del|confirm_del)_\d+$"
    )
)
async def item_action(callback: CallbackQuery, bot: Bot):
    action, item_id = callback.data[5:].rsplit("_", 1)
    item_id = int(item_id)

    if action == "del":
        await show(
            callback,
            "حذف البند من الفهرست؟ "
            "المنشور الأصلي سيبقى في القناة.",
            keyboard([[
                ("تأكيد الحذف", f"midx_confirm_del_{item_id}"),
                ("إلغاء", f"midx_view_{item_id}"),
            ]]),
        )
        return

    if action == "confirm_del":
        await manager.delete_custom_item(None, item_id)

    elif action == "toggle":
        await manager.toggle_custom_item_status(None, item_id)

    elif action == "clear_cap":
        await manager.update_custom_item(
            None,
            item_id,
            caption="",
        )

    elif action == "link":
        item = await manager.get_custom_item_by_id(item_id)

        if not item:
            raise ValueError("البند لم يعد موجوداً.")

        mode = (
            "open_label"
            if item["link_mode"] == "hyperlink"
            else "hyperlink"
        )

        await manager.update_custom_item(
            None,
            item_id,
            link_mode=mode,
        )

    await show(
        callback,
        await sync_note(bot),
        back("midx_list_items"),
    )


@router.callback_query(F.data.regexp(r"^midx_edit_cap_\d+$"))
async def edit_caption(
    callback: CallbackQuery,
    state: FSMContext,
):
    await state.clear()

    await state.update_data(
        editing_item=int(callback.data.rsplit("_", 1)[1])
    )
    await state.set_state(MainIndexStates.edit_caption)

    await show(
        callback,
        "أرسل وصف البند الجديد، حتى 1000 حرف.",
        back("midx_list_items"),
    )


@router.message(MainIndexStates.edit_caption, F.text)
async def save_caption(
    message: Message,
    state: FSMContext,
    bot: Bot,
):
    value = message.text.strip()

    if len(value) > 1000:
        raise ValueError("الوصف يجب ألا يتجاوز 1000 حرف.")

    item_id = (await state.get_data())["editing_item"]

    updated = await manager.update_custom_item(
        None,
        item_id,
        caption=value,
    )

    if not updated:
        raise ValueError("البند لم يعد موجوداً.")

    await state.clear()

    await show(
        message,
        await sync_note(bot),
        back(f"midx_view_{item_id}"),
    )


def style_keyboard():
    return keyboard(
        [
            [(label, f"midx_style_{style}")]
            for style, label in STYLE_LABELS.items()
        ]
        + [[("إلغاء", "midx_hub")]]
    )


@router.callback_query(
    F.data.regexp(r"^midx_edit_style_\d+$")
)
async def edit_style(
    callback: CallbackQuery,
    state: FSMContext,
):
    await state.clear()

    await state.update_data(
        editing_item=int(callback.data.rsplit("_", 1)[1])
    )
    await state.set_state(MainIndexStates.style)

    await show(
        callback,
        "اختر نمط خط البند.",
        style_keyboard(),
    )


@router.callback_query(F.data == "midx_add_item")
async def add_item(
    callback: CallbackQuery,
    state: FSMContext,
):
    await state.clear()
    await state.set_state(MainIndexStates.title)

    await show(
        callback,
        "أرسل عنوان البند، حتى 256 حرفاً.",
        back(),
    )


@router.message(MainIndexStates.title, F.text)
async def item_title(message: Message, state: FSMContext):
    title = message.text.strip()

    if not title or len(title) > 256:
        raise ValueError("اكتب عنواناً من 1 إلى 256 حرفاً.")

    await state.update_data(
        title=title,
        caption="",
        url="",
        post_silent=False,
        post_pinned=False,
    )
    await state.set_state(MainIndexStates.item_type)

    await show(
        message,
        "اختر نوع البند.",
        keyboard([
            [
                (
                    "منشور للقناة: ملف / صورة / نص",
                    "midx_type_channel_post",
                )
            ],
            [
                ("رابط خارجي", "midx_type_external_url"),
                ("نص فقط", "midx_type_plain_text"),
            ],
            [("إلغاء", "midx_hub")],
        ]),
    )


def post_options(data):
    return keyboard([
        [
            (
                "الإشعار: صامت"
                if data.get("post_silent")
                else "الإشعار: مفعّل",
                "midx_post_tog_sound",
            )
        ],
        [
            (
                "التثبيت: مفعّل"
                if data.get("post_pinned")
                else "التثبيت: معطّل",
                "midx_post_tog_pin",
            )
        ],
        [
            ("متابعة", "midx_post_ready_send"),
            ("إلغاء", "midx_hub"),
        ],
    ])


async def caption_prompt(event, state):
    await state.set_state(MainIndexStates.caption)

    await show(
        event,
        "أرسل وصفاً ليظهر تحت البند في الفهرست، "
        "أو تخطّ هذه الخطوة.",
        keyboard([[
            ("تخطي", "midx_skip_caption"),
            ("إلغاء", "midx_hub"),
        ]]),
    )


@router.callback_query(
    MainIndexStates.item_type,
    F.data.startswith("midx_type_"),
)
async def choose_type(
    callback: CallbackQuery,
    state: FSMContext,
):
    kind = callback.data.removeprefix("midx_type_")

    if kind not in {
        "channel_post",
        "external_url",
        "plain_text",
    }:
        return

    await state.update_data(
        item_type={
            "external_url": "url",
            "plain_text": "text",
        }.get(kind, kind)
    )

    if kind == "channel_post":
        await state.set_state(MainIndexStates.post_options)

        await show(
            callback,
            "خيارات المنشور الأصلي في القناة الرئيسية:",
            post_options(await state.get_data()),
        )

    elif kind == "external_url":
        await state.set_state(MainIndexStates.url)

        await show(
            callback,
            "أرسل الرابط كاملاً، مثل https://example.com .",
            back(),
        )

    else:
        await caption_prompt(callback, state)


@router.callback_query(
    MainIndexStates.post_options,
    F.data.in_({
        "midx_post_tog_sound",
        "midx_post_tog_pin",
        "midx_post_ready_send",
    }),
)
async def choose_post_options(
    callback: CallbackQuery,
    state: FSMContext,
):
    if callback.data == "midx_post_ready_send":
        await state.set_state(MainIndexStates.post_content)

        await show(
            callback,
            "أرسل منشوراً واحداً: نصاً أو ملفاً أو صورة أو فيديو. "
            "سيُنشر بعد اكتمال الإعداد.",
            back(),
        )
        return

    key = (
        "post_silent"
        if callback.data.endswith("sound")
        else "post_pinned"
    )

    data = await state.get_data()
    await state.update_data(**{key: not data.get(key, False)})

    await show(
        callback,
        "خيارات المنشور الأصلي في القناة الرئيسية:",
        post_options(await state.get_data()),
    )


@router.message(MainIndexStates.post_content)
async def post_content(
    message: Message,
    state: FSMContext,
):
    if message.media_group_id:
        raise ValueError(
            "أرسل ملفاً أو صورة منفردة، وليس ألبوماً."
        )

    if not any((
        message.text,
        message.document,
        message.photo,
        message.video,
        message.audio,
        message.voice,
        message.animation,
    )):
        raise ValueError(
            "هذا النوع من المنشورات غير مدعوم هنا."
        )

    await state.update_data(
        source_chat=message.chat.id,
        source_message=message.message_id,
    )

    await caption_prompt(message, state)


@router.message(MainIndexStates.url, F.text)
async def item_url(message: Message, state: FSMContext):
    value = message.text.strip()

    if not valid_url(value):
        raise ValueError(
            "أرسل رابطاً صالحاً يبدأ بـ "
            "https:// أو http:// أو tg:// ."
        )

    await state.update_data(url=value)
    await caption_prompt(message, state)


@router.message(MainIndexStates.caption, F.text)
@router.callback_query(
    MainIndexStates.caption,
    F.data == "midx_skip_caption",
)
async def item_caption(
    event: Message | CallbackQuery,
    state: FSMContext,
):
    value = (
        event.text.strip()
        if isinstance(event, Message)
        else ""
    )

    if len(value) > 1000:
        raise ValueError("الوصف يجب ألا يتجاوز 1000 حرف.")

    await state.update_data(caption=value)
    await state.set_state(MainIndexStates.style)

    await show(
        event,
        "اختر نمط خط البند.",
        style_keyboard(),
    )


@router.callback_query(
    MainIndexStates.style,
    F.data.startswith("midx_style_"),
)
async def choose_style(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
):
    style = callback.data.removeprefix("midx_style_")

    if style not in STYLES:
        raise ValueError("النمط غير صالح.")

    data = await state.get_data()

    if data.get("editing_item"):
        updated = await manager.update_custom_item(
            None,
            data["editing_item"],
            text_style=style,
        )

        if not updated:
            raise ValueError("البند لم يعد موجوداً.")

        await state.clear()

        await show(
            callback,
            await sync_note(bot),
            back("midx_list_items"),
        )
        return

    await state.update_data(text_style=style)
    await state.set_state(MainIndexStates.link)

    if data.get("item_type") == "text":
        await finish_item(
            callback,
            state,
            bot,
            "open_label",
        )
    else:
        await show(
            callback,
            "اختر طريقة عرض الرابط.",
            keyboard([
                [
                    (
                        "العنوان نفسه رابط",
                        "midx_lnk_hyperlink",
                    )
                ],
                [
                    (
                        "نص الرابط بجانب العنوان",
                        "midx_lnk_open_label",
                    ),
                    ("إلغاء", "midx_hub"),
                ],
            ]),
        )


@router.callback_query(
    MainIndexStates.link,
    F.data.in_({
        "midx_lnk_hyperlink",
        "midx_lnk_open_label",
    }),
)
async def choose_link(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
):
    await finish_item(
        callback,
        state,
        bot,
        callback.data.removeprefix("midx_lnk_"),
    )


async def finish_item(callback, state, bot, link_mode):
    data = await state.get_data()

    if not data.get("title"):
        await show(
            callback,
            "انتهت هذه العملية. افتح قائمة الفهرست.",
            back(),
        )
        return

    if data["item_type"] == "channel_post" and not data.get("url"):
        copied = await bot.copy_message(
            chat_id=config.main_channel_id,
            from_chat_id=data["source_chat"],
            message_id=data["source_message"],
            disable_notification=data["post_silent"],
        )

        data["url"] = build_post_url(
            config.main_channel_id,
            config.main_channel_username,
            copied.message_id,
        )
        data["posted_message"] = copied.message_id

        await state.update_data(
            url=data["url"],
            posted_message=copied.message_id,
        )

    if data.get("post_pinned") and data.get("posted_message"):
        await bot.pin_chat_message(
            chat_id=config.main_channel_id,
            message_id=data["posted_message"],
            disable_notification=True,
        )

    await manager.add_custom_item(
        None,
        title=data["title"],
        url=data.get("url", ""),
        caption=data.get("caption", ""),
        item_type=data["item_type"],
        text_style=data["text_style"],
        link_mode=link_mode,
        is_pinned=int(data.get("post_pinned", False)),
        silent=int(data.get("post_silent", False)),
    )

    await state.clear()

    await show(
        callback,
        await sync_note(bot),
        back("midx_list_items"),
    )
