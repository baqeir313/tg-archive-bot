import difflib
import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

from config import config

try:
    from database.connections import get_db
except ImportError:
    try:
        from database.db import get_db
    except ImportError:
        from database import get_db

logger = logging.getLogger(__name__)

ARABIC_DIACRITICS = re.compile(r"[\u064B-\u065F\u0670\u0640]")
NOISE_PREFIXES = {
    "مادة",
    "درس",
    "كورس",
    "فصل",
    "دورة",
    "قسم",
    "د",
    "دكتور",
    "استاذ",
    "دكتورة",
    "prof",
    "dr",
    "subject",
}

COMMON_ACRONYMS: Dict[str, List[str]] = {
    "oop": ["object oriented programming", "برمجة كينونية", "برمجة كائنية", "برمجة شيئية"],
    "os": ["operating systems", "نظم تشغيل", "انظمة تشغيل"],
    "ds": ["data structures", "تراكيب بيانات", "هياكل بيانات"],
    "db": ["database", "قواعد بيانات", "نظم قواعد البيانات"],
    "dbms": ["database management systems", "نظم ادارة قواعد البيانات"],
    "ai": ["artificial intelligence", "ذكاء اصطناعي", "الذكاء الاصطناعي"],
    "ml": ["machine learning", "تعلم الالة", "التعلم الالي"],
    "dl": ["deep learning", "التعلم العميق", "تعلم عميق"],
    "se": ["software engineering", "هندسة برمجيات"],
    "cn": ["computer networks", "شبكات الحاسوب", "شبكات"],
    "algo": ["algorithms", "خوارزميات", "تحليل وتصميم خوارزميات"],
    "nlp": ["natural language processing", "معالجة اللغات الطبيعية"],
    "hci": ["human computer interaction", "تفاعل الانسان والحاسوب"],
    "ip": ["introduction to programming", "مقدمة في البرمجة", "مقدمة برمجة"],
    "mag": ["matrices & analytic geometry", "مصفوفات وهندسة تحليلية", "مصفوفات"],
}


@dataclass
class MatchResult:
    matched: bool
    subject_id: Optional[int] = None
    subject_name: Optional[str] = None
    original_query: str = ""
    score: float = 0.0
    match_type: str = "none"


def clean_raw_subject_query(name: str) -> str:
    """
    تنقية اسم المادة من الإيموجيات وعلامات التقسيم مثل | واسم القسم الملحق
    لضمان مطابقة دقيقة 100% مع الأسماء المخزنة في قاعدة البيانات.
    """
    if not name:
        return ""

    cleaned = re.sub(r"[📌📚🏷️📖📍🔹🔸▪️•\-\*📗📘📙]", "", str(name)).strip()

    # إذا كان السطر يحتوي على فاصل القسم (مثل: Introduction to Programming | نظم معلومات)
    if "|" in cleaned:
        parts = cleaned.split("|", 1)
        s_part = parts[0].strip()
        if ":" in s_part:
            s_part = s_part.split(":")[-1].strip()
        if len(s_part) >= 2:
            return s_part

    if ":" in cleaned:
        cleaned = cleaned.split(":")[-1].strip()

    return cleaned.strip()


def normalize_arabic_text(text: str) -> str:
    if not text:
        return ""

    cleaned = ARABIC_DIACRITICS.sub("", str(text))
    cleaned = re.sub(r"[إأآٱ]", "ا", cleaned)
    cleaned = re.sub(r"ة", "ه", cleaned)
    cleaned = re.sub(r"[ىي]", "ي", cleaned)
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    tokens = [t.lower() for t in cleaned.split() if t.lower() not in NOISE_PREFIXES]
    return " ".join(tokens).strip()


def calculate_token_similarity(text1: str, text2: str) -> float:
    norm1 = normalize_arabic_text(text1)
    norm2 = normalize_arabic_text(text2)

    if not norm1 or not norm2:
        return 0.0

    if norm1 == norm2:
        return 1.0

    ratio_standard = difflib.SequenceMatcher(None, norm1, norm2).ratio()

    tokens1 = sorted(norm1.split())
    tokens2 = sorted(norm2.split())

    sorted_str1 = " ".join(tokens1)
    sorted_str2 = " ".join(tokens2)

    ratio_sorted = difflib.SequenceMatcher(None, sorted_str1, sorted_str2).ratio()

    set1 = set(tokens1)
    set2 = set(tokens2)
    jaccard = len(set1 & set2) / max(1, len(set1 | set2))

    # فحص الاحتواء الجزئي (Substring Containment) للمواد الطويلة
    containment_bonus = 0.0
    if len(norm1) >= 4 and len(norm2) >= 4:
        if norm1 in norm2 or norm2 in norm1:
            containment_bonus = min(len(norm1), len(norm2)) / max(len(norm1), len(norm2))

    return max(ratio_standard, ratio_sorted, jaccard, containment_bonus)


def check_acronym_match(query: str, target: str) -> bool:
    q_norm = query.strip().lower()
    t_cleaned = clean_raw_subject_query(target)
    t_norm = normalize_arabic_text(t_cleaned)

    if q_norm in COMMON_ACRONYMS:
        for expanded in COMMON_ACRONYMS[q_norm]:
            if normalize_arabic_text(expanded) in t_norm or t_norm in normalize_arabic_text(expanded):
                return True

    # مطابقة الحروف الأولى للاختصارات الإنجليزية
    eng_words = re.findall(r"\b[a-zA-Z]", t_cleaned)
    if eng_words and "".join(eng_words).lower() == q_norm:
        return True

    target_words = t_norm.split()
    if len(target_words) > 1:
        initials = "".join([w[0] for w in target_words if w])
        if initials == q_norm:
            return True

    return False


async def get_existing_subjects_for_stage(
    dept_id: int,
    stage: int,
    course: int,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    database_path = db_path or config.database_path
    async with get_db(database_path) as conn:
        async with conn.execute("PRAGMA table_info(subjects);") as cur:
            cols = {r[1] if isinstance(r, tuple) else r["name"] for r in await cur.fetchall()}

        year_col = "academic_year" if "academic_year" in cols else "stage"

        query = f"""
            SELECT id, name, department_id, {year_col} AS academic_year, course
            FROM subjects
            WHERE department_id = ? AND {year_col} = ? AND course = ?;
        """
        async with conn.execute(query, (dept_id, stage, course)) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def find_best_subject_match(
    dept_id: int,
    stage: int,
    course: int,
    query_name: str,
    threshold: float = 0.75,
    db_path: Optional[str] = None,
) -> MatchResult:
    clean_query = clean_raw_subject_query(query_name)
    if not clean_query:
        return MatchResult(matched=False, original_query=query_name)

    existing_subjects = await get_existing_subjects_for_stage(dept_id, stage, course, db_path=db_path)
    if not existing_subjects:
        return MatchResult(matched=False, original_query=clean_query)

    # 1. مطابقة تامة صريحة بدون حساسية لحالة الأحرف (Case-insensitive)
    for s in existing_subjects:
        db_name = s["name"].strip()
        if db_name.lower() == clean_query.lower():
            return MatchResult(
                matched=True,
                subject_id=s["id"],
                subject_name=s["name"],
                original_query=clean_query,
                score=1.0,
                match_type="exact",
            )

    # 2. مطابقة عربية معيارية بعد تنظيف الحركات والزوائد
    norm_query = normalize_arabic_text(clean_query)
    for s in existing_subjects:
        db_norm = normalize_arabic_text(s["name"])
        if db_norm and db_norm == norm_query:
            return MatchResult(
                matched=True,
                subject_id=s["id"],
                subject_name=s["name"],
                original_query=clean_query,
                score=0.98,
                match_type="normalized_exact",
            )

    # 3. مطابقة الاختصارات والرموز الأكاديمية
    for s in existing_subjects:
        if check_acronym_match(clean_query, s["name"]) or check_acronym_match(s["name"], clean_query):
            return MatchResult(
                matched=True,
                subject_id=s["id"],
                subject_name=s["name"],
                original_query=clean_query,
                score=0.95,
                match_type="acronym",
            )

    # 4. مطابقة تقريبية ذكية (Fuzzy / Token Similarity)
    best_score = 0.0
    best_candidate: Optional[Dict[str, Any]] = None

    for s in existing_subjects:
        score = calculate_token_similarity(clean_query, s["name"])
        if score > best_score:
            best_score = score
            best_candidate = s

    if best_candidate and best_score >= threshold:
        return MatchResult(
            matched=True,
            subject_id=best_candidate["id"],
            subject_name=best_candidate["name"],
            original_query=clean_query,
            score=round(best_score, 2),
            match_type="fuzzy",
        )

    return MatchResult(
        matched=False,
        original_query=clean_query,
        score=round(best_score, 2) if best_candidate else 0.0,
    )


async def match_candidates_batch(
    dept_id: int,
    stage: int,
    course: int,
    candidates: List[Any],
    threshold: float = 0.75,
    db_path: Optional[str] = None,
) -> Tuple[List[Any], Dict[str, MatchResult]]:
    """
    مطابقة حزمة من العناصر المرشحة وتحديث أسماء ومعرفات المواد (subject_id)
    تلقائياً دون خلق مواد مكررة أو مشوهة.
    """
    match_cache: Dict[str, MatchResult] = {}
    resolved_candidates: List[Any] = []

    for c in candidates:
        raw_name = getattr(c, "subject_name", "").strip()
        if not raw_name and hasattr(c, "title"):
            raw_name = getattr(c, "title", "").strip()

        if raw_name not in match_cache:
            match_cache[raw_name] = await find_best_subject_match(
                dept_id=dept_id,
                stage=stage,
                course=course,
                query_name=raw_name,
                threshold=threshold,
                db_path=db_path,
            )

        match_info = match_cache[raw_name]

        if match_info.matched:
            if match_info.subject_name:
                setattr(c, "subject_name", match_info.subject_name)
            if match_info.subject_id and hasattr(c, "subject_id"):
                setattr(c, "subject_id", match_info.subject_id)
        else:
            # تنظيف اسم المادة في حال إنشائها كمادة جديدة لمنع شوائب الإيموجي والقسم
            cleaned_fallback = clean_raw_subject_query(raw_name)
            if cleaned_fallback:
                setattr(c, "subject_name", cleaned_fallback)

        resolved_candidates.append(c)

    return resolved_candidates, match_cache