"""Compatibility import for router.host.dispatch."""

import sys

from .host import dispatch

sys.modules[__name__] = dispatch
