"""Check that a Gemini route can generate before starting a report batch."""

import argparse
import os
import re
import sys

from dotenv import dotenv_values
from google import genai
from google.genai import types

from scripts.claude_proxy import client_key

_RESET_TIME = re.compile(r"['\"]reset_time['\"]\s*:\s*['\"]([^'\"]+)['\"]")


def probe_models(base_url: str, models: list[str], thinking_level: str, mode: str) -> None:
    http_options = types.HttpOptions(base_url=base_url or None, timeout=15000)
    if mode == "vertex":
        # Application Default Credentials; an explicit project wins over any
        # GOOGLE_API_KEY in the environment.
        project = os.environ.get("GOOGLE_CLOUD_PROJECT")
        if not project:
            raise ValueError("Vertex Gemini mode requires GOOGLE_CLOUD_PROJECT.")
        client = genai.Client(
            vertexai=True,
            project=project,
            location=os.environ.get("GOOGLE_CLOUD_LOCATION") or "global",
            http_options=http_options,
        )
    else:
        if mode == "proxy":
            key = client_key()
        else:
            key = os.environ.get("GOOGLE_API_KEY") or dotenv_values(".env").get("GOOGLE_API_KEY")
            if not key:
                raise ValueError("Direct Gemini mode requires GOOGLE_API_KEY in the environment or .env.")
        client = genai.Client(api_key=key, vertexai=False, http_options=http_options)
    config = types.GenerateContentConfig(
        max_output_tokens=64,
        thinking_config=types.ThinkingConfig(thinking_level=thinking_level),
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    for model in dict.fromkeys(models):
        try:
            client.models.generate_content(model=model, contents="Reply with OK only.", config=config)
        except Exception as exc:
            message = str(exc)
            # The HTTP status, not a digit run that may sit in a project number.
            code = getattr(exc, "code", None)
            if not isinstance(code, int):
                leading = re.match(r"\s*(\d{3})\b", message)
                code = int(leading.group(1)) if leading else None
            if "Individual quota reached" in message or "model_cooldown" in message:
                reset = _RESET_TIME.search(message)
                wait = f" (resets in {reset.group(1)})" if reset else ""
                reason = (
                    f"upstream quota exhausted{wait}; wait for its reset or use "
                    "a model/account with capacity"
                )
            elif code == 402 or "prepayment credits" in message:
                reason = (
                    "Google prepayment credits are depleted; add credits at "
                    "https://ai.studio/projects or use a key with billing"
                )
            elif code == 429 or "RESOURCE_EXHAUSTED" in message:
                reason = "rate limited by the upstream provider"
            elif code == 503 or "MODEL_CAPACITY_EXHAUSTED" in message:
                reason = "no upstream capacity available"
            else:
                reason = f"{type(exc).__name__}: {message[:200]}"
            raise RuntimeError(f"Gemini {mode} probe failed for {model}: {reason}") from None
        print(f"Gemini {mode} probe OK: {model}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("proxy", "direct", "vertex"), required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--thinking-level", required=True)
    parser.add_argument("models", nargs="+")
    args = parser.parse_args()
    try:
        probe_models(args.base_url, args.models, args.thinking_level, args.mode)
    except (ValueError, RuntimeError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
