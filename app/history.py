"""Backward-compatible import alias for app.infrastructure.history."""

import sys

from app.infrastructure import history as _canonical

sys.modules[__name__] = _canonical
