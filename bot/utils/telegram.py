import re
import html
import asyncio
import logging
from datetime import datetime
from typing import Any
from aiogram import Bot
from aiogram.types import Message
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)

try:
    from aiogram.types import LinkPreviewOptions
    HAS_LINK_PREVIEW_OPTIONS = True
except ImportError:
    HAS_LINK_PREVIEW_OPTIONS = False

logger = logging.getLogger(__name__)

__all__ = [
    "clean_channel_id",
    "build_post_url",
    "build_open_link",
    "safe_truncate_html",
    "get_content_type_label",
    "get_content_kind_label",
    "get_current_arabic_date",
    "send_lecture_file",
    "safe_send_message",
    "safe_pin_message",
    "safe_unpin_message",
    "safe_delete_message",
    "safe_edit_caption",
    "safe_edit_message_text",
]


def clean_channel_id(channel_id: str | int | None) -> str | int:
    if channel_id is None:
        return ""
    if isinstance(channel_id, int):
        return channel_id

    ch_str = str(channel_id).strip()
    if not ch_str:
        return ""

    if (ch_str.startswith("-") and ch_str[1:].isdigit()) or ch_str.isdigit():
        try:
            return int(ch_str)
        except ValueError:
            pass
    return ch_str


def build_post_url(
    channel_id: str | int | None,
    channel_username: str | None,
    message_id: int | str | None,
) -> str:
    if not message_id or str(message_id) == "0":
        return ""

    if channel_username:
        u_str = str(channel_username).strip().lstrip("@")
        if u_str and u_str.lower() not in ("none", "null", ""):
            return f"https://t.me/{u_str}/{message_id}"

    if not channel_id:
        return ""

    ch_str = str(channel_id).strip()
    if ch_str.startswith("@"):
        clean_user = ch_str.lstrip("@")
        return f"https://t.me/{clean_user}/{message_id}"

    if ch_str.startswith("-100"):
        internal_id = ch_str[4:]
    elif ch_str.startswith("-"):
        internal_id = ch_str[1:]
    else:
        internal_id = ch_str

    if internal_id and internal_id.isdigit():
        return f"https://t.me/c/{internal_id}/{message_id}"

    return ""


def build_open_link(url: str, anchor_text: str = "فتح") -> str:
    safe_url = html.escape(url.strip(), quote=True)
    safe_text = html.escape(anchor_text.strip())
    return f'<a href="{safe_url}">{safe_text}</a>'


def safe_truncate_html(text: str, max_len: int = 1024) -> str:
    if not text or len(text) <= max_len:
        return text

    target_len = max(10, max_len - 3)
    truncated = text[:target_len]

    last_open = truncated.rfind("<")
    last_close = truncated.rfind(">")
    if last_open > last_close:
        truncated = truncated[:last_open]

    tag_pattern = re.compile(r"<(/?)(\w+)(?:\s+[^>]*)?>")
    open_tags: list[str] = []

    for match in tag_pattern.finditer(truncated):
        is_closing, tag_name = match.group(1), match.group(2).lower()
        if is_closing:
            if open_tags and open_tags[-1] == tag_name:
                open_tags.pop()
        else:
            if tag_name not in ("br", "hr", "img"):
                open_tags.append(tag_name)

    closing_str = "".join(f"</{tag}>" for tag in reversed(open_tags))
    return truncated + "..." + closing_str


def get_content_type_label(content_type: str) -> str:
    labels = {
        "document": "مستند / PDF",
        "video": "مقطع فيديو",
        "audio": "ملف صوتي",
        "voice": "تسجيل صوتي (Voice)",
        "photo": "صورة",
    }
    return labels.get(str(content_type).lower(), str(content_type))


def get_content_kind_label(content_kind: str) -> str:
    labels = {
        "lecture": "محاضرة (Lec)",
        "lab": "مختبر (Lab)",
        "summary": "ملخص محاضرة (Lec)",
        "lab_summary": "ملخص مختبر (Lab)",
        "guide": "دليل مادة (Guide)",
    }
    return labels.get(str(content_kind).lower(), str(content_kind))


def get_current_arabic_date() -> str:
    return datetime.now().strftime("%Y/%m/%d")


async def send_lecture_file(
    bot: Bot,
    chat_id: str | int,
    content_type: str,
    file_id: str,
    caption: str = "",
    silent: bool = False,
    parse_mode: str = "HTML",
    reply_markup: Any = None,
    max_retries: int = 2,
) -> Message | None:
    target_chat_id = clean_channel_id(chat_id)
    final_caption = safe_truncate_html(caption, max_len=1024) if caption else ""

    kwargs: dict[str, Any] = {
        "chat_id": target_chat_id,
        "caption": final_caption,
        "parse_mode": parse_mode,
        "disable_notification": bool(silent),
    }
    if reply_markup is not None:
        kwargs["reply_markup"] = reply_markup

    for attempt in range(max_retries + 1):
        try:
            if content_type == "video":
                return await bot.send_video(video=file_id, **kwargs)
            elif content_type == "audio":
                return await bot.send_audio(audio=file_id, **kwargs)
            elif content_type == "voice":
                return await bot.send_voice(voice=file_id, **kwargs)
            elif content_type == "photo":
                return await bot.send_photo(photo=file_id, **kwargs)
            else:
                return await bot.send_document(document=file_id, **kwargs)
        except TelegramRetryAfter as e:
            if attempt < max_retries:
                logger.warning("Rate limited on send_lecture_file. Sleeping for %s seconds.", e.retry_after)
                await asyncio.sleep(e.retry_after)
                continue
            logger.error("Flood limit exceeded on send_lecture_file to %s after retries.", target_chat_id)
            return None
        except TelegramForbiddenError:
            logger.error("Bot lacks admin permissions to post in channel: %s", target_chat_id)
            return None
        except TelegramBadRequest as e:
            logger.error("Telegram bad request sending file to %s: %s", target_chat_id, e)
            return None
        except Exception as e:
            logger.exception("Unexpected error sending file to %s: %s", target_chat_id, e)
            return None
    return None


async def safe_send_message(
    bot: Bot,
    chat_id: str | int,
    text: str,
    parse_mode: str = "HTML",
    reply_markup: Any = None,
    disable_web_page_preview: bool = True,
    silent: bool = False,
    max_retries: int = 2,
) -> Message | None:
    target_chat_id = clean_channel_id(chat_id)
    final_text = safe_truncate_html(text, max_len=4096)

    kwargs: dict[str, Any] = {
        "chat_id": target_chat_id,
        "text": final_text,
        "parse_mode": parse_mode,
        "disable_notification": bool(silent),
    }
    if reply_markup is not None:
        kwargs["reply_markup"] = reply_markup

    if HAS_LINK_PREVIEW_OPTIONS:
        kwargs["link_preview_options"] = LinkPreviewOptions(is_disabled=disable_web_page_preview)
    else:
        kwargs["disable_web_page_preview"] = disable_web_page_preview

    for attempt in range(max_retries + 1):
        try:
            return await bot.send_message(**kwargs)
        except TelegramRetryAfter as e:
            if attempt < max_retries:
                await asyncio.sleep(e.retry_after)
                continue
            return None
        except (TelegramForbiddenError, TelegramBadRequest) as e:
            logger.error("Failed to send message to %s: %s", target_chat_id, e)
            return None
        except Exception as e:
            logger.exception("Unexpected error sending message to %s: %s", target_chat_id, e)
            return None
    return None


async def safe_pin_message(
    bot: Bot,
    chat_id: str | int,
    message_id: int,
    silent: bool = True,
    max_retries: int = 2,
) -> bool:
    target_chat_id = clean_channel_id(chat_id)

    for attempt in range(max_retries + 1):
        try:
            await bot.pin_chat_message(
                chat_id=target_chat_id,
                message_id=message_id,
                disable_notification=bool(silent),
            )
            return True
        except TelegramRetryAfter as e:
            if attempt < max_retries:
                await asyncio.sleep(e.retry_after)
                continue
            return False
        except TelegramBadRequest as e:
            err_msg = str(e).lower()
            if "message is already pinned" in err_msg or "chat_not_modified" in err_msg:
                return True
            logger.warning("Could not pin message %s in %s: %s", message_id, target_chat_id, e)
            return False
        except Exception as e:
            logger.warning("Could not pin message %s in %s: %s", message_id, target_chat_id, e)
            return False
    return False


async def safe_unpin_message(
    bot: Bot,
    chat_id: str | int,
    message_id: int,
    max_retries: int = 2,
) -> bool:
    target_chat_id = clean_channel_id(chat_id)

    for attempt in range(max_retries + 1):
        try:
            await bot.unpin_chat_message(
                chat_id=target_chat_id,
                message_id=message_id,
            )
            return True
        except TelegramRetryAfter as e:
            if attempt < max_retries:
                await asyncio.sleep(e.retry_after)
                continue
            return False
        except TelegramBadRequest as e:
            err_msg = str(e).lower()
            if "message to unpin not found" in err_msg or "message is not pinned" in err_msg:
                return True
            logger.warning("Could not unpin message %s in %s: %s", message_id, target_chat_id, e)
            return False
        except Exception as e:
            logger.warning("Could not unpin message %s in %s: %s", message_id, target_chat_id, e)
            return False
    return False


async def safe_delete_message(
    bot: Bot,
    chat_id: str | int,
    message_id: int,
    max_retries: int = 2,
) -> bool:
    target_chat_id = clean_channel_id(chat_id)

    for attempt in range(max_retries + 1):
        try:
            await bot.delete_message(
                chat_id=target_chat_id,
                message_id=message_id,
            )
            return True
        except TelegramRetryAfter as e:
            if attempt < max_retries:
                await asyncio.sleep(e.retry_after)
                continue
            return False
        except TelegramBadRequest as e:
            err_msg = str(e).lower()
            if "message to delete not found" in err_msg or "message can't be deleted" in err_msg:
                return True
            logger.warning("Could not delete message %s from %s: %s", message_id, target_chat_id, e)
            return False
        except Exception as e:
            logger.error("Unexpected error deleting message %s: %s", message_id, e)
            return False
    return False


async def safe_edit_caption(
    bot: Bot,
    chat_id: str | int,
    message_id: int,
    new_caption: str,
    parse_mode: str = "HTML",
    reply_markup: Any = None,
    max_retries: int = 2,
) -> bool:
    target_chat_id = clean_channel_id(chat_id)
    final_caption = safe_truncate_html(new_caption, max_len=1024) if new_caption else ""

    kwargs: dict[str, Any] = {
        "chat_id": target_chat_id,
        "message_id": message_id,
        "caption": final_caption,
        "parse_mode": parse_mode,
    }
    if reply_markup is not None:
        kwargs["reply_markup"] = reply_markup

    for attempt in range(max_retries + 1):
        try:
            await bot.edit_message_caption(**kwargs)
            return True
        except TelegramRetryAfter as e:
            if attempt < max_retries:
                await asyncio.sleep(e.retry_after)
                continue
            return False
        except TelegramBadRequest as e:
            if "message is not modified" in str(e).lower():
                return True
            logger.warning("Could not edit caption for message %s: %s", message_id, e)
            return False
        except Exception as e:
            logger.error("Unexpected error editing caption for message %s: %s", message_id, e)
            return False
    return False


async def safe_edit_message_text(
    bot: Bot,
    chat_id: str | int,
    message_id: int,
    text: str,
    parse_mode: str = "HTML",
    reply_markup: Any = None,
    disable_web_page_preview: bool = True,
    max_retries: int = 2,
) -> bool:
    target_chat_id = clean_channel_id(chat_id)
    final_text = safe_truncate_html(text, max_len=4096)

    kwargs: dict[str, Any] = {
        "chat_id": target_chat_id,
        "message_id": message_id,
        "text": final_text,
        "parse_mode": parse_mode,
    }
    if reply_markup is not None:
        kwargs["reply_markup"] = reply_markup

    if HAS_LINK_PREVIEW_OPTIONS:
        kwargs["link_preview_options"] = LinkPreviewOptions(is_disabled=disable_web_page_preview)
    else:
        kwargs["disable_web_page_preview"] = disable_web_page_preview

    for attempt in range(max_retries + 1):
        try:
            await bot.edit_message_text(**kwargs)
            return True
        except TelegramRetryAfter as e:
            if attempt < max_retries:
                await asyncio.sleep(e.retry_after)
                continue
            return False
        except TelegramBadRequest as e:
            if "message is not modified" in str(e).lower():
                return True
            logger.warning("Could not edit message text for %s: %s", message_id, e)
            return False
        except Exception as e:
            logger.error("Unexpected error editing message text for %s: %s", message_id, e)
            return False
    return False