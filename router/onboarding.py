"""Compatibility import for router.host.onboarding."""

import sys

from .host import onboarding

sys.modules[__name__] = onboarding
