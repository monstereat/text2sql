"""Backward-compatible import alias for app.infrastructure.database."""

import sys

from app.infrastructure import database as _canonical

sys.modules[__name__] = _canonical
