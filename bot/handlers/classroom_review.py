import html
import logging
import re
from html.parser import HTMLParser
from typing import Any

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.services import publishing_services
from config import config, is_admin
from database import classroom_inbox, db

logger = logging.getLogger(__name__)

router = Router(name="classroom_review_router")

CAPTION_LIMIT = 1024
TEXT_LIMIT = 4050
CALLBACK_ALERT_LIMIT = 190
FOOTER_DIVIDER = "\n━━━━━━━━━━━━━━\n"

_BOT_FOOTER_PREFIXES = (
    "⚙️ وضع التعديل",
    "📌 بيانات النشر",
    "⚠️ تنبيه: رقم مكرر",
    "✅ تم النشر",
    "🗑️ تم التجاهل",
)

CODE_TO_KIND: dict[str, str] = {
    "l": "lecture",
    "b": "lab",
    "s": "summary",
    "ls": "lab_summary",
    "g": "guide",
}

KIND_TO_CODE: dict[str, str] = {v: k for k, v in CODE_TO_KIND.items()}

KIND_ALIASES: dict[str, str] = {
    **CODE_TO_KIND,
    "lecture": "lecture",
    "lab": "lab",
    "summary": "summary",
    "lab_summary": "lab_summary",
    "guide": "guide",
    "theory": "lecture",
    "practical": "lab",
}

KIND_DISPLAY_LABELS: dict[str, str] = {
    "lecture": "📘 نظري",
    "lab": "🧪 عملي",
    "summary": "📝 ملخص نظري",
    "lab_summary": "🧪 ملخص عملي",
    "guide": "📚 مصدر",
}

ALLOWED_STEP_DELTAS = frozenset({-5, -1, 1, 5})
_HASH_RE = re.compile(r"^[A-Za-z0-9_-]{4,24}$")


# ---------------------------------------------------------------------------
# Compact Callback Protocol (< 64 bytes always)
# ---------------------------------------------------------------------------

def normalize_content_kind(raw: str | None) -> str | None:
    if raw is None:
        return None
    key = str(raw).strip().lower()
    return KIND_ALIASES.get(key)


def kind_to_code(content_kind: str) -> str:
    normalized = normalize_content_kind(content_kind)
    if not normalized:
        raise ValueError(f"Unsupported content_kind: {content_kind!r}")
    return KIND_TO_CODE[normalized]


def kind_label(content_kind: str) -> str:
    normalized = normalize_content_kind(content_kind) or "lecture"
    return KIND_DISPLAY_LABELS.get(normalized, normalized)


def cb_ok(subject_id: int, content_kind: str, lecture_num: int, h12: str) -> str:
    return f"cr:ok:{int(subject_id)}:{kind_to_code(content_kind)}:{max(1, int(lecture_num))}:{h12}"


def cb_ed(subject_id: int, content_kind: str, lecture_num: int, h12: str) -> str:
    return f"cr:ed:{int(subject_id)}:{kind_to_code(content_kind)}:{max(1, int(lecture_num))}:{h12}"


def cb_no(h12: str) -> str:
    return f"cr:no:{h12}"


def cb_step(h12: str, delta: int) -> str:
    if delta not in ALLOWED_STEP_DELTAS:
        raise ValueError(f"Invalid step delta: {delta}")
    sign = f"+{delta}" if delta > 0 else str(delta)
    return f"cr:step:{h12}:{sign}"


def cb_kind(h12: str, content_kind: str) -> str:
    return f"cr:kind:{h12}:{kind_to_code(content_kind)}"


def cb_pub(h12: str) -> str:
    return f"cr:pub:{h12}"


def cb_rep(h12: str) -> str:
    return f"cr:rep:{h12}"


def cb_inc(h12: str) -> str:
    return f"cr:inc:{h12}"


def cb_back(h12: str) -> str:
    return f"cr:back:{h12}"


# ---------------------------------------------------------------------------
# Security & Media Helpers
# ---------------------------------------------------------------------------

def _chat_matches_review_group(chat: Any, configured_chat_id: str | int | None) -> bool:
    if configured_chat_id is None or chat is None:
        return False
    raw = str(configured_chat_id).strip()
    if not raw:
        return False

    if (raw.startswith("-") and raw[1:].isdigit()) or raw.isdigit():
        return str(chat.id) == raw

    chat_username = str(getattr(chat, "username", "") or "").strip().lstrip("@").casefold()
    target_username = raw.lstrip("@").casefold()
    return bool(chat_username and target_username and chat_username == target_username)


def _is_authorized_review_callback(callback: CallbackQuery) -> bool:
    review_chat_id = getattr(config, "classroom_review_chat_id", None)
    if review_chat_id is None or str(review_chat_id).strip() == "":
        return False
    if not callback.from_user or not is_admin(callback.from_user.id):
        return False
    if not callback.message or not isinstance(callback.message, Message):
        return False
    return _chat_matches_review_group(callback.message.chat, review_chat_id)


def extract_message_media(message: Message) -> tuple[str, str] | None:
    if message.document:
        return message.document.file_id, "document"
    if message.photo:
        return message.photo[-1].file_id, "photo"
    if message.video:
        return message.video.file_id, "video"
    return None


def _is_media_message(message: Message) -> bool:
    return bool(
        message.document
        or message.photo
        or message.video
        or message.audio
        or message.voice
        or message.animation
    )


# ---------------------------------------------------------------------------
# HTML Safe Truncation & Message Editing Helpers
# ---------------------------------------------------------------------------

class _Utf16TextCounter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.units = 0

    def handle_data(self, data: str) -> None:
        self.units += len(data.encode("utf-16-le")) // 2


def _html_units(text: str) -> int:
    parser = _Utf16TextCounter()
    parser.feed(text)
    parser.close()
    return parser.units


def _truncate_html(text: str, max_len: int) -> str:
    """Truncate HTML safely by Telegram UTF-16 code units without breaking open tags."""
    if _html_units(text) <= max_len:
        return text

    suffix = "…"
    budget = max(1, max_len - 1)
    output: list[str] = []
    stack: list[str] = []
    used = 0
    tokens = re.findall(r"<[^>]*>|&(?:#\d+|#x[0-9a-fA-F]+|\w+);|[^<&]+|[<&]", text)

    for token in tokens:
        if token.startswith("<") and token.endswith(">"):
            match = re.match(r"</?([\w-]+)", token)
            if match:
                tag = match.group(1)
                if token.startswith("</"):
                    if stack and stack[-1] == tag:
                        stack.pop()
                elif not token.endswith("/>"):
                    stack.append(tag)
            output.append(token)
            continue

        if token.startswith("&") and token.endswith(";"):
            size = len(html.unescape(token).encode("utf-16-le")) // 2
            if used + size > budget:
                break
            output.append(token)
            used += size
            continue

        stopped = False
        for ch in token:
            size = len(ch.encode("utf-16-le")) // 2
            if used + size > budget:
                stopped = True
                break
            output.append(ch)
            used += size
        if stopped:
            break

    closing = "".join(f"</{tag}>" for tag in reversed(stack))
    return "".join(output) + closing + suffix


def _extract_original_plain_body(message: Message) -> str:
    raw = (message.caption if _is_media_message(message) else message.text) or ""
    if FOOTER_DIVIDER in raw:
        head, tail = raw.rsplit(FOOTER_DIVIDER, 1)
        tail_stripped = tail.lstrip()
        if any(tail_stripped.startswith(prefix) for prefix in _BOT_FOOTER_PREFIXES):
            return head.rstrip()
    return raw.rstrip()


def _compose_message_html(message: Message, footer_html: str) -> str:
    base_plain = _extract_original_plain_body(message)
    limit = CAPTION_LIMIT if _is_media_message(message) else TEXT_LIMIT

    if not base_plain:
        return _truncate_html(footer_html, limit)

    escaped_base = html.escape(base_plain)
    full = f"{escaped_base}{FOOTER_DIVIDER}{footer_html}"
    if _html_units(full) <= limit:
        return full

    # Preserve the full bot status/links footer and trim the original body if needed.
    footer_budget = _html_units(f"{FOOTER_DIVIDER}{footer_html}")
    base_budget = limit - footer_budget
    if base_budget <= 16:
        return _truncate_html(footer_html, limit)
    trimmed_base = _truncate_html(escaped_base, base_budget)
    return f"{trimmed_base}{FOOTER_DIVIDER}{footer_html}"


async def _safe_edit_review_message(
    message: Message,
    footer_html: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    body = _compose_message_html(message, footer_html)
    try:
        if _is_media_message(message):
            await message.edit_caption(
                caption=body,
                reply_markup=reply_markup,
                parse_mode="HTML",
            )
        else:
            await message.edit_text(
                text=body,
                reply_markup=reply_markup,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        raise


def _short_alert(text: str) -> str:
    clean = str(text or "").strip()
    if len(clean) <= CALLBACK_ALERT_LIMIT:
        return clean
    return clean[: CALLBACK_ALERT_LIMIT - 1] + "…"


# ---------------------------------------------------------------------------
# Keyboards
# ---------------------------------------------------------------------------

def build_main_review_keyboard(
    subject_id: int,
    content_kind: str,
    lecture_num: int,
    h12: str,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ اعتماد ونشر",
                    callback_data=cb_ok(subject_id, content_kind, lecture_num, h12),
                ),
                InlineKeyboardButton(
                    text="✏️ تعديل",
                    callback_data=cb_ed(subject_id, content_kind, lecture_num, h12),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🗑️ تجاهل",
                    callback_data=cb_no(h12),
                ),
            ],
        ]
    )


def build_inline_editor_keyboard(
    h12: str,
    content_kind: str,
    lecture_num: int,
) -> InlineKeyboardMarkup:
    current_kind = normalize_content_kind(content_kind) or "lecture"
    current_num = max(1, int(lecture_num or 1))

    def _kind_btn(target_kind: str) -> InlineKeyboardButton:
        prefix = "✅ " if target_kind == current_kind else ""
        return InlineKeyboardButton(
            text=f"{prefix}{KIND_DISPLAY_LABELS[target_kind]}",
            callback_data=cb_kind(h12, target_kind),
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="-5", callback_data=cb_step(h12, -5)),
                InlineKeyboardButton(text="-1", callback_data=cb_step(h12, -1)),
                InlineKeyboardButton(text=f"رقم: {current_num}", callback_data="cr:noop"),
                InlineKeyboardButton(text="+1", callback_data=cb_step(h12, 1)),
                InlineKeyboardButton(text="+5", callback_data=cb_step(h12, 5)),
            ],
            [
                _kind_btn("lecture"),
                _kind_btn("lab"),
                _kind_btn("guide"),
            ],
            [
                _kind_btn("summary"),
                _kind_btn("lab_summary"),
            ],
            [
                InlineKeyboardButton(
                    text="✅ اعتماد ونشر الآن",
                    callback_data=cb_pub(h12),
                ),
                InlineKeyboardButton(
                    text="🔙 رجوع",
                    callback_data=cb_back(h12),
                ),
            ],
        ]
    )


def build_collision_keyboard(
    subject_id: int,
    content_kind: str,
    lecture_num: int,
    h12: str,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 استبدال الملف القديم",
                    callback_data=cb_rep(h12),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="➕ نشر بالرقم التالي",
                    callback_data=cb_inc(h12),
                ),
                InlineKeyboardButton(
                    text="✏️ تعديل",
                    callback_data=cb_ed(subject_id, content_kind, lecture_num, h12),
                ),
            ],
        ]
    )


# ---------------------------------------------------------------------------
# Status / Footer Formatting & DB Helpers
# ---------------------------------------------------------------------------

def _status_already_handled_message(item: dict | None) -> str:
    if not item:
        return "ℹ️ تم التعامل مع هذا الملف مسبقاً."
    status = str(item.get("status") or "").lower()
    handler = str(item.get("handled_by_name") or "").strip() or "مشرف آخر"
    if status == "processing":
        return f"⏳ الملف قيد النشر حالياً بواسطة {handler}."
    if status == "approved":
        return f"✅ تم نشر هذا الملف مسبقاً بواسطة {handler}."
    if status == "rejected":
        return f"🗑️ تم تجاهل هذا الملف مسبقاً بواسطة {handler}."
    return f"ℹ️ حالة الملف الحالية: {status}."


def _render_edit_footer(subject_name: str, content_kind: str, lecture_num: int) -> str:
    return (
        "⚙️ <b>وضع التعديل</b>\n"
        f"• المادة: <b>{html.escape(subject_name)}</b>\n"
        f"• النوع: <b>{html.escape(kind_label(content_kind))}</b>\n"
        f"• الرقم: <b>#{int(lecture_num)}</b>"
    )


def _render_review_footer(subject_name: str, content_kind: str, lecture_num: int) -> str:
    return (
        "📌 <b>بيانات النشر</b>\n"
        f"• المادة: <b>{html.escape(subject_name)}</b>\n"
        f"• النوع: <b>{html.escape(kind_label(content_kind))}</b>\n"
        f"• الرقم: <b>#{int(lecture_num)}</b>"
    )


def _render_collision_footer(
    subject_name: str,
    content_kind: str,
    lecture_num: int,
    next_num: int,
) -> str:
    return (
        "⚠️ <b>تنبيه: رقم مكرر</b>\n"
        f"يوجد ملف منشور مسبقاً لمادة <b>{html.escape(subject_name)}</b> "
        f"({html.escape(kind_label(content_kind))} #{int(lecture_num)}).\n"
        f"اختر الاستبدال أو النشر بالرقم التالي المتاح (<b>#{int(next_num)}</b>) أو التعديل."
    )


def _render_approved_footer(
    admin_name: str,
    subject_name: str,
    content_kind: str,
    lecture_num: int,
    post_url: str | None,
    subject_index_url: str | None,
) -> str:
    lines = [
        f"✅ <b>تم النشر بواسطة {html.escape(admin_name)}</b>",
        f"• {html.escape(subject_name)} — {html.escape(kind_label(content_kind))} #{int(lecture_num)}",
    ]
    links: list[str] = []
    if post_url:
        links.append(f'<a href="{html.escape(post_url, quote=True)}">🔗 عرض المنشور</a>')
    if subject_index_url:
        links.append(f'<a href="{html.escape(subject_index_url, quote=True)}">📑 فهرس المادة</a>')
    if links:
        lines.append(" • ".join(links))
    return "\n".join(lines)


def _render_rejected_footer(admin_name: str) -> str:
    return f"🗑️ <b>تم التجاهل بواسطة {html.escape(admin_name)}</b>"


async def _find_next_available_number(
    db_path: str,
    subject_id: int,
    content_kind: str,
    after_num: int,
) -> int:
    """Return the smallest available item_number strictly greater than after_num."""
    occupied_ranges: list[tuple[int, int]] = []
    async with db.get_db(db_path) as conn:
        async with conn.execute(
            """
            SELECT item_number, COALESCE(number_end, 0) AS number_end
            FROM lectures
            WHERE subject_id = ? AND content_kind = ?
            ORDER BY item_number ASC;
            """,
            (int(subject_id), str(content_kind)),
        ) as cur:
            for row in await cur.fetchall():
                start = int(row["item_number"] or 0)
                end = max(start, int(row["number_end"] or 0))
                if start > 0:
                    occupied_ranges.append((start, end))

    candidate = max(1, int(after_num)) + 1
    while True:
        blocked = False
        for start, end in occupied_ranges:
            if start <= candidate <= end:
                candidate = end + 1
                blocked = True
                break
        if not blocked:
            return candidate


async def _ensure_item_from_initial_payload(
    *,
    subject_id: int,
    content_kind: str,
    lecture_num: int,
    h12: str,
    message_id: int,
) -> dict | None:
    item, _ = await classroom_inbox.create_inbox_item(
        db_path=config.database_path,
        file_hash=h12,
        subject_id=subject_id,
        branch=content_kind,
        lecture_num=max(1, lecture_num),
        message_id=message_id,
    )
    if item and item.get("message_id") is None and message_id:
        await classroom_inbox.update_item_message_id(config.database_path, h12, message_id)
        item["message_id"] = message_id
    return item


def _parse_int(value: str) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _valid_hash(h12: str) -> bool:
    return bool(_HASH_RE.fullmatch(str(h12 or "")))


# ---------------------------------------------------------------------------
# Core Publish Execution Flow (cr:ok / cr:pub / cr:rep / cr:inc)
# ---------------------------------------------------------------------------

async def _execute_publish_flow(
    callback: CallbackQuery,
    bot: Bot,
    item: dict,
    *,
    mode: str,  # "ok" | "pub" | "rep" | "inc"
) -> None:
    message = callback.message
    if not isinstance(message, Message):
        await callback.answer("❌ تعذر الوصول إلى رسالة المراجعة.", show_alert=True)
        return

    media = extract_message_media(message)
    if not media:
        await callback.answer(
            "❌ لا يوجد ملف مرفق بهذه الرسالة (مستند أو صورة أو فيديو).",
            show_alert=True,
        )
        return
    file_id, content_type = media

    h12 = str(item["file_hash"])
    raw_subject_id = item.get("subject_id")
    if raw_subject_id is None:
        await callback.answer("❌ لم يتم تحديد المادة لهذا الملف.", show_alert=True)
        return
    subject_id = int(raw_subject_id)

    content_kind = normalize_content_kind(item.get("branch"))
    if not content_kind:
        await callback.answer("❌ نوع المحتوى غير صالح في سجل الملف.", show_alert=True)
        return

    item_number = max(1, int(item.get("lecture_num") or 1))

    subject = await db.get_subject_by_id(config.database_path, subject_id)
    if not subject:
        await callback.answer("❌ المادة غير موجودة في قاعدة البيانات.", show_alert=True)
        return

    dept_id = int(subject["department_id"])
    dept_name = str(subject.get("department_name") or "").strip()
    subject_name = str(subject["name"]).strip()

    admin_id = int(callback.from_user.id)
    admin_name = str(callback.from_user.full_name or callback.from_user.username or admin_id).strip()

    # Atomic lock: prevents double-publishing when two admins click simultaneously.
    claimed = await classroom_inbox.try_claim_item(
        db_path=config.database_path,
        file_hash=h12,
        handled_by=admin_id,
        handled_by_name=admin_name,
        target_status="processing",
    )
    if not claimed:
        current = await classroom_inbox.get_item_by_hash(config.database_path, h12)
        await callback.answer(_short_alert(_status_already_handled_message(current)), show_alert=True)
        return

    # Refresh effective values from the claimed row.
    content_kind = normalize_content_kind(claimed.get("branch")) or content_kind
    item_number = max(1, int(claimed.get("lecture_num") or item_number))

    try:
        existing = await publishing_services.check_lecture_conflict(
            subject_id=subject_id,
            content_kind=content_kind,
            item_number=item_number,
        )

        replace_mode = False
        existing_message_id: int | None = None

        if mode == "rep":
            replace_mode = True
            if existing and existing.get("message_id"):
                existing_message_id = int(existing["message_id"])
        elif mode == "inc":
            next_num = await _find_next_available_number(
                config.database_path,
                subject_id=subject_id,
                content_kind=content_kind,
                after_num=item_number,
            )
            item_number = next_num
            await classroom_inbox.update_item_metadata(
                config.database_path,
                h12,
                lecture_num=item_number,
                allowed_statuses=("processing",),
            )
        elif existing is not None:
            # Collision detected on normal publish: release lock back to pending and ask admin.
            await classroom_inbox.release_claimed_item(
                config.database_path,
                h12,
                handled_by=admin_id,
            )
            next_num = await _find_next_available_number(
                config.database_path,
                subject_id=subject_id,
                content_kind=content_kind,
                after_num=item_number,
            )
            await _safe_edit_review_message(
                message,
                _render_collision_footer(subject_name, content_kind, item_number, next_num),
                reply_markup=build_collision_keyboard(subject_id, content_kind, item_number, h12),
            )
            await callback.answer("⚠️ يوجد ملف منشور مسبقاً بنفس الرقم.", show_alert=False)
            return

        result = await publishing_services.publish_lecture(
            bot=bot,
            admin_id=admin_id,
            admin_name=admin_name,
            file_id=file_id,
            content_type=content_type,
            dept_id=dept_id,
            dept_name=dept_name,
            subject_id=subject_id,
            subject_name=subject_name,
            content_kind=content_kind,
            item_number=item_number,
            silent=False,
            replace_mode=replace_mode,
            existing_message_id=existing_message_id,
        )

        if result and result.success:
            await classroom_inbox.finalize_item(
                db_path=config.database_path,
                file_hash=h12,
                status="approved",
                handled_by=admin_id,
                handled_by_name=admin_name,
            )
            await _safe_edit_review_message(
                message,
                _render_approved_footer(
                    admin_name=admin_name,
                    subject_name=subject_name,
                    content_kind=content_kind,
                    lecture_num=item_number,
                    post_url=result.post_url,
                    subject_index_url=result.subject_index_url,
                ),
                reply_markup=None,
            )
            await callback.answer("✅ تم النشر وتحديث فهرس المادة بنجاح.", show_alert=False)
            return

        err_msg = (result.error_message if result else None) or "فشل نشر الملف في القناة."
        logger.error(
            "Classroom review publish failed for hash=%s subject_id=%s kind=%s num=%s: %s",
            h12,
            subject_id,
            content_kind,
            item_number,
            err_msg,
        )
        await classroom_inbox.release_claimed_item(
            config.database_path,
            h12,
            handled_by=admin_id,
        )
        await callback.answer(_short_alert(f"❌ فشل النشر: {err_msg}"), show_alert=True)

    except Exception as exc:
        logger.exception(
            "Unhandled error during classroom review publish for hash=%s: %s",
            h12,
            exc,
        )
        try:
            await classroom_inbox.release_claimed_item(
                config.database_path,
                h12,
                handled_by=admin_id,
            )
        except Exception:
            logger.exception("Failed to release classroom_inbox claim for hash=%s", h12)
        await callback.answer(
            _short_alert(f"❌ حدث خطأ أثناء النشر: {exc}"),
            show_alert=True,
        )


# ---------------------------------------------------------------------------
# Main Callback Entrypoint (all cr:* callbacks)
# ---------------------------------------------------------------------------

@router.callback_query(F.data.startswith("cr:"))
async def handle_classroom_review_callback(callback: CallbackQuery, bot: Bot) -> None:
    if not _is_authorized_review_callback(callback):
        await callback.answer("⛔ هذا الإجراء متاح للأدمنية فقط.", show_alert=True)
        return

    data = str(callback.data or "").strip()
    if data == "cr:noop":
        await callback.answer()
        return

    parts = data.split(":")
    if len(parts) < 3 or parts[0] != "cr":
        await callback.answer("⚠️ صيغة الأمر غير صالحة.", show_alert=True)
        return

    action = parts[1]
    message = callback.message
    assert isinstance(message, Message)

    # 1) Initial actions carrying full payload from GAS: cr:ok / cr:ed
    if action in ("ok", "ed"):
        if len(parts) != 6:
            await callback.answer("⚠️ بيانات الزر غير مكتملة.", show_alert=True)
            return
        subject_id = _parse_int(parts[2])
        content_kind = normalize_content_kind(parts[3])
        lecture_num = _parse_int(parts[4])
        h12 = parts[5]

        if not subject_id or subject_id <= 0 or not content_kind or not lecture_num or lecture_num <= 0 or not _valid_hash(h12):
            await callback.answer("⚠️ بيانات الزر غير صالحة.", show_alert=True)
            return

        subject = await db.get_subject_by_id(config.database_path, subject_id)
        if not subject:
            await callback.answer("❌ المادة غير موجودة في قاعدة البيانات.", show_alert=True)
            return

        item = await _ensure_item_from_initial_payload(
            subject_id=subject_id,
            content_kind=content_kind,
            lecture_num=lecture_num,
            h12=h12,
            message_id=message.message_id,
        )
        if not item:
            await callback.answer("❌ تعذر تهيئة سجل المراجعة.", show_alert=True)
            return

        if action == "ok":
            await _execute_publish_flow(callback, bot, item, mode="ok")
            return

        # action == "ed": Open inline stepper editor
        if item.get("status") != "pending":
            await callback.answer(_short_alert(_status_already_handled_message(item)), show_alert=True)
            return

        eff_kind = normalize_content_kind(item.get("branch")) or content_kind
        eff_num = max(1, int(item.get("lecture_num") or lecture_num))
        await _safe_edit_review_message(
            message,
            _render_edit_footer(str(subject["name"]), eff_kind, eff_num),
            reply_markup=build_inline_editor_keyboard(h12, eff_kind, eff_num),
        )
        await callback.answer()
        return

    # 2) Ignore / Reject: cr:no:<h12>
    if action == "no":
        if len(parts) != 3 or not _valid_hash(parts[2]):
            await callback.answer("⚠️ بيانات الزر غير صالحة.", show_alert=True)
            return
        h12 = parts[2]
        await classroom_inbox.create_inbox_item(
            db_path=config.database_path,
            file_hash=h12,
            message_id=message.message_id,
        )
        admin_id = int(callback.from_user.id)
        admin_name = str(callback.from_user.full_name or callback.from_user.username or admin_id).strip()
        claimed = await classroom_inbox.try_claim_item(
            db_path=config.database_path,
            file_hash=h12,
            handled_by=admin_id,
            handled_by_name=admin_name,
            target_status="rejected",
        )
        if not claimed:
            current = await classroom_inbox.get_item_by_hash(config.database_path, h12)
            await callback.answer(_short_alert(_status_already_handled_message(current)), show_alert=True)
            return

        await _safe_edit_review_message(
            message,
            _render_rejected_footer(admin_name),
            reply_markup=None,
        )
        await callback.answer("🗑️ تم تجاهل الملف.", show_alert=False)
        return

    # 3) Inline Stepper number delta: cr:step:<h12>:<delta>
    if action == "step":
        if len(parts) != 4 or not _valid_hash(parts[2]):
            await callback.answer("⚠️ بيانات التعديل غير صالحة.", show_alert=True)
            return
        h12 = parts[2]
        delta = _parse_int(parts[3])
        if delta not in ALLOWED_STEP_DELTAS:
            await callback.answer("⚠️ مقدار التعديل غير مسموح.", show_alert=True)
            return

        item = await classroom_inbox.get_item_by_hash(config.database_path, h12)
        if not item:
            await callback.answer("⚠️ لم يُعثر على سجل هذا الملف.", show_alert=True)
            return
        if item.get("status") != "pending":
            await callback.answer(_short_alert(_status_already_handled_message(item)), show_alert=True)
            return

        new_num = max(1, int(item.get("lecture_num") or 1) + delta)
        updated = await classroom_inbox.update_item_metadata(
            config.database_path,
            h12,
            lecture_num=new_num,
        )
        if not updated:
            current = await classroom_inbox.get_item_by_hash(config.database_path, h12)
            await callback.answer(_short_alert(_status_already_handled_message(current)), show_alert=True)
            return

        subject = (
            await db.get_subject_by_id(config.database_path, int(updated["subject_id"]))
            if updated.get("subject_id") is not None
            else None
        )
        subj_name = str(subject["name"]) if subject else "المادة"
        eff_kind = normalize_content_kind(updated.get("branch")) or "lecture"
        await _safe_edit_review_message(
            message,
            _render_edit_footer(subj_name, eff_kind, new_num),
            reply_markup=build_inline_editor_keyboard(h12, eff_kind, new_num),
        )
        await callback.answer()
        return

    # 4) Inline Stepper kind change: cr:kind:<h12>:<k>
    if action == "kind":
        if len(parts) != 4 or not _valid_hash(parts[2]):
            await callback.answer("⚠️ بيانات النوع غير صالحة.", show_alert=True)
            return
        h12 = parts[2]
        new_kind = normalize_content_kind(parts[3])
        if not new_kind:
            await callback.answer("⚠️ نوع المحتوى غير مدعوم.", show_alert=True)
            return

        item = await classroom_inbox.get_item_by_hash(config.database_path, h12)
        if not item:
            await callback.answer("⚠️ لم يُعثر على سجل هذا الملف.", show_alert=True)
            return
        if item.get("status") != "pending":
            await callback.answer(_short_alert(_status_already_handled_message(item)), show_alert=True)
            return

        updated = await classroom_inbox.update_item_metadata(
            config.database_path,
            h12,
            branch=new_kind,
        )
        if not updated:
            current = await classroom_inbox.get_item_by_hash(config.database_path, h12)
            await callback.answer(_short_alert(_status_already_handled_message(current)), show_alert=True)
            return

        subject = (
            await db.get_subject_by_id(config.database_path, int(updated["subject_id"]))
            if updated.get("subject_id") is not None
            else None
        )
        subj_name = str(subject["name"]) if subject else "المادة"
        eff_num = max(1, int(updated.get("lecture_num") or 1))
        await _safe_edit_review_message(
            message,
            _render_edit_footer(subj_name, new_kind, eff_num),
            reply_markup=build_inline_editor_keyboard(h12, new_kind, eff_num),
        )
        await callback.answer()
        return

    # 5) Back to main review view: cr:back:<h12>
    if action == "back":
        if len(parts) != 3 or not _valid_hash(parts[2]):
            await callback.answer("⚠️ بيانات الزر غير صالحة.", show_alert=True)
            return
        h12 = parts[2]
        item = await classroom_inbox.get_item_by_hash(config.database_path, h12)
        if not item:
            await callback.answer("⚠️ لم يُعثر على سجل هذا الملف.", show_alert=True)
            return
        if item.get("status") != "pending":
            await callback.answer(_short_alert(_status_already_handled_message(item)), show_alert=True)
            return

        subject_id = int(item.get("subject_id") or 0)
        subject = await db.get_subject_by_id(config.database_path, subject_id) if subject_id else None
        if not subject:
            await callback.answer("❌ المادة غير موجودة في قاعدة البيانات.", show_alert=True)
            return

        eff_kind = normalize_content_kind(item.get("branch")) or "lecture"
        eff_num = max(1, int(item.get("lecture_num") or 1))
        await _safe_edit_review_message(
            message,
            _render_review_footer(str(subject["name"]), eff_kind, eff_num),
            reply_markup=build_main_review_keyboard(subject_id, eff_kind, eff_num, h12),
        )
        await callback.answer()
        return

    # 6) Publish from stored record / Replace / Auto-increment: cr:pub / cr:rep / cr:inc
    if action in ("pub", "rep", "inc"):
        if len(parts) != 3 or not _valid_hash(parts[2]):
            await callback.answer("⚠️ بيانات الزر غير صالحة.", show_alert=True)
            return
        h12 = parts[2]
        item = await classroom_inbox.get_item_by_hash(config.database_path, h12)
        if not item:
            await callback.answer("⚠️ لم يُعثر على سجل هذا الملف.", show_alert=True)
            return
        await _execute_publish_flow(callback, bot, item, mode=action)
        return

    await callback.answer("⚠️ أمر غير معروف.", show_alert=True)


__all__ = [
    "CODE_TO_KIND",
    "KIND_TO_CODE",
    "KIND_DISPLAY_LABELS",
    "build_collision_keyboard",
    "build_inline_editor_keyboard",
    "build_main_review_keyboard",
    "cb_back",
    "cb_ed",
    "cb_inc",
    "cb_kind",
    "cb_no",
    "cb_ok",
    "cb_pub",
    "cb_rep",
    "cb_step",
    "extract_message_media",
    "kind_label",
    "kind_to_code",
    "normalize_content_kind",
    "router",
]
