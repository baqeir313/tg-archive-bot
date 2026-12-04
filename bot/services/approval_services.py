import html
import logging
import re
import unicodedata

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import config
from database import db
from database import approvals as approval_db
from database.connections import get_db
from database.message_registry import get_registered_messages
from bot.services import index_manager, main_index_manager


logger = logging.getLogger(__name__)

REQUEST_LABELS = {
    "delete_department": "حذف قسم شامل",
    "delete_subject": "حذف مادة شامل",
    "delete_lecture": "حذف ملف",
}


def owner_decision_keyboard(request_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ موافقة وتنفيذ",
                    callback_data=f"approval:approve:{int(request_id)}",
                ),
                InlineKeyboardButton(
                    text="❌ رفض الطلب",
                    callback_data=f"approval:reject:{int(request_id)}",
                ),
            ]
        ]
    )


def render_request(request: dict) -> str:
    label = REQUEST_LABELS.get(request.get("request_type"), request.get("request_type") or "طلب")
    return (
        "🗑️ <b>طلب حذف جديد يحتاج موافقتك</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• الطلب: <b>{html.escape(str(label))}</b>\n"
        f"• الهدف: <b>{html.escape(str(request.get('target_label') or request.get('target_id')))}</b>\n"
        f"• مقدم الطلب: {html.escape(str(request.get('requested_name') or 'مشرف'))} "
        f"[<code>{int(request.get('requested_by') or 0)}</code>]\n"
        f"• رقم الطلب: <code>{int(request.get('id') or 0)}</code>\n"
        f"• الوقت: <code>{html.escape(str(request.get('created_at') or ''))}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "لن يحدث أي حذف قبل الموافقة والتنفيذ بنجاح."
    )


async def request_deletion(
    bot: Bot,
    request_type: str,
    target_id: int,
    target_label: str,
    requested_by: int,
    requested_name: str,
    payload: dict | None = None,
) -> tuple[dict, bool]:
    request, created = await approval_db.create_request(
        config.database_path,
        request_type=request_type,
        target_id=target_id,
        target_label=target_label,
        requested_by=requested_by,
        requested_name=requested_name,
        payload=payload,
    )
    if created:
        message = await bot.send_message(
            chat_id=config.owner_id,
            text=render_request(request),
            reply_markup=owner_decision_keyboard(int(request["id"])),
            parse_mode="HTML",
        )
        await approval_db.set_owner_message(
            config.database_path,
            int(request["id"]),
            int(message.message_id),
        )
    return request, created


def _chat_id(value: str | int) -> str | int:
    text = str(value or "").strip()
    return int(text) if text.lstrip("-").isdigit() else text


async def _delete_telegram_message(bot: Bot, channel_id: str | int, message_id: int) -> None:
    if not channel_id or int(message_id or 0) <= 0:
        return
    try:
        await bot.delete_message(
            chat_id=_chat_id(channel_id),
            message_id=int(message_id),
        )
    except Exception as error:
        if not any(
            marker in str(error).lower()
            for marker in ("message to delete not found", "message_id_invalid")
        ):
            logger.warning(
                "Could not delete Telegram message %s/%s: %s",
                channel_id,
                message_id,
                error,
            )


async def _delete_subject_messages(bot: Bot, subject: dict) -> None:
    subject_id = int(subject["id"])
    locations: set[tuple[str, int]] = set()
    index_message_id = int(subject.get("index_message_id") or 0)
    if index_message_id:
        locations.add((str(config.index_channel_id), index_message_id))
    lectures = await db.get_lectures_for_subject(config.database_path, subject_id)
    for lecture in lectures:
        lecture_id = int(lecture.get("id") or 0)
        if lecture.get("message_id"):
            locations.add(
                (
                    str(lecture.get("channel_id") or config.index_channel_id),
                    int(lecture["message_id"]),
                )
            )
        if lecture_id:
            for record in await get_registered_messages(
                config.database_path,
                "lecture",
                lecture_id,
            ):
                if int(record.get("message_id") or 0) > 0:
                    locations.add(
                        (str(record.get("channel_id") or ""), int(record["message_id"]))
                    )
    for channel_id, message_id in locations:
        await _delete_telegram_message(bot, channel_id, message_id)


async def _exam_rows_for_subjects(subject_ids: list[int]) -> tuple[list[dict], list[dict]]:
    if not subject_ids:
        return [], []
    from database import exam_hub as exam_hub_db

    await exam_hub_db.init_exam_hub_schema(config.database_path)
    placeholders = ",".join("?" for _ in subject_ids)
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            f"""
            SELECT DISTINCT b.id, b.scope_mode, b.channel_id,
                   b.schedule_message_id
            FROM exam_bundles AS b
            JOIN exam_summaries AS es ON es.bundle_id = b.id
            WHERE es.subject_id IN ({placeholders});
            """,
            tuple(subject_ids),
        ) as cursor:
            bundles = [dict(row) for row in await cursor.fetchall()]
        async with conn.execute(
            f"""
            SELECT esf.*, b.scope_mode, es.bundle_id,
                   es.subject_id, es.id AS source_summary_id,
                   s.name AS subject_name
            FROM exam_summary_files AS esf
            JOIN exam_summaries AS es ON es.id = esf.summary_id
            JOIN exam_bundles AS b ON b.id = es.bundle_id
            JOIN subjects AS s ON s.id = es.subject_id
            WHERE es.subject_id IN ({placeholders});
            """,
            tuple(subject_ids),
        ) as cursor:
            files = [dict(row) for row in await cursor.fetchall()]
    return bundles, files


def _subject_key(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = re.sub(r"[\u064b-\u065f\u0670\u0640]", "", text)
    text = text.translate(str.maketrans("أإآٱىة", "اااايه"))
    text = re.sub(r"[^0-9a-z\u0600-\u06ff]+", " ", text.casefold())
    return " ".join(text.split())


async def _preserve_shared_exam_files(
    deleted_subject_ids: list[int],
    exam_files: list[dict],
) -> list[dict]:
    """Move shared attachment metadata to a surviving duplicate subject.

    Global bundles store one logical summary against every matching subject in
    the departments. If the row that owns the attachment list is deleted, the
    files must either be reassigned to a surviving subject or removed when no
    matching subject remains.
    """
    deleted_ids = {int(value) for value in deleted_subject_ids}
    shared = [
        item
        for item in exam_files
        if str(item.get("scope_mode") or "") == "all"
    ]
    if not deleted_ids or not shared:
        return []

    by_summary: dict[int, list[dict]] = {}
    for item in shared:
        by_summary.setdefault(int(item["source_summary_id"]), []).append(item)

    orphaned: list[dict] = []
    async with get_db(config.database_path) as conn:
        await conn.execute("BEGIN IMMEDIATE;")
        for source_summary_id, rows in by_summary.items():
            first = rows[0]
            async with conn.execute(
                """
                SELECT es.id AS summary_id, es.subject_id, s.name AS subject_name
                FROM exam_summaries AS es
                JOIN subjects AS s ON s.id = es.subject_id
                WHERE es.bundle_id = ? AND es.id != ?
                ORDER BY es.id;
                """,
                (int(first["bundle_id"]), source_summary_id),
            ) as cursor:
                candidates = [dict(row) for row in await cursor.fetchall()]
            source_key = _subject_key(str(first.get("subject_name") or ""))
            target = next(
                (
                    item
                    for item in candidates
                    if int(item["subject_id"]) not in deleted_ids
                    and _subject_key(str(item.get("subject_name") or "")) == source_key
                ),
                None,
            )
            if not target:
                orphaned.extend(rows)
                continue

            target_summary_id = int(target["summary_id"])
            async with conn.execute(
                """
                SELECT id, position, channel_id, message_id,
                       main_channel_id, main_message_id
                FROM exam_summary_files
                WHERE summary_id = ?
                ORDER BY position, id;
                """,
                (target_summary_id,),
            ) as cursor:
                target_files = [dict(row) for row in await cursor.fetchall()]
            known_locations = {
                (
                    str(item.get("channel_id") or ""),
                    int(item.get("message_id") or 0),
                    str(item.get("main_channel_id") or ""),
                    int(item.get("main_message_id") or 0),
                )
                for item in target_files
            }
            next_position = max(
                (int(item.get("position") or 0) for item in target_files),
                default=0,
            )
            for item in sorted(
                rows,
                key=lambda row: (
                    int(row.get("position") or 0),
                    int(row["id"]),
                ),
            ):
                location = (
                    str(item.get("channel_id") or ""),
                    int(item.get("message_id") or 0),
                    str(item.get("main_channel_id") or ""),
                    int(item.get("main_message_id") or 0),
                )
                if location in known_locations:
                    await conn.execute(
                        "DELETE FROM exam_summary_files WHERE id = ?;",
                        (int(item["id"]),),
                    )
                    continue
                next_position += 1
                await conn.execute(
                    """
                    UPDATE exam_summary_files
                    SET summary_id = ?, position = ?
                    WHERE id = ?;
                    """,
                    (target_summary_id, next_position, int(item["id"])),
                )
                known_locations.add(location)
        await conn.commit()
    return orphaned


async def _sync_affected_exam_bundles(bot: Bot, bundle_ids: set[int]) -> None:
    if not bundle_ids:
        return
    from bot.services import exam_hub

    for bundle_id in sorted(bundle_ids):
        try:
            await exam_hub.sync_bundle_caption(bot, config.database_path, bundle_id)
        except ValueError:
            pass
        except Exception:
            logger.warning("Could not synchronize exam bundle %s", bundle_id, exc_info=True)
    try:
        await exam_hub.sync_exam_bank(bot, config.database_path)
    except Exception:
        logger.warning("Could not synchronize exam bank after deletion", exc_info=True)


async def _delete_department(bot: Bot, request: dict) -> str:
    department_id = int(request["target_id"])
    department = await db.get_department_by_id(config.database_path, department_id)
    if not department:
        raise ValueError("القسم محذوف مسبقاً أو غير موجود.")
    subjects = await db.get_all_subjects_for_department(config.database_path, department_id)
    subject_ids = [int(subject["id"]) for subject in subjects]
    exam_bundles, exam_files = await _exam_rows_for_subjects(subject_ids)
    async with get_db(config.database_path) as conn:
        async with conn.execute(
            """
            SELECT id, scope_mode, channel_id, schedule_message_id
            FROM exam_bundles
            WHERE scope_mode = 'department' AND department_id = ?;
            """,
            (department_id,),
        ) as cursor:
            owned_bundles = [dict(row) for row in await cursor.fetchall()]
    known_bundle_ids = {int(bundle["id"]) for bundle in exam_bundles}
    exam_bundles.extend(
        bundle for bundle in owned_bundles if int(bundle["id"]) not in known_bundle_ids
    )
    shared_orphans = await _preserve_shared_exam_files(subject_ids, exam_files)
    removable_shared_ids = {int(item["id"]) for item in shared_orphans}
    for subject in subjects:
        await _delete_subject_messages(bot, subject)
    # Files belonging to a department-only exam bundle are not shared, so
    # remove both library originals and main-channel copies.  Global bundle
    # uploads remain because another department may still reference them.
    for item in exam_files:
        if (
            str(item.get("scope_mode") or "") != "department"
            and int(item["id"]) not in removable_shared_ids
        ):
            continue
        await _delete_telegram_message(bot, item.get("channel_id") or "", item.get("message_id") or 0)
        await _delete_telegram_message(bot, item.get("main_channel_id") or "", item.get("main_message_id") or 0)
    for bundle in exam_bundles:
        if str(bundle.get("scope_mode") or "") == "department":
            await _delete_telegram_message(
                bot,
                bundle.get("channel_id") or config.main_channel_id,
                bundle.get("schedule_message_id") or 0,
            )
    department_index = await db.get_index_message(
        config.database_path,
        f"dept_{department_id}",
    )
    if department_index:
        await _delete_telegram_message(
            bot,
            department_index.get("channel_id") or config.main_channel_id,
            int(department_index.get("message_id") or 0),
        )
    deleted = await db.delete_department(config.database_path, department_id)
    if not deleted:
        raise RuntimeError("تعذر حذف القسم من قاعدة البيانات.")
    await main_index_manager.sync_main_index(bot, force_recreate=False)
    await _sync_affected_exam_bundles(
        bot,
        {
            int(bundle["id"])
            for bundle in exam_bundles
            if str(bundle.get("scope_mode") or "") == "all"
        },
    )
    return f"تم حذف قسم {department['name']} وجميع سجلاته."


async def _delete_subject(bot: Bot, request: dict) -> str:
    subject_id = int(request["target_id"])
    subject = await db.get_subject_by_id(config.database_path, subject_id)
    if not subject:
        raise ValueError("المادة محذوفة مسبقاً أو غير موجودة.")
    exam_bundles, exam_files = await _exam_rows_for_subjects([subject_id])
    shared_orphans = await _preserve_shared_exam_files([subject_id], exam_files)
    removable_shared_ids = {int(item["id"]) for item in shared_orphans}
    await _delete_subject_messages(bot, subject)
    for item in exam_files:
        if (
            str(item.get("scope_mode") or "") != "department"
            and int(item["id"]) not in removable_shared_ids
        ):
            continue
        await _delete_telegram_message(bot, item.get("channel_id") or "", item.get("message_id") or 0)
        await _delete_telegram_message(bot, item.get("main_channel_id") or "", item.get("main_message_id") or 0)
    deleted = await db.delete_subject(config.database_path, subject_id)
    if not deleted:
        raise RuntimeError("تعذر حذف المادة من قاعدة البيانات.")
    department_id = int(subject.get("department_id") or 0)
    if department_id:
        await index_manager.update_department_combined_index(bot, department_id)
    await main_index_manager.sync_main_index(bot, force_recreate=False)
    await _sync_affected_exam_bundles(
        bot,
        {int(bundle["id"]) for bundle in exam_bundles},
    )
    return f"تم حذف مادة {subject['name']} وجميع سجلاتها."


async def _delete_lecture(bot: Bot, request: dict) -> str:
    from bot.services import lecture_services

    result = await lecture_services.delete_lecture(
        bot=bot,
        admin_id=int(config.owner_id),
        admin_name="Owner approval",
        lecture_id=int(request["target_id"]),
    )
    if not result.success:
        raise RuntimeError(result.error_message or "تعذر حذف الملف.")
    return "تم حذف الملف ونسخه المنشورة وتحديث الفهارس."


async def execute_request(bot: Bot, request: dict) -> str:
    request_type = str(request.get("request_type") or "")
    if request_type == "delete_department":
        return await _delete_department(bot, request)
    if request_type == "delete_subject":
        return await _delete_subject(bot, request)
    if request_type == "delete_lecture":
        return await _delete_lecture(bot, request)
    raise ValueError("نوع طلب الحذف غير مدعوم.")


async def delete_now(bot: Bot, request_type: str, target_id: int) -> str:
    """Run the same verified cleanup path for a direct owner deletion."""
    return await execute_request(
        bot,
        {
            "request_type": request_type,
            "target_id": int(target_id),
            "requested_by": int(config.owner_id),
        },
    )


async def notify_requester(bot: Bot, request: dict, text: str) -> None:
    try:
        await bot.send_message(
            chat_id=int(request["requested_by"]),
            text=text,
            parse_mode="HTML",
        )
    except Exception:
        logger.warning("Could not notify deletion requester %s", request.get("requested_by"), exc_info=True)


__all__ = [
    "execute_request",
    "delete_now",
    "notify_requester",
    "owner_decision_keyboard",
    "render_request",
    "request_deletion",
]
