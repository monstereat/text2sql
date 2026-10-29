"""Backward-compatible import alias for app.domain.result_analysis."""

import sys

from app.domain import result_analysis as _canonical

sys.modules[__name__] = _canonical
