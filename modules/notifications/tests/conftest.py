"""Pytest path setup for the notifications module tests (issue #225).

The suites reuse the platform ``t99.Widget`` scratch fixture
(``apps/api/tests/scratch.py``) instead of duplicating it: platform
suites must not require any business module, and neither must this
module's tests. Inserting the directory keeps ``from scratch import ...``
working when the module suite runs alone
(``pytest modules/notifications/tests``).
"""

from __future__ import annotations

import sys
from pathlib import Path

_API_TESTS = Path(__file__).resolve().parents[3] / "apps" / "api" / "tests"
if str(_API_TESTS) not in sys.path:
    sys.path.insert(0, str(_API_TESTS))
