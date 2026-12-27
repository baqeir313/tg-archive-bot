import asyncio
import difflib
import logging
import unicodedata
import re
from typing import Any, Iterable
from .connections import get_db, schema_cache_key

logger = logging.getLogger(__name__)

EXAM_TYPES = {"mid", "final"}
SOURCE_TYPES = {"upload", "import", "manual"}
SCOPE_MODES = {"department", "all", "excellence", "ai"}
BRANCH_TYPES = {"theory", "lab"}
ARABIC_MARKS_RE = re.compile(r"[\u064b-\u065f\u0670\u0640]")

_schema_lock = asyncio.Lock()
_ready: set[Any] = set()

def _norm(value: str) -> str:
    t = unicodedata.normalize("NFKC", str(value or ""))
    t = ARABIC_MARKS_RE.sub("", t).translate(str.maketrans("أإآٱىة", "اااايه")).casefold()
    return " ".join(re.sub(r"[^0-9a-z\u0600-\u06ff]+", " ", t).split())

def is_ai_dept_name(name: str) -> bool:
    """أقسام كلية الذكاء الاصطناعي الثلاثة: البيانات الضخمة، التطبيقات الطبية الحيوية، التطبيقات الهندسية."""
    n = " ".join(str(name or "").split())
    return any(m in n for m in (
        "البيانات الضخمة", "الطبية الحيوية", "التطبيقات الهندسية", "الذكاء الاصطناعي"
    ))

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
    "file_id",
    "content_type",
    "cover_file_id",
    "cover_message_id",
    "main_cover_message_id",
    "shared_group_id",
    "source_type",
    "created_by",
    "created_at",
    "updated_at",
]


async def init_exam_hub_schema(db_path: str, *, force: bool = False) -> None:
    cache_key = schema_cache_key(db_path)
    if not force and cache_key is not None and cache_key in _ready:
        return

    async with _schema_lock:
        cache_key = schema_cache_key(db_path)
        if not force and cache_key is not None and cache_key in _ready:
            return

        async with get_db(db_path) as conn:
            tbl = await _fetchone(conn, "SELECT sql FROM sqlite_master WHERE type='table' AND name='exam_bundles';")
            sql_txt = str((tbl or {}).get("sql") or "")
            if not tbl:
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS exam_bundles (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        department_id INTEGER,
                        scope_mode TEXT NOT NULL DEFAULT 'excellence'
                            CHECK (scope_mode IN ('department', 'all', 'excellence', 'ai')),
                        academic_year INTEGER NOT NULL,
                        course INTEGER NOT NULL,
                        exam_type TEXT NOT NULL CHECK (exam_type IN ('mid', 'final')),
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
                """)
                await conn.commit()
            elif "'excellence'" not in sql_txt or "photo_message_id" not in sql_txt:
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
                            "CASE WHEN LOWER(COALESCE(exam_type, '')) IN ('mid','final') "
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
                    await conn.execute("""
                        CREATE TABLE exam_bundles_new (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            department_id INTEGER,
                            scope_mode TEXT NOT NULL DEFAULT 'excellence'
                                CHECK (scope_mode IN ('department', 'all', 'excellence', 'ai')),
                            academic_year INTEGER NOT NULL,
                            course INTEGER NOT NULL,
                            exam_type TEXT NOT NULL CHECK (exam_type IN ('mid', 'final')),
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
                    """)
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

            stbl = await _fetchone(conn, "SELECT sql FROM sqlite_master WHERE type='table' AND name='exam_summaries';")
            ssql = str((stbl or {}).get("sql") or "")
            if not stbl:
                await conn.execute("""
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
                        file_id TEXT NOT NULL DEFAULT '',
                        content_type TEXT NOT NULL DEFAULT 'link',
                        cover_file_id TEXT NOT NULL DEFAULT '',
                        cover_message_id INTEGER NOT NULL DEFAULT 0,
                        main_cover_message_id INTEGER NOT NULL DEFAULT 0,
                        shared_group_id TEXT NOT NULL DEFAULT '',
                        source_type TEXT NOT NULL DEFAULT 'manual',
                        created_by INTEGER NOT NULL DEFAULT 0,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE (bundle_id, subject_id, branch)
                    );
                """)
                await conn.commit()
            elif "include_individual" not in ssql or "branch" not in ssql:
                existing_cols = set(await _table_columns(conn, "exam_summaries"))
                common_cols = [c for c in _EXAM_SUMMARIES_COLUMNS if c in existing_cols]
                select_exprs = []
                for col in common_cols:
                    if col == "branch":
                        select_exprs.append(
                            "CASE WHEN LOWER(COALESCE(branch, '')) = 'lab' THEN 'lab' ELSE 'theory' END"
                        )
                    elif col == "main_cover_message_id":
                        select_exprs.append("COALESCE(main_cover_message_id, 0)")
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
                    await conn.execute("""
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
                            file_id TEXT NOT NULL DEFAULT '',
                            content_type TEXT NOT NULL DEFAULT 'link',
                            cover_file_id TEXT NOT NULL DEFAULT '',
                            cover_message_id INTEGER NOT NULL DEFAULT 0,
                            main_cover_message_id INTEGER NOT NULL DEFAULT 0,
                            shared_group_id TEXT NOT NULL DEFAULT '',
                            source_type TEXT NOT NULL DEFAULT 'manual',
                            created_by INTEGER NOT NULL DEFAULT 0,
                            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                            UNIQUE (bundle_id, subject_id, branch)
                        );
                    """)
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
            await conn.commit()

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

async def get_scope_subjects(db_path: str, department_id: int | None, academic_year: int, course: int) -> list[dict]:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        if int(department_id or 0) > 0:
            return await _fetchall(
                conn,
                """SELECT s.id, s.department_id, s.academic_year, s.course, s.name, d.name AS department_name
                   FROM subjects s JOIN departments d ON d.id = s.department_id
                   WHERE s.department_id = ? AND s.academic_year = ? AND s.course = ?
                   ORDER BY s.name COLLATE NOCASE, s.id;""",
                (department_id, academic_year, course),
            )
        return await _fetchall(
            conn,
            """SELECT s.id, s.department_id, s.academic_year, s.course, s.name, d.name AS department_name
               FROM subjects s JOIN departments d ON d.id = s.department_id
               WHERE s.academic_year = ? AND s.course = ?
               ORDER BY d.id ASC, s.name COLLATE NOCASE, s.id;""",
            (academic_year, course),
        )

async def get_or_create_subject_for_dept(db_path: str, department_id: int, academic_year: int, course: int, subject_name: str) -> dict | None:
    """بحث ذكي يربط المواد المشتركة حتى لو اختلفت كتابة الأرقام الرومانية أو اللغة أو الفراغات."""
    await init_exam_hub_schema(db_path)
    clean_name = " ".join(str(subject_name or "").split()).strip()
    if not clean_name:
        return None

    import difflib

    def _normalize_tokens(s: str) -> set[str]:
        t = s.lower()
        # توحيد الرموز والأرقام الرومانية
        t = t.replace("|||", "3").replace("iii", "3").replace("٣", "3")
        t = t.replace("||", "2").replace("ii", "2").replace("٢", "2")
        t = t.replace("|", "1").replace("١", "1")
        # توحيد الكلمات الشائعة عربي / إنكليزي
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
            "english": "eng", "انكليزي": "eng", "انجليزي": "eng"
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

            # 1. مطابقة الكلمات الدلالية
            if target_tokens and cur_tokens:
                intersection = target_tokens.intersection(cur_tokens)
                union = target_tokens.union(cur_tokens)
                jaccard = len(intersection) / len(union) if union else 0.0
            else:
                jaccard = 0.0

            # 2. تشابه النصوص المباشر
            text_sim = difflib.SequenceMatcher(None, _norm(clean_name), _norm(s["name"])).ratio()
            score = max(jaccard, text_sim)

            if lec_counts.get(int(s["id"]), 0) > 0:
                score += 0.25  # إعطاء دفعة قوية للمادة التي تحتوي محاضرات وملخصات بالفعل

            if score > best_score:
                best_score = score
                best_match = s

        # إذا وجدنا تطابقاً قوياً، نعتمد المادة الأصلية فوراً
        if best_match and best_score >= 0.50:
            return best_match

        # فقط في حال عدم وجود أي مادة مطابقة، ننشئ مادة جديدة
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
            (subject_id,),
        )

async def get_bundle(db_path: str, bundle_id: int) -> dict | None:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        return await _fetchone(conn, _BUNDLE_SELECT + " WHERE b.id = ?;", (bundle_id,))

async def get_active_bundle_by_college(db_path: str, scope_mode: str, academic_year: int, course: int, exam_type: str) -> dict | None:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        return await _fetchone(
            conn,
            _BUNDLE_SELECT + " WHERE b.scope_mode = ? AND b.academic_year = ? AND b.course = ? AND b.exam_type = ? AND b.is_active = 1 LIMIT 1;",
            (scope_mode, int(academic_year), int(course), str(exam_type).lower()),
        )

async def list_bundles(db_path: str, active_only: bool = True) -> list[dict]:
    await init_exam_hub_schema(db_path)
    where = "WHERE b.is_active = 1" if active_only else ""
    async with get_db(db_path) as conn:
        return await _fetchall(conn, _BUNDLE_SELECT + f" {where} ORDER BY b.id DESC;")

async def update_bundle_schedule(db_path: str, bundle_id: int, schedule_file_id: str) -> bool:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        cur = await conn.execute("UPDATE exam_bundles SET schedule_file_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?;", (schedule_file_id.strip(), bundle_id))
        await conn.commit()
        return cur.rowcount > 0

async def delete_bundle_permanently(db_path: str, bundle_id: int) -> bool:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        await conn.execute("DELETE FROM exam_summaries WHERE bundle_id = ?;", (bundle_id,))
        cur = await conn.execute("DELETE FROM exam_bundles WHERE id = ?;", (bundle_id,))
        await conn.commit()
        return cur.rowcount > 0

async def get_bundle_summaries(db_path: str, bundle_id: int) -> list[dict]:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        return await _fetchall(
            conn,
            """SELECT es.*, s.name AS subject_name, s.department_id, s.academic_year, s.course, d.name AS department_name
               FROM exam_summaries es JOIN subjects s ON s.id = es.subject_id JOIN departments d ON d.id = s.department_id
               WHERE es.bundle_id = ? ORDER BY d.id ASC, s.name COLLATE NOCASE, es.branch DESC, es.id;""",
            (bundle_id,),
        )

async def get_exam_summary_by_id(db_path: str, summary_id: int) -> dict | None:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        return await _fetchone(
            conn,
            """SELECT es.*, s.name AS subject_name, s.department_id, s.academic_year, s.course, d.name AS department_name
               FROM exam_summaries es JOIN subjects s ON s.id = es.subject_id JOIN departments d ON d.id = s.department_id
               WHERE es.id = ?;""",
            (summary_id,),
        )

async def delete_exam_summary_by_id(db_path: str, summary_id: int) -> bool:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        cur = await conn.execute("DELETE FROM exam_summaries WHERE id = ?;", (summary_id,))
        await conn.commit()
        return cur.rowcount > 0

async def upsert_exam_summary_v2(
    db_path: str, bundle_id: int, subject_id: int, branch: str, title: str,
    post_url: str = "", channel_id: str | int = "", message_id: int = 0,
    main_message_id: int = 0, file_id: str = "", content_type: str = "document",
    cover_file_id: str = "", cover_message_id: int = 0, main_cover_message_id: int = 0,
    shared_group_id: str = "", include_individual: int | None = None,
    source_type: str = "upload", created_by: int = 0,
) -> tuple[int, bool]:
    main_cover_message_id = 0 if main_cover_message_id is None else main_cover_message_id
    await init_exam_hub_schema(db_path)
    br = "lab" if str(branch).lower() == "lab" else "theory"
    async with get_db(db_path) as conn:
        await conn.execute("BEGIN IMMEDIATE;")
        existing = await _fetchone(conn, "SELECT * FROM exam_summaries WHERE bundle_id = ? AND subject_id = ? AND branch = ?;", (bundle_id, subject_id, br))
        inc_val = int(include_individual) if include_individual is not None else int((existing or {}).get("include_individual") or 0)
        await conn.execute(
            """INSERT INTO exam_summaries (
                bundle_id, subject_id, branch, include_individual, title, post_url, channel_id, message_id,
                main_message_id, file_id, content_type, cover_file_id, cover_message_id,
                main_cover_message_id, shared_group_id, source_type, created_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(bundle_id, subject_id, branch) DO UPDATE SET
                include_individual = excluded.include_individual,
                title = CASE WHEN excluded.title != '' THEN excluded.title ELSE exam_summaries.title END,
                post_url = CASE WHEN excluded.post_url != '' THEN excluded.post_url ELSE exam_summaries.post_url END,
                channel_id = CASE WHEN excluded.channel_id != '' THEN excluded.channel_id ELSE exam_summaries.channel_id END,
                message_id = CASE WHEN excluded.message_id > 0 THEN excluded.message_id ELSE exam_summaries.message_id END,
                main_message_id = CASE WHEN excluded.main_message_id > 0 THEN excluded.main_message_id ELSE exam_summaries.main_message_id END,
                file_id = CASE WHEN excluded.file_id != '' THEN excluded.file_id ELSE exam_summaries.file_id END,
                content_type = CASE WHEN excluded.post_url != '' THEN excluded.content_type ELSE exam_summaries.content_type END,
                cover_file_id = CASE WHEN excluded.cover_file_id != '' THEN excluded.cover_file_id ELSE exam_summaries.cover_file_id END,
                cover_message_id = CASE WHEN excluded.cover_message_id > 0 THEN excluded.cover_message_id ELSE exam_summaries.cover_message_id END,
                main_cover_message_id = CASE WHEN excluded.main_cover_message_id > 0 THEN excluded.main_cover_message_id ELSE exam_summaries.main_cover_message_id END,
                shared_group_id = CASE WHEN excluded.shared_group_id != '' THEN excluded.shared_group_id ELSE exam_summaries.shared_group_id END,
                updated_at = CURRENT_TIMESTAMP;""",
            (bundle_id, subject_id, br, inc_val, " ".join(title.split()).strip(), str(post_url or "").strip(), str(channel_id or ""), int(message_id or 0), int(main_message_id or 0), str(file_id or "").strip(), str(content_type or "document").strip().lower(), str(cover_file_id or "").strip(), int(cover_message_id or 0), int(main_cover_message_id or 0), str(shared_group_id or "").strip(), str(source_type or "upload"), int(created_by or 0)),
        )
        saved = await _fetchone(conn, "SELECT id FROM exam_summaries WHERE bundle_id = ? AND subject_id = ? AND branch = ?;", (bundle_id, subject_id, br))
        await conn.commit()
        return int(saved["id"]), existing is None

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

    result.sort(key=lambda x: (int(x.get("item_number") or 0), int(x.get("part_number") or 0), int(x.get("id") or 0)))
    return result


async def get_branch_lecture_summaries(db_path: str, subject_id: int, branch: str = "theory", shared_group_id: str = "") -> list[dict]:
    """جلب الملخصات الفردية التابعة لمادة القسم حصراً، ومنع أي استعارة أو دمج من أقسام أخرى."""
    await init_exam_hub_schema(db_path)
    br = "lab" if str(branch).lower() == "lab" else "theory"
    if br == "lab":
        cond = "content_kind IN ('lab_summary', 'lab')"
    else:
        cond = "content_kind IN ('summary', 'lecture')"

    async with get_db(db_path) as conn:
        # استعلام صارم على subject_id الخاص بهذا القسم فقط
        rows = await _fetchall(
            conn,
            f"""SELECT id, subject_id, content_kind, item_number, title, post_url, COALESCE(part_number, 0) AS part_number
                FROM lectures WHERE subject_id = ? AND {cond} AND TRIM(COALESCE(post_url, '')) != ''
                ORDER BY item_number ASC, COALESCE(part_number, 0) ASC, id ASC;""",
            (int(subject_id),),
        )
        return _dedup_lecture_summaries(rows) if rows else []

async def get_bundle_structured_data(db_path: str, bundle_id: int) -> list[dict]:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        bundle = await _fetchone(conn, _BUNDLE_SELECT + " WHERE b.id = ?;", (bundle_id,))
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
               WHERE es.bundle_id = ? ORDER BY d.id ASC, s.name COLLATE NOCASE, es.branch DESC, es.id;""",
            (bundle_id,),
        )

        indiv_sids = sorted({
            int(r["subject_id"])
            for r in sums
            if int(r.get("include_individual") or 0)
        })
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
        subj_map: dict[int, dict] = {}
        for r in dept_rows:
            sid = int(r["subject_id"])
            br_key = str(r.get("branch") or "theory").lower()
            br_lbl = "عملي" if br_key == "lab" else "نظري"
            has_comp = bool(str(r.get("post_url") or "").strip() or str(r.get("file_id") or "").strip())
            indiv = (
                indiv_by_subj_branch.get((sid, "lab" if br_key == "lab" else "theory"), [])
                if int(r.get("include_individual") or 0)
                else []
            )
            if sid not in subj_map:
                subj_map[sid] = {"subject_id": sid, "subject_name": str(r["subject_name"]), "branches": []}
            subj_map[sid]["branches"].append({
                "summary_id": int(r["id"]),
                "branch": br_key,
                "branch_label": br_lbl,
                "comprehensive": r if has_comp else None,
                "individual_summaries": indiv,
                "include_individual": int(r.get("include_individual") or 0),
            })
        result.append({
            "department_id": did,
            "department_name": str(d["name"]),
            "subjects": list(subj_map.values()),
        })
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

async def get_all_published_bundles(db_path: str) -> list[dict]:
    await init_exam_hub_schema(db_path)
    async with get_db(db_path) as conn:
        return await _fetchall(
            conn,
            """SELECT id, scope_mode, academic_year, course, exam_type, post_url
               FROM exam_bundles
               WHERE TRIM(COALESCE(post_url, '')) != ''
               ORDER BY academic_year ASC, course ASC;"""
        )

