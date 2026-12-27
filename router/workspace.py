"""Compatibility import for router.adapters.workspace."""

import sys

from .adapters import workspace

sys.modules[__name__] = workspace
