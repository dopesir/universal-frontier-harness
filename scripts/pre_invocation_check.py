#!/usr/bin/env python3
"""Pre-invocation helper delegating to hooks.pre_invocation."""

from __future__ import annotations

import sys
from pathlib import Path

_root = Path(__file__).resolve().parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))

from hooks.pre_invocation import main

if __name__ == "__main__":
    main()
