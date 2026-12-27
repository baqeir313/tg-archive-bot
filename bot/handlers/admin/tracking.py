import html
import math
import logging
from aiogram import Router, F, Bot
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.exceptions import TelegramBadRequest

from config import config, is_owner
from database.connections import get_db

try:
    from bot.keyboards import (
        AdminNav,
        cancel_admin_keyboard,
    )
except ImportError:
    from .common import (
        AdminNav,
        cancel_admin_keyboard,
    )

logger = logging.getLogger(__name__)

router = Router(name="admin_tracking_router")

PAGE_SIZE = 7


async def record_bot_activity(user_id: int, user_name: str, username: str | None, activity: str) -> None:
    try:
        clean_username = f"@{username.lstrip('@')}" if username else "بدون معرف"
        async with get_db(config.database_path) as conn:
            await conn.execute(
                """
                INSERT INTO bot_usage_log (user_id, user_name, username, activity)
                VALUES (?, ?, ?, ?);
                """,
                (user_id, user_name, clean_username, activity),
            )
            await conn.commit()
    except Exception as e:
        logger.error("Failed to log bot activity: %s", e)


async def notify_super_admin_entry(bot: Bot, user_id: int, user_name: str, username: str | None) -> None:
    try:
        if not getattr(config, "owner_id", 0):
            return

        super_admin_id = int(config.owner_id)
        if user_id != super_admin_id:
            user_handle = f"@{username.lstrip('@')}" if username else "<i>لا يوجد معرف</i>"
            text = (
                "🚨 <b>تنبيه دخول جديد إلى البوت:</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━\n"
                f"• الاسم: <b>{html.escape(user_name)}</b>\n"
                f"• المعرّف: {user_handle}\n"
                f"• الآيدي: <code>{user_id}</code>\n"
                "━━━━━━━━━━━━━━━━━━━━━\n"
                "<i>تم تسجيل هذا الدخول في سجل النشاط العام.</i>"
            )
            await bot.send_message(
                chat_id=super_admin_id,
                text=text,
                parse_mode="HTML",
            )
    except Exception as e:
        logger.warning("Failed to notify super admin: %s", e)


def tracking_pagination_keyboard(
    action_type: str,
    page: int,
    total_pages: int,
    switch_label: str,
    switch_action: str,
) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="‹ الأحدث",
                    callback_data=AdminNav(action=action_type, page=page - 1).pack(),
                )
            )
        nav_row.append(InlineKeyboardButton(text=f"{page} / {total_pages}", callback_data="noop"))
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="الأقدم ›",
                    callback_data=AdminNav(action=action_type, page=page + 1).pack(),
                )
            )
        buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(
            text=switch_label,
            callback_data=AdminNav(action=switch_action, page=1).pack(),
        )
    ])

    buttons.append([
        InlineKeyboardButton(
            text="‹ رجوع للوحة التحكم",
            callback_data=AdminNav(action="panel").pack(),
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def render_audit_log_view(callback: CallbackQuery, page: int = 1) -> None:
    page = max(1, page)

    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT COUNT(*) AS total FROM admin_actions;") as cur:
            row = await cur.fetchone()
            total_count = row["total"] if row else 0

        total_pages = max(1, math.ceil(total_count / PAGE_SIZE))
        page = min(page, total_pages)
        offset = (page - 1) * PAGE_SIZE

        async with conn.execute(
            """
            SELECT admin_name, action_type, details, created_at 
            FROM admin_actions 
            ORDER BY id DESC 
            LIMIT ? OFFSET ?;
            """,
            (PAGE_SIZE, offset),
        ) as cur:
            rows = await cur.fetchall()

    if not rows:
        text = (
            "📋 <b>سجل العمليات الإدارية:</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "<i>لا توجد عمليات مسجلة في النظام حتى الآن.</i>"
        )
    else:
        text = (
            f"📋 <b>سجل العمليات الإدارية (صفحة {page}/{total_pages}):</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━\n\n"
        )
        for r in rows:
            admin = html.escape(r["admin_name"])
            action = html.escape(r["action_type"])
            details = html.escape(r["details"])
            timestamp = str(r["created_at"]).split(".")[0] if r["created_at"] else ""

            text += (
                f"👤 <b>{admin}</b>: <code>{action}</code>\n"
                f"   └── <i>{details}</i>\n"
                f"   └── 🕒 <code>{html.escape(timestamp)}</code>\n\n"
            )

    kb = tracking_pagination_keyboard(
        action_type="audit",
        page=page,
        total_pages=total_pages,
        switch_label="👥 الانتقال لسجل تتبع استخدام البوت",
        switch_action="tracking",
    )

    if callback.message and isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e).lower():
                logger.error("Error displaying audit log: %s", e)


@router.callback_query(AdminNav.filter(F.action.in_({"audit", "audit_log"})))
async def cb_admin_audit_log_nav(callback: CallbackQuery, callback_data: AdminNav) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    p = getattr(callback_data, "page", 1) or 1
    await render_audit_log_view(callback, page=p)


@router.callback_query(F.data.in_({"adm_audit", "adm_audit_logs"}))
async def cb_admin_audit_log_raw(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    await render_audit_log_view(callback, page=1)


async def render_bot_usage_view(event: CallbackQuery | Message, page: int = 1) -> None:
    page = max(1, page)
    user_page_size = 8

    async with get_db(config.database_path) as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bot_users (
                user_id INTEGER PRIMARY KEY,
                full_name TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                downloads_count INTEGER NOT NULL DEFAULT 0,
                is_blocked INTEGER NOT NULL DEFAULT 0
            );
        """)
        # دمج أي طالب في student_profiles لم يدخل لجدول bot_users بعد
        await conn.execute("""
            INSERT OR IGNORE INTO bot_users (user_id, full_name, first_seen, last_active)
            SELECT user_id, 'طالب مسجل', updated_at, updated_at FROM student_profiles;
        """)
        await conn.commit()

        async with conn.execute("""
            SELECT
                COUNT(*) AS total_users,
                SUM(CASE WHEN is_blocked = 0 AND last_active >= datetime('now', '-1 day') THEN 1 ELSE 0 END) AS active_24h,
                SUM(CASE WHEN is_blocked = 0 AND last_active >= datetime('now', '-7 days') THEN 1 ELSE 0 END) AS active_7d,
                SUM(CASE WHEN is_blocked = 1 THEN 1 ELSE 0 END) AS blocked_users,
                COALESCE(SUM(downloads_count), 0) AS total_downloads
            FROM bot_users;
        """) as cur:
            stats = await cur.fetchone()

        total_count = int(stats["total_users"] or 0) if stats else 0
        active_24h = int(stats["active_24h"] or 0) if stats else 0
        active_7d = int(stats["active_7d"] or 0) if stats else 0
        blocked_cnt = int(stats["blocked_users"] or 0) if stats else 0
        inactive_cnt = max(0, total_count - active_7d - blocked_cnt)
        total_downloads = int(stats["total_downloads"] or 0) if stats else 0

        total_pages = max(1, math.ceil(total_count / user_page_size))
        page = min(page, total_pages)
        offset = (page - 1) * user_page_size

        async with conn.execute(
            """
            SELECT
                u.user_id,
                u.full_name,
                u.username,
                u.last_active,
                u.downloads_count,
                u.is_blocked,
                CASE
                    WHEN u.is_blocked = 1 THEN 'blocked'
                    WHEN u.last_active >= datetime('now', '-1 day') THEN '24h'
                    WHEN u.last_active >= datetime('now', '-7 days') THEN '7d'
                    ELSE 'inactive'
                END AS status_tag,
                p.stage,
                p.course,
                d.name AS dept_name
            FROM bot_users u
            LEFT JOIN student_profiles p ON p.user_id = u.user_id
            LEFT JOIN departments d ON d.id = p.dept_id
            ORDER BY u.last_active DESC, u.user_id DESC
            LIMIT ? OFFSET ?;
            """,
            (user_page_size, offset),
        ) as cur:
            rows = await cur.fetchall()

    header = (
        f"👥 <b>إحصائيات وحسابات مستخدمي البوت (صفحة {page}/{total_pages}):</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 <b>إجمالي المستخدمين:</b> <code>{total_count}</code>\n"
        f"🟢 نشط اليوم (24 ساعة): <b>{active_24h}</b> | 🟡 آخر 7 أيام: <b>{active_7d}</b>\n"
        f"⚪ خامل (+7 أيام): <b>{inactive_cnt}</b> | 🔴 متوقف: <b>{blocked_cnt}</b>\n"
        f"📥 إجمالي الملفات المحمّلة: <b>{total_downloads}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n\n"
    )

    if not rows:
        text = header + "<i>لا يوجد مستخدمون مسجلون حالياً.</i>"
    else:
        lines = [header]
        start_num = offset + 1
        for idx, r in enumerate(rows, start_num):
            st_tag = r["status_tag"]
            icon = "🔴" if st_tag == "blocked" else ("🟢" if st_tag == "24h" else ("🟡" if st_tag == "7d" else "⚪"))
            name = html.escape(r["full_name"] or "مستخدم")
            uname = f"@{html.escape(r['username'])}" if r["username"] else "<i>بدون يوزر</i>"
            uid = r["user_id"]
            dl_cnt = int(r["downloads_count"] or 0)
            dl_str = f" • 📥 {dl_cnt}" if dl_cnt > 0 else ""

            if r["dept_name"]:
                acad_info = f"🏛️ {html.escape(r['dept_name'])} (م{r['stage']} ك{r['course']})"
            else:
                acad_info = "<i>لم يحدد القسم بعد</i>"

            ts = str(r["last_active"] or "").split(".")[0]
            lines.append(
                f"{idx}. {icon} <b>{name}</b> ({uname}) [<code>{uid}</code>]\n"
                f"   └── {acad_info}\n"
                f"   └── 🕒 <code>{html.escape(ts)}</code>{dl_str}\n"
            )
        text = "\n".join(lines)

    kb = tracking_pagination_keyboard(
        action_type="tracking",
        page=page,
        total_pages=total_pages,
        switch_label="📋 الانتقال لسجل العمليات الإدارية",
        switch_action="audit",
    )

    if isinstance(event, CallbackQuery):
        if event.message and isinstance(event.message, Message):
            try:
                await event.message.edit_text(text=text, reply_markup=kb, parse_mode="HTML")
            except TelegramBadRequest as e:
                if "message is not modified" not in str(e).lower():
                    logger.error("Error displaying usage log: %s", e)
    elif isinstance(event, Message):
        await event.answer(text=text, reply_markup=kb, parse_mode="HTML")


@router.message(Command("users"))
async def cmd_admin_users_list(message: Message) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    await render_bot_usage_view(message, page=1)


@router.callback_query(AdminNav.filter(F.action.in_({"tracking", "bot_usage"})))
async def cb_admin_bot_usage_nav(callback: CallbackQuery, callback_data: AdminNav) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    p = getattr(callback_data, "page", 1) or 1
    await render_bot_usage_view(callback, page=p)


@router.callback_query(F.data.in_({"adm_tracking", "adm_usage_logs"}))
async def cb_admin_bot_usage_raw(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        await callback.answer("ليس لديك صلاحيات المشرف.", show_alert=True)
        return

    await callback.answer()
    await render_bot_usage_view(callback, page=1)
