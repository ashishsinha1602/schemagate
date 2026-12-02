# Copyright 2026 Ashish Sinha. Licensed under FSL-1.1-ALv2; see LICENSE.
"""``python -m schemagate`` -- same as the ``schemagate`` console script."""
from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
