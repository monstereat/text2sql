"""Backward-compatible import alias for app.domain.query_registry."""

import sys

from app.domain import query_registry as _canonical

sys.modules[__name__] = _canonical
