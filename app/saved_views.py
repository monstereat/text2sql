"""Backward-compatible import alias for app.infrastructure.saved_views."""

import sys

from app.infrastructure import saved_views as _canonical

sys.modules[__name__] = _canonical
