import asyncio
import logging
from typing import Any
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter

from config import config
from database.connections import get_db
from database.pinning import set_message_pinned
from database.templates import get_resolved_template
from database.message_registry import get_subject_lecture_messages
from bot.services import index_manager, index_renderer, main_index_manager

try:
    from bot.services.tracking_services import log_admin_action
except ImportError:
    try:
        from bot.handlers.admin.common import log_admin_action
    except ImportError:
        async def log_admin_action(*args, **kwargs) -> None:
            pass

logger = logging.getLogger(__name__)

__all__ = [
    "sync_all_department_indexes",
    "sync_all_subject_indexes",
    "sync_all_indexes",
    "bulk_pin_departments",
    "bulk_pin_subjects",
    "bulk_apply_symbol",
    "bulk_apply_separator",
    "bulk_update_channel_captions",
]


async def sync_all_department_indexes(bot: Bot) -> int:
    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT id FROM departments ORDER BY id ASC;") as cur:
            rows = await cur.fetchall()

    success_count = 0
    for row in rows:
        try:
            await index_manager.update_department_combined_index(bot, row["id"])
            success_count += 1
            await asyncio.sleep(0.05)
        except Exception as e:
            logger.error("Failed to sync department index %s: %s", row["id"], e)

    return success_count


async def sync_all_subject_indexes(bot: Bot) -> int:
    async with get_db(config.database_path) as conn:
        async with conn.execute("SELECT id FROM subjects ORDER BY id ASC;") as cur:
            rows = await cur.fetchall()

    success_count = 0
    for row in rows:
        try:
            await index_manager.update_subject_index(bot, row["id"])
            success_count += 1
            await asyncio.sleep(0.05)
        except Exception as e:
            logger.error("Failed to sync subject index %s: %s", row["id"], e)

    return success_count


async def sync_all_indexes(bot: Bot) -> dict[str, int]:
    depts_count = await sync_all_department_indexes(bot)
    subjs_count = await sync_all_subject_indexes(bot)

    main_index_ok = 0
    try:
        await main_index_manager.sync_main_index(bot, force_recreate=False)
        main_index_ok = 1
    except Exception as e:
        logger.error("Failed to sync main index: %s", e)

    return {
        "departments": depts_count,
        "subjects": subjs_count,
        "main_index": main_index_ok,
    }


async def bulk_pin_departments(
    bot: Bot,
    dept_ids: list[int] | None = None,
    pin: bool = True,
) -> int:
    department_ch = getattr(config, "main_channel_id", "")
    if not department_ch:
        return 0

    query = """
        SELECT d.id, im.message_id AS index_message_id
        FROM departments AS d
        JOIN index_messages AS im
          ON im.index_tag = ('dept_' || d.id)
         AND im.channel_id = ?
        WHERE im.message_id > 0
    """
    params: list[Any] = [str(department_ch)]

    if dept_ids:
        placeholders = ",".join("?" for _ in dept_ids)
        query += f" AND d.id IN ({placeholders})"
        params.extend(dept_ids)

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, params) as cur:
            rows = await cur.fetchall()

    success_count = 0
    for r in rows:
        d_id = r["id"]
        m_id = r["index_message_id"]
        if not m_id:
            continue

        try:
            if pin:
                await bot.pin_chat_message(chat_id=department_ch, message_id=int(m_id), disable_notification=True)
                await set_message_pinned(config.database_path, "department", d_id, department_ch, int(m_id), is_pinned=1)
            else:
                await bot.unpin_chat_message(chat_id=department_ch, message_id=int(m_id))
                await set_message_pinned(config.database_path, "department", d_id, department_ch, int(m_id), is_pinned=0)

            success_count += 1
            await asyncio.sleep(0.05)
        except TelegramRetryAfter as ex:
            await asyncio.sleep(ex.retry_after)
            try:
                if pin:
                    await bot.pin_chat_message(chat_id=department_ch, message_id=int(m_id), disable_notification=True)
                    await set_message_pinned(config.database_path, "department", d_id, department_ch, int(m_id), is_pinned=1)
                else:
                    await bot.unpin_chat_message(chat_id=department_ch, message_id=int(m_id))
                    await set_message_pinned(config.database_path, "department", d_id, department_ch, int(m_id), is_pinned=0)
                success_count += 1
            except Exception:
                pass
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e).lower():
                logger.warning("TelegramBadRequest in bulk pin dept %s: %s", d_id, e)
        except Exception as e:
            logger.error("Error bulk pinning dept %s: %s", d_id, e)

    return success_count


async def bulk_pin_subjects(
    bot: Bot,
    subject_ids: list[int] | None = None,
    pin: bool = True,
) -> int:
    index_ch = getattr(config, "index_channel_id", "")
    if not index_ch:
        return 0

    query = "SELECT id, index_message_id FROM subjects WHERE index_message_id IS NOT NULL"
    params: list[Any] = []

    if subject_ids:
        placeholders = ",".join("?" for _ in subject_ids)
        query += f" AND id IN ({placeholders})"
        params.extend(subject_ids)

    async with get_db(config.database_path) as conn:
        async with conn.execute(query, params) as cur:
            rows = await cur.fetchall()

    success_count = 0
    for r in rows:
        s_id = r["id"]
        m_id = r["index_message_id"]
        if not m_id:
            continue

        try:
            if pin:
                await bot.pin_chat_message(chat_id=index_ch, message_id=int(m_id), disable_notification=True)
                await set_message_pinned(config.database_path, "subject", s_id, index_ch, int(m_id), is_pinned=1)
            else:
                await bot.unpin_chat_message(chat_id=index_ch, message_id=int(m_id))
                await set_message_pinned(config.database_path, "subject", s_id, index_ch, int(m_id), is_pinned=0)

            success_count += 1
            await asyncio.sleep(0.05)
        except TelegramRetryAfter as ex:
            await asyncio.sleep(ex.retry_after)
            try:
                if pin:
                    await bot.pin_chat_message(chat_id=index_ch, message_id=int(m_id), disable_notification=True)
                    await set_message_pinned(config.database_path, "subject", s_id, index_ch, int(m_id), is_pinned=1)
                else:
                    await bot.unpin_chat_message(chat_id=index_ch, message_id=int(m_id))
                    await set_message_pinned(config.database_path, "subject", s_id, index_ch, int(m_id), is_pinned=0)
                success_count += 1
            except Exception:
                pass
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e).lower():
                logger.warning("TelegramBadRequest in bulk pin subj %s: %s", s_id, e)
        except Exception as e:
            logger.error("Error bulk pinning subj %s: %s", s_id, e)

    return success_count


async def bulk_apply_symbol(
    target_type: str,
    target_ids: list[int],
    symbol: str,
    bot: Bot | None = None,
) -> int:
    if not target_ids:
        return 0

    placeholders = ",".join("?" for _ in target_ids)
    affected = 0

    async with get_db(config.database_path) as conn:
        if target_type == "department":
            async with conn.execute(
                f"UPDATE departments SET custom_symbol = ? WHERE id IN ({placeholders});",
                [symbol] + target_ids,
            ) as cur:
                affected = cur.rowcount
            await conn.commit()

            if bot:
                for d_id in target_ids:
                    try:
                        await index_manager.update_department_combined_index(bot, d_id)
                    except Exception:
                        pass
        else:
            async with conn.execute(
                f"UPDATE subjects SET custom_symbol = ? WHERE id IN ({placeholders});",
                [symbol] + target_ids,
            ) as cur:
                affected = cur.rowcount

            await conn.execute(
                f"UPDATE lectures SET custom_symbol = ? WHERE subject_id IN ({placeholders});",
                [symbol] + target_ids,
            )
            await conn.commit()

            if bot:
                for s_id in target_ids:
                    try:
                        await index_manager.update_subject_index(bot, s_id)
                    except Exception:
                        pass

    return affected


async def bulk_apply_separator(
    target_type: str,
    target_ids: list[int],
    separator: str,
    bot: Bot | None = None,
) -> int:
    if not target_ids:
        return 0

    placeholders = ",".join("?" for _ in target_ids)
    table = "departments" if target_type == "department" else "subjects"
    affected = 0

    async with get_db(config.database_path) as conn:
        async with conn.execute(
            f"UPDATE {table} SET custom_separator = ? WHERE id IN ({placeholders});",
            [separator] + target_ids,
        ) as cur:
            affected = cur.rowcount
        await conn.commit()

    if bot:
        if target_type == "department":
            for d_id in target_ids:
                try:
                    await index_manager.update_department_combined_index(bot, d_id)
                except Exception:
                    pass
        else:
            for s_id in target_ids:
                try:
                    await index_manager.update_subject_index(bot, s_id)
                except Exception:
                    pass

    return affected


async def bulk_update_channel_captions(
    bot: Bot,
    subject_ids: list[int] | None = None,
) -> dict[str, int]:
    subj_query = "SELECT s.id, s.name, s.department_id, d.name AS dept_name FROM subjects s LEFT JOIN departments d ON s.department_id = d.id"
    subj_params: list[Any] = []

    if subject_ids:
        placeholders = ",".join("?" for _ in subject_ids)
        subj_query += f" WHERE s.id IN ({placeholders})"
        subj_params.extend(subject_ids)

    async with get_db(config.database_path) as conn:
        async with conn.execute(subj_query, subj_params) as cur:
            subjects = await cur.fetchall()

    total_attempted = 0
    total_updated = 0
    total_failed = 0
    allowed_channels = {
        str(config.main_channel_id),
        str(config.index_channel_id),
    }
    for username in (
        getattr(config, "main_channel_username", None),
        getattr(config, "index_channel_username", None),
    ):
        if username:
            allowed_channels.add("@" + str(username).lstrip("@"))

    for s in subjects:
        s_id = s["id"]
        s_name = s["name"]
        d_id = s["department_id"]
        d_name = s["dept_name"] or ""

        tmpl = await get_resolved_template(config.database_path, subject_id=s_id)
        records = await get_subject_lecture_messages(config.database_path, s_id)

        dept_index_url = None
        if d_id:
            try:
                dept_index_url = await index_manager.get_department_index_url(bot, d_id)
            except Exception:
                dept_index_url = None

        for rec in records:
            ch_id = rec.get("channel_id")
            m_id = rec.get("message_id")
            if not ch_id or not m_id or str(ch_id) not in allowed_channels:
                continue

            total_attempted += 1
            caption = index_renderer.render_lecture_caption(
                subject_name=s_name,
                content_kind=rec.get("content_kind", "lecture"),
                item_number=rec.get("item_number", 1),
                dept_name=d_name,
                dept_index_url=dept_index_url,
                template=tmpl,
                title=rec.get("title", ""),
            )

            try:
                await bot.edit_message_caption(
                    chat_id=ch_id,
                    message_id=int(m_id),
                    caption=caption,
                    parse_mode="HTML",
                )
                total_updated += 1
                await asyncio.sleep(0.08)
            except TelegramRetryAfter as ex:
                await asyncio.sleep(ex.retry_after)
                try:
                    await bot.edit_message_caption(
                        chat_id=ch_id,
                        message_id=int(m_id),
                        caption=caption,
                        parse_mode="HTML",
                    )
                    total_updated += 1
                except Exception:
                    total_failed += 1
            except TelegramBadRequest as e:
                if "message is not modified" in str(e).lower():
                    total_updated += 1
                else:
                    total_failed += 1
            except Exception:
                total_failed += 1

    return {
        "attempted": total_attempted,
        "updated": total_updated,
        "failed": total_failed,
    }
