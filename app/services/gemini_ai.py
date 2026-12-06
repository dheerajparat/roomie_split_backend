from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from base64 import b64encode
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)


def gemini_json(
    prompt: str,
    *,
    file_bytes: bytes = b"",
    mime_type: str | None = None,
) -> dict[str, Any] | None:
    response_text = _generate(prompt, file_bytes=file_bytes, mime_type=mime_type, json_mode=True)
    if not response_text:
        return None
    cleaned = response_text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.removeprefix("```json").removeprefix("```")
        cleaned = cleaned.removesuffix("```").strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def gemini_text(prompt: str) -> str | None:
    return _generate(prompt, json_mode=False)


def _generate(
    prompt: str,
    *,
    file_bytes: bytes = b"",
    mime_type: str | None = None,
    json_mode: bool,
) -> str | None:
    api_key = (settings.GEMINI_API_KEY or "").strip()
    provider = settings.AI_PROVIDER.strip().lower()
    if not api_key or provider in {"rules", "ollama", "off", "disabled"}:
        return None

    parts: list[dict[str, Any]] = []
    if file_bytes and mime_type:
        parts.append(
            {
                "inline_data": {
                    "mime_type": mime_type,
                    "data": b64encode(file_bytes).decode("ascii"),
                }
            }
        )
    parts.append({"text": prompt})

    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 1200 if json_mode else 900,
        },
    }
    if json_mode:
        payload["generationConfig"]["responseMimeType"] = "application/json"

    endpoint = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.GEMINI_MODEL}:generateContent"
    )
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            request, timeout=max(5, settings.GEMINI_TIMEOUT_SECONDS)
        ) as response:
            body = json.loads(response.read().decode("utf-8"))
        candidates = body.get("candidates") or []
        content = candidates[0].get("content", {}) if candidates else {}
        return "\n".join(
            part.get("text", "")
            for part in content.get("parts", [])
            if isinstance(part, dict) and part.get("text")
        ).strip() or None
    except (OSError, urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        logger.warning("Gemini request failed; using local fallback: %s", exc)
        return None