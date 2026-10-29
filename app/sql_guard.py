"""Backward-compatible import alias for app.domain.sql_guard."""

import sys

from app.domain import sql_guard as _canonical

sys.modules[__name__] = _canonical
