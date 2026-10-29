"""Backward-compatible import alias for app.infrastructure.excel_export."""

import sys

from app.infrastructure import excel_export as _canonical

sys.modules[__name__] = _canonical
