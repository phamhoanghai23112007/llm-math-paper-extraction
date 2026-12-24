from pathlib import Path
from llm_utils import llm_structured_with_image
from pyd_models import StudentMetadata

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "metadata_prompt.md"
SYSTEM_PROMPT = PROMPT_PATH.read_text(encoding="utf-8")


def build_user_prompt(total_pages: int | None) -> str:
    pages_hint = f"\nTotal pages in PDF: {total_pages}" if total_pages else ""
    return (
        "Extract all available metadata from this test paper cover page."
        + pages_hint
    )


def extract_metadata_from_image(
    image_path: Path,
    client,
    total_pages: int | None = None,
) -> StudentMetadata:
    result = llm_structured_with_image(
        user_prompt=build_user_prompt(total_pages),
        image_path=image_path,
        system_prompt=SYSTEM_PROMPT,
        pydantic_model=StudentMetadata,
        client=client,
        llm_effort="medium",   # cover page is simpler than problem extraction
    )
    # Inject known total_pages if the LLM left it blank
    if total_pages is not None and result.total_pages is None:
        result.total_pages = total_pages
    return result