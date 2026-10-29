"""Backward-compatible import alias for app.domain.semantic_validation."""

import sys

from app.domain import semantic_validation as _canonical

sys.modules[__name__] = _canonical
