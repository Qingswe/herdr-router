"""Compatibility import for router.adapters.sessions."""

import sys

from .adapters import sessions

sys.modules[__name__] = sessions
