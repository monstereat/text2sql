"""Backward-compatible application entrypoint for app.main:app."""

import sys

from app.api import main as _canonical

sys.modules[__name__] = _canonical
