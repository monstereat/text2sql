"""Backward-compatible import alias for app.workflows.insights."""

import sys

from app.workflows import insights as _canonical

sys.modules[__name__] = _canonical
