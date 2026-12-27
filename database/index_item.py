import asyncio
import logging
from typing import Any

try:
    from .connections import get_db, schema_cache_key
except ImportError:
    from database.connections import get_db, schema_cache_key

logger = logging.getLogger(__name__)
_schema_lock = asyncio.Lock()
_ready: set[Any] = set()

__all__ = [
    "ensure_main_index_table",
    "add_index_item",
    "get_index_items",
    "get_index_item_by_id",
    "update_index_item",
    "delete_index_item",
    "toggle_item_active",
    "move_item_order",
    "reorder_items",
    "add_main_index_item",
    "get_main_index_items",
    "get_main_index_item_by_id",
    "update_main_index_item",
    "delete_main_index_item",
]


async def ensure_main_index_table(db_path: str, *, force: bool = False) -> None:
    cache_key = schema_cache_key(db_path)
    if not force and cache_key is not None and cache_key in _ready:
        return

    async with _schema_lock:
        cache_key = schema_cache_key(db_path)
        if not force and cache_key is not None and cache_key in _ready:
            return

        async with get_db(db_path) as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS main_index_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    item_type TEXT NOT NULL DEFAULT 'url',
                    section TEXT NOT NULL DEFAULT 'top',
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    text_style TEXT NOT NULL DEFAULT 'normal',
                    link_mode TEXT NOT NULL DEFAULT 'hyperlink',
                    is_pinned INTEGER NOT NULL DEFAULT 0,
                    silent INTEGER NOT NULL DEFAULT 0,
                    caption TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            async with conn.execute("PRAGMA table_info(main_index_items);") as cur:
                rows = await cur.fetchall()
                cols = [r[1] if isinstance(r, tuple) else r["name"] for r in rows]
                col_defs = {
                    "item_type": "TEXT NOT NULL DEFAULT 'url'",
                    "section": "TEXT NOT NULL DEFAULT 'top'",
                    "sort_order": "INTEGER NOT NULL DEFAULT 0",
                    "is_active": "INTEGER NOT NULL DEFAULT 1",
                    "text_style": "TEXT NOT NULL DEFAULT 'normal'",
                    "link_mode": "TEXT NOT NULL DEFAULT 'hyperlink'",
                    "is_pinned": "INTEGER NOT NULL DEFAULT 0",
                    "silent": "INTEGER NOT NULL DEFAULT 0",
                    "caption": "TEXT NOT NULL DEFAULT ''",
                }
                for col_name, col_type in col_defs.items():
                    if col_name not in cols:
                        try:
                            await conn.execute(f"ALTER TABLE main_index_items ADD COLUMN {col_name} {col_type};")
                        except Exception:
                            pass

            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_main_index_sort ON main_index_items(sort_order ASC, id ASC);"
            )
            await conn.commit()

        final_key = schema_cache_key(db_path)
        if final_key is not None:
            _ready.add(final_key)


async def add_index_item(
    db_path: str,
    title: str,
    url: str,
    item_type: str = "url",
    section: str = "top",
    sort_order: int | None = None,
    is_active: int = 1,
    text_style: str = "normal",
    link_mode: str = "hyperlink",
    is_pinned: int = 0,
    silent: int = 0,
    caption: str = "",
) -> int | None:
    t_clean = title.strip()
    u_clean = url.strip()
    c_clean = (caption or "").strip()
    if not t_clean:
        return None

    await ensure_main_index_table(db_path)
    async with get_db(db_path) as conn:
        try:
            if sort_order is None:
                async with conn.execute(
                    "SELECT COALESCE(MAX(sort_order), 0) + 1 AS next_order FROM main_index_items WHERE section = ?;",
                    (section,),
                ) as cur:
                    row = await cur.fetchone()
                    sort_order = row["next_order"] if row else 1

            cursor = await conn.execute(
                """
                INSERT INTO main_index_items (
                    title, url, item_type, section, sort_order, is_active,
                    text_style, link_mode, is_pinned, silent, caption
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    t_clean,
                    u_clean,
                    item_type,
                    section,
                    sort_order,
                    is_active,
                    text_style,
                    link_mode,
                    is_pinned,
                    silent,
                    c_clean,
                ),
            )
            await conn.commit()
            return cursor.lastrowid
        except Exception:
            return None


async def get_index_items(
    db_path: str,
    section: str | None = None,
    only_active: bool = False,
) -> list[dict[str, Any]]:
    await ensure_main_index_table(db_path)
    async with get_db(db_path) as conn:
        try:
            conditions = []
            params = []
            if section:
                conditions.append("section = ?")
                params.append(section)
            if only_active:
                conditions.append("is_active = 1")

            where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
            query = f"SELECT * FROM main_index_items {where_clause} ORDER BY sort_order ASC, id ASC;"

            async with conn.execute(query, tuple(params)) as cur:
                rows = await cur.fetchall()
                return [dict(r) for r in rows]
        except Exception:
            return []


async def get_index_item_by_id(db_path: str, item_id: int) -> dict[str, Any] | None:
    await ensure_main_index_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                "SELECT * FROM main_index_items WHERE id = ?;",
                (item_id,),
            ) as cur:
                row = await cur.fetchone()
                return dict(row) if row else None
        except Exception:
            return None


async def update_index_item(
    db_path: str,
    item_id: int,
    title: str | None = None,
    url: str | None = None,
    item_type: str | None = None,
    section: str | None = None,
    sort_order: int | None = None,
    is_active: int | None = None,
    text_style: str | None = None,
    link_mode: str | None = None,
    is_pinned: int | None = None,
    silent: int | None = None,
    caption: str | None = None,
) -> bool:
    await ensure_main_index_table(db_path)
    fields, values = [], []

    if title is not None:
        fields.append("title = ?")
        values.append(title.strip())
    if url is not None:
        fields.append("url = ?")
        values.append(url.strip())
    if item_type is not None:
        fields.append("item_type = ?")
        values.append(item_type)
    if section is not None:
        fields.append("section = ?")
        values.append(section)
    if sort_order is not None:
        fields.append("sort_order = ?")
        values.append(int(sort_order))
    if is_active is not None:
        fields.append("is_active = ?")
        values.append(int(is_active))
    if text_style is not None:
        fields.append("text_style = ?")
        values.append(text_style)
    if link_mode is not None:
        fields.append("link_mode = ?")
        values.append(link_mode)
    if is_pinned is not None:
        fields.append("is_pinned = ?")
        values.append(int(is_pinned))
    if silent is not None:
        fields.append("silent = ?")
        values.append(int(silent))
    if caption is not None:
        fields.append("caption = ?")
        values.append(caption.strip())

    if not fields:
        return False

    values.append(item_id)
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute(
                f"UPDATE main_index_items SET {', '.join(fields)} WHERE id = ?;",
                tuple(values),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False


async def delete_index_item(db_path: str, item_id: int) -> bool:
    await ensure_main_index_table(db_path)
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute("DELETE FROM main_index_items WHERE id = ?;", (item_id,))
            await conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False


async def toggle_item_active(db_path: str, item_id: int) -> bool:
    await ensure_main_index_table(db_path)
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute(
                "UPDATE main_index_items SET is_active = CASE WHEN is_active = 1 THEN 0 ELSE 1 END WHERE id = ?;",
                (item_id,),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False


async def move_item_order(db_path: str, item_id: int, direction: str) -> bool:
    await ensure_main_index_table(db_path)
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                "SELECT id, section, sort_order FROM main_index_items WHERE id = ?;",
                (item_id,),
            ) as cur:
                current_item = await cur.fetchone()
                if not current_item:
                    return False

            section = current_item["section"]
            current_order = current_item["sort_order"]

            if direction == "up":
                async with conn.execute(
                    """
                    SELECT id, sort_order FROM main_index_items
                    WHERE section = ? AND sort_order < ?
                    ORDER BY sort_order DESC LIMIT 1;
                    """,
                    (section, current_order),
                ) as cur:
                    neighbor = await cur.fetchone()
            elif direction == "down":
                async with conn.execute(
                    """
                    SELECT id, sort_order FROM main_index_items
                    WHERE section = ? AND sort_order > ?
                    ORDER BY sort_order ASC LIMIT 1;
                    """,
                    (section, current_order),
                ) as cur:
                    neighbor = await cur.fetchone()
            else:
                return False

            if not neighbor:
                return False

            await conn.execute(
                "UPDATE main_index_items SET sort_order = ? WHERE id = ?;",
                (neighbor["sort_order"], current_item["id"]),
            )
            await conn.execute(
                "UPDATE main_index_items SET sort_order = ? WHERE id = ?;",
                (current_order, neighbor["id"]),
            )
            await conn.commit()
            return True
        except Exception:
            return False


async def reorder_items(db_path: str, item_orders: list[tuple[int, int]]) -> bool:
    await ensure_main_index_table(db_path)
    async with get_db(db_path) as conn:
        try:
            for item_id, new_order in item_orders:
                await conn.execute(
                    "UPDATE main_index_items SET sort_order = ? WHERE id = ?;",
                    (new_order, item_id),
                )
            await conn.commit()
            return True
        except Exception:
            return False


add_main_index_item = add_index_item
get_main_index_items = get_index_items
get_main_index_item_by_id = get_index_item_by_id
update_main_index_item = update_index_item
delete_main_index_item = delete_index_item