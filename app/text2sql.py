"""Backward-compatible import alias for app.workflows.text2sql."""

import sys

from app.workflows import text2sql as _canonical

sys.modules[__name__] = _canonical
