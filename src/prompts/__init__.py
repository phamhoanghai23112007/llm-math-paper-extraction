# ── Region / crop detection (used by utilities/grid_region_utils.py) ──────
from .crop_prompt_v7 import STUDENT_WORK_REGION_PROMPT
 
# ── Math model extraction (used by extractors/model_extraction.py) ────────
from .model_prompt import SYSTEM_PROMPT, FEW_SHOT_INTRO, FEW_SHOT_OUTRO, FEW_SHOT_EXAMPLES

from .few_shot import FewShotExample
 
__all__ = [
    "STUDENT_WORK_REGION_PROMPT",  # crop_prompt_v7.py → GridDetection prompt
    "SYSTEM_PROMPT",               # model_prompt.py   → MathModel extraction system prompt
    "FEW_SHOT_INTRO",              # model_prompt.py   → few-shot examples intro
    "FEW_SHOT_OUTRO",              # model_prompt.py   → few-shot examples outro
    "FEW_SHOT_EXAMPLES",           # model_prompt.py   → list of few-shot examples
    "FewShotExample"               # few_shot.py       → data class for individual few-shot examples
]