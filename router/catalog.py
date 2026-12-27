"""Compatibility import for router.adapters.catalog."""

import sys

from .adapters import catalog

sys.modules[__name__] = catalog
