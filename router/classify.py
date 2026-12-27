"""Compatibility import for router.assessors.classify."""

import sys

from .assessors import classify

sys.modules[__name__] = classify
