"""
models_bridge.py
────────────────
The ONE place the backend imports your project's Pydantic models.

Why a bridge module?
  - Validation must go through the *exact* classes the pipeline used, so the
    interface can never drift from the schema.
  - Your package layout (the `from pyd_models import ...` / `from .calculation
    import ...` imports in the pipeline) may differ slightly from machine to
    machine.  If the import path is wrong, you fix it here, once.

How it finds your code:
  Set PROJECT_ROOT (see config.py) to the directory that contains the
  `pyd_models` package.  This module inserts it onto sys.path before importing.

If your models are NOT under a package called `pyd_models`, change the import
block below to match (e.g. import directly from the individual modules).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_project_root = os.getenv("PROJECT_ROOT")
if _project_root:
    sys.path.insert(0, str(Path(_project_root).expanduser().resolve()))

try:
    # Preferred: the aggregating package the pipeline imports from.
    from pyd_models import (  # type: ignore
        PdfResult,
        ProblemResult,
        MathModelExtraction,
        CalculationExtraction,
        AnswerExtraction,
        StudentMetadata,
    )
except ImportError as exc:  # pragma: no cover - depends on local layout
    raise ImportError(
        "Could not import the project's Pydantic models.\n"
        "  • Set PROJECT_ROOT to the folder containing the `pyd_models` package, or\n"
        "  • edit the import block in models_bridge.py to match your layout.\n"
        f"Original error: {exc}"
    ) from exc


__all__ = [
    "PdfResult",
    "ProblemResult",
    "MathModelExtraction",
    "CalculationExtraction",
    "AnswerExtraction",
    "StudentMetadata",
]
