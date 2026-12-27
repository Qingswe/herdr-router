"""Compatibility import for router.adapters.agents."""

import sys

from .adapters import agents

sys.modules[__name__] = agents
