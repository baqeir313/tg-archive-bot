import asyncio
import unicodedata
import re
from typing import Any, Iterable
from .connections import get_db

EXAM_TYPES = {"mid", "final"}
SOURCE_TYPES = {"upload", "import", "manual"}
SCOPE_MODES = {"department", "all", "excellence", "ai"}
BRANCH_TYPES = {"theory", "lab"}
ARABIC_MARKS_RE = re.compile(r"[\u064b-\u065f\u0670\u0640]")

_schema_lock = asyncio.Lock()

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

async def init_exam_hub_schema(db_path: str) -> None:
    async with _schema_lock:
        async with get_db(db_path) as conn:
            tbl = await _fetchone(conn, "SELECT sql FROM sqlite_master WHERE type='table' AND name='exam_bundles';")
            sql_txt = str((tbl or {}).get("sql") or "")
            if not tbl or "'excellence'" not in sql_txt or "photo_message_id" not in sql_txt:
                await conn.commit()
                await conn.execute("PRAGMA foreign_keys = OFF;")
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
                if tbl:
                    await conn.execute("DROP TABLE exam_bundles;")
                await conn.execute("ALTER TABLE exam_bundles_new RENAME TO exam_bundles;")
                await conn.commit()
                await conn.execute("PRAGMA foreign_keys = ON;")

            stbl = await _fetchone(conn, "SELECT sql FROM sqlite_master WHERE type='table' AND name='exam_summaries';")
            ssql = str((stbl or {}).get("sql") or "")
            if not stbl or "include_individual" not in ssql or "branch" not in ssql:
                await conn.commit()
                await conn.execute("PRAGMA foreign_keys = OFF;")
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
                        main_cover_message_id INTEGER DEFAULT 0 DEFAULT 0,
                        shared_group_id TEXT NOT NULL DEFAULT '',
                        source_type TEXT NOT NULL DEFAULT 'manual',
                        created_by INTEGER NOT NULL DEFAULT 0,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE (bundle_id, subject_id, branch)
                    );
                """)
                if stbl:
                    await conn.execute("DROP TABLE exam_summaries;")
                await conn.execute("ALTER TABLE exam_summaries_new RENAME TO exam_summaries;")
                await conn.commit()
                await conn.execute("PRAGMA foreign_keys = ON;")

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

    existing_list = await get_scope_subjects(db_path, department_id, academic_year, course)
    target_tokens = _normalize_tokens(clean_name)

    best_match = None
    best_score = 0.0

    async with get_db(db_path) as conn:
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

            # فحص إن كانت المادة تحتوي محاضرات (أولوية ترجيحية)
            cur = await conn.execute("SELECT COUNT(*) FROM lectures WHERE subject_id = ?;", (s["id"],))
            lec_row = await cur.fetchone()
            lec_count = int(lec_row[0]) if lec_row else 0
            if lec_count > 0:
                score += 0.25  # إعطاء دفعة قوية للمادة التي تحتوي محاضرات وملخصات بالفعل

            if score > best_score:
                best_score = score
                best_match = s

    # إذا وجدنا تطابقاً قوياً، نعتمد المادة الأصلية فوراً
    if best_match and best_score >= 0.50:
        return best_match

    # فقط في حال عدم وجود أي مادة مطابقة، ننشئ مادة جديدة
    async with get_db(db_path) as conn:
        await conn.execute(
            "INSERT OR IGNORE INTO subjects (department_id, academic_year, course, name) VALUES (?, ?, ?, ?);",
            (int(department_id), int(academic_year), int(course), clean_name),
        )
        await conn.commit()
    existing_list = await get_scope_subjects(db_path, department_id, academic_year, course)
    for s in existing_list:
        if s["name"].strip().lower() == clean_name.lower():
            return s
    return None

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
                main_cover_message_id = CASE WHEN excluded.main_cover_message_id > 0 THEN excluded.main_cover_message_id END,
                shared_group_id = CASE WHEN excluded.shared_group_id != '' THEN excluded.shared_group_id ELSE exam_summaries.shared_group_id END,
                updated_at = CURRENT_TIMESTAMP;""",
            (bundle_id, subject_id, br, inc_val, " ".join(title.split()).strip(), str(post_url or "").strip(), str(channel_id or ""), int(message_id or 0), int(main_message_id or 0), str(file_id or "").strip(), str(content_type or "document").strip().lower(), str(cover_file_id or "").strip(), int(cover_message_id or 0), int(main_cover_message_id or 0), str(shared_group_id or "").strip(), str(source_type or "upload"), int(created_by or 0)),
        )
        saved = await _fetchone(conn, "SELECT id FROM exam_summaries WHERE bundle_id = ? AND subject_id = ? AND branch = ?;", (bundle_id, subject_id, br))
        await conn.commit()
        return int(saved["id"]), existing is None

async def get_branch_lecture_summaries(db_path: str, subject_id: int, branch: str = "theory", shared_group_id: str = "") -> list[dict]:
    """جلب الملخصات الفردية التابعة لمادة القسم حصراً، ومنع أي استعارة أو دمج من أقسام أخرى."""
    await init_exam_hub_schema(db_path)
    br = "lab" if str(branch).lower() == "lab" else "theory"
    if br == "lab":
        cond = "content_kind IN ('lab_summary', 'lab')"
    else:
        cond = "content_kind IN ('summary', 'lecture')"

    def _dedup(items: list[dict]) -> list[dict]:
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

    async with get_db(db_path) as conn:
        # استعلام صارم على subject_id الخاص بهذا القسم فقط
        rows = await _fetchall(
            conn,
            f"""SELECT id, subject_id, content_kind, item_number, title, post_url, COALESCE(part_number, 0) AS part_number
                FROM lectures WHERE subject_id = ? AND {cond} AND TRIM(COALESCE(post_url, '')) != ''
                ORDER BY item_number ASC, COALESCE(part_number, 0) ASC, id ASC;""",
            (int(subject_id),),
        )
        return _dedup(rows) if rows else []

async def get_bundle_structured_data(db_path: str, bundle_id: int) -> list[dict]:
    await init_exam_hub_schema(db_path)
    bundle = await get_bundle(db_path, bundle_id)
    if not bundle:
        return []
    scope_mode = str(bundle.get("scope_mode") or "excellence")
    all_depts = await get_college_departments(db_path, scope_mode)
    sums = await get_bundle_summaries(db_path, bundle_id)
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
            indiv = await get_branch_lecture_summaries(db_path, sid, br_key, str(r.get("shared_group_id") or "")) if int(r.get("include_individual") or 0) else []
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

