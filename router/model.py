"""Compatibility import for router.adapters.model."""

import sys

from .adapters import model

sys.modules[__name__] = model
