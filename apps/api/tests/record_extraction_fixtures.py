"""(Re)write tests/fixtures/llm/save_recipe.<hash>.json for the sample captions.

Run from apps/api after any change to the structurer prompt, schema or message layout (they change
the request hash):

    # real model answers, against a local llama-server (LLM_BASE_URL must be set)
    LLM_MODE=live LLM_RECORD_FIXTURES=1 uv run python tests/record_extraction_fixtures.py

    # offline: write the hand-made answers from tests/extraction_samples.py instead
    uv run python tests/record_extraction_fixtures.py --handwritten

Commit the resulting files. Only invented sample text is sent; never record real users' data.
"""

import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

from extraction_samples import RESPONSES, SAMPLES, WEB_PAGE_PATH, WEB_RESPONSE
from mise.extraction.pagetext import page_text
from mise.extraction.structurer import (
    CALL_NAME,
    MAX_TOKENS,
    SAVE_RECIPE_SCHEMA,
    SYSTEM_PROMPT,
    WEB_SYSTEM_PROMPT,
    build_user_message,
    structure_recipe,
)
from mise.llm.client import FIXTURE_DIR, LLMClient, build_payload, fixture_path, request_hash

USER = uuid.UUID("11111111-1111-1111-1111-111111111111")


def all_samples() -> dict[str, dict[str, Any]]:
    """The video samples plus the web fallback page (its title and cleaned text)."""
    title, text = page_text(WEB_PAGE_PATH.read_text(encoding="utf-8"))
    return {**SAMPLES, "web": {"title": title, "caption": text, "transcript": None}}


def write_handwritten() -> None:
    responses = {**RESPONSES, "web": WEB_RESPONSE}
    for platform, sample in all_samples().items():
        user = build_user_message(
            platform, sample["title"], sample["caption"], sample["transcript"]
        )
        payload = build_payload(
            system=WEB_SYSTEM_PROMPT if platform == "web" else SYSTEM_PROMPT,
            user=user,
            schema=SAVE_RECIPE_SCHEMA,
            schema_name=CALL_NAME,
            max_tokens=MAX_TOKENS,
        )
        path: Path = fixture_path(FIXTURE_DIR, CALL_NAME, request_hash(payload))
        rec = {
            "response": responses[platform],
            "usage": {"input_tokens": len(user) // 4, "output_tokens": 300},
        }
        path.write_text(json.dumps(rec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(path.name)


async def record_live() -> None:
    client = LLMClient()
    for platform, sample in all_samples().items():
        await structure_recipe(
            client,
            USER,
            platform=platform,
            title=sample["title"],
            caption=sample["caption"],
            transcript=sample["transcript"],
        )


if __name__ == "__main__":
    if "--handwritten" in sys.argv:
        write_handwritten()
    else:
        asyncio.run(record_live())
