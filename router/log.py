"""Compatibility import for router.adapters.log."""

import sys

from .adapters import log

sys.modules[__name__] = log
