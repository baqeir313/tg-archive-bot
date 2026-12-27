import asyncio
import logging
import re
import sqlite3
from datetime import datetime
from pathlib import Path
import aiosqlite

try:
    from .connections import get_db
except ImportError:
    from database.connections import get_db

logger = logging.getLogger(__name__)

MAX_BACKUPS = 7
_CLEAN_ESF_FK_RE = re.compile(
    r"REFERENCES\s+[\"`\[]?exam_summaries[\"`\]]?\s*\(\s*id\s*\)",
    re.IGNORECASE,
)

__all__ = [
    "backup_database",
    "get_existing_tables",
    "get_table_columns",
    "migrate_schema",
]


def _rotate_backups(backup_dir: Path, stem: str, suffix: str, keep: int = MAX_BACKUPS) -> None:
    try:
        pattern = f"{stem}_backup_*{suffix}"
        backups = sorted(
            (p for p in backup_dir.glob(pattern) if p.is_file()),
            key=lambda p: (p.stat().st_mtime, p.name),
            reverse=True,
        )
        for old_backup in backups[keep:]:
            try:
                old_backup.unlink(missing_ok=True)
            except Exception as rm_err:
                logger.warning("Failed to prune old backup %s: %s", old_backup, rm_err)
    except Exception as e:
        logger.warning("Backup rotation warning: %s", e)


def backup_database(db_path: str, max_backups: int = MAX_BACKUPS) -> Path | None:
    if not db_path or str(db_path).strip() == ":memory:":
        return None
    source_path = Path(db_path)
    if not source_path.exists():
        return None

    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    try:
        backup_dir = source_path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        backup_file = backup_dir / f"{source_path.stem}_backup_{timestamp}{source_path.suffix}"

        src_conn = sqlite3.connect(str(source_path), timeout=10.0)
        dst_conn = sqlite3.connect(str(backup_file), timeout=10.0)
        src_conn.backup(dst_conn)
        dst_conn.commit()
        logger.info("Database backup created safely via SQLite backup API: %s", backup_file)
    except Exception as e:
        logger.error("Failed to backup database: %s", e)
        return None
    finally:
        if dst_conn is not None:
            try:
                dst_conn.close()
            except Exception:
                pass
        if src_conn is not None:
            try:
                src_conn.close()
            except Exception:
                pass

    _rotate_backups(backup_dir, source_path.stem, source_path.suffix, keep=max_backups)
    return backup_file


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


async def _has_covering_unique_autoindex(
    conn: aiosqlite.Connection, table_name: str, required_prefix: tuple[str, ...]
) -> bool:
    async with conn.execute(f"PRAGMA index_list({table_name});") as cur:
        idx_rows = await cur.fetchall()

    for idx_row in idx_rows:
        idx_name = idx_row[1] if isinstance(idx_row, tuple) else idx_row["name"]
        is_unique = int(idx_row[2] if isinstance(idx_row, tuple) else idx_row["unique"])
        origin = str(idx_row[3] if isinstance(idx_row, tuple) else idx_row["origin"])
        if not is_unique or origin not in ("u", "pk"):
            continue
        async with conn.execute(f"PRAGMA index_info('{idx_name}');") as icur:
            cols = [
                str(r[2] if isinstance(r, tuple) else r["name"]).lower()
                for r in await icur.fetchall()
            ]
        if tuple(cols[: len(required_prefix)]) == tuple(c.lower() for c in required_prefix):
            return True
    return False


async def _has_integer_primary_key(
    conn: aiosqlite.Connection, table_name: str, col_name: str
) -> bool:
    async with conn.execute(f"PRAGMA table_info({table_name});") as cur:
        rows = await cur.fetchall()
    for row in rows:
        name = str(row[1] if isinstance(row, tuple) else row["name"]).lower()
        col_type = str(row[2] if isinstance(row, tuple) else row["type"]).upper()
        pk = int(row[5] if isinstance(row, tuple) else row["pk"])
        if name == col_name.lower() and pk == 1 and "INT" in col_type:
            return True
    return False


async def _rebuild_exam_summary_files_if_broken(conn: aiosqlite.Connection) -> None:
    async with conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='exam_summary_files';"
    ) as cur:
        row = await cur.fetchone()
    if not row:
        return
    table_sql = str(row[0] if isinstance(row, tuple) else row["sql"] or "")
    has_clean_fk = bool(_CLEAN_ESF_FK_RE.search(table_sql))
    if (
        "exam_summaries_old" not in table_sql.lower()
        and "exam_summaries_new" not in table_sql.lower()
        and has_clean_fk
    ):
        esf_cols = await get_table_columns(conn, "exam_summary_files")
        if "file_name" not in esf_cols:
            await conn.execute(
                "ALTER TABLE exam_summary_files ADD COLUMN file_name TEXT NOT NULL DEFAULT '';"
            )
        return

    existing_cols = await get_table_columns(conn, "exam_summary_files")
    target_cols = [
        "id",
        "summary_id",
        "position",
        "file_id",
        "content_type",
        "file_name",
        "channel_id",
        "message_id",
        "post_url",
        "main_channel_id",
        "main_message_id",
        "main_post_url",
        "media_group_id",
        "created_at",
    ]
    common_cols = [c for c in target_cols if c in existing_cols]
    cols_sql = ", ".join(f'"{c}"' for c in common_cols)

    await conn.commit()
    await conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        await conn.execute("BEGIN IMMEDIATE;")
        async with conn.execute("SELECT COUNT(*) FROM exam_summary_files;") as cur:
            before_count = int((await cur.fetchone())[0])

        await conn.execute("DROP TABLE IF EXISTS exam_summary_files_new;")
        await conn.execute(
            """
            CREATE TABLE exam_summary_files_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                summary_id INTEGER NOT NULL,
                position INTEGER NOT NULL DEFAULT 1,
                file_id TEXT NOT NULL DEFAULT '',
                content_type TEXT NOT NULL DEFAULT 'document',
                file_name TEXT NOT NULL DEFAULT '',
                channel_id TEXT NOT NULL DEFAULT '',
                message_id INTEGER NOT NULL DEFAULT 0,
                post_url TEXT NOT NULL DEFAULT '',
                main_channel_id TEXT NOT NULL DEFAULT '',
                main_message_id INTEGER NOT NULL DEFAULT 0,
                main_post_url TEXT NOT NULL DEFAULT '',
                media_group_id TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (summary_id) REFERENCES exam_summaries(id) ON DELETE CASCADE,
                UNIQUE (summary_id, position)
            );
            """
        )
        if common_cols:
            await conn.execute(
                f"INSERT INTO exam_summary_files_new ({cols_sql}) SELECT {cols_sql} FROM exam_summary_files;"
            )
        async with conn.execute("SELECT COUNT(*) FROM exam_summary_files_new;") as cur:
            after_count = int((await cur.fetchone())[0])
        if after_count != before_count:
            raise RuntimeError(
                f"exam_summary_files row count mismatch during rebuild ({after_count} != {before_count})"
            )

        await conn.execute("DROP TABLE exam_summary_files;")
        await conn.execute("ALTER TABLE exam_summary_files_new RENAME TO exam_summary_files;")
        await conn.commit()
    except Exception:
        await conn.rollback()
        raise
    finally:
        await conn.execute("PRAGMA foreign_keys = ON;")

    async with conn.execute("PRAGMA foreign_key_check(exam_summary_files);") as cur:
        fk_errors = await cur.fetchall()
    if fk_errors:
        raise RuntimeError(f"Foreign key violations in exam_summary_files after rebuild: {fk_errors}")
    logger.info(
        "Rebuilt exam_summary_files FK to reference exam_summaries(id) cleanly (%d rows preserved).",
        before_count,
    )


async def migrate_schema(db_path: str) -> bool:
    backup_file = await asyncio.to_thread(backup_database, db_path)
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
                        last_college_scope TEXT NOT NULL DEFAULT '',
                        last_summary_dept_id INTEGER NOT NULL DEFAULT 0,
                        last_summary_year INTEGER NOT NULL DEFAULT 0,
                        last_summary_course INTEGER NOT NULL DEFAULT 0,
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
                if "last_college_scope" not in pref_cols:
                    await conn.execute("ALTER TABLE admin_preferences ADD COLUMN last_college_scope TEXT NOT NULL DEFAULT '';")
                if "last_summary_dept_id" not in pref_cols:
                    await conn.execute("ALTER TABLE admin_preferences ADD COLUMN last_summary_dept_id INTEGER NOT NULL DEFAULT 0;")
                if "last_summary_year" not in pref_cols:
                    await conn.execute("ALTER TABLE admin_preferences ADD COLUMN last_summary_year INTEGER NOT NULL DEFAULT 0;")
                if "last_summary_course" not in pref_cols:
                    await conn.execute("ALTER TABLE admin_preferences ADD COLUMN last_summary_course INTEGER NOT NULL DEFAULT 0;")

            if "admin_actions" not in existing_tables:
                await conn.execute(
                    """
                    CREATE TABLE admin_actions (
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
            else:
                aa_cols = await get_table_columns(conn, "admin_actions")
                if "target" not in aa_cols:
                    await conn.execute("ALTER TABLE admin_actions ADD COLUMN target TEXT DEFAULT '';")
                if "target_type" not in aa_cols:
                    await conn.execute("ALTER TABLE admin_actions ADD COLUMN target_type TEXT DEFAULT '';")
                if "target_id" not in aa_cols:
                    await conn.execute("ALTER TABLE admin_actions ADD COLUMN target_id INTEGER DEFAULT 0;")

            if "bot_usage_log" not in existing_tables:
                await conn.execute(
                    """
                    CREATE TABLE bot_usage_log (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL,
                        user_name TEXT NOT NULL DEFAULT '',
                        username TEXT DEFAULT '',
                        activity TEXT NOT NULL DEFAULT '',
                        details TEXT DEFAULT '',
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
            else:
                usage_cols = await get_table_columns(conn, "bot_usage_log")
                if "user_name" not in usage_cols:
                    await conn.execute("ALTER TABLE bot_usage_log ADD COLUMN user_name TEXT NOT NULL DEFAULT '';")
                if "activity" not in usage_cols:
                    await conn.execute("ALTER TABLE bot_usage_log ADD COLUMN activity TEXT NOT NULL DEFAULT '';")
                if "details" not in usage_cols:
                    await conn.execute("ALTER TABLE bot_usage_log ADD COLUMN details TEXT DEFAULT '';")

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

            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS exam_hub_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL DEFAULT ''
                );
                """
            )

            await conn.execute(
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

            if "exam_summary_files" in existing_tables:
                await _rebuild_exam_summary_files_if_broken(conn)

            existing_tables = await get_existing_tables(conn)

            redundant_autoindex_checks = [
                ("lectures", "idx_lecture_variant", ("subject_id", "content_kind", "item_number", "variant_key")),
                ("lectures", "idx_lectures_kind_num", ("subject_id", "content_kind", "item_number")),
                ("lectures", "idx_lectures_subject", ("subject_id",)),
                ("subjects", "idx_subjects_lookup", ("department_id", "academic_year", "course", "name")),
                ("subjects", "idx_subjects_dept", ("department_id",)),
                ("message_registry", "idx_message_registry_lookup", ("entity_type", "entity_id")),
                ("pinned_messages", "idx_pinned_messages_lookup", ("target_type", "target_id")),
                ("exam_summary_files", "idx_exam_summary_files_summary", ("summary_id", "position")),
            ]
            for tbl, idx_name, prefix_cols in redundant_autoindex_checks:
                if tbl in existing_tables and await _has_covering_unique_autoindex(conn, tbl, prefix_cols):
                    await conn.execute(f"DROP INDEX IF EXISTS {idx_name};")

            redundant_pk_checks = [
                ("admin_actions", "idx_admin_actions_id", "id"),
                ("bot_usage_log", "idx_bot_usage_id", "id"),
            ]
            for tbl, idx_name, pk_col in redundant_pk_checks:
                if tbl in existing_tables and await _has_integer_primary_key(conn, tbl, pk_col):
                    await conn.execute(f"DROP INDEX IF EXISTS {idx_name};")

            indexes_to_create = [
                ("departments", "CREATE INDEX IF NOT EXISTS idx_departments_name ON departments(name COLLATE NOCASE);"),
                ("admin_actions", "CREATE INDEX IF NOT EXISTS idx_admin_actions_time ON admin_actions(created_at DESC);"),
                ("bot_usage_log", "CREATE INDEX IF NOT EXISTS idx_bot_usage_time ON bot_usage_log(created_at DESC);"),
                ("main_index_items", "CREATE INDEX IF NOT EXISTS idx_main_index_sort ON main_index_items(sort_order ASC, id ASC);"),
                ("import_conflicts", "CREATE INDEX IF NOT EXISTS idx_import_conflicts_pending ON import_conflicts(admin_id, status);"),
                ("student_profiles", "CREATE INDEX IF NOT EXISTS idx_student_profiles_lookup ON student_profiles(dept_id, stage, course);"),
                ("exam_summaries", "CREATE INDEX IF NOT EXISTS idx_exam_summaries_subject ON exam_summaries(subject_id);"),
            ]

            for tbl_name, idx_sql in indexes_to_create:
                if tbl_name in existing_tables:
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

        # Run idempotent exam_hub schema upgrades (exam_bundles CHECK, exam_summaries rebuild,
        # exam_summary_files FK guard, message ID & college_scope backfills, cross-college cleanup).
        try:
            from .exam_hub import init_exam_hub_schema
        except ImportError:
            from database.exam_hub import init_exam_hub_schema
        await init_exam_hub_schema(db_path, force=True)

        logger.info("All schema migrations and performance indexes applied successfully.")
        return True

    except Exception as e:
        logger.exception("Fatal error during schema migration: %s", e)
        return False


if __name__ == "__main__":
    from config import config

    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    success = asyncio.run(migrate_schema(config.database_path))
    if success:
        print("Migration executed successfully.")
    else:
        print("Migration failed.")
