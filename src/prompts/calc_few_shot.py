"""Few-shot examples for the calculation extractor.

Purpose: fix Claude's systematic column-misalignment of carry/borrow (`rename`)
marks. Handwritten carry/borrow marks are written HIGH and drift up-and-to-the-
LEFT of the digit they belong to; the model must anchor each mark to the digit
DIRECTLY BELOW it, not to the column its ink happens to hover over.

The example images are SYNTHETIC (made-up numbers, rendered here) so they do NOT
overlap any evaluated paper — using them keeps the benchmark uncontaminated.
"""
from dataclasses import dataclass
from pathlib import Path

from .few_shot import FewShotExample

_IMGS = Path(__file__).parent / "few_shot_images"


CALC_FEW_SHOT_INTRO = """\
Below are worked examples that focus ONLY on placing carry/borrow marks in the
correct `rename` column. Each shows a vertical calculation image followed by the
EXACT JSON to produce. Study how every mark is anchored to the digit directly
beneath it, even though the ink drifts up and to the left.\
"""

CALC_FEW_SHOT_OUTRO = """\

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Now extract the student image below. Apply the same column-anchoring rule:
drop a vertical line from each carry/borrow mark to find the digit beneath it,
and record the mark in THAT column. When a mark floats between two columns,
choose the RIGHT (less-significant) one. Never shift a mark toward the left.
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\
"""

CALC_FEW_SHOT_EXAMPLES: list[FewShotExample] = [

    # ── EXAMPLE 1 — addition carry, anchored to TENS (not shifted left) ─────────
    FewShotExample(
        label="EXAMPLE 1 — addition carry '1' sits above the TENS digit",
        image_path=_IMGS / "calc_fs_carry_add.jpg",
        body="""\
{
  "problem_id": 0,
  "region_id": "",
  "calculations": [
    {
      "operator": "+",
      "operand_1": 348,
      "operand_2": 217,
      "result": 565,
      "rename": ["", "1", ""],
      "has_vertical": true,
      "has_horizontal": false,
      "raw_working": "348 + 217 = 565",
      "confidence": 1.0
    }
  ],
  "notes": "REASONING: 3 digit columns -> rename length 3 = [hundreds, tens, units]. One carry mark '1' is written high and drifts slightly left, but the digit directly below it is the tens digit (the 4). Units 8+7=15 carries 1 into the tens, which confirms the tens column. So the carry belongs to the TENS column -> index 1 -> ['', '1', '']. It must NOT be shifted left to the hundreds as ['1', '', '']. SUMMARY: single carry in the tens column."
}""",
    ),

    # ── EXAMPLE 2 — subtraction borrow, '10' anchored to UNITS (rightmost) ──────
    FewShotExample(
        label="EXAMPLE 2 — subtraction borrow: '10' above UNITS, '3' above TENS",
        image_path=_IMGS / "calc_fs_borrow_sub.jpg",
        body="""\
{
  "problem_id": 0,
  "region_id": "",
  "calculations": [
    {
      "operator": "-",
      "operand_1": 640,
      "operand_2": 128,
      "result": 512,
      "rename": ["", "3", "10"],
      "has_vertical": true,
      "has_horizontal": false,
      "raw_working": "640 - 128 = 512",
      "confidence": 1.0
    }
  ],
  "notes": "REASONING: 3 digit columns -> rename length 3 = [hundreds, tens, units]. Two marks: '10' is written above the UNITS digit (the 0) -> units column -> index 2. The reduced '3' is above the TENS digit (the 4 became 3) -> tens column -> index 1. Both marks drift up-and-left but each is anchored to the digit directly beneath it, so ['', '3', '10']. The '10' must NOT be shifted left to the tens as ['', '10', '']. SUMMARY: borrow '10' in units, reduced '3' in tens."
}""",
    ),

    # ── EXAMPLE 3 — single-digit multiplication carries (same anchoring rule) ───
    FewShotExample(
        label="EXAMPLE 3 — multiplication carries: each above the column it feeds",
        image_path=_IMGS / "calc_fs_carry_mul.jpg",
        body="""\
{
  "problem_id": 0,
  "region_id": "",
  "calculations": [
    {
      "operator": "*",
      "operand_1": 137,
      "operand_2": 4,
      "result": 548,
      "rename": ["1", "2", ""],
      "partial_products": [],
      "has_vertical": true,
      "has_horizontal": false,
      "raw_working": "137 x 4 = 548",
      "confidence": 1.0
    }
  ],
  "notes": "REASONING: single-digit multiplier, so carries are written above the top number (137), which is 3 digits -> rename length 3 = [hundreds, tens, units]. 4x7=28 writes 8 carry 2; that '2' sits above the TENS digit (the 3) -> tens column -> index 1. 4x3=12 plus 2 = 14 writes 4 carry 1; that '1' sits above the HUNDREDS digit (the 1) -> hundreds column -> index 0. So ['1', '2', '']. Anchor each carry to the digit directly beneath it exactly as in addition/subtraction; do NOT shift left. SUMMARY: multiplication carries '1' in hundreds, '2' in tens."
}""",
    ),
]
