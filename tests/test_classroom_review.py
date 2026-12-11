"""Offline integration tests for bot/handlers/classroom_review.py."""

import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ.setdefault("BOT_TOKEN", "123456:ABCDEF_test_only_token")
os.environ.setdefault("MAIN_CHANNEL_ID", "-1001234567890")
os.environ.setdefault("INDEX_CHANNEL_ID", "-1001234567891")

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    CallbackQuery,
    Chat,
    Document,
    Message,
    PhotoSize,
    Update,
    User,
    Video,
)

from bot.handlers import router as root_router
from bot.handlers import classroom_review as cr
from bot.services.publishing_services import PublishResult
from config import config
from database import classroom_inbox, db
from database.lectures import ensure_academic_schema

REVIEW_CHAT_ID = -100999888777
OTHER_CHAT_ID = -100111222333
ADMIN_1 = 900001
ADMIN_2 = 900002
NON_ADMIN = 777001


class FakeReviewSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.fail_not_modified = False

    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        if False:
            yield b""

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        name = type(method).__name__
        if name == "AnswerCallbackQuery":
            return True
        if name in {"EditMessageCaption", "EditMessageText"}:
            if self.fail_not_modified:
                raise TelegramBadRequest(method=method, message="Bad Request: message is not modified")
            return Message(
                message_id=method.message_id,
                date=datetime.now(timezone.utc),
                chat=Chat(id=int(method.chat_id), type="supergroup"),
                from_user=User(id=bot.id, is_bot=True, first_name="Test Bot"),
                text=getattr(method, "text", None),
                caption=getattr(method, "caption", None),
                reply_markup=getattr(method, "reply_markup", None),
            )
        if name == "SendMessage":
            return Message(
                message_id=999,
                date=datetime.now(timezone.utc),
                chat=Chat(id=int(method.chat_id), type="supergroup"),
                from_user=User(id=bot.id, is_bot=True, first_name="Test Bot"),
                text=getattr(method, "text", None),
                reply_markup=getattr(method, "reply_markup", None),
            )
        if name == "GetMe":
            return User(id=bot.id, first_name="Test Bot", is_bot=True, username="test_bot")
        return True


class ClassroomReviewTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.dp = Dispatcher()
        if root_router.parent_router is not None:
            root_router._parent_router = None
        cls.dp.include_router(root_router)

    @classmethod
    def tearDownClass(cls):
        if root_router.parent_router is cls.dp:
            root_router._parent_router = None

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "library_test.db")
        self.patches = [
            patch.object(config, "database_path", self.db_path),
            patch.object(config, "classroom_review_chat_id", REVIEW_CHAT_ID),
            patch.object(config, "admin_ids", [ADMIN_1, ADMIN_2]),
        ]
        for p in self.patches:
            p.start()

        self.session = FakeReviewSession()
        self.bot = Bot("123456:ABCDEF_test_only_token", session=self.session)
        self.update_id = 0

        await db.init_db(self.db_path)
        await ensure_academic_schema(self.db_path)
        await classroom_inbox.init_classroom_inbox_schema(self.db_path)

        self.dept_id = await db.add_department(self.db_path, "نظم المعلومات التطبيقية")
        self.subject_id = await db.add_subject(
            self.db_path, self.dept_id, 2, 1, "Data Structures"
        )

    async def asyncTearDown(self):
        for p in reversed(self.patches):
            p.stop()
        await self.bot.session.close()
        self.temp.cleanup()

    def _build_message(
        self,
        *,
        chat_id: int = REVIEW_CHAT_ID,
        message_id: int = 500,
        media: str = "document",
        caption: str = "📚 Data Structures\nملف جديد من Classroom",
        text: str | None = None,
    ) -> Message:
        kwargs: dict = {
            "message_id": message_id,
            "date": datetime.now(timezone.utc),
            "chat": Chat(id=chat_id, type="supergroup", title="Review Group"),
            "from_user": User(id=123456, is_bot=True, first_name="Test Bot"),
        }
        if media == "document":
            kwargs["document"] = Document(
                file_id="doc_file_id_123",
                file_unique_id="doc_unique_123",
                file_name="Lecture_01.pdf",
            )
            kwargs["caption"] = caption
        elif media == "photo":
            kwargs["photo"] = [
                PhotoSize(file_id="photo_small", file_unique_id="ps1", width=100, height=100),
                PhotoSize(file_id="photo_large_id", file_unique_id="ps2", width=1280, height=720),
            ]
            kwargs["caption"] = caption
        elif media == "video":
            kwargs["video"] = Video(
                file_id="video_file_id_777",
                file_unique_id="vid_u1",
                width=1280,
                height=720,
                duration=120,
            )
            kwargs["caption"] = caption
        else:
            kwargs["text"] = text or caption
        return Message(**kwargs)

    async def _send_cb(
        self,
        data: str,
        *,
        user_id: int = ADMIN_1,
        first_name: str = "أدمن أول",
        chat_id: int = REVIEW_CHAT_ID,
        message_id: int = 500,
        media: str = "document",
        caption: str = "📚 Data Structures\nملف جديد من Classroom",
    ) -> None:
        self.update_id += 1
        msg = self._build_message(
            chat_id=chat_id,
            message_id=message_id,
            media=media,
            caption=caption,
        )
        cb = CallbackQuery(
            id=f"cb_{self.update_id}",
            chat_instance="review_chat",
            data=data,
            from_user=User(id=user_id, first_name=first_name, is_bot=False),
            message=msg,
        )
        await self.dp.feed_update(self.bot, Update(update_id=self.update_id, callback_query=cb))

    def _answers(self):
        return [c for c in self.session.calls if type(c).__name__ == "AnswerCallbackQuery"]

    def _edits(self):
        return [
            c
            for c in self.session.calls
            if type(c).__name__ in {"EditMessageCaption", "EditMessageText"}
        ]

    # ------------------------------------------------------------------
    # 1. All callback_data formats < 64 bytes + kind normalization
    # ------------------------------------------------------------------
    def test_callback_protocol_under_64_bytes_and_normalization(self):
        h12 = "a1b2c3d4e5f6"
        all_kinds = ("lecture", "lab", "summary", "lab_summary", "guide")
        for kind in all_kinds:
            samples = [
                cr.cb_ok(999999, kind, 999, h12),
                cr.cb_ed(999999, kind, 999, h12),
                cr.cb_no(h12),
                cr.cb_kind(h12, kind),
                cr.cb_pub(h12),
                cr.cb_rep(h12),
                cr.cb_inc(h12),
                cr.cb_back(h12),
            ]
            for delta in (-5, -1, 1, 5):
                samples.append(cr.cb_step(h12, delta))
            for cb_data in samples:
                byte_len = len(cb_data.encode("utf-8"))
                self.assertLess(byte_len, 64, f"Callback too long ({byte_len}B): {cb_data}")

        # Normalization checks including theory/practical aliases
        self.assertEqual(cr.normalize_content_kind("l"), "lecture")
        self.assertEqual(cr.normalize_content_kind("b"), "lab")
        self.assertEqual(cr.normalize_content_kind("s"), "summary")
        self.assertEqual(cr.normalize_content_kind("ls"), "lab_summary")
        self.assertEqual(cr.normalize_content_kind("g"), "guide")
        self.assertEqual(cr.normalize_content_kind("theory"), "lecture")
        self.assertEqual(cr.normalize_content_kind("practical"), "lab")
        self.assertIsNone(cr.normalize_content_kind("unknown_kind"))

    # ------------------------------------------------------------------
    # 2. Security guard: blocks non-admins, wrong chat, and unset config
    # ------------------------------------------------------------------
    async def test_security_guard_blocks_non_admin_and_wrong_chat(self):
        h12 = "sec001122334"
        cb_data = cr.cb_ok(self.subject_id, "lecture", 1, h12)

        with patch("bot.handlers.classroom_review.publishing_services.publish_lecture", new_callable=AsyncMock) as pub:
            # Non-admin inside review group
            await self._send_cb(cb_data, user_id=NON_ADMIN, first_name="طالب")
            # Admin outside review group
            await self._send_cb(cb_data, user_id=ADMIN_1, chat_id=OTHER_CHAT_ID)
            # Review chat unset (None)
            with patch.object(config, "classroom_review_chat_id", None):
                await self._send_cb(cb_data, user_id=ADMIN_1, chat_id=REVIEW_CHAT_ID)

            pub.assert_not_awaited()

        answers = self._answers()
        self.assertEqual(len(answers), 3)
        for ans in answers:
            self.assertTrue(ans.show_alert)
            self.assertIn("للأدمنية فقط", ans.text)
        self.assertIsNone(await classroom_inbox.get_item_by_hash(self.db_path, h12))

    # ------------------------------------------------------------------
    # 3. Lazy Upsert + Concurrency Race (2 admins click Approve at once)
    # ------------------------------------------------------------------
    async def test_lazy_upsert_and_concurrent_approve_race(self):
        h12 = "race11223344"
        cb_data = cr.cb_ok(self.subject_id, "lecture", 2, h12)

        gate = asyncio.Event()

        async def slow_publish(**kwargs):
            await asyncio.sleep(0.05)
            gate.set()
            return PublishResult(
                success=True,
                post_url="https://t.me/test_lib/101",
                subject_index_url="https://t.me/test_lib/55",
                message_id=101,
            )

        with patch(
            "bot.handlers.classroom_review.publishing_services.publish_lecture",
            side_effect=slow_publish,
        ) as pub_mock:
            await asyncio.gather(
                self._send_cb(cb_data, user_id=ADMIN_1, first_name="علي"),
                self._send_cb(cb_data, user_id=ADMIN_2, first_name="عمر"),
            )

        # Exactly ONE publish must happen!
        self.assertEqual(pub_mock.await_count, 1)
        call_kwargs = pub_mock.await_args.kwargs
        self.assertEqual(call_kwargs["subject_id"], self.subject_id)
        self.assertEqual(call_kwargs["subject_name"], "Data Structures")
        self.assertEqual(call_kwargs["dept_id"], self.dept_id)
        self.assertEqual(call_kwargs["content_kind"], "lecture")
        self.assertEqual(call_kwargs["item_number"], 2)
        self.assertEqual(call_kwargs["file_id"], "doc_file_id_123")
        self.assertEqual(call_kwargs["content_type"], "document")
        self.assertFalse(call_kwargs["replace_mode"])

        item = await classroom_inbox.get_item_by_hash(self.db_path, h12)
        self.assertIsNotNone(item)
        self.assertEqual(item["status"], "approved")
        self.assertEqual(item["message_id"], 500)
        self.assertEqual(item["branch"], "lecture")

        # One admin got alert rejecting duplicate attempt; winning admin got edited caption with links & no markup
        answers = self._answers()
        self.assertEqual(len(answers), 2)
        self.assertTrue(any(a.show_alert for a in answers))
        edits = self._edits()
        self.assertEqual(len(edits), 1)
        self.assertIsNone(edits[0].reply_markup)
        self.assertIn("تم النشر بواسطة", edits[0].caption)
        self.assertIn("https://t.me/test_lib/101", edits[0].caption)
        self.assertIn("https://t.me/test_lib/55", edits[0].caption)

    # ------------------------------------------------------------------
    # 4. Release lock on publish_lecture failure and exception
    # ------------------------------------------------------------------
    async def test_release_claim_on_publish_failure_and_exception(self):
        h12 = "fail11223344"
        cb_data = cr.cb_ok(self.subject_id, "lab", 3, h12)

        # Case A: publish_lecture returns PublishResult(success=False)
        with patch(
            "bot.handlers.classroom_review.publishing_services.publish_lecture",
            new=AsyncMock(return_value=PublishResult(success=False, error_message="قناة المكتبة غير متاحة")),
        ):
            await self._send_cb(cb_data, user_id=ADMIN_1, media="photo")

        item = await classroom_inbox.get_item_by_hash(self.db_path, h12)
        self.assertEqual(item["status"], "pending")
        self.assertIsNone(item["handled_by"])
        self.assertTrue(self._answers()[-1].show_alert)
        self.assertIn("فشل النشر", self._answers()[-1].text)

        # Case B: publish_lecture raises an exception -> must still release back to pending!
        with patch(
            "bot.handlers.classroom_review.publishing_services.publish_lecture",
            new=AsyncMock(side_effect=RuntimeError("Telegram timeout")),
        ):
            await self._send_cb(cb_data, user_id=ADMIN_2, media="video")

        item_after_exc = await classroom_inbox.get_item_by_hash(self.db_path, h12)
        self.assertEqual(item_after_exc["status"], "pending")
        self.assertIsNone(item_after_exc["handled_by"])
        self.assertTrue(self._answers()[-1].show_alert)

        # Retry succeeds cleanly after release!
        with patch(
            "bot.handlers.classroom_review.publishing_services.publish_lecture",
            new=AsyncMock(
                return_value=PublishResult(
                    success=True,
                    post_url="https://t.me/test_lib/202",
                    subject_index_url="https://t.me/test_lib/55",
                    message_id=202,
                )
            ),
        ) as pub_retry:
            await self._send_cb(cb_data, user_id=ADMIN_2, media="video")
            self.assertEqual(pub_retry.await_args.kwargs["file_id"], "video_file_id_777")
            self.assertEqual(pub_retry.await_args.kwargs["content_type"], "video")

        self.assertEqual(
            (await classroom_inbox.get_item_by_hash(self.db_path, h12))["status"],
            "approved",
        )

    # ------------------------------------------------------------------
    # 5. Collision detection -> shows Replace & Auto-Increment options
    # ------------------------------------------------------------------
    async def test_collision_detection_replace_and_auto_increment(self):
        # Seed existing lectures #1 and #2 for Data Structures
        await db.add_or_replace_lecture(
            self.db_path,
            subject_id=self.subject_id,
            content_kind="lecture",
            item_number=1,
            file_id="old_f1",
            content_type="document",
            message_id=7001,
            post_url="https://t.me/test_lib/7001",
        )
        await db.add_or_replace_lecture(
            self.db_path,
            subject_id=self.subject_id,
            content_kind="lecture",
            item_number=2,
            file_id="old_f2",
            content_type="document",
            message_id=7002,
            post_url="https://t.me/test_lib/7002",
        )

        # 5a) Colliding cr:ok -> releases lock & presents cr:rep, cr:inc, cr:ed
        h_inc = "collinc12345"
        with patch(
            "bot.handlers.classroom_review.publishing_services.publish_lecture",
            new_callable=AsyncMock,
        ) as pub_mock:
            await self._send_cb(cr.cb_ok(self.subject_id, "lecture", 1, h_inc))
            pub_mock.assert_not_awaited()

        item = await classroom_inbox.get_item_by_hash(self.db_path, h_inc)
        self.assertEqual(item["status"], "pending")
        edit = self._edits()[-1]
        self.assertIn("رقم مكرر", edit.caption)
        flat_cbs = [btn.callback_data for row in edit.reply_markup.inline_keyboard for btn in row]
        self.assertIn(cr.cb_rep(h_inc), flat_cbs)
        self.assertIn(cr.cb_inc(h_inc), flat_cbs)
        self.assertIn(cr.cb_ed(self.subject_id, "lecture", 1, h_inc), flat_cbs)

        # 5b) Clicking cr:inc chooses #3 (since #1 and #2 exist), updates classroom_inbox, and publishes
        with patch(
            "bot.handlers.classroom_review.publishing_services.publish_lecture",
            new=AsyncMock(
                return_value=PublishResult(
                    success=True,
                    post_url="https://t.me/test_lib/7003",
                    subject_index_url="https://t.me/test_lib/55",
                    message_id=7003,
                )
            ),
        ) as pub_inc:
            await self._send_cb(cr.cb_inc(h_inc))
            self.assertEqual(pub_inc.await_args.kwargs["item_number"], 3)
            self.assertFalse(pub_inc.await_args.kwargs["replace_mode"])

        item_inc = await classroom_inbox.get_item_by_hash(self.db_path, h_inc)
        self.assertEqual(item_inc["lecture_num"], 3)
        self.assertEqual(item_inc["status"], "approved")

        # 5c) Clicking cr:rep passes replace_mode=True and existing_message_id=7001
        h_rep = "collrep12345"
        await self._send_cb(cr.cb_ok(self.subject_id, "lecture", 1, h_rep))
        with patch(
            "bot.handlers.classroom_review.publishing_services.publish_lecture",
            new=AsyncMock(
                return_value=PublishResult(
                    success=True,
                    post_url="https://t.me/test_lib/7099",
                    subject_index_url="https://t.me/test_lib/55",
                    message_id=7099,
                )
            ),
        ) as pub_rep:
            await self._send_cb(cr.cb_rep(h_rep))
            self.assertTrue(pub_rep.await_args.kwargs["replace_mode"])
            self.assertEqual(pub_rep.await_args.kwargs["existing_message_id"], 7001)
            self.assertEqual(pub_rep.await_args.kwargs["item_number"], 1)

        self.assertEqual(
            (await classroom_inbox.get_item_by_hash(self.db_path, h_rep))["status"],
            "approved",
        )

    # ------------------------------------------------------------------
    # 6. Inline Stepper (no text FSM) + Back + Publish + Ignore (cr:no)
    # ------------------------------------------------------------------
    async def test_inline_stepper_edit_publish_and_ignore(self):
        h_edit = "step11223344"

        # Open editor with cr:ed (starts at lecture #2)
        await self._send_cb(cr.cb_ed(self.subject_id, "lecture", 2, h_edit))
        item = await classroom_inbox.get_item_by_hash(self.db_path, h_edit)
        self.assertEqual(item["lecture_num"], 2)
        self.assertEqual(item["branch"], "lecture")

        # Step -5 -> clamped to minimum 1
        await self._send_cb(cr.cb_step(h_edit, -5))
        self.assertEqual((await classroom_inbox.get_item_by_hash(self.db_path, h_edit))["lecture_num"], 1)

        # Step +5 -> becomes 6, then -1 -> becomes 5
        await self._send_cb(cr.cb_step(h_edit, 5))
        await self._send_cb(cr.cb_step(h_edit, -1))
        self.assertEqual((await classroom_inbox.get_item_by_hash(self.db_path, h_edit))["lecture_num"], 5)

        # Change kind to lab_summary ('ls')
        await self._send_cb(cr.cb_kind(h_edit, "lab_summary"))
        item_after_kind = await classroom_inbox.get_item_by_hash(self.db_path, h_edit)
        self.assertEqual(item_after_kind["branch"], "lab_summary")

        # Verify keyboard reflects ✅ on lab_summary and number 5
        last_edit = self._edits()[-1]
        texts = [btn.text for row in last_edit.reply_markup.inline_keyboard for btn in row]
        self.assertIn("رقم: 5", texts)
        self.assertTrue(any("✅" in t and "ملخص عملي" in t for t in texts))

        # Back restores main keyboard carrying updated kind & number
        await self._send_cb(cr.cb_back(h_edit))
        back_edit = self._edits()[-1]
        back_cbs = [btn.callback_data for row in back_edit.reply_markup.inline_keyboard for btn in row]
        self.assertIn(cr.cb_ok(self.subject_id, "lab_summary", 5, h_edit), back_cbs)

        # Publish from edited record using cr:pub
        with patch(
            "bot.handlers.classroom_review.publishing_services.publish_lecture",
            new=AsyncMock(
                return_value=PublishResult(
                    success=True,
                    post_url="https://t.me/test_lib/800",
                    subject_index_url="https://t.me/test_lib/55",
                    message_id=800,
                )
            ),
        ) as pub_mock:
            await self._send_cb(cr.cb_pub(h_edit))
            self.assertEqual(pub_mock.await_args.kwargs["content_kind"], "lab_summary")
            self.assertEqual(pub_mock.await_args.kwargs["item_number"], 5)

        # Trying to step after approved is cleanly rejected
        await self._send_cb(cr.cb_step(h_edit, 1))
        self.assertTrue(self._answers()[-1].show_alert)
        self.assertIn("مسبقاً", self._answers()[-1].text)

        # Ignore flow (cr:no) on a fresh unseen hash (lazy upsert + atomic reject)
        h_ignore = "igno11223344"
        await self._send_cb(cr.cb_no(h_ignore), user_id=ADMIN_2, first_name="عمر")
        ignored = await classroom_inbox.get_item_by_hash(self.db_path, h_ignore)
        self.assertIsNotNone(ignored)
        self.assertEqual(ignored["status"], "rejected")
        self.assertEqual(ignored["handled_by"], ADMIN_2)
        ignore_edit = self._edits()[-1]
        self.assertIsNone(ignore_edit.reply_markup)
        self.assertIn("تم التجاهل بواسطة", ignore_edit.caption)

        # Second ignore click is safely blocked
        await self._send_cb(cr.cb_no(h_ignore), user_id=ADMIN_1, first_name="علي")
        self.assertTrue(self._answers()[-1].show_alert)

    # ------------------------------------------------------------------
    # 7. Missing media & long caption safety & message-not-modified safety
    # ------------------------------------------------------------------
    async def test_missing_media_and_caption_truncation_and_not_modified(self):
        h_nomedia = "nomed1234567"
        with patch(
            "bot.handlers.classroom_review.publishing_services.publish_lecture",
            new_callable=AsyncMock,
        ) as pub_mock:
            await self._send_cb(
                cr.cb_ok(self.subject_id, "lecture", 1, h_nomedia),
                media="text",
            )
            pub_mock.assert_not_awaited()
        self.assertTrue(self._answers()[-1].show_alert)
        self.assertIn("لا يوجد ملف مرفق", self._answers()[-1].text)

        # Very long original caption (> 1200 chars) must be truncated <= 1024 UTF-16 units
        h_long = "long11223344"
        long_caption = "نص طويل جداً مع <رموز> & علامات " * 50
        await self._send_cb(cr.cb_no(h_long), caption=long_caption)
        edit = self._edits()[-1]
        self.assertLessEqual(cr._html_units(edit.caption), cr.CAPTION_LIMIT)
        self.assertIn("تم التجاهل بواسطة", edit.caption)

        # TelegramBadRequest("message is not modified") is ignored safely
        self.session.fail_not_modified = True
        h_nm = "notmod123456"
        await self._send_cb(cr.cb_ed(self.subject_id, "lecture", 1, h_nm))
        self.assertEqual((await classroom_inbox.get_item_by_hash(self.db_path, h_nm))["status"], "pending")

    # ------------------------------------------------------------------
    # 8. Group message silence + admin-only /chatid command
    # ------------------------------------------------------------------
    async def test_group_messages_silently_ignored_and_chatid_for_admins_only(self):
        async def feed_group_msg(*, chat_type: str, chat_id: int, user_id: int, text=None, document=None, photo=None, reply_to=None):
            self.update_id += 1
            msg = Message(
                message_id=700 + self.update_id,
                date=datetime.now(timezone.utc),
                chat=Chat(id=chat_id, type=chat_type, title="Admins Group"),
                from_user=User(id=user_id, first_name="مستخدم", is_bot=False),
                text=text,
                document=document,
                photo=photo,
                reply_to_message=reply_to,
            )
            await self.dp.feed_update(self.bot, Update(update_id=self.update_id, message=msg))

        replied_base = self._build_message(chat_id=REVIEW_CHAT_ID, message_id=501)
        doc = Document(file_id="grp_doc_1", file_unique_id="gd1", file_name="notes.pdf")
        photo = [PhotoSize(file_id="grp_ph_1", file_unique_id="gp1", width=800, height=600)]

        # Admin & non-admin sending normal messages, files, photos, replies, and admin commands in groups -> total silence
        for chat_type, cid in (("group", -555111222), ("supergroup", REVIEW_CHAT_ID)):
            for uid in (ADMIN_1, NON_ADMIN):
                await feed_group_msg(chat_type=chat_type, chat_id=cid, user_id=uid, text="مرحبا يا شباب")
                await feed_group_msg(chat_type=chat_type, chat_id=cid, user_id=uid, text="/admin")
                await feed_group_msg(chat_type=chat_type, chat_id=cid, user_id=uid, text="/upload")
                await feed_group_msg(chat_type=chat_type, chat_id=cid, user_id=uid, text="/start")
                await feed_group_msg(chat_type=chat_type, chat_id=cid, user_id=uid, document=doc)
                await feed_group_msg(chat_type=chat_type, chat_id=cid, user_id=uid, photo=photo)
                await feed_group_msg(chat_type=chat_type, chat_id=cid, user_id=uid, text="رد على رسالة", reply_to=replied_base)

        # Non-admin sending /chatid in group & supergroup -> silently ignored
        await feed_group_msg(chat_type="group", chat_id=-555111222, user_id=NON_ADMIN, text="/chatid")
        await feed_group_msg(chat_type="supergroup", chat_id=REVIEW_CHAT_ID, user_id=NON_ADMIN, text="/chatid")

        self.assertEqual(len(self.session.calls), 0, f"Expected zero bot calls, got: {self.session.calls}")

        # Admin sending /chatid in group & supergroup -> replies with exact chat.id
        await feed_group_msg(chat_type="group", chat_id=-555111222, user_id=ADMIN_1, text="/chatid")
        await feed_group_msg(chat_type="supergroup", chat_id=REVIEW_CHAT_ID, user_id=ADMIN_2, text="/chatid@test_bot")
        # Mentioning another bot should be ignored silently
        await feed_group_msg(chat_type="supergroup", chat_id=REVIEW_CHAT_ID, user_id=ADMIN_2, text="/chatid@other_bot")

        send_calls = [c for c in self.session.calls if type(c).__name__ == "SendMessage"]
        self.assertEqual(len(send_calls), 2)
        self.assertEqual(send_calls[0].chat_id, -555111222)
        self.assertIn("-555111222", send_calls[0].text)
        self.assertEqual(send_calls[1].chat_id, REVIEW_CHAT_ID)
        self.assertIn(str(REVIEW_CHAT_ID), send_calls[1].text)

        # Classroom review CallbackQuery still works normally in review group
        h_ok = "grpbtn123456"
        await self._send_cb(cr.cb_ed(self.subject_id, "lecture", 1, h_ok), user_id=ADMIN_1)
        self.assertEqual((await classroom_inbox.get_item_by_hash(self.db_path, h_ok))["status"], "pending")


if __name__ == "__main__":
    unittest.main()
