import os
import re
from typing import Generator, Literal, Type, TypeVar
from pathlib import Path
from urllib import response
from dotenv import load_dotenv
from pydantic import BaseModel, json
from openai import AzureOpenAI
from anthropic import AnthropicFoundry, transform_schema
from google import genai
from google.genai import types as genai_types
import json
import base64
from prompts import FewShotExample

load_dotenv(Path(__file__).parent.parent / ".env", override=True)

T = TypeVar("T", bound=BaseModel)
LLM_EFFORT_TYPE = Literal["low", "medium", "high", "xhigh"]

# Model IDs are overridable via env vars so a run can target a different model
# on the same provider/API without threading a --model flag through the pipeline.
# e.g. GEMINI_MODEL=gemini-3-pro  (use whatever ID your Gemini API exposes)
_ANTHROPIC_DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")
_OPENAI_DEFAULT_MODEL = os.getenv("OPENAI_MODEL", "gpt-5.6-sol")
_GEMINI_DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")
_DEFAULT_EFFORT: LLM_EFFORT_TYPE = "high"
_DEFAULT_BUDGET_TOKENS = 1024
_SEP = "━" * 40

#LLMs helpers
def _resolve_model(client: AnthropicFoundry | AzureOpenAI | genai.Client, llm_model: str | None) -> str:
    if llm_model is not None:
        return llm_model
    elif isinstance(client, genai.Client):
        return _GEMINI_DEFAULT_MODEL
    elif isinstance(client, AnthropicFoundry):
        return _ANTHROPIC_DEFAULT_MODEL
    return _OPENAI_DEFAULT_MODEL


def make_client(
    provider: Literal["anthropic", "openai", "gemini"],
    api_key: str = None,
    endpoint: str = None,
) -> AnthropicFoundry | AzureOpenAI | genai.Client:
    """Factory that builds a provider client, falling back to env vars."""
    if provider == "anthropic":
        return AnthropicFoundry(
            api_key=api_key or os.getenv("ANTHROPIC_API_KEY"),
            base_url=endpoint or os.getenv("ANTHROPIC_ENDPOINT"),
        )
    elif provider == "gemini":
        return genai.Client(
            api_key=api_key or os.getenv("GEMINI_API_KEY")
        )
    return AzureOpenAI(
        api_key=api_key or os.getenv("AZURE_OPENAI_API_KEY"),
        azure_endpoint=endpoint or os.getenv("AZURE_OPENAI_ENDPOINT"),
        # newer models may need a newer api-version; override with env if so
        api_version=os.getenv("AZURE_OPENAI_API_VERSION", "2024-08-01-preview"),
    )


def _oai_effort(effort: LLM_EFFORT_TYPE) -> str:
    # OpenAI does not support "xhigh"; map it to "high"
    return "high" if effort == "xhigh" else effort

#Text-only functions
def llm_complete(
    user_prompt: str,
    system_prompt: str,
    client: AnthropicFoundry | AzureOpenAI | genai.Client,
    llm_model: str = None,
    llm_effort: LLM_EFFORT_TYPE = _DEFAULT_EFFORT,
    budget_tokens: int = _DEFAULT_BUDGET_TOKENS,
) -> str:
    llm_model = _resolve_model(client, llm_model)
    if isinstance(client, AnthropicFoundry):
        resp = client.messages.create(
            model=llm_model,
            max_tokens=4096,
            thinking={"type": "enabled", "budget_tokens": budget_tokens},
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        )
        return next(block.text for block in resp.content if block.type == "text")

    resp = client.chat.completions.create(
        model=llm_model,
        reasoning_effort=_oai_effort(llm_effort),
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    )
    return resp.choices[0].message.content


def llm_structured(
    user_prompt: str,
    system_prompt: str,
    pydantic_model: Type[T],
    client: AnthropicFoundry | AzureOpenAI | genai.Client,
    llm_model: str = None,
    llm_effort: LLM_EFFORT_TYPE = _DEFAULT_EFFORT,
    budget_tokens: int = _DEFAULT_BUDGET_TOKENS,
) -> T:
    llm_model = _resolve_model(client, llm_model)
    if isinstance(client, AnthropicFoundry):
        resp = client.messages.parse(
            model=llm_model,
            max_tokens=4096,
            thinking={"type": "enabled", "budget_tokens": budget_tokens},
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
            response_format=pydantic_model,
        )
        return resp.parsed

    resp = client.beta.chat.completions.parse(
        model=llm_model,
        reasoning_effort=_oai_effort(llm_effort),
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        response_format=pydantic_model,
    )
    return resp.choices[0].message.parsed


def llm_stream(
    user_prompt: str,
    system_prompt: str,
    client: AnthropicFoundry | AzureOpenAI | genai.Client,
    llm_model: str = None,
    llm_effort: LLM_EFFORT_TYPE = _DEFAULT_EFFORT,
    budget_tokens: int = _DEFAULT_BUDGET_TOKENS,
) -> Generator[str, None, None]:
    llm_model = _resolve_model(client, llm_model)
    if isinstance(client, AnthropicFoundry):
        with client.messages.stream(
            model=llm_model,
            max_tokens=4096,
            thinking={"type": "enabled", "budget_tokens": budget_tokens},
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        ) as stream:
            yield from stream.text_stream
        return

    stream = client.chat.completions.create(
        model=llm_model,
        reasoning_effort=_oai_effort(llm_effort),
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        stream=True,
    )
    for chunk in stream:
        content = chunk.choices[0].delta.content
        if content:
            yield content

#Image helpers
def image_to_data_url(image_path: str | Path) -> str:
    image_path = Path(image_path)
    image_bytes = image_path.read_bytes()
    image_base64 = base64.b64encode(image_bytes).decode("utf-8")

    suffix = image_path.suffix.lower()

    if suffix in [".jpg", ".jpeg"]:
        mime_type = "image/jpeg"
    elif suffix == ".png":
        mime_type = "image/png"
    else:
        raise ValueError(f"Unsupported image type: {suffix}")

    return f"data:{mime_type};base64,{image_base64}"

def _image_mime_type(image_path: Path) -> str:
    _IMAGE_MIME = {
        ".jpg":  "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png":  "image/png",
        ".gif":  "image/gif",
        ".webp": "image/webp",
    }
    mime = _IMAGE_MIME.get(image_path.suffix.lower())
    if mime is None:
        raise ValueError(
            f"Unsupported image type '{image_path.suffix}'. "
            f"Supported: {list(_IMAGE_MIME)}"
        )
    return mime

def _image_to_base64(image_path: Path) -> str:
    return base64.b64encode(image_path.read_bytes()).decode("utf-8")


# ── FEW-SHOT CONTENT BUILDERS ─────────────────────────────────────────────────
# One builder per provider.  Each returns a list of provider-native content
# blocks for the few-shot examples, ready to be spliced into the message.
 
def _few_shot_anthropic(
    examples: list[FewShotExample],
    intro: str,
    outro: str,
) -> list[dict]:
    """Build Anthropic content blocks for the few-shot prefix."""
    blocks: list[dict] = []
 
    if intro:
        blocks.append({"type": "text", "text": intro})
 
    for ex in examples:
        blocks.append({"type": "text", "text": f"\n{_SEP}\n{ex.label}\n{_SEP}\n"})
        if ex.image_path is not None and Path(ex.image_path).exists():
            p = Path(ex.image_path)
            blocks.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": _image_mime_type(p),
                    "data": _image_to_base64(p),
                },
            })
        if ex.note:
            blocks.append({"type": "text", "text": f"\nNote: {ex.note}\n"})
        blocks.append({"type": "text", "text": f"\n{ex.body}\n"})
 
    if outro:
        blocks.append({"type": "text", "text": outro})
 
    return blocks
 
 
def _few_shot_oai(
    examples: list[FewShotExample],
    intro: str,
    outro: str,
) -> list[dict]:
    """Build OpenAI content blocks for the few-shot prefix."""
    blocks: list[dict] = []
 
    if intro:
        blocks.append({"type": "text", "text": intro})
 
    for ex in examples:
        blocks.append({"type": "text", "text": f"\n{_SEP}\n{ex.label}\n{_SEP}\n"})
        if ex.image_path is not None and Path(ex.image_path).exists():
            blocks.append({
                "type": "image_url",
                "image_url": {"url": image_to_data_url(ex.image_path)},
            })
        if ex.note:
            blocks.append({"type": "text", "text": f"\nNote: {ex.note}\n"})
        blocks.append({"type": "text", "text": f"\n{ex.body}\n"})
 
    if outro:
        blocks.append({"type": "text", "text": outro})
 
    return blocks
 
 
def _few_shot_gemini(
    examples: list[FewShotExample],
    intro: str,
    outro: str,
) -> list:
    """Build Gemini content parts for the few-shot prefix."""
    parts = []
 
    if intro:
        parts.append(intro)
 
    for ex in examples:
        parts.append(f"\n{_SEP}\n{ex.label}\n{_SEP}\n")
        if ex.image_path is not None and Path(ex.image_path).exists():
            p = Path(ex.image_path)
            parts.append(
                genai_types.Part.from_bytes(
                    data=p.read_bytes(),
                    mime_type=_image_mime_type(p),
                )
            )
        if ex.note:
            parts.append(f"\nNote: {ex.note}\n")
        parts.append(f"\n{ex.body}\n")
 
    if outro:
        parts.append(outro)
 
    return parts
 
 
# ── MAIN IMAGE + STRUCTURED OUTPUT FUNCTION ───────────────────────────────────
 
def llm_structured_with_image(
    user_prompt: str,
    image_path: str | Path,
    system_prompt: str,
    pydantic_model: Type[T],
    client: AnthropicFoundry | AzureOpenAI | genai.Client,
    few_shot_examples: list[FewShotExample] | None = None,
    few_shot_intro: str = "",
    few_shot_outro: str = "",
    llm_model: str = None,
    llm_effort: str = "high",
    budget_tokens: int = 8192,
) -> T:
    """
    Run a structured-output LLM call with one student image.
 
    When few_shot_examples is provided, each example's image (if any) is
    injected as a real image block before the student image, replacing the
    old ASCII-art text prefix.  The order inside the user message is:
 
        [few_shot_intro text]
        for each example:
            [label text]
            [example image block]  ← only if example.image_path is not None
            [note text]            ← only if example.note is not empty
            [body text]            ← JSON for positives, explanation for negatives
        [few_shot_outro text]
        [student image block]
        [user_prompt + JSON schema instruction]
    """
    llm_model = _resolve_model(client, llm_model)
    image_path = Path(image_path)
 
    # ── ANTHROPIC ──────────────────────────────────────────────────────────────
    def _extract_json_object(text: str) -> str:
        """Return the first balanced top-level {...} object in text.

        Skips any leading narrative ("Looking at the image...") and trailing
        prose or code fences, respecting strings and escapes so braces inside
        string values don't throw off the depth count.
        """
        start = text.find("{")
        if start == -1:
            raise ValueError(f"No JSON object found in response: {text[:200]!r}")

        depth, in_str, esc = 0, False, False
        for i, ch in enumerate(text[start:], start):
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        return text[start:i + 1]

        raise ValueError(f"Unbalanced JSON object in response: {text[:200]!r}")
    if isinstance(client, AnthropicFoundry):
        mime_type = _image_mime_type(image_path)
        b64_data  = _image_to_base64(image_path)

        schema_str = json.dumps(pydantic_model.model_json_schema(), indent=2)
        json_instruction = (
            f"{user_prompt}\n\n"
            f"Respond with ONLY a valid JSON object matching this schema:\n{schema_str}"
        )

        content: list[dict] = []

        if few_shot_examples is not None:
            content.extend(
                _few_shot_anthropic(few_shot_examples, few_shot_intro, few_shot_outro)
            )

        # Student image
        content.append({
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": mime_type,
                "data": b64_data,
            },
        })
        content.append({"type": "text", "text": json_instruction})

        # Retry when Claude spends its whole budget on the thinking block and
        # returns no text: fall back to lower effort (shorter reasoning) with a
        # bit more room so it can still emit the JSON.
        last_block_types = None
        for attempt in range(3):
            effort = llm_effort if attempt == 0 else "low"
            max_tok = 20000 if attempt == 0 else 24000
            resp = client.messages.parse(
                model=llm_model,
                max_tokens=max_tok,
                thinking={"type": "adaptive"},
                output_config={"effort": effort},
                system=system_prompt,
                messages=[{"role": "user", "content": content}],
            )
            text = next(
                (block.text for block in resp.content if block.type == "text"),
                None,
            )
            if text is not None:
                json_str = _extract_json_object(text)
                return pydantic_model.model_validate_json(json_str)
            last_block_types = [block.type for block in resp.content]

        raise ValueError(
            f"No text block in Claude response after 3 attempts. "
            f"Blocks returned: {last_block_types}"
        )
    # ── GEMINI ─────────────────────────────────────────────────────────────────
 
    def _resolve_refs(schema: dict, defs: dict) -> dict:
        """Inline all $ref references and strip Gemini-unsupported fields."""
        STRIP = {"additionalProperties", "title", "$defs"}
        if "$ref" in schema:
            ref_name = schema["$ref"].split("/")[-1]
            return _resolve_refs(defs[ref_name], defs)
        result = {}
        for k, v in schema.items():
            if k in STRIP:
                continue
            if isinstance(v, dict):
                result[k] = _resolve_refs(v, defs)
            elif isinstance(v, list):
                result[k] = [
                    _resolve_refs(i, defs) if isinstance(i, dict) else i
                    for i in v
                ]
            else:
                result[k] = v
        return result
 
    def _gemini_schema(model: Type[T]) -> dict:
        raw  = model.model_json_schema()
        defs = raw.get("$defs", {})
        return _resolve_refs(raw, defs)
 
    if isinstance(client, genai.Client):
        student_part = genai_types.Part.from_bytes(
            data=image_path.read_bytes(),
            mime_type=_image_mime_type(image_path),
        )
 
        contents = []
        if few_shot_examples is not None:
            contents.extend(
                _few_shot_gemini(few_shot_examples, few_shot_intro, few_shot_outro)
            )
        contents.append(student_part)
        contents.append(user_prompt)
 
        resp = client.models.generate_content(
            model=llm_model,
            contents=contents,
            config=genai_types.GenerateContentConfig(
                system_instruction=system_prompt,
                response_mime_type="application/json",
                thinking_config=genai_types.ThinkingConfig(
                    thinking_level=_oai_effort(llm_effort)
                ),
                response_schema=_gemini_schema(pydantic_model),
            ),
        )
        print("Thoughts tokens:", resp.usage_metadata.thoughts_token_count)
        print("Output tokens:",   resp.usage_metadata.candidates_token_count)
        return pydantic_model.model_validate_json(resp.text)
 
    # ── OPENAI (Azure) ─────────────────────────────────────────────────────────
    image_url = image_to_data_url(image_path)
 
    oai_content: list[dict] = []
 
    if few_shot_examples is not None:
        oai_content.extend(
            _few_shot_oai(few_shot_examples, few_shot_intro, few_shot_outro)
        )
 
    # Student image + prompt
    oai_content.append({"type": "image_url", "image_url": {"url": image_url}})
    oai_content.append({"type": "text", "text": user_prompt})
 
    resp = client.beta.chat.completions.parse(
        max_completion_tokens=budget_tokens,
        model=llm_model,
        reasoning_effort=_oai_effort(llm_effort),
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": oai_content},
        ],
        response_format=pydantic_model,
    )
    return resp.choices[0].message.parsed

print("File run ok")