"""
pipeline_models.py
──────────────────
Shared configuration and output types for the extraction pipeline.

CHANGE [#7, #9, #12]: these types were previously scattered across pipeline.py
as a Literal alias (Provider), bare module constants (default workers), and
untyped dict returns.  Centralising them here means:
  - a single import for callers that only need the config or result types
  - Pydantic validation on all pipeline outputs
  - one place to extend when adding new configuration knobs or result fields
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Optional

from pydantic import BaseModel, Field

from .answer import AnswerExtraction
from .calculation import CalculationExtraction
from .math_model import MathModelExtraction
from .metadata import StudentMetadata


# ─────────────────────────────────────────────────────────────────────────────
# CHANGE [#7]: Provider — was `Literal["openai", "anthropic"]` in pipeline.py.
#
# StrEnum gives:
#   • IDE autocompletion for Provider.OPENAI / Provider.ANTHROPIC
#   • Exhaustiveness checking in match/case statements
#   • Values still compare equal to their plain-string equivalents, so
#     existing call sites like process_pdf(..., provider="openai") keep working.
# ─────────────────────────────────────────────────────────────────────────────

class Provider(StrEnum):
    OPENAI    = "openai"
    ANTHROPIC = "anthropic"

@dataclass
class RetryConfig:
    max_attempts: int = 4          # total tries (1 = no retry)
    base_delay:   float = 5.0      # seconds before first retry
    backoff:      float = 2.0      # multiplier per attempt
    # Exception types that are retryable. Tuple so it works with except.
    retryable: tuple[type[Exception], ...] = field(
        default_factory=lambda: (Exception,)
    )

@dataclass
class PipelineConfig:
    """Tuning knobs for the end-to-end extraction pipeline.

    All fields have safe defaults; construct with only the fields you need:
        config = PipelineConfig(max_page_workers=5, max_region_workers=4)
    """
    provider:           Provider = Provider.OPENAI
    dpi:                int      = 200
    # CHANGE [#6]: grid_size moved from a hardcoded magic number at two
    # call sites inside pipeline.py into config, so tuning it is one change.
    grid_size:          int      = 25
    max_page_workers:   int      = 3
    max_region_workers: int      = 4
    retry: RetryConfig = field(default_factory=RetryConfig)
    enhance_pages:      bool     = True  

class ProblemResult(BaseModel):
    """Extraction result for one problem page.

    On success: model, calculations, answer, and detection_notes are populated;
                error is None.
    On failure: error is set to a short reason string; other fields are None/[].
    """
    problem_id:      int
    models:           list[MathModelExtraction] = Field(default_factory=list)
    calculations:    list[CalculationExtraction] = Field(default_factory=list)
    answers:          list[AnswerExtraction]    = Field(default_factory=list)
    detection_notes: Optional[str]                 = None
    error:           Optional[str]                 = None

    def model_dump(self, **kwargs):
        kwargs.setdefault("exclude_none", True)
        return super().model_dump(**kwargs)

    def model_dump_json(self, **kwargs):
        kwargs.setdefault("exclude_none", True)
        return super().model_dump_json(**kwargs)


# ─────────────────────────────────────────────────────────────────────────────
# CHANGE [#9]: PdfResult — replaces the raw dict built in process_pdf.
# ─────────────────────────────────────────────────────────────────────────────

class PdfResult(BaseModel):
    """Aggregated extraction result for a whole PDF."""

    pdf:                str
    processed_at:       str                  # ISO-8601 UTC timestamp
    provider:           str                  # stored as str for JSON portability
    dpi:                int
    grid_size:          int
    max_page_workers:   int
    max_region_workers: int
    metadata:           Optional[StudentMetadata] = None
    problems:           list[ProblemResult]
    

    def model_dump(self, **kwargs):
        kwargs.setdefault("exclude_none", True)
        return super().model_dump(**kwargs)

    def model_dump_json(self, **kwargs):
        kwargs.setdefault("exclude_none", True)
        return super().model_dump_json(**kwargs)
