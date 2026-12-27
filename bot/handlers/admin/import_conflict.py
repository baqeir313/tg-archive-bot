import html
import logging
import math
from typing import Any

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import config, is_admin
from database import db

try:
    from database.connections import get_db
except ImportError:
    from database.db import get_db

from database.import_conflicts import (
    clear_admin_conflicts,
    count_pending_conflicts,
    get_conflict_by_id,
    get_next_pending_conflict,
    get_pending_conflicts,
    resolve_conflict,
)

try:
    from bot.services import index_manager
except ImportError:
    index_manager = None

try:
    from bot.keyboards import AdminNav, cancel_admin_keyboard
except ImportError:
    from bot.keyboards.common import cancel_admin_keyboard
    from bot.keyboards.navigation import AdminNav

try:
    from bot.services.tracking_services import log_admin_action
except ImportError:
    async def log_admin_action(*args, **kwargs) -> None:
        pass

logger = logging.getLogger(__name__)
router = Router(name="admin_import_conflict_router")


# ==========================================
# دالات مساعدة لقاعدة البيانات (Safe Dynamic Schema)
# ==========================================

async def get_lectures_columns(db_path: str) -> set[str]:
    async with get_db(db_path) as conn:
        async with conn.execute("PRAGMA table_info(lectures);") as cur:
            rows = await cur.fetchall()
            return {r[1] if isinstance(r, tuple) else r["name"] for r in rows}


async def safe_update_lecture(
    db_path: str,
    subject_id: int,
    kind: str,
    num: int,
    new_url: str,
    title: str,
) -> None:
    cols = await get_lectures_columns(db_path)
    col_kind = "content_kind" if "content_kind" in cols else ("content_type" if "content_type" in cols else "type")
    col_num = "item_number" if "item_number" in cols else ("lecture_number" if "lecture_number" in cols else "number")
    col_url = "post_url" if "post_url" in cols else ("message_url" if "message_url" in cols else "url")

    async with get_db(db_path) as conn:
        sql = f"""
            UPDATE lectures 
            SET {col_url} = ?, title = CASE WHEN ? != '' THEN ? ELSE title END
            WHERE subject_id = ? AND {col_kind} = ? AND {col_num} = ?;
        """
        await conn.execute(sql, (new_url, title, title, subject_id, kind, num))
        await conn.commit()


async def safe_insert_both(
    db_path: str,
    subject_id: int,
    kind: str,
    new_url: str,
    title: str,
) -> int:
    cols = await get_lectures_columns(db_path)
    col_kind = "content_kind" if "content_kind" in cols else ("content_type" if "content_type" in cols else "type")
    col_num = "item_number" if "item_number" in cols else ("lecture_number" if "lecture_number" in cols else "number")
    col_url = "post_url" if "post_url" in cols else ("message_url" if "message_url" in cols else "url")

    async with get_db(db_path) as conn:
        async with conn.execute(
            f"SELECT MAX({col_num}) AS mx FROM lectures WHERE subject_id = ? AND {col_kind} = ?;",
            (subject_id, kind),
        ) as cur:
            row = await cur.fetchone()
            next_num = (int(row["mx"]) + 1) if (row and row["mx"]) else 1

        sql = f"""
            INSERT INTO lectures (subject_id, {col_kind}, {col_num}, {col_url}, title)
            VALUES (?, ?, ?, ?, ?);
        """
        await conn.execute(sql, (subject_id, kind, next_num, new_url, title))
        await conn.commit()
        return next_num


# ==========================================
# لوحات المفاتيح (Keyboards)
# ==========================================

def conflicts_hub_keyboard(total_conflicts: int) -> InlineKeyboardMarkup:
    buttons = []
    if total_conflicts > 0:
        buttons.extend([
            [
                InlineKeyboardButton(
                    text=f"🚀 بدء الفض خطوة بخطوة ({total_conflicts})",
                    callback_data="conf_queue_step",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📑 استعراض قائمة التعارضات",
                    callback_data="conf_list_p1",
                ),
                InlineKeyboardButton(
                    text="⚡ فض جماعي فوري",
                    callback_data="conf_batch_menu",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🗑️ تفريغ وتجاهل كافة التعارضات",
                    callback_data="conf_clear_ask",
                )
            ],
        ])
    buttons.append([
        InlineKeyboardButton(
            text="‹ رجوع للوحة التحكم",
            callback_data=AdminNav(action="panel").pack(),
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def conflict_card_keyboard(conflict_id: int, from_list: bool = False) -> InlineKeyboardMarkup:
    back_target = "conf_list_p1" if from_list else "conf_hub"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 استبدال بالرابط الجديد", callback_data=f"cact_rep_{conflict_id}_{int(from_list)}"),
            ],
            [
                InlineKeyboardButton(text="🛡️ إبقاء الرابط القديم", callback_data=f"cact_old_{conflict_id}_{int(from_list)}"),
            ],
            [
                InlineKeyboardButton(text="➕ حفظ الاثنين (رقم جديد)", callback_data=f"cact_both_{conflict_id}_{int(from_list)}"),
            ],
            [
                InlineKeyboardButton(text="⏭️ تخطي", callback_data=f"cact_skip_{conflict_id}_{int(from_list)}"),
                InlineKeyboardButton(text="‹ رجوع", callback_data=back_target),
            ],
        ]
    )


def conflicts_list_keyboard(conflicts: list[dict], page: int = 1, per_page: int = 6) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(len(conflicts) / per_page))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    current_items = conflicts[start_idx : start_idx + per_page]

    buttons = []
    for c in current_items:
        num = c["lecture_number"]
        subj = c.get("subject_name") or "المادة"
        buttons.append([
            InlineKeyboardButton(
                text=f"⚠️ #{num} - {subj[:20]}",
                callback_data=f"conf_view_{c['id']}",
            )
        ])

    if total_pages > 1:
        nav_row = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(text="‹ السابق", callback_data=f"conf_list_p{page - 1}")
            )
        nav_row.append(InlineKeyboardButton(text=f"{page} / {total_pages}", callback_data="noop"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(text="التالي ›", callback_data=f"conf_list_p{page + 1}")
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(text="‹ رجوع لمركز التعارضات", callback_data="conf_hub")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def batch_actions_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 استبدال الكل بالروابط الجديدة",
                    callback_data="cbatch_ask_replace_all",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🛡️ إبقاء كافة الروابط القديمة",
                    callback_data="cbatch_ask_keep_old_all",
                )
            ],
            [
                InlineKeyboardButton(
                    text="➕ حفظ كافة الروابط كجديدة (Keep Both)",
                    callback_data="cbatch_ask_keep_both_all",
                )
            ],
            [
                InlineKeyboardButton(text="‹ إلغاء ورجوع", callback_data="conf_hub")
            ],
        ]
    )


# ==========================================
# معالجات الأحداث (Handlers)
# ==========================================

@router.callback_query(AdminNav.filter(F.action == "conflicts_queue"))
@router.callback_query(F.data.in_({"conf_hub", "conflicts_hub", "adm_conflicts"}))
async def cb_conflicts_hub(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    total = await count_pending_conflicts(config.database_path, user.id)

    if total == 0:
        text = (
            "✅ <b>طابور تعارضات الاستيراد فارغ:</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "لا توجد أي تعارضات معلقة بين ملفات الأرشيف والمنشورات الحالية."
        )
    else:
        text = (
            "⚠️ <b>مركز معالجة وفض تعارضات الاستيراد:</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            f"• عدد التعارضات المعلقة حالياً: <b>{total}</b> تعارض\n\n"
            "اختر طريقة المعالجة المناسبة أدناه:"
        )

    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(
                text=text,
                reply_markup=conflicts_hub_keyboard(total),
                parse_mode="HTML",
            )
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e).lower():
                logger.error("Error displaying conflicts hub: %s", e)


@router.callback_query(F.data == "conf_queue_step")
async def cb_queue_step_forward(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    await callback.answer()
    conflict = await get_next_pending_conflict(config.database_path, user.id)

    if not conflict:
        await cb_conflicts_hub(callback)
        return

    total_left = await count_pending_conflicts(config.database_path, user.id)
    await render_single_conflict_card(callback, conflict, total_left, from_list=False)


@router.callback_query(F.data.startswith("conf_list_p"))
async def cb_show_conflicts_list(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    await callback.answer()
    page_num = int(callback.data.replace("conf_list_p", "") or 1)
    conflicts = await get_pending_conflicts(config.database_path, user.id)

    if not conflicts:
        await cb_conflicts_hub(callback)
        return

    text = (
        "📑 <b>قائمة التعارضات المعلقة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"إجمالي العناصر: <b>{len(conflicts)}</b>\n"
        "اضغط على أي عنصر لفض تعارضه بصورة فردية:"
    )

    kb = conflicts_list_keyboard(conflicts, page=page_num, per_page=6)

    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("conf_view_"))
async def cb_view_conflict_from_list(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    await callback.answer()
    conflict_id = int(callback.data.split("_")[-1])
    conflict = await get_conflict_by_id(config.database_path, conflict_id)

    if not conflict:
        await callback.answer("التعارض غير موجود أو تم حله.", show_alert=True)
        await cb_show_conflicts_list(callback)
        return

    total_left = await count_pending_conflicts(config.database_path, user.id)
    await render_single_conflict_card(callback, conflict, total_left, from_list=True)


async def render_single_conflict_card(
    callback: CallbackQuery, conflict: dict, total_left: int, from_list: bool = False
) -> None:
    subj_name = conflict.get("subject_name") or "المادة"
    dept_name = conflict.get("department_name") or "القسم"
    num = conflict["lecture_number"]
    kind = conflict["content_kind"]
    kind_label = "محاضرة" if kind == "lecture" else "مختبر" if kind == "lab" else "ملخص" if kind == "summary" else "دليل"
    title_display = conflict.get("title") or "بدون عنوان إضافي"

    text = (
        f"⚠️ <b>بطاقة فحص التعارض (متبقي: {total_left}):</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"🏛 القسم: <b>{html.escape(dept_name)}</b>\n"
        f"• المادة: <b>{html.escape(subj_name)}</b>\n"
        f"• العنصر: <b>{kind_label} #{num}</b>\n"
        f"• العنوان: <i>{html.escape(title_display)}</i>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>الرابط المسجل القديم (في القناة):</b>\n<code>{conflict.get('old_post_url', 'غير متوفر')}</code>\n\n"
        f"📥 <b>الرابط المستورد الجديد (من الأرشيف):</b>\n<code>{conflict.get('new_post_url', 'غير متوفر')}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "اختر الإجراء المطلوب لهذا العنصر:"
    )

    kb = conflict_card_keyboard(conflict["id"], from_list=from_list)

    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(
                text=text,
                reply_markup=kb,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e).lower():
                logger.error("Failed to render conflict card: %s", e)


@router.callback_query(F.data.startswith("cact_"))
async def cb_resolve_single_conflict(callback: CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    parts = callback.data.split("_")
    action = parts[1]
    conflict_id = int(parts[2])
    from_list = bool(int(parts[3]))

    conflict = await get_conflict_by_id(config.database_path, conflict_id)
    if not conflict:
        await callback.answer("التعارض غير موجود.", show_alert=True)
        await cb_conflicts_hub(callback)
        return

    subj_id = conflict["subject_id"]
    new_url = conflict["new_post_url"]
    title = conflict.get("title", "")
    kind = conflict["content_kind"]
    num = conflict["lecture_number"]

    if action == "rep":
        await safe_update_lecture(
            db_path=config.database_path,
            subject_id=subj_id,
            kind=kind,
            num=num,
            new_url=new_url,
            title=title,
        )
        await resolve_conflict(config.database_path, conflict_id, "replaced")
        await callback.answer("تم استبدال الرابط بنجاح ✅")

    elif action == "old":
        await resolve_conflict(config.database_path, conflict_id, "kept_old")
        await callback.answer("تم الحفاظ على الرابط القديم 🛡️")

    elif action == "both":
        next_num = await safe_insert_both(
            db_path=config.database_path,
            subject_id=subj_id,
            kind=kind,
            new_url=new_url,
            title=title,
        )
        await resolve_conflict(config.database_path, conflict_id, "kept_both")
        await callback.answer(f"تم حفظ الملف برقم #{next_num} ➕")

    elif action == "skip":
        await resolve_conflict(config.database_path, conflict_id, "skipped")
        await callback.answer("تم التخطي ⏭️")

    if index_manager and hasattr(index_manager, "update_subject_index"):
        try:
            await index_manager.update_subject_index(bot, subj_id)
        except Exception:
            pass

    if from_list:
        await cb_show_conflicts_list(callback)
    else:
        next_conflict = await get_next_pending_conflict(config.database_path, user.id)
        if next_conflict:
            total_left = await count_pending_conflicts(config.database_path, user.id)
            await render_single_conflict_card(callback, next_conflict, total_left, from_list=False)
        else:
            await cb_conflicts_hub(callback)


@router.callback_query(F.data == "conf_batch_menu")
async def cb_batch_menu(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    await callback.answer()
    total = await count_pending_conflicts(config.database_path, user.id)

    text = (
        "⚡ <b>الفض الجماعي الفوري لكافة التعارضات:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• إجمالي التعارضات المعلقة: <b>{total}</b>\n\n"
        "اختر الإجراء المطلوب لتطبيقه على <b>كافة العناصر دفعة واحدة</b>:"
    )

    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=batch_actions_keyboard(), parse_mode="HTML")


@router.callback_query(F.data.startswith("cbatch_ask_"))
async def cb_batch_ask_confirm(callback: CallbackQuery) -> None:
    batch_action = callback.data.replace("cbatch_ask_", "")
    await callback.answer()

    action_titles = {
        "replace_all": "استبدال كافة الروابط القديمة بالروابط الجديدة المستوردة",
        "keep_old_all": "إبقاء كافة الروابط القديمة وتجاهل الأرشيف الجديد",
        "keep_both_all": "حفظ كافة الروابط الجديدة بأرقام تسلسلية إضافية (Keep Both)",
    }

    text = (
        "⚠️ <b>تأكيد تنفيذ الفض الجماعي:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"الإجراء: <b>{action_titles.get(batch_action, batch_action)}</b>\n\n"
        "هل أنت متأكد من تطبيق هذا الإجراء على كافة التعارضات وتحديث الفهارس فورياً؟"
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔴 نعم، تنفيذ الفض الجماعي الآن",
                    callback_data=f"cbatch_do_{batch_action}",
                )
            ],
            [
                InlineKeyboardButton(text="‹ تراجع", callback_data="conf_batch_menu")
            ],
        ]
    )

    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("cbatch_do_"))
async def cb_batch_do_execute(callback: CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    batch_action = callback.data.replace("cbatch_do_", "")
    await callback.answer("⏳ جاري تنفيذ الفض وتحديث الفهارس...", show_alert=False)

    conflicts = await get_pending_conflicts(config.database_path, user.id)
    affected_subjects = set()

    for c in conflicts:
        cid = c["id"]
        sid = c["subject_id"]
        affected_subjects.add(sid)
        new_url = c["new_post_url"]
        title = c.get("title", "")
        kind = c["content_kind"]
        num = c["lecture_number"]

        if batch_action == "replace_all":
            await safe_update_lecture(
                db_path=config.database_path,
                subject_id=sid,
                kind=kind,
                num=num,
                new_url=new_url,
                title=title,
            )
            await resolve_conflict(config.database_path, cid, "replaced")

        elif batch_action == "keep_old_all":
            await resolve_conflict(config.database_path, cid, "kept_old")

        elif batch_action == "keep_both_all":
            await safe_insert_both(
                db_path=config.database_path,
                subject_id=sid,
                kind=kind,
                new_url=new_url,
                title=title,
            )
            await resolve_conflict(config.database_path, cid, "kept_both")

    for sid in affected_subjects:
        if index_manager and hasattr(index_manager, "update_subject_index"):
            try:
                await index_manager.update_subject_index(bot, sid)
            except Exception:
                pass

    await log_admin_action(
        admin_id=user.id,
        admin_name=user.full_name,
        action_type="فض تعارض جماعي",
        details=f"إجراء: {batch_action} على {len(conflicts)} عنصر",
    )

    await clear_admin_conflicts(config.database_path, user.id)

    text = (
        "✅ <b>اكتمل الفض الجماعي لكافة التعارضات بنجاح!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• عدد العناصر المعالجة: <b>{len(conflicts)}</b>\n"
        f"• عدد المواد المحدثة: <b>{len(affected_subjects)}</b>\n\n"
        "📢 تم تحديث رسائل الفهرست في القنوات تلقائياً."
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="‹ رجوع للوحة التحكم", callback_data=AdminNav(action="panel").pack())]
        ]
    )

    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "conf_clear_ask")
async def cb_clear_conflicts_ask(callback: CallbackQuery) -> None:
    await callback.answer()
    text = (
        "⚠️ <b>تأكيد تفريغ طابور التعارضات:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "سيتم حذف كافة التعارضات المعلقة وتصفير السجل دون تعديل المنشورات القائمة.\n"
        "هل تريد المتابعة؟"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🗑️ نعم، تفريغ الطابور نهائياً", callback_data="conf_clear_do")],
            [InlineKeyboardButton(text="‹ تراجع", callback_data="conf_hub")],
        ]
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "conf_clear_do")
async def cb_clear_conflicts_do(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        return

    await clear_admin_conflicts(config.database_path, user.id)
    await callback.answer("تم تفريغ طابور التعارضات بنجاح.")
    await cb_conflicts_hub(callback)


@router.callback_query(F.data == "cres_exit")
async def cb_conflict_resolution_exit(callback: CallbackQuery) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer("تم إغلاق نافذة فض التعارضات.")
    text = (
        "⏸️ <b>تم تأجيل فض التعارضات بنجاح.</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "يمكنك العودة لاستكمال حل التعارضات المتبقية في أي وقت من لوحة التحكم."
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="‹ رجوع للوحة التحكم",
                    callback_data=AdminNav(action="panel").pack(),
                )
            ]
        ]
    )
    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(
                text=text,
                reply_markup=kb,
                parse_mode="HTML",
            )
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e).lower():
                logger.error("Error closing conflict resolution screen: %s", e)