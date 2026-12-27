import asyncio
import html
import logging
from typing import Optional, Union
from aiogram import Bot
from aiogram.types import (
    Message,
    InputMediaDocument,
    InputMediaVideo,
    InputMediaAudio,
    InputMediaPhoto,
    InputMediaAnimation,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
)
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

logger = logging.getLogger(__name__)


def _resolve_chat_id(chat_id: Union[str, int]) -> Union[str, int]:
    if not chat_id:
        return ""
    ch_str = str(chat_id).strip()
    if (ch_str.startswith("-") and ch_str[1:].isdigit()) or ch_str.isdigit():
        try:
            return int(ch_str)
        except ValueError:
            pass
    return ch_str


def _truncate_caption(caption: str, max_length: int = 1024) -> str:
    if len(caption) <= max_length:
        return caption
    truncated = caption[:max_length - 4] + "..."
    open_tags = []
    i = 0
    while i < len(truncated):
        if truncated[i] == "<":
            close_idx = truncated.find(">", i)
            if close_idx != -1:
                tag_body = truncated[i + 1:close_idx].strip()
                if tag_body.startswith("/"):
                    tag_name = tag_body[1:].split()[0]
                    if open_tags and open_tags[-1] == tag_name:
                        open_tags.pop()
                elif not tag_body.endswith("/"):
                    tag_name = tag_body.split()[0]
                    if tag_name in ("b", "i", "u", "s", "a", "code", "pre", "blockquote", "tg-spoiler"):
                        open_tags.append(tag_name)
                i = close_idx
        i += 1
    for tag in reversed(open_tags):
        truncated += f"</{tag}>"
    return truncated


async def send_file(
    bot: Bot,
    chat_id: Union[str, int],
    file_id: str,
    content_type: str,
    caption: str = "",
    parse_mode: str = "HTML",
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    silent: bool = False,
    max_retries: int = 3,
) -> Optional[Message]:
    target_id = _resolve_chat_id(chat_id)
    safe_caption = _truncate_caption(caption)

    kwargs = {
        "chat_id": target_id,
        "caption": safe_caption,
        "parse_mode": parse_mode,
        "reply_markup": reply_markup,
        "disable_notification": silent,
    }

    retries = 0
    while retries < max_retries:
        try:
            if content_type == "video":
                return await bot.send_video(video=file_id, **kwargs)
            elif content_type == "audio":
                return await bot.send_audio(audio=file_id, **kwargs)
            elif content_type == "voice":
                return await bot.send_voice(voice=file_id, **kwargs)
            elif content_type == "photo":
                return await bot.send_photo(photo=file_id, **kwargs)
            elif content_type == "animation":
                return await bot.send_animation(animation=file_id, **kwargs)
            else:
                return await bot.send_document(document=file_id, **kwargs)

        except TelegramRetryAfter as e:
            retries += 1
            await asyncio.sleep(e.retry_after + 0.5)

        except TelegramForbiddenError:
            logger.error("Bot lacks permission to send media in %s", target_id)
            return None

        except TelegramBadRequest as e:
            err = str(e).lower()
            if "can't parse entities" in err and kwargs.get("parse_mode") is not None:
                kwargs["parse_mode"] = None
                kwargs["caption"] = html.escape(safe_caption)
                continue
            logger.error("Telegram bad request sending file to %s: %s", target_id, e)
            return None

        except Exception as e:
            logger.exception("Unexpected error sending file to %s: %s", target_id, e)
            return None

    return None


async def send_text(
    bot: Bot,
    chat_id: Union[str, int],
    text: str,
    parse_mode: str = "HTML",
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    disable_web_page_preview: bool = True,
    silent: bool = False,
    max_retries: int = 3,
) -> Optional[Message]:
    target_id = _resolve_chat_id(chat_id)
    preview_opts = LinkPreviewOptions(is_disabled=disable_web_page_preview)

    retries = 0
    current_parse_mode: Optional[str] = parse_mode
    current_text = text

    while retries < max_retries:
        try:
            return await bot.send_message(
                chat_id=target_id,
                text=current_text,
                parse_mode=current_parse_mode,
                reply_markup=reply_markup,
                link_preview_options=preview_opts,
                disable_notification=silent,
            )

        except TelegramRetryAfter as e:
            retries += 1
            await asyncio.sleep(e.retry_after + 0.5)

        except TelegramForbiddenError:
            logger.error("Bot lacks permission to send text in %s", target_id)
            return None

        except TelegramBadRequest as e:
            err = str(e).lower()
            if "can't parse entities" in err and current_parse_mode is not None:
                current_parse_mode = None
                current_text = html.escape(text)
                continue
            logger.error("Bad request sending text to %s: %s", target_id, e)
            return None

        except Exception as e:
            logger.error("Unexpected error sending text to %s: %s", target_id, e)
            return None

    return None


async def edit_text(
    bot: Bot,
    chat_id: Union[str, int],
    message_id: int,
    text: str,
    parse_mode: str = "HTML",
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    disable_web_page_preview: bool = True,
    max_retries: int = 3,
) -> bool:
    target_id = _resolve_chat_id(chat_id)
    preview_opts = LinkPreviewOptions(is_disabled=disable_web_page_preview)

    retries = 0
    current_parse_mode: Optional[str] = parse_mode
    current_text = text

    while retries < max_retries:
        try:
            await bot.edit_message_text(
                chat_id=target_id,
                message_id=message_id,
                text=current_text,
                parse_mode=current_parse_mode,
                reply_markup=reply_markup,
                link_preview_options=preview_opts,
            )
            return True

        except TelegramRetryAfter as e:
            retries += 1
            await asyncio.sleep(e.retry_after + 0.5)

        except TelegramBadRequest as e:
            err_msg = str(e).lower()
            if "message is not modified" in err_msg:
                return True
            if "can't parse entities" in err_msg and current_parse_mode is not None:
                current_parse_mode = None
                current_text = html.escape(text)
                continue
            if "message to edit not found" in err_msg or "message not found" in err_msg:
                return False
            logger.warning("Failed to edit text for message %s in %s: %s", message_id, target_id, e)
            return False

        except Exception as e:
            logger.error("Unexpected error editing text for message %s: %s", message_id, e)
            return False

    return False


async def edit_caption(
    bot: Bot,
    chat_id: Union[str, int],
    message_id: int,
    caption: str,
    parse_mode: str = "HTML",
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    max_retries: int = 3,
) -> bool:
    target_id = _resolve_chat_id(chat_id)
    safe_caption = _truncate_caption(caption)

    retries = 0
    current_parse_mode: Optional[str] = parse_mode
    current_caption = safe_caption

    while retries < max_retries:
        try:
            await bot.edit_message_caption(
                chat_id=target_id,
                message_id=message_id,
                caption=current_caption,
                parse_mode=current_parse_mode,
                reply_markup=reply_markup,
            )
            return True

        except TelegramRetryAfter as e:
            retries += 1
            await asyncio.sleep(e.retry_after + 0.5)

        except TelegramBadRequest as e:
            err = str(e).lower()
            if "message is not modified" in err:
                return True
            if "can't parse entities" in err and current_parse_mode is not None:
                current_parse_mode = None
                current_caption = html.escape(safe_caption)
                continue
            logger.warning("Failed to edit caption for message %s in %s: %s", message_id, target_id, e)
            return False

        except Exception as e:
            logger.error("Unexpected error editing caption for message %s: %s", message_id, e)
            return False

    return False


async def delete_message(
    bot: Bot,
    chat_id: Union[str, int],
    message_id: int,
    max_retries: int = 3,
) -> bool:
    target_id = _resolve_chat_id(chat_id)
    retries = 0

    while retries < max_retries:
        try:
            await bot.delete_message(chat_id=target_id, message_id=message_id)
            return True

        except TelegramRetryAfter as e:
            retries += 1
            await asyncio.sleep(e.retry_after + 0.5)

        except TelegramBadRequest as e:
            err = str(e).lower()
            if "message to delete not found" in err or "message not found" in err:
                return True
            logger.warning("Failed to delete message %s in %s: %s", message_id, target_id, e)
            return False

        except Exception as e:
            logger.error("Unexpected error deleting message %s: %s", message_id, e)
            return False

    return False


async def pin_message(
    bot: Bot,
    chat_id: Union[str, int],
    message_id: int,
    silent: bool = True,
    max_retries: int = 3,
) -> bool:
    target_id = _resolve_chat_id(chat_id)
    retries = 0

    while retries < max_retries:
        try:
            await bot.pin_chat_message(
                chat_id=target_id,
                message_id=message_id,
                disable_notification=silent,
            )
            return True

        except TelegramRetryAfter as e:
            retries += 1
            await asyncio.sleep(e.retry_after + 0.5)

        except Exception as e:
            logger.warning("Failed to pin message %s in %s: %s", message_id, target_id, e)
            return False

    return False


async def unpin_message(
    bot: Bot,
    chat_id: Union[str, int],
    message_id: int,
    max_retries: int = 3,
) -> bool:
    target_id = _resolve_chat_id(chat_id)
    retries = 0

    while retries < max_retries:
        try:
            await bot.unpin_chat_message(chat_id=target_id, message_id=message_id)
            return True

        except TelegramRetryAfter as e:
            retries += 1
            await asyncio.sleep(e.retry_after + 0.5)

        except Exception as e:
            logger.warning("Failed to unpin message %s in %s: %s", message_id, target_id, e)
            return False

    return False


async def replace_media_detailed(
    bot: Bot,
    chat_id: Union[str, int],
    message_id: int,
    file_id: str,
    content_type: str,
    caption: str = "",
    parse_mode: str = "HTML",
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    max_retries: int = 3,
) -> tuple[bool, str]:
    target_id = _resolve_chat_id(chat_id)
    safe_caption = _truncate_caption(caption)

    media_kwargs = {
        "media": file_id,
        "caption": safe_caption,
        "parse_mode": parse_mode,
    }

    if content_type == "video":
        media = InputMediaVideo(**media_kwargs)
    elif content_type in ("audio", "voice"):
        media = InputMediaAudio(**media_kwargs)
    elif content_type == "photo":
        media = InputMediaPhoto(**media_kwargs)
    elif content_type == "animation":
        media = InputMediaAnimation(**media_kwargs)
    else:
        media = InputMediaDocument(**media_kwargs)

    retries = 0
    last_err = ""
    while retries < max_retries:
        try:
            await bot.edit_message_media(
                chat_id=target_id,
                message_id=message_id,
                media=media,
                reply_markup=reply_markup,
            )
            return True, ""

        except TelegramRetryAfter as e:
            retries += 1
            last_err = str(e)
            await asyncio.sleep(e.retry_after + 0.5)

        except TelegramForbiddenError as e:
            logger.error("Bot lacks permission to replace media in %s: %s", target_id, e)
            return False, str(e)

        except TelegramBadRequest as e:
            err = str(e).lower()
            if "message is not modified" in err:
                return True, ""
            logger.warning("Failed to replace media for message %s in %s: %s", message_id, target_id, e)
            return False, str(e)

        except Exception as e:
            logger.error("Unexpected error replacing media for message %s: %s", message_id, e)
            return False, str(e)

    return False, last_err or "تعذر استبدال الوسائط بعد عدة محاولات."


async def replace_media(
    bot: Bot,
    chat_id: Union[str, int],
    message_id: int,
    file_id: str,
    content_type: str,
    caption: str = "",
    parse_mode: str = "HTML",
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    max_retries: int = 3,
) -> bool:
    ok, _ = await replace_media_detailed(
        bot=bot,
        chat_id=chat_id,
        message_id=message_id,
        file_id=file_id,
        content_type=content_type,
        caption=caption,
        parse_mode=parse_mode,
        reply_markup=reply_markup,
        max_retries=max_retries,
    )
    return ok


async def broadcast_announcement(
    bot: Bot,
    chat_id: Union[str, int],
    message: Message,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    silent: bool = False,
    max_retries: int = 3,
) -> Optional[Message]:
    target_id = _resolve_chat_id(chat_id)
    retries = 0

    while retries < max_retries:
        try:
            return await bot.copy_message(
                chat_id=target_id,
                from_chat_id=message.chat.id,
                message_id=message.message_id,
                reply_markup=reply_markup,
                disable_notification=silent,
            )

        except TelegramRetryAfter as e:
            retries += 1
            await asyncio.sleep(e.retry_after + 0.5)

        except TelegramForbiddenError:
            logger.error("Bot lacks admin rights to broadcast to channel: %s", target_id)
            return None

        except TelegramBadRequest as e:
            logger.error("Telegram bad request broadcasting to %s: %s", target_id, e)
            return None

        except Exception as e:
            logger.exception("Unexpected error broadcasting announcement to %s: %s", target_id, e)
            return None

    return None