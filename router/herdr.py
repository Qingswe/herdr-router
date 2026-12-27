"""Compatibility import for router.adapters.herdr."""

import sys

from .adapters import herdr

sys.modules[__name__] = herdr
