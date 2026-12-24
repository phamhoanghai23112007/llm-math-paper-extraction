from pathlib import Path
from llm_utils import llm_structured_with_image
from pyd_models import MathModelExtraction
from prompts.model_prompt import (
    SYSTEM_PROMPT,
    FEW_SHOT_INTRO,
    FEW_SHOT_EXAMPLES,
    FEW_SHOT_OUTRO,
)
 
 
def build_user_prompt(problem_id: int) -> str:
    return f"""
Problem ID: {problem_id}
Please extract every visible Math Model from the attached image.
"""
 
 
def extract_model_from_image(
    image_path: Path,
    client,
    problem_id: int = None,
) -> MathModelExtraction:
 
    result = llm_structured_with_image(
        user_prompt=build_user_prompt(problem_id),
        image_path=image_path,
        system_prompt=SYSTEM_PROMPT,
        pydantic_model=MathModelExtraction,
        client=client,
        few_shot_intro=FEW_SHOT_INTRO,
        few_shot_examples=FEW_SHOT_EXAMPLES,
        few_shot_outro=FEW_SHOT_OUTRO,
    )
    return result
 