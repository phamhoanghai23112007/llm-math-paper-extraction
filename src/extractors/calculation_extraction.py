from pathlib import Path
from llm_utils import llm_structured_with_image
from pyd_models import CalculationExtraction

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "calculation_prompt.md"
SYSTEM_PROMPT = PROMPT_PATH.read_text(encoding="utf-8")

def build_user_prompt(problem_id: int) -> str:
    return f"""
Problem ID: {problem_id}

Please extract every visible calculation expression from the attached image.
The image may contain calculation work and nearby answer text.
Extract calculation expressions only.
Do not extract standalone final answer numbers.
"""

def extract_calculations_from_image(
    image_path: Path, client, problem_id: int = None, use_few_shot: bool = False
) -> CalculationExtraction:
    # Image few-shot is OFF by default: it lowered Claude's rename F1
    # (0.836 -> 0.749) by priming over-extraction of carry/borrow marks.
    # It is kept available behind `use_few_shot` for controlled A/B experiments
    # (e.g. testing whether it helps a different provider such as Gemini).
    fs = {}
    if use_few_shot:
        from prompts.calc_few_shot import (
            CALC_FEW_SHOT_INTRO, CALC_FEW_SHOT_OUTRO, CALC_FEW_SHOT_EXAMPLES,
        )
        fs = dict(
            few_shot_examples=CALC_FEW_SHOT_EXAMPLES,
            few_shot_intro=CALC_FEW_SHOT_INTRO,
            few_shot_outro=CALC_FEW_SHOT_OUTRO,
        )

    result = llm_structured_with_image(
        user_prompt=build_user_prompt(problem_id),
        image_path=image_path,
        system_prompt=SYSTEM_PROMPT,
        pydantic_model=CalculationExtraction,
        client=client,
        llm_effort="medium",
        **fs,
    )
    return result