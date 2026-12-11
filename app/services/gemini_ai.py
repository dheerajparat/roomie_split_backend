from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from base64 import b64encode
from typing import Any, Callable

from app.core.config import settings

logger = logging.getLogger(__name__)


def _resolved_api_key() -> str:
    return (
        settings.GEMINI_API_KEY
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or ""
    ).strip()


def gemini_enabled() -> bool:
    provider = settings.AI_PROVIDER.strip().lower()
    return bool(_resolved_api_key()) and provider not in {
        "rules",
        "ollama",
        "off",
        "disabled",
    }


def sniff_mime_type(file_bytes: bytes, fallback: str | None = None) -> str | None:
    """Detect image/PDF MIME type from magic bytes when upload headers are generic."""
    if file_bytes:
        if file_bytes.startswith(b"%PDF-"):
            return "application/pdf"
        if file_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if file_bytes.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if file_bytes[:4] == b"RIFF" and file_bytes[8:12] == b"WEBP":
            return "image/webp"
        if file_bytes.startswith((b"GIF87a", b"GIF89a")):
            return "image/gif"
    cleaned = (fallback or "").strip().lower()
    if not cleaned or cleaned == "application/octet-stream":
        return None
    return cleaned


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


def _candidate_models() -> list[str]:
    primary = (settings.GEMINI_MODEL or "gemini-2.5-flash-lite").strip()
    candidates = [primary]
    for fallback in ("gemini-2.5-flash", "gemini-2.5-flash-lite"):
        if fallback not in candidates:
            candidates.append(fallback)
    return candidates


def _post_generate_content(
    model: str,
    payload: dict[str, Any],
    *,
    api_key: str,
    timeout: int,
) -> tuple[dict[str, Any] | None, bool]:
    """Call Gemini generateContent REST API. Returns (body, fatal_error)."""
    endpoint = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent"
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
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8")), False
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="ignore")[:300]
        except Exception:
            pass
        logger.warning("Gemini HTTP %s on model %s: %s", exc.code, model, err_body)
        # 400/401/403 usually indicates invalid key/schema across candidate models too
        return None, exc.code in {400, 401, 403}
    except (OSError, urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        logger.warning("Gemini request failed on model %s: %s", model, exc)
        return None, True


def gemini_tool_chat(
    *,
    system_instruction: str,
    contents: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    tool_executor: Callable[[str, dict[str, Any]], dict[str, Any]],
    max_turns: int = 5,
) -> str | None:
    """Run a Gemini function-calling agent loop until a final text answer is produced.

    1. Sends user intent + conversation + tool declarations to Gemini.
    2. Executes any model-requested function calls against live room DB/calculators.
    3. Feeds structured tool outputs back to Gemini to synthesize the final Markdown reply.
    """
    if not gemini_enabled():
        return None

    api_key = _resolved_api_key()
    timeout = max(8, settings.GEMINI_TIMEOUT_SECONDS)

    for model in _candidate_models():
        convo = [dict(item) for item in contents]
        failed = False
        for _turn in range(max_turns):
            payload: dict[str, Any] = {
                "system_instruction": {"parts": [{"text": system_instruction}]},
                "contents": convo,
                "tools": [{"function_declarations": tools}],
                "tool_config": {"function_calling_config": {"mode": "AUTO"}},
                "generationConfig": {
                    "temperature": 0.2,
                    "maxOutputTokens": 2048,
                },
            }
            body, fatal = _post_generate_content(
                model, payload, api_key=api_key, timeout=timeout
            )
            if body is None:
                failed = True
                if fatal:
                    return None
                break

            candidates = body.get("candidates") or []
            if not candidates:
                failed = True
                break
            model_content = candidates[0].get("content") or {}
            parts = model_content.get("parts") or []

            function_calls = [
                part["functionCall"]
                for part in parts
                if isinstance(part, dict) and isinstance(part.get("functionCall"), dict)
            ]
            if not function_calls:
                text = "\n".join(
                    part.get("text", "")
                    for part in parts
                    if isinstance(part, dict) and part.get("text")
                ).strip()
                if text:
                    return text
                failed = True
                break

            # Append model turn (including its functionCall parts), then execute tools
            convo.append(
                {
                    "role": model_content.get("role") or "model",
                    "parts": parts,
                }
            )
            response_parts: list[dict[str, Any]] = []
            for fc in function_calls:
                fn_name = str(fc.get("name") or "")
                fn_args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                try:
                    tool_result = tool_executor(fn_name, fn_args)
                except Exception as exc:
                    logger.exception("AI tool %s failed: %s", fn_name, exc)
                    tool_result = {"error": str(exc)}
                fn_resp: dict[str, Any] = {
                    "name": fn_name,
                    "response": {"result": tool_result},
                }
                if fc.get("id"):
                    fn_resp["id"] = fc["id"]
                response_parts.append({"functionResponse": fn_resp})
            convo.append({"role": "user", "parts": response_parts})

        if not failed:
            break

    return None


def _generate(
    prompt: str,
    *,
    file_bytes: bytes = b"",
    mime_type: str | None = None,
    json_mode: bool,
) -> str | None:
    if not gemini_enabled():
        return None
    api_key = _resolved_api_key()

    resolved_mime = sniff_mime_type(file_bytes, mime_type)
    parts: list[dict[str, Any]] = []
    if file_bytes and resolved_mime:
        parts.append(
            {
                "inline_data": {
                    "mime_type": resolved_mime,
                    "data": b64encode(file_bytes).decode("ascii"),
                }
            }
        )
    parts.append({"text": prompt})

    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 2048 if json_mode else 1024,
        },
    }
    if json_mode:
        payload["generationConfig"]["responseMimeType"] = "application/json"

    timeout = max(5, settings.GEMINI_TIMEOUT_SECONDS)

    for model in _candidate_models():
        body, fatal = _post_generate_content(
            model, payload, api_key=api_key, timeout=timeout
        )
        if body is not None:
            candidates = body.get("candidates") or []
            content = candidates[0].get("content", {}) if candidates else {}
            text = "\n".join(
                part.get("text", "")
                for part in content.get("parts", [])
                if isinstance(part, dict) and part.get("text")
            ).strip()
            if text:
                return text
        elif fatal:
            return None

    return None
