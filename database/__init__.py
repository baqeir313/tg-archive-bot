from . import (
    audit_log,
    approvals,
    captions,
    classroom_inbox,
    connections,
    db,
    departments,
    import_conflicts,
    index_item,
    lectures,
    message_registry,
    migrations,
    pinning,
    publications,
    stats,
    subjects,
    templates,
    visual_identity,
)

try:
    from .connections import get_db, init_db
except (ImportError, AttributeError):
    get_db = None
    init_db = None

try:
    from .migrations import migrate_schema
except (ImportError, AttributeError):
    migrate_schema = None

__all__ = [
    "audit_log",
    "approvals",
    "captions",
    "classroom_inbox",
    "connections",
    "db",
    "departments",
    "import_conflicts",
    "index_item",
    "lectures",
    "message_registry",
    "migrations",
    "pinning",
    "publications",
    "stats",
    "subjects",
    "templates",
    "visual_identity",
    "get_db",
    "init_db",
    "migrate_schema",
]
