from pydantic import BaseModel, Field
from typing import List, Optional, Literal, Union

# --- Model Components ---

class ModelBar(BaseModel):
    value: str = Field(description="Numeric value or '?' if unknown")
    label: str = Field(description="Entity label e.g. 'Fri', 'Sarah', or empty string")
    has_bracket: Literal["yes", "no"]

class ModelDiff(BaseModel):
    """
    The difference bracket in a comparison-AS or comparison-AS-sum model.
    Only carries value and has_bracket — no entity label.
    """
    value: str = Field(description="Numeric value or '?' if unknown")
    has_bracket: Literal["yes", "no"]

class ModelSum(BaseModel):
    """
    The combined-total bracket in a comparison-AS-sum or comparison-MD-sum model.
    Spans both bars and shows their sum. Only carries value and has_bracket.
    """
    value: str = Field(description="Numeric value or '?' if unknown")
    has_bracket: Literal["yes", "no"]

class ModelPart(BaseModel):
    value: str
    label: str
    has_bracket: Literal["yes", "no"]

class ModelWhole(BaseModel):
    value: str
    label: str = ""
    has_bracket: Literal["yes", "no"]

class ModelUnitNum(BaseModel):
    """
    The number of repeated units in a part-whole-MD model.
    e.g. '258 packets' — it's a count label, never has a bracket.
    """
    value: str = Field(description="Number of units e.g. '258'")
    label: str = Field(description="Entity label if any, else empty string")
    # No has_bracket — unit count labels are never bracketed

class ModelMultiplier(BaseModel):
    """
    The multiplier in a comparison-MD model.
    e.g. '5 times' — it's a scalar annotation, not a bar.
    """
    value: str = Field(description="The multiplier value e.g. '5'")
    # No label — multipliers don't label an entity
    # No has_bracket — multipliers are never bracketed

# --- The 4 Basic Model Family Schemas ---

class PartWhole2P(BaseModel):
    type: Literal["part-whole-2p"] = "part-whole-2p"
    parts: List[ModelPart]        # always 2 parts
    whole: ModelWhole
    shorter: Literal["first part", "second part"]  # which segment is visually shorter

class ComparisonAS(BaseModel):
    type: Literal["comparison-as"] = "comparison-as"
    bars: List[ModelBar]          # 2 bars
    diff: ModelDiff               # the difference bracket (no label)
    shorter: Literal["top", "bottom"]

class PartWholeMD(BaseModel):
    type: Literal["part-whole-md"] = "part-whole-md"
    unit_size: ModelPart
    unit_num: ModelUnitNum
    whole: ModelWhole

class ComparisonMD(BaseModel):
    type: Literal["comparison-md"] = "comparison-md"
    bars: List[ModelBar]          # 2 bars
    times: ModelMultiplier        # the multiplier
    shorter: Literal["top", "bottom"]

# --- The 2 Named Combination Sub-type Schemas ---

class ComparisonASSum(BaseModel):
    """
    A comparison-AS diagram that also captures the combined total of both bars.
    Drawn as a comparison-as with an additional outer bracket spanning both bars.

    Use when a single diagram answers two questions in one drawing:
      (a) the difference between the bars, AND (b) their combined total.

    Do NOT use the generic CombinationModel for this — use this dedicated type.
    """
    type: Literal["comparison-as-sum"] = "comparison-as-sum"
    bars: List[ModelBar]          # 2 bars
    diff: ModelDiff               # the difference bracket (no label)
    shorter: Literal["top", "bottom"]
    sum: ModelSum                 # outer bracket spanning both bars

class ComparisonMDSum(BaseModel):
    """
    A comparison-MD diagram that also captures the combined total of both bars.
    Drawn as a comparison-md with an additional outer bracket spanning both bars.

    Use when a single diagram answers two questions in one drawing:
      (a) the multiplied/scaled value, AND (b) the combined total of both bars.

    Do NOT use the generic CombinationModel for this — use this dedicated type.
    """
    type: Literal["comparison-md-sum"] = "comparison-md-sum"
    bars: List[ModelBar]          # 2 bars
    times: ModelMultiplier        # the multiplier
    shorter: Literal["top", "bottom"]
    sum: ModelSum                 # outer bracket spanning both bars

# --- Generic Combination Model (for all other multi-diagram problems) ---

# A discriminated union of all concrete sub-model types.
# Used inside CombinationModel so we never nest MathModelExtraction recursively.
ConstituentModel = Union[
    PartWhole2P,
    ComparisonAS,
    PartWholeMD,
    ComparisonMD,
    ComparisonASSum,
    ComparisonMDSum,
]

class CombinationModel(BaseModel):
    """
    Two or more physically separate sub-diagrams drawn by the student on the
    same problem page, each of which is one of the known bar-model families.

    NOTE: Do NOT use for comparison-as-sum or comparison-md-sum — those are
    single-diagram types with their own dedicated schemas.
    Use CombinationModel only when two distinct, separate drawings appear.

    constituents is ordered top-to-bottom as drawn on the page.
    Each entry carries its own full structured data — no new primitives introduced.

    Example (part-whole-2p feeding into comparison-as):
      constituents = [
        PartWhole2P(parts=[...], whole=ModelWhole(value="750", ...)),
        ComparisonAS(bars=[...], diff=..., shorter="top"),
      ]
    """
    type: Literal["combination"] = "combination"
    constituents: List[ConstituentModel] = Field(
        description=(
            "Ordered list (top to bottom) of the sub-models making up this combined diagram. "
            "Each element must be one of: part-whole-2p, comparison-as, part-whole-md, "
            "comparison-md, comparison-as-sum, comparison-md-sum."
        ),
        min_length=2,
    )

class UnclearModel(BaseModel):
    type: Literal["unclear"] = "unclear"
    bars:      Optional[List[ModelBar]]  = Field(default=None, description="Any bars spotted (comparison families)")
    parts:     Optional[List[ModelPart]] = Field(default=None, description="Any parts spotted (part-whole-2p)")
    whole:     Optional[ModelWhole]      = Field(default=None, description="Outer bracket value if visible")
    unit_size: Optional[ModelPart]       = Field(default=None, description="Repeated unit value if visible")
    unit_num:  Optional[ModelUnitNum]    = Field(default=None, description="Unit count annotation if visible")
    diff:      Optional[ModelDiff]       = Field(default=None, description="Difference bracket value if visible")
    times:     Optional[ModelMultiplier] = Field(default=None, description="Multiplier annotation if visible")
    sum:       Optional[ModelSum]        = Field(default=None, description="Sum bracket value if visible")


class MathModelExtraction(BaseModel):
    problem_id: int = Field(description="The ID of the problem this model corresponds to.")
    region_id: str = Field(default="", description="The ID of the region this model corresponds to.")
    model_type: Literal[
        "part-whole-2p",
        "comparison-as",
        "part-whole-md",
        "comparison-md",
        "comparison-as-sum",
        "comparison-md-sum",
        "combination",
        "unclear",
    ] = Field(
        description="The detected math model type. Use the corresponding nested field for structured data."
    )
    confidence: float = 0.0
    notes: str = ""

    part_whole_2p: Optional[PartWhole2P] = Field(
        default=None,
        description="Structured part-whole-2p model data.",
    )
    comparison_as: Optional[ComparisonAS] = Field(
        default=None,
        description="Structured comparison-as model data.",
    )
    part_whole_md: Optional[PartWholeMD] = Field(
        default=None,
        description="Structured part-whole-md model data.",
    )
    comparison_md: Optional[ComparisonMD] = Field(
        default=None,
        description="Structured comparison-md model data.",
    )
    comparison_as_sum: Optional[ComparisonASSum] = Field(
        default=None,
        description="Structured comparison-as-sum data — comparison-as with combined total bracket.",
    )
    comparison_md_sum: Optional[ComparisonMDSum] = Field(
        default=None,
        description="Structured comparison-md-sum data — comparison-md with combined total bracket.",
    )
    combination: Optional[CombinationModel] = Field(
        default=None,
        description="Structured combination model data — two or more separate sub-diagrams on the same problem.",
    )
    unclear: Optional[UnclearModel] = Field(
        default=None,
        description="Used when the model type cannot be confidently determined.",
    )

    class Config:
        extra = "forbid"

    def model_dump(self, *args, **kwargs):
        kwargs.setdefault("exclude_none", True)
        return super().model_dump(*args, **kwargs)

    def model_dump_json(self, *args, **kwargs):
        kwargs.setdefault("exclude_none", True)
        return super().model_dump_json(*args, **kwargs)
