import logging
from dataclasses import dataclass, field

from config import config
from database.lectures import save_import_batch
from .import_engine.import_parser import parse_archive_text, parse_message

logger = logging.getLogger(__name__)


@dataclass
class ImportExecutionResult:
    success: bool
    total_added: int = 0
    total_updated: int = 0
    total_skipped: int = 0
    conflicts_count: int = 0
    subjects_count: int = 0
    subjects_summary: dict = field(default_factory=dict)
    error_message: str | None = None
    report: dict = field(default_factory=dict)


async def synchronize_import(bot, subject_ids, department_id):
    from . import index_manager, main_index_manager
    errors = []
    for subject_id in subject_ids:
        try:
            if not await index_manager.update_subject_index(bot, subject_id):
                raise RuntimeError('لم يُحدّث الفهرس.')
        except Exception as error:
            errors.append(f'مادة {subject_id}: {error}')
    if subject_ids:
        try:
            if not await index_manager.update_department_combined_index(bot, department_id):
                raise RuntimeError('لم يُحدّث فهرس القسم.')
        except Exception as error:
            errors.append(f'القسم: {error}')
        try:
            await main_index_manager.sync_main_index(bot, force_create=True)
        except Exception as error:
            errors.append(f'الفهرست العام: {error}')
    return errors


async def execute_parsed(bot, parsed, dept_id, stage, course, admin_id=0, source_key='', db_path=None):
    path = db_path or config.database_path
    report = await save_import_batch(path, parsed, dept_id, stage, course, admin_id, source_key)
    report['sync_errors'] = await synchronize_import(bot, report['subject_ids'], dept_id)
    for error in report['sync_errors']:
        logger.warning('Saved import; index sync failed: %s', error)
    return report


async def execute_legacy_import(bot, dept_id, stage, course, raw_text, entities=None,
                                db_path=None, conflict_mode='preserve', admin_id=None,
                                admin_name=None, default_subject_name=''):
    parsed = parse_archive_text(raw_text, entities, default_subject_name)
    report = await execute_parsed(bot, parsed, dept_id, stage, course, admin_id or 0, db_path=db_path)
    return ImportExecutionResult(success=bool(report['added'] or report['duplicates']),
        total_added=report['added'], total_skipped=report['duplicates'],
        conflicts_count=report['review'], subjects_count=len(report['subject_ids']),
        report=report, error_message='; '.join(report['errors'][:3]) or None)


def parse_legacy_archive_text(raw_text, entities=None, default_subject_name=''):
    result = {}
    for item in parse_archive_text(raw_text, entities, default_subject_name).items:
        result.setdefault(item.subject_name, []).append(item)
    return result
