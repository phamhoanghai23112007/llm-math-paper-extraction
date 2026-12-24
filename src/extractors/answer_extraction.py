from pathlib import Path
from llm_utils import llm_structured_with_image
from pyd_models import AnswerExtraction

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "answer_prompt.md"
SYSTEM_PROMPT = PROMPT_PATH.read_text(encoding="utf-8")

def build_user_prompt(problem_id: int) -> str:
    return f"""
Problem ID: {problem_id}

Extract the final answer from the attached image.
"""

def extract_answer_from_image(image_path: Path, client, problem_id: int = None) -> AnswerExtraction:
    
    result = llm_structured_with_image(
        user_prompt=build_user_prompt(problem_id),
        image_path=image_path,
        system_prompt=SYSTEM_PROMPT,
        pydantic_model=AnswerExtraction,
        llm_effort="medium",
        client=client,
    )
    return result