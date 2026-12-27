"""Comprehensive offline tests for exam summaries migration, college isolation,
publisher attribution, multi-file MediaGroup lifecycle, and dual-mode lecture replacement.

All database operations run exclusively against temporary copies of data/library.db
inside tempfile.TemporaryDirectory(). Telegram calls are fully mocked.
"""

import os
import re
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("BOT_TOKEN", "123456:ABCDEF_test_only_token")
os.environ.setdefault("MAIN_CHANNEL_ID", "-1001111111111")
os.environ.setdefault("INDEX_CHANNEL_ID", "-1002222222222")

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import DeleteMessage, EditMessageCaption
from aiogram.types import InputMediaDocument

from bot.keyboards.student import subjects_keyboard
from bot.services import exam_hub as hub_svc
from bot.services import index_renderer, lecture_services
from config import config
from database import db, exam_hub as hub_db, stats as stats_db, student_catalog as catalog
from database.migrations import migrate_schema

REPO_ROOT = Path(__file__).resolve().parent.parent
LIVE_DB_PATH = REPO_ROOT / "data" / "library.db"

MAIN_CH = "-1001111111111"
LIB_CH = "-1002222222222"


def _copy_live_db(tmp_dir: str, name: str = "library_copy.db") -> str:
    dst = Path(tmp_dir) / name
    shutil.copy2(LIVE_DB_PATH, dst)
    return str(dst)


def _sqlite_row_counts(db_path: str, tables: tuple[str, ...]) -> dict[str, int]:
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        return {t: int(cur.execute(f"SELECT COUNT(*) FROM {t};").fetchone()[0]) for t in tables}
    finally:
        conn.close()


def _make_mock_bot() -> AsyncMock:
    """Create a mocked aiogram Bot with incrementing message IDs per channel."""
    bot = AsyncMock()
    counters: dict[str, int] = {LIB_CH: 5000, MAIN_CH: 9000}

    def _next_mid(chat_id: str | int) -> int:
        key = str(chat_id)
        counters[key] = counters.get(key, 7000) + 1
        return counters[key]

    def _chat_ns(chat_id: str | int):
        s = str(chat_id)
        cid: int | str = int(s) if (s.startswith("-") and s[1:].isdigit()) or s.isdigit() else s
        return SimpleNamespace(id=cid)

    async def _send_document(chat_id, document, caption=None, parse_mode=None, **kwargs):
        mid = _next_mid(chat_id)
        return SimpleNamespace(message_id=mid, chat=_chat_ns(chat_id), media_group_id=None)

    async def _send_media_group(chat_id, media, **kwargs):
        mgid = f"mg_{_next_mid(chat_id)}"
        sent = []
        for _item in media:
            mid = _next_mid(chat_id)
            sent.append(
                SimpleNamespace(
                    message_id=mid,
                    chat=_chat_ns(chat_id),
                    media_group_id=mgid,
                )
            )
        return sent

    async def _send_message(chat_id, text=None, **kwargs):
        mid = _next_mid(chat_id)
        return SimpleNamespace(message_id=mid, chat=_chat_ns(chat_id))

    async def _edit_message_media(chat_id, message_id, media, **kwargs):
        return SimpleNamespace(message_id=int(message_id), chat=_chat_ns(chat_id))

    async def _edit_message_caption(chat_id, message_id, caption=None, parse_mode=None, **kwargs):
        return SimpleNamespace(message_id=int(message_id), chat=_chat_ns(chat_id))

    async def _edit_message_text(chat_id, message_id, text=None, **kwargs):
        return SimpleNamespace(message_id=int(message_id), chat=_chat_ns(chat_id))

    async def _delete_message(chat_id, message_id, **kwargs):
        return True

    async def _unpin_chat_message(chat_id, message_id, **kwargs):
        return True

    bot.send_document.side_effect = _send_document
    bot.send_media_group.side_effect = _send_media_group
    bot.send_message.side_effect = _send_message
    bot.edit_message_media.side_effect = _edit_message_media
    bot.edit_message_caption.side_effect = _edit_message_caption
    bot.edit_message_text.side_effect = _edit_message_text
    bot.delete_message.side_effect = _delete_message
    bot.unpin_chat_message.side_effect = _unpin_chat_message
    return bot


class TestExamSummariesAndReplace(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.assertTrue(LIVE_DB_PATH.exists(), f"Missing live DB at {LIVE_DB_PATH}")
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_db = _copy_live_db(self.tmp.name)
        self.patches = [
            patch.object(config, "database_path", self.tmp_db),
            patch.object(config, "main_channel_id", MAIN_CH),
            patch.object(config, "index_channel_id", LIB_CH),
            patch.object(config, "main_channel_username", "test_main_ch"),
            patch.object(config, "index_channel_username", "test_lib_ch"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    async def _run_full_migration(self, db_path: str) -> None:
        await db.init_db(db_path)
        ok = await migrate_schema(db_path)
        self.assertTrue(ok, "migrate_schema returned False")
        await hub_db.init_exam_hub_schema(db_path, force=True)

    # ------------------------------------------------------------------
    # Test 1 — Live DB Copy Migration Integrity, FK Safety & Idempotency
    # ------------------------------------------------------------------
    async def test_1_live_db_copy_migration_integrity_and_idempotency(self):
        tracked_tables = (
            "departments",
            "subjects",
            "lectures",
            "exam_bundles",
            "exam_summaries",
            "bot_users",
            "admin_actions",
            "student_profiles",
        )
        before_counts = _sqlite_row_counts(self.tmp_db, tracked_tables)
        self.assertEqual(before_counts["exam_summaries"], 32)
        self.assertEqual(before_counts["exam_bundles"], 2)
        self.assertEqual(before_counts["lectures"], 875)
        self.assertEqual(before_counts["subjects"], 121)

        # Run full migration chain TWICE to verify idempotency
        await self._run_full_migration(self.tmp_db)
        await self._run_full_migration(self.tmp_db)

        after_counts = _sqlite_row_counts(self.tmp_db, tracked_tables)
        self.assertEqual(after_counts, before_counts)

        conn = sqlite3.connect(self.tmp_db)
        conn.row_factory = sqlite3.Row
        try:
            integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]
            self.assertEqual(integrity, "ok")

            fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
            self.assertEqual(fk_violations, [])

            # Check exam_summary_files FK DDL
            esf_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='exam_summary_files';"
            ).fetchone()
            self.assertIsNotNone(esf_row)
            esf_sql = str(esf_row["sql"])
            self.assertRegex(esf_sql, re.compile(r"REFERENCES\s+[\"`\[]?exam_summaries[\"`\]]?\s*\(\s*id\s*\)", re.I))
            self.assertNotIn("exam_summaries_old", esf_sql.lower())
            self.assertNotIn("exam_summaries_new", esf_sql.lower())

            # Ensure no leftover temporary tables
            bad_tables = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('exam_summaries_old', 'exam_summaries_new');"
            ).fetchall()
            self.assertEqual(bad_tables, [])

            # Ensure exam_summaries DDL has no hard UNIQUE(bundle_id, subject_id, branch)
            es_sql = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='exam_summaries';"
                ).fetchone()["sql"]
            )
            self.assertIsNone(
                re.search(r"UNIQUE\s*\(\s*bundle_id\s*,\s*subject_id\s*,\s*branch\s*\)", es_sql, re.I)
            )

            # Verify all 32 legacy summaries have expected backfilled columns
            legacy_rows = conn.execute(
                """
                SELECT es.id, es.publisher_name, es.first_message_id, es.caption_message_id,
                       es.college_scope, d.name AS dept_name
                FROM exam_summaries es
                LEFT JOIN subjects s ON s.id = es.subject_id
                LEFT JOIN departments d ON d.id = s.department_id;
                """
            ).fetchall()
            self.assertEqual(len(legacy_rows), 32)
            for row in legacy_rows:
                self.assertIsNone(row["publisher_name"])
                self.assertGreater(int(row["first_message_id"]), 0)
                self.assertGreater(int(row["caption_message_id"]), 0)
                self.assertTrue(row["college_scope"])
                expected_scope = hub_db.get_college_for_department(str(row["dept_name"] or ""))
                self.assertEqual(row["college_scope"], expected_scope)

            # Verify admin_preferences summary scope columns exist
            ap_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(admin_preferences);").fetchall()
            }
            for col in (
                "last_college_scope",
                "last_summary_dept_id",
                "last_summary_year",
                "last_summary_course",
            ):
                self.assertIn(col, ap_cols)
        finally:
            conn.close()

        # Verify exam_bundles accepts 'quiz' and 'review'
        quiz_bundle = await hub_db.get_or_create_bundle(self.tmp_db, "ai", 2, 1, "quiz")
        review_bundle = await hub_db.get_or_create_bundle(self.tmp_db, "excellence", 2, 1, "review")
        self.assertEqual(quiz_bundle["exam_type"], "quiz")
        self.assertEqual(review_bundle["exam_type"], "review")

        # Verify multiple summaries allowed for the same (bundle_id, subject_id, branch)
        ai_subjects = await hub_db.get_scope_subjects(self.tmp_db, 6, 2, 1, college_scope="ai")
        self.assertTrue(ai_subjects)
        sid = int(ai_subjects[0]["id"])
        id1 = await hub_db.insert_exam_summary(
            self.tmp_db,
            bundle_id=4,
            subject_id=sid,
            branch="theory",
            title="ملخص إضافي أول",
            post_url="https://t.me/test_main_ch/7001",
            channel_id=LIB_CH,
            message_id=7001,
            main_message_id=7001,
        )
        id2 = await hub_db.insert_exam_summary(
            self.tmp_db,
            bundle_id=4,
            subject_id=sid,
            branch="theory",
            title="ملخص إضافي ثاني",
            post_url="https://t.me/test_main_ch/7002",
            channel_id=LIB_CH,
            message_id=7002,
            main_message_id=7002,
        )
        self.assertNotEqual(id1, id2)

        # Verify admin summary scope round-trips without disturbing existing prefs
        test_admin_id = 8419770711
        await stats_db.save_admin_preferences(self.tmp_db, test_admin_id, 2, [1, 2], 2)
        await stats_db.save_admin_summary_scope(self.tmp_db, test_admin_id, "ai", 6, 2, 1)
        prefs = await stats_db.get_admin_preferences(self.tmp_db, test_admin_id)
        scope = await stats_db.get_admin_summary_scope(self.tmp_db, test_admin_id)
        self.assertEqual(prefs, {"department_id": 2, "selected_stages": [1, 2], "current_course": 2})
        self.assertEqual(
            scope,
            {"college_scope": "ai", "department_id": 6, "academic_year": 2, "course": 1},
        )

    # ------------------------------------------------------------------
    # Test 2 — College Isolation & Zero-Empty-State
    # ------------------------------------------------------------------
    async def test_2_college_isolation_and_zero_empty_state(self):
        await self._run_full_migration(self.tmp_db)

        # Unified bank post isolation
        published = await hub_db.get_all_published_bundles(self.tmp_db)
        post = hub_svc.render_unified_bank_post(published)
        self.assertIn("كلية التميز", post)
        self.assertIn("كلية الذكاء الاصطناعي", post)
        self.assertNotIn("1676", post)
        self.assertNotIn("مغلق", post)
        self.assertNotIn("المرحلة الثالثة", post)
        self.assertNotIn("المرحلة الرابعة", post)

        ex_part, ai_part = post.split("كلية الذكاء الاصطناعي", 1)
        self.assertNotIn("المرحلة الأولى", ai_part)
        for code in ("1491", "1493", "1495", "1497"):
            self.assertNotIn(code, ai_part)
            self.assertIn(code, ex_part)

        # Explicit published (excellence, 1, 1, 'mid') bundle overrides fallback 1491
        ex_y1_bundle = await hub_db.get_or_create_bundle(self.tmp_db, "excellence", 1, 1, "mid")
        override_url = "https://t.me/ex_roll/9999"
        async with hub_db.get_db(self.tmp_db) as conn:
            await conn.execute(
                "UPDATE exam_bundles SET post_url = ?, schedule_message_id = 9999 WHERE id = ?;",
                (override_url, int(ex_y1_bundle["id"])),
            )
            await conn.commit()
        ex_subjs = await hub_db.get_scope_subjects(self.tmp_db, None, 1, 1, college_scope="excellence")
        self.assertTrue(ex_subjs)
        await hub_db.insert_exam_summary(
            self.tmp_db,
            bundle_id=int(ex_y1_bundle["id"]),
            subject_id=int(ex_subjs[0]["id"]),
            branch="theory",
            title="ملخص تجريبي",
            post_url="https://t.me/ex_roll/9998",
            channel_id=LIB_CH,
            message_id=9998,
            main_message_id=9998,
        )
        post_override = hub_svc.render_unified_bank_post(await hub_db.get_all_published_bundles(self.tmp_db))
        ex_override_part, ai_override_part = post_override.split("كلية الذكاء الاصطناعي", 1)
        self.assertIn("9999", ex_override_part)
        self.assertNotIn("1491", ex_override_part)
        self.assertNotIn("9999", ai_override_part)

        # Strict bundle isolation for same year/course/exam_type across colleges
        b_ai = await hub_db.get_or_create_bundle(self.tmp_db, "ai", 2, 1, "mid")
        b_ex = await hub_db.get_or_create_bundle(self.tmp_db, "excellence", 2, 1, "mid")
        self.assertEqual(int(b_ai["id"]), 4)
        self.assertEqual(int(b_ex["id"]), 5)
        self.assertNotEqual(int(b_ai["id"]), int(b_ex["id"]))

        # Student catalog Zero-Empty-State
        self.assertEqual(await catalog.get_exam_years(self.tmp_db, "ai"), [2])
        self.assertEqual(await catalog.get_exam_types(self.tmp_db, "ai", 1), [])
        self.assertFalse(await catalog.has_published_exam_summaries(self.tmp_db, 6, 1))
        self.assertTrue(await catalog.has_published_exam_summaries(self.tmp_db, 6, 2))

        # subjects_keyboard hides/shows button based on has_exam_summaries
        kb_hidden = subjects_keyboard([], dept_id=6, stage=1, course=1, has_exam_summaries=False)
        kb_shown = subjects_keyboard([], dept_id=6, stage=2, course=1, has_exam_summaries=True)
        texts_hidden = [btn.text for row in kb_hidden.inline_keyboard for btn in row]
        texts_shown = [btn.text for row in kb_shown.inline_keyboard for btn in row]
        self.assertNotIn("📝 ملخصات الامتحانات", texts_hidden)
        self.assertIn("📝 ملخصات الامتحانات", texts_shown)

        # Multiple summaries for same (subject_id, branch) rendered cleanly without overwriting
        ai_y2_subjs = await hub_db.get_scope_subjects(self.tmp_db, 6, 2, 1, college_scope="ai")
        dup_subj_id = int(ai_y2_subjs[0]["id"])
        u1 = "https://t.me/test_main_ch/8101"
        u2 = "https://t.me/test_main_ch/8102"
        # Use a fresh bundle so we inspect exactly these 2 summaries cleanly
        dup_bundle = await hub_db.get_or_create_bundle(self.tmp_db, "ai", 2, 1, "quiz")
        await hub_db.insert_exam_summary(
            self.tmp_db,
            bundle_id=int(dup_bundle["id"]),
            subject_id=dup_subj_id,
            branch="theory",
            title="ملخص أول",
            post_url=u1,
            channel_id=LIB_CH,
            message_id=8101,
            main_message_id=8101,
        )
        await hub_db.insert_exam_summary(
            self.tmp_db,
            bundle_id=int(dup_bundle["id"]),
            subject_id=dup_subj_id,
            branch="theory",
            title="ملخص ثاني",
            post_url=u2,
            channel_id=LIB_CH,
            message_id=8102,
            main_message_id=8102,
        )
        structured = await hub_db.get_bundle_structured_data(self.tmp_db, int(dup_bundle["id"]))
        found_branches = [
            br
            for d in structured
            for s in d["subjects"]
            if int(s["subject_id"]) == dup_subj_id
            for br in s["branches"]
            if br["branch"] == "theory"
        ]
        self.assertEqual(len(found_branches), 2)
        rendered_bundle = hub_svc.render_bundle_structured_post(dup_bundle, structured)
        self.assertIn(u1, rendered_bundle)
        self.assertIn(u2, rendered_bundle)

        # Non-destructive cross-college cleanup
        before_es_count = _sqlite_row_counts(self.tmp_db, ("exam_summaries",))["exam_summaries"]
        misassigned_id = await hub_db.insert_exam_summary(
            self.tmp_db,
            bundle_id=5,  # Excellence bundle
            subject_id=dup_subj_id,  # AI dept 6 subject
            branch="theory",
            title="ملخص منقول بالخطأ",
            post_url="https://t.me/test_main_ch/8200",
            channel_id=LIB_CH,
            message_id=8200,
            main_message_id=8200,
            college_scope="excellence",
        )
        await hub_db.init_exam_hub_schema(self.tmp_db, force=True)
        after_es_count = _sqlite_row_counts(self.tmp_db, ("exam_summaries",))["exam_summaries"]
        self.assertEqual(after_es_count, before_es_count + 1)
        moved = await hub_db.get_exam_summary_by_id(self.tmp_db, misassigned_id)
        self.assertIsNotNone(moved)
        self.assertEqual(int(moved["bundle_id"]), 4)
        self.assertEqual(moved["college_scope"], "ai")
        self.assertEqual(moved["bundle_scope_mode"], "ai")

    # ------------------------------------------------------------------
    # Test 3 — Publisher Name-Only Attribution (Summaries ONLY)
    # ------------------------------------------------------------------
    async def test_3_publisher_name_only_attribution(self):
        # Sanitization checks
        self.assertIsNone(hub_svc.sanitize_publisher_name(None))
        self.assertIsNone(hub_svc.sanitize_publisher_name(""))
        self.assertIsNone(hub_svc.sanitize_publisher_name("   \u200b\u200f\u2800\ufeff  "))
        self.assertIsNone(hub_svc.sanitize_publisher_name("@only_handle https://t.me/foo t.me/bar tg://user?id=99"))

        dirty = "\u200bأحمد\u200f  @ahmad   \u2800https://t.me/foo  t.me/bar  tg://user?id=123  علي@سالم\x07\ufeff"
        cleaned = hub_svc.sanitize_publisher_name(dirty)
        self.assertIsNotNone(cleaned)
        self.assertNotIn("@", cleaned)
        self.assertNotIn("t.me/", cleaned.lower())
        self.assertNotIn("tg://", cleaned.lower())
        for ch in ("\u200b", "\u200f", "\u2800", "\ufeff", "\x07"):
            self.assertNotIn(ch, cleaned)
        self.assertEqual(cleaned, "أحمد علي سالم")

        long_name = "أ" * 120
        self.assertLessEqual(len(hub_svc.sanitize_publisher_name(long_name)), 60)

        # Caption rendering: None / empty / invisible-only must be byte-for-byte identical
        bundle = {
            "scope_mode": "ai",
            "academic_year": 2,
            "course": 1,
            "exam_type": "mid",
            "post_url": "https://t.me/ex_roll/1691",
        }
        subject = {"name": "هياكل البيانات", "department_name": "البيانات الضخمة"}
        base_cap = hub_svc.render_exam_summary_caption_v2(bundle, subject, branch="theory")
        self.assertNotIn("نُشر بواسطة", base_cap)
        for empty_pub in (None, "", "\u2800  \u200b"):
            self.assertEqual(
                hub_svc.render_exam_summary_caption_v2(
                    bundle, subject, branch="theory", publisher_name=empty_pub
                ),
                base_cap,
            )

        # Caption with dirty publisher name escapes HTML and strips handles/links
        pub_cap = hub_svc.render_exam_summary_caption_v2(
            bundle,
            subject,
            branch="theory",
            publisher_name="أحمد <script> @ahmad https://t.me/ahmad tg://user?id=5",
        )
        pub_lines = [line for line in pub_cap.splitlines() if "نُشر بواسطة" in line]
        self.assertEqual(len(pub_lines), 1)
        pub_line = pub_lines[0]
        self.assertIn("✍️ نُشر بواسطة: <b>", pub_line)
        self.assertIn("&lt;script&gt;", pub_line)
        self.assertNotIn("<script>", pub_line)
        self.assertNotIn("@", pub_line)
        self.assertNotIn("t.me/", pub_line.lower())
        self.assertNotIn("tg://", pub_line.lower())

        # edit_summary_caption_and_sync preserves publisher_name when omitted, clears when None
        await self._run_full_migration(self.tmp_db)
        ai_subj = (await hub_db.get_scope_subjects(self.tmp_db, 6, 2, 1, college_scope="ai"))[0]
        sid = await hub_db.insert_exam_summary(
            self.tmp_db,
            bundle_id=4,
            subject_id=int(ai_subj["id"]),
            branch="theory",
            title="عنوان أول",
            post_url=f"https://t.me/test_main_ch/9100",
            channel_id=LIB_CH,
            message_id=5100,
            main_message_id=9100,
            first_message_id=9100,
            caption_message_id=9102,
            lib_first_message_id=5100,
            lib_caption_message_id=5102,
            publisher_name="أحمد علي",
        )
        bot = _make_mock_bot()
        await hub_svc.edit_summary_caption_and_sync(bot, self.tmp_db, sid, new_title="عنوان محدث")
        rec_after_title = await hub_db.get_exam_summary_by_id(self.tmp_db, sid)
        self.assertEqual(rec_after_title["title"], "عنوان محدث")
        self.assertEqual(rec_after_title["publisher_name"], "أحمد علي")

        await hub_svc.edit_summary_caption_and_sync(bot, self.tmp_db, sid, publisher_name=None)
        rec_after_clear = await hub_db.get_exam_summary_by_id(self.tmp_db, sid)
        self.assertIsNone(rec_after_clear["publisher_name"])

        # Regular lecture caption NEVER includes "نُشر بواسطة"
        lect_cap = index_renderer.render_lecture_caption(
            subject_name="هياكل البيانات",
            content_kind="lecture",
            item_number=1,
            dept_name="البيانات الضخمة",
            item_title="مقدمة",
            publisher_name="أحمد",
        )
        self.assertNotIn("نُشر بواسطة", lect_cap)

    # ------------------------------------------------------------------
    # Test 4 — Multi-File Summaries (MediaGroup), Guards & Lifecycle
    # ------------------------------------------------------------------
    async def test_4_multifile_mediagroup_guards_and_lifecycle(self):
        await self._run_full_migration(self.tmp_db)
        ai_subj = (await hub_db.get_scope_subjects(self.tmp_db, 6, 2, 1, college_scope="ai"))[0]
        subject_id = int(ai_subj["id"])
        bot = _make_mock_bot()

        # 1 file -> send_document ONLY, NOT send_media_group
        res_single = await hub_svc.publish_summary_album(
            bot,
            self.tmp_db,
            bundle_id=4,
            subject_id=subject_id,
            files=[{"file_id": "doc_single_1", "content_type": "document", "file_name": "s1.pdf"}],
            title="ملخص ملف واحد",
            publisher_name="سارة",
            sync_posts=False,
        )
        self.assertEqual(res_single.added, 1)
        self.assertEqual(bot.send_document.call_count, 2)  # library + main dual-channel
        self.assertEqual(bot.send_media_group.call_count, 0)
        single_cap = bot.send_document.call_args_list[0].kwargs["caption"]
        self.assertLessEqual(len(single_cap), 1024)
        self.assertEqual(bot.send_document.call_args_list[0].kwargs["parse_mode"], "HTML")
        self.assertIn("سارة", single_cap)

        # Reject mixed photo + document and > 10 files
        with self.assertRaises(ValueError):
            await hub_svc.publish_summary_album(
                bot,
                self.tmp_db,
                bundle_id=4,
                subject_id=subject_id,
                files=[
                    {"file_id": "d1", "content_type": "document"},
                    {"file_id": "p1", "content_type": "photo"},
                ],
                sync_posts=False,
            )
        with self.assertRaises(ValueError):
            await hub_svc.publish_summary_album(
                bot,
                self.tmp_db,
                bundle_id=4,
                subject_id=subject_id,
                files=[{"file_id": f"d{i}", "content_type": "document"} for i in range(11)],
                sync_posts=False,
            )

        # 3 Document files -> send_media_group with caption ONLY on index 2
        bot.send_document.reset_mock()
        bot.send_media_group.reset_mock()
        files_3 = [
            {"file_id": "doc_a", "content_type": "document", "file_name": "a.pdf"},
            {"file_id": "doc_b", "content_type": "document", "file_name": "b.pdf"},
            {"file_id": "doc_c", "content_type": "document", "file_name": "c.pdf"},
        ]
        res_album = await hub_svc.publish_summary_album(
            bot,
            self.tmp_db,
            bundle_id=4,
            subject_id=subject_id,
            files=files_3,
            title="ألبوم 3 ملفات",
            publisher_name="محمد حسن",
            sync_posts=False,
        )
        sid = res_album.summary_id
        self.assertEqual(bot.send_document.call_count, 0)
        self.assertEqual(bot.send_media_group.call_count, 2)  # dual-channel
        for call in bot.send_media_group.call_args_list:
            media = call.kwargs["media"]
            self.assertEqual(len(media), 3)
            self.assertTrue(all(isinstance(m, InputMediaDocument) for m in media))
            self.assertIsNone(media[0].caption)
            self.assertIsNone(media[1].caption)
            self.assertIsNotNone(media[2].caption)
            self.assertIn("محمد حسن", media[2].caption)
            self.assertEqual(media[2].parse_mode, "HTML")

        stored_files = await hub_db.get_summary_files(self.tmp_db, sid)
        self.assertEqual([f["position"] for f in stored_files], [1, 2, 3])
        rec = await hub_db.get_exam_summary_by_id(self.tmp_db, sid)
        self.assertEqual(int(rec["first_message_id"]), int(stored_files[0]["main_message_id"]))
        self.assertEqual(int(rec["caption_message_id"]), int(stored_files[2]["main_message_id"]))
        self.assertIn(f"/{rec['first_message_id']}", rec["post_url"])
        self.assertEqual(int(rec["lib_first_message_id"]), int(stored_files[0]["message_id"]))
        self.assertEqual(int(rec["lib_caption_message_id"]), int(stored_files[2]["message_id"]))

        # edit_summary_caption_and_sync targets caption_message_id & lib_caption_message_id
        # (and may also sync the bundle's schedule message)
        bot.edit_message_caption.reset_mock()
        await hub_svc.edit_summary_caption_and_sync(bot, self.tmp_db, sid, new_title="عنوان ألبوم جديد")
        edited_targets = {
            (str(c.kwargs["chat_id"]), int(c.kwargs["message_id"]))
            for c in bot.edit_message_caption.call_args_list
        }
        summary_ch_targets = {
            (ch, mid) for (ch, mid) in edited_targets if ch in (MAIN_CH, LIB_CH)
        }
        self.assertEqual(
            summary_ch_targets,
            {
                (MAIN_CH, int(rec["caption_message_id"])),
                (LIB_CH, int(rec["lib_caption_message_id"])),
            },
        )

        # Smart replace: same count (3 -> 3) uses edit_message_media & preserves first_message_id/post_url
        old_first_mid = int(rec["first_message_id"])
        old_url = str(rec["post_url"])
        bot.edit_message_media.reset_mock()
        bot.send_media_group.reset_mock()
        res_inplace = await hub_svc.publish_summary_album(
            bot,
            self.tmp_db,
            bundle_id=4,
            subject_id=subject_id,
            files=[
                {"file_id": "doc_a2", "content_type": "document", "file_name": "a2.pdf"},
                {"file_id": "doc_b2", "content_type": "document", "file_name": "b2.pdf"},
                {"file_id": "doc_c2", "content_type": "document", "file_name": "c2.pdf"},
            ],
            replace_summary_id=sid,
            sync_posts=False,
        )
        self.assertTrue(res_inplace.replaced_in_place)
        self.assertEqual(bot.send_media_group.call_count, 0)
        self.assertEqual(bot.edit_message_media.call_count, 6)  # 3 files * 2 channels
        for idx, slot_calls in enumerate(
            [bot.edit_message_media.call_args_list[i:i + 2] for i in range(0, 6, 2)]
        ):
            for c in slot_calls:
                if idx < 2:
                    self.assertIsNone(c.kwargs["media"].caption)
                else:
                    self.assertIsNotNone(c.kwargs["media"].caption)
        rec_after_inplace = await hub_db.get_exam_summary_by_id(self.tmp_db, sid)
        self.assertEqual(int(rec_after_inplace["first_message_id"]), old_first_mid)
        self.assertEqual(rec_after_inplace["post_url"], old_url)

        # Smart replace: changed count (3 -> 2) deletes all 3 old album messages per channel & reposts 2-file group
        old_expected_del = {
            (str(f["channel_id"]), int(f["message_id"])) for f in stored_files
        } | {
            (str(f["main_channel_id"]), int(f["main_message_id"])) for f in stored_files
        }
        bot.delete_message.reset_mock()
        bot.send_media_group.reset_mock()
        res_repost = await hub_svc.publish_summary_album(
            bot,
            self.tmp_db,
            bundle_id=4,
            subject_id=subject_id,
            files=[
                {"file_id": "doc_x1", "content_type": "document", "file_name": "x1.pdf"},
                {"file_id": "doc_x2", "content_type": "document", "file_name": "x2.pdf"},
            ],
            replace_summary_id=sid,
            sync_posts=False,
        )
        self.assertFalse(res_repost.replaced_in_place)
        self.assertEqual(bot.send_media_group.call_count, 2)
        deleted_on_repost = {
            (str(c.kwargs["chat_id"]), int(c.kwargs["message_id"]))
            for c in bot.delete_message.call_args_list
        }
        self.assertTrue(old_expected_del.issubset(deleted_on_repost))
        new_files_2 = await hub_db.get_summary_files(self.tmp_db, sid)
        self.assertEqual(len(new_files_2), 2)

        # delete_summary_and_sync tolerates "message to delete not found" on 2nd album message
        # and still deletes ALL remaining album messages across both channels + DB rows
        all_del_targets = {
            (str(f["channel_id"]), int(f["message_id"])) for f in new_files_2
        } | {
            (str(f["main_channel_id"]), int(f["main_message_id"])) for f in new_files_2
        }
        fail_mid = int(new_files_2[1]["message_id"])
        del_attempts: set[tuple[str, int]] = set()

        async def _flaky_delete(chat_id, message_id, **kwargs):
            del_attempts.add((str(chat_id), int(message_id)))
            if int(message_id) == fail_mid:
                raise TelegramBadRequest(
                    method=DeleteMessage(chat_id=chat_id, message_id=message_id),
                    message="Bad Request: message to delete not found",
                )
            return True

        bot.delete_message.side_effect = _flaky_delete
        deleted_ok = await hub_svc.delete_summary_and_sync(bot, self.tmp_db, sid, sync_after=False)
        self.assertTrue(deleted_ok)
        self.assertEqual(del_attempts, all_del_targets)
        self.assertIsNone(await hub_db.get_exam_summary_by_id(self.tmp_db, sid))
        self.assertEqual(await hub_db.get_summary_files(self.tmp_db, sid), [])

    # ------------------------------------------------------------------
    # Test 5 — Dual-Mode Lecture Replacement (lectures)
    # ------------------------------------------------------------------
    async def test_5_dual_mode_lecture_replacement(self):
        await self._run_full_migration(self.tmp_db)

        conn = sqlite3.connect(self.tmp_db)
        conn.row_factory = sqlite3.Row
        try:
            orig = dict(
                conn.execute(
                    """
                    SELECT * FROM lectures
                    WHERE TRIM(COALESCE(file_id, '')) != ''
                      AND message_id > 0
                      AND TRIM(COALESCE(channel_id, '')) != ''
                    LIMIT 1;
                    """
                ).fetchone()
            )
        finally:
            conn.close()

        lecture_id = int(orig["id"])
        orig_file_id = str(orig["file_id"])
        orig_msg_id = int(orig["message_id"])
        orig_post_url = str(orig["post_url"])
        orig_channel_id = str(orig["channel_id"])

        bot = _make_mock_bot()

        # Mode 1: In-place replacement succeeds
        res_ok = await lecture_services.replace_lecture_in_place(
            bot=bot,
            db_path=self.tmp_db,
            lecture_id=lecture_id,
            new_file_id="new_inplace_doc_fid",
            new_content_type="document",
            admin_id=1001,
            admin_name="Admin",
        )
        self.assertTrue(res_ok.success)
        self.assertEqual(res_ok.message_id, orig_msg_id)
        self.assertEqual(res_ok.post_url, orig_post_url)
        bot.edit_message_media.assert_called()
        media_call = next(
            c
            for c in bot.edit_message_media.call_args_list
            if str(c.kwargs["chat_id"]) == orig_channel_id and int(c.kwargs["message_id"]) == orig_msg_id
        )
        media_obj = media_call.kwargs["media"]
        self.assertIsInstance(media_obj, InputMediaDocument)
        self.assertTrue(media_obj.caption)
        self.assertEqual(media_obj.parse_mode, "HTML")
        self.assertNotIn("نُشر بواسطة", media_obj.caption)

        after_m1 = await db.get_lecture_by_id(self.tmp_db, lecture_id)
        self.assertEqual(after_m1["file_id"], "new_inplace_doc_fid")
        self.assertEqual(after_m1["content_type"], "document")
        self.assertEqual(int(after_m1["message_id"]), orig_msg_id)
        self.assertEqual(after_m1["post_url"], orig_post_url)

        # Mode 1 failure: TelegramBadRequest media type mismatch leaves DB untouched
        async def _fail_edit_media(chat_id, message_id, media, **kwargs):
            raise TelegramBadRequest(
                method=EditMessageCaption(chat_id=chat_id, message_id=message_id),
                message="Bad Request: media type mismatch",
            )

        bot.edit_message_media.side_effect = _fail_edit_media
        res_fail = await lecture_services.replace_lecture_in_place(
            bot=bot,
            db_path=self.tmp_db,
            lecture_id=lecture_id,
            new_file_id="bad_photo_fid",
            new_content_type="photo",
            admin_id=1001,
            admin_name="Admin",
        )
        self.assertFalse(res_fail.success)
        self.assertTrue(res_fail.error_message)
        after_fail = await db.get_lecture_by_id(self.tmp_db, lecture_id)
        self.assertEqual(after_fail["file_id"], "new_inplace_doc_fid")
        self.assertEqual(int(after_fail["message_id"]), orig_msg_id)
        self.assertEqual(after_fail["post_url"], orig_post_url)

        # Mode 2: Delete + repost succeeds even if old message was already deleted
        async def _already_deleted(chat_id, message_id, **kwargs):
            raise TelegramBadRequest(
                method=DeleteMessage(chat_id=chat_id, message_id=message_id),
                message="Bad Request: message to delete not found",
            )

        bot.delete_message.side_effect = _already_deleted
        bot.send_document.reset_mock()
        res_repost = await lecture_services.replace_lecture_delete_repost(
            bot=bot,
            db_path=self.tmp_db,
            lecture_id=lecture_id,
            new_file_id="reposted_doc_fid",
            new_content_type="document",
            admin_id=1001,
            admin_name="Admin",
        )
        self.assertTrue(res_repost.success)
        self.assertNotEqual(res_repost.message_id, orig_msg_id)
        self.assertNotEqual(res_repost.post_url, orig_post_url)
        bot.send_document.assert_called_once()
        bot.delete_message.assert_called()
        after_m2 = await db.get_lecture_by_id(self.tmp_db, lecture_id)
        self.assertEqual(after_m2["file_id"], "reposted_doc_fid")
        self.assertEqual(int(after_m2["message_id"]), int(res_repost.message_id))
        self.assertEqual(after_m2["post_url"], res_repost.post_url)

    async def test_6_manual_bundle_creation_no_collision_and_accurate_preview(self) -> None:
        from aiogram.fsm.context import FSMContext
        from aiogram.fsm.storage.base import StorageKey
        from aiogram.fsm.storage.memory import MemoryStorage

        from bot.handlers.admin import exam_hub as admin_eh
        from bot.keyboards.exam_hub import ExamHubNav, _callback
        from bot.states.exam_hub_states import ExamHubStates

        await hub_db.init_exam_hub_schema(self.tmp_db, force=True)

        # Verify _parse_eh unpacks all 9 ExamHubNav fields accurately (no off-by-one!)
        parsed = admin_eh._parse_eh(
            ExamHubNav(action="new_exam", exam_type="final", subject_id=42, page=3).pack()
        )
        self.assertEqual(parsed["action"], "new_exam")
        self.assertEqual(parsed["exam_type"], "final")
        self.assertEqual(parsed["subject_id"], 42)
        self.assertEqual(parsed["page"], 3)

        # Confirm initial live DB snapshot has ONLY mid bundles (id=4 ai, id=5 excellence)
        initial_bundles = await hub_db.list_bundles(self.tmp_db, active_only=True)
        self.assertEqual({int(b["id"]) for b in initial_bundles}, {4, 5})
        self.assertTrue(all(b["exam_type"] == "mid" for b in initial_bundles))

        storage = MemoryStorage()
        state = FSMContext(storage=storage, key=StorageKey(bot_id=123456, chat_id=1001, user_id=1001))
        bot = _make_mock_bot()

        def _make_callback(data: str) -> SimpleNamespace:
            cb_msg = SimpleNamespace(
                chat=SimpleNamespace(id=1001, type="private"),
                edit_text=AsyncMock(),
                answer=AsyncMock(),
            )
            return SimpleNamespace(
                data=data,
                from_user=SimpleNamespace(id=1001, full_name="Admin Test", username="admintest"),
                message=cb_msg,
                answer=AsyncMock(),
            )

        def _last_rendered_text(cb: SimpleNamespace) -> str:
            if cb.message.edit_text.call_args:
                return str(cb.message.edit_text.call_args.args[0])
            if cb.message.answer.call_args:
                return str(cb.message.answer.call_args.args[0])
            return ""

        with patch.object(config, "database_path", self.tmp_db), patch.object(
            admin_eh, "is_admin", return_value=True
        ):
            # 1) Create NEW (ai, year=2, course=1, final) through manual handler flow
            cb_col = _make_callback("eh_col:ai")
            await admin_eh.choose_college_for_bundle(cb_col, state)

            cb_et = _make_callback(_callback("new_exam", exam_type="final"))
            await admin_eh.handle_all_eh_nav_callbacks(cb_et, state, bot)
            et_text = _last_rendered_text(cb_et)
            self.assertIn("الفاينل", et_text)
            self.assertNotIn("المد", et_text)

            cb_yr = _make_callback(_callback("new_year", year=2, exam_type="final"))
            await admin_eh.handle_all_eh_nav_callbacks(cb_yr, state, bot)

            # Even if FSM had stale exam_type="mid", explicit callback exam_type="final" wins!
            await state.update_data(exam_type="mid")
            cb_crs = _make_callback(_callback("new_course", year=2, course=1, exam_type="final"))
            await admin_eh.handle_all_eh_nav_callbacks(cb_crs, state, bot)
            cb_crs_ans = str(cb_crs.answer.call_args.args[0]) if cb_crs.answer.call_args and cb_crs.answer.call_args.args else ""
            self.assertNotIn("موجودة بالفعل", cb_crs_ans)
            self.assertEqual(await state.get_state(), ExamHubStates.waiting_schedule_image.state)

            cb_create = _make_callback("eh_create_nophoto")
            await admin_eh.create_bundle_without_photo(cb_create, state)
            ai_final = await hub_db.get_active_bundle_by_college(self.tmp_db, "ai", 2, 1, "final")
            self.assertIsNotNone(ai_final)
            new_ai_final_id = int(ai_final["id"])
            self.assertNotIn(new_ai_final_id, {4, 5})
            self.assertEqual(ai_final["scope_mode"], "ai")
            self.assertEqual(int(ai_final["academic_year"]), 2)
            self.assertEqual(int(ai_final["course"]), 1)
            self.assertEqual(ai_final["exam_type"], "final")
            self.assertEqual(int(ai_final["is_active"]), 1)

            # Existing mid bundles must remain active and intact
            b4 = await hub_db.get_bundle(self.tmp_db, 4)
            b5 = await hub_db.get_bundle(self.tmp_db, 5)
            self.assertEqual((b4["exam_type"], int(b4["is_active"])), ("mid", 1))
            self.assertEqual((b5["exam_type"], int(b5["is_active"])), ("mid", 1))

            # Preview the newly created AI Final bundle
            cb_prev_ai = _make_callback(_callback("preview", bundle_id=new_ai_final_id))
            await admin_eh.handle_all_eh_nav_callbacks(cb_prev_ai, state, bot)
            prev_ai_text = _last_rendered_text(cb_prev_ai)
            self.assertIn("الفاينل", prev_ai_text)
            self.assertIn("كلية الذكاء الاصطناعي", prev_ai_text)
            self.assertIn("المرحلة الثانية", prev_ai_text)
            self.assertNotIn("المد", prev_ai_text)
            self.assertNotIn("المرحلة الأولى", prev_ai_text)

            # 2) Create NEW (excellence, year=2, course=1, final) through manual handler flow
            cb_col_ex = _make_callback("eh_col:excellence")
            await admin_eh.choose_college_for_bundle(cb_col_ex, state)
            cb_et_ex = _make_callback(_callback("new_exam", exam_type="final"))
            await admin_eh.handle_all_eh_nav_callbacks(cb_et_ex, state, bot)
            cb_yr_ex = _make_callback(_callback("new_year", year=2, exam_type="final"))
            await admin_eh.handle_all_eh_nav_callbacks(cb_yr_ex, state, bot)
            cb_crs_ex = _make_callback(_callback("new_course", year=2, course=1, exam_type="final"))
            await admin_eh.handle_all_eh_nav_callbacks(cb_crs_ex, state, bot)
            cb_crs_ex_ans = str(cb_crs_ex.answer.call_args.args[0]) if cb_crs_ex.answer.call_args and cb_crs_ex.answer.call_args.args else ""
            self.assertNotIn("موجودة بالفعل", cb_crs_ex_ans)
            self.assertEqual(await state.get_state(), ExamHubStates.waiting_schedule_image.state)

            cb_create_ex = _make_callback("eh_create_nophoto")
            await admin_eh.create_bundle_without_photo(cb_create_ex, state)
            ex_final = await hub_db.get_active_bundle_by_college(self.tmp_db, "excellence", 2, 1, "final")
            self.assertIsNotNone(ex_final)
            new_ex_final_id = int(ex_final["id"])
            self.assertNotIn(new_ex_final_id, {4, 5, new_ai_final_id})

            cb_prev_ex = _make_callback(_callback("preview", bundle_id=new_ex_final_id))
            await admin_eh.handle_all_eh_nav_callbacks(cb_prev_ex, state, bot)
            prev_ex_text = _last_rendered_text(cb_prev_ex)
            self.assertIn("الفاينل", prev_ex_text)
            self.assertIn("كلية التميز", prev_ex_text)
            self.assertIn("المرحلة الثانية", prev_ex_text)
            self.assertNotIn("المد", prev_ex_text)

            # 3) True duplicate collision: (ai, year=2, course=1, mid) matches id=4
            cb_dup_col = _make_callback("eh_col:ai")
            await admin_eh.choose_college_for_bundle(cb_dup_col, state)
            cb_dup_et = _make_callback(_callback("new_exam", exam_type="mid"))
            await admin_eh.handle_all_eh_nav_callbacks(cb_dup_et, state, bot)
            cb_dup_yr = _make_callback(_callback("new_year", year=2, exam_type="mid"))
            await admin_eh.handle_all_eh_nav_callbacks(cb_dup_yr, state, bot)
            cb_dup_crs = _make_callback(_callback("new_course", year=2, course=1, exam_type="mid"))
            await admin_eh.handle_all_eh_nav_callbacks(cb_dup_crs, state, bot)
            dup_ans = str(cb_dup_crs.answer.call_args.args[0]) if cb_dup_crs.answer.call_args and cb_dup_crs.answer.call_args.args else ""
            self.assertIn("موجودة بالفعل", dup_ans)
            dup_markup = cb_dup_crs.message.edit_text.call_args.kwargs.get("reply_markup")
            preview_cbs = [
                btn.callback_data
                for row in dup_markup.inline_keyboard
                for btn in row
                if btn.callback_data and ":preview:" in btn.callback_data
            ]
            self.assertEqual(len(preview_cbs), 1)
            self.assertEqual(admin_eh._parse_eh(preview_cbs[0])["bundle_id"], 4)

            cb_prev_dup = _make_callback(preview_cbs[0])
            await admin_eh.handle_all_eh_nav_callbacks(cb_prev_dup, state, bot)
            prev_dup_text = _last_rendered_text(cb_prev_dup)
            self.assertIn("المد", prev_dup_text)
            self.assertIn("كلية الذكاء الاصطناعي", prev_dup_text)
            self.assertIn("المرحلة الثانية", prev_dup_text)

        # 4) Verify DB layer coexistence for mid/final/quiz/review under same (college, year, course)
        ai_mid_db = await hub_db.get_or_create_bundle(self.tmp_db, "ai", 2, 1, "mid")
        ai_final_db = await hub_db.get_or_create_bundle(self.tmp_db, "ai", 2, 1, "final")
        ai_quiz_db = await hub_db.get_or_create_bundle(self.tmp_db, "ai", 2, 1, "quiz")
        ai_review_db = await hub_db.get_or_create_bundle(self.tmp_db, "ai", 2, 1, "review")
        self.assertEqual(int(ai_mid_db["id"]), 4)
        self.assertEqual(int(ai_final_db["id"]), new_ai_final_id)
        self.assertEqual(len({ai_mid_db["id"], ai_final_db["id"], ai_quiz_db["id"], ai_review_db["id"]}), 4)


if __name__ == "__main__":
    unittest.main()
