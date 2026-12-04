import asyncio
import json
import logging

from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter

from config import config
from database import db
from database.connections import get_db
from database.pinning import get_pinned_message, set_message_pinned
from bot.utils.telegram import build_post_url
from . import index_renderer


logger = logging.getLogger(__name__)

_main_index_lock = asyncio.Lock()
_schema_lock = asyncio.Lock()

DEPARTMENT_ORDER_KEY = "main_index_department_order_v1"
THEME = dict(index_renderer.DEFAULT_FALLBACK_TEMPLATE)

ITEM_COLUMNS = {
    "caption": "TEXT DEFAULT ''",
    "item_type": "TEXT DEFAULT 'url'",
    "section": "TEXT DEFAULT 'top'",
    "sort_order": "INTEGER DEFAULT 0",
    "display_order": "INTEGER DEFAULT NULL",
    "is_active": "INTEGER DEFAULT 1",
    "text_style": "TEXT DEFAULT 'normal'",
    "link_mode": "TEXT DEFAULT 'open_label'",
    "is_pinned": "INTEGER DEFAULT 0",
    "silent": "INTEGER DEFAULT 0",
}


async def _rows(conn, sql, params=()):
    async with conn.execute(sql, params) as cursor:
        return [dict(row) for row in await cursor.fetchall()]


async def _setting(conn, key, value):
    await conn.execute(
        "INSERT INTO bot_settings(key,value) VALUES (?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


async def _save_order(conn, entries):
    departments = {}

    for position, entry in enumerate(entries):
        entry["display_order"] = position

        if entry["entity"] == "item":
            await conn.execute(
                "UPDATE main_index_items "
                "SET display_order=?, sort_order=? WHERE id=?",
                (position, position, entry["id"]),
            )
        else:
            departments[str(entry["id"])] = position

    await _setting(
        conn,
        DEPARTMENT_ORDER_KEY,
        json.dumps(departments),
    )


async def _layout(conn):
    items = await _rows(
        conn,
        "SELECT * FROM main_index_items ORDER BY sort_order,id",
    )
    departments = await _rows(
        conn,
        "SELECT * FROM departments ORDER BY id",
    )
    saved = await _rows(
        conn,
        "SELECT value FROM bot_settings WHERE key=?",
        (DEPARTMENT_ORDER_KEY,),
    )

    mapping = json.loads(saved[0]["value"]) if saved else {}
    known, top, bottom, new_depts = [], [], [], []

    for item in items:
        item["entity"] = "item"

        if item["display_order"] is not None:
            known.append(item)
        elif item.get("section", "top") == "top":
            top.append(item)
        else:
            bottom.append(item)

    for dept in departments:
        dept["entity"] = "department"

        if str(dept["id"]) in mapping:
            dept["display_order"] = int(mapping[str(dept["id"])])
            known.append(dept)
        else:
            new_depts.append(dept)

    known.sort(
        key=lambda row: (
            row["display_order"],
            row["entity"],
            row["id"],
        )
    )

    boundary = next(
        (
            i for i, row in enumerate(known)
            if row["entity"] == "department"
        ),
        len(known),
    )
    known[boundary:boundary] = top

    boundary = max(
        (
            i + 1 for i, row in enumerate(known)
            if row["entity"] == "department"
        ),
        default=len(known),
    )
    known[boundary:boundary] = new_depts
    known.extend(bottom)

    changed = top or bottom or new_depts or not saved

    changed = changed or any(
        row["display_order"] != i
        for i, row in enumerate(known)
    )

    changed = changed or (
        set(mapping) != {str(row["id"]) for row in departments}
    )

    if changed:
        await _save_order(conn, known)

    return known


async def ensure_main_index_tables(db_path=None):
    path = db_path or config.database_path

    async with _schema_lock:
        async with get_db(path) as conn:
            await conn.execute("BEGIN IMMEDIATE")

            await conn.execute(
                "CREATE TABLE IF NOT EXISTS bot_settings("
                "key TEXT PRIMARY KEY,value TEXT NOT NULL)"
            )

            await conn.execute(
                "CREATE TABLE IF NOT EXISTS index_messages("
                "index_tag TEXT PRIMARY KEY,"
                "channel_id TEXT NOT NULL,"
                "message_id INTEGER NOT NULL)"
            )

            await conn.execute(
                "CREATE TABLE IF NOT EXISTS main_index_items("
                "id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "title TEXT NOT NULL,url TEXT NOT NULL)"
            )

            columns = {
                row["name"]
                for row in await _rows(
                    conn,
                    "PRAGMA table_info(main_index_items)",
                )
            }

            for name, definition in ITEM_COLUMNS.items():
                if name not in columns:
                    await conn.execute(
                        f"ALTER TABLE main_index_items "
                        f"ADD COLUMN {name} {definition}"
                    )

            await conn.execute(
                "CREATE INDEX IF NOT EXISTS "
                "idx_main_index_display_order "
                "ON main_index_items(display_order,id)"
            )

            await conn.execute(
                "CREATE TABLE IF NOT EXISTS format_templates("
                "target_type TEXT NOT NULL,"
                "target_id INTEGER NOT NULL,"
                "PRIMARY KEY(target_type,target_id))"
            )

            columns = {
                row["name"]
                for row in await _rows(
                    conn,
                    "PRAGMA table_info(format_templates)",
                )
            }

            for name in THEME:
                if name not in columns:
                    await conn.execute(
                        f"ALTER TABLE format_templates "
                        f"ADD COLUMN {name} TEXT NOT NULL DEFAULT ''"
                    )

            await _layout(conn)
            await conn.commit()


async def get_main_index_template(db_path=None):
    path = db_path or config.database_path
    await ensure_main_index_tables(path)

    async with get_db(path) as conn:
        rows = await _rows(
            conn,
            "SELECT * FROM format_templates "
            "WHERE target_type='main_index' AND target_id=0",
        )

    result = dict(THEME)

    if rows:
        result.update({
            key: rows[0][key]
            for key in THEME
            if rows[0].get(key) is not None
        })

    return result


async def save_main_index_template(**changes):
    if not changes or not set(changes) <= set(THEME):
        raise ValueError("حقول التنسيق غير صالحة.")

    await ensure_main_index_tables()

    async with get_db(config.database_path) as conn:
        await conn.execute("BEGIN IMMEDIATE")

        fields = list(THEME)

        await conn.execute(
            f"INSERT INTO format_templates("
            f"target_type,target_id,{','.join(fields)}) "
            f"VALUES ('main_index',0,"
            f"{','.join('?' for _ in fields)}) "
            "ON CONFLICT(target_type,target_id) DO NOTHING",
            tuple(THEME.values()),
        )

        await conn.execute(
            "UPDATE format_templates SET "
            + ",".join(f"{key}=?" for key in changes)
            + " WHERE target_type='main_index' AND target_id=0",
            tuple(str(value).strip() for value in changes.values()),
        )

        await conn.commit()


async def get_layout(db_path=None):
    path = db_path or config.database_path
    await ensure_main_index_tables(path)

    async with get_db(path) as conn:
        await conn.execute("BEGIN IMMEDIATE")
        entries = await _layout(conn)
        await conn.commit()
        return entries


async def move_entry(entity, entity_id, direction):
    if (
        entity not in {"item", "department"}
        or direction not in {-1, 1}
    ):
        raise ValueError("اتجاه أو نوع ترتيب غير صالح.")

    await ensure_main_index_tables()

    async with get_db(config.database_path) as conn:
        await conn.execute("BEGIN IMMEDIATE")
        entries = await _layout(conn)

        position = next(
            (
                i for i, row in enumerate(entries)
                if row["entity"] == entity and row["id"] == entity_id
            ),
            None,
        )

        if (
            position is None
            or not 0 <= position + direction < len(entries)
        ):
            await conn.commit()
            return False

        other = position + direction
        entries[position], entries[other] = (
            entries[other],
            entries[position],
        )

        await _save_order(conn, entries)
        await conn.commit()

    return True


async def get_custom_items(only_active=True):
    entries = await get_layout()

    return [
        entry for entry in entries
        if (
            entry["entity"] == "item"
            and (not only_active or entry["is_active"])
        )
    ]


async def get_custom_item_by_id(item_id):
    await ensure_main_index_tables()

    async with get_db(config.database_path) as conn:
        rows = await _rows(
            conn,
            "SELECT * FROM main_index_items WHERE id=?",
            (item_id,),
        )

        return rows[0] if rows else None


async def add_custom_item(
    bot,
    title,
    url,
    caption="",
    section="top",
    item_type="url",
    sort_order=0,
    is_active=1,
    text_style="normal",
    link_mode="open_label",
    is_pinned=0,
    silent=0,
):
    if not title.strip() or text_style not in index_renderer.STYLES:
        raise ValueError("عنوان أو تنسيق البند غير صالح.")

    if item_type != "text" and not index_renderer.valid_url(url):
        raise ValueError("رابط البند غير صالح.")

    await ensure_main_index_tables()

    async with get_db(config.database_path) as conn:
        await conn.execute("BEGIN IMMEDIATE")

        cursor = await conn.execute(
            "INSERT INTO main_index_items("
            "title,url,caption,section,item_type,sort_order,"
            "is_active,text_style,link_mode,is_pinned,silent) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                title.strip(),
                url.strip(),
                caption.strip(),
                section,
                item_type,
                sort_order,
                int(is_active),
                text_style,
                link_mode,
                int(is_pinned),
                int(silent),
            ),
        )

        item_id = cursor.lastrowid

        await _layout(conn)
        await conn.commit()

    if bot is not None:
        await sync_main_index(bot)

    return item_id


async def update_custom_item(bot, item_id, **changes):
    allowed = {"title", "url", *ITEM_COLUMNS}

    if not changes or not set(changes) <= allowed:
        raise ValueError("حقول البند غير صالحة.")

    await ensure_main_index_tables()

    async with get_db(config.database_path) as conn:
        await conn.execute("BEGIN IMMEDIATE")

        cursor = await conn.execute(
            "UPDATE main_index_items SET "
            + ",".join(f"{key}=?" for key in changes)
            + " WHERE id=?",
            (*changes.values(), item_id),
        )

        await _layout(conn)
        await conn.commit()

    if bot is not None:
        await sync_main_index(bot)

    return cursor.rowcount > 0


async def toggle_custom_item_status(bot, item_id):
    await ensure_main_index_tables()

    async with get_db(config.database_path) as conn:
        cursor = await conn.execute(
            "UPDATE main_index_items "
            "SET is_active=1-COALESCE(is_active,0) WHERE id=?",
            (item_id,),
        )

        await conn.commit()

    if bot is not None:
        await sync_main_index(bot)

    return cursor.rowcount > 0


async def delete_custom_item(bot, item_id):
    await ensure_main_index_tables()

    async with get_db(config.database_path) as conn:
        await conn.execute("BEGIN IMMEDIATE")

        cursor = await conn.execute(
            "DELETE FROM main_index_items WHERE id=?",
            (item_id,),
        )

        await _layout(conn)
        await conn.commit()

    if bot is not None:
        await sync_main_index(bot)

    return cursor.rowcount > 0


async def get_main_index_message_id():
    await ensure_main_index_tables()

    async with get_db(config.database_path) as conn:
        rows = await _rows(
            conn,
            "SELECT value FROM bot_settings "
            "WHERE key='main_index_message_id'",
        )

        if (
            rows
            and str(rows[0]["value"]).isdigit()
            and int(rows[0]["value"]) > 0
        ):
            return int(rows[0]["value"])

    return await db.get_main_index_message_id(config.database_path)


async def is_main_index_created():
    return bool(await get_main_index_message_id())


async def get_main_index_url(bot=None):
    mid = await get_main_index_message_id()

    if not mid:
        return None

    return build_post_url(
        config.main_channel_id,
        config.main_channel_username,
        mid,
    )


async def build_main_index_message(db_path=None, bot=None):
    path = db_path or config.database_path
    entries = await get_layout(path)

    departments = [
        entry for entry in entries
        if entry["entity"] == "department"
    ]
    items = [
        entry for entry in entries
        if entry["entity"] == "item"
    ]

    urls = {}

    for dept in departments:
        saved = await db.get_index_message(
            path,
            f"dept_{dept['id']}",
        )

        if (
            saved
            and saved.get("message_id")
            and str(saved.get("channel_id") or "") == str(config.main_channel_id)
        ):
            urls[dept["id"]] = build_post_url(
                config.main_channel_id,
                config.main_channel_username,
                saved["message_id"],
            )

    template = await get_main_index_template(path)

    return (
        index_renderer.render_main_index_text(
            departments,
            urls,
            items,
            template,
        ),
        None,
    )


async def _telegram_call(method, **kwargs):
    for attempt in range(3):
        try:
            return await method(**kwargs)
        except TelegramRetryAfter as error:
            if attempt == 2:
                raise

            await asyncio.sleep(error.retry_after + 0.2)


async def _create_main_index(bot, text, was_pinned=None):
    channel = config.main_channel_id

    sent = await _telegram_call(
        bot.send_message,
        chat_id=channel,
        text=text,
        parse_mode="HTML",
        disable_web_page_preview=True,
        disable_notification=True,
    )

    await db.save_index_message(
        config.database_path,
        "main",
        str(channel),
        sent.message_id,
    )

    async with get_db(config.database_path) as conn:
        await _setting(
            conn,
            "main_index_message_id",
            str(sent.message_id),
        )
        await conn.commit()

    if was_pinned is not False:
        await _telegram_call(
            bot.pin_chat_message,
            chat_id=channel,
            message_id=sent.message_id,
            disable_notification=True,
        )

    await set_message_pinned(
        config.database_path,
        "main_index",
        0,
        channel,
        sent.message_id,
        is_pinned=int(was_pinned is not False),
    )

    return build_post_url(
        channel,
        config.main_channel_username,
        sent.message_id,
    )


async def create_main_index(bot, was_pinned=None):
    async with _main_index_lock:
        text, _ = await build_main_index_message(bot=bot)
        return await _create_main_index(bot, text, was_pinned)


async def sync_main_index(
    bot,
    force_recreate=False,
    force_create=False,
):
    async with _main_index_lock:
        mid = await get_main_index_message_id()

        if not mid and not (force_create or force_recreate):
            return None

        text, _ = await build_main_index_message(bot=bot)
        channel = config.main_channel_id

        if not channel:
            raise ValueError("MAIN_CHANNEL_ID غير مضبوط.")

        pin = await get_pinned_message(
            config.database_path,
            "main_index",
            0,
            channel,
        )
        was_pinned = bool(pin["is_pinned"]) if pin else None

        if not mid or force_recreate:
            url = await _create_main_index(bot, text, was_pinned)

            if mid:
                try:
                    await _telegram_call(
                        bot.delete_message,
                        chat_id=channel,
                        message_id=mid,
                    )
                except Exception:
                    logger.exception(
                        "New main index published; "
                        "old message could not be removed"
                    )

            return url

        try:
            # تم تجميد التعديل التلقائي للحفاظ على تنسيقك اليدوي والإيموجيات
            # await _telegram_call(
            #     bot.edit_message_text,
            #     chat_id=channel,
            #     message_id=mid,
            #     text=text,
            #     parse_mode="HTML",
            #     disable_web_page_preview=True,
            # )
            pass
        except TelegramBadRequest as error:
            description = str(error).lower()

            if "message is not modified" in description:
                pass
            elif (
                "message to edit not found" in description
                or "message_id_invalid" in description
            ):
                return await _create_main_index(
                    bot,
                    text,
                    was_pinned,
                )
            else:
                raise

        return build_post_url(
            channel,
            config.main_channel_username,
            mid,
        )
