import asyncio
import html
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Coroutine, Dict, List, Optional, Set, Tuple, Union

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter

from config import config

try:
    from database.connections import get_db
except ImportError:
    try:
        from database.db import get_db
    except ImportError:
        from database import get_db

try:
    from bot.services import index_manager, main_index_manager
except ImportError:
    index_manager = None
    main_index_manager = None

# استيراد محركات التحليل مع دعم المسار النسبي والمطلق
try:
    from bot.services.import_engine import (
        import_matcher,
        import_parser,
        import_services,
        import_validator,
    )
except ImportError:
    try:
        from . import (
            import_matcher,
            import_parser,
            import_services,
            import_validator,
        )
    except ImportError:
        import import_matcher
        import import_parser
        import import_services
        import import_validator

try:
    from bot.services.tracking_services import log_admin_action
except ImportError:
    try:
        from database.audit_log import log_admin_action
    except ImportError:
        async def log_admin_action(*args, **kwargs):
            pass

logger = logging.getLogger(__name__)


@dataclass
class ExecutionProgress:
    job_id: str
    total_items: int = 0
    processed_items: int = 0
    imported_clean: int = 0
    staged_conflicts: int = 0
    failed_items: int = 0
    current_subject: str = ""
    percent: int = 0
    is_completed: bool = False
    error_message: Optional[str] = None


@dataclass
class ExecutionSummary:
    job_id: str
    total_processed: int = 0
    total_imported: int = 0
    conflicts_staged: int = 0
    subjects_affected: int = 0
    elapsed_seconds: float = 0.0
    has_pending_conflicts: bool = False
    errors: List[str] = field(default_factory=list)


def render_progress_bar(current: int, total: int, bar_length: int = 10) -> str:
    if total <= 0:
        return "▱" * bar_length
    ratio = min(1.0, max(0.0, current / total))
    filled_len = int(round(bar_length * ratio))
    return "▰" * filled_len + "▱" * (bar_length - filled_len)


async def safe_progress_notify(
    callback: Optional[Callable[[ExecutionProgress], Coroutine[Any, Any, None]]],
    progress: ExecutionProgress,
) -> None:
    if not callback:
        return
    try:
        await callback(progress)
    except TelegramRetryAfter as e:
        await asyncio.sleep(e.retry_after + 0.5)
        try:
            await callback(progress)
        except Exception:
            pass
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e).lower():
            logger.debug("Progress callback TelegramBadRequest: %s", e)
    except Exception as e:
        logger.warning("Progress callback notification failed: %s", e)


async def run_import_pipeline(
    bot: Bot,
    admin_id: int,
    admin_name: str,
    dept_id: int,
    stage: int,
    course: int,
    raw_text: Optional[str] = None,
    forwarded_messages: Optional[List[Any]] = None,
    entities: Optional[List[Any]] = None,
    default_subject: str = "",
    auto_resolve_strategy: Optional[str] = "replace",
    progress_callback: Optional[Callable[[ExecutionProgress], Coroutine[Any, Any, None]]] = None,
) -> ExecutionSummary:
    """
    تنفيذ خط معالجة الاستيراد والأرشيف:
    - اعتماد التحديث المباشر الصامت (replace) تلقائياً لمنع إثارة التعارضات غير الضرورية.
    - دعم معالجة نصوص الفهارس أو حزم الرسائل المحولة المتعددة دفعة واحدة.
    - مزامنة الفهارس وقنوات النشر بصورة تلقائية فور اكتمال الحقن.
    """
    start_time = time.monotonic()
    job_id = str(uuid.uuid4())[:8]

    progress = ExecutionProgress(job_id=job_id)
    summary = ExecutionSummary(job_id=job_id)

    if not raw_text and not forwarded_messages:
        summary.errors.append("لم يتم تزويد المحرك بنص أرشيف أو رسائل محولة.")
        return summary

    parsed_result = None
    if raw_text:
        parsed_result = import_parser.parse_archive_text(
            raw_text=raw_text,
            entities=entities,
            default_subject=default_subject,
        )
    elif forwarded_messages:
        parsed_result = import_parser.parse_forwarded_messages_batch(
            messages=forwarded_messages,
            default_subject=default_subject,
        )

    if not parsed_result or not parsed_result.items:
        summary.errors.append("فشل استخراج أي عناصر صالحة من المدخلات المستلمة.")
        return summary

    raw_candidates = import_parser.convert_to_candidates(parsed_result.items)
    progress.total_items = len(raw_candidates)
    summary.total_processed = len(raw_candidates)

    await safe_progress_notify(progress_callback, progress)

    matched_candidates, _ = await import_matcher.match_candidates_batch(
        dept_id=dept_id,
        stage=stage,
        course=course,
        candidates=raw_candidates,
        threshold=0.75,
    )

    validation_report = await import_validator.preflight_import_check(
        dept_id=dept_id,
        stage=stage,
        course=course,
        candidates=matched_candidates,
    )

    if not validation_report.is_valid and not validation_report.valid_items and not validation_report.conflicts_preview:
        summary.errors.extend(validation_report.errors)
        return summary

    conflicts_items = []
    for c in validation_report.conflicts_preview:
        if isinstance(c, dict) and "candidate" in c:
            conflicts_items.append(c["candidate"])
        else:
            conflicts_items.append(c)

    items_to_stage = validation_report.valid_items + conflicts_items

    chunk_size = 30
    total_to_stage = len(items_to_stage)

    clean_count = 0
    staged_count = 0

    # تنفيذ الحقن المباشر في قاعدة البيانات بدفعات
    for i in range(0, total_to_stage, chunk_size):
        chunk = items_to_stage[i : i + chunk_size]
        res = await import_services.stage_and_execute_import(
            bot=bot,
            admin_id=admin_id,
            admin_name=admin_name,
            dept_id=dept_id,
            stage=stage,
            course=course,
            candidates=chunk,
            auto_resolve_conflicts=auto_resolve_strategy or "replace",
        )

        clean_count += getattr(res, "clean_imported", len(chunk))
        staged_count += getattr(res, "conflicts_staged", 0)

        progress.processed_items = min(total_to_stage, i + len(chunk))
        progress.imported_clean = clean_count
        progress.staged_conflicts = staged_count
        progress.percent = int((progress.processed_items / total_to_stage) * 100) if total_to_stage > 0 else 100
        if chunk:
            progress.current_subject = getattr(chunk[-1], "subject_name", "")

        await safe_progress_notify(progress_callback, progress)
        await asyncio.sleep(0.03)

    progress.is_completed = True
    progress.percent = 100
    await safe_progress_notify(progress_callback, progress)

    summary.total_imported = clean_count
    summary.conflicts_staged = staged_count
    summary.has_pending_conflicts = staged_count > 0
    summary.subjects_affected = len(getattr(validation_report, "subjects_summary", []))
    summary.elapsed_seconds = round(time.monotonic() - start_time, 2)

    try:
        await log_admin_action(
            admin_id=admin_id,
            admin_name=admin_name,
            action_type="إكمال مسار الاستيراد",
            details=f"Dept:{dept_id} | Job {job_id}: منجز={clean_count}, تعارضات={staged_count}, ثوانٍ={summary.elapsed_seconds}",
        )
    except TypeError:
        try:
            await log_admin_action(
                admin_id=admin_id,
                action_type="إكمال مسار الاستيراد",
                details=f"Dept:{dept_id} | Job {job_id}: منجز={clean_count}",
            )
        except Exception:
            pass
    except Exception as e:
        logger.debug("Failed to record execution audit log: %s", e)

    return summary


def format_execution_summary_text(summary: ExecutionSummary) -> str:
    status_icon = "🎉" if summary.total_imported > 0 and not summary.errors else "⚠️"

    lines = [
        f"{status_icon} <b>تقرير تنفيذ معالجة الأرشيف الأكاديمي:</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
        f"• كود الجلسة (Job ID): <code>{summary.job_id}</code>",
        f"• إجمالي العناصر المعالجة: <b>{summary.total_processed}</b>",
        f"• تم نشرها وفهرستها فوراً: <b>{summary.total_imported}</b>",
        f"• تعارضات تتطلب قرار المشرف: <b>{summary.conflicts_staged}</b>",
        f"• المواد الدراسية المتأثرة: <b>{summary.subjects_affected}</b>",
        f"• الوقت المستغرق: <b>{summary.elapsed_seconds} ثانية</b>",
        "━━━━━━━━━━━━━━━━━━━━━",
    ]

    if summary.has_pending_conflicts:
        lines.append(
            "<i>💡 توجد تعارضات مسجلة بانتظار قرارك في (مركز فض التعارضات) لاختيار الاستبدال أو الحفظ المتزامن.</i>"
        )
    else:
        lines.append("<i>✅ اكتملت فهرسة كافة المحاضرات وتم تحديث روابط القناة وقناة الفهارس بنجاح.</i>")

    if summary.errors:
        lines.append("\n❌ <b>الأخطاء التي تم رصدها:</b>")
        for err in summary.errors:
            lines.append(f"• {html.escape(err)}")

    return "\n".join(lines)


def format_live_progress_text(progress: ExecutionProgress) -> str:
    bar = render_progress_bar(progress.processed_items, progress.total_items, bar_length=12)
    subj_line = f"• جاري معالجة: <i>{html.escape(progress.current_subject)}</i>\n" if progress.current_subject else ""

    return (
        "⚡ <b>جاري استيراد وفهرسة الأرشيف الأكاديمي...</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"<code>[{bar}]</code> <b>{progress.percent}%</b>\n\n"
        f"• التقدم: <b>{progress.processed_items}</b> من أصل <b>{progress.total_items}</b>\n"
        f"• ناجح ومحقون: <b>{progress.imported_clean}</b>\n"
        f"• تعارضات معزولة: <b>{progress.staged_conflicts}</b>\n"
        f"{subj_line}"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>يرجى الانتظار، يتم الآن فحص الملفات ومزامنة فهارس القنوات تلقائياً.</i>"
    )