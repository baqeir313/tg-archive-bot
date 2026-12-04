"""
Import Engine Package
=====================
حزمة محرك الاستيراد الذكي والأرشفة الأكاديمية:
- تحليل الرسائل وفك تشفير الروابط المضمنة: import_parser
- مطابقة المواد والأسماء: import_matcher
- فحص الجاهزية والتحقق المسبق: import_validator
- معالجة التعارضات والاستبدال: import_resolver
- تنفيذ خط الاستيراد والحقن: import_executor / import_executer
- التقارير والإحصائيات: import_reporter
- سجل التعارضات وقاعدة البيانات: import_conflicts
- خدمات التخزين المرحلي والحقن المباشر: import_services
"""

# ==========================================
# استيراد الوحدات مع دعم الأسماء البديلة (Alias Fallbacks)
# ==========================================

try:
    from . import import_parser
except ImportError:
    import_parser = None

try:
    from . import import_matcher
except ImportError:
    import_matcher = None

try:
    from . import import_validator
except ImportError:
    import_validator = None

try:
    from . import import_resolver
except ImportError:
    import_resolver = None

# دعم كلتا التسميتين (import_executor و import_executer) لمنع أي خطأ استيراد
try:
    from . import import_executor
    import_executer = import_executor
except ImportError:
    try:
        from . import import_executer
        import_executor = import_executer
    except ImportError:
        import_executor = None
        import_executer = None

try:
    from . import import_reporter
except ImportError:
    import_reporter = None

try:
    from . import import_conflicts
except ImportError:
    import_conflicts = None

try:
    from . import import_services
except ImportError:
    import_services = None


# ==========================================
# تصدير الكائنات والدوال الأساسية للحزمة
# ==========================================

# 1. كائنات ودوال المحلل (Parser)
try:
    from .import_parser import (
        ParsedImportItem,
        ParseResult,
        parse_archive_text,
        parse_forwarded_message,
        parse_forwarded_messages_batch,
        convert_to_candidates,
    )
except (ImportError, AttributeError):
    pass

# 2. كائنات ودوال المطابقة (Matcher)
try:
    from .import_matcher import (
        MatchResult,
        find_best_subject_match,
        match_candidates_batch,
        normalize_arabic_text,
    )
except (ImportError, AttributeError):
    pass

# 3. كائنات ودوال التحقق (Validator)
try:
    from .import_validator import (
        ValidationReport,
        ItemValidationResult,
        preflight_import_check,
        validate_candidate_fields,
        is_valid_telegram_url,
    )
except (ImportError, AttributeError):
    pass

# 4. كائنات ودوال فض التعارضات (Resolver)
try:
    from .import_resolver import (
        ConflictComparison,
        ResolutionOutcome,
        BulkResolutionSummary,
        resolve_conflict_by_id,
        execute_bulk_resolution,
        inspect_conflict,
    )
except (ImportError, AttributeError):
    pass

# 5. كائنات ودوال المنفذ (Executor / Executer)
if import_executor is not None:
    try:
        from .import_executor import (
            ExecutionProgress,
            ExecutionSummary,
            run_import_pipeline,
            format_execution_summary_text,
            format_live_progress_text,
        )
    except (ImportError, AttributeError):
        pass
elif import_executer is not None:
    try:
        from .import_executor import (
            ExecutionProgress,
            ExecutionSummary,
            run_import_pipeline,
            format_execution_summary_text,
            format_live_progress_text,
        )
    except (ImportError, AttributeError):
        pass

# 6. كائنات ودوال التقارير (Reporter)
try:
    from .import_reporter import (
        ImportJobReport,
        generate_job_report,
        get_recent_jobs,
        get_overall_import_statistics,
        format_job_report_html,
        format_overall_statistics_html,
        export_job_items_csv,
        export_job_items_json,
    )
except (ImportError, AttributeError):
    pass

# 7. كائنات ودوال جدول التعارضات (Conflicts Table)
try:
    from .import_conflicts import (
        ConflictItem,
        ConflictPagination,
        ConflictNavigation,
        JobConflictSummary,
        ensure_conflicts_table,
        get_conflict,
        count_pending_conflicts,
        get_conflicts_queue,
        get_conflict_navigation,
        get_next_pending_conflict,
        get_active_jobs_summary,
        get_conflicts_by_subject,
        resolve_conflict,
        delete_job_conflicts,
    )
except (ImportError, AttributeError):
    pass

# 8. كائنات ودوال الخدمات والتخزين المرحلي (Services)
try:
    from .import_services import (
        ImportCandidate,
        ImportStagingResult,
        stage_and_execute_import,
        ensure_import_tables,
    )
except (ImportError, AttributeError):
    pass


# ==========================================
# قائمة التصدير العامة __all__
# ==========================================

__all__ = [
    # Submodules
    "import_parser",
    "import_matcher",
    "import_validator",
    "import_resolver",
    "import_executor",
    "import_executer",
    "import_reporter",
    "import_conflicts",
    "import_services",
    # Parser exports
    "ParsedImportItem",
    "ParseResult",
    "parse_archive_text",
    "parse_forwarded_message",
    "parse_forwarded_messages_batch",
    "convert_to_candidates",
    # Matcher exports
    "MatchResult",
    "find_best_subject_match",
    "match_candidates_batch",
    # Validator exports
    "ValidationReport",
    "ItemValidationResult",
    "preflight_import_check",
    "validate_candidate_fields",
    # Resolver exports
    "ConflictComparison",
    "ResolutionOutcome",
    "BulkResolutionSummary",
    "resolve_conflict_by_id",
    "execute_bulk_resolution",
    # Executor exports
    "ExecutionProgress",
    "ExecutionSummary",
    "run_import_pipeline",
    # Reporter exports
    "ImportJobReport",
    "generate_job_report",
    "get_recent_jobs",
    "get_overall_import_statistics",
    # Conflicts exports
    "ConflictItem",
    "ConflictPagination",
    "ensure_conflicts_table",
    "get_conflicts_queue",
    # Services exports
    "ImportCandidate",
    "ImportStagingResult",
    "stage_and_execute_import",
]