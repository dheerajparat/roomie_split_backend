from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from base64 import b64encode
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)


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

    encoded_payload = json.dumps(payload).encode("utf-8")
    timeout = max(5, settings.GEMINI_TIMEOUT_SECONDS)

    for model in _candidate_models():
        endpoint = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )
        request = urllib.request.Request(
            endpoint,
            data=encoded_payload,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
            candidates = body.get("candidates") or []
            content = candidates[0].get("content", {}) if candidates else {}
            text = "\n".join(
                part.get("text", "")
                for part in content.get("parts", [])
                if isinstance(part, dict) and part.get("text")
            ).strip()
            if text:
                return text
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="ignore")[:300]
            except Exception:
                pass
            logger.warning(
                "Gemini HTTP %s on model %s: %s", exc.code, model, err_body
            )
            if exc.code in {400, 401, 403}:
                # Key/permission/bad-request errors will not succeed on retry models.
                return None
        except (OSError, urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            logger.warning("Gemini request failed on model %s: %s", model, exc)
            return None

    return None
