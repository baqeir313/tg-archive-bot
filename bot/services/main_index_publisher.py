import asyncio
import logging
from typing import Any, Dict, Optional, Tuple, Union
from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from config import config
from database.db import get_db
from bot.services import index_manager, main_index_manager

try:
    from bot.utils.telegram import build_post_url
except ImportError:
    def build_post_url(channel_id: Union[str, int], username: Optional[str], message_id: int) -> str:
        if username:
            clean_u = str(username).lstrip("@")
            return f"https://t.me/{clean_u}/{message_id}"
        ch_str = str(channel_id).strip()
        if ch_str.startswith("-100"):
            return f"https://t.me/c/{ch_str[4:]}/{message_id}"
        return f"https://t.me/{ch_str}/{message_id}"

try:
    from database.pinning import toggle_pin_status, get_pin_status
except ImportError:
    toggle_pin_status = None
    get_pin_status = None

try:
    from database.audit_log import log_admin_action
except ImportError:
    async def log_admin_action(*args, **kwargs):
        pass

logger = logging.getLogger(__name__)

_publisher_lock = asyncio.Lock()


async def check_channel_permissions(bot: Bot, channel_id: Union[str, int]) -> Dict[str, bool]:
    permissions = {
        "can_post": False,
        "can_edit": False,
        "can_pin": False,
        "is_admin": False,
    }
    try:
        member = await bot.get_chat_member(chat_id=channel_id, user_id=bot.id)
        if member.status == "creator":
            return {k: True for k in permissions}
        if member.status == "administrator":
            permissions["is_admin"] = True
            permissions["can_post"] = getattr(member, "can_post_messages", True)
            permissions["can_edit"] = getattr(member, "can_edit_messages", True)
            permissions["can_pin"] = getattr(member, "can_pin_messages", True)
    except Exception as e:
        logger.error("Failed to check channel permissions: %s", e)
    return permissions


async def get_preview_payload(bot: Optional[Bot] = None) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    text, markup = await main_index_manager.build_main_index_message(bot=bot)
    return text, markup


async def publish_main_index(
    bot: Bot,
    channel_id: Optional[Union[str, int]] = None,
    pin: bool = True,
    silent: bool = True,
    force_recreate: bool = False,
    admin_id: Optional[int] = None,
) -> Dict[str, Any]:
    async with _publisher_lock:
        target_channel = channel_id or index_manager.get_main_channel()
        if not target_channel:
            return {"success": False, "error": "target_channel_not_found"}

        username = getattr(config, "main_channel_username", None)
        text, markup = await main_index_manager.build_main_index_message(bot=bot)

        current_msg_id = await main_index_manager.get_main_index_message_id()

        if current_msg_id and not force_recreate:
            retries = 0
            while retries < 3:
                try:
                    await bot.edit_message_text(
                        chat_id=target_channel,
                        message_id=current_msg_id,
                        text=text,
                        reply_markup=markup,
                        parse_mode="HTML",
                        disable_web_page_preview=True,
                    )
                    url = build_post_url(target_channel, username, current_msg_id)
                    if admin_id:
                        await log_admin_action(
                            admin_id=admin_id,
                            action_type="MAIN_INDEX_UPDATE",
                            target=str(target_channel),
                            details=f"Updated msg_id={current_msg_id}",
                        )
                    return {
                        "success": True,
                        "action": "updated",
                        "message_id": current_msg_id,
                        "channel_id": target_channel,
                        "url": url,
                        "is_pinned": await get_pin_status(entity_type="main_index", entity_id=0) if get_pin_status else False,
                    }
                except TelegramRetryAfter as e:
                    retries += 1
                    await asyncio.sleep(e.retry_after + 0.5)
                except TelegramBadRequest as e:
                    err_text = str(e).lower()
                    if "message is not modified" in err_text:
                        url = build_post_url(target_channel, username, current_msg_id)
                        return {
                            "success": True,
                            "action": "unmodified",
                            "message_id": current_msg_id,
                            "channel_id": target_channel,
                            "url": url,
                        }
                    force_recreate = True
                    break
                except Exception as e:
                    logger.error("Error editing existing main index: %s", e)
                    force_recreate = True
                    break

        if current_msg_id and force_recreate:
            try:
                await bot.delete_message(chat_id=target_channel, message_id=current_msg_id)
            except Exception:
                pass

        sent_message = None
        retries = 0
        while retries < 3:
            try:
                sent_message = await bot.send_message(
                    chat_id=target_channel,
                    text=text,
                    reply_markup=markup,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                    disable_notification=silent,
                )
                break
            except TelegramRetryAfter as e:
                retries += 1
                await asyncio.sleep(e.retry_after + 0.5)
            except TelegramForbiddenError as e:
                logger.error("Forbidden from sending to main channel: %s", e)
                return {"success": False, "error": "forbidden"}
            except Exception as e:
                logger.error("Failed sending new main index message: %s", e)
                return {"success": False, "error": str(e)}

        if not sent_message:
            return {"success": False, "error": "send_failed"}

        new_msg_id = sent_message.message_id

        await main_index_manager.ensure_main_index_tables()
        async with get_db(config.database_path) as conn:
            await conn.execute(
                """
                INSERT INTO bot_settings (key, value) VALUES ('main_index_message_id', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value;
                """,
                (str(new_msg_id),),
            )
            await conn.execute(
                """
                INSERT INTO index_messages (index_tag, channel_id, message_id)
                VALUES ('main', ?, ?)
                ON CONFLICT(index_tag) DO UPDATE SET
                    channel_id = excluded.channel_id,
                    message_id = excluded.message_id;
                """,
                (str(target_channel), new_msg_id),
            )
            await conn.commit()

        is_pinned_now = False
        if pin:
            try:
                await bot.pin_chat_message(
                    chat_id=target_channel,
                    message_id=new_msg_id,
                    disable_notification=silent,
                )
                is_pinned_now = True
                if toggle_pin_status:
                    await toggle_pin_status(entity_type="main_index", entity_id=0, is_pinned=True)
            except (TelegramBadRequest, TelegramForbiddenError) as e:
                logger.warning("Failed pinning main index message: %s", e)
                is_pinned_now = False

        url = build_post_url(target_channel, username, new_msg_id)

        if admin_id:
            await log_admin_action(
                admin_id=admin_id,
                action_type="MAIN_INDEX_PUBLISH",
                target=str(target_channel),
                details=f"Created msg_id={new_msg_id}, pinned={is_pinned_now}",
            )

        return {
            "success": True,
            "action": "created",
            "message_id": new_msg_id,
            "channel_id": target_channel,
            "url": url,
            "is_pinned": is_pinned_now,
        }


async def republish_to_bottom(
    bot: Bot,
    channel_id: Optional[Union[str, int]] = None,
    pin: bool = True,
    silent: bool = True,
    admin_id: Optional[int] = None,
) -> Dict[str, Any]:
    return await publish_main_index(
        bot=bot,
        channel_id=channel_id,
        pin=pin,
        silent=silent,
        force_recreate=True,
        admin_id=admin_id,
    )


async def unpublish_main_index(
    bot: Bot,
    channel_id: Optional[Union[str, int]] = None,
    clear_records: bool = True,
    admin_id: Optional[int] = None,
) -> bool:
    async with _publisher_lock:
        target_channel = channel_id or index_manager.get_main_channel()
        if not target_channel:
            return False

        msg_id = await main_index_manager.get_main_index_message_id()
        if not msg_id:
            return True

        try:
            await bot.unpin_chat_message(chat_id=target_channel, message_id=msg_id)
        except Exception:
            pass

        try:
            await bot.delete_message(chat_id=target_channel, message_id=msg_id)
        except Exception:
            pass

        if clear_records:
            await main_index_manager.ensure_main_index_tables()
            async with get_db(config.database_path) as conn:
                await conn.execute("UPDATE bot_settings SET value = '' WHERE key = 'main_index_message_id';")
                await conn.execute("DELETE FROM index_messages WHERE index_tag = 'main';")
                await conn.commit()

            if toggle_pin_status:
                await toggle_pin_status(entity_type="main_index", entity_id=0, is_pinned=False)

        if admin_id:
            await log_admin_action(
                admin_id=admin_id,
                action_type="MAIN_INDEX_UNPUBLISH",
                target=str(target_channel),
                details=f"Deleted msg_id={msg_id}",
            )

        return True


async def verify_and_refresh_status(bot: Bot, channel_id: Optional[Union[str, int]] = None) -> Dict[str, Any]:
    target_channel = channel_id or index_manager.get_main_channel()
    if not target_channel:
        return {"exists": False, "channel_available": False, "permissions": {}}

    perms = await check_channel_permissions(bot, target_channel)
    msg_id = await main_index_manager.get_main_index_message_id()

    if not msg_id:
        return {"exists": False, "channel_available": True, "permissions": perms}

    exists = False
    is_modified = False
    try:
        await bot.edit_message_reply_markup(chat_id=target_channel, message_id=msg_id, reply_markup=None)
        exists = True
    except TelegramBadRequest as e:
        err = str(e).lower()
        if "message is not modified" in err:
            exists = True
        elif any(t in err for t in ["message to edit not found", "message not found", "message can't be edited", "message_id_invalid"]):
            exists = False
            async with get_db(config.database_path) as conn:
                await conn.execute("UPDATE bot_settings SET value = '' WHERE key = 'main_index_message_id';")
                await conn.execute("DELETE FROM index_messages WHERE index_tag = 'main';")
                await conn.commit()
        else:
            exists = True
    except Exception:
        exists = False

    pinned = False
    if exists and get_pin_status:
        try:
            pinned = await get_pin_status(entity_type="main_index", entity_id=0)
        except Exception:
            pinned = False

    return {
        "exists": exists,
        "message_id": msg_id if exists else None,
        "channel_available": perms.get("can_post", False),
        "permissions": perms,
        "is_pinned": pinned,
        "url": build_post_url(target_channel, getattr(config, "main_channel_username", None), msg_id) if exists else None,
    }