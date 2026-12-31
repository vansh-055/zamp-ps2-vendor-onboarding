"""How this app reaches Gemini. Shared by reader.py (reads documents) and writer.py (drafts emails)."""

import os

import httpx
from google import genai
from google.genai import errors, types

# A "lite" model on purpose: a free key allows only 20 requests a day on gemini-3.8-flash,
# which is not enough for even two vendors. Set GEMINI_MODEL to use another one.
DEFAULT_MODEL = "gemini-3.5-flash-lite"


def model_name() -> str:
    return os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL


def make_client(api_key: str, timeout_milliseconds: int):
    # The key is passed in explicitly, otherwise a GOOGLE_API_KEY on the computer wins.
    return genai.Client(api_key=api_key, vertexai=False,
                        http_options=types.HttpOptions(timeout=timeout_milliseconds))


def is_temporary(failure: Exception) -> bool:
    """Worth trying again soon: timeouts, lost connections, busy or failing servers."""
    if isinstance(failure, (httpx.TransportError, TimeoutError, ConnectionError)):
        return True
    return isinstance(failure, errors.APIError) and (failure.code == 408 or failure.code >= 500)
