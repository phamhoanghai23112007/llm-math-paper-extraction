from typing import Literal, Optional, Union
from pydantic import BaseModel, Field

from typing import Literal, Optional
from pydantic import BaseModel, Field


class BaseLLMResponse(BaseModel):
    """Common fields for structured LLM responses."""

    confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Confidence score from 0.0 to 1.0",
    )
    reason: str = Field(default="", description="Brief explanation of the decision")


class StudentMetadata(BaseLLMResponse):
    """Metadata extracted from a worksheet cover page."""

    student_mark: Optional[str] = Field(
        default=None,
        description="Anonymous worksheet/student mark such as sample01 or sample3. Do not store real names.",
    )
    student_mark_source: Optional[Literal["visible_on_page", "file_name", "folder_name", "unknown"]] = Field(
        default="unknown",
        description="Where the anonymous mark was found",
    )
    test_type: Optional[Literal["pre_test", "post_test", "unknown"]] = Field(
        default="unknown",
        description="Whether the worksheet is a pre-test or post-test, if visible",
    )
    duration_minutes: Optional[int] = Field(
        default=None,
        description="Test duration in minutes, if visible",
    )
    start_time: Optional[str] = Field(
        default=None,
        description="Visible start time written on the cover page, for example '11:15 am'. Do not infer or calculate it.",
    )
    end_time: Optional[str] = Field(
        default=None,
        description="Visible end time written on the cover page, for example '12:00'. Do not infer or calculate it.",
    )
    number_of_questions: Optional[int] = Field(
        default=None,
        description="Number of questions/problems in the worksheet, if visible",
    )
    instruction_summary: str = Field(
        default="",
        description="Short summary of visible cover-page instructions",
    )
    total_pages: Optional[int] = Field(
        default=None,
        description="Total number of pages if known from the source PDF/folder",
    )
    evidence: str = Field(
        default="",
        description="Brief evidence from the cover page supporting the extracted metadata",
    )

    def model_dump_json(self, **kwargs):
        kwargs.setdefault("exclude_none", True)
        return super().model_dump_json(**kwargs)