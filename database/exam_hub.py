import asyncio
import difflib
import logging
import re
import unicodedata
from typing import Any, Iterable

from .connections import get_db, schema_cache_key

logger = logging.getLogger(__name__)

EXAM_TYPES = {"mid", "final", "quiz", "review"}
EXAM_TYPE_ORDER = ("mid", "final", "quiz", "review")
SOURCE_TYPES = {"upload", "import", "manual"}
SCOPE_MODES = {"department", "all", "excellence", "ai"}
BRANCH_TYPES = {"theory", "lab"}
ARABIC_MARKS_RE = re.compile(r"[\u064b-\u065f\u0670\u0640]")
_UNIQUE_BUNDLE_SUBJ_BR_RE = re.compile(
    r"UNIQUE\s*\(\s*bundle_id\s*,\s*subject_id\s*,\s*branch\s*\)",
    re.IGNORECASE,
)
_CLEAN_ESF_FK_RE = re.compile(
    r"REFERENCES\s+[\"`\[]?exam_summaries[\"`\]]?\s*\(\s*id\s*\)",
    re.IGNORECASE,
)
_UNSET: Any = object()
UNSET: Any = _UNSET

_SHORT_EXAM_TITLES = {
    "mid": "المد",
    "final": "الفاينل",
    "quiz": "كويز",
    "review": "مراجعة",
}
_COLLEGE_TITLES = {
    "excellence": "كلية التميز",
    "ai": "كلية الذكاء الاصطناعي",
}
_YEAR_TITLES = {
    1: "المرحلة الأولى",
    2: "المرحلة الثانية",
    3: "المرحلة الثالثة",
    4: "المرحلة الرابعة",
}
_COURSE_TITLES = {
    1: "الكورس الأول",
    2: "الكورس الثاني",
}

_schema_lock = asyncio.Lock()
_ready: set[Any] = set()


def _norm(value: str) -> str:
    t = unicodedata.normalize("NFKC", str(value or ""))
    t = ARABIC_MARKS_RE.sub("", t).translate(str.maketrans("أإآٱىة", "اااايه")).casefold()
    return " ".join(re.sub(r"[^0-9a-z\u0600-\u06ff]+", " ", t).split())


def is_ai_dept_name(name: str) -> bool:
    """أقسام كلية الذكاء الاصطناعي الثلاثة: البيانات الضخمة، التطبيقات الطبية الحيوية، التطبيقات الهندسية."""
    n = " ".join(str(name or "").split())
    return any(
        m in n
        for m in (
            "البيانات الضخمة",
            "الطبية الحيوية",
            "التطبيقات الهندسية",
            "الذكاء الاصطناعي",
        )
    )


def get_college_for_department(dept_name: str) -> str:
    return "ai" if is_ai_dept_name(dept_name) else "excellence"


def _normalize_college_scope(scope: str | None) -> str:
    s = str(scope or "").strip().lower()
    if s == "ai" or "ذكاء" in s:
        return "ai"
    return "excellence"


async def _fetchone(conn: Any, sql: str, params: Iterable[Any] = ()) -> dict | None:
    async with conn.execute(sql, tuple(params)) as cur:
        row = await cur.fetchone()
        return dict(row) if row else None


async def _fetchall(conn: Any, sql: str, params: Iterable[Any] = ()) -> list[dict]:
    async with conn.execute(sql, tuple(params)) as cur:
        return [dict(r) for r in await cur.fetchall()]


async def _table_columns(conn: Any, table_name: str) -> list[str]:
    rows = await _fetchall(conn, f"PRAGMA table_info({table_name});")
    return [str(r["name"]) for r in rows]


async def _table_exists(conn: Any, table_name: str) -> bool:
    row = await _fetchone(
        conn,
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?;",
        (table_name,),
    )
    return row is not None


_EXAM_BUNDLES_COLUMNS = [
    "id",
    "department_id",
    "scope_mode",
    "academic_year",
    "course",
    "exam_type",
    "title",
    "schedule_file_id",
    "photo_message_id",
    "schedule_message_id",
    "channel_id",
    "post_url",
    "is_active",
    "created_by",
    "created_at",
    "updated_at",
]

_EXAM_SUMMARIES_COLUMNS = [
    "id",
    "bundle_id",
    "subject_id",
    "branch",
    "include_individual",
    "title",
    "post_url",
    "channel_id",
    "message_id",
    "main_message_id",
    "first_message_id",
    "caption_message_id",
    "lib_first_message_id",
    "lib_caption_message_id",
    "file_id",
    "content_type",
    "cover_file_id",
    "cover_message_id",
    "main_cover_message_id",
    "shared_group_id",
    "source_type",
    "publisher_name",
    "college_scope",
    "created_by",
    "created_at",
    "updated_at",
]

_EXAM_SUMMARY_FILES_COLUMNS = [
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

_EXAM_SUMMARIES_EXTRA_COLS = {
    "publisher_name": "TEXT DEFAULT NULL",
    "college_scope": "TEXT NOT NULL DEFAULT ''",
    "first_message_id": "INTEGER NOT NULL DEFAULT 0",
    "caption_message_id": "INTEGER NOT NULL DEFAULT 0",
    "lib_first_message_id": "INTEGER NOT NULL DEFAULT 0",
    "lib_caption_message_id": "INTEGER NOT NULL DEFAULT 0",
}


async def _ensure_exam_summary_files_clean(conn: Any) -> None:
    """Ensure exam_summary_files exists, has file_name, and cleanly references exam_summaries(id)."""
    esf_tbl = await _fetchone(
        conn,
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='exam_summary_files';",
    )
    if not esf_tbl:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS exam_summary_files (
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
        await conn.commit()
        return

    esf_sql = str(esf_tbl.get("sql") or "")
    has_clean_fk = bool(_CLEAN_ESF_FK_RE.search(esf_sql))
    has_bad_ref = (
        "exam_summaries_old" in esf_sql.lower()
        or "exam_summaries_new" in esf_sql.lower()
        or not has_clean_fk
    )

    if has_bad_ref:
        existing_cols = set(await _table_columns(conn, "exam_summary_files"))
        common_cols = [c for c in _EXAM_SUMMARY_FILES_COLUMNS if c in existing_cols]
        cols_sql = ", ".join(f'"{c}"' for c in common_cols)

        await conn.commit()
        await conn.execute("PRAGMA foreign_keys = OFF;")
        try:
            await conn.execute("BEGIN IMMEDIATE;")
            before_row = await _fetchone(conn, "SELECT COUNT(*) AS cnt FROM exam_summary_files;")
            before_count = int((before_row or {}).get("cnt") or 0)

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
            after_row = await _fetchone(conn, "SELECT COUNT(*) AS cnt FROM exam_summary_files_new;")
            after_count = int((after_row or {}).get("cnt") or 0)
            if after_count != before_count:
                raise RuntimeError(
                    f"exam_summary_files row count mismatch during FK rebuild ({after_count} != {before_count})"
                )
            await conn.execute("DROP TABLE exam_summary_files;")
            await conn.execute("ALTER TABLE exam_summary_files_new RENAME TO exam_summary_files;")
            await conn.commit()
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.execute("PRAGMA foreign_keys = ON;")

        fk_errors = await _fetchall(conn, "PRAGMA foreign_key_check(exam_summary_files);")
        if fk_errors:
            raise RuntimeError(f"Foreign key violations in exam_summary_files after rebuild: {fk_errors}")
        logger.info("Rebuilt exam_summary_files FK cleanly (%d rows preserved).", before_count)
    else:
        esf_cols = set(await _table_columns(conn, "exam_summary_files"))
        if "file_name" not in esf_cols:
            await conn.execute(
                "ALTER TABLE exam_summary_files ADD COLUMN file_name TEXT NOT NULL DEFAULT '';"
            )
            await conn.commit()


async def _backfill_and_cleanup_summaries(conn: Any) -> None:
    """Idempotent backfills for message IDs, college_scope, and non-destructive cross-college cleanup."""
    await conn.execute(
        """
        UPDATE exam_summaries
        SET first_message_id = COALESCE(NULLIF(main_message_id, 0), message_id)
        WHERE first_message_id = 0 AND (main_message_id > 0 OR message_id > 0);
        """
    )
    await conn.execute(
        """
        UPDATE exam_summaries
        SET caption_message_id = COALESCE(NULLIF(main_message_id, 0), message_id)
        WHERE caption_message_id = 0 AND (main_message_id > 0 OR message_id > 0);
        """
    )
    await conn.execute(
        """
        UPDATE exam_summaries
        SET lib_first_message_id = message_id
        WHERE lib_first_message_id = 0 AND message_id > 0;
        """
    )
    await conn.execute(
        """
        UPDATE exam_summaries
        SET lib_caption_message_id = message_id
        WHERE lib_caption_message_id = 0 AND message_id > 0;
        """
    )

    has_subjects = await _table_exists(conn, "subjects")
    has_departments = await _table_exists(conn, "departments")

    if has_subjects and has_departments:
        rows = await _fetchall(
            conn,
            """
            SELECT es.id, es.bundle_id, es.college_scope,
                   b.scope_mode AS bundle_scope_mode,
                   b.academic_year AS bundle_year,
                   b.course AS bundle_course,
                   b.exam_type AS bundle_exam_type,
                   b.channel_id AS bundle_channel_id,
                   d.name AS dept_name
            FROM exam_summaries es
            LEFT JOIN exam_bundles b ON b.id = es.bundle_id
            LEFT JOIN subjects s ON s.id = es.subject_id
            LEFT JOIN departments d ON d.id = s.department_id;
            """,
        )
        for row in rows:
            es_id = int(row["id"])
            dept_name = str(row.get("dept_name") or "").strip()
            b_scope = str(row.get("bundle_scope_mode") or "").strip().lower()
            cur_scope = str(row.get("college_scope") or "").strip().lower()

            if dept_name:
                target_scope = get_college_for_department(dept_name)
            elif b_scope in ("ai", "excellence"):
                target_scope = b_scope
            else:
                target_scope = "excellence"

            # Non-destructive cross-college cleanup
            if dept_name and b_scope in ("ai", "excellence") and b_scope != target_scope:
                b_year = int(row.get("bundle_year") or 1)
                b_course = int(row.get("bundle_course") or 1)
                b_etype = str(row.get("bundle_exam_type") or "mid").lower()
                if b_etype not in EXAM_TYPES:
                    b_etype = "mid"
                match_bundle = await _fetchone(
                    conn,
                    """
                    SELECT id FROM exam_bundles
                    WHERE scope_mode = ? AND academic_year = ? AND course = ? AND exam_type = ? AND is_active = 1
                    LIMIT 1;
                    """,
                    (target_scope, b_year, b_course, b_etype),
                )
                if match_bundle:
                    new_bundle_id = int(match_bundle["id"])
                else:
                    col_lbl = _COLLEGE_TITLES.get(target_scope, "كلية التميز")
                    et_lbl = _SHORT_EXAM_TITLES.get(b_etype, "المد")
                    y_lbl = _YEAR_TITLES.get(b_year, f"المرحلة {b_year}")
                    c_lbl = _COURSE_TITLES.get(b_course, f"الكورس {b_course}")
                    title = f"ملخصات {et_lbl} — {col_lbl} | {y_lbl} - {c_lbl}"
                    cur = await conn.execute(
                        """
                        INSERT INTO exam_bundles (
                            department_id, scope_mode, academic_year, course, exam_type,
                            title, schedule_file_id, channel_id, is_active, created_by
                        ) VALUES (NULL, ?, ?, ?, ?, ?, '', ?, 1, 0);
                        """,
                        (
                            target_scope,
                            b_year,
                            b_course,
                            b_etype,
                            title,
                            str(row.get("bundle_channel_id") or ""),
                        ),
                    )
                    new_bundle_id = int(cur.lastrowid)
                await conn.execute(
                    """
                    UPDATE exam_summaries
                    SET bundle_id = ?, college_scope = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?;
                    """,
                    (new_bundle_id, target_scope, es_id),
                )
                logger.info(
                    "Moved cross-college summary id=%d from bundle=%s (%s) to bundle=%d (%s) non-destructively.",
                    es_id,
                    row.get("bundle_id"),
                    b_scope,
                    new_bundle_id,
                    target_scope,
                )
            elif not cur_scope:
                await conn.execute(
                    "UPDATE exam_summaries SET college_scope = ? WHERE id = ?;",
                    (target_scope, es_id),
                )
    else:
        await conn.execute(
            """
            UPDATE exam_summaries
            SET college_scope = COALESCE(
                (SELECT CASE WHEN LOWER(COALESCE(b.scope_mode, '')) = 'ai' THEN 'ai' ELSE 'excellence' END
                 FROM exam_bundles b WHERE b.id = exam_summaries.bundle_id),
                'excellence'
            )
            WHERE college_scope = '';
            """
        )

    await conn.commit()


async def init_exam_hub_schema(db_path: str, *, force: bool = False) -> None:
    cache_key = schema_cache_key(db_path)
    if not force and cache_key is not None and cache_key in _ready:
        return

    async with _schema_lock:
        cache_key = schema_cache_key(db_path)
        if not force and cache_key is not None and cache_key in _ready:
            return

        async with get_db(db_path) as conn:
            # 1) exam_bundles
            tbl = await _fetchone(
                conn,
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='exam_bundles';",
            )
            sql_txt = str((tbl or {}).get("sql") or "")
            if not tbl:
                await conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS exam_bundles (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        department_id INTEGER,
                        scope_mode TEXT NOT NULL DEFAULT 'excellence'
                            CHECK (scope_mode IN ('department', 'all', 'excellence', 'ai')),
                        academic_year INTEGER NOT NULL,
                        course INTEGER NOT NULL,
                        exam_type TEXT NOT NULL CHECK (exam_type IN ('mid', 'final', 'quiz', 'review')),
                        title TEXT NOT NULL,
                        schedule_file_id TEXT NOT NULL DEFAULT '',
                        photo_message_id INTEGER NOT NULL DEFAULT 0,
                        schedule_message_id INTEGER NOT NULL DEFAULT 0,
                        channel_id TEXT NOT NULL DEFAULT '',
                        post_url TEXT NOT NULL DEFAULT '',
                        is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                        created_by INTEGER NOT NULL DEFAULT 0,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
                await conn.commit()
            elif (
                "'excellence'" not in sql_txt
                or "photo_message_id" not in sql_txt
                or "'quiz'" not in sql_txt
                or "'review'" not in sql_txt
            ):
                existing_cols = set(await _table_columns(conn, "exam_bundles"))
                common_cols = [c for c in _EXAM_BUNDLES_COLUMNS if c in existing_cols]
                select_exprs: list[str] = []
                for col in common_cols:
                    if col == "scope_mode":
                        select_exprs.append(
                            "CASE WHEN LOWER(COALESCE(scope_mode, '')) IN ('department','all','excellence','ai') "
                            "THEN LOWER(scope_mode) ELSE 'excellence' END"
                        )
                    elif col == "exam_type":
                        select_exprs.append(
                            "CASE WHEN LOWER(COALESCE(exam_type, '')) IN ('mid','final','quiz','review') "
                            "THEN LOWER(exam_type) ELSE 'mid' END"
                        )
                    elif col == "is_active":
                        select_exprs.append("CASE WHEN COALESCE(is_active, 1) != 0 THEN 1 ELSE 0 END")
                    else:
                        select_exprs.append(f'"{col}"')
                insert_cols_sql = ", ".join(f'"{c}"' for c in common_cols)
                select_cols_sql = ", ".join(select_exprs)

                await conn.commit()
                await conn.execute("PRAGMA foreign_keys = OFF;")
                try:
                    await conn.execute("BEGIN IMMEDIATE;")
                    before_row = await _fetchone(conn, "SELECT COUNT(*) AS cnt FROM exam_bundles;")
                    before_count = int((before_row or {}).get("cnt") or 0)

                    await conn.execute("DROP TABLE IF EXISTS exam_bundles_new;")
                    await conn.execute(
                        """
                        CREATE TABLE exam_bundles_new (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            department_id INTEGER,
                            scope_mode TEXT NOT NULL DEFAULT 'excellence'
                                CHECK (scope_mode IN ('department', 'all', 'excellence', 'ai')),
                            academic_year INTEGER NOT NULL,
                            course INTEGER NOT NULL,
                            exam_type TEXT NOT NULL CHECK (exam_type IN ('mid', 'final', 'quiz', 'review')),
                            title TEXT NOT NULL,
                            schedule_file_id TEXT NOT NULL DEFAULT '',
                            photo_message_id INTEGER NOT NULL DEFAULT 0,
                            schedule_message_id INTEGER NOT NULL DEFAULT 0,
                            channel_id TEXT NOT NULL DEFAULT '',
                            post_url TEXT NOT NULL DEFAULT '',
                            is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                            created_by INTEGER NOT NULL DEFAULT 0,
                            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                        );
                        """
                    )
                    if common_cols:
                        await conn.execute(
                            f"INSERT INTO exam_bundles_new ({insert_cols_sql}) SELECT {select_cols_sql} FROM exam_bundles;"
                        )
                    after_row = await _fetchone(conn, "SELECT COUNT(*) AS cnt FROM exam_bundles_new;")
                    after_count = int((after_row or {}).get("cnt") or 0)
                    if after_count != before_count:
                        raise RuntimeError(
                            f"exam_bundles migration row count mismatch ({after_count} != {before_count})"
                        )
                    await conn.execute("DROP TABLE exam_bundles;")
                    await conn.execute("ALTER TABLE exam_bundles_new RENAME TO exam_bundles;")
                    await conn.commit()
                except Exception:
                    await conn.rollback()
                    raise
                finally:
                    await conn.execute("PRAGMA foreign_keys = ON;")

            # Deactivate older duplicate active bundles (if any exist) before creating unique active index
            dup_groups = await _fetchall(
                conn,
                """
                SELECT scope_mode, academic_year, course, exam_type, COUNT(*) AS cnt
                FROM exam_bundles
                WHERE is_active = 1
                GROUP BY scope_mode, academic_year, course, exam_type
                HAVING COUNT(*) > 1;
                """,
            )
            for grp in dup_groups:
                candidates = await _fetchall(
                    conn,
                    """
                    SELECT id FROM exam_bundles
                    WHERE scope_mode = ? AND academic_year = ? AND course = ? AND exam_type = ? AND is_active = 1
                    ORDER BY (TRIM(COALESCE(post_url, '')) != '') DESC, id DESC;
                    """,
                    (grp["scope_mode"], grp["academic_year"], grp["course"], grp["exam_type"]),
                )
                for older in candidates[1:]:
                    await conn.execute(
                        "UPDATE exam_bundles SET is_active = 0 WHERE id = ?;",
                        (int(older["id"]),),
                    )
            if dup_groups:
                await conn.commit()

            await conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_exam_bundles_active_scope
                ON exam_bundles(scope_mode, academic_year, course, exam_type)
                WHERE is_active = 1;
                """
            )
            await conn.commit()

            # 2) exam_summaries
            stbl = await _fetchone(
                conn,
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='exam_summaries';",
            )
            ssql = str((stbl or {}).get("sql") or "")
            if not stbl:
                await conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS exam_summaries (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        bundle_id INTEGER NOT NULL,
                        subject_id INTEGER NOT NULL,
                        branch TEXT NOT NULL DEFAULT 'theory' CHECK (branch IN ('theory', 'lab')),
                        include_individual INTEGER NOT NULL DEFAULT 0,
                        title TEXT NOT NULL DEFAULT '',
                        post_url TEXT NOT NULL DEFAULT '',
                        channel_id TEXT NOT NULL DEFAULT '',
                        message_id INTEGER NOT NULL DEFAULT 0,
                        main_message_id INTEGER NOT NULL DEFAULT 0,
                        first_message_id INTEGER NOT NULL DEFAULT 0,
                        caption_message_id INTEGER NOT NULL DEFAULT 0,
                        lib_first_message_id INTEGER NOT NULL DEFAULT 0,
                        lib_caption_message_id INTEGER NOT NULL DEFAULT 0,
                        file_id TEXT NOT NULL DEFAULT '',
                        content_type TEXT NOT NULL DEFAULT 'link',
                        cover_file_id TEXT NOT NULL DEFAULT '',
                        cover_message_id INTEGER NOT NULL DEFAULT 0,
                        main_cover_message_id INTEGER NOT NULL DEFAULT 0,
                        shared_group_id TEXT NOT NULL DEFAULT '',
                        source_type TEXT NOT NULL DEFAULT 'manual',
                        publisher_name TEXT DEFAULT NULL,
                        college_scope TEXT NOT NULL DEFAULT '',
                        created_by INTEGER NOT NULL DEFAULT 0,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
                await conn.commit()
            else:
                # First ensure additive columns exist via PRAGMA table_info + ALTER TABLE
                existing_cols = set(await _table_columns(conn, "exam_summaries"))
                for col_name, col_def in _EXAM_SUMMARIES_EXTRA_COLS.items():
                    if col_name not in existing_cols:
                        await conn.execute(
                            f"ALTER TABLE exam_summaries ADD COLUMN {col_name} {col_def};"
                        )
                        existing_cols.add(col_name)
                await conn.commit()

                needs_rebuild = (
                    "include_individual" not in ssql
                    or "branch" not in ssql
                    or bool(_UNIQUE_BUNDLE_SUBJ_BR_RE.search(ssql))
                )
                if needs_rebuild:
                    existing_cols = set(await _table_columns(conn, "exam_summaries"))
                    common_cols = [c for c in _EXAM_SUMMARIES_COLUMNS if c in existing_cols]
                    select_exprs = []
                    for col in common_cols:
                        if col == "branch":
                            select_exprs.append(
                                "CASE WHEN LOWER(COALESCE(branch, '')) = 'lab' THEN 'lab' ELSE 'theory' END"
                            )
                        elif col in (
                            "main_cover_message_id",
                            "first_message_id",
                            "caption_message_id",
                            "lib_first_message_id",
                            "lib_caption_message_id",
                        ):
                            select_exprs.append(f'COALESCE("{col}", 0)')
                        elif col == "college_scope":
                            select_exprs.append("COALESCE(college_scope, '')")
                        else:
                            select_exprs.append(f'"{col}"')
                    insert_cols_sql = ", ".join(f'"{c}"' for c in common_cols)
                    select_cols_sql = ", ".join(select_exprs)

                    await conn.commit()
                    await conn.execute("PRAGMA foreign_keys = OFF;")
                    try:
                        await conn.execute("BEGIN IMMEDIATE;")
                        before_row = await _fetchone(conn, "SELECT COUNT(*) AS cnt FROM exam_summaries;")
                        before_count = int((before_row or {}).get("cnt") or 0)

                        await conn.execute("DROP TABLE IF EXISTS exam_summaries_new;")
                        await conn.execute(
                            """
                            CREATE TABLE exam_summaries_new (
                                id INTEGER PRIMARY KEY AUTOINCREMENT,
                                bundle_id INTEGER NOT NULL,
                                subject_id INTEGER NOT NULL,
                                branch TEXT NOT NULL DEFAULT 'theory' CHECK (branch IN ('theory', 'lab')),
                                include_individual INTEGER NOT NULL DEFAULT 0,
                                title TEXT NOT NULL DEFAULT '',
                                post_url TEXT NOT NULL DEFAULT '',
                                channel_id TEXT NOT NULL DEFAULT '',
                                message_id INTEGER NOT NULL DEFAULT 0,
                                main_message_id INTEGER NOT NULL DEFAULT 0,
                                first_message_id INTEGER NOT NULL DEFAULT 0,
                                caption_message_id INTEGER NOT NULL DEFAULT 0,
                                lib_first_message_id INTEGER NOT NULL DEFAULT 0,
                                lib_caption_message_id INTEGER NOT NULL DEFAULT 0,
                                file_id TEXT NOT NULL DEFAULT '',
                                content_type TEXT NOT NULL DEFAULT 'link',
                                cover_file_id TEXT NOT NULL DEFAULT '',
                                cover_message_id INTEGER NOT NULL DEFAULT 0,
                                main_cover_message_id INTEGER NOT NULL DEFAULT 0,
                                shared_group_id TEXT NOT NULL DEFAULT '',
                                source_type TEXT NOT NULL DEFAULT 'manual',
                                publisher_name TEXT DEFAULT NULL,
                                college_scope TEXT NOT NULL DEFAULT '',
                                created_by INTEGER NOT NULL DEFAULT 0,
                                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                            );
                            """
                        )
                        if common_cols:
                            await conn.execute(
                                f"INSERT INTO exam_summaries_new ({insert_cols_sql}) SELECT {select_cols_sql} FROM exam_summaries;"
                            )
                        after_row = await _fetchone(conn, "SELECT COUNT(*) AS cnt FROM exam_summaries_new;")
                        after_count = int((after_row or {}).get("cnt") or 0)
                        if after_count != before_count:
                            raise RuntimeError(
                                f"exam_summaries migration row count mismatch ({after_count} != {before_count})"
                            )
                        await conn.execute("DROP TABLE exam_summaries;")
                        await conn.execute("ALTER TABLE exam_summaries_new RENAME TO exam_summaries;")
                        await conn.commit()
                    except Exception:
                        await conn.rollback()
                        raise
                    finally:
                        await conn.execute("PRAGMA foreign_keys = ON;")

            # 3) exam_summary_files + CRITICAL FK GUARD
            await _ensure_exam_summary_files_clean(conn)

            # 4) Settings & indexes
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS exam_hub_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL DEFAULT ''
                );
                """
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_exam_summaries_subject ON exam_summaries(subject_id);"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_exam_summaries_bundle_subj_br ON exam_summaries(bundle_id, subject_id, branch);"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_exam_summaries_college_scope ON exam_summaries(college_scope, bundle_id);"
            )
            await conn.commit()

            # 5) Idempotent backfills + non-destructive cross-college cleanup
            await _backfill_and_cleanup_summaries(conn)

            # 6) Verify foreign keys on exam_summary_files
            fk_issues = await _fetchall(conn, "PRAGMA foreign_key_check(exam_summary_files);")
            if fk_issues:
                raise RuntimeError(f"Foreign key check failed on exam_summary_files: {fk_issues}")

        final_key = schema_cache_key(db_path)
        if final_key is not None:
            _ready.add(final_key)


_BUNDLE_SELECT = """
    SELECT b.*,
           CASE b.scope_mode
                WHEN 'excellence' THEN 'كلية التميز'
                WHEN 'ai' THEN 'كلية الذكاء الاصطناعي'
                WHEN 'all' THEN 'جميع الأقسام'
                ELSE COALESCE(d.name, 'القسم') END AS department_name,
           (SELECT COUNT(*) FROM exam_summaries AS es WHERE es.bundle_id = b.id) AS summary_count
    FROM exam_bundles AS b
    LEFT JOIN departments AS d ON d.id = b.department_id
"""


async def get_departments(db_path: str) -> list[dict]:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        return await _fetchall(conn, "SELECT id, name FROM departments ORDER BY id ASC;")


async def get_college_departments(db_path: str, scope_mode: str) -> list[dict]:
    depts = await get_departments(db_path)
    if scope_mode == "excellence":
        return [d for d in depts if not is_ai_dept_name(d["name"])]
    if scope_mode == "ai":
        return [d for d in depts if is_ai_dept_name(d["name"])]
    return depts


async def get_available_years(db_path: str, department_id: int | None = None) -> list[int]:
    return [1, 2, 3, 4]


async def get_available_courses(db_path: str, department_id: int | None = None, academic_year: int = 1) -> list[int]:
    return [1, 2]


async def get_scope_subjects(
    db_path: str,
    department_id: int | None,
    academic_year: int,
    course: int,
    college_scope: str | None = None,
) -> list[dict]:
    await init_exam_hub_schema(db_path)
    scope_filter = str(college_scope or "").strip().lower()
    if scope_filter not in ("ai", "excellence"):
        scope_filter = ""

    async with get_db(db_path) as conn:
        if int(department_id or 0) > 0:
            rows = await _fetchall(
                conn,
                """SELECT s.id, s.department_id, s.academic_year, s.course, s.name, d.name AS department_name
                   FROM subjects s JOIN departments d ON d.id = s.department_id
                   WHERE s.department_id = ? AND s.academic_year = ? AND s.course = ?
                   ORDER BY s.name COLLATE NOCASE, s.id;""",
                (int(department_id), int(academic_year), int(course)),
            )
        else:
            rows = await _fetchall(
                conn,
                """SELECT s.id, s.department_id, s.academic_year, s.course, s.name, d.name AS department_name
                   FROM subjects s JOIN departments d ON d.id = s.department_id
                   WHERE s.academic_year = ? AND s.course = ?
                   ORDER BY d.id ASC, s.name COLLATE NOCASE, s.id;""",
                (int(academic_year), int(course)),
            )

    if scope_filter:
        rows = [
            r for r in rows if get_college_for_department(str(r.get("department_name") or "")) == scope_filter
        ]
    return rows


async def get_or_create_subject_for_dept(
    db_path: str, department_id: int, academic_year: int, course: int, subject_name: str
) -> dict | None:
    """بحث ذكي يربط المواد المشتركة حتى لو اختلفت كتابة الأرقام الرومانية أو اللغة أو الفراغات."""
    await init_exam_hub_schema(db_path)
    clean_name = " ".join(str(subject_name or "").split()).strip()
    if not clean_name:
        return None

    def _normalize_tokens(s: str) -> set[str]:
        t = s.lower()
        t = t.replace("|||", "3").replace("iii", "3").replace("٣", "3")
        t = t.replace("||", "2").replace("ii", "2").replace("٢", "2")
        t = t.replace("|", "1").replace("١", "1")
        mapping = {
            "baath": "baath", "البعث": "baath", "جرائم": "baath", "crimes": "baath",
            "computer": "comp", "حاسوب": "comp", "كمبيوتر": "comp", "كومبيوتر": "comp",
            "math": "math", "mathematics": "math", "mathematic": "math", "رياضيات": "math",
            "data": "data", "بيانات": "data",
            "structures": "struct", "structure": "struct", "هياكل": "struct",
            "entrepreneurship": "entre", "ريادة": "entre",
            "arabic": "arab", "عربي": "arab", "عربية": "arab",
            "logic": "logic", "منطق": "logic",
            "accounting": "account", "محاسبة": "account",
            "economics": "econ", "اقتصاد": "econ",
            "english": "eng", "انكليزي": "eng", "انجليزي": "eng",
        }
        words = re.findall(r"[0-9a-zA-Z\u0600-\u06ff]+", t)
        tokens = set()
        for w in words:
            tokens.add(mapping.get(w, w))
        return tokens

    target_tokens = _normalize_tokens(clean_name)

    best_match = None
    best_score = 0.0

    async with get_db(db_path) as conn:
        existing_list = await _fetchall(
            conn,
            """SELECT s.id, s.department_id, s.academic_year, s.course, s.name, d.name AS department_name
               FROM subjects s JOIN departments d ON d.id = s.department_id
               WHERE s.department_id = ? AND s.academic_year = ? AND s.course = ?
               ORDER BY s.name COLLATE NOCASE, s.id;""",
            (int(department_id), int(academic_year), int(course)),
        )

        lec_counts: dict[int, int] = {}
        if existing_list:
            sids = [int(s["id"]) for s in existing_list]
            placeholders = ",".join("?" for _ in sids)
            count_rows = await _fetchall(
                conn,
                f"SELECT subject_id, COUNT(*) AS cnt FROM lectures WHERE subject_id IN ({placeholders}) GROUP BY subject_id;",
                sids,
            )
            lec_counts = {int(r["subject_id"]): int(r["cnt"]) for r in count_rows}

        for s in existing_list:
            cur_tokens = _normalize_tokens(s["name"])

            if target_tokens and cur_tokens:
                intersection = target_tokens.intersection(cur_tokens)
                union = target_tokens.union(cur_tokens)
                jaccard = len(intersection) / len(union) if union else 0.0
            else:
                jaccard = 0.0

            text_sim = difflib.SequenceMatcher(None, _norm(clean_name), _norm(s["name"])).ratio()
            score = max(jaccard, text_sim)

            if lec_counts.get(int(s["id"]), 0) > 0:
                score += 0.25

            if score > best_score:
                best_score = score
                best_match = s

        if best_match and best_score >= 0.50:
            return best_match

        await conn.execute(
            "INSERT OR IGNORE INTO subjects (department_id, academic_year, course, name) VALUES (?, ?, ?, ?);",
            (int(department_id), int(academic_year), int(course), clean_name),
        )
        await conn.commit()
        return await _fetchone(
            conn,
            """SELECT s.id, s.department_id, s.academic_year, s.course, s.name, d.name AS department_name
               FROM subjects s JOIN departments d ON d.id = s.department_id
               WHERE s.department_id = ? AND s.academic_year = ? AND s.course = ? AND s.name = ? COLLATE NOCASE
               LIMIT 1;""",
            (int(department_id), int(academic_year), int(course), clean_name),
        )


async def get_subject(db_path: str, subject_id: int) -> dict | None:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        return await _fetchone(
            conn,
            """SELECT s.id, s.department_id, s.academic_year, s.course, s.name, d.name AS department_name
               FROM subjects s JOIN departments d ON d.id = s.department_id WHERE s.id = ?;""",
            (int(subject_id),),
        )


async def get_bundle(db_path: str, bundle_id: int) -> dict | None:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        return await _fetchone(conn, _BUNDLE_SELECT + " WHERE b.id = ?;", (int(bundle_id),))


async def get_active_bundle_by_college(
    db_path: str, scope_mode: str, academic_year: int, course: int, exam_type: str
) -> dict | None:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        return await _fetchone(
            conn,
            _BUNDLE_SELECT
            + " WHERE b.scope_mode = ? AND b.academic_year = ? AND b.course = ? AND b.exam_type = ? AND b.is_active = 1 LIMIT 1;",
            (str(scope_mode).lower(), int(academic_year), int(course), str(exam_type).lower()),
        )


async def get_or_create_bundle(
    db_path: str,
    college_scope: str,
    academic_year: int,
    course: int,
    exam_type: str,
    created_by: int = 0,
    channel_id: str = "",
) -> dict:
    """Atomically get or create the active exam bundle strictly scoped to (college_scope, year, course, exam_type)."""
    await init_exam_hub_schema(db_path)
    scope = _normalize_college_scope(college_scope)
    etype = str(exam_type or "mid").strip().lower()
    if etype not in EXAM_TYPES:
        raise ValueError(f"Unsupported exam_type: {exam_type!r}")
    year_num = int(academic_year)
    course_num = int(course)
    col_lbl = _COLLEGE_TITLES.get(scope, "كلية التميز")
    et_lbl = _SHORT_EXAM_TITLES.get(etype, "المد")
    y_lbl = _YEAR_TITLES.get(year_num, f"المرحلة {year_num}")
    c_lbl = _COURSE_TITLES.get(course_num, f"الكورس {course_num}")
    title = f"ملخصات {et_lbl} — {col_lbl} | {y_lbl} - {c_lbl}"

    target_ch = str(channel_id or "").strip()
    if not target_ch:
        try:
            from config import config as _cfg
            target_ch = str(getattr(_cfg, "main_channel_id", "") or "")
        except Exception:
            target_ch = ""

    async with get_db(db_path) as conn:
        await conn.execute("BEGIN IMMEDIATE;")
        try:
            existing = await _fetchone(
                conn,
                _BUNDLE_SELECT
                + " WHERE b.scope_mode = ? AND b.academic_year = ? AND b.course = ? AND b.exam_type = ? AND b.is_active = 1 LIMIT 1;",
                (scope, year_num, course_num, etype),
            )
            if existing:
                await conn.commit()
                return existing

            cur = await conn.execute(
                """
                INSERT INTO exam_bundles (
                    department_id, scope_mode, academic_year, course, exam_type,
                    title, schedule_file_id, channel_id, is_active, created_by
                ) VALUES (NULL, ?, ?, ?, ?, ?, '', ?, 1, ?);
                """,
                (scope, year_num, course_num, etype, title, target_ch, int(created_by or 0)),
            )
            bundle_id = int(cur.lastrowid)
            created = await _fetchone(conn, _BUNDLE_SELECT + " WHERE b.id = ?;", (bundle_id,))
            await conn.commit()
            return created or {"id": bundle_id, "scope_mode": scope, "academic_year": year_num, "course": course_num, "exam_type": etype, "title": title}
        except Exception:
            await conn.rollback()
            raise


async def list_bundles(db_path: str, active_only: bool = True) -> list[dict]:
    await init_exam_hub_schema(db_path)
    where = "WHERE b.is_active = 1" if active_only else ""
    async with get_db(db_path) as conn:
        return await _fetchall(conn, _BUNDLE_SELECT + f" {where} ORDER BY b.id DESC;")


async def update_bundle_schedule(db_path: str, bundle_id: int, schedule_file_id: str) -> bool:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        cur = await conn.execute(
            "UPDATE exam_bundles SET schedule_file_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?;",
            (schedule_file_id.strip(), int(bundle_id)),
        )
        await conn.commit()
        return cur.rowcount > 0


async def delete_bundle_permanently(db_path: str, bundle_id: int) -> bool:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        await conn.execute("DELETE FROM exam_summaries WHERE bundle_id = ?;", (int(bundle_id),))
        cur = await conn.execute("DELETE FROM exam_bundles WHERE id = ?;", (int(bundle_id),))
        await conn.commit()
        return cur.rowcount > 0


async def get_bundle_summaries(db_path: str, bundle_id: int) -> list[dict]:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        return await _fetchall(
            conn,
            """SELECT es.*, s.name AS subject_name, s.department_id, s.academic_year, s.course, d.name AS department_name
               FROM exam_summaries es JOIN subjects s ON s.id = es.subject_id JOIN departments d ON d.id = s.department_id
               WHERE es.bundle_id = ? ORDER BY d.id ASC, s.name COLLATE NOCASE, es.branch DESC, es.id ASC;""",
            (int(bundle_id),),
        )


async def get_exam_summary_by_id(db_path: str, summary_id: int) -> dict | None:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        return await _fetchone(
            conn,
            """SELECT es.*, s.name AS subject_name, s.department_id, s.academic_year, s.course, d.name AS department_name,
                      b.scope_mode AS bundle_scope_mode, b.exam_type AS exam_type,
                      b.academic_year AS bundle_academic_year, b.course AS bundle_course,
                      (SELECT COUNT(*) FROM exam_summary_files f WHERE f.summary_id = es.id) AS file_count
               FROM exam_summaries es
               JOIN subjects s ON s.id = es.subject_id
               JOIN departments d ON d.id = s.department_id
               LEFT JOIN exam_bundles b ON b.id = es.bundle_id
               WHERE es.id = ?;""",
            (int(summary_id),),
        )


async def delete_exam_summary_by_id(db_path: str, summary_id: int) -> bool:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        await conn.execute("DELETE FROM exam_summary_files WHERE summary_id = ?;", (int(summary_id),))
        cur = await conn.execute("DELETE FROM exam_summaries WHERE id = ?;", (int(summary_id),))
        await conn.commit()
        return cur.rowcount > 0


async def find_existing_summaries(
    db_path: str,
    college_scope: str,
    subject_id: int,
    exam_type: str,
    academic_year: int,
    course: int,
    branch: str | None = None,
) -> list[dict]:
    """Find existing summaries for friendly duplicate check in Step 2."""
    await init_exam_hub_schema(db_path)
    scope = _normalize_college_scope(college_scope)
    etype = str(exam_type or "mid").strip().lower()
    params: list[Any] = [scope, int(academic_year), int(course), etype, int(subject_id)]
    branch_sql = ""
    if branch is not None and str(branch).strip():
        br = "lab" if str(branch).strip().lower() == "lab" else "theory"
        branch_sql = " AND es.branch = ?"
        params.append(br)

    async with get_db(db_path) as conn:
        return await _fetchall(
            conn,
            f"""
            SELECT es.*, s.name AS subject_name, s.department_id, s.academic_year, s.course,
                   d.name AS department_name, b.exam_type, b.scope_mode,
                   (SELECT COUNT(*) FROM exam_summary_files f WHERE f.summary_id = es.id) AS file_count
            FROM exam_summaries es
            JOIN exam_bundles b ON b.id = es.bundle_id
            JOIN subjects s ON s.id = es.subject_id
            JOIN departments d ON d.id = s.department_id
            WHERE b.scope_mode = ?
              AND b.academic_year = ?
              AND b.course = ?
              AND b.exam_type = ?
              AND b.is_active = 1
              AND es.subject_id = ?
              {branch_sql}
            ORDER BY es.id ASC;
            """,
            params,
        )


async def insert_exam_summary(
    db_path: str,
    bundle_id: int,
    subject_id: int,
    branch: str = "theory",
    title: str = "",
    post_url: str = "",
    channel_id: str | int = "",
    message_id: int = 0,
    main_message_id: int = 0,
    first_message_id: int = 0,
    caption_message_id: int = 0,
    lib_first_message_id: int = 0,
    lib_caption_message_id: int = 0,
    file_id: str = "",
    content_type: str = "document",
    cover_file_id: str = "",
    cover_message_id: int = 0,
    main_cover_message_id: int = 0,
    shared_group_id: str = "",
    include_individual: int = 0,
    source_type: str = "upload",
    created_by: int = 0,
    publisher_name: str | None = None,
    college_scope: str = "",
) -> int:
    """Always inserts a new exam_summaries row (used for new & additional summaries)."""
    await init_exam_hub_schema(db_path)
    br = "lab" if str(branch).lower() == "lab" else "theory"
    msg_id = int(message_id or 0)
    main_mid = int(main_message_id or 0)
    first_mid = int(first_message_id or 0) or main_mid or msg_id
    cap_mid = int(caption_message_id or 0) or main_mid or msg_id
    lib_first = int(lib_first_message_id or 0) or msg_id
    lib_cap = int(lib_caption_message_id or 0) or msg_id
    clean_pub = str(publisher_name).strip() if publisher_name is not None and str(publisher_name).strip() else None

    async with get_db(db_path) as conn:
        resolved_scope = str(college_scope or "").strip().lower()
        if resolved_scope not in ("ai", "excellence"):
            srow = await _fetchone(
                conn,
                "SELECT d.name AS dept_name FROM subjects s JOIN departments d ON d.id = s.department_id WHERE s.id = ?;",
                (int(subject_id),),
            )
            if srow and srow.get("dept_name"):
                resolved_scope = get_college_for_department(str(srow["dept_name"]))
            else:
                brow = await _fetchone(conn, "SELECT scope_mode FROM exam_bundles WHERE id = ?;", (int(bundle_id),))
                resolved_scope = _normalize_college_scope((brow or {}).get("scope_mode"))

        cur = await conn.execute(
            """
            INSERT INTO exam_summaries (
                bundle_id, subject_id, branch, include_individual, title, post_url, channel_id,
                message_id, main_message_id, first_message_id, caption_message_id,
                lib_first_message_id, lib_caption_message_id,
                file_id, content_type, cover_file_id, cover_message_id, main_cover_message_id,
                shared_group_id, source_type, publisher_name, college_scope, created_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                int(bundle_id),
                int(subject_id),
                br,
                int(include_individual or 0),
                " ".join(str(title or "").split()).strip(),
                str(post_url or "").strip(),
                str(channel_id or ""),
                msg_id,
                main_mid,
                first_mid,
                cap_mid,
                lib_first,
                lib_cap,
                str(file_id or "").strip(),
                str(content_type or "document").strip().lower(),
                str(cover_file_id or "").strip(),
                int(cover_message_id or 0),
                int(main_cover_message_id or 0),
                str(shared_group_id or "").strip(),
                str(source_type or "upload"),
                clean_pub,
                resolved_scope,
                int(created_by or 0),
            ),
        )
        await conn.commit()
        return int(cur.lastrowid)


_UPDATABLE_SUMMARY_FIELDS = frozenset(
    {
        "bundle_id",
        "subject_id",
        "branch",
        "include_individual",
        "title",
        "post_url",
        "channel_id",
        "message_id",
        "main_message_id",
        "first_message_id",
        "caption_message_id",
        "lib_first_message_id",
        "lib_caption_message_id",
        "file_id",
        "content_type",
        "cover_file_id",
        "cover_message_id",
        "main_cover_message_id",
        "shared_group_id",
        "source_type",
        "college_scope",
    }
)


async def update_exam_summary(
    db_path: str,
    summary_id: int,
    *,
    publisher_name: Any = _UNSET,
    **fields: Any,
) -> bool:
    """Update only explicitly provided fields; NEVER overwrites publisher_name unless explicitly passed."""
    await init_exam_hub_schema(db_path)
    set_clauses: list[str] = []
    params: list[Any] = []

    for key, val in fields.items():
        if key not in _UPDATABLE_SUMMARY_FIELDS:
            continue
        if key == "branch":
            val = "lab" if str(val).lower() == "lab" else "theory"
        elif key == "title":
            val = " ".join(str(val or "").split()).strip()
        elif key in ("post_url", "file_id", "cover_file_id", "shared_group_id", "source_type"):
            val = str(val or "").strip()
        elif key == "content_type":
            val = str(val or "document").strip().lower()
        elif key == "channel_id":
            val = str(val or "")
        elif key == "college_scope":
            val = _normalize_college_scope(val)
        elif key in (
            "bundle_id",
            "subject_id",
            "include_individual",
            "message_id",
            "main_message_id",
            "first_message_id",
            "caption_message_id",
            "lib_first_message_id",
            "lib_caption_message_id",
            "cover_message_id",
            "main_cover_message_id",
        ):
            val = int(val or 0)
        set_clauses.append(f"{key} = ?")
        params.append(val)

    if publisher_name is not _UNSET:
        clean_pub = (
            str(publisher_name).strip()
            if publisher_name is not None and str(publisher_name).strip()
            else None
        )
        set_clauses.append("publisher_name = ?")
        params.append(clean_pub)

    if not set_clauses:
        return False

    set_clauses.append("updated_at = CURRENT_TIMESTAMP")
    params.append(int(summary_id))

    async with get_db(db_path) as conn:
        cur = await conn.execute(
            f"UPDATE exam_summaries SET {', '.join(set_clauses)} WHERE id = ?;",
            tuple(params),
        )
        await conn.commit()
        return cur.rowcount > 0


async def upsert_exam_summary_v2(
    db_path: str,
    bundle_id: int,
    subject_id: int,
    branch: str,
    title: str,
    post_url: str = "",
    channel_id: str | int = "",
    message_id: int = 0,
    main_message_id: int = 0,
    file_id: str = "",
    content_type: str = "document",
    cover_file_id: str = "",
    cover_message_id: int = 0,
    main_cover_message_id: int = 0,
    shared_group_id: str = "",
    include_individual: int | None = None,
    source_type: str = "upload",
    created_by: int = 0,
    publisher_name: Any = _UNSET,
    college_scope: str = "",
    first_message_id: int = 0,
    caption_message_id: int = 0,
    lib_first_message_id: int = 0,
    lib_caption_message_id: int = 0,
) -> tuple[int, bool]:
    main_cover_message_id = 0 if main_cover_message_id is None else main_cover_message_id
    await init_exam_hub_schema(db_path)
    br = "lab" if str(branch).lower() == "lab" else "theory"
    clean_title = " ".join(str(title or "").split()).strip()
    clean_url = str(post_url or "").strip()
    clean_ch = str(channel_id or "")
    msg_id = int(message_id or 0)
    main_mid = int(main_message_id or 0)
    first_mid = int(first_message_id or 0) or main_mid or msg_id
    cap_mid = int(caption_message_id or 0) or main_mid or msg_id
    lib_first = int(lib_first_message_id or 0) or msg_id
    lib_cap = int(lib_caption_message_id or 0) or msg_id
    clean_fid = str(file_id or "").strip()
    clean_ctype = str(content_type or "document").strip().lower()
    clean_cfid = str(cover_file_id or "").strip()
    cov_mid = int(cover_message_id or 0)
    mcov_mid = int(main_cover_message_id or 0)
    clean_sgid = str(shared_group_id or "").strip()

    async with get_db(db_path) as conn:
        await conn.execute("BEGIN IMMEDIATE;")
        try:
            existing = await _fetchone(
                conn,
                "SELECT * FROM exam_summaries WHERE bundle_id = ? AND subject_id = ? AND branch = ? ORDER BY id ASC LIMIT 1;",
                (int(bundle_id), int(subject_id), br),
            )
            resolved_scope = str(college_scope or "").strip().lower()
            if resolved_scope not in ("ai", "excellence"):
                srow = await _fetchone(
                    conn,
                    "SELECT d.name AS dept_name FROM subjects s JOIN departments d ON d.id = s.department_id WHERE s.id = ?;",
                    (int(subject_id),),
                )
                if srow and srow.get("dept_name"):
                    resolved_scope = get_college_for_department(str(srow["dept_name"]))
                else:
                    brow = await _fetchone(conn, "SELECT scope_mode FROM exam_bundles WHERE id = ?;", (int(bundle_id),))
                    resolved_scope = _normalize_college_scope((brow or {}).get("scope_mode"))

            if existing:
                inc_val = (
                    int(include_individual)
                    if include_individual is not None
                    else int(existing.get("include_individual") or 0)
                )
                if publisher_name is _UNSET:
                    eff_pub = existing.get("publisher_name")
                else:
                    eff_pub = (
                        str(publisher_name).strip()
                        if publisher_name is not None and str(publisher_name).strip()
                        else None
                    )
                await conn.execute(
                    """
                    UPDATE exam_summaries SET
                        include_individual = ?,
                        title = CASE WHEN ? != '' THEN ? ELSE title END,
                        post_url = CASE WHEN ? != '' THEN ? ELSE post_url END,
                        channel_id = CASE WHEN ? != '' THEN ? ELSE channel_id END,
                        message_id = CASE WHEN ? > 0 THEN ? ELSE message_id END,
                        main_message_id = CASE WHEN ? > 0 THEN ? ELSE main_message_id END,
                        first_message_id = CASE WHEN ? > 0 THEN ? ELSE first_message_id END,
                        caption_message_id = CASE WHEN ? > 0 THEN ? ELSE caption_message_id END,
                        lib_first_message_id = CASE WHEN ? > 0 THEN ? ELSE lib_first_message_id END,
                        lib_caption_message_id = CASE WHEN ? > 0 THEN ? ELSE lib_caption_message_id END,
                        file_id = CASE WHEN ? != '' THEN ? ELSE file_id END,
                        content_type = CASE WHEN ? != '' THEN ? ELSE content_type END,
                        cover_file_id = CASE WHEN ? != '' THEN ? ELSE cover_file_id END,
                        cover_message_id = CASE WHEN ? > 0 THEN ? ELSE cover_message_id END,
                        main_cover_message_id = CASE WHEN ? > 0 THEN ? ELSE main_cover_message_id END,
                        shared_group_id = CASE WHEN ? != '' THEN ? ELSE shared_group_id END,
                        publisher_name = ?,
                        college_scope = CASE WHEN ? != '' THEN ? ELSE college_scope END,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?;
                    """,
                    (
                        inc_val,
                        clean_title, clean_title,
                        clean_url, clean_url,
                        clean_ch, clean_ch,
                        msg_id, msg_id,
                        main_mid, main_mid,
                        first_mid, first_mid,
                        cap_mid, cap_mid,
                        lib_first, lib_first,
                        lib_cap, lib_cap,
                        clean_fid, clean_fid,
                        clean_url, clean_ctype,
                        clean_cfid, clean_cfid,
                        cov_mid, cov_mid,
                        mcov_mid, mcov_mid,
                        clean_sgid, clean_sgid,
                        eff_pub,
                        resolved_scope, resolved_scope,
                        int(existing["id"]),
                    ),
                )
                await conn.commit()
                return int(existing["id"]), False

            inc_val = int(include_individual) if include_individual is not None else 0
            eff_pub = (
                None
                if publisher_name is _UNSET or publisher_name is None or not str(publisher_name).strip()
                else str(publisher_name).strip()
            )
            cur = await conn.execute(
                """
                INSERT INTO exam_summaries (
                    bundle_id, subject_id, branch, include_individual, title, post_url, channel_id,
                    message_id, main_message_id, first_message_id, caption_message_id,
                    lib_first_message_id, lib_caption_message_id,
                    file_id, content_type, cover_file_id, cover_message_id, main_cover_message_id,
                    shared_group_id, source_type, publisher_name, college_scope, created_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    int(bundle_id),
                    int(subject_id),
                    br,
                    inc_val,
                    clean_title,
                    clean_url,
                    clean_ch,
                    msg_id,
                    main_mid,
                    first_mid,
                    cap_mid,
                    lib_first,
                    lib_cap,
                    clean_fid,
                    clean_ctype,
                    clean_cfid,
                    cov_mid,
                    mcov_mid,
                    clean_sgid,
                    str(source_type or "upload"),
                    eff_pub,
                    resolved_scope,
                    int(created_by or 0),
                ),
            )
            await conn.commit()
            return int(cur.lastrowid), True
        except Exception:
            await conn.rollback()
            raise


async def save_summary_files(db_path: str, summary_id: int, files: list[dict]) -> None:
    """Replace all exam_summary_files rows for summary_id atomically."""
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        await conn.execute("BEGIN IMMEDIATE;")
        try:
            await conn.execute(
                "DELETE FROM exam_summary_files WHERE summary_id = ?;",
                (int(summary_id),),
            )
            for idx, item in enumerate(files, 1):
                await conn.execute(
                    """
                    INSERT INTO exam_summary_files (
                        summary_id, position, file_id, content_type, file_name,
                        channel_id, message_id, post_url,
                        main_channel_id, main_message_id, main_post_url, media_group_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        int(summary_id),
                        int(item.get("position") or idx),
                        str(item.get("file_id") or "").strip(),
                        str(item.get("content_type") or "document").strip().lower(),
                        str(item.get("file_name") or "").strip(),
                        str(item.get("channel_id") or ""),
                        int(item.get("message_id") or 0),
                        str(item.get("post_url") or "").strip(),
                        str(item.get("main_channel_id") or ""),
                        int(item.get("main_message_id") or 0),
                        str(item.get("main_post_url") or "").strip(),
                        str(item.get("media_group_id") or "").strip(),
                    ),
                )
            await conn.commit()
        except Exception:
            await conn.rollback()
            raise


async def get_summary_files(db_path: str, summary_id: int) -> list[dict]:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        return await _fetchall(
            conn,
            "SELECT * FROM exam_summary_files WHERE summary_id = ? ORDER BY position ASC, id ASC;",
            (int(summary_id),),
        )


async def delete_summary_files(db_path: str, summary_id: int) -> None:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        await conn.execute(
            "DELETE FROM exam_summary_files WHERE summary_id = ?;",
            (int(summary_id),),
        )
        await conn.commit()


def _dedup_lecture_summaries(items: list[dict]) -> list[dict]:
    best_by_num: dict[tuple[int, int], tuple[int, dict]] = {}
    for it in items:
        key = (int(it.get("item_number") or 0), int(it.get("part_number") or 0))
        kind = str(it.get("content_kind") or "").lower()
        title = str(it.get("title") or "")
        if kind in ("summary", "lab_summary"):
            score = 3
        elif "ملخص" in title or "summary" in title.lower():
            score = 2
        else:
            score = 1

        if key not in best_by_num or score > best_by_num[key][0]:
            best_by_num[key] = (score, it)

    has_real_summaries = any(score >= 2 for score, _ in best_by_num.values())
    result = []
    for score, it in best_by_num.values():
        if has_real_summaries and score == 1:
            continue
        result.append(it)

    result.sort(
        key=lambda x: (
            int(x.get("item_number") or 0),
            int(x.get("part_number") or 0),
            int(x.get("id") or 0),
        )
    )
    return result


async def get_branch_lecture_summaries(
    db_path: str, subject_id: int, branch: str = "theory", shared_group_id: str = ""
) -> list[dict]:
    """جلب الملخصات الفردية التابعة لمادة القسم حصراً، ومنع أي استعارة أو دمج من أقسام أخرى."""
    await init_exam_hub_schema(db_path)
    br = "lab" if str(branch).lower() == "lab" else "theory"
    if br == "lab":
        cond = "content_kind IN ('lab_summary', 'lab')"
    else:
        cond = "content_kind IN ('summary', 'lecture')"

    async with get_db(db_path) as conn:
        rows = await _fetchall(
            conn,
            f"""SELECT id, subject_id, content_kind, item_number, title, post_url, COALESCE(part_number, 0) AS part_number
                FROM lectures WHERE subject_id = ? AND {cond} AND TRIM(COALESCE(post_url, '')) != ''
                ORDER BY item_number ASC, COALESCE(part_number, 0) ASC, id ASC;""",
            (int(subject_id),),
        )
        return _dedup_lecture_summaries(rows) if rows else []


async def get_bundle_structured_data(
    db_path: str,
    bundle_id: int,
    include_empty_depts: bool = False,
) -> list[dict]:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        bundle = await _fetchone(conn, _BUNDLE_SELECT + " WHERE b.id = ?;", (int(bundle_id),))
        if not bundle:
            return []

        scope_mode = str(bundle.get("scope_mode") or "excellence")
        depts = await _fetchall(conn, "SELECT id, name FROM departments ORDER BY id ASC;")
        if scope_mode == "excellence":
            all_depts = [d for d in depts if not is_ai_dept_name(d["name"])]
        elif scope_mode == "ai":
            all_depts = [d for d in depts if is_ai_dept_name(d["name"])]
        else:
            all_depts = depts

        sums = await _fetchall(
            conn,
            """SELECT es.*, s.name AS subject_name, s.department_id, s.academic_year, s.course, d.name AS department_name
               FROM exam_summaries es JOIN subjects s ON s.id = es.subject_id JOIN departments d ON d.id = s.department_id
               WHERE es.bundle_id = ? ORDER BY d.id ASC, s.name COLLATE NOCASE, es.branch DESC, es.id ASC;""",
            (int(bundle_id),),
        )

        indiv_sids = sorted(
            {
                int(r["subject_id"])
                for r in sums
                if int(r.get("include_individual") or 0)
            }
        )
        indiv_by_subj_branch: dict[tuple[int, str], list[dict]] = {}
        if indiv_sids:
            placeholders = ",".join("?" for _ in indiv_sids)
            lec_rows = await _fetchall(
                conn,
                f"""SELECT id, subject_id, content_kind, item_number, title, post_url, COALESCE(part_number, 0) AS part_number
                    FROM lectures
                    WHERE subject_id IN ({placeholders})
                      AND content_kind IN ('summary', 'lecture', 'lab_summary', 'lab')
                      AND TRIM(COALESCE(post_url, '')) != ''
                    ORDER BY item_number ASC, COALESCE(part_number, 0) ASC, id ASC;""",
                indiv_sids,
            )
            grouped: dict[tuple[int, str], list[dict]] = {}
            for lr in lec_rows:
                ck = str(lr.get("content_kind") or "").lower()
                br_bucket = "lab" if ck in ("lab_summary", "lab") else "theory"
                grouped.setdefault((int(lr["subject_id"]), br_bucket), []).append(lr)
            for key, items in grouped.items():
                indiv_by_subj_branch[key] = _dedup_lecture_summaries(items)

    by_dept: dict[int, list[dict]] = {}
    for row in sums:
        by_dept.setdefault(int(row["department_id"]), []).append(row)

    result = []
    for d in all_depts:
        did = int(d["id"])
        dept_rows = by_dept.get(did, [])
        if not dept_rows and not include_empty_depts:
            continue

        subj_map: dict[int, dict] = {}
        branch_seen_counts: dict[tuple[int, str], int] = {}
        for r in dept_rows:
            sid = int(r["subject_id"])
            br_key = str(r.get("branch") or "theory").lower()
            base_lbl = "عملي" if br_key == "lab" else "نظري"
            pair_key = (sid, br_key)
            branch_seen_counts[pair_key] = branch_seen_counts.get(pair_key, 0) + 1
            occ = branch_seen_counts[pair_key]
            br_lbl = base_lbl if occ == 1 else f"{base_lbl} {occ}"

            has_comp = bool(str(r.get("post_url") or "").strip() or str(r.get("file_id") or "").strip())
            indiv = (
                indiv_by_subj_branch.get((sid, "lab" if br_key == "lab" else "theory"), [])
                if int(r.get("include_individual") or 0)
                else []
            )
            if sid not in subj_map:
                subj_map[sid] = {"subject_id": sid, "subject_name": str(r["subject_name"]), "branches": []}
            subj_map[sid]["branches"].append(
                {
                    "summary_id": int(r["id"]),
                    "branch": br_key,
                    "branch_label": br_lbl,
                    "comprehensive": r if has_comp else None,
                    "individual_summaries": indiv,
                    "include_individual": int(r.get("include_individual") or 0),
                }
            )

        if subj_map or include_empty_depts:
            result.append(
                {
                    "department_id": did,
                    "department_name": str(d["name"]),
                    "subjects": list(subj_map.values()),
                }
            )
    return result


async def get_hub_setting(db_path: str, key: str, default: str = "") -> str:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        row = await _fetchone(conn, "SELECT value FROM exam_hub_settings WHERE key = ?;", (key,))
        return str(row["value"]) if row and row["value"] else default


async def set_hub_setting(db_path: str, key: str, value: str) -> None:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        await conn.execute(
            "INSERT INTO exam_hub_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value;",
            (key, str(value)),
        )
        await conn.commit()


async def get_all_published_bundles(db_path: str, only_with_summaries: bool = True) -> list[dict]:
    await init_exam_hub_schema(db_path)
    extra_cond = ""
    if only_with_summaries:
        extra_cond = (
            " AND (SELECT COUNT(*) FROM exam_summaries es "
            "WHERE es.bundle_id = b.id "
            "AND (TRIM(COALESCE(es.post_url, '')) != '' OR TRIM(COALESCE(es.file_id, '')) != '')) > 0"
        )
    async with get_db(db_path) as conn:
        return await _fetchall(
            conn,
            f"""
            SELECT b.id, b.scope_mode, b.academic_year, b.course, b.exam_type, b.post_url
            FROM exam_bundles b
            WHERE b.is_active = 1
              AND TRIM(COALESCE(b.post_url, '')) != ''
              {extra_cond}
            ORDER BY b.academic_year ASC, b.course ASC, b.id ASC;
            """,
        )


# ------------------------------------------------------------------
# Zero-Empty-State Student / Admin Query Helpers
# ------------------------------------------------------------------
async def list_published_summaries(
    db_path: str,
    college_scope: str | None = None,
    department_id: int | None = None,
    academic_year: int | None = None,
    course: int | None = None,
    exam_type: str | None = None,
    subject_id: int | None = None,
) -> list[dict]:
    """Return published summaries filtered strictly by scope/hierarchy (Zero-Empty-State)."""
    await init_exam_hub_schema(db_path)
    where = [
        "b.is_active = 1",
        "(TRIM(COALESCE(es.post_url, '')) != '' OR TRIM(COALESCE(es.file_id, '')) != '')",
    ]
    params: list[Any] = []

    norm_scope = str(college_scope or "").strip().lower()
    if norm_scope in ("ai", "excellence"):
        where.append("(es.college_scope = ? OR (es.college_scope = '' AND b.scope_mode = ?))")
        params.extend([norm_scope, norm_scope])
    else:
        norm_scope = ""

    if department_id is not None and int(department_id) > 0:
        where.append("s.department_id = ?")
        params.append(int(department_id))
    if academic_year is not None and int(academic_year) > 0:
        where.append("b.academic_year = ?")
        params.append(int(academic_year))
    if course is not None and int(course) > 0:
        where.append("b.course = ?")
        params.append(int(course))
    if exam_type is not None and str(exam_type).strip():
        where.append("b.exam_type = ?")
        params.append(str(exam_type).strip().lower())
    if subject_id is not None and int(subject_id) > 0:
        where.append("es.subject_id = ?")
        params.append(int(subject_id))

    sql = f"""
        SELECT es.*,
               s.name AS subject_name,
               s.department_id,
               s.academic_year AS subject_academic_year,
               s.course AS subject_course,
               d.name AS department_name,
               b.scope_mode,
               b.academic_year,
               b.course,
               b.exam_type,
               b.post_url AS bundle_post_url,
               (SELECT COUNT(*) FROM exam_summary_files f WHERE f.summary_id = es.id) AS file_count
        FROM exam_summaries es
        JOIN exam_bundles b ON b.id = es.bundle_id
        JOIN subjects s ON s.id = es.subject_id
        JOIN departments d ON d.id = s.department_id
        WHERE {' AND '.join(where)}
        ORDER BY b.academic_year ASC, b.course ASC, d.id ASC, s.name COLLATE NOCASE ASC, es.id ASC;
    """
    async with get_db(db_path) as conn:
        rows = await _fetchall(conn, sql, params)

    if norm_scope:
        rows = [
            r for r in rows if get_college_for_department(str(r.get("department_name") or "")) == norm_scope
        ]
    return rows


async def get_colleges_with_published_summaries(db_path: str) -> list[dict]:
    rows = await list_published_summaries(db_path)
    counts: dict[str, int] = {}
    for r in rows:
        col = get_college_for_department(str(r.get("department_name") or ""))
        counts[col] = counts.get(col, 0) + 1

    result: list[dict] = []
    for col in ("excellence", "ai"):
        cnt = counts.get(col, 0)
        if cnt > 0:
            result.append(
                {
                    "college_scope": col,
                    "label": _COLLEGE_TITLES[col],
                    "count": cnt,
                }
            )
    return result


async def get_departments_with_published_summaries(db_path: str, college_scope: str) -> list[dict]:
    scope = _normalize_college_scope(college_scope)
    rows = await list_published_summaries(db_path, college_scope=scope)
    by_dept: dict[int, dict] = {}
    for r in rows:
        did = int(r["department_id"])
        if did not in by_dept:
            by_dept[did] = {"id": did, "name": str(r["department_name"]), "count": 0}
        by_dept[did]["count"] += 1
    return sorted(by_dept.values(), key=lambda x: x["id"])


async def get_years_with_published_summaries(
    db_path: str,
    college_scope: str,
    department_id: int | None = None,
) -> list[int]:
    scope = _normalize_college_scope(college_scope)
    rows = await list_published_summaries(
        db_path,
        college_scope=scope,
        department_id=department_id,
    )
    return sorted({int(r["academic_year"]) for r in rows if int(r.get("academic_year") or 0) > 0})


async def get_exam_types_with_published_summaries(
    db_path: str,
    college_scope: str,
    academic_year: int,
    department_id: int | None = None,
    course: int | None = None,
) -> list[str]:
    scope = _normalize_college_scope(college_scope)
    rows = await list_published_summaries(
        db_path,
        college_scope=scope,
        department_id=department_id,
        academic_year=academic_year,
        course=course,
    )
    found = {str(r.get("exam_type") or "").lower() for r in rows}
    return [et for et in EXAM_TYPE_ORDER if et in found]
