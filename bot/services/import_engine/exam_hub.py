import uuid
import asyncio
import html
import logging
import re
import unicodedata
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InputMediaPhoto, Message

from config import config
from database import exam_hub as hub_db
from bot.utils.telegram import build_post_url

CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096

EXAM_LABELS = {"mid": "امتحان المد", "final": "امتحان الفاينل"}
SHORT_EXAM_LABELS = {"mid": "المد", "final": "الفاينل"}
YEAR_LABELS = {1: "المرحلة الأولى", 2: "المرحلة الثانية", 3: "المرحلة الثالثة", 4: "المرحلة الرابعة"}
COURSE_LABELS = {1: "الكورس الأول", 2: "الكورس الثاني"}
BRANCH_LABELS = {"theory": "نظري", "lab": "عملي"}
COLLEGE_LABELS = {"excellence": "كلية التميز", "ai": "كلية الذكاء الاصطناعي"}

URL_RE = re.compile(r"https?://[^\s<>\]\[\)]+", re.IGNORECASE)
ARABIC_MARKS_RE = re.compile(r"[\u064b-\u065f\u0670\u0640]")
_bundle_locks: dict[int, asyncio.Lock] = {}
logger = logging.getLogger(__name__)

@dataclass(slots=True)
class SaveAndSyncResult:
    added: int = 0
    updated: int = 0
    caption_synced: bool = True
    warning: str = ""
    summary_id: int = 0

class _TextCounter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.units = 0
    def handle_data(self, data: str) -> None:
        self.units += len(data.encode("utf-16-le")) // 2

def telegram_html_units(value: str) -> int:
    p = _TextCounter()
    p.feed(value)
    p.close()
    return p.units

def valid_http_url(value: str) -> bool:
    v = str(value or "").strip()
    if not v or any(c.isspace() for c in v): return False
    try:
        parsed = urlsplit(v)
        return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)
    except ValueError:
        return False

def coerce_chat_id(value: str | int) -> str | int:
    if isinstance(value, int): return value
    t = str(value or "").strip()
    return int(t) if (t.startswith("-") and t[1:].isdigit()) or t.isdigit() else t

def exam_label(exam_type: str) -> str: return EXAM_LABELS.get(str(exam_type).lower(), "امتحان المد")
def short_exam_label(exam_type: str) -> str: return SHORT_EXAM_LABELS.get(str(exam_type).lower(), "المد")
def branch_label(branch: str) -> str: return BRANCH_LABELS.get(str(branch).lower(), "نظري")
def college_label(scope_mode: str, fallback: str = "") -> str: return COLLEGE_LABELS.get(str(scope_mode).lower(), fallback or "كلية التميز")
def year_label(year: int) -> str: return YEAR_LABELS.get(int(year), f"المرحلة {year}")
def course_label(course: int) -> str: return COURSE_LABELS.get(int(course), f"الكورس {course}")

def normalize_subject_name(value: str) -> str:
    t = unicodedata.normalize("NFKC", str(value or ""))
    t = ARABIC_MARKS_RE.sub("", t).translate(str.maketrans("أإآٱىة", "اااايه")).casefold()
    return " ".join(re.sub(r"[^0-9a-z\u0600-\u06ff]+", " ", t).split())

def extract_first_url(text: str) -> str:
    m = URL_RE.search(str(text or ""))
    return m.group(0).rstrip(".,،؛;!") if m else ""

def parse_post_location(url: str) -> tuple[str, int]:
    if not valid_http_url(url): return "", 0
    parts = [p for p in urlsplit(url).path.split("/") if p]
    if len(parts) >= 3 and parts[0] == "c" and parts[-1].isdigit():
        return f"-100{parts[1]}", int(parts[-1])
    if len(parts) >= 2 and parts[-1].isdigit():
        return f"@{parts[-2]}", int(parts[-1])
    return "", 0

def render_bundle_admin_details(bundle: dict) -> str:
    pub_state = "منشورة بالقناة ✅" if int(bundle.get("schedule_message_id") or 0) > 0 else "مسودة (غير منشورة بعد — اضغط نشر الحزمة بالقناة) 📝"
    has_photo = "مرفقة 🖼️" if str(bundle.get("schedule_file_id") or "").strip() else "بدون صورة جدول"
    col_lbl = college_label(str(bundle.get("scope_mode") or "excellence"), str(bundle.get("department_name") or ""))
    short_exam = short_exam_label(str(bundle.get("exam_type") or "mid"))
    return "\n".join([
        f"• <b>حزمة ملخصات {short_exam} — {html.escape(col_lbl)}</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"• الكلية: <b>{html.escape(col_lbl)}</b>",
        f"📚 المرحلة والكورس: <b>{year_label(int(bundle['academic_year']))} — {course_label(int(bundle['course']))}</b>",
        f"• صورة جدول الامتحان: <b>{has_photo}</b>",
        f"• حالة النشر بالقناة: <b>{pub_state}</b>",
        f"• عدد المواد المضافة بالحزمة: <b>{int(bundle.get('summary_count') or 0)}</b>",
    ])

_HTML_TOKEN_RE = re.compile(
    r"(<[^>]+>|&(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]+);|[^<&]+|[<&])"
)
_VOID_HTML_TAGS = frozenset({"br", "hr", "img", "input", "meta", "link"})


def _safe_truncate_html(text: str, limit: int) -> str:
    """Safely truncate Telegram HTML to <= limit characters without splitting tags/entities
    or leaving unclosed HTML tags. Returns text byte-for-byte unchanged when len(text) <= limit.
    """
    if len(text) <= limit:
        return text
    if limit <= 0:
        return ""

    out: list[str] = []
    out_len = 0
    tag_stack: list[str] = []
    closing_len = 0

    for tok in _HTML_TOKEN_RE.findall(text):
        if tok.startswith("<") and tok.endswith(">"):
            inner = tok[1:-1].strip()
            if not inner or inner.startswith("!"):
                if out_len + len(tok) + closing_len <= limit:
                    out.append(tok)
                    out_len += len(tok)
                else:
                    break
                continue

            if inner.startswith("/"):
                tag_name = inner[1:].strip().split()[0].lower()
                if tag_stack and tag_stack[-1] == tag_name:
                    close_tok = f"</{tag_name}>"
                    out.append(close_tok)
                    out_len += len(close_tok)
                    tag_stack.pop()
                    closing_len -= len(close_tok)
                continue

            tag_name = inner.split()[0].rstrip("/").lower()
            is_self_closing = inner.endswith("/") or tag_name in _VOID_HTML_TAGS
            if is_self_closing:
                if out_len + len(tok) + closing_len <= limit:
                    out.append(tok)
                    out_len += len(tok)
                else:
                    break
            else:
                close_len = len(tag_name) + 3  # </tag>
                if out_len + len(tok) + closing_len + close_len <= limit:
                    out.append(tok)
                    out_len += len(tok)
                    tag_stack.append(tag_name)
                    closing_len += close_len
                else:
                    break
        elif tok.startswith("&") and tok.endswith(";"):
            if out_len + len(tok) + closing_len <= limit:
                out.append(tok)
                out_len += len(tok)
            else:
                break
        else:
            avail = limit - out_len - closing_len
            if avail <= 0:
                break
            if len(tok) <= avail:
                out.append(tok)
                out_len += len(tok)
            else:
                chunk = tok[:avail]
                nl_pos = chunk.rfind("\n")
                if nl_pos > 0:
                    chunk = chunk[:nl_pos]
                else:
                    sp_pos = chunk.rfind(" ")
                    if sp_pos > 0:
                        chunk = chunk[:sp_pos]
                out.append(chunk)
                out_len += len(chunk)
                break

    # Remove any empty trailing opening tags that ended up with no body content
    while tag_stack and out and out[-1].startswith("<") and not out[-1].startswith("</"):
        last_open = out[-1]
        last_name = last_open[1:-1].strip().split()[0].rstrip("/").lower()
        if last_name == tag_stack[-1]:
            out.pop()
            tag_stack.pop()
        else:
            break

    for tag_name in reversed(tag_stack):
        out.append(f"</{tag_name}>")

    return "".join(out)


def render_bundle_structured_post(bundle: dict, structured_depts: list[dict]) -> str:
    exam_type = str(bundle.get("exam_type") or "mid").lower()
    short_exam = short_exam_label(exam_type)
    year_num, course_num = int(bundle.get("academic_year") or 1), int(bundle.get("course") or 1)
    col_lbl = college_label(str(bundle.get("scope_mode") or "excellence"), str(bundle.get("department_name") or ""))

    rlm = "\u200F"

    lines = [
        f"📋 <b>جدول وملخصات {short_exam} — {html.escape(col_lbl)}</b>",
        f"• {year_label(year_num)} — {course_label(course_num)}",
        "━━━",
    ]

    dept_blocks = []
    for idx, dept in enumerate(structured_depts, 1):
        d_name = str(dept.get("department_name") or "القسم").strip()
        d_header = d_name if d_name.startswith("قسم") else f"قسم {d_name}"
        b_lines = [f"<b>{idx}- {html.escape(d_header)}</b>"]
        subjs = dept.get("subjects") or []
        if not subjs:
            b_lines.append(f"{rlm}• <i>قريباً ⏳</i>")

        for subj in subjs:
            s_name = str(subj.get("subject_name") or "المادة").strip()
            comp_links: list[tuple[str, str, str]] = []
            has_pending = False

            for br in subj.get("branches") or []:
                br_key = str(br.get("branch") or br.get("branch_key") or "").strip().lower()
                br_lbl = str(br.get("branch_label") or "نظري").strip()
                comp = br.get("comprehensive")
                if comp:
                    c_url = str(comp.get("post_url") or "").strip()
                    if valid_http_url(c_url):
                        comp_links.append((br_key, br_lbl, c_url))
                    elif str(comp.get("file_id") or "").strip():
                        has_pending = True

            # ترتيب النظري أولاً في حال وجود فرعين للمادة
            comp_links.sort(key=lambda x: 0 if (x[0] == "theory" or x[1] == "نظري") else 1)

            if len(comp_links) == 1:
                br_key, br_lbl, u = comp_links[0]
                suffix = " (عملي)" if (br_key == "practical" or br_lbl == "عملي") else ""
                b_lines.append(f'{rlm}• <a href="{html.escape(u, quote=True)}">{html.escape(s_name)}</a>{suffix}')
            elif len(comp_links) >= 2:
                _, _, first_u = comp_links[0]
                main_link = f'<a href="{html.escape(first_u, quote=True)}">{html.escape(s_name)}</a>'
                extra_links = " ".join(
                    f'<a href="{html.escape(u, quote=True)}">({html.escape(lbl)})</a>'
                    for _, lbl, u in comp_links[1:]
                )
                b_lines.append(f"{rlm}• {main_link} {extra_links}")
            elif has_pending:
                b_lines.append(f"{rlm}• {html.escape(s_name)} <i>(قريباً ⏳)</i>")
            else:
                b_lines.append(f"{rlm}• {html.escape(s_name)}")

        dept_blocks.append("<blockquote expandable>" + "\n".join(b_lines) + "</blockquote>")

    if dept_blocks:
        lines.append("\n".join(dept_blocks))
    return _safe_truncate_html("\n".join(lines), 4050)


def render_exam_summary_caption_v2(bundle: dict, subject: dict, branch: str = "theory", department_names: list[str] | None = None) -> str:
    exam_type = str(bundle.get("exam_type") or "mid").lower()
    short_exam = short_exam_label(exam_type)
    br_lbl = branch_label(branch)
    subj_name = str(subject.get("name") or "المادة").strip()
    col_lbl = college_label(str(bundle.get("scope_mode") or "excellence"))
    depts = list(dict.fromkeys(str(d).strip() for d in (department_names or []) if str(d or "").strip()))
    if not depts and subject.get("department_name"):
        depts = [str(subject["department_name"])]
    dept_line = f"• الأقسام: <b>{' • '.join(html.escape(d) for d in depts)}</b>" if len(depts) > 1 else (f"• <b>القسم:</b> <b>{html.escape(depts[0])}</b>" if depts else "")
    y_str, c_str = year_label(int(bundle.get("academic_year") or 1)), course_label(int(bundle.get("course") or 1))
    bundle_url = str(bundle.get("post_url") or "").strip()

    # نقطة خضراء للمد، ونقطة حمراء للفاينل
    dot = "🔴" if ("final" in exam_type or "فاينل" in exam_type) else "🟢"

    lines = [
        f"• <b>{html.escape(subj_name)} | {br_lbl}</b>",
        f"{dot} <b>ملخص شامل - {short_exam} ({html.escape(col_lbl)})</b>"
    ]
    if dept_line:
        lines.append(dept_line)
    lines.append(f"• {html.escape(y_str)} — {html.escape(c_str)}")
    if valid_http_url(bundle_url):
        # خط فاصل مختصر
        lines.append("━━━")
        lines.append(f'• <a href="{html.escape(bundle_url, quote=True)}">العودة إلى ملخصات {short_exam} ({html.escape(col_lbl)})</a>')
    return _safe_truncate_html("\n".join(lines), 1020)


async def save_summary_as_draft_v2(
    db_path: str, bundle_id: int, primary_subject_id: int, target_subject_ids: list[int],
    branch: str, file_id: str = "", content_type: str = "document", cover_file_id: str = "",
    ready_link: str = "", include_individual: int | None = None, created_by: int = 0,
) -> bool:
    """حفظ الملخص الشامل كمسودة داخل قاعدة البيانات دون المساس بأي قناة."""
    bundle = await hub_db.get_bundle(db_path, bundle_id)
    if not bundle:
        return False
    all_sids = list(dict.fromkeys([int(primary_subject_id)] + [int(x) for x in (target_subject_ids or []) if int(x) > 0]))
    subjects_objs = []
    for sid in all_sids:
        s_obj = await hub_db.get_subject(db_path, sid)
        if s_obj:
            subjects_objs.append(s_obj)
    if not subjects_objs:
        return False

    shared_gid = uuid.uuid4().hex[:12] if len(subjects_objs) > 1 else ""
    post_url = ready_link.strip() if ready_link else ""
    src_type = "manual" if ready_link else "upload"

    for s_obj in subjects_objs:
        await hub_db.upsert_exam_summary_v2(
            db_path=db_path, bundle_id=bundle_id, subject_id=int(s_obj["id"]), branch=branch,
            title=f"الملخص الشامل - {s_obj['name']}", post_url=post_url, channel_id="",
            message_id=0, main_message_id=0, file_id=str(file_id or "").strip(),
            content_type=content_type, cover_file_id=str(cover_file_id or "").strip(),
            cover_message_id=0, main_cover_message_id=0,
            shared_group_id=shared_gid, include_individual=include_individual,
            source_type=src_type, created_by=created_by,
        )
    return True

async def publish_pending_draft_summaries(bot: Bot, db_path: str, bundle_id: int) -> int:
    """نشر جميع ملفات الملخصات الشاملة المعلقة كمسودات عند اعتماد ونشر الحزمة."""
    bundle = await hub_db.get_bundle(db_path, bundle_id)
    if not bundle:
        return 0
    sums = await hub_db.get_bundle_summaries(db_path, bundle_id)
    # استخراج المسودات التي لها ملف حقيقي ولم تُنشر بالقناة بعد (message_id == 0)
    pending = [s for s in sums if str(s.get("file_id") or "").strip() and int(s.get("message_id") or 0) == 0]
    if not pending:
        return 0

    # تجميع حسب المجموعة المشتركة
    groups: dict[str, list[dict]] = {}
    for p in pending:
        gid = str(p.get("shared_group_id") or f"single_{p['id']}")
        groups.setdefault(gid, []).append(p)

    published_count = 0
    for gid, group_items in groups.items():
        first = group_items[0]
        primary_sid = int(first["subject_id"])
        target_sids = [int(x["subject_id"]) for x in group_items]
        branch = str(first.get("branch") or "theory")
        files_list = [{"file_id": str(first["file_id"]), "content_type": str(first.get("content_type") or "document")}]
        cover_fid = str(first.get("cover_file_id") or "")
        inc_indiv = int(first.get("include_individual") or 0)

        try:
            await publish_comprehensive_summary_v2(
                bot=bot, db_path=db_path, bundle_id=bundle_id, primary_subject_id=primary_sid,
                target_subject_ids=target_sids, branch=branch, files=files_list,
                cover_file_id=cover_fid, ready_link="", include_individual=inc_indiv,
                created_by=int(first.get("created_by") or 0),
            )
            published_count += len(group_items)
        except Exception as e:
            logger.error(f"Failed to auto-publish draft summary group {gid}: {e}")

    return published_count

async def sync_bundle_unified_post(bot: Bot, db_path: str, bundle_id: int, allow_initial_publish: bool = False) -> SaveAndSyncResult:
    bundle = await hub_db.get_bundle(db_path, bundle_id)
    if not bundle or not int(bundle.get("is_active") or 0):
        return SaveAndSyncResult(caption_synced=False, warning="الحزمة غير فعالة.")
    sched_mid = int(bundle.get("schedule_message_id") or 0)
    if sched_mid == 0 and not allow_initial_publish:
        return SaveAndSyncResult(caption_synced=False, warning="الحزمة محفوظة كمسودة؛ اضغط زر نشر الحزمة بالقناة لاعتمادها.")

    await publish_pending_draft_summaries(bot, db_path, bundle_id)
    structured = await hub_db.get_bundle_structured_data(db_path, bundle_id)
    text = render_bundle_structured_post(bundle, structured)
    text_len = telegram_html_units(text)
    channel_id = coerce_chat_id(bundle.get("channel_id") or config.main_channel_id)
    username = getattr(config, "main_channel_username", None)
    photo_fid = str(bundle.get("schedule_file_id") or "").strip()
    photo_mid = int(bundle.get("photo_message_id") or 0)
    short_exam = short_exam_label(str(bundle.get("exam_type") or "mid"))
    col_lbl = college_label(str(bundle.get("scope_mode") or "excellence"))
    short_photo_cap = f"📅 <b>جدول امتحانات {short_exam} — {html.escape(col_lbl)} | {year_label(int(bundle['academic_year']))} ({course_label(int(bundle['course']))})</b>"

    try:
        if photo_fid:
            if text_len <= CAPTION_LIMIT:
                if photo_mid > 0 and sched_mid > 0 and photo_mid != sched_mid:
                    try: await bot.delete_message(chat_id=channel_id, message_id=sched_mid)
                    except Exception: pass
                    sched_mid, photo_mid = photo_mid, 0
                if sched_mid > 0:
                    try: await bot.edit_message_caption(chat_id=channel_id, message_id=sched_mid, caption=text, parse_mode="HTML")
                    except TelegramBadRequest as e:
                        if "message is not modified" not in str(e).lower():
                            sent = await bot.send_photo(chat_id=channel_id, photo=photo_fid, caption=text, parse_mode="HTML", disable_notification=True)
                            sched_mid = sent.message_id
                else:
                    sent = await bot.send_photo(chat_id=channel_id, photo=photo_fid, caption=text, parse_mode="HTML", disable_notification=True)
                    sched_mid = sent.message_id
                photo_mid = 0
            else:
                if photo_mid == 0 and sched_mid > 0:
                    try:
                        await bot.edit_message_caption(chat_id=channel_id, message_id=sched_mid, caption=short_photo_cap, parse_mode="HTML")
                        photo_mid, sched_mid = sched_mid, 0
                    except Exception:
                        sched_mid = 0
                if photo_mid == 0:
                    p_sent = await bot.send_photo(chat_id=channel_id, photo=photo_fid, caption=short_photo_cap, parse_mode="HTML", disable_notification=True)
                    photo_mid = p_sent.message_id
                if sched_mid > 0:
                    try: await bot.edit_message_text(chat_id=channel_id, message_id=sched_mid, text=text, parse_mode="HTML", disable_web_page_preview=True)
                    except TelegramBadRequest as e:
                        if "message is not modified" not in str(e).lower():
                            t_sent = await bot.send_message(chat_id=channel_id, text=text, parse_mode="HTML", disable_web_page_preview=True, disable_notification=True, reply_to_message_id=photo_mid)
                            sched_mid = t_sent.message_id
                else:
                    t_sent = await bot.send_message(chat_id=channel_id, text=text, parse_mode="HTML", disable_web_page_preview=True, disable_notification=True, reply_to_message_id=photo_mid)
                    sched_mid = t_sent.message_id
        else:
            if sched_mid > 0:
                try: await bot.edit_message_text(chat_id=channel_id, message_id=sched_mid, text=text, parse_mode="HTML", disable_web_page_preview=True)
                except TelegramBadRequest as e:
                    if "message is not modified" not in str(e).lower():
                        sent = await bot.send_message(chat_id=channel_id, text=text, parse_mode="HTML", disable_web_page_preview=True, disable_notification=True)
                        sched_mid = sent.message_id
            else:
                sent = await bot.send_message(chat_id=channel_id, text=text, parse_mode="HTML", disable_web_page_preview=True, disable_notification=True)
                sched_mid = sent.message_id

        new_url = build_post_url(channel_id, username, sched_mid)
        async with hub_db.get_db(db_path) as conn:
            await conn.execute("UPDATE exam_bundles SET photo_message_id=?, schedule_message_id=?, post_url=?, updated_at=CURRENT_TIMESTAMP WHERE id=?;", (int(photo_mid), int(sched_mid), new_url, bundle_id))
            await conn.commit()
        return SaveAndSyncResult(caption_synced=True)
    except Exception as err:
        return SaveAndSyncResult(caption_synced=False, warning=str(err))

async def create_draft_college_bundle(db_path: str, scope_mode: str, academic_year: int, course: int, exam_type: str, photo_file_id: str = "", created_by: int = 0) -> dict:
    existing = await hub_db.get_active_bundle_by_college(db_path, scope_mode, academic_year, course, exam_type)
    if existing:
        if photo_file_id:
            await hub_db.update_bundle_schedule(db_path, int(existing["id"]), photo_file_id)
        return await hub_db.get_bundle(db_path, int(existing["id"])) or existing
    col_lbl = college_label(scope_mode)
    short_exam = short_exam_label(exam_type)
    title = f"ملخصات {short_exam} — {col_lbl} | {year_label(academic_year)} - {course_label(course)}"
    async with hub_db.get_db(db_path) as conn:
        cur = await conn.execute(
            """INSERT INTO exam_bundles (department_id, scope_mode, academic_year, course, exam_type, title, schedule_file_id, channel_id, is_active, created_by)
               VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, 1, ?);""",
            (scope_mode, int(academic_year), int(course), str(exam_type).lower(), title, str(photo_file_id or "").strip(), str(config.main_channel_id), int(created_by or 0)),
        )
        bundle_id = int(cur.lastrowid)
        await conn.commit()
    return await hub_db.get_bundle(db_path, bundle_id) or {}

async def toggle_subject_individual_summaries(bot: Bot, db_path: str, bundle_id: int, target_subject_ids: list[int], branch: str, enable: bool = True, created_by: int = 0) -> SaveAndSyncResult:
    for sid in dict.fromkeys(int(x) for x in target_subject_ids if int(x) > 0):
        s_obj = await hub_db.get_subject(db_path, sid)
        if not s_obj: continue
        await hub_db.upsert_exam_summary_v2(db_path=db_path, bundle_id=bundle_id, subject_id=sid, branch=branch, title=f"ملخصات {s_obj['name']}", post_url="", include_individual=1 if enable else 0, created_by=created_by)
    return await sync_bundle_unified_post(bot, db_path, bundle_id, allow_initial_publish=False)

async def _send_media_helper(bot: Bot, channel_id: str | int, item: dict, caption: str | None = None) -> Message:
    kw: dict[str, Any] = {"chat_id": coerce_chat_id(channel_id), "disable_notification": True}
    if caption: kw.update(caption=caption, parse_mode="HTML")
    fid, ctype = str(item.get("file_id") or ""), str(item.get("content_type") or "document").lower()
    if ctype == "photo": return await bot.send_photo(photo=fid, **kw)
    if ctype == "video": return await bot.send_video(video=fid, **kw)
    if ctype == "audio": return await bot.send_audio(audio=fid, **kw)
    if ctype == "voice": return await bot.send_voice(voice=fid, **kw)
    return await bot.send_document(document=fid, **kw)

async def publish_comprehensive_summary_v2(
    bot: Bot, db_path: str, bundle_id: int, primary_subject_id: int, target_subject_ids: list[int],
    branch: str, files: list[dict], cover_file_id: str = "", ready_link: str = "",
    include_individual: int | None = None, created_by: int = 0,
) -> SaveAndSyncResult:
    bundle = await hub_db.get_bundle(db_path, bundle_id)
    if not bundle: raise ValueError("الحزمة غير موجودة.")
    all_sids = list(dict.fromkeys([int(primary_subject_id)] + [int(x) for x in (target_subject_ids or []) if int(x) > 0]))
    subjects_objs, dept_names = [], []
    for sid in all_sids:
        s_obj = await hub_db.get_subject(db_path, sid)
        if s_obj:
            subjects_objs.append(s_obj)
            if s_obj.get("department_name"): dept_names.append(str(s_obj["department_name"]))
    primary_subj = subjects_objs[0]
    library_ch = getattr(config, "index_channel_id", None) or config.main_channel_id
    main_ch = config.main_channel_id
    caption = render_exam_summary_caption_v2(bundle, primary_subj, branch=branch, department_names=dept_names)
    lib_cover_id = main_cover_id = lib_msg_id = main_msg_id = 0
    post_url = file_id_saved = ""
    content_type_saved, source_type_saved = "link", "manual"
    if ready_link and not files:
        post_url = ready_link.strip()
        _, lib_msg_id = parse_post_location(post_url)
    else:
        source_type_saved = "upload"
        if not files and cover_file_id:
            files = [{"file_id": cover_file_id, "content_type": "photo"}]
            cover_file_id = ""
        if cover_file_id:
            cov_cap = f"🖼️ <b>واجهة الملخص الشامل — {html.escape(str(primary_subj['name']))} ({branch_label(branch)})</b>"
            lcov = await bot.send_photo(chat_id=coerce_chat_id(library_ch), photo=cover_file_id, caption=cov_cap, parse_mode="HTML", disable_notification=True)
            lib_cover_id = int(lcov.message_id)
            if str(main_ch) != str(library_ch):
                mcov = await bot.send_photo(chat_id=coerce_chat_id(main_ch), photo=cover_file_id, caption=cov_cap, parse_mode="HTML", disable_notification=True)
                main_cover_id = int(mcov.message_id)
            else: main_cover_id = lib_cover_id
        sent_lib, sent_main = [], []
        for idx, item in enumerate(files):
            cap = caption if idx == 0 else None
            m_l = await _send_media_helper(bot, library_ch, item, cap)
            sent_lib.append(m_l)
            if str(main_ch) != str(library_ch):
                m_m = await _send_media_helper(bot, main_ch, item, cap)
                sent_main.append(int(m_m.message_id))
            else: sent_main.append(int(m_l.message_id))
        lib_msg_id, main_msg_id = int(sent_lib[0].message_id), int(sent_main[0])
        file_id_saved, content_type_saved = str(files[0].get("file_id") or ""), str(files[0].get("content_type") or "document")
        main_url = build_post_url(main_ch, getattr(config, "main_channel_username", None), main_msg_id)
        lib_url = build_post_url(library_ch, getattr(config, "index_channel_username", None), lib_msg_id)
        post_url = main_url or lib_url
    shared_gid = uuid.uuid4().hex[:12] if len(subjects_objs) > 1 else ""
    for s_obj in subjects_objs:
        await hub_db.upsert_exam_summary_v2(
            db_path=db_path, bundle_id=bundle_id, subject_id=int(s_obj["id"]), branch=branch,
            title=f"الملخص الشامل - {s_obj['name']}", post_url=post_url, channel_id=library_ch,
            message_id=lib_msg_id, main_message_id=main_msg_id, file_id=file_id_saved,
            content_type=content_type_saved, cover_file_id=cover_file_id,
            cover_message_id=lib_cover_id, main_cover_message_id=main_cover_id,
            shared_group_id=shared_gid, include_individual=include_individual,
            source_type=source_type_saved, created_by=created_by,
        )
    return await sync_bundle_unified_post(bot, db_path, bundle_id, allow_initial_publish=False)

async def delete_summary_and_sync(bot: Bot, db_path: str, summary_id: int, sync_after: bool = True) -> bool:
    rec = await hub_db.get_exam_summary_by_id(db_path, summary_id)
    if not rec: return False
    bundle_id = int(rec["bundle_id"])
    await hub_db.delete_exam_summary_by_id(db_path, summary_id)
    async with hub_db.get_db(db_path) as conn:
        other = await hub_db._fetchone(conn, "SELECT id FROM exam_summaries WHERE message_id = ? AND message_id > 0 LIMIT 1;", (int(rec.get("message_id") or 0),))
    if not other:
        lib_ch = str(rec.get("channel_id") or getattr(config, "index_channel_id", "") or "")
        main_ch = str(config.main_channel_id or "")
        for ch, mid in [(lib_ch, int(rec.get("message_id") or 0)), (lib_ch, int(rec.get("cover_message_id") or 0)), (main_ch, int(rec.get("main_message_id") or 0)), (main_ch, int(rec.get("main_cover_message_id") or 0))]:
            if ch and mid > 0:
                try: await bot.delete_message(chat_id=coerce_chat_id(ch), message_id=mid)
                except Exception: pass
    if sync_after:
        await sync_bundle_unified_post(bot, db_path, bundle_id, allow_initial_publish=False)
    return True

async def delete_bundle_and_sync(bot: Bot, db_path: str, bundle_id: int) -> bool:
    bundle = await hub_db.get_bundle(db_path, bundle_id)
    if not bundle: return False
    for s in await hub_db.get_bundle_summaries(db_path, bundle_id):
        try: await delete_summary_and_sync(bot, db_path, int(s["id"]), sync_after=False)
        except Exception: pass
    ch = str(bundle.get("channel_id") or config.main_channel_id or "")
    for mid in {int(bundle.get("photo_message_id") or 0), int(bundle.get("schedule_message_id") or 0)}:
        if ch and mid > 0:
            try: await bot.delete_message(chat_id=coerce_chat_id(ch), message_id=mid)
            except Exception: pass
    await hub_db.delete_bundle_permanently(db_path, bundle_id)
    return True

async def sync_stage_course_bundles(bot: Bot, db_path: str, academic_year: int, course: int) -> None:
    async with hub_db.get_db(db_path) as conn:
        rows = await hub_db._fetchall(conn, "SELECT id FROM exam_bundles WHERE academic_year = ? AND course = ? AND is_active = 1 AND schedule_message_id > 0;", (int(academic_year), int(course)))
    for r in rows:
        try: await sync_bundle_unified_post(bot, db_path, int(r["id"]), allow_initial_publish=False)
        except Exception: pass

__all__ = [
    "SaveAndSyncResult", "branch_label", "college_label", "course_label",
    "create_draft_college_bundle", "delete_bundle_and_sync", "delete_summary_and_sync",
    "exam_label", "extract_first_url", "normalize_subject_name", "parse_post_location",
    "publish_comprehensive_summary_v2", "render_bundle_admin_details",
    "render_bundle_structured_post", "render_exam_summary_caption_v2",
    "short_exam_label", "sync_bundle_unified_post", "sync_stage_course_bundles",
    "toggle_subject_individual_summaries", "valid_http_url", "year_label",
]


def render_unified_bank_post(published_bundles: list[dict]) -> str:
    """توليد رسالة بنك الملخصات الموحدة بتصميم الاقتباسات مع خط فاصل بين الكليتين."""
    STATIC_P1 = {
        ("mid", 1): "https://t.me/ex_roll/1491",
        ("final", 1): "https://t.me/ex_roll/1493",
        ("mid", 2): "https://t.me/ex_roll/1495",
        ("final", 2): "https://t.me/ex_roll/1497",
    }
    
    b_map: dict[tuple[str, int, int, str], str] = {}
    for b in published_bundles:
        sm = str(b.get("scope_mode") or "excellence").lower()
        col = "ai" if ("ai" in sm or "ذكاء" in sm) else "excellence"
        y = int(b.get("academic_year") or 2)
        c = int(b.get("course") or 1)
        et = str(b.get("exam_type") or "mid").lower()
        u = str(b.get("post_url") or "").strip()
        if u:
            b_map[(col, y, c, et)] = u

    if ("excellence", 2, 1, "mid") not in b_map:
        b_map[("excellence", 2, 1, "mid")] = "https://t.me/ex_roll/1676"

    lines = [
        "📁 <b>بنك الملخصات (الميد والفاينل)</b>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]

    colleges = [
        ("excellence", "1- كلية التميز"),
        ("ai", "2- كلية الذكاء الاصطناعي"),
    ]

    for idx, (col_key, col_title) in enumerate(colleges):
        # إضافة خط فاصل صغير قبل الكلية الثانية
        if idx > 0:
            lines.append("──────────\n")

        lines.append(f"<b>{col_title}</b>\n")
        
        # المرحلة الأولى
        lines.append("<blockquote>🎓 <b>المرحلة الأولى</b></blockquote>")
        m1_c1_mid = f'<a href="{STATIC_P1[("mid", 1)]}">[ المد ]</a>'
        m1_c1_fin = f'<a href="{STATIC_P1[("final", 1)]}">[ الفاينل ]</a>'
        m1_c2_mid = f'<a href="{STATIC_P1[("mid", 2)]}">[ المد ]</a>'
        m1_c2_fin = f'<a href="{STATIC_P1[("final", 2)]}">[ الفاينل ]</a>'
        lines.append(f"• الكورس الأول: - {m1_c1_mid} • {m1_c1_fin}")
        lines.append(f"• الكورس الثاني: - {m1_c2_mid} • {m1_c2_fin}\n")

        # المرحلة الثانية
        lines.append("<blockquote>🎓 <b>المرحلة الثانية</b></blockquote>")
        m2_c1_mid_url = b_map.get((col_key, 2, 1, "mid"))
        m2_c1_fin_url = b_map.get((col_key, 2, 1, "final"))

        m2_c1_mid_str = f'<a href="{m2_c1_mid_url}">[ المد ]</a>' if m2_c1_mid_url else "<i>[ المد — مغلق 🔒 ]</i>"
        m2_c1_fin_str = f'<a href="{m2_c1_fin_url}">[ الفاينل ]</a>' if m2_c1_fin_url else "<i>[ الفاينل — مغلق 🔒 ]</i>"
        lines.append(f"• الكورس الأول: - {m2_c1_mid_str} • {m2_c1_fin_str}")

        m2_c2_mid_url = b_map.get((col_key, 2, 2, "mid"))
        m2_c2_fin_url = b_map.get((col_key, 2, 2, "final"))
        if m2_c2_mid_url or m2_c2_fin_url:
            m2_c2_mid_str = f'<a href="{m2_c2_mid_url}">[ المد ]</a>' if m2_c2_mid_url else "<i>[ المد — مغلق 🔒 ]</i>"
            m2_c2_fin_str = f'<a href="{m2_c2_fin_url}">[ الفاينل ]</a>' if m2_c2_fin_url else "<i>[ الفاينل — مغلق 🔒 ]</i>"
            lines.append(f"• الكورس الثاني: - {m2_c2_mid_str} • {m2_c2_fin_str}\n")
        else:
            lines.append("• الكورس الثاني: - <i>مغلق 🔒</i>\n")

    lines.append("━━━━━━━━━━━━━━━━━━━━")
    lines.append("<blockquote>🔒 <b>المرحلة الثالثة — مغلق</b></blockquote>\n")
    lines.append("<blockquote>🔒 <b>المرحلة الرابعة — مغلقة</b></blockquote>")

    return "\n".join(lines).strip()


async def sync_exam_bank_post(bot: Bot, db_path: str) -> bool:
    """تحديث رسالة بنك الملخصات (1489) بالقناة تلقائياً."""
    try:
        msg_id_str = await hub_db.get_hub_setting(db_path, "bank_message_id", "1489")
        chan_id_str = await hub_db.get_hub_setting(db_path, "bank_channel_id", "-1002919429244")
        if not msg_id_str or not chan_id_str:
            return False
        msg_id = int(msg_id_str)
        chan_target = int(chan_id_str) if (chan_id_str.startswith("-") and chan_id_str[1:].isdigit()) else chan_id_str

        bundles = await hub_db.get_all_published_bundles(db_path)
        text = render_unified_bank_post(bundles)

        await bot.edit_message_text(
            chat_id=chan_target,
            message_id=msg_id,
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        logger.info(f"Exam bank post {msg_id} synced successfully.")
        return True
    except Exception as e:
        logger.warning(f"Could not auto-sync bank post: {e}")
        return False
