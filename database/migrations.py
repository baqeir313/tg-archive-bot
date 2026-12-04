import logging
import shutil
from datetime import datetime
from pathlib import Path
import aiosqlite

try:
    from .connections import get_db
except ImportError:
    from database.connections import get_db

logger = logging.getLogger(__name__)

__all__ = [
    "backup_database",
    "get_existing_tables",
    "get_table_columns",
    "migrate_schema",
]


def backup_database(db_path: str) -> Path | None:
    source_path = Path(db_path)
    if not source_path.exists():
        return None

    try:
        backup_dir = source_path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_file = backup_dir / f"{source_path.stem}_backup_{timestamp}{source_path.suffix}"

        shutil.copy2(source_path, backup_file)
        logger.info("Database backup created: %s", backup_file)
        return backup_file
    except Exception as e:
        logger.error("Failed to backup database: %s", e)
        return None


async def get_existing_tables(conn: aiosqlite.Connection) -> set[str]:
    async with conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
    ) as cur:
        rows = await cur.fetchall()
        return {r["name"] for r in rows}


async def get_table_columns(conn: aiosqlite.Connection, table_name: str) -> set[str]:
    async with conn.execute(f"PRAGMA table_info({table_name});") as cur:
        rows = await cur.fetchall()
        return {r[1] if isinstance(r, tuple) else r["name"] for r in rows}


async def migrate_schema(db_path: str) -> bool:
    backup_file = backup_database(db_path)
    if backup_file:
        logger.info("Pre-migration safety backup completed.")

    try:
        async with get_db(db_path) as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    migration_name TEXT NOT NULL UNIQUE,
                    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )

            existing_tables = await get_existing_tables(conn)

            if "departments" in existing_tables:
                dept_cols = await get_table_columns(conn, "departments")
                if "custom_symbol" not in dept_cols:
                    await conn.execute("ALTER TABLE departments ADD COLUMN custom_symbol TEXT DEFAULT NULL;")
                if "custom_separator" not in dept_cols:
                    await conn.execute("ALTER TABLE departments ADD COLUMN custom_separator TEXT DEFAULT NULL;")

            if "subjects" in existing_tables:
                subject_cols = await get_table_columns(conn, "subjects")
                if "index_message_id" not in subject_cols:
                    await conn.execute("ALTER TABLE subjects ADD COLUMN index_message_id INTEGER DEFAULT NULL;")
                if "custom_symbol" not in subject_cols:
                    await conn.execute("ALTER TABLE subjects ADD COLUMN custom_symbol TEXT DEFAULT NULL;")
                if "custom_separator" not in subject_cols:
                    await conn.execute("ALTER TABLE subjects ADD COLUMN custom_separator TEXT DEFAULT NULL;")
                if "link_style" not in subject_cols:
                    await conn.execute("ALTER TABLE subjects ADD COLUMN link_style TEXT DEFAULT NULL;")
                if "header_text" not in subject_cols:
                    await conn.execute("ALTER TABLE subjects ADD COLUMN header_text TEXT DEFAULT NULL;")

            if "lectures" in existing_tables:
                lecture_cols = await get_table_columns(conn, "lectures")
                if "title" not in lecture_cols:
                    await conn.execute("ALTER TABLE lectures ADD COLUMN title TEXT DEFAULT '';")
                if "content_type" not in lecture_cols:
                    await conn.execute("ALTER TABLE lectures ADD COLUMN content_type TEXT NOT NULL DEFAULT 'document';")
                if "channel_id" not in lecture_cols:
                    await conn.execute("ALTER TABLE lectures ADD COLUMN channel_id TEXT NOT NULL DEFAULT '';")
                if "custom_prefix" not in lecture_cols:
                    await conn.execute("ALTER TABLE lectures ADD COLUMN custom_prefix TEXT DEFAULT NULL;")
                if "custom_symbol" not in lecture_cols:
                    await conn.execute("ALTER TABLE lectures ADD COLUMN custom_symbol TEXT DEFAULT NULL;")
                if "symbol_scope" not in lecture_cols:
                    await conn.execute("ALTER TABLE lectures ADD COLUMN symbol_scope TEXT DEFAULT 'both';")
                if "link_style" not in lecture_cols:
                    await conn.execute("ALTER TABLE lectures ADD COLUMN link_style TEXT DEFAULT NULL;")

            if "admin_preferences" not in existing_tables:
                await conn.execute(
                    """
                    CREATE TABLE admin_preferences (
                        admin_id INTEGER PRIMARY KEY,
                        department_id INTEGER DEFAULT 0,
                        selected_stages TEXT DEFAULT '',
                        current_course INTEGER DEFAULT 0,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
            else:
                pref_cols = await get_table_columns(conn, "admin_preferences")
                if "current_course" not in pref_cols:
                    await conn.execute("ALTER TABLE admin_preferences ADD COLUMN current_course INTEGER DEFAULT 0;")
                if "selected_stages" not in pref_cols:
                    await conn.execute("ALTER TABLE admin_preferences ADD COLUMN selected_stages TEXT DEFAULT '';")

            if "admin_actions" not in existing_tables:
                await conn.execute(
                    """
                    CREATE TABLE admin_actions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        admin_id INTEGER NOT NULL,
                        admin_name TEXT NOT NULL,
                        action_type TEXT NOT NULL,
                        details TEXT NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )

            if "bot_usage_log" not in existing_tables:
                await conn.execute(
                    """
                    CREATE TABLE bot_usage_log (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL,
                        user_name TEXT NOT NULL,
                        username TEXT DEFAULT '',
                        activity TEXT NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )

            if "main_index_items" not in existing_tables:
                await conn.execute(
                    """
                    CREATE TABLE main_index_items (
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
            else:
                item_cols = await get_table_columns(conn, "main_index_items")
                if "is_active" not in item_cols:
                    await conn.execute("ALTER TABLE main_index_items ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1;")
                if "section" not in item_cols:
                    await conn.execute("ALTER TABLE main_index_items ADD COLUMN section TEXT NOT NULL DEFAULT 'top';")
                if "item_type" not in item_cols:
                    await conn.execute("ALTER TABLE main_index_items ADD COLUMN item_type TEXT NOT NULL DEFAULT 'url';")
                if "sort_order" not in item_cols:
                    await conn.execute("ALTER TABLE main_index_items ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0;")
                if "text_style" not in item_cols:
                    await conn.execute("ALTER TABLE main_index_items ADD COLUMN text_style TEXT NOT NULL DEFAULT 'normal';")
                if "link_mode" not in item_cols:
                    await conn.execute("ALTER TABLE main_index_items ADD COLUMN link_mode TEXT NOT NULL DEFAULT 'hyperlink';")
                if "is_pinned" not in item_cols:
                    await conn.execute("ALTER TABLE main_index_items ADD COLUMN is_pinned INTEGER NOT NULL DEFAULT 0;")
                if "silent" not in item_cols:
                    await conn.execute("ALTER TABLE main_index_items ADD COLUMN silent INTEGER NOT NULL DEFAULT 0;")

            if "format_templates" not in existing_tables:
                await conn.execute(
                    """
                    CREATE TABLE format_templates (
                        target_type TEXT NOT NULL DEFAULT 'global',
                        target_id INTEGER NOT NULL DEFAULT 0,
                        separator TEXT NOT NULL DEFAULT '------',
                        button_text TEXT NOT NULL DEFAULT 'فتح ↗️',
                        link_style TEXT NOT NULL DEFAULT 'hyperlink',
                        symbol TEXT NOT NULL DEFAULT '-',
                        symbol_position TEXT NOT NULL DEFAULT 'item',
                        header_text TEXT NOT NULL DEFAULT 'Lec Index',
                        text_style TEXT NOT NULL DEFAULT 'normal',
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (target_type, target_id)
                    );
                    """
                )
            else:
                tmpl_cols = await get_table_columns(conn, "format_templates")
                required_tmpl_cols = {
                    "separator": "TEXT NOT NULL DEFAULT '------'",
                    "button_text": "TEXT NOT NULL DEFAULT 'فتح ↗️'",
                    "link_style": "TEXT NOT NULL DEFAULT 'hyperlink'",
                    "symbol": "TEXT NOT NULL DEFAULT '-'",
                    "symbol_position": "TEXT NOT NULL DEFAULT 'item'",
                    "header_text": "TEXT NOT NULL DEFAULT 'Lec Index'",
                    "text_style": "TEXT NOT NULL DEFAULT 'normal'",
                }
                for col_name, col_def in required_tmpl_cols.items():
                    if col_name not in tmpl_cols:
                        await conn.execute(f"ALTER TABLE format_templates ADD COLUMN {col_name} {col_def};")

            if "message_registry" not in existing_tables:
                await conn.execute(
                    """
                    CREATE TABLE message_registry (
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

            if "import_conflicts" not in existing_tables:
                await conn.execute(
                    """
                    CREATE TABLE import_conflicts (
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

            if "pinned_messages" not in existing_tables:
                await conn.execute(
                    """
                    CREATE TABLE pinned_messages (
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

            indexes_to_create = [
                ("idx_departments_name", "CREATE INDEX IF NOT EXISTS idx_departments_name ON departments(name COLLATE NOCASE);"),
                ("idx_subjects_lookup", "CREATE INDEX IF NOT EXISTS idx_subjects_lookup ON subjects(department_id, academic_year, course, name COLLATE NOCASE);"),
                ("idx_subjects_dept", "CREATE INDEX IF NOT EXISTS idx_subjects_dept ON subjects(department_id);"),
                ("idx_lectures_subject", "CREATE INDEX IF NOT EXISTS idx_lectures_subject ON lectures(subject_id);"),
                ("idx_lectures_kind_num", "CREATE INDEX IF NOT EXISTS idx_lectures_kind_num ON lectures(subject_id, content_kind, item_number);"),
                ("idx_admin_actions_time", "CREATE INDEX IF NOT EXISTS idx_admin_actions_time ON admin_actions(created_at DESC);"),
                ("idx_bot_usage_time", "CREATE INDEX IF NOT EXISTS idx_bot_usage_time ON bot_usage_log(created_at DESC);"),
                ("idx_main_index_sort", "CREATE INDEX IF NOT EXISTS idx_main_index_sort ON main_index_items(sort_order ASC, id ASC);"),
                ("idx_message_registry_lookup", "CREATE INDEX IF NOT EXISTS idx_message_registry_lookup ON message_registry(entity_type, entity_id);"),
                ("idx_import_conflicts_pending", "CREATE INDEX IF NOT EXISTS idx_import_conflicts_pending ON import_conflicts(admin_id, status);"),
                ("idx_pinned_messages_lookup", "CREATE INDEX IF NOT EXISTS idx_pinned_messages_lookup ON pinned_messages(target_type, target_id);"),
            ]

            for _, idx_sql in indexes_to_create:
                await conn.execute(idx_sql)

            await conn.execute(
                """
                INSERT INTO schema_migrations (migration_name)
                VALUES (?)
                ON CONFLICT(migration_name) DO NOTHING;
                """,
                (f"migration_v2_{datetime.now().strftime('%Y%m%d')}",),
            )

            await conn.commit()
            logger.info("All schema migrations and performance indexes applied successfully.")
            return True

    except Exception as e:
        logger.exception("Fatal error during schema migration: %s", e)
        return False


if __name__ == "__main__":
    import asyncio
    from config import config

    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    success = asyncio.run(migrate_schema(config.database_path))
    if success:
        print("Migration executed successfully.")
    else:
        print("Migration failed.")
