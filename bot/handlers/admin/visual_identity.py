import html
import logging
from aiogram import Router, F, Bot
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import TelegramBadRequest

from config import config, is_owner
from database import db
from database.connections import get_db
from database.visual_identity import (
    get_all_presets,
    get_preset_by_id,
    create_preset,
    delete_preset,
    apply_preset_to_entity,
    get_visual_assets,
)
from database.templates import get_resolved_template, upsert_template
from bot.services import index_manager, main_index_manager

try:
    from bot.keyboards import AdminNav, cancel_admin_keyboard
except ImportError:
    from bot.keyboards.navigation import AdminNav
    from bot.keyboards.common import cancel_admin_keyboard

logger = logging.getLogger(__name__)
router = Router(name="admin_visual_identity_router")


class VisualIdentityStates(StatesGroup):
    entering_custom_separator = State()
    entering_custom_symbol = State()
    entering_preset_name = State()
    entering_button_label = State()


def visual_identity_hub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="👁️ معاينة الهوية الحالية", callback_data="vi_live_preview"),
                InlineKeyboardButton(text="✨ مكتبة القوالب الجاهزة", callback_data="vi_presets_menu"),
            ],
            [
                InlineKeyboardButton(text="🔤 نمط الخط (Bold / Quote...)", callback_data="vi_text_style_menu"),
                InlineKeyboardButton(text="🔗 طريقة عرض الرابط", callback_data="vi_link_mode_menu"),
            ],
            [
                InlineKeyboardButton(text="➖ اختيار / تعديل الفاصل", callback_data="vi_separators_menu"),
                InlineKeyboardButton(text="🔹 اختيار / تعديل الإيموجي", callback_data="vi_emojis_menu"),
            ],
            [
                InlineKeyboardButton(text="💾 حفظ التنسيق الحالي كقالب جديد", callback_data="vi_save_as_preset"),
            ],
            [
                InlineKeyboardButton(text="🔄 مزامنة وتحديث كافة القنوات", callback_data="vi_sync_all_channels"),
            ],
            [
                InlineKeyboardButton(text="‹ رجوع للمركز الرئيسي", callback_data="adm_manage_content"),
                InlineKeyboardButton(text="‹ لوحة التحكم", callback_data=AdminNav(action="panel").pack()),
            ],
        ]
    )


def text_styles_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="عريض (Bold)", callback_data="vi_set_txt_bold"),
                InlineKeyboardButton(text="مائل (Italic)", callback_data="vi_set_txt_italic"),
            ],
            [
                InlineKeyboardButton(text="تحته خط (Underline)", callback_data="vi_set_txt_underline"),
                InlineKeyboardButton(text="مفسد محتوى (Spoiler)", callback_data="vi_set_txt_spoiler"),
            ],
            [
                InlineKeyboardButton(text="داخل اقتباس (Quote)", callback_data="vi_set_txt_quote"),
                InlineKeyboardButton(text="عادي بدون تأثير", callback_data="vi_set_txt_normal"),
            ],
            [
                InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub"),
            ],
        ]
    )


def link_modes_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔗 النص نفسه هو الرابط (Hyperlink)", callback_data="vi_set_lnk_hyperlink"),
            ],
            [
                InlineKeyboardButton(text="↗️ كلمة 'فتح' بجانب النص هي الرابط", callback_data="vi_set_lnk_open_label"),
            ],
            [
                InlineKeyboardButton(text="🔘 أزرار إنلاين أسفل الرسالة (Buttons)", callback_data="vi_set_lnk_button"),
            ],
            [
                InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub"),
            ],
        ]
    )


def cancel_to_vi_hub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ إلغاء والعودة", callback_data="vi_hub")]
        ]
    )


@router.callback_query(AdminNav.filter(F.action.in_({"visual_identity", "vis_id"})))
@router.callback_query(F.data.in_({"adm_visual_identity", "vi_hub"}))
async def cb_visual_identity_hub(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await state.clear()
    await callback.answer()

    tmpl = await get_resolved_template(config.database_path, target_type="global", target_id=0)

    txt_style_map = {
        "normal": "عادي",
        "bold": "عريض (Bold)",
        "italic": "مائل (Italic)",
        "underline": "تحته خط (Underline)",
        "spoiler": "مفسد (Spoiler)",
        "quote": "اقتباس (Quote)",
    }
    lnk_mode_map = {
        "hyperlink": "النص هو الرابط",
        "open_label": "كلمة 'فتح' بجانب النص",
        "button": "أزرار إنلاين مستقلة",
    }

    style_display = txt_style_map.get(tmpl.get("text_style", "normal"), "عادي")
    link_display = lnk_mode_map.get(tmpl.get("link_style", "hyperlink"), "النص هو الرابط")

    text = (
        "🎨 <b>مركز التحكم الشامل بالهوية البصرية والتنسيق:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• الفاصل المعتمد: <code>{html.escape(tmpl.get('separator', '------'))}</code>\n"
        f"• الرمز / الإيموجي: <code>{html.escape(tmpl.get('symbol', '-'))}</code>\n"
        f"• نمط خط العناوين: <b>{style_display}</b>\n"
        f"• طريقة عرض الروابط: <b>{link_display}</b>\n"
        f"• كلمة زر الفتح: <code>{html.escape(tmpl.get('button_text', 'فتح ↗️'))}</code>\n"
        f"• ترويسة الفهارس: <code>{html.escape(tmpl.get('header_text', 'Lec Index'))}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اختر الإجراء المطلوب من الخيارات أدناه:"
    )

    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=visual_identity_hub_keyboard(),
            parse_mode="HTML",
        )


@router.callback_query(F.data == "vi_live_preview")
async def cb_live_preview(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return

    await callback.answer("⏳ جاري توليد المعاينة الحية...")
    tmpl = await get_resolved_template(config.database_path, target_type="global", target_id=0)

    sep = tmpl.get("separator", "━━━━━━━━━━━━━━━━━━━━━")
    sym = tmpl.get("symbol", "🔹")
    txt_style = tmpl.get("text_style", "normal")
    lnk_mode = tmpl.get("link_style", "hyperlink")
    btn_text = tmpl.get("button_text", "فتح ↗️")
    hdr = tmpl.get("header_text", "فهرس المقررات الأكاديمية")

    def format_item(title: str, url: str) -> str:
        styled_title = title
        if txt_style == "bold":
            styled_title = f"<b>{title}</b>"
        elif txt_style == "italic":
            styled_title = f"<i>{title}</i>"
        elif txt_style == "underline":
            styled_title = f"<u>{title}</u>"
        elif txt_style == "spoiler":
            styled_title = f"<tg-spoiler>{title}</tg-spoiler>"
        elif txt_style == "quote":
            styled_title = f"<blockquote>{title}</blockquote>"

        if lnk_mode == "open_label":
            return f"{sym} {styled_title} — <a href=\"{url}\">{btn_text}</a>"
        elif lnk_mode == "button":
            return f"{sym} {styled_title}"
        else:
            return f"{sym} <a href=\"{url}\">{styled_title}</a>"

    sample_url = "https://t.me"
    item1 = format_item("Computer Fundamentals", sample_url)
    item2 = format_item("Data Structures & Algorithms", sample_url)
    item3 = format_item("Database Systems II", sample_url)

    preview_text = (
        f"🏛️ <b>قسم نظم المعلومات التطبيقية</b>\n"
        f"<b>{hdr}</b>\n"
        f"{sep}\n"
        f"{item1}\n"
        f"{item2}\n"
        f"{item3}\n"
        f"{sep}\n"
        f"📢 قناة الكلية الرسمية"
    )

    kb_buttons = []
    if lnk_mode == "button":
        kb_buttons.append([
            InlineKeyboardButton(text=f"📘 Computer Fundamentals", url=sample_url)
        ])
        kb_buttons.append([
            InlineKeyboardButton(text=f"📗 Data Structures", url=sample_url)
        ])

    kb_buttons.append([InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub")])

    full_msg = (
        "👁️ <b>معاينة حية حقيقية (هكذا تظهر الفهارس للطلبة):</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{preview_text}"
    )

    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=full_msg,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_buttons),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )


@router.callback_query(F.data == "vi_text_style_menu")
async def cb_text_style_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    text = (
        "🔤 <b>تحديد نمط خط العناوين بالفهارس:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اختر النمط المطلوب لتطبيقه على أسماء المواد والمحاضرات في كافة القنوات:"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=text_styles_keyboard(),
            parse_mode="HTML",
        )


@router.callback_query(F.data.startswith("vi_set_txt_"))
async def cb_apply_text_style(callback: CallbackQuery) -> None:
    style = callback.data.replace("vi_set_txt_", "")
    await upsert_template(config.database_path, target_type="global", target_id=0, text_style=style)
    await upsert_template(config.database_path, target_type="main_index", target_id=0, text_style=style)
    await callback.answer(f"تم اعتماد نمط الخط: {style} ✅")
    await cb_visual_identity_hub(callback, FSMContext)


@router.callback_query(F.data == "vi_link_mode_menu")
async def cb_link_mode_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    text = (
        "🔗 <b>تحديد طريقة عرض الروابط:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اختر كيف ترغب في ظهور روابط الفهارس للمستخدمين:"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=link_modes_keyboard(),
            parse_mode="HTML",
        )


@router.callback_query(F.data.startswith("vi_set_lnk_"))
async def cb_apply_link_mode(callback: CallbackQuery) -> None:
    mode = callback.data.replace("vi_set_lnk_", "")
    await upsert_template(config.database_path, target_type="global", target_id=0, link_style=mode)
    await upsert_template(config.database_path, target_type="main_index", target_id=0, link_style=mode)
    await callback.answer("تم اعتماد شكل الرابط بنجاح ✅")
    await cb_visual_identity_hub(callback, FSMContext)


@router.callback_query(F.data == "vi_separators_menu")
async def cb_separators_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    assets = await get_visual_assets(config.database_path, asset_type="separator")

    keyboard = []
    for a in assets:
        keyboard.append([
            InlineKeyboardButton(text=f"{a['value']} ({a.get('label', '')})", callback_data=f"vi_pick_sep_{a['id']}")
        ])

    keyboard.append([
        InlineKeyboardButton(text="✏️ كتابة فاصل مخصص يدوياً", callback_data="vi_custom_sep_prompt")
    ])
    keyboard.append([
        InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub")
    ])

    text = (
        "➖ <b>اختيار فاصل العناوين:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اختر أحد الفواصل المنسقة أدناه أو اكتب فاصلاً جديداً:"
    )

    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard),
            parse_mode="HTML",
        )


@router.callback_query(F.data.startswith("vi_pick_sep_"))
async def cb_pick_preset_separator(callback: CallbackQuery) -> None:
    asset_id = int(callback.data.split("_")[-1])
    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT value FROM visual_assets WHERE id = ?;", (asset_id,)) as cur:
            row = await cur.fetchone()
            val = row["value"] if row else "------"

    await upsert_template(config.database_path, target_type="global", target_id=0, separator=val)
    await upsert_template(config.database_path, target_type="main_index", target_id=0, separator=val)
    await callback.answer("تم تطبيق الفاصل بنجاح ✅")
    await cb_visual_identity_hub(callback, FSMContext)


@router.callback_query(F.data == "vi_custom_sep_prompt")
async def cb_custom_sep_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(VisualIdentityStates.entering_custom_separator)
    text = (
        "✏️ <b>إدخال فاصل مخصص:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أرسل الفاصل الذي ترغب باعتماده الآن:"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=cancel_to_vi_hub_keyboard(), parse_mode="HTML")


@router.message(VisualIdentityStates.entering_custom_separator, F.text)
async def msg_save_custom_separator(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return

    val = message.text.strip()
    await upsert_template(config.database_path, target_type="global", target_id=0, separator=val)
    await upsert_template(config.database_path, target_type="main_index", target_id=0, separator=val)
    await state.clear()

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub")]
        ]
    )
    await message.answer(f"✅ تم حفظ وتعميم الفاصل الجديد:\n<code>{html.escape(val)}</code>", reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "vi_emojis_menu")
async def cb_emojis_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    assets = await get_visual_assets(config.database_path, asset_type="emoji")

    keyboard = []
    row = []
    for a in assets:
        row.append(InlineKeyboardButton(text=f"{a['value']}", callback_data=f"vi_pick_sym_{a['id']}"))
        if len(row) == 4:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)

    keyboard.append([
        InlineKeyboardButton(text="✏️ إرسال رمز أو إيموجي مخصص يدوياً", callback_data="vi_custom_sym_prompt")
    ])
    keyboard.append([
        InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub")
    ])

    text = (
        "🔹 <b>اختيار الرمز النقطي أو الإيموجي:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اضغط على أي رمز لاعتماده أمام العناصر بالفهرست العام وفهارس المواد:"
    )

    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard),
            parse_mode="HTML",
        )


@router.callback_query(F.data.startswith("vi_pick_sym_"))
async def cb_pick_preset_symbol(callback: CallbackQuery) -> None:
    asset_id = int(callback.data.split("_")[-1])
    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT value FROM visual_assets WHERE id = ?;", (asset_id,)) as cur:
            row = await cur.fetchone()
            val = row["value"] if row else "-"

    await upsert_template(config.database_path, target_type="global", target_id=0, symbol=val)
    await upsert_template(config.database_path, target_type="main_index", target_id=0, symbol=val)
    await callback.answer(f"تم اعتماد الرمز: {val} ✅")
    await cb_visual_identity_hub(callback, FSMContext)


@router.callback_query(F.data == "vi_custom_sym_prompt")
async def cb_custom_sym_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(VisualIdentityStates.entering_custom_symbol)
    text = (
        "✏️ <b>إدخال رمز أو إيموجي مخصص:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أرسل الرمز أو الإيموجي المطلوب (مثال: ⭐ أو 💎 أو 📌):"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=cancel_to_vi_hub_keyboard(), parse_mode="HTML")


@router.message(VisualIdentityStates.entering_custom_symbol, F.text)
async def msg_save_custom_symbol(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return

    val = message.text.strip()
    await upsert_template(config.database_path, target_type="global", target_id=0, symbol=val)
    await upsert_template(config.database_path, target_type="main_index", target_id=0, symbol=val)
    await state.clear()

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub")]
        ]
    )
    await message.answer(f"✅ تم حفظ وتعميم الرمز الجديد: <b>{html.escape(val)}</b>", reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "vi_presets_menu")
async def cb_presets_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    presets = await get_all_presets(config.database_path)

    keyboard = []
    for p in presets:
        keyboard.append([
            InlineKeyboardButton(text=f"✨ {p['name']}", callback_data=f"vi_apply_preset_{p['id']}"),
            InlineKeyboardButton(text="🗑️", callback_data=f"vi_del_preset_{p['id']}"),
        ])

    keyboard.append([
        InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub")
    ])

    text = (
        "✨ <b>مكتبة قوالب الهوية البصرية الجاهزة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اضغط على اسم أي قالب لتطبيقه وتعميمه فوراً على كافة فهارس النظام:"
    )

    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text=text,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard),
            parse_mode="HTML",
        )


@router.callback_query(F.data.startswith("vi_apply_preset_"))
async def cb_apply_preset_globally(callback: CallbackQuery) -> None:
    preset_id = int(callback.data.split("_")[-1])
    preset = await get_preset_by_id(config.database_path, preset_id)
    if not preset:
        await callback.answer("القالب غير متوفر.", show_alert=True)
        return

    await apply_preset_to_entity(config.database_path, preset_id, "global", 0)
    await apply_preset_to_entity(config.database_path, preset_id, "main_index", 0)
    await callback.answer(f"تم تطبيق قالب '{preset['name']}' بنجاح ✅")
    await cb_visual_identity_hub(callback, FSMContext)


@router.callback_query(F.data.startswith("vi_del_preset_"))
async def cb_delete_preset_action(callback: CallbackQuery) -> None:
    preset_id = int(callback.data.split("_")[-1])
    await delete_preset(config.database_path, preset_id)
    await callback.answer("تم حذف القالب بنجاح.")
    await cb_presets_menu(callback)


@router.callback_query(F.data == "vi_save_as_preset")
async def cb_save_as_preset_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(VisualIdentityStates.entering_preset_name)
    text = (
        "💾 <b>حفظ التنسيق الحالي كقالب جديد:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "أرسل اسماً مميزاً لهذا القالب:\n"
        "<i>(مثال: هوية الامتحانات النهائية 2026)</i>"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=cancel_to_vi_hub_keyboard(), parse_mode="HTML")


@router.message(VisualIdentityStates.entering_preset_name, F.text)
async def msg_save_new_preset(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return

    name = message.text.strip()
    tmpl = await get_resolved_template(config.database_path, target_type="global", target_id=0)

    preset_id = await create_preset(
        db_path=config.database_path,
        name=name,
        separator=tmpl.get("separator", "------"),
        button_text=tmpl.get("button_text", "فتح ↗️"),
        link_style=tmpl.get("link_style", "hyperlink"),
        symbol=tmpl.get("symbol", "-"),
        symbol_position="item",
        header_text=tmpl.get("header_text", "Lec Index"),
        text_style=tmpl.get("text_style", "normal"),
    )

    await state.clear()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="‹ رجوع للوحة الهوية", callback_data="vi_hub")]
        ]
    )

    if preset_id:
        await message.answer(f"✅ تم حفظ القالب الجديد بنجاح باسم: <b>{html.escape(name)}</b>", reply_markup=kb, parse_mode="HTML")
    else:
        await message.answer("⚠️ تعذر حفظ القالب، قد يكون الاسم مسجلاً مسبقاً.", reply_markup=kb)


@router.callback_query(F.data == "vi_sync_all_channels")
async def cb_sync_all_channels(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return

    await callback.answer("⏳ جاري مزامنة وتحديث الفهارس في كافة القنوات...", show_alert=False)

    updated_count = 0
    try:
        await main_index_manager.sync_main_index(bot, force_recreate=False)
        updated_count += 1
    except Exception as e:
        logger.warning("Main index sync failed: %s", e)

    departments = await db.get_departments(config.database_path)
    for d in departments:
        try:
            await index_manager.update_department_combined_index(bot, d["id"])
            updated_count += 1
        except Exception:
            pass

        try:
            subjs = await db.get_all_subjects_for_department(config.database_path, d["id"])
            for s in subjs:
                await index_manager.update_subject_index(bot, s["id"])
                updated_count += 1
        except Exception:
            pass

    await callback.answer(f"✅ تمت مزامنة وتحديث {updated_count} رسالة وفهرس في القنوات بنجاح!", show_alert=True)
