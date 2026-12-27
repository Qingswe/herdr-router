"""Compatibility import for router.host.web."""

import sys

from .host import web

sys.modules[__name__] = web
