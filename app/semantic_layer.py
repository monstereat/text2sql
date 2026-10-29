"""Backward-compatible import alias for app.domain.semantic_layer."""

import sys

from app.domain import semantic_layer as _canonical

sys.modules[__name__] = _canonical
