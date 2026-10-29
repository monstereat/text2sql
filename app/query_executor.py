"""Backward-compatible import alias for app.infrastructure.query_executor."""

import sys

from app.infrastructure import query_executor as _canonical

sys.modules[__name__] = _canonical
