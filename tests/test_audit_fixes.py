"""Comprehensive verification tests for audit P0/P1, DB migration, HTML guard, and middleware fixes."""

import asyncio
import os
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ.setdefault("BOT_TOKEN", "123456:ABCDEF_test_only_token")
os.environ.setdefault("MAIN_CHANNEL_ID", "-1001234567890")
os.environ.setdefault("INDEX_CHANNEL_ID", "-1001234567891")

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from bot.handlers import group_guard_router
from bot.middlewares.database import DatabaseMiddleware
from bot.middlewares.logging import LoggingMiddleware, _bg_tasks as _log_bg_tasks
from bot.middlewares.user import (
    UserMiddleware,
    _bg_tasks as _user_bg_tasks,
    _last_write_cache,
)
from bot.services.import_engine.exam_hub import (
    render_bundle_structured_post,
    render_exam_summary_caption_v2,
)
from config import config
from database import audit_log, exam_hub as exam_hub_db, migrations
from database.connections import get_db, init_db
from database.student_profiles import init_student_profiles_schema

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LIVE_DB_PATH = PROJECT_ROOT / "data" / "library.db"


class _HTMLBalanceChecker(HTMLParser):
    """Validates balanced HTML tags and ensures no broken/unclosed tags remain."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[str] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        self.stack.append(tag.lower())

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if not self.stack:
            self.errors.append(f"Unexpected closing tag </{t}>")
        elif self.stack[-1] != t:
            self.errors.append(f"Mismatched closing tag </{t}> (expected </{self.stack[-1]}>)")
        else:
            self.stack.pop()


def _assert_valid_telegram_html(test_case: unittest.TestCase, text: str, limit: int) -> None:
    test_case.assertLessEqual(len(text), limit)
    checker = _HTMLBalanceChecker()
    checker.feed(text)
    checker.close()
    test_case.assertEqual(checker.errors, [], f"HTML errors: {checker.errors}\nText tail: {text[-200:]}")
    test_case.assertEqual(checker.stack, [], f"Unclosed HTML tags: {checker.stack}\nText tail: {text[-200:]}")
    # Ensure no dangling unclosed '<' tag marker
    last_lt = text.rfind("<")
    last_gt = text.rfind(">")
    test_case.assertFalse(last_lt > last_gt, f"Truncated mid-tag in tail: {text[-120:]}")


class _FakeSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list = []

    async def close(self) -> None:
        pass

    async def stream_content(self, *args, **kwargs):
        if False:
            yield b""

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        name = type(method).__name__
        if name == "AnswerCallbackQuery":
            return True
        if name == "GetMe":
            return User(id=bot.id, first_name="TestBot", is_bot=True, username="test_archive_bot")
        if name == "SendMessage":
            return Message(
                message_id=101,
                date=datetime.now(timezone.utc),
                chat=Chat(id=int(method.chat_id), type="private" if int(method.chat_id) > 0 else "supergroup"),
                from_user=User(id=bot.id, is_bot=True, first_name="TestBot"),
                text=getattr(method, "text", ""),
            )
        return True


def _copy_live_db(dst_dir: Path) -> Path:
    dst = dst_dir / "library_copy.db"
    src_conn = sqlite3.connect(f"file:{LIVE_DB_PATH}?mode=ro", uri=True)
    dst_conn = sqlite3.connect(str(dst))
    try:
        src_conn.backup(dst_conn)
        dst_conn.commit()
    finally:
        dst_conn.close()
        src_conn.close()
    return dst


class AuditFixesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self) -> None:
        pending = list(_log_bg_tasks) + list(_user_bg_tasks)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    # ------------------------------------------------------------------
    # Test 1: Full startup migration on a TEMP COPY of live library.db
    # ------------------------------------------------------------------
    @unittest.skipUnless(LIVE_DB_PATH.exists(), "data/library.db not present")
    async def test_1_live_db_copy_full_startup_migration_zero_data_loss(self) -> None:
        key_tables = [
            "departments",
            "subjects",
            "lectures",
            "exam_bundles",
            "exam_summaries",
            "bot_users",
            "admin_actions",
            "student_profiles",
        ]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_copy = _copy_live_db(tmp_dir)

            # Record exact row counts BEFORE migrations
            con_before = sqlite3.connect(str(db_copy))
            try:
                before_counts = {
                    tbl: con_before.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
                    for tbl in key_tables
                }
            finally:
                con_before.close()

            # Run full startup sequence
            await init_db(str(db_copy))
            migrated = await migrations.migrate_schema(str(db_copy))
            self.assertTrue(migrated)
            await exam_hub_db.init_exam_hub_schema(str(db_copy))
            await init_student_profiles_schema(str(db_copy))
            await audit_log.ensure_audit_tables(str(db_copy))

            # Verify backup rotation keeps <= 7 backups
            for _ in range(9):
                b = migrations.backup_database(str(db_copy), max_backups=7)
                self.assertIsNotNone(b)
                self.assertTrue(b.exists())
            backup_files = list((tmp_dir / "backups").glob("library_copy_backup_*.db"))
            self.assertLessEqual(len(backup_files), 7)

            # Inspect post-migration DB integrity, FKs, schema, indexes, and exact row counts
            async with get_db(str(db_copy)) as conn:
                async with conn.execute("PRAGMA integrity_check;") as cur:
                    integrity = (await cur.fetchone())[0]
                self.assertEqual(integrity, "ok")

                async with conn.execute("PRAGMA foreign_key_check;") as cur:
                    fk_issues = await cur.fetchall()
                self.assertEqual(fk_issues, [])

                async with conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='exam_summary_files';"
                ) as cur:
                    esf_row = await cur.fetchone()
                self.assertIsNotNone(esf_row)
                esf_sql = str(esf_row[0])
                self.assertIn("exam_summaries", esf_sql)
                self.assertNotIn("exam_summaries_old", esf_sql.lower())

                async with conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='exam_hub_settings';"
                ) as cur:
                    self.assertIsNotNone(await cur.fetchone())

                # Verify new indexes exist & redundant indexes were removed
                async with conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index';"
                ) as cur:
                    all_indexes = {row[0] for row in await cur.fetchall()}

                self.assertIn("idx_student_profiles_lookup", all_indexes)
                self.assertIn("idx_exam_summaries_subject", all_indexes)
                for dropped_idx in (
                    "idx_lecture_variant",
                    "idx_lectures_kind_num",
                    "idx_lectures_subject",
                    "idx_subjects_lookup",
                    "idx_subjects_dept",
                    "idx_message_registry_lookup",
                    "idx_pinned_messages_lookup",
                    "idx_exam_summary_files_summary",
                    "idx_admin_actions_id",
                    "idx_bot_usage_id",
                ):
                    self.assertNotIn(dropped_idx, all_indexes)

                # Verify exact row counts preserved for every key table
                for tbl in key_tables:
                    async with conn.execute(f'SELECT COUNT(*) FROM "{tbl}";') as cur:
                        after_cnt = (await cur.fetchone())[0]
                    self.assertEqual(
                        after_cnt,
                        before_counts[tbl],
                        f"Row count changed for table {tbl}: {after_cnt} != {before_counts[tbl]}",
                    )

    # ------------------------------------------------------------------
    # Test 2: Legacy exam_bundles / exam_summaries rebuild preserves rows
    # ------------------------------------------------------------------
    async def test_2_exam_hub_legacy_rebuild_preserves_rows_and_cover_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "legacy_hub.db")
            await init_db(db_path)

            # Create legacy exam_bundles (missing 'excellence' & photo_message_id) and legacy exam_summaries (missing include_individual & branch)
            async with get_db(db_path) as conn:
                await conn.execute(
                    """
                    CREATE TABLE exam_bundles (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        department_id INTEGER,
                        scope_mode TEXT NOT NULL DEFAULT 'department',
                        academic_year INTEGER NOT NULL,
                        course INTEGER NOT NULL,
                        exam_type TEXT NOT NULL,
                        title TEXT NOT NULL,
                        schedule_file_id TEXT NOT NULL DEFAULT '',
                        schedule_message_id INTEGER NOT NULL DEFAULT 0,
                        channel_id TEXT NOT NULL DEFAULT '',
                        post_url TEXT NOT NULL DEFAULT '',
                        is_active INTEGER NOT NULL DEFAULT 1,
                        created_by INTEGER NOT NULL DEFAULT 0
                    );
                    """
                )
                await conn.execute(
                    """
                    INSERT INTO exam_bundles (department_id, scope_mode, academic_year, course, exam_type, title)
                    VALUES (NULL, 'department', 2, 1, 'mid', 'حزمة قديمة 1'),
                           (NULL, 'all', 2, 2, 'final', 'حزمة قديمة 2');
                    """
                )
                await conn.execute(
                    """
                    CREATE TABLE exam_summaries (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        bundle_id INTEGER NOT NULL,
                        subject_id INTEGER NOT NULL,
                        title TEXT NOT NULL DEFAULT '',
                        post_url TEXT NOT NULL DEFAULT '',
                        channel_id TEXT NOT NULL DEFAULT '',
                        message_id INTEGER NOT NULL DEFAULT 0
                    );
                    """
                )
                await conn.execute(
                    """
                    INSERT INTO exam_summaries (bundle_id, subject_id, title, post_url, channel_id, message_id)
                    VALUES (1, 10, 'ملخص قديم 1', 'https://t.me/test/10', '-1001', 10),
                           (2, 20, 'ملخص قديم 2', 'https://t.me/test/20', '-1001', 20);
                    """
                )
                await conn.commit()

            # Rebuild via init_exam_hub_schema
            await exam_hub_db.init_exam_hub_schema(db_path, force=True)

            async with get_db(db_path) as conn:
                async with conn.execute("SELECT id, title, photo_message_id FROM exam_bundles ORDER BY id;") as cur:
                    bundles = [dict(r) for r in await cur.fetchall()]
                self.assertEqual(len(bundles), 2)
                self.assertEqual(bundles[0]["title"], "حزمة قديمة 1")
                self.assertEqual(bundles[1]["title"], "حزمة قديمة 2")

                async with conn.execute("SELECT id, title, branch, include_individual FROM exam_summaries ORDER BY id;") as cur:
                    summaries = [dict(r) for r in await cur.fetchall()]
                self.assertEqual(len(summaries), 2)
                self.assertEqual(summaries[0]["title"], "ملخص قديم 1")
                self.assertEqual(summaries[0]["branch"], "theory")
                self.assertEqual(summaries[1]["title"], "ملخص قديم 2")

            # Verify upsert_exam_summary_v2 preserves main_cover_message_id when updated with 0
            sid, _ = await exam_hub_db.upsert_exam_summary_v2(
                db_path=db_path,
                bundle_id=1,
                subject_id=10,
                branch="theory",
                title="ملخص محدث",
                main_cover_message_id=777,
            )
            await exam_hub_db.upsert_exam_summary_v2(
                db_path=db_path,
                bundle_id=1,
                subject_id=10,
                branch="theory",
                title="ملخص محدث 2",
                main_cover_message_id=0,
            )
            async with get_db(db_path) as conn:
                async with conn.execute(
                    "SELECT main_cover_message_id FROM exam_summaries WHERE id = ?;", (sid,)
                ) as cur:
                    row = await cur.fetchone()
            self.assertEqual(int(row["main_cover_message_id"]), 777)

    # ------------------------------------------------------------------
    # Test 3: Protected HTML renderers normal output + oversized safe truncation
    # ------------------------------------------------------------------
    def test_3_protected_exam_hub_html_renderers_and_truncation_guard(self) -> None:
        bundle = {
            "exam_type": "mid",
            "academic_year": 2,
            "course": 1,
            "scope_mode": "excellence",
            "post_url": "https://t.me/ex_roll/1676",
        }
        normal_depts = [
            {
                "department_name": "نظم المعلومات التطبيقية",
                "subjects": [
                    {
                        "subject_name": "Data Structures & Algorithms",
                        "branches": [
                            {
                                "branch": "theory",
                                "branch_label": "نظري",
                                "comprehensive": {"post_url": "https://t.me/ex_roll/2001"},
                            }
                        ],
                    }
                ],
            }
        ]

        # Normal structured post (unchanged byte-for-byte)
        normal_post = render_bundle_structured_post(bundle, normal_depts)
        self.assertIn("📋 <b>جدول وملخصات المد — كلية التميز</b>", normal_post)
        self.assertIn("<blockquote expandable>", normal_post)
        self.assertIn('href="https://t.me/ex_roll/2001"', normal_post)
        _assert_valid_telegram_html(self, normal_post, 4050)

        # Oversized structured post (> 4050 chars with expandable blockquotes & links & entities)
        huge_depts = []
        for d_idx in range(1, 7):
            subjs = []
            for s_idx in range(1, 25):
                subjs.append(
                    {
                        "subject_name": f"مادة <تجريبية> & متقدمة رقم {d_idx}-{s_idx} للامتحان الشامل",
                        "branches": [
                            {
                                "branch": "theory",
                                "branch_label": "نظري",
                                "comprehensive": {"post_url": f"https://t.me/ex_roll/{d_idx * 1000 + s_idx}"},
                            },
                            {
                                "branch": "lab",
                                "branch_label": "عملي",
                                "comprehensive": {"post_url": f"https://t.me/ex_roll/{d_idx * 2000 + s_idx}"},
                            },
                        ],
                    }
                )
            huge_depts.append({"department_name": f"قسم تجريبي رقم {d_idx}", "subjects": subjs})

        oversized_post = render_bundle_structured_post(bundle, huge_depts)
        _assert_valid_telegram_html(self, oversized_post, 4050)
        self.assertGreater(len(oversized_post), 3000)

        # Normal summary caption v2
        normal_cap = render_exam_summary_caption_v2(
            bundle,
            {"name": "برمجة & خوارزميات", "department_name": "نظم المعلومات"},
            branch="theory",
            department_names=["نظم المعلومات", "علم البيانات"],
        )
        self.assertIn("🟢 <b>ملخص شامل - المد (كلية التميز)</b>", normal_cap)
        self.assertIn("العودة إلى ملخصات المد", normal_cap)
        _assert_valid_telegram_html(self, normal_cap, 1020)

        # Oversized summary caption v2 (> 1020 chars with long subject & many departments)
        long_depts = [f"قسم <أكاديمي> & علمي رقم {i} مع وصف طويل جداً" for i in range(1, 35)]
        oversized_cap = render_exam_summary_caption_v2(
            bundle,
            {"name": "مادة طويلة جداً & <اختبار> " * 8},
            branch="lab",
            department_names=long_depts,
        )
        _assert_valid_telegram_html(self, oversized_cap, 1020)

    # ------------------------------------------------------------------
    # Test 4: group_guard_router silences non-admin group msgs & handles /chatid
    # ------------------------------------------------------------------
    async def test_4_group_guard_router_silence_and_chatid(self) -> None:
        dp = Dispatcher()
        prev_parent = group_guard_router.parent_router
        if prev_parent is not None:
            group_guard_router._parent_router = None
        dp.include_router(group_guard_router)

        session = _FakeSession()
        bot = Bot("123456:ABCDEF_test_only_token", session=session)
        try:
            admin_id = config.owner_id
            non_admin_id = 888999111

            async def send_group(uid: int, text: str, chat_id: int = -100555666) -> None:
                msg = Message(
                    message_id=10,
                    date=datetime.now(timezone.utc),
                    chat=Chat(id=chat_id, type="supergroup", title="Test Group"),
                    from_user=User(id=uid, first_name="User", is_bot=False),
                    text=text,
                )
                await dp.feed_update(bot, Update(update_id=1, message=msg))

            # Non-admin normal message & /chatid -> complete silence
            await send_group(non_admin_id, "مرحبا")
            await send_group(non_admin_id, "/chatid")
            # Admin normal message -> complete silence
            await send_group(admin_id, "رسالة عادية")
            self.assertEqual(len(session.calls), 0)

            # Admin /chatid -> replies with chat id
            await send_group(admin_id, "/chatid", chat_id=-100555666)
            send_msgs = [c for c in session.calls if type(c).__name__ == "SendMessage"]
            self.assertEqual(len(send_msgs), 1)
            self.assertEqual(send_msgs[0].chat_id, -100555666)
            self.assertIn("-100555666", send_msgs[0].text)
        finally:
            await bot.session.close()
            group_guard_router._parent_router = prev_parent

    # ------------------------------------------------------------------
    # Test 5: audit_log + UserMiddleware + LoggingMiddleware + DatabaseMiddleware on temp copy of live DB
    # ------------------------------------------------------------------
    @unittest.skipUnless(LIVE_DB_PATH.exists(), "data/library.db not present")
    async def test_5_audit_log_and_middlewares_on_live_db_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_copy = _copy_live_db(Path(tmp))
            db_str = str(db_copy)

            await init_db(db_str)
            await migrations.migrate_schema(db_str)
            await audit_log.ensure_audit_tables(db_str)

            # 5a. audit_log works cleanly against live library.db schema
            action_id = await audit_log.log_admin_action(
                db_path=db_str,
                admin_id=config.owner_id,
                admin_name="Test Owner",
                action_type="test_audit",
                details="verifying live schema compatibility",
                target_type="subject",
                target_id=42,
            )
            self.assertGreater(action_id, 0)

            usage_id = await audit_log.log_user_activity(
                db_path=db_str,
                user_id=777000111,
                full_name="طالب تجريبي",
                username="test_student",
                action="فتح مادة",
                details="Data Structures",
            )
            self.assertGreater(usage_id, 0)

            usage_rows = await audit_log.get_bot_usage_logs(db_str, limit=5)
            self.assertTrue(any(r["id"] == usage_id and r["user_name"] == "طالب تجريبي" for r in usage_rows))

            # 5b. DatabaseMiddleware does NOT inject open db_conn; only sets db_path
            db_mw = DatabaseMiddleware(db_path=db_str)
            captured_data: dict = {}

            async def dummy_handler(ev, data):
                captured_data.update(data)
                return "ok"

            res = await db_mw(dummy_handler, object(), {})
            self.assertEqual(res, "ok")
            self.assertEqual(captured_data["db_path"], db_str)
            self.assertNotIn("db_conn", captured_data)

            # 5c. UserMiddleware: normal user passes, rapid repeat throttles DB write, is_blocked=1 blocks!
            _last_write_cache.clear()
            user_mw = UserMiddleware()
            normal_uid = 991122334
            blocked_uid = 991122335

            async with get_db(db_str) as conn:
                await conn.execute(
                    """
                    INSERT OR REPLACE INTO bot_users (user_id, full_name, username, is_blocked, last_active)
                    VALUES (?, 'طالب طبيعي', 'normal_std', 0, '2020-01-01 00:00:00'),
                           (?, 'طالب محظور', 'blocked_std', 1, '2020-01-01 00:00:00');
                    """,
                    (normal_uid, blocked_uid),
                )
                await conn.commit()

            session = _FakeSession()
            bot = Bot("123456:ABCDEF_test_only_token", session=session)
            try:
                def make_msg_update(uid: int, name: str, uname: str) -> tuple[Update, dict]:
                    u = User(id=uid, first_name=name, username=uname, is_bot=False)
                    msg = Message(
                        message_id=50,
                        date=datetime.now(timezone.utc),
                        chat=Chat(id=uid, type="private"),
                        from_user=u,
                        text="/start",
                    ).as_(bot)
                    upd = Update(update_id=1, message=msg)
                    return upd, {"event_from_user": u, "db_path": db_str, "bot": bot}

                # First call for normal user: passes and updates last_active
                called = 0

                async def counting_handler(ev, data):
                    nonlocal called
                    called += 1
                    return "passed"

                upd1, data1 = make_msg_update(normal_uid, "طالب طبيعي", "normal_std")
                out1 = await user_mw(counting_handler, upd1, data1)
                self.assertEqual(out1, "passed")
                self.assertEqual(called, 1)

                # Reset last_active to sentinel to verify rapid second call does NOT write to DB
                async with get_db(db_str) as conn:
                    await conn.execute(
                        "UPDATE bot_users SET last_active = '2021-01-01 00:00:00' WHERE user_id = ?;",
                        (normal_uid,),
                    )
                    await conn.commit()

                upd2, data2 = make_msg_update(normal_uid, "طالب طبيعي", "normal_std")
                out2 = await user_mw(counting_handler, upd2, data2)
                self.assertEqual(out2, "passed")
                self.assertEqual(called, 2)

                async with get_db(db_str) as conn:
                    async with conn.execute(
                        "SELECT last_active FROM bot_users WHERE user_id = ?;", (normal_uid,)
                    ) as cur:
                        la = (await cur.fetchone())["last_active"]
                self.assertEqual(la, "2021-01-01 00:00:00", "Rapid repeat update should be throttled (no DB write)")

                # Blocked user (is_blocked = 1): handler MUST NOT run, user receives blocked message
                upd_blk, data_blk = make_msg_update(blocked_uid, "طالب محظور", "blocked_std")
                out_blk = await user_mw(counting_handler, upd_blk, data_blk)
                self.assertIsNone(out_blk)
                self.assertEqual(called, 2)
                send_msgs = [c for c in session.calls if type(c).__name__ == "SendMessage"]
                self.assertEqual(len(send_msgs), 1)
                self.assertIn("حظر", send_msgs[0].text)

                # 5d. LoggingMiddleware unpacks Update properly (logs activity to temp DB copy)
                log_mw = LoggingMiddleware()
                upd_log, data_log = make_msg_update(normal_uid, "طالب طبيعي", "normal_std")
                await log_mw(counting_handler, upd_log, data_log)
                if _log_bg_tasks:
                    await asyncio.gather(*list(_log_bg_tasks), return_exceptions=True)

                logs_after = await audit_log.get_bot_usage_logs(db_str, limit=5, user_id=normal_uid)
                self.assertTrue(
                    any("رسالة: /start" in str(r.get("activity") or "") for r in logs_after),
                    f"Expected unpacked Message activity in bot_usage_log, got: {logs_after}",
                )
            finally:
                await bot.session.close()


if __name__ == "__main__":
    unittest.main()
