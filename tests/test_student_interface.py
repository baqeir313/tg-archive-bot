"""Offline integration tests. Telegram is replaced by a recording session."""

import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

# All Telegram calls use FakeSession. Existing environment values are not logged.
os.environ.setdefault("BOT_TOKEN", "123456:ABCDEF_test_only_token")
os.environ.setdefault("MAIN_CHANNEL_ID", "-1001234567890")
os.environ.setdefault("INDEX_CHANNEL_ID", "-1001234567891")

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from bot.handlers import router
from bot.handlers.admin import panel
from bot.handlers.student import _post_location, _subject_index_url, deliver_lecture
from bot.keyboards.common import COURSE_LABELS, YEAR_LABELS
from bot.keyboards.navigation import AdminNav
from bot.keyboards.student import StudentNav, lecture_label
from bot.middlewares import register_middlewares
from config import config
from database import db, student_catalog as catalog, student_profiles as profiles
from database.lectures import ensure_academic_schema

STUDENT = 70001


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.failures = {}
        self.serial = 100

    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        if False:
            yield b""

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        name = type(method).__name__
        if name in self.failures:
            raise self.failures[name](method)
        if name in {"AnswerCallbackQuery", "SetMyCommands"}:
            return True
        if name == "GetMe":
            return User(id=bot.id, first_name="Test Bot", is_bot=True, username="test_bot")
        if name not in {"SendMessage", "EditMessageText", "ForwardMessage", "SendDocument", "SendPhoto", "SendVideo", "SendAudio", "SendVoice", "SendAnimation", "SendVideoNote", "SendSticker"}:
            raise AssertionError(f"Unexpected Telegram method: {name}")
        # Every outgoing content operation must stay in a private student/admin chat.
        if not isinstance(method.chat_id, int) or method.chat_id <= 0:
            raise AssertionError("Student feature attempted a channel write")
        self.serial += 1
        return Message(
            message_id=self.serial, date=datetime.now(timezone.utc),
            chat=Chat(id=method.chat_id, type="private"),
            from_user=User(id=bot.id, is_bot=True, first_name="Test Bot"),
            text=getattr(method, "text", None) or "file",
            reply_markup=getattr(method, "reply_markup", None),
        )


class StudentTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.dp = Dispatcher()
        register_middlewares(cls.dp)
        cls.dp.include_router(router)

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "test.db")
        self.config_patch = patch.object(config, "database_path", self.path)
        self.config_patch.start()
        self.session = FakeSession()
        self.bot = Bot("123456:ABCDEF_test_only_token", session=self.session)
        self.update_id = 0
        await db.init_db(self.path)
        await ensure_academic_schema(self.path)
        await profiles.init_student_profiles_schema(self.path)
        self.dept = await db.add_department(self.path, "نظم <المعلومات>")
        self.other_dept = await db.add_department(self.path, "قسم آخر")
        self.subject = await db.add_subject(self.path, self.dept, 3, 2, "برمجة & تطبيقات")
        self.other_subject = await db.add_subject(self.path, self.other_dept, 3, 2, "مادة خارج القسم")
        for user_id in (STUDENT, STUDENT + 1, config.owner_id):
            await self.dp.fsm.get_context(bot=self.bot, chat_id=user_id, user_id=user_id).clear()

    async def asyncTearDown(self):
        self.config_patch.stop()
        await self.bot.session.close()
        self.temp.cleanup()

    def last_content(self):
        return next(call for call in reversed(self.session.calls) if type(call).__name__ in {"SendMessage", "EditMessageText"})

    async def message(self, text="/start", user_id=STUDENT, chat_id=None):
        self.update_id += 1
        message = Message(
            message_id=self.update_id, date=datetime.now(timezone.utc),
            chat=Chat(id=chat_id or user_id, type="private" if chat_id is None else "supergroup"),
            from_user=User(id=user_id, first_name="طالب", is_bot=False), text=text,
        )
        await self.dp.feed_update(self.bot, Update(update_id=self.update_id, message=message))

    async def callback(self, nav, user_id=STUDENT, chat_id=None):
        self.update_id += 1
        query = CallbackQuery(
            id=str(self.update_id), chat_instance="test", data=nav.pack() if hasattr(nav, "pack") else nav,
            from_user=User(id=user_id, first_name="طالب", is_bot=False),
            message=Message(message_id=99, date=datetime.now(timezone.utc),
                chat=Chat(id=chat_id if chat_id is not None else user_id, type="private" if chat_id is None or chat_id > 0 else "supergroup"),
                from_user=User(id=self.bot.id, first_name="Bot", is_bot=True), text="menu"),
        )
        await self.dp.feed_update(self.bot, Update(update_id=self.update_id, callback_query=query))

    async def add_lecture(self, number=1, kind="lecture", part=0, **extra):
        fields = dict(subject_id=self.subject, content_kind=kind, item_number=number,
                      part_number=part, variant_key=f"test-{kind}-{number}-{part}",
                      title="", file_id="test_file", message_id=44,
                      channel_id="-1009876543210", post_url="https://t.me/test_archive/44")
        fields.update(extra)
        async with db.get_db(self.path) as conn:
            names = ",".join(fields)
            values = ",".join("?" for _ in fields)
            cur = await conn.execute(f"INSERT INTO lectures({names}) VALUES({values})", tuple(fields.values()))
            await conn.commit()
            return cur.lastrowid

    async def test_registration_and_saved_start_after_new_connections(self):
        await self.message()
        self.assertIn("اختر قسمك", self.last_content().text)
        await self.callback(StudentNav(action="pick_dept", dept_id=self.dept))
        stage_buttons = [b.text for row in self.last_content().reply_markup.inline_keyboard for b in row]
        self.assertTrue(all(label in stage_buttons for label in YEAR_LABELS.values()))
        for stage in (1, 2, 3, 4):
            await self.callback(StudentNav(action="pick_stage", dept_id=self.dept, stage=stage))
            labels = [b.text for row in self.last_content().reply_markup.inline_keyboard for b in row]
            self.assertTrue(all(label in labels for label in COURSE_LABELS.values()))
        await self.callback(StudentNav(action="pick_course", dept_id=self.dept, stage=3, course=2))
        saved = await profiles.get_student_profile(self.path, STUDENT)
        self.assertEqual((saved["dept_id"], saved["stage"], saved["course"]), (self.dept, 3, 2))
        self.assertIsNone(await profiles.get_student_profile(self.path, STUDENT + 1))
        await self.dp.fsm.get_context(bot=self.bot, chat_id=STUDENT, user_id=STUDENT).clear()
        await self.message()
        self.assertIn("المرحلة الثالثة", self.last_content().text)
        self.assertIn("&lt;المعلومات&gt;", self.last_content().text)
        labels = [b.text for row in self.last_content().reply_markup.inline_keyboard for b in row]
        self.assertIn("📚 برمجة & تطبيقات", labels)
        self.assertNotIn("📚 مادة خارج القسم", labels)
        # Abandoning a settings change must preserve the previous complete selection.
        await self.message("/settings")
        self.assertEqual((await profiles.get_student_profile(self.path, STUDENT))["course"], 2)

    async def test_student_cannot_open_admin_callbacks_or_commands(self):
        await self.callback(AdminNav(action="panel"))
        self.assertEqual([type(c).__name__ for c in self.session.calls], ["AnswerCallbackQuery"])
        await self.message("/admin")
        self.assertIn("لتصفّح", self.last_content().text)

    async def test_admin_start_and_fsm_survive_student_navigation(self):
        with patch.object(panel, "log_admin_action", new=AsyncMock()), patch.object(panel, "notify_super_admin_entry", new=AsyncMock()):
            await self.message(user_id=config.owner_id)
        self.assertIn("لوحة تحكم المشرف", self.last_content().text)
        self.assertIn("🎓 واجهة تصفح الطلاب", [b.text for row in self.last_content().reply_markup.inline_keyboard for b in row])
        state = self.dp.fsm.get_context(bot=self.bot, chat_id=config.owner_id, user_id=config.owner_id)
        await state.set_state("PublishStates:waiting_for_file")
        await state.set_data({"pending_upload": "preserved"})
        await self.callback(StudentNav(action="home"), user_id=config.owner_id)
        await self.message("/student", user_id=config.owner_id)
        await self.message("/settings", user_id=config.owner_id)
        self.assertEqual(await state.get_state(), "PublishStates:waiting_for_file")
        self.assertEqual(await state.get_data(), {"pending_upload": "preserved"})
        await self.callback(AdminNav(action="panel"), user_id=config.owner_id)
        self.assertIn("لوحة تحكم المشرف", self.last_content().text)

    async def test_pagination_parts_guide_links_and_order(self):
        await self.add_lecture(number=1, kind="guide", title="مصدر المادة")
        part2 = await self.add_lecture(number=2, part=2)
        part1 = await self.add_lecture(number=2, part=1)
        for number in range(3, 26):
            await self.add_lecture(number=number)
        async with db.get_db(self.path) as conn:
            await conn.execute("INSERT INTO index_messages(index_tag,channel_id,message_id) VALUES(?,?,?)", (f"subject_{self.subject}_page_1", "@test_index", 50))
            await conn.commit()
        await self.callback(StudentNav(action="open_subj", subject_id=self.subject))
        buttons = [b for row in self.last_content().reply_markup.inline_keyboard for b in row]
        self.assertEqual(buttons[0].url, "https://t.me/test_index/50")
        self.assertIn("المصدر", buttons[1].text)
        self.assertNotIn("دليل", buttons[1].text)
        self.assertIn("Lec 02 — Part 1", buttons[2].text)
        self.assertIn("Lec 02 — Part 2", buttons[3].text)
        self.assertEqual(StudentNav.unpack(buttons[2].callback_data).lecture_id, part1)
        self.assertEqual(StudentNav.unpack(buttons[3].callback_data).lecture_id, part2)
        for item in buttons:
            if item.callback_data:
                self.assertLessEqual(len(item.callback_data.encode()), 64)
        await self.callback(StudentNav(action="open_subj", subject_id=self.subject, page=99999))
        self.assertIn("3 / 3", [b.text for row in self.last_content().reply_markup.inline_keyboard for b in row])

    async def test_forward_success_without_document_send(self):
        ident = await self.add_lecture()
        await self.callback(StudentNav(action="get_lec", lecture_id=ident))
        forward = next(c for c in self.session.calls if type(c).__name__ == "ForwardMessage")
        self.assertEqual((forward.chat_id, forward.from_chat_id, forward.message_id), (STUDENT, -1009876543210, 44))
        self.assertNotIn("SendDocument", [type(c).__name__ for c in self.session.calls])

    async def test_forward_fallback_sends_correct_media(self):
        self.session.failures["ForwardMessage"] = lambda method: TelegramBadRequest(method=method, message="message to forward not found")
        for media, method in [("document", "SendDocument"), ("photo", "SendPhoto"), ("video", "SendVideo"), ("audio", "SendAudio"), ("voice", "SendVoice"), ("animation", "SendAnimation"), ("video_note", "SendVideoNote")]:
            ident = await self.add_lecture(number=10 + len(self.session.calls), content_type=media)
            await self.callback(StudentNav(action="get_lec", lecture_id=ident))
            self.assertEqual(type(self.session.calls[-1]).__name__, method)
            self.assertEqual(self.session.calls[-1].chat_id, STUDENT)

    async def test_legacy_import_link_and_placeholder(self):
        self.assertEqual(_post_location("https://t.me/c/1234567/85"), (-1001234567, 85))
        self.assertEqual(_post_location("https://t.me/s/test_channel/86"), ("@test_channel", 86))
        self.assertIsNone(_post_location("https://example.com/test_channel/86"))
        ident = await self.add_lecture(file_id="LEGACY_LINK", content_type="legacy", channel_id="", message_id=0)
        await self.callback(StudentNav(action="get_lec", lecture_id=ident))
        self.assertEqual(self.session.calls[-1].from_chat_id, "@test_archive")
        self.session.failures["ForwardMessage"] = lambda method: TelegramBadRequest(method=method, message="chat not found")
        await self.callback(StudentNav(action="get_lec", lecture_id=ident))
        self.assertIn("تعذّر إرسال", self.last_content().text)
        self.assertNotIn("SendDocument", [type(c).__name__ for c in self.session.calls])

    async def test_deleted_records_and_invalid_callbacks(self):
        await self.callback(StudentNav(action="get_lec", lecture_id=999999))
        self.assertIn("لم تعد متاحة", self.last_content().text)
        await self.callback(StudentNav(action="open_subj", subject_id=999999))
        self.assertIn("لم تعد متاحة", self.last_content().text)
        before = len(self.session.calls)
        await self.callback(StudentNav(action="pick_course", dept_id=-1, stage=3, course=2))
        self.assertEqual(len(self.session.calls), before + 1)
        self.assertIsNone(await profiles.get_student_profile(self.path, STUDENT))
        await self.callback("std:broken")
        self.assertEqual(type(self.session.calls[-1]).__name__, "AnswerCallbackQuery")

    async def test_empty_course_and_deleted_department_reset(self):
        await profiles.upsert_student_profile(self.path, STUDENT, self.dept, 4, 2)
        await self.message()
        self.assertIn("لا توجد مواد", self.last_content().text)
        async with db.get_db(self.path) as conn:
            await conn.execute("DELETE FROM departments WHERE id = ?", (self.dept,))
            await conn.commit()
        await self.message()
        self.assertIn("اختر قسمك", self.last_content().text)

    async def test_cross_chat_callbacks_and_group_start_are_rejected(self):
        await self.callback(StudentNav(action="pick_course", dept_id=self.dept, stage=3, course=2), chat_id=STUDENT + 1)
        self.assertIsNone(await profiles.get_student_profile(self.path, STUDENT))
        self.assertEqual([type(c).__name__ for c in self.session.calls], ["AnswerCallbackQuery"])
        await self.message(chat_id=-1008765)
        self.assertEqual(len(self.session.calls), 1)

    async def test_read_only_catalogue_supports_minimal_legacy_schema(self):
        minimal = str(Path(self.temp.name) / "minimal.db")
        await db.init_db(minimal)
        dept = await db.add_department(minimal, "اختبار")
        subject = await db.add_subject(minimal, dept, 2, 2, "رياضيات")
        async with db.get_db(minimal) as conn:
            await conn.execute("INSERT INTO lectures(subject_id,item_number) VALUES(?,?)", (subject, 1))
            await conn.commit()
        items, page, pages = await catalog.get_lectures_page(minimal, subject)
        self.assertEqual(len(items), 1)
        self.assertNotIn("part_number", items[0])
        self.assertIn("Lec 01", lecture_label(items[0]))

    async def test_profile_validation_and_subject_url_precedence(self):
        for stage, course in [(0, 1), (5, 1), (1, 3)]:
            with self.assertRaises(ValueError):
                await profiles.upsert_student_profile(self.path, STUDENT, self.dept, stage, course)
        with self.assertRaises(ValueError):
            await profiles.upsert_student_profile(self.path, STUDENT, 999999, 1, 1)
        subject = await catalog.get_subject(self.path, self.subject)
        subject["post_url"] = "https://t.me/direct_subject/20"
        self.assertEqual(await _subject_index_url(subject), subject["post_url"])

    async def test_rate_limit_does_not_trigger_another_send(self):
        ident = await self.add_lecture()
        lecture = await catalog.get_lecture(self.path, ident)
        self.session.failures["ForwardMessage"] = lambda method: TelegramRetryAfter(method=method, message="retry", retry_after=10)
        with self.assertRaises(TelegramRetryAfter):
            await deliver_lecture(self.bot, STUDENT, lecture)
        self.assertEqual([type(c).__name__ for c in self.session.calls], ["ForwardMessage"])

    async def test_startup_initializes_profiles_without_channel_writes(self):
        import main
        async with db.get_db(self.path) as conn:
            await conn.execute("DROP TABLE student_profiles")
            await conn.commit()
        with patch.object(main, "verify_channel_access", new=AsyncMock()), patch.object(main, "synchronize_managed_indexes", new=AsyncMock()) as sync:
            await main.on_startup(self.bot, self.dp)
            sync.assert_not_awaited()
        self.assertIsNone(await profiles.get_student_profile(self.path, STUDENT))
        commands = [c for c in self.session.calls if type(c).__name__ == "SetMyCommands"]
        self.assertTrue(any(c.scope.type == "all_private_chats" for c in commands))


if __name__ == "__main__":
    unittest.main()
