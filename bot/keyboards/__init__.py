import importlib
from typing import Any, Optional

from . import (
    admin,
    bulk_actions,
    common,
    departments,
    lectures,
    main_index,
    navigation,
    pagination,
    pinning,
    publishing,
    settings,
    subjects,
    tracking,
    visual_identity,
)

try:
    import_conflicts = importlib.import_module(f"{__name__}.import-conflicts")
except ImportError:
    try:
        from . import import_conflicts
    except ImportError:
        import_conflicts = None

AdminNav = getattr(navigation, "AdminNav", None)

__all__ = [
    "AdminNav",
    "admin",
    "bulk_actions",
    "common",
    "departments",
    "import_conflicts",
    "lectures",
    "main_index",
    "navigation",
    "pagination",
    "pinning",
    "publishing",
    "settings",
    "subjects",
    "tracking",
    "visual_identity",
]