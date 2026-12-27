"""Compatibility import for router.host.cli."""

import sys

from .host import cli

if __name__ == "__main__":
    sys.exit(cli.entrypoint())

sys.modules[__name__] = cli
