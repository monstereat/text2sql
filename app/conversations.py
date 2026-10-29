"""Backward-compatible import alias for app.infrastructure.conversations."""

import sys

from app.infrastructure import conversations as _canonical

sys.modules[__name__] = _canonical
