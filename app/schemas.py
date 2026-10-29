"""Backward-compatible import alias for app.domain.schemas."""

import sys

from app.domain import schemas as _canonical

sys.modules[__name__] = _canonical
