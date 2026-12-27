import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator
import aiosqlite

logger = logging.getLogger(__name__)


def schema_cache_key(db_path: str) -> tuple[str, int, int] | None:
    """Return a stable (resolved_path, inode, device) cache key for file-backed SQLite DBs.

    Returns None for ':memory:' or non-existent paths so initialization is never skipped.
    """
    raw = str(db_path or "").strip()
    if not raw or raw == ":memory:" or raw.startswith("file:"):
        return None
    try:
        resolved = Path(raw).resolve()
        st = resolved.stat()
        return (str(resolved), st.st_ino, st.st_dev)
    except OSError:
        return None


@asynccontextmanager
async def get_db(db_path: str) -> AsyncGenerator[aiosqlite.Connection, None]:
    conn = await aiosqlite.connect(db_path, timeout=10.0)
    conn.row_factory = aiosqlite.Row
    try:
        await conn.execute("PRAGMA foreign_keys = ON;")
        await conn.execute("PRAGMA busy_timeout = 10000;")
        await conn.execute("PRAGMA synchronous = NORMAL;")
        await conn.execute("PRAGMA cache_size = -32000;")
        await conn.execute("PRAGMA temp_store = MEMORY;")
        yield conn
    except Exception:
        await conn.rollback()
        raise
    finally:
        await conn.close()


async def _ensure_column(
    db: aiosqlite.Connection, table_name: str, column_name: str, column_def: str
) -> None:
    async with db.execute(f"PRAGMA table_info({table_name});") as cursor:
        rows = await cursor.fetchall()
        columns = [row[1] if isinstance(row, tuple) else row["name"] for row in rows]
        if column_name not in columns:
            try:
                await db.execute(
                    f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_def};"
                )
                logger.info("Table '%s' migrated: added column '%s'", table_name, column_name)
            except Exception as e:
                logger.warning("Failed to add column '%s' to '%s': %s", column_name, table_name, e)


async def init_db(db_path: str) -> None:
    if str(db_path).strip() != ":memory:":
        db_file = Path(db_path)
        db_file.parent.mkdir(parents=True, exist_ok=True)

    async with get_db(db_path) as db:
        await db.execute("PRAGMA journal_mode = WAL;")
        await db.execute("PRAGMA synchronous = NORMAL;")

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS departments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                custom_symbol TEXT DEFAULT NULL,
                custom_separator TEXT DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS subjects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                department_id INTEGER NOT NULL,
                academic_year INTEGER NOT NULL DEFAULT 1,
                course INTEGER NOT NULL DEFAULT 1,
                name TEXT NOT NULL,
                index_message_id INTEGER DEFAULT NULL,
                custom_symbol TEXT DEFAULT NULL,
                custom_separator TEXT DEFAULT NULL,
                link_style TEXT DEFAULT NULL,
                header_text TEXT DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (department_id) REFERENCES departments(id) ON DELETE CASCADE,
                UNIQUE (department_id, academic_year, course, name COLLATE NOCASE)
            );
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS lectures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject_id INTEGER NOT NULL,
                content_kind TEXT NOT NULL DEFAULT 'lecture',
                item_number INTEGER NOT NULL,
                title TEXT DEFAULT '',
                file_id TEXT DEFAULT '',
                content_type TEXT NOT NULL DEFAULT 'document',
                message_id INTEGER DEFAULT 0,
                channel_id TEXT NOT NULL DEFAULT '',
                post_url TEXT NOT NULL DEFAULT '',
                custom_prefix TEXT DEFAULT NULL,
                custom_symbol TEXT DEFAULT NULL,
                symbol_scope TEXT DEFAULT 'both',
                link_style TEXT DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE,
                UNIQUE (subject_id, content_kind, item_number)
            );
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS index_messages (
                index_tag TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_preferences (
                admin_id INTEGER PRIMARY KEY,
                department_id INTEGER DEFAULT 0,
                selected_stages TEXT DEFAULT '',
                current_course INTEGER DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_id INTEGER NOT NULL,
                admin_name TEXT NOT NULL,
                action_type TEXT NOT NULL,
                details TEXT NOT NULL,
                target TEXT DEFAULT '',
                target_type TEXT DEFAULT '',
                target_id INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_usage_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                user_name TEXT NOT NULL,
                username TEXT DEFAULT '',
                activity TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

        await db.execute(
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
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS format_templates (
                target_type TEXT NOT NULL DEFAULT 'global',
                target_id INTEGER NOT NULL DEFAULT 0,
                separator TEXT NOT NULL DEFAULT '------',
                button_text TEXT NOT NULL DEFAULT 'فتح ↗️',
                link_style TEXT NOT NULL DEFAULT 'hyperlink',
                symbol TEXT NOT NULL DEFAULT '-',
                symbol_position TEXT NOT NULL DEFAULT 'item',
                header_text TEXT NOT NULL DEFAULT 'Lec Index',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (target_type, target_id)
            );
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS message_registry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_type TEXT NOT NULL,
                entity_id INTEGER NOT NULL,
                channel_id TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                message_type TEXT NOT NULL DEFAULT 'file',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (entity_type, entity_id, channel_id, message_id)
            );
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS import_conflicts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_id INTEGER NOT NULL,
                subject_id INTEGER NOT NULL,
                lecture_number INTEGER NOT NULL,
                content_kind TEXT NOT NULL DEFAULT 'lecture',
                old_post_url TEXT NOT NULL DEFAULT '',
                new_post_url TEXT NOT NULL DEFAULT '',
                title TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS pinned_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_type TEXT NOT NULL,
                target_id INTEGER NOT NULL,
                channel_id TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                is_pinned INTEGER NOT NULL DEFAULT 1,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (target_type, target_id, channel_id)
            );
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS exam_hub_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            );
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_users (
                user_id INTEGER PRIMARY KEY,
                full_name TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                downloads_count INTEGER NOT NULL DEFAULT 0,
                is_blocked INTEGER NOT NULL DEFAULT 0
            );
            """
        )

        await db.execute(
            """
            INSERT OR IGNORE INTO format_templates (
                target_type, target_id, separator, button_text,
                link_style, symbol, symbol_position, header_text
            ) VALUES ('global', 0, '------', 'فتح ↗️', 'hyperlink', '-', 'item', 'Lec Index');
            """
        )

        await _ensure_column(db, "departments", "custom_symbol", "TEXT DEFAULT NULL")
        await _ensure_column(db, "departments", "custom_separator", "TEXT DEFAULT NULL")

        await _ensure_column(db, "subjects", "custom_symbol", "TEXT DEFAULT NULL")
        await _ensure_column(db, "subjects", "custom_separator", "TEXT DEFAULT NULL")
        await _ensure_column(db, "subjects", "link_style", "TEXT DEFAULT NULL")
        await _ensure_column(db, "subjects", "header_text", "TEXT DEFAULT NULL")

        await _ensure_column(db, "lectures", "title", "TEXT DEFAULT ''")
        await _ensure_column(db, "lectures", "custom_prefix", "TEXT DEFAULT NULL")
        await _ensure_column(db, "lectures", "custom_symbol", "TEXT DEFAULT NULL")
        await _ensure_column(db, "lectures", "symbol_scope", "TEXT DEFAULT 'both'")
        await _ensure_column(db, "lectures", "link_style", "TEXT DEFAULT NULL")

        await _ensure_column(db, "admin_actions", "target", "TEXT DEFAULT ''")
        await _ensure_column(db, "admin_actions", "target_type", "TEXT DEFAULT ''")
        await _ensure_column(db, "admin_actions", "target_id", "INTEGER DEFAULT 0")

        await _ensure_column(db, "index_messages", "index_tag", "TEXT")
        try:
            await db.execute("UPDATE index_messages SET index_tag = index_type WHERE index_tag IS NULL AND index_type IS NOT NULL;")
        except Exception:
            pass

        await _ensure_column(db, "main_index_items", "item_type", "TEXT NOT NULL DEFAULT 'url'")
        await _ensure_column(db, "main_index_items", "is_active", "INTEGER NOT NULL DEFAULT 1")
        await _ensure_column(db, "main_index_items", "section", "TEXT NOT NULL DEFAULT 'top'")
        await _ensure_column(db, "main_index_items", "sort_order", "INTEGER NOT NULL DEFAULT 0")
        await _ensure_column(db, "main_index_items", "text_style", "TEXT NOT NULL DEFAULT 'normal'")
        await _ensure_column(db, "main_index_items", "link_mode", "TEXT NOT NULL DEFAULT 'hyperlink'")
        await _ensure_column(db, "main_index_items", "is_pinned", "INTEGER NOT NULL DEFAULT 0")
        await _ensure_column(db, "main_index_items", "silent", "INTEGER NOT NULL DEFAULT 0")

        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_departments_name ON departments(name COLLATE NOCASE);"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_admin_actions_time ON admin_actions(created_at DESC);"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_bot_usage_time ON bot_usage_log(created_at DESC);"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_main_index_sort ON main_index_items(sort_order ASC, id ASC);"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_import_conflicts_pending ON import_conflicts(admin_id, status);"
        )

        async with db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('student_profiles', 'exam_summaries');"
        ) as cur:
            existing_optional = {row[0] for row in await cur.fetchall()}

        if "student_profiles" in existing_optional:
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_student_profiles_lookup ON student_profiles(dept_id, stage, course);"
            )
        if "exam_summaries" in existing_optional:
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_exam_summaries_subject ON exam_summaries(subject_id);"
            )

        await db.commit()
        logger.info("Database initialized successfully at: %s", db_path)
