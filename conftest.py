"""
Pytest conftest at the repo root.

Adds the repo root to sys.path so tests can `from modules.llm_interface
import ...` without requiring `PYTHONPATH=.` to be set on every invocation.
The project does not use a `src/` layout — modules live at the repo root —
so the conventional pytest auto-discovery path doesn't apply.
"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
