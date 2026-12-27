import asyncio
import html
import logging
import re
import unicodedata
import uuid
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InputMediaDocument, InputMediaPhoto, Message

from config import config
from database import exam_hub as hub_db
from bot.utils.telegram import build_post_url

CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096
MAX_ALBUM_FILES = 10

EXAM_LABELS = {
    "mid": "امتحان المد",
    "final": "امتحان الفاينل",
    "quiz": "امتحان كويز",
    "review": "ملخص مراجعة",
}
SHORT_EXAM_LABELS = {
    "mid": "المد",
    "final": "الفاينل",
    "quiz": "كويز",
    "review": "مراجعة",
}
YEAR_LABELS = {1: "المرحلة الأولى", 2: "المرحلة الثانية", 3: "المرحلة الثالثة", 4: "المرحلة الرابعة"}
COURSE_LABELS = {1: "الكورس الأول", 2: "الكورس الثاني"}
BRANCH_LABELS = {"theory": "نظري", "lab": "عملي"}
COLLEGE_LABELS = {"excellence": "كلية التميز", "ai": "كلية الذكاء الاصطناعي"}

URL_RE = re.compile(r"https?://[^\s<>\]\[\)]+", re.IGNORECASE)
ARABIC_MARKS_RE = re.compile(r"[\u064b-\u065f\u0670\u0640]")
_INVISIBLE_CHARS_RE = re.compile(
    r"[\u00ad\u034f\u061c\u115f\u1160\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\u2800\u3164\ufeff\uffa0]"
)
_PUB_LINK_PATTERNS = (
    re.compile(r"https?://\S+", re.IGNORECASE),
    re.compile(r"(?:www\.)?t\.me/\S*", re.IGNORECASE),
    re.compile(r"(?:www\.)?telegram\.me/\S*", re.IGNORECASE),
    re.compile(r"tg://\S*", re.IGNORECASE),
    re.compile(r"@[A-Za-z0-9_]*"),
)

_bundle_locks: dict[int, asyncio.Lock] = {}
logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SaveAndSyncResult:
    added: int = 0
    updated: int = 0
    caption_synced: bool = True
    warning: str = ""
    summary_id: int = 0
    post_url: str = ""
    replaced_in_place: bool = False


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
    if not v or any(c.isspace() for c in v):
        return False
    try:
        parsed = urlsplit(v)
        return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)
    except ValueError:
        return False


def coerce_chat_id(value: str | int) -> str | int:
    if isinstance(value, int):
        return value
    t = str(value or "").strip()
    return int(t) if (t.startswith("-") and t[1:].isdigit()) or t.isdigit() else t


def exam_label(exam_type: str) -> str:
    return EXAM_LABELS.get(str(exam_type).lower(), "امتحان المد")


def short_exam_label(exam_type: str) -> str:
    return SHORT_EXAM_LABELS.get(str(exam_type).lower(), "المد")


def branch_label(branch: str) -> str:
    return BRANCH_LABELS.get(str(branch).lower(), "نظري")


def college_label(scope_mode: str, fallback: str = "") -> str:
    return COLLEGE_LABELS.get(str(scope_mode).lower(), fallback or "كلية التميز")


def year_label(year: int) -> str:
    return YEAR_LABELS.get(int(year), f"المرحلة {year}")


def course_label(course: int) -> str:
    return COURSE_LABELS.get(int(course), f"الكورس {course}")


def normalize_subject_name(value: str) -> str:
    t = unicodedata.normalize("NFKC", str(value or ""))
    t = ARABIC_MARKS_RE.sub("", t).translate(str.maketrans("أإآٱىة", "اااايه")).casefold()
    return " ".join(re.sub(r"[^0-9a-z\u0600-\u06ff]+", " ", t).split())


def extract_first_url(text: str) -> str:
    m = URL_RE.search(str(text or ""))
    return m.group(0).rstrip(".,،؛;!") if m else ""


def parse_post_location(url: str) -> tuple[str, int]:
    if not valid_http_url(url):
        return "", 0
    parts = [p for p in urlsplit(url).path.split("/") if p]
    if len(parts) >= 3 and parts[0] == "c" and parts[-1].isdigit():
        return f"-100{parts[1]}", int(parts[-1])
    if len(parts) >= 2 and parts[-1].isdigit():
        return f"@{parts[-2]}", int(parts[-1])
    return "", 0


def sanitize_publisher_name(raw: str | None) -> str | None:
    """Sanitize display name only (never username): strip control/invisible chars, URLs, t.me, tg://, and @ handles."""
    if raw is None:
        return None
    text = unicodedata.normalize("NFKC", str(raw))
    # Strip all Unicode control/format/invisible characters
    text = "".join(
        ch for ch in text if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Cn")
    )
    text = _INVISIBLE_CHARS_RE.sub("", text)

    # Strip links, Telegram URLs, and @handles (run twice to guarantee no re-formed patterns)
    for _ in range(2):
        for pat in _PUB_LINK_PATTERNS:
            text = pat.sub(" ", text)
        text = text.replace("@", " ")

    text = " ".join(text.split()).strip()
    if not text:
        return None
    text = text[:60].strip()
    return text or None


def render_bundle_admin_details(bundle: dict) -> str:
    pub_state = (
        "منشورة بالقناة ✅"
        if int(bundle.get("schedule_message_id") or 0) > 0
        else "مسودة (غير منشورة بعد — اضغط نشر الحزمة بالقناة) 📝"
    )
    has_photo = "مرفقة 🖼️" if str(bundle.get("schedule_file_id") or "").strip() else "بدون صورة جدول"
    col_lbl = college_label(str(bundle.get("scope_mode") or "excellence"), str(bundle.get("department_name") or ""))
    short_exam = short_exam_label(str(bundle.get("exam_type") or "mid"))
    return "\n".join(
        [
            f"• <b>حزمة ملخصات {short_exam} — {html.escape(col_lbl)}</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"• الكلية: <b>{html.escape(col_lbl)}</b>",
            f"📚 المرحلة والكورس: <b>{year_label(int(bundle['academic_year']))} — {course_label(int(bundle['course']))}</b>",
            f"• صورة جدول الامتحان: <b>{has_photo}</b>",
            f"• حالة النشر بالقناة: <b>{pub_state}</b>",
            f"• عدد المواد المضافة بالحزمة: <b>{int(bundle.get('summary_count') or 0)}</b>",
        ]
    )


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


def render_exam_summary_caption_v2(
    bundle: dict,
    subject: dict,
    branch: str = "theory",
    department_names: list[str] | None = None,
    publisher_name: str | None = None,
) -> str:
    exam_type = str(bundle.get("exam_type") or "mid").lower()
    short_exam = short_exam_label(exam_type)
    br_lbl = branch_label(branch)
    subj_name = str(subject.get("name") or "المادة").strip()
    col_lbl = college_label(str(bundle.get("scope_mode") or "excellence"))
    depts = list(dict.fromkeys(str(d).strip() for d in (department_names or []) if str(d or "").strip()))
    if not depts and subject.get("department_name"):
        depts = [str(subject["department_name"])]
    dept_line = (
        f"• الأقسام: <b>{' • '.join(html.escape(d) for d in depts)}</b>"
        if len(depts) > 1
        else (f"• <b>القسم:</b> <b>{html.escape(depts[0])}</b>" if depts else "")
    )
    y_str, c_str = year_label(int(bundle.get("academic_year") or 1)), course_label(int(bundle.get("course") or 1))
    bundle_url = str(bundle.get("post_url") or "").strip()

    # نقطة خضراء للمد، ونقطة حمراء للفاينل
    dot = "🔴" if ("final" in exam_type or "فاينل" in exam_type) else "🟢"

    lines = [
        f"• <b>{html.escape(subj_name)} | {br_lbl}</b>",
        f"{dot} <b>ملخص شامل - {short_exam} ({html.escape(col_lbl)})</b>",
    ]
    if dept_line:
        lines.append(dept_line)
    lines.append(f"• {html.escape(y_str)} — {html.escape(c_str)}")
    if valid_http_url(bundle_url):
        # خط فاصل مختصر
        lines.append("━━━")
        lines.append(
            f'• <a href="{html.escape(bundle_url, quote=True)}">العودة إلى ملخصات {short_exam} ({html.escape(col_lbl)})</a>'
        )
    clean_pub = sanitize_publisher_name(publisher_name)
    if clean_pub:
        lines.append(f"✍️ نُشر بواسطة: <b>{html.escape(clean_pub)}</b>")
    return _safe_truncate_html("\n".join(lines), 1020)


async def save_summary_as_draft_v2(
    db_path: str,
    bundle_id: int,
    primary_subject_id: int,
    target_subject_ids: list[int],
    branch: str,
    file_id: str = "",
    content_type: str = "document",
    cover_file_id: str = "",
    ready_link: str = "",
    include_individual: int | None = None,
    created_by: int = 0,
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
            db_path=db_path,
            bundle_id=bundle_id,
            subject_id=int(s_obj["id"]),
            branch=branch,
            title=f"الملخص الشامل - {s_obj['name']}",
            post_url=post_url,
            channel_id="",
            message_id=0,
            main_message_id=0,
            file_id=str(file_id or "").strip(),
            content_type=content_type,
            cover_file_id=str(cover_file_id or "").strip(),
            cover_message_id=0,
            main_cover_message_id=0,
            shared_group_id=shared_gid,
            include_individual=include_individual,
            source_type=src_type,
            created_by=created_by,
        )
    return True


async def publish_pending_draft_summaries(bot: Bot, db_path: str, bundle_id: int) -> int:
    """نشر جميع ملفات الملخصات الشاملة المعلقة كمسودات عند اعتماد ونشر الحزمة."""
    bundle = await hub_db.get_bundle(db_path, bundle_id)
    if not bundle:
        return 0
    sums = await hub_db.get_bundle_summaries(db_path, bundle_id)
    pending = [s for s in sums if str(s.get("file_id") or "").strip() and int(s.get("message_id") or 0) == 0]
    if not pending:
        return 0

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
                bot=bot,
                db_path=db_path,
                bundle_id=bundle_id,
                primary_subject_id=primary_sid,
                target_subject_ids=target_sids,
                branch=branch,
                files=files_list,
                cover_file_id=cover_fid,
                ready_link="",
                include_individual=inc_indiv,
                created_by=int(first.get("created_by") or 0),
            )
            published_count += len(group_items)
        except Exception as e:
            logger.error(f"Failed to auto-publish draft summary group {gid}: {e}")

    return published_count


async def sync_bundle_unified_post(
    bot: Bot, db_path: str, bundle_id: int, allow_initial_publish: bool = False
) -> SaveAndSyncResult:
    bundle = await hub_db.get_bundle(db_path, bundle_id)
    if not bundle or not int(bundle.get("is_active") or 0):
        return SaveAndSyncResult(caption_synced=False, warning="الحزمة غير فعالة.")
    sched_mid = int(bundle.get("schedule_message_id") or 0)
    if sched_mid == 0 and not allow_initial_publish:
        return SaveAndSyncResult(
            caption_synced=False,
            warning="الحزمة محفوظة كمسودة؛ اضغط زر نشر الحزمة بالقناة لاعتمادها.",
        )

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
    short_photo_cap = (
        f"📅 <b>جدول امتحانات {short_exam} — {html.escape(col_lbl)} | "
        f"{year_label(int(bundle['academic_year']))} ({course_label(int(bundle['course']))})</b>"
    )

    try:
        if photo_fid:
            if text_len <= CAPTION_LIMIT:
                if photo_mid > 0 and sched_mid > 0 and photo_mid != sched_mid:
                    try:
                        await bot.delete_message(chat_id=channel_id, message_id=sched_mid)
                    except Exception:
                        pass
                    sched_mid, photo_mid = photo_mid, 0
                if sched_mid > 0:
                    try:
                        await bot.edit_message_caption(
                            chat_id=channel_id, message_id=sched_mid, caption=text, parse_mode="HTML"
                        )
                    except TelegramBadRequest as e:
                        if "message is not modified" not in str(e).lower():
                            sent = await bot.send_photo(
                                chat_id=channel_id,
                                photo=photo_fid,
                                caption=text,
                                parse_mode="HTML",
                                disable_notification=True,
                            )
                            sched_mid = sent.message_id
                else:
                    sent = await bot.send_photo(
                        chat_id=channel_id,
                        photo=photo_fid,
                        caption=text,
                        parse_mode="HTML",
                        disable_notification=True,
                    )
                    sched_mid = sent.message_id
                photo_mid = 0
            else:
                if photo_mid == 0 and sched_mid > 0:
                    try:
                        await bot.edit_message_caption(
                            chat_id=channel_id, message_id=sched_mid, caption=short_photo_cap, parse_mode="HTML"
                        )
                        photo_mid, sched_mid = sched_mid, 0
                    except Exception:
                        sched_mid = 0
                if photo_mid == 0:
                    p_sent = await bot.send_photo(
                        chat_id=channel_id,
                        photo=photo_fid,
                        caption=short_photo_cap,
                        parse_mode="HTML",
                        disable_notification=True,
                    )
                    photo_mid = p_sent.message_id
                if sched_mid > 0:
                    try:
                        await bot.edit_message_text(
                            chat_id=channel_id,
                            message_id=sched_mid,
                            text=text,
                            parse_mode="HTML",
                            disable_web_page_preview=True,
                        )
                    except TelegramBadRequest as e:
                        if "message is not modified" not in str(e).lower():
                            t_sent = await bot.send_message(
                                chat_id=channel_id,
                                text=text,
                                parse_mode="HTML",
                                disable_web_page_preview=True,
                                disable_notification=True,
                                reply_to_message_id=photo_mid,
                            )
                            sched_mid = t_sent.message_id
                else:
                    t_sent = await bot.send_message(
                        chat_id=channel_id,
                        text=text,
                        parse_mode="HTML",
                        disable_web_page_preview=True,
                        disable_notification=True,
                        reply_to_message_id=photo_mid,
                    )
                    sched_mid = t_sent.message_id
        else:
            if sched_mid > 0:
                try:
                    await bot.edit_message_text(
                        chat_id=channel_id,
                        message_id=sched_mid,
                        text=text,
                        parse_mode="HTML",
                        disable_web_page_preview=True,
                    )
                except TelegramBadRequest as e:
                    if "message is not modified" not in str(e).lower():
                        sent = await bot.send_message(
                            chat_id=channel_id,
                            text=text,
                            parse_mode="HTML",
                            disable_web_page_preview=True,
                            disable_notification=True,
                        )
                        sched_mid = sent.message_id
            else:
                sent = await bot.send_message(
                    chat_id=channel_id,
                    text=text,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                    disable_notification=True,
                )
                sched_mid = sent.message_id

        new_url = build_post_url(channel_id, username, sched_mid)
        async with hub_db.get_db(db_path) as conn:
            await conn.execute(
                "UPDATE exam_bundles SET photo_message_id=?, schedule_message_id=?, post_url=?, updated_at=CURRENT_TIMESTAMP WHERE id=?;",
                (int(photo_mid), int(sched_mid), new_url, bundle_id),
            )
            await conn.commit()
        return SaveAndSyncResult(caption_synced=True, post_url=new_url)
    except Exception as err:
        return SaveAndSyncResult(caption_synced=False, warning=str(err))


async def create_draft_college_bundle(
    db_path: str,
    scope_mode: str,
    academic_year: int,
    course: int,
    exam_type: str,
    photo_file_id: str = "",
    created_by: int = 0,
) -> dict:
    bundle = await hub_db.get_or_create_bundle(
        db_path=db_path,
        college_scope=scope_mode,
        academic_year=academic_year,
        course=course,
        exam_type=exam_type,
        created_by=created_by,
        channel_id=str(config.main_channel_id),
    )
    if photo_file_id and bundle.get("id"):
        await hub_db.update_bundle_schedule(db_path, int(bundle["id"]), photo_file_id)
        return await hub_db.get_bundle(db_path, int(bundle["id"])) or bundle
    return bundle


async def toggle_subject_individual_summaries(
    bot: Bot,
    db_path: str,
    bundle_id: int,
    target_subject_ids: list[int],
    branch: str,
    enable: bool = True,
    created_by: int = 0,
) -> SaveAndSyncResult:
    for sid in dict.fromkeys(int(x) for x in target_subject_ids if int(x) > 0):
        s_obj = await hub_db.get_subject(db_path, sid)
        if not s_obj:
            continue
        await hub_db.upsert_exam_summary_v2(
            db_path=db_path,
            bundle_id=bundle_id,
            subject_id=sid,
            branch=branch,
            title=f"ملخصات {s_obj['name']}",
            post_url="",
            include_individual=1 if enable else 0,
            created_by=created_by,
        )
    return await sync_bundle_unified_post(bot, db_path, bundle_id, allow_initial_publish=False)


async def _send_media_helper(bot: Bot, channel_id: str | int, item: dict, caption: str | None = None) -> Message:
    kw: dict[str, Any] = {"chat_id": coerce_chat_id(channel_id), "disable_notification": True}
    if caption:
        kw.update(caption=caption, parse_mode="HTML")
    fid, ctype = str(item.get("file_id") or ""), str(item.get("content_type") or "document").lower()
    if ctype == "photo":
        return await bot.send_photo(photo=fid, **kw)
    if ctype == "video":
        return await bot.send_video(video=fid, **kw)
    if ctype == "audio":
        return await bot.send_audio(audio=fid, **kw)
    if ctype == "voice":
        return await bot.send_voice(voice=fid, **kw)
    return await bot.send_document(document=fid, **kw)


def _validate_document_album(files: list[dict]) -> list[dict]:
    if not files:
        raise ValueError("يجب إرفاق ملف واحد على الأقل.")
    if len(files) > MAX_ALBUM_FILES:
        raise ValueError(f"الحد الأقصى لعدد الملفات في الملخص الواحد هو {MAX_ALBUM_FILES} ملفات.")
    normalized: list[dict] = []
    for item in files:
        fid = str(item.get("file_id") or "").strip()
        ctype = str(item.get("content_type") or "document").strip().lower()
        fname = str(item.get("file_name") or "").strip()
        if not fid:
            raise ValueError("أحد الملفات المرفقة لا يحتوي على معرّف صالح (file_id).")
        if ctype != "document":
            raise ValueError(
                "يُسمح فقط بإرسال ملفات المستندات (Document) في الملخصات دون خلط مع الصور المضغوطة."
            )
        normalized.append({"file_id": fid, "content_type": "document", "file_name": fname})
    return normalized


async def _send_document_album_to_channel(
    bot: Bot, channel_id: str | int, files: list[dict], caption: str
) -> list[Message]:
    target = coerce_chat_id(channel_id)
    if len(files) == 1:
        msg = await bot.send_document(
            chat_id=target,
            document=files[0]["file_id"],
            caption=caption,
            parse_mode="HTML",
            disable_notification=True,
        )
        return [msg]

    media_list: list[InputMediaDocument] = []
    last_idx = len(files) - 1
    for idx, f in enumerate(files):
        if idx == last_idx:
            media_list.append(
                InputMediaDocument(
                    media=f["file_id"],
                    caption=caption,
                    parse_mode="HTML",
                )
            )
        else:
            media_list.append(InputMediaDocument(media=f["file_id"], caption=None))
    sent = await bot.send_media_group(
        chat_id=target,
        media=media_list,
        disable_notification=True,
    )
    return list(sent)


def _collect_summary_message_targets(
    rec: dict,
    file_rows: list[dict],
    default_lib_ch: str,
    default_main_ch: str,
) -> set[tuple[str, int]]:
    targets: set[tuple[str, int]] = set()
    lib_ch = str(rec.get("channel_id") or default_lib_ch or "")
    main_ch = str(default_main_ch or "")

    for fr in file_rows:
        f_lib_ch = str(fr.get("channel_id") or lib_ch)
        f_lib_mid = int(fr.get("message_id") or 0)
        if f_lib_ch and f_lib_mid > 0:
            targets.add((f_lib_ch, f_lib_mid))
        f_main_ch = str(fr.get("main_channel_id") or main_ch)
        f_main_mid = int(fr.get("main_message_id") or 0)
        if f_main_ch and f_main_mid > 0:
            targets.add((f_main_ch, f_main_mid))

    for ch, mid in (
        (lib_ch, int(rec.get("message_id") or 0)),
        (lib_ch, int(rec.get("lib_first_message_id") or 0)),
        (lib_ch, int(rec.get("lib_caption_message_id") or 0)),
        (lib_ch, int(rec.get("cover_message_id") or 0)),
        (main_ch, int(rec.get("main_message_id") or 0)),
        (main_ch, int(rec.get("first_message_id") or 0)),
        (main_ch, int(rec.get("caption_message_id") or 0)),
        (main_ch, int(rec.get("main_cover_message_id") or 0)),
    ):
        if ch and mid > 0:
            targets.add((ch, mid))
    return targets


async def publish_summary_album(
    bot: Bot,
    db_path: str,
    *,
    bundle_id: int,
    subject_id: int,
    files: list[dict],
    branch: str = "theory",
    title: str = "",
    publisher_name: Any = hub_db._UNSET,
    department_names: list[str] | None = None,
    replace_summary_id: int | None = None,
    created_by: int = 0,
    sync_posts: bool = True,
) -> SaveAndSyncResult:
    """Publish or smart-replace a 1..10 Document summary album with caption ONLY on last file (n-1)."""
    clean_files = _validate_document_album(files)
    bundle = await hub_db.get_bundle(db_path, int(bundle_id))
    if not bundle:
        raise ValueError("الحزمة غير موجودة.")
    subject = await hub_db.get_subject(db_path, int(subject_id))
    if not subject:
        raise ValueError("المادة غير موجودة.")

    dept_college = hub_db.get_college_for_department(str(subject.get("department_name") or ""))
    bundle_scope = str(bundle.get("scope_mode") or "").lower()
    if bundle_scope in ("ai", "excellence") and bundle_scope != dept_college:
        raise ValueError("تعارض في نطاق الكلية بين المادة والحزمة المختارة.")

    old_rec: dict | None = None
    old_file_rows: list[dict] = []
    if replace_summary_id:
        old_rec = await hub_db.get_exam_summary_by_id(db_path, int(replace_summary_id))
        if not old_rec:
            raise ValueError("الملخص المراد استبداله غير موجود.")
        old_file_rows = await hub_db.get_summary_files(db_path, int(replace_summary_id))

    if publisher_name is hub_db._UNSET:
        effective_pub = old_rec.get("publisher_name") if old_rec else None
    else:
        effective_pub = sanitize_publisher_name(publisher_name)

    clean_title = " ".join(str(title or "").split()).strip()
    if not clean_title:
        if old_rec and str(old_rec.get("title") or "").strip():
            clean_title = str(old_rec["title"]).strip()
        else:
            clean_title = f"ملخص {subject['name']}"

    dept_names = list(department_names or ([str(subject["department_name"])] if subject.get("department_name") else []))
    caption = render_exam_summary_caption_v2(
        bundle,
        subject,
        branch=branch,
        department_names=dept_names,
        publisher_name=effective_pub,
    )

    library_ch = getattr(config, "index_channel_id", None) or config.main_channel_id
    main_ch = config.main_channel_id
    same_channel = str(main_ch) == str(library_ch)
    main_username = getattr(config, "main_channel_username", None)
    lib_username = getattr(config, "index_channel_username", None)

    # Smart in-place replacement when replacing an existing summary with the SAME file count
    if old_rec:
        in_place_slots: list[tuple[int, int, str, str]] = []
        if old_file_rows and len(old_file_rows) == len(clean_files):
            for fr in old_file_rows:
                m_mid = int(fr.get("main_message_id") or 0)
                l_mid = int(fr.get("message_id") or 0)
                if m_mid <= 0 and same_channel:
                    m_mid = l_mid
                if l_mid <= 0 and same_channel:
                    l_mid = m_mid
                if m_mid > 0 and (same_channel or l_mid > 0):
                    in_place_slots.append(
                        (
                            m_mid,
                            l_mid,
                            str(fr.get("main_channel_id") or main_ch),
                            str(fr.get("channel_id") or library_ch),
                        )
                    )
        elif not old_file_rows and len(clean_files) == 1:
            m_mid = int(old_rec.get("first_message_id") or old_rec.get("main_message_id") or 0)
            l_mid = int(old_rec.get("lib_first_message_id") or old_rec.get("message_id") or 0)
            if m_mid <= 0 and same_channel:
                m_mid = l_mid
            if l_mid <= 0 and same_channel:
                l_mid = m_mid
            if m_mid > 0 and (same_channel or l_mid > 0):
                in_place_slots.append((m_mid, l_mid, str(main_ch), str(old_rec.get("channel_id") or library_ch)))

        if len(in_place_slots) == len(clean_files):
            in_place_ok = True
            last_idx = len(clean_files) - 1
            for idx, (f_item, (m_mid, l_mid, slot_main_ch, slot_lib_ch)) in enumerate(
                zip(clean_files, in_place_slots)
            ):
                media_obj = (
                    InputMediaDocument(media=f_item["file_id"], caption=caption, parse_mode="HTML")
                    if idx == last_idx
                    else InputMediaDocument(media=f_item["file_id"], caption=None)
                )
                try:
                    await bot.edit_message_media(
                        chat_id=coerce_chat_id(slot_main_ch),
                        message_id=m_mid,
                        media=media_obj,
                    )
                except TelegramBadRequest as err:
                    if "message is not modified" not in str(err).lower():
                        logger.info("In-place summary media edit failed on main_ch (%s); falling back to repost.", err)
                        in_place_ok = False
                        break
                if not same_channel and l_mid > 0 and str(slot_lib_ch) != str(slot_main_ch):
                    try:
                        await bot.edit_message_media(
                            chat_id=coerce_chat_id(slot_lib_ch),
                            message_id=l_mid,
                            media=media_obj,
                        )
                    except TelegramBadRequest as err:
                        if "message is not modified" not in str(err).lower():
                            logger.info("In-place summary media edit failed on lib_ch (%s); falling back to repost.", err)
                            in_place_ok = False
                            break

            if in_place_ok:
                first_mid = in_place_slots[0][0]
                cap_mid = in_place_slots[-1][0]
                lib_first_mid = in_place_slots[0][1]
                lib_cap_mid = in_place_slots[-1][1]
                preserved_url = str(old_rec.get("post_url") or "").strip() or build_post_url(
                    main_ch, main_username, first_mid
                )
                await hub_db.update_exam_summary(
                    db_path,
                    int(old_rec["id"]),
                    title=clean_title,
                    file_id=clean_files[0]["file_id"],
                    content_type="document",
                    first_message_id=first_mid,
                    caption_message_id=cap_mid,
                    lib_first_message_id=lib_first_mid,
                    lib_caption_message_id=lib_cap_mid,
                    post_url=preserved_url,
                    publisher_name=effective_pub if publisher_name is not hub_db._UNSET else hub_db._UNSET,
                )
                new_file_rows = []
                for idx, (f_item, (m_mid, l_mid, slot_main_ch, slot_lib_ch)) in enumerate(
                    zip(clean_files, in_place_slots), 1
                ):
                    new_file_rows.append(
                        {
                            "position": idx,
                            "file_id": f_item["file_id"],
                            "content_type": "document",
                            "file_name": f_item["file_name"],
                            "channel_id": slot_lib_ch,
                            "message_id": l_mid,
                            "post_url": build_post_url(slot_lib_ch, lib_username, l_mid) if l_mid > 0 else "",
                            "main_channel_id": slot_main_ch,
                            "main_message_id": m_mid,
                            "main_post_url": build_post_url(slot_main_ch, main_username, m_mid) if m_mid > 0 else "",
                            "media_group_id": str(old_file_rows[idx - 1].get("media_group_id") or "")
                            if idx - 1 < len(old_file_rows)
                            else "",
                        }
                    )
                await hub_db.save_summary_files(db_path, int(old_rec["id"]), new_file_rows)
                if sync_posts:
                    await sync_bundle_unified_post(bot, db_path, int(bundle_id), allow_initial_publish=False)
                    await sync_exam_bank_post(bot, db_path)
                return SaveAndSyncResult(
                    updated=1,
                    caption_synced=True,
                    summary_id=int(old_rec["id"]),
                    post_url=preserved_url,
                    replaced_in_place=True,
                )

    # Full send (new summary, additional summary, or fallback delete+repost replacement)
    sent_lib = await _send_document_album_to_channel(bot, library_ch, clean_files, caption)
    if not same_channel:
        sent_main = await _send_document_album_to_channel(bot, main_ch, clean_files, caption)
    else:
        sent_main = sent_lib

    lib_first_mid = int(sent_lib[0].message_id)
    lib_cap_mid = int(sent_lib[-1].message_id)
    first_mid = int(sent_main[0].message_id)
    cap_mid = int(sent_main[-1].message_id)

    main_url = build_post_url(main_ch, main_username, first_mid)
    lib_url = build_post_url(library_ch, lib_username, lib_first_mid)
    post_url = main_url or lib_url

    file_records: list[dict] = []
    for idx, f_item in enumerate(clean_files):
        m_lib = sent_lib[idx]
        m_main = sent_main[idx]
        file_records.append(
            {
                "position": idx + 1,
                "file_id": f_item["file_id"],
                "content_type": "document",
                "file_name": f_item["file_name"],
                "channel_id": str(library_ch),
                "message_id": int(m_lib.message_id),
                "post_url": build_post_url(library_ch, lib_username, int(m_lib.message_id)),
                "main_channel_id": str(main_ch),
                "main_message_id": int(m_main.message_id),
                "main_post_url": build_post_url(main_ch, main_username, int(m_main.message_id)),
                "media_group_id": str(getattr(m_main, "media_group_id", "") or getattr(m_lib, "media_group_id", "") or ""),
            }
        )

    if old_rec:
        summary_id = int(old_rec["id"])
        old_targets = _collect_summary_message_targets(
            old_rec, old_file_rows, str(library_ch), str(main_ch)
        )
        new_targets = {
            (str(library_ch), int(m.message_id)) for m in sent_lib
        } | {
            (str(main_ch), int(m.message_id)) for m in sent_main
        }
        await hub_db.update_exam_summary(
            db_path,
            summary_id,
            bundle_id=int(bundle_id),
            subject_id=int(subject_id),
            branch=branch,
            title=clean_title,
            post_url=post_url,
            channel_id=str(library_ch),
            message_id=lib_first_mid,
            main_message_id=first_mid,
            first_message_id=first_mid,
            caption_message_id=cap_mid,
            lib_first_message_id=lib_first_mid,
            lib_caption_message_id=lib_cap_mid,
            file_id=clean_files[0]["file_id"],
            content_type="document",
            college_scope=dept_college,
            publisher_name=effective_pub if publisher_name is not hub_db._UNSET else hub_db._UNSET,
        )
        await hub_db.save_summary_files(db_path, summary_id, file_records)

        # Delete every old message individually so one failure never orphans the rest
        for ch, mid in old_targets - new_targets:
            try:
                await bot.delete_message(chat_id=coerce_chat_id(ch), message_id=mid)
            except Exception:
                pass
        res = SaveAndSyncResult(
            updated=1,
            caption_synced=True,
            summary_id=summary_id,
            post_url=post_url,
            replaced_in_place=False,
        )
    else:
        summary_id = await hub_db.insert_exam_summary(
            db_path=db_path,
            bundle_id=int(bundle_id),
            subject_id=int(subject_id),
            branch=branch,
            title=clean_title,
            post_url=post_url,
            channel_id=str(library_ch),
            message_id=lib_first_mid,
            main_message_id=first_mid,
            first_message_id=first_mid,
            caption_message_id=cap_mid,
            lib_first_message_id=lib_first_mid,
            lib_caption_message_id=lib_cap_mid,
            file_id=clean_files[0]["file_id"],
            content_type="document",
            source_type="upload",
            created_by=created_by,
            publisher_name=effective_pub,
            college_scope=dept_college,
        )
        await hub_db.save_summary_files(db_path, summary_id, file_records)
        res = SaveAndSyncResult(
            added=1,
            caption_synced=True,
            summary_id=summary_id,
            post_url=post_url,
            replaced_in_place=False,
        )

    if sync_posts:
        await sync_bundle_unified_post(bot, db_path, int(bundle_id), allow_initial_publish=False)
        await sync_exam_bank_post(bot, db_path)
    return res


async def edit_summary_caption_and_sync(
    bot: Bot,
    db_path: str,
    summary_id: int,
    *,
    new_title: str | None = None,
    publisher_name: Any = hub_db._UNSET,
) -> SaveAndSyncResult:
    """Edit summary title/publisher_name in DB & Telegram caption_message_id (both channels), preserving publisher_name if omitted."""
    rec = await hub_db.get_exam_summary_by_id(db_path, int(summary_id))
    if not rec:
        return SaveAndSyncResult(caption_synced=False, warning="الملخص غير موجود.")

    bundle = await hub_db.get_bundle(db_path, int(rec["bundle_id"]))
    subj = await hub_db.get_subject(db_path, int(rec["subject_id"]))
    if not bundle or not subj:
        return SaveAndSyncResult(caption_synced=False, warning="بيانات الحزمة أو المادة غير مكتملة.")

    if publisher_name is hub_db._UNSET:
        effective_pub = rec.get("publisher_name")
        update_pub = hub_db._UNSET
    else:
        effective_pub = sanitize_publisher_name(publisher_name)
        update_pub = effective_pub

    update_fields: dict[str, Any] = {}
    if new_title is not None:
        clean_title = " ".join(str(new_title).split()).strip()
        if clean_title:
            update_fields["title"] = clean_title

    if update_fields or update_pub is not hub_db._UNSET:
        await hub_db.update_exam_summary(
            db_path,
            int(summary_id),
            publisher_name=update_pub,
            **update_fields,
        )

    caption = render_exam_summary_caption_v2(
        bundle,
        subj,
        branch=str(rec.get("branch") or "theory"),
        department_names=[str(subj["department_name"])] if subj.get("department_name") else None,
        publisher_name=effective_pub,
    )

    main_ch = str(config.main_channel_id or "")
    lib_ch = str(rec.get("channel_id") or getattr(config, "index_channel_id", "") or main_ch)
    main_cap_mid = int(
        rec.get("caption_message_id")
        or rec.get("main_message_id")
        or rec.get("first_message_id")
        or rec.get("message_id")
        or 0
    )
    lib_cap_mid = int(rec.get("lib_caption_message_id") or rec.get("message_id") or 0)

    edited_targets: set[tuple[str, int]] = set()
    warnings: list[str] = []

    for ch, mid in ((main_ch, main_cap_mid), (lib_ch, lib_cap_mid)):
        if not ch or mid <= 0 or (ch, mid) in edited_targets:
            continue
        edited_targets.add((ch, mid))
        try:
            await bot.edit_message_caption(
                chat_id=coerce_chat_id(ch),
                message_id=mid,
                caption=caption,
                parse_mode="HTML",
            )
        except TelegramBadRequest as err:
            if "message is not modified" not in str(err).lower():
                warnings.append(str(err))
        except Exception as err:
            warnings.append(str(err))

    await sync_bundle_unified_post(bot, db_path, int(rec["bundle_id"]), allow_initial_publish=False)
    return SaveAndSyncResult(
        updated=1,
        caption_synced=len(warnings) == 0,
        warning="; ".join(warnings),
        summary_id=int(summary_id),
        post_url=str(rec.get("post_url") or ""),
    )


async def publish_comprehensive_summary_v2(
    bot: Bot,
    db_path: str,
    bundle_id: int,
    primary_subject_id: int,
    target_subject_ids: list[int],
    branch: str,
    files: list[dict],
    cover_file_id: str = "",
    ready_link: str = "",
    include_individual: int | None = None,
    created_by: int = 0,
    publisher_name: str | None = None,
) -> SaveAndSyncResult:
    bundle = await hub_db.get_bundle(db_path, bundle_id)
    if not bundle:
        raise ValueError("الحزمة غير موجودة.")
    all_sids = list(
        dict.fromkeys([int(primary_subject_id)] + [int(x) for x in (target_subject_ids or []) if int(x) > 0])
    )
    subjects_objs, dept_names = [], []
    for sid in all_sids:
        s_obj = await hub_db.get_subject(db_path, sid)
        if s_obj:
            subjects_objs.append(s_obj)
            if s_obj.get("department_name"):
                dept_names.append(str(s_obj["department_name"]))
    primary_subj = subjects_objs[0]
    library_ch = getattr(config, "index_channel_id", None) or config.main_channel_id
    main_ch = config.main_channel_id
    clean_pub = sanitize_publisher_name(publisher_name)
    caption = render_exam_summary_caption_v2(
        bundle,
        primary_subj,
        branch=branch,
        department_names=dept_names,
        publisher_name=clean_pub,
    )
    lib_cover_id = main_cover_id = lib_msg_id = main_msg_id = 0
    lib_cap_id = main_cap_id = 0
    post_url = file_id_saved = ""
    content_type_saved, source_type_saved = "link", "manual"
    sent_file_rows: list[dict] = []

    if ready_link and not files:
        post_url = ready_link.strip()
        _, lib_msg_id = parse_post_location(post_url)
        lib_cap_id = lib_msg_id
    else:
        source_type_saved = "upload"
        if not files and cover_file_id:
            files = [{"file_id": cover_file_id, "content_type": "photo"}]
            cover_file_id = ""
        if cover_file_id:
            cov_cap = f"🖼️ <b>واجهة الملخص الشامل — {html.escape(str(primary_subj['name']))} ({branch_label(branch)})</b>"
            lcov = await bot.send_photo(
                chat_id=coerce_chat_id(library_ch),
                photo=cover_file_id,
                caption=cov_cap,
                parse_mode="HTML",
                disable_notification=True,
            )
            lib_cover_id = int(lcov.message_id)
            if str(main_ch) != str(library_ch):
                mcov = await bot.send_photo(
                    chat_id=coerce_chat_id(main_ch),
                    photo=cover_file_id,
                    caption=cov_cap,
                    parse_mode="HTML",
                    disable_notification=True,
                )
                main_cover_id = int(mcov.message_id)
            else:
                main_cover_id = lib_cover_id

        all_docs = bool(files) and all(str(f.get("content_type") or "document").lower() == "document" for f in files)
        if all_docs and 1 <= len(files) <= MAX_ALBUM_FILES:
            sent_lib_msgs = await _send_document_album_to_channel(bot, library_ch, files, caption)
            if str(main_ch) != str(library_ch):
                sent_main_msgs = await _send_document_album_to_channel(bot, main_ch, files, caption)
            else:
                sent_main_msgs = sent_lib_msgs
            lib_msg_id, lib_cap_id = int(sent_lib_msgs[0].message_id), int(sent_lib_msgs[-1].message_id)
            main_msg_id, main_cap_id = int(sent_main_msgs[0].message_id), int(sent_main_msgs[-1].message_id)
            for idx, item in enumerate(files):
                sent_file_rows.append(
                    {
                        "position": idx + 1,
                        "file_id": str(item.get("file_id") or ""),
                        "content_type": "document",
                        "file_name": str(item.get("file_name") or ""),
                        "channel_id": str(library_ch),
                        "message_id": int(sent_lib_msgs[idx].message_id),
                        "post_url": build_post_url(
                            library_ch, getattr(config, "index_channel_username", None), int(sent_lib_msgs[idx].message_id)
                        ),
                        "main_channel_id": str(main_ch),
                        "main_message_id": int(sent_main_msgs[idx].message_id),
                        "main_post_url": build_post_url(
                            main_ch, getattr(config, "main_channel_username", None), int(sent_main_msgs[idx].message_id)
                        ),
                        "media_group_id": str(getattr(sent_main_msgs[idx], "media_group_id", "") or ""),
                    }
                )
        else:
            sent_lib, sent_main = [], []
            for idx, item in enumerate(files):
                cap = caption if idx == 0 else None
                m_l = await _send_media_helper(bot, library_ch, item, cap)
                sent_lib.append(m_l)
                if str(main_ch) != str(library_ch):
                    m_m = await _send_media_helper(bot, main_ch, item, cap)
                    sent_main.append(int(m_m.message_id))
                else:
                    sent_main.append(int(m_l.message_id))
            lib_msg_id, main_msg_id = int(sent_lib[0].message_id), int(sent_main[0])
            lib_cap_id, main_cap_id = lib_msg_id, main_msg_id

        file_id_saved = str(files[0].get("file_id") or "")
        content_type_saved = str(files[0].get("content_type") or "document")
        main_url = build_post_url(main_ch, getattr(config, "main_channel_username", None), main_msg_id)
        lib_url = build_post_url(library_ch, getattr(config, "index_channel_username", None), lib_msg_id)
        post_url = main_url or lib_url

    shared_gid = uuid.uuid4().hex[:12] if len(subjects_objs) > 1 else ""
    last_summary_id = 0
    for s_obj in subjects_objs:
        sid_saved, _ = await hub_db.upsert_exam_summary_v2(
            db_path=db_path,
            bundle_id=bundle_id,
            subject_id=int(s_obj["id"]),
            branch=branch,
            title=f"الملخص الشامل - {s_obj['name']}",
            post_url=post_url,
            channel_id=library_ch,
            message_id=lib_msg_id,
            main_message_id=main_msg_id,
            first_message_id=main_msg_id or lib_msg_id,
            caption_message_id=main_cap_id or lib_cap_id,
            lib_first_message_id=lib_msg_id,
            lib_caption_message_id=lib_cap_id,
            file_id=file_id_saved,
            content_type=content_type_saved,
            cover_file_id=cover_file_id,
            cover_message_id=lib_cover_id,
            main_cover_message_id=main_cover_id,
            shared_group_id=shared_gid,
            include_individual=include_individual,
            source_type=source_type_saved,
            created_by=created_by,
            publisher_name=clean_pub if publisher_name is not None else hub_db._UNSET,
        )
        last_summary_id = sid_saved
        if sent_file_rows:
            await hub_db.save_summary_files(db_path, sid_saved, sent_file_rows)

    res = await sync_bundle_unified_post(bot, db_path, bundle_id, allow_initial_publish=False)
    res.summary_id = last_summary_id
    res.post_url = post_url
    return res


async def delete_summary_and_sync(bot: Bot, db_path: str, summary_id: int, sync_after: bool = True) -> bool:
    """Orphan-free deletion of all album & legacy messages across main + library channels, then DB cleanup + sync."""
    rec = await hub_db.get_exam_summary_by_id(db_path, int(summary_id))
    if not rec:
        return False
    bundle_id = int(rec["bundle_id"])
    file_rows = await hub_db.get_summary_files(db_path, int(summary_id))

    lib_ch = str(rec.get("channel_id") or getattr(config, "index_channel_id", "") or config.main_channel_id or "")
    main_ch = str(config.main_channel_id or "")
    targets = _collect_summary_message_targets(rec, file_rows, lib_ch, main_ch)

    await hub_db.delete_exam_summary_by_id(db_path, int(summary_id))

    # Avoid deleting any message still shared by another summary row
    other_referenced: set[int] = set()
    if targets:
        async with hub_db.get_db(db_path) as conn:
            other_rows = await hub_db._fetchall(
                conn,
                "SELECT message_id, main_message_id, first_message_id, caption_message_id, lib_first_message_id, lib_caption_message_id FROM exam_summaries;",
            )
            for orow in other_rows:
                for col in (
                    "message_id",
                    "main_message_id",
                    "first_message_id",
                    "caption_message_id",
                    "lib_first_message_id",
                    "lib_caption_message_id",
                ):
                    v = int(orow.get(col) or 0)
                    if v > 0:
                        other_referenced.add(v)
            other_frows = await hub_db._fetchall(
                conn,
                "SELECT message_id, main_message_id FROM exam_summary_files;",
            )
            for ofr in other_frows:
                for col in ("message_id", "main_message_id"):
                    v = int(ofr.get(col) or 0)
                    if v > 0:
                        other_referenced.add(v)

    for ch, mid in targets:
        if mid in other_referenced:
            continue
        try:
            await bot.delete_message(chat_id=coerce_chat_id(ch), message_id=mid)
        except Exception:
            pass

    if sync_after:
        await sync_bundle_unified_post(bot, db_path, bundle_id, allow_initial_publish=False)
        await sync_exam_bank_post(bot, db_path)
    return True


async def delete_bundle_and_sync(bot: Bot, db_path: str, bundle_id: int) -> bool:
    bundle = await hub_db.get_bundle(db_path, bundle_id)
    if not bundle:
        return False
    for s in await hub_db.get_bundle_summaries(db_path, bundle_id):
        try:
            await delete_summary_and_sync(bot, db_path, int(s["id"]), sync_after=False)
        except Exception:
            pass
    ch = str(bundle.get("channel_id") or config.main_channel_id or "")
    for mid in {int(bundle.get("photo_message_id") or 0), int(bundle.get("schedule_message_id") or 0)}:
        if ch and mid > 0:
            try:
                await bot.delete_message(chat_id=coerce_chat_id(ch), message_id=mid)
            except Exception:
                pass
    await hub_db.delete_bundle_permanently(db_path, bundle_id)
    await sync_exam_bank_post(bot, db_path)
    return True


async def sync_stage_course_bundles(bot: Bot, db_path: str, academic_year: int, course: int) -> None:
    async with hub_db.get_db(db_path) as conn:
        rows = await hub_db._fetchall(
            conn,
            "SELECT id FROM exam_bundles WHERE academic_year = ? AND course = ? AND is_active = 1 AND schedule_message_id > 0;",
            (int(academic_year), int(course)),
        )
    for r in rows:
        try:
            await sync_bundle_unified_post(bot, db_path, int(r["id"]), allow_initial_publish=False)
        except Exception:
            pass


def render_unified_bank_post(published_bundles: list[dict]) -> str:
    """توليد رسالة بنك الملخصات الموحدة بنظام Zero-Empty-State وعزل كامل بين الكليتين."""
    STATIC_P1 = {
        ("mid", 1): "https://t.me/ex_roll/1491",
        ("final", 1): "https://t.me/ex_roll/1493",
        ("mid", 2): "https://t.me/ex_roll/1495",
        ("final", 2): "https://t.me/ex_roll/1497",
    }

    b_map: dict[tuple[str, int, int, str], str] = {}
    for b in published_bundles or []:
        sm = str(b.get("scope_mode") or "excellence").lower()
        col = "ai" if ("ai" in sm or "ذكاء" in sm) else "excellence"
        y = int(b.get("academic_year") or 0)
        c = int(b.get("course") or 0)
        et = str(b.get("exam_type") or "mid").lower()
        u = str(b.get("post_url") or "").strip()
        if y > 0 and c > 0 and et in hub_db.EXAM_TYPES and valid_http_url(u):
            b_map[(col, y, c, et)] = u

    # STATIC_P1 applies EXCLUSIVELY to كلية التميز (excellence) and ONLY as fallback when no DB bundle exists
    for (et, course_num), static_url in STATIC_P1.items():
        key = ("excellence", 1, course_num, et)
        if key not in b_map:
            b_map[key] = static_url

    colleges = [
        ("excellence", "كلية التميز"),
        ("ai", "كلية الذكاء الاصطناعي"),
    ]

    college_sections: list[list[str]] = []
    exam_order = ("mid", "final", "quiz", "review")

    for col_key, col_name in colleges:
        col_years = sorted({y for (ck, y, _c, _et) in b_map if ck == col_key})
        year_blocks: list[list[str]] = []
        for y in col_years:
            course_lines: list[str] = []
            col_courses = sorted({c for (ck, yr, c, _et) in b_map if ck == col_key and yr == y})
            for c in col_courses:
                links: list[str] = []
                for et in exam_order:
                    u = b_map.get((col_key, y, c, et))
                    if u:
                        links.append(f'<a href="{html.escape(u, quote=True)}">[ {short_exam_label(et)} ]</a>')
                if links:
                    course_lines.append(f"• {course_label(c)}: - " + " • ".join(links))
            if course_lines:
                year_blocks.append(
                    [f"<blockquote>🎓 <b>{year_label(y)}</b></blockquote>"] + course_lines
                )

        if year_blocks:
            idx_num = len(college_sections) + 1
            sec_lines = [f"<b>{idx_num}- {col_name}</b>"]
            for yb_idx, yb in enumerate(year_blocks):
                if yb_idx > 0:
                    sec_lines.append("")
                sec_lines.extend(yb)
            college_sections.append(sec_lines)

    lines = [
        "📁 <b>بنك الملخصات</b>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    for s_idx, sec in enumerate(college_sections):
        if s_idx > 0:
            lines.append("──────────")
        lines.extend(sec)

    return _safe_truncate_html("\n".join(lines).strip(), 4050)


async def sync_exam_bank_post(bot: Bot, db_path: str) -> bool:
    """تحديث رسالة بنك الملخصات بالقناة تلقائياً."""
    try:
        msg_id_str = await hub_db.get_hub_setting(db_path, "bank_message_id", "1489")
        default_ch = str(getattr(config, "main_channel_id", "") or "")
        chan_id_str = await hub_db.get_hub_setting(db_path, "bank_channel_id", default_ch)
        if not msg_id_str or not chan_id_str:
            return False
        msg_id = int(msg_id_str)
        chan_target = coerce_chat_id(chan_id_str)

        bundles = await hub_db.get_all_published_bundles(db_path, only_with_summaries=True)
        text = render_unified_bank_post(bundles)

        try:
            await bot.edit_message_text(
                chat_id=chan_target,
                message_id=msg_id,
                text=text,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e).lower():
                raise
        logger.info("Exam bank post %s synced successfully.", msg_id)
        return True
    except Exception as e:
        logger.warning("Could not auto-sync bank post: %s", e)
        return False


__all__ = [
    "BRANCH_LABELS",
    "COLLEGE_LABELS",
    "COURSE_LABELS",
    "EXAM_LABELS",
    "MAX_ALBUM_FILES",
    "SHORT_EXAM_LABELS",
    "SaveAndSyncResult",
    "YEAR_LABELS",
    "branch_label",
    "coerce_chat_id",
    "college_label",
    "course_label",
    "create_draft_college_bundle",
    "delete_bundle_and_sync",
    "delete_summary_and_sync",
    "edit_summary_caption_and_sync",
    "exam_label",
    "extract_first_url",
    "normalize_subject_name",
    "parse_post_location",
    "publish_comprehensive_summary_v2",
    "publish_pending_draft_summaries",
    "publish_summary_album",
    "render_bundle_admin_details",
    "render_bundle_structured_post",
    "render_exam_summary_caption_v2",
    "render_unified_bank_post",
    "sanitize_publisher_name",
    "save_summary_as_draft_v2",
    "short_exam_label",
    "sync_bundle_unified_post",
    "sync_exam_bank_post",
    "sync_stage_course_bundles",
    "toggle_subject_individual_summaries",
    "valid_http_url",
    "year_label",
]
