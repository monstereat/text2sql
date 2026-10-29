"""Backward-compatible import alias for app.domain.page_dsl."""

import sys

from app.domain import page_dsl as _canonical

sys.modules[__name__] = _canonical
