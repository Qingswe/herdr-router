"""Compatibility import for router.host.score."""

import sys

from .host import score

sys.modules[__name__] = score
