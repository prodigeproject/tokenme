"""Puts bench/arms on sys.path, so bench modules can `import armlib`."""
from __future__ import annotations

import os
import sys

ARMS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "arms")
if ARMS not in sys.path:
    sys.path.insert(1, ARMS)
