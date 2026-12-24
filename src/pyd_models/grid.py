"""
Pydantic models and enums for grid-based region detection.

GridRegion  — one detected region, defined by spreadsheet-style cell labels.
GridDetection — full-page result: an ordered list of GridRegions.
RegionType  — canonical string enum shared across the pipeline.
"""

# CHANGE [#7, #8]: import StrEnum so Provider and RegionType are proper enums
from enum import StrEnum

from pydantic import BaseModel, Field


# ─────────────────────────────────────────────────────────────────────────────
# CHANGE [#8]: RegionType — single source of truth for region-type strings.
#
# Before: region_type was a plain str in GridRegion.  The same string values
# were redeclared as _MODEL_PREFIX / _CALCULATION_PREFIX / _ANSWER_PREFIX in
# pipeline.py and as raw dict keys in grid_region_utils._DEFAULT_PADDING.
# Any rename required three separate edits.
#
# After: every module that needs region-type values imports RegionType from
# here.  One change propagates everywhere automatically.
# ─────────────────────────────────────────────────────────────────────────────

class RegionType(StrEnum):
    """Canonical region-type values used across the pipeline.

    StrEnum means the values compare equal to plain strings, so existing JSON
    output and Pydantic validation still work without adaptation.
    """
    MODEL       = "model"
    CALCULATION = "calculation"
    ANSWER      = "answer"


class GridRegion(BaseModel):
    """A single detected region defined by spreadsheet-style cell labels.

    The LLM reports the two corner labels it reads directly from the annotated
    image ("B3", "F11").  parse_cell_label() in grid_region_utils converts
    them to (row, col) integers server-side.

    Label format: <column-letter(s)><row-number>
      "A1"  = top-left cell of a grid
      "T20" = bottom-right of a 20 × 20 grid
      "AA7" = column 27, row 7  (grids wider than 26 columns)
    """

    id: str = Field(
    description="Unique identifier: '<region_type>_<N>', e.g. 'model_1', 'calculation_2', 'answer_1'",
    pattern=r"^(model|calculation|answer)_\d+$"   # ← enforced by the provider
    )                     # e.g. "model_1", "calculation_2"
    # CHANGE [#8]: was `region_type: str`; now typed as RegionType enum so
    # pipeline.py can route on the enum value, not a prefix-matched string.
    region_type: RegionType
    group_id: str = Field(default = "", description="Shared identifier for regions in the same problem")               # shared id for regions in the same problem
    continuation: bool = Field(default=False, description="True if this continues another region")
    crossed_out: bool = Field(default=False, description="True → skip during cropping")

    top_left_label: str = Field(description="Top-left corner of the region, e.g. 'B3'")           # e.g. "B3"  — top-left corner of region
    bottom_right_label: str = Field(description="Bottom-right corner of the region, e.g. 'F11'")          # e.g. "F11" — bottom-right corner of region

    confidence: float = 0.0
    notes: str = ""


class GridDetection(BaseModel):
    """Full-page detection result: a list of grid-based regions."""

    regions: list[GridRegion] = []
    notes: str = ""
