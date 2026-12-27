"""Persistent student preferences; no changes to the academic archive."""

import asyncio
import logging
from typing import Any

from database import db
from database.connections import schema_cache_key

logger = logging.getLogger(__name__)
_schema_lock = asyncio.Lock()
_ready: set[Any] = set()


async def init_student_profiles_schema(db_path: str) -> None:
    async with _schema_lock:
        async with db.get_db(db_path) as conn:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS student_profiles (
                    user_id INTEGER PRIMARY KEY,
                    dept_id INTEGER NOT NULL,
                    stage INTEGER NOT NULL CHECK(stage BETWEEN 1 AND 4),
                    course INTEGER NOT NULL CHECK(course IN (1, 2)),
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(dept_id) REFERENCES departments(id) ON DELETE CASCADE
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_student_profiles_lookup
                ON student_profiles(dept_id, stage, course)
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS bot_users (
                    user_id INTEGER PRIMARY KEY,
                    full_name TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    downloads_count INTEGER NOT NULL DEFAULT 0,
                    is_blocked INTEGER NOT NULL DEFAULT 0
                )
            """)
            await conn.commit()

        key = schema_cache_key(db_path)
        if key is not None:
            _ready.add(key)


async def _ensure_student_profiles_ready(db_path: str) -> None:
    key = schema_cache_key(db_path)
    if key is not None and key in _ready:
        return
    await init_student_profiles_schema(db_path)


async def get_student_profile(db_path: str, user_id: int) -> dict | None:
    async with db.get_db(db_path) as conn:
        async with conn.execute("""
            SELECT p.*, d.name AS department_name
            FROM student_profiles p JOIN departments d ON d.id = p.dept_id
            WHERE p.user_id = ?
        """, (user_id,)) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def upsert_student_profile(
    db_path: str, user_id: int, dept_id: int, stage: int, course: int,
) -> None:
    if user_id <= 0 or dept_id <= 0 or stage not in (1, 2, 3, 4) or course not in (1, 2):
        raise ValueError("Invalid student profile")
    async with db.get_db(db_path) as conn:
        async with conn.execute("""
            INSERT INTO student_profiles(user_id, dept_id, stage, course)
            SELECT ?, ?, ?, ? WHERE EXISTS(SELECT 1 FROM departments WHERE id = ?)
            ON CONFLICT(user_id) DO UPDATE SET
                dept_id = excluded.dept_id, stage = excluded.stage,
                course = excluded.course, updated_at = CURRENT_TIMESTAMP
        """, (user_id, dept_id, stage, course, dept_id)) as cursor:
            if cursor.rowcount == 0:
                raise ValueError("Department no longer exists")
        await conn.commit()


async def touch_bot_user(
    db_path: str,
    user_id: int,
    full_name: str = "",
    username: str = "",
    increment_download: bool = False,
    is_blocked: bool = False,
) -> None:
    if not user_id or user_id <= 0:
        return
    clean_name = (full_name or "مستخدم").strip()
    clean_user = (username or "").strip().lstrip("@")
    inc = 1 if increment_download else 0
    blk = 1 if is_blocked else 0
    try:
        await _ensure_student_profiles_ready(db_path)
        async with db.get_db(db_path) as conn:
            await conn.execute("""
                INSERT INTO bot_users (user_id, full_name, username, downloads_count, is_blocked)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    full_name = CASE WHEN excluded.full_name != '' THEN excluded.full_name ELSE bot_users.full_name END,
                    username = excluded.username,
                    last_active = CURRENT_TIMESTAMP,
                    downloads_count = bot_users.downloads_count + ?,
                    is_blocked = ?
            """, (user_id, clean_name, clean_user, inc, blk, inc, blk))
            await conn.commit()
    except Exception as e:
        logger.warning("touch_bot_user failed for user %s: %s", user_id, e)
