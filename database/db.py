import sys
import logging
from typing import Any

from .connections import get_db, init_db

from .departments import (
    add_department,
    get_departments,
    get_department_by_id,
    rename_department,
    delete_department,
)

from .subjects import (
    add_subject,
    get_subjects_by_hierarchy,
    get_all_subjects_for_department,
    get_subjects_by_department,
    get_subject_by_id,
    update_subject_index_message_id,
    delete_subject,
)

try:
    from .subjects import rename_subject
except ImportError:
    async def rename_subject(db_path: str, subject_id: int, new_name: str) -> bool:
        async with get_db(db_path) as conn:
            cur = await conn.execute("UPDATE subjects SET name = ? WHERE id = ?;", (new_name.strip(), subject_id))
            await conn.commit()
            return cur.rowcount > 0

update_subject_name = rename_subject

from .lectures import (
    extract_message_id_from_url,
    get_next_item_number,
    get_lecture_by_kind_and_num,
    add_or_replace_lecture,
    add_legacy_lecture,
    get_lectures_for_subject,
    count_lectures_by_subject,
    get_lecture_by_id,
    delete_lecture,
    update_lecture_media,
)

try:
    from .lectures import update_lecture_num
except ImportError:
    async def update_lecture_num(db_path: str, lecture_id: int, new_num: int) -> bool:
        async with get_db(db_path) as conn:
            cur = await conn.execute("UPDATE lectures SET item_number = ? WHERE id = ?;", (new_num, lecture_id))
            await conn.commit()
            return cur.rowcount > 0

update_lecture_number = update_lecture_num

async def update_lecture_symbol(db_path: str, lecture_id: int, symbol: str | None, scope: str = "both") -> bool:
    async with get_db(db_path) as conn:
        try:
            await conn.execute("ALTER TABLE lectures ADD COLUMN custom_symbol TEXT DEFAULT NULL;")
        except Exception:
            pass
        try:
            await conn.execute("ALTER TABLE lectures ADD COLUMN symbol_scope TEXT DEFAULT 'both';")
        except Exception:
            pass
        cur = await conn.execute(
            "UPDATE lectures SET custom_symbol = ?, symbol_scope = ? WHERE id = ?;",
            (symbol, scope, lecture_id),
        )
        await conn.commit()
        return cur.rowcount > 0

async def reset_lecture_symbol(db_path: str, lecture_id: int) -> bool:
    async with get_db(db_path) as conn:
        cur = await conn.execute(
            "UPDATE lectures SET custom_symbol = NULL, symbol_scope = 'both' WHERE id = ?;",
            (lecture_id,),
        )
        await conn.commit()
        return cur.rowcount > 0

_stats_mod = None
try:
    from . import stats as _stats_mod
except Exception:
    try:
        from . import states as _stats_mod
    except Exception:
        _stats_mod = None

_index_item_mod = None
try:
    from . import index_item as _index_item_mod
except Exception:
    _index_item_mod = None

async def _fb_get_system_stats(db_path: str) -> dict[str, int]:
    async with get_db(db_path) as conn:
        depts, subjs, lects = 0, 0, 0
        try:
            async with conn.execute("SELECT COUNT(*) AS total FROM departments;") as cur:
                r = await cur.fetchone()
                depts = r["total"] if r else 0
        except Exception:
            pass
        try:
            async with conn.execute("SELECT COUNT(*) AS total FROM subjects;") as cur:
                r = await cur.fetchone()
                subjs = r["total"] if r else 0
        except Exception:
            pass
        try:
            async with conn.execute("SELECT COUNT(*) AS total FROM lectures;") as cur:
                r = await cur.fetchone()
                lects = r["total"] if r else 0
        except Exception:
            pass
        return {"departments": depts, "subjects": subjs, "lectures": lects}

async def _fb_get_index_message(db_path: str, index_type: str) -> dict | None:
    async with get_db(db_path) as conn:
        try:
            async with conn.execute("SELECT * FROM index_messages WHERE index_tag = ? LIMIT 1;", (index_type,)) as cur:
                r = await cur.fetchone()
                return dict(r) if r else None
        except Exception:
            try:
                async with conn.execute("SELECT * FROM index_messages WHERE index_type = ? LIMIT 1;", (index_type,)) as cur:
                    r = await cur.fetchone()
                    return dict(r) if r else None
            except Exception:
                return None

async def _fb_get_main_index_message_id(db_path: str) -> int | None:
    async with get_db(db_path) as conn:
        try:
            async with conn.execute("SELECT value FROM bot_settings WHERE key = 'main_index_message_id';") as cur:
                r = await cur.fetchone()
                if r and r["value"] and str(r["value"]).isdigit():
                    return int(r["value"])
        except Exception:
            pass
    saved = await _fb_get_index_message(db_path, "main")
    if saved and saved.get("message_id"):
        try:
            return int(saved["message_id"])
        except Exception:
            pass
    return None

async def _fb_save_index_message(db_path: str, index_type: str, channel_id: str | int, message_id: int) -> None:
    async with get_db(db_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO index_messages (index_tag, channel_id, message_id, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(index_tag) DO UPDATE SET
                    channel_id = excluded.channel_id,
                    message_id = excluded.message_id,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (index_type, str(channel_id), message_id),
            )
        except Exception:
            await conn.execute(
                """
                INSERT INTO index_messages (index_type, channel_id, message_id, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(index_type) DO UPDATE SET
                    channel_id = excluded.channel_id,
                    message_id = excluded.message_id,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (index_type, str(channel_id), message_id),
            )
        if index_type in ("main", "main_index"):
            try:
                await conn.execute(
                    """
                    INSERT INTO bot_settings (key, value) VALUES ('main_index_message_id', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value;
                    """,
                    (str(message_id),),
                )
            except Exception:
                pass
        await conn.commit()

async def _fb_get_stage_index_message(db_path: str, department_id: int, academic_year: int) -> int | None:
    key = f"stage_{department_id}_{academic_year}"
    saved = await _fb_get_index_message(db_path, key)
    if saved and saved.get("message_id"):
        try:
            return int(saved["message_id"])
        except Exception:
            pass
    return None

async def _fb_save_stage_index_message(db_path: str, department_id: int, academic_year: int, channel_id: str | int, message_id: int) -> None:
    key = f"stage_{department_id}_{academic_year}"
    await _fb_save_index_message(db_path, key, channel_id, message_id)

async def _fb_get_admin_preferences(db_path: str, admin_id: int) -> dict:
    async with get_db(db_path) as conn:
        try:
            async with conn.execute("SELECT department_id, selected_stages, current_course FROM admin_preferences WHERE admin_id = ?;", (admin_id,)) as cur:
                r = await cur.fetchone()
                if r:
                    raw = r["selected_stages"] or ""
                    stages = [int(x) for x in raw.split(",") if x.strip().isdigit()]
                    return {"department_id": r["department_id"] or 0, "selected_stages": stages, "current_course": r["current_course"] or 0}
        except Exception:
            pass
    return {"department_id": 0, "selected_stages": [], "current_course": 0}

async def _fb_save_admin_preferences(db_path: str, admin_id: int, department_id: int, selected_stages: list[int], current_course: int) -> None:
    stages_str = ",".join(str(s) for s in sorted(set(selected_stages)))
    async with get_db(db_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO admin_preferences (admin_id, department_id, selected_stages, current_course, updated_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(admin_id) DO UPDATE SET
                    department_id = excluded.department_id,
                    selected_stages = excluded.selected_stages,
                    current_course = excluded.current_course,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (admin_id, department_id, stages_str, current_course),
            )
            await conn.commit()
        except Exception:
            pass

async def _fb_log_admin_action(db_path: str, admin_id: int, admin_name: str, action_type: str, details: str) -> None:
    try:
        async with get_db(db_path) as conn:
            await conn.execute(
                "INSERT INTO admin_actions (admin_id, admin_name, action_type, details) VALUES (?, ?, ?, ?);",
                (admin_id, admin_name, action_type, details),
            )
            await conn.commit()
    except Exception:
        pass

async def _fb_get_recent_admin_actions(db_path: str, limit: int = 15) -> list[dict]:
    async with get_db(db_path) as conn:
        try:
            async with conn.execute("SELECT * FROM admin_actions ORDER BY id DESC LIMIT ?;", (limit,)) as cur:
                return [dict(r) for r in await cur.fetchall()]
        except Exception:
            return []

async def _fb_log_bot_activity(db_path: str, user_id: int, user_name: str, username: str | None, activity: str) -> None:
    try:
        clean_handle = f"@{username.lstrip('@')}" if username else "بدون معرف"
        async with get_db(db_path) as conn:
            await conn.execute(
                "INSERT INTO bot_usage_log (user_id, user_name, username, activity) VALUES (?, ?, ?, ?);",
                (user_id, user_name, clean_handle, activity),
            )
            await conn.commit()
    except Exception:
        pass

async def _fb_get_bot_usage_logs(db_path: str, limit: int = 8, offset: int = 0) -> list[dict]:
    async with get_db(db_path) as conn:
        try:
            async with conn.execute("SELECT * FROM bot_usage_log ORDER BY id DESC LIMIT ? OFFSET ?;", (limit, offset)) as cur:
                return [dict(r) for r in await cur.fetchall()]
        except Exception:
            return []

async def _fb_get_main_index_items(db_path: str, only_active: bool = True) -> list[dict]:
    async with get_db(db_path) as conn:
        try:
            q = "SELECT * FROM main_index_items"
            if only_active:
                q += " WHERE is_active = 1"
            q += " ORDER BY sort_order ASC, id ASC;"
            async with conn.execute(q) as cur:
                return [dict(r) for r in await cur.fetchall()]
        except Exception:
            return []

async def _fb_get_main_index_item_by_id(db_path: str, item_id: int) -> dict | None:
    async with get_db(db_path) as conn:
        try:
            async with conn.execute("SELECT * FROM main_index_items WHERE id = ?;", (item_id,)) as cur:
                r = await cur.fetchone()
                return dict(r) if r else None
        except Exception:
            return None

async def _fb_add_main_index_item(
    db_path: str,
    title: str,
    url: str,
    section: str = "top",
    sort_order: int = 0,
    item_type: str = "url",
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
    try:
        async with get_db(db_path) as conn:
            try:
                await conn.execute("ALTER TABLE main_index_items ADD COLUMN caption TEXT DEFAULT '';")
                await conn.commit()
            except Exception:
                pass
            cur = await conn.execute(
                """
                INSERT INTO main_index_items (
                    title, url, section, sort_order, item_type, is_active,
                    text_style, link_mode, is_pinned, silent, caption
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (t_clean, u_clean, section, sort_order, item_type, is_active, text_style, link_mode, is_pinned, silent, c_clean),
            )
            await conn.commit()
            return cur.lastrowid
    except Exception:
        return None

async def _fb_delete_main_index_item(db_path: str, item_id: int) -> bool:
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute("DELETE FROM main_index_items WHERE id = ?;", (item_id,))
            await conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False

async def _fb_update_main_index_item(
    db_path: str,
    item_id: int,
    title: str | None = None,
    url: str | None = None,
    section: str | None = None,
    sort_order: int | None = None,
    item_type: str | None = None,
    is_active: int | None = None,
    text_style: str | None = None,
    link_mode: str | None = None,
    is_pinned: int | None = None,
    silent: int | None = None,
    caption: str | None = None,
) -> bool:
    fields, values = [], []
    if title is not None:
        fields.append("title = ?")
        values.append(title.strip())
    if url is not None:
        fields.append("url = ?")
        values.append(url.strip())
    if section is not None:
        fields.append("section = ?")
        values.append(section)
    if sort_order is not None:
        fields.append("sort_order = ?")
        values.append(sort_order)
    if item_type is not None:
        fields.append("item_type = ?")
        values.append(item_type)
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
            cur = await conn.execute(f"UPDATE main_index_items SET {', '.join(fields)} WHERE id = ?;", tuple(values))
            await conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False

async def register_message(
    db_path: str,
    entity_type: str,
    entity_id: int,
    channel_id: str | int,
    message_id: int,
    message_type: str = "file",
) -> bool:
    async with get_db(db_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO message_registry (entity_type, entity_id, channel_id, message_id, message_type)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(entity_type, entity_id, channel_id, message_id) DO UPDATE SET
                    message_type = excluded.message_type;
                """,
                (entity_type, entity_id, str(channel_id), message_id, message_type),
            )
            await conn.commit()
            return True
        except Exception:
            return False

async def get_registered_messages(db_path: str, entity_type: str, entity_id: int) -> list[dict]:
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                "SELECT * FROM message_registry WHERE entity_type = ? AND entity_id = ? ORDER BY id ASC;",
                (entity_type, entity_id),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]
        except Exception:
            return []

async def delete_registered_message(db_path: str, entity_type: str, entity_id: int, channel_id: str | int, message_id: int) -> bool:
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute(
                "DELETE FROM message_registry WHERE entity_type = ? AND entity_id = ? AND channel_id = ? AND message_id = ?;",
                (entity_type, entity_id, str(channel_id), message_id),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False

async def add_import_conflict(
    db_path: str,
    admin_id: int,
    subject_id: int,
    lecture_number: int,
    content_kind: str = "lecture",
    old_post_url: str = "",
    new_post_url: str = "",
    title: str = "",
) -> int | None:
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute(
                """
                INSERT INTO import_conflicts (
                    admin_id, subject_id, lecture_number, content_kind, old_post_url, new_post_url, title, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending');
                """,
                (admin_id, subject_id, lecture_number, content_kind, old_post_url, new_post_url, title),
            )
            await conn.commit()
            return cur.lastrowid
        except Exception:
            return None

async def get_pending_conflicts(db_path: str, admin_id: int) -> list[dict]:
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                "SELECT * FROM import_conflicts WHERE admin_id = ? AND status = 'pending' ORDER BY id ASC;",
                (admin_id,),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]
        except Exception:
            return []

async def resolve_import_conflict(db_path: str, conflict_id: int, status: str) -> bool:
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute(
                "UPDATE import_conflicts SET status = ? WHERE id = ?;",
                (status, conflict_id),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False

async def clear_admin_conflicts(db_path: str, admin_id: int) -> bool:
    async with get_db(db_path) as conn:
        try:
            await conn.execute("DELETE FROM import_conflicts WHERE admin_id = ?;", (admin_id,))
            await conn.commit()
            return True
        except Exception:
            return False

async def set_message_pinned(
    db_path: str,
    target_type: str,
    target_id: int,
    channel_id: str | int,
    message_id: int,
    is_pinned: int = 1,
) -> bool:
    async with get_db(db_path) as conn:
        try:
            await conn.execute(
                """
                INSERT INTO pinned_messages (target_type, target_id, channel_id, message_id, is_pinned, updated_at)
                VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(target_type, target_id, channel_id) DO UPDATE SET
                    message_id = excluded.message_id,
                    is_pinned = excluded.is_pinned,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (target_type, target_id, str(channel_id), message_id, is_pinned),
            )
            await conn.commit()
            return True
        except Exception:
            return False

async def get_pinned_message(db_path: str, target_type: str, target_id: int, channel_id: str | int) -> dict | None:
    async with get_db(db_path) as conn:
        try:
            async with conn.execute(
                "SELECT * FROM pinned_messages WHERE target_type = ? AND target_id = ? AND channel_id = ? LIMIT 1;",
                (target_type, target_id, str(channel_id)),
            ) as cur:
                r = await cur.fetchone()
                return dict(r) if r else None
        except Exception:
            return None

async def delete_pinned_message(db_path: str, target_type: str, target_id: int, channel_id: str | int) -> bool:
    async with get_db(db_path) as conn:
        try:
            cur = await conn.execute(
                "DELETE FROM pinned_messages WHERE target_type = ? AND target_id = ? AND channel_id = ?;",
                (target_type, target_id, str(channel_id)),
            )
            await conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False

def _resolve_fn(name: str, fallback_fn):
    if _stats_mod and hasattr(_stats_mod, name):
        return getattr(_stats_mod, name)
    return fallback_fn

def _resolve_index_item_fn(name: str, fallback_fn):
    if _index_item_mod and hasattr(_index_item_mod, name):
        return getattr(_index_item_mod, name)
    return fallback_fn

get_system_stats = _resolve_fn("get_system_stats", _fb_get_system_stats)
get_index_message = _resolve_fn("get_index_message", _fb_get_index_message)
get_main_index_message_id = _resolve_fn("get_main_index_message_id", _fb_get_main_index_message_id)
save_index_message = _resolve_fn("save_index_message", _fb_save_index_message)
get_stage_index_message = _resolve_fn("get_stage_index_message", _fb_get_stage_index_message)
save_stage_index_message = _resolve_fn("save_stage_index_message", _fb_save_stage_index_message)
get_admin_preferences = _resolve_fn("get_admin_preferences", _fb_get_admin_preferences)
save_admin_preferences = _resolve_fn("save_admin_preferences", _fb_save_admin_preferences)
log_admin_action = _resolve_fn("log_admin_action", _fb_log_admin_action)
get_recent_admin_actions = _resolve_fn("get_recent_admin_actions", _fb_get_recent_admin_actions)
log_bot_activity = _resolve_fn("log_bot_activity", _fb_log_bot_activity)
get_bot_usage_logs = _resolve_fn("get_bot_usage_logs", _fb_get_bot_usage_logs)

get_main_index_items = _resolve_index_item_fn("get_index_items", _fb_get_main_index_items)
get_main_index_item_by_id = _resolve_index_item_fn("get_index_item_by_id", _fb_get_main_index_item_by_id)
add_main_index_item = _resolve_index_item_fn("add_index_item", _fb_add_main_index_item)
delete_main_index_item = _resolve_index_item_fn("delete_index_item", _fb_delete_main_index_item)
update_main_index_item = _resolve_index_item_fn("update_index_item", _fb_update_main_index_item)

try:
    from .templates import (
        get_template_record,
        get_resolved_template,
        upsert_template,
        reset_template_to_default,
    )
except ImportError:
    async def get_template_record(*args, **kwargs) -> dict | None:
        return None
    async def get_resolved_template(*args, **kwargs) -> dict:
        return {}
    async def upsert_template(*args, **kwargs) -> bool:
        return False
    async def reset_template_to_default(*args, **kwargs) -> bool:
        return False

__all__ = [
    "get_db",
    "init_db",
    "add_department",
    "get_departments",
    "get_department_by_id",
    "rename_department",
    "delete_department",
    "add_subject",
    "get_subjects_by_hierarchy",
    "get_all_subjects_for_department",
    "get_subjects_by_department",
    "get_subject_by_id",
    "rename_subject",
    "update_subject_name",
    "update_subject_index_message_id",
    "delete_subject",
    "extract_message_id_from_url",
    "get_next_item_number",
    "get_lecture_by_kind_and_num",
    "add_or_replace_lecture",
    "add_legacy_lecture",
    "get_lectures_for_subject",
    "count_lectures_by_subject",
    "get_lecture_by_id",
    "delete_lecture",
    "update_lecture_num",
    "update_lecture_number",
    "update_lecture_media",
    "update_lecture_symbol",
    "reset_lecture_symbol",
    "get_system_stats",
    "get_index_message",
    "get_main_index_message_id",
    "save_index_message",
    "get_stage_index_message",
    "save_stage_index_message",
    "get_admin_preferences",
    "save_admin_preferences",
    "log_admin_action",
    "get_recent_admin_actions",
    "log_bot_activity",
    "get_bot_usage_logs",
    "get_main_index_items",
    "get_main_index_item_by_id",
    "add_main_index_item",
    "delete_main_index_item",
    "update_main_index_item",
    "register_message",
    "get_registered_messages",
    "delete_registered_message",
    "add_import_conflict",
    "get_pending_conflicts",
    "resolve_import_conflict",
    "clear_admin_conflicts",
    "set_message_pinned",
    "get_pinned_message",
    "delete_pinned_message",
    "get_template_record",
    "get_resolved_template",
    "upsert_template",
    "reset_template_to_default",
]