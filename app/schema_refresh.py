"""Backward-compatible import alias for app.infrastructure.schema_refresh."""

import sys

from app.infrastructure import schema_refresh as _canonical

sys.modules[__name__] = _canonical
