from typing import Literal, Optional, Union
from pydantic import BaseModel, Field, computed_field
class PartialProduct(BaseModel):
    """One partial product line in a multiplication calculation."""

    multiplier_digit: Optional[str] = Field(
        default=None,
        description="Digit of the multiplier used to produce this partial product, e.g. '2' in 1246 × 12",
    )
    value: Optional[int] = Field(
        default=None,
        description="Numeric value of the visible partial product line",
    )
    raw_line: str = Field(
        default="",
        description="Partial product line exactly as visible, preserving trailing zeros if written",
    )
    rename: list[str] = Field(
        default_factory=list,
        description="Visible carry marks for this partial product, column-aligned when possible",
    )


class Calculation(BaseModel):
    """One visible calculation attempt or step."""

    operator: Optional[Literal["+", "-", "*", "/"]] = Field(
        default=None,
        description="Main arithmetic operator if identifiable",
    )
    operand_1: Optional[int] = None
    operand_2: Optional[int] = None
    result: Optional[int] = None

    rename: list[str] = Field(
        default_factory=list,
        description="Visible carry/borrow/regrouping marks, column-aligned when possible",
    )
    partial_products: list[PartialProduct] = Field(default_factory=list)
    long_div: list[Union[str, list[str]]] = Field(
        default_factory=list,
        description=(
            "For long division, preserve column alignment using underscores. "
            "Example: ['14__', ['_62_', '_56_'], ['__63', '__63'], '___0']"
        ),
    )

    has_vertical: bool = Field(default=False, description="Whether the calculation is arranged vertically")
    has_horizontal: bool = Field(default=False, description="Whether the calculation is written horizontally")
    raw_working: str = Field(default="", description="Visible working transcribed as faithfully as possible")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class CalculationExtraction(BaseModel):
    """Extraction result for calculation-only images."""

    problem_id: int
    region_id: str = Field(default="", description="The ID of the region this extraction corresponds to.")
    calculations: list[Calculation] = Field(default_factory=list)
    notes: str = Field(
        default="",
        description="Ambiguity, unclear handwriting, missing digits, or unusual working",
    )
    @computed_field
    @property
    def confidence(self) -> float:
        """Region-level confidence: min across step confidences (0.0 if no steps).
        Mirrors MathModelExtraction/AnswerExtraction so the meter and exports
        share one comparable value."""
        return min((c.confidence for c in self.calculations), default=0.0)