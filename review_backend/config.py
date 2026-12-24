"""
config.py
─────────
All tunable settings for the review backend, driven by environment variables
so nothing is hard-coded to one machine.

Set these before launching uvicorn (or put them in a .env and export them):

  PROJECT_ROOT          path to the folder that contains the `pyd_models`
                        package (so the backend can import your real models).
  OUTPUT_ROOT           the pipeline's output directory.  Layout:
                          OUTPUT_ROOT/<provider>/<paper>/...   (model outputs)
                          OUTPUT_ROOT/ground_truth/<paper>/... (reviewed truth)
  GROUND_TRUTH_DIRNAME  name of the provider-neutral ground-truth tree under
                        OUTPUT_ROOT.  Default "ground_truth".
  CONFIDENCE_THRESHOLD  anything strictly below this is flagged.  Default 0.5.
  REVIEWER_NAME         written into every *.reviewed.json audit envelope.
  ENABLE_PROCESS_PDF    "1" to expose the (future) process_pdf trigger endpoint.
  ALLOWED_ORIGINS       comma-separated CORS origins for the frontend dev server.
"""

from __future__ import annotations

import os
from pathlib import Path

OUTPUT_ROOT: Path = Path(os.getenv("OUTPUT_ROOT", "output")).expanduser().resolve()

GROUND_TRUTH_DIRNAME: str = os.getenv("GROUND_TRUTH_DIRNAME", "ground_truth")

CONFIDENCE_THRESHOLD: float = float(os.getenv("CONFIDENCE_THRESHOLD", "0.5"))

REVIEWER_NAME: str = os.getenv("REVIEWER_NAME", "nie_reviewer")

ENABLE_PROCESS_PDF: bool = os.getenv("ENABLE_PROCESS_PDF", "0") == "1"

ALLOWED_ORIGINS: list[str] = [
    o.strip()
    for o in os.getenv(
        "ALLOWED_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000",
    ).split(",")
    if o.strip()
]
