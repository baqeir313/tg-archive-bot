import html
import os
import shutil
import json
import logging
from datetime import datetime
from typing import Any

from config import config
from database.db import get_db

logger = logging.getLogger(__name__)


async def create_database_backup(db_path: str, destination_dir: str = "backups") -> str | None:
    try:
        if not os.path.exists(db_path):
            return None

        os.makedirs(destination_dir, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_filename = f"college_archive_backup_{timestamp}.db"
        backup_path = os.path.join(destination_dir, backup_filename)

        async with get_db(db_path) as conn:
            await conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")

        shutil.copy2(db_path, backup_path)
        return backup_path
    except Exception as e:
        logger.error("Failed to create database backup: %s", e)
        return None


async def cleanup_orphaned_records(db_path: str) -> dict[str, int]:
    result = {
        "orphaned_lectures": 0,
        "orphaned_subjects": 0,
        "orphaned_templates": 0,
    }

    try:
        async with get_db(db_path) as conn:
            cur_lect = await conn.execute(
                """
                DELETE FROM lectures 
                WHERE subject_id NOT IN (SELECT id FROM subjects);
                """
            )
            result["orphaned_lectures"] = cur_lect.rowcount

            cur_subj = await conn.execute(
                """
                DELETE FROM subjects 
                WHERE department_id NOT IN (SELECT id FROM departments);
                """
            )
            result["orphaned_subjects"] = cur_subj.rowcount

            cur_tmpl_sub = await conn.execute(
                """
                DELETE FROM format_templates 
                WHERE target_type IN ('subject', 'caption_subject') 
                  AND target_id != 0 
                  AND target_id NOT IN (SELECT id FROM subjects);
                """
            )
            cur_tmpl_dept = await conn.execute(
                """
                DELETE FROM format_templates 
                WHERE target_type IN ('department', 'caption_department') 
                  AND target_id != 0 
                  AND target_id NOT IN (SELECT id FROM departments);
                """
            )
            result["orphaned_templates"] = cur_tmpl_sub.rowcount + cur_tmpl_dept.rowcount

            await conn.commit()
    except Exception as e:
        logger.error("Error cleaning up orphaned records: %s", e)

    return result


async def export_subject_archive(db_path: str, subject_id: int) -> dict[str, Any] | None:
    try:
        async with get_db(db_path) as conn:
            async with conn.execute(
                """
                SELECT s.id, s.name, s.academic_year, s.course, s.index_message_id,
                       d.id AS department_id, d.name AS department_name
                FROM subjects s
                JOIN departments d ON s.department_id = d.id
                WHERE s.id = ?;
                """,
                (subject_id,),
            ) as cur:
                subj_row = await cur.fetchone()
                if not subj_row:
                    return None
                subject_data = dict(subj_row)

            async with conn.execute(
                """
                SELECT id, content_kind, item_number, title, post_url, content_type, message_id, created_at
                FROM lectures
                WHERE subject_id = ?
                ORDER BY 
                    CASE content_kind 
                        WHEN 'guide' THEN 1 
                        WHEN 'lecture' THEN 2 
                        WHEN 'lab' THEN 3 
                        WHEN 'summary' THEN 4 
                        ELSE 5 
                    END,
                    item_number ASC;
                """,
                (subject_id,),
            ) as cur:
                lectures = [dict(r) for r in await cur.fetchall()]

            subject_data["items_count"] = len(lectures)
            subject_data["lectures"] = lectures
            return subject_data
    except Exception as e:
        logger.error("Error exporting subject archive: %s", e)
        return None


async def export_department_archive(db_path: str, department_id: int) -> dict[str, Any] | None:
    try:
        async with get_db(db_path) as conn:
            async with conn.execute(
                "SELECT id, name, index_message_id FROM departments WHERE id = ?;",
                (department_id,),
            ) as cur:
                dept_row = await cur.fetchone()
                if not dept_row:
                    return None
                dept_data = dict(dept_row)

            async with conn.execute(
                """
                SELECT id, name, academic_year, course, index_message_id
                FROM subjects
                WHERE department_id = ?
                ORDER BY academic_year ASC, course ASC, id ASC;
                """,
                (department_id,),
            ) as cur:
                subjects = [dict(r) for r in await cur.fetchall()]

            dept_data["stages"] = {1: {1: [], 2: []}, 2: {1: [], 2: []}, 3: {1: [], 2: []}, 4: {1: [], 2: []}}
            total_items = 0

            for s in subjects:
                sub_id = s["id"]
                year = s.get("academic_year", 1)
                course = s.get("course", 1)

                async with conn.execute(
                    """
                    SELECT id, content_kind, item_number, title, post_url, content_type
                    FROM lectures
                    WHERE subject_id = ?
                    ORDER BY item_number ASC;
                    """,
                    (sub_id,),
                ) as cur:
                    items = [dict(r) for r in await cur.fetchall()]

                s["items"] = items
                s["items_count"] = len(items)
                total_items += len(items)

                if year in dept_data["stages"] and course in dept_data["stages"][year]:
                    dept_data["stages"][year][course].append(s)

            dept_data["total_subjects"] = len(subjects)
            dept_data["total_lectures"] = total_items
            return dept_data
    except Exception as e:
        logger.error("Error exporting department archive: %s", e)
        return None


async def generate_archive_manifest(db_path: str) -> str:
    try:
        async with get_db(db_path) as conn:
            async with conn.execute("SELECT COUNT(*) AS total FROM departments;") as cur:
                total_depts = (await cur.fetchone())["total"]

            async with conn.execute("SELECT COUNT(*) AS total FROM subjects;") as cur:
                total_subjs = (await cur.fetchone())["total"]

            async with conn.execute("SELECT COUNT(*) AS total FROM lectures;") as cur:
                total_lects = (await cur.fetchone())["total"]

            async with conn.execute(
                """
                SELECT content_kind, COUNT(*) AS count
                FROM lectures
                GROUP BY content_kind;
                """
            ) as cur:
                kinds_breakdown = {r["content_kind"]: r["count"] for r in await cur.fetchall()}

            async with conn.execute(
                """
                SELECT d.name, COUNT(DISTINCT s.id) AS subjects_count, COUNT(l.id) AS lectures_count
                FROM departments d
                LEFT JOIN subjects s ON d.id = s.department_id
                LEFT JOIN lectures l ON s.id = l.subject_id
                GROUP BY d.id;
                """
            ) as cur:
                depts_breakdown = [dict(r) for r in await cur.fetchall()]

        lines = [
            "📑 <b>بيان ومطابقة الأرشيف الأكاديمي الشامل:</b>",
            "━━━━━━━━━━━━━━━━━━━━━",
            f"• إجمالي الأقسام: <b>{total_depts}</b>",
            f"• إجمالي المواد الدراسية: <b>{total_subjs}</b>",
            f"• إجمالي الملفات والروابط: <b>{total_lects}</b>",
            "━━━━━━━━━━━━━━━━━━━━━",
            "📊 <b>توزيع الملفات حسب النوع:</b>",
            f"• محاضرات نظرية (Lecture): <b>{kinds_breakdown.get('lecture', 0)}</b>",
            f"• مختبرات عملية (Lab): <b>{kinds_breakdown.get('lab', 0)}</b>",
            f"• أدلة ومناهج (Guide): <b>{kinds_breakdown.get('guide', 0)}</b>",
            f"• ملخصات دراسية (Summary): <b>{kinds_breakdown.get('summary', 0)}</b>",
            "━━━━━━━━━━━━━━━━━━━━━",
            "🏛️ <b>بيانات الأقسام الأكاديمية:</b>",
        ]

        for d in depts_breakdown:
            lines.append(f"• <b>{html.escape(str(d['name']))}</b>: {d['subjects_count']} مادة | {d['lectures_count']} ملف")

        return "\n".join(lines)
    except Exception as e:
        logger.error("Error generating archive manifest: %s", e)
        return "⚠️ تعذر استخراج تقرير الأرشيف."


async def optimize_database(db_path: str) -> bool:
    try:
        async with get_db(db_path) as conn:
            await conn.execute("ANALYZE;")
            await conn.execute("VACUUM;")
        return True
    except Exception as e:
        logger.error("Error optimizing database: %s", e)
        return False