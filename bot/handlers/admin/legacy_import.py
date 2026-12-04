from .import_handler import ImportStates, start_import_flow

# Compatibility entry for panel.py. Only import_handler registers handlers.
LegacyImportStates = ImportStates
start_legacy_import_flow = start_import_flow
router = None

__all__ = ['LegacyImportStates', 'start_legacy_import_flow', 'router']
