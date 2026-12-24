from pydantic import BaseModel, Field
from typing import List, Optional


class SingleAnswer(BaseModel):
    """One visible answer candidate in the student's answer area."""

    answer_label: Optional[str] = Field(
        default=None,
        description="Optional label for this answer, such as 'a)', 'b)', 'part 1', 'part 2', or None.",
    )
    answer_text: str = Field(
        default="",
        description="Exact visible answer text for this answer candidate as written by the student.",
    )
    answer_value: Optional[str] = Field(
        default=None,
        description="Normalized answer value for this answer candidate if clearly identifiable.",
    )
    raw_output: str = Field(
        default="",
        description="Raw transcription for this specific answer candidate, including labels, units, or symbols.",
    )
    is_crossed_out: bool = Field(
        default=False,
        description="True if this answer candidate appears crossed out or cancelled.",
    )
    is_final_answer: bool = Field(
        default=True,
        description="True if this answer candidate appears intended as a final answer.",
    )
    location_note: Optional[str] = Field(
        default=None,
        description="Short note describing where this answer appears in the image.",
    )
    confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Confidence for this individual answer candidate.",
    )


class FinalAnswer(BaseModel):
    """Backward-compatible representation of the student's final answer area.

    This is kept so older code that imports FinalAnswer will not break.
    Prefer using AnswerExtraction.answers for new code.
    """

    statement_1: str = ""
    value_1: Optional[int] = None
    statement_2: str = ""
    value_2: Optional[int] = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class AnswerExtraction(BaseModel):
    """Extraction result for answer-only images.

    Supports both:
    1. A primary answer for backward compatibility.
    2. Multiple visible answer candidates through the answers list.
    """

    problem_id: int
    region_id: str = Field(default="", description="The ID of the region this extraction corresponds to.")
    has_answer: bool = Field(
        default=False,
        description="True if at least one visible answer candidate appears in the image.",
    )

    # Backward-compatible primary answer fields.
    # Existing pipeline/evaluator code can still read answer_text and answer_value.
    answer_text: str = Field(
        default="",
        description="Primary or most relevant final answer text. If multiple answers exist, choose the best primary answer.",
    )
    answer_value: Optional[str] = Field(
        default=None,
        description="Primary or most relevant normalized final answer value.",
    )

    # New multi-answer fields.
    answers: List[SingleAnswer] = Field(
        default_factory=list,
        description="All visible answer candidates in the image. Include multiple answers if present.",
    )
    raw_output: str = Field(
        default="",
        description="Full raw transcription of the answer area, including all visible answers, labels, units, and crossed-out text if relevant.",
    )

    confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Overall confidence for the answer extraction.",
    )
    notes: Optional[str] = Field(
        default=None,
        description="Notes about multiple answers, crossed-out answers, ambiguity, or why the primary answer was selected.",
    )