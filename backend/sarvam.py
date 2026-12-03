from __future__ import annotations

import httpx


BASE_URL = "https://api.sarvam.ai"


class SarvamServiceError(RuntimeError):
    pass


def _request_json(
    path: str,
    api_key: str,
    *,
    payload: dict | None = None,
    files: dict | None = None,
    data: dict | None = None,
) -> dict:
    try:
        response = httpx.post(
            f"{BASE_URL}{path}",
            headers={"api-subscription-key": api_key},
            json=payload,
            files=files,
            data=data,
            timeout=30,
        )
        response.raise_for_status()
        result = response.json()
    except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as error:
        raise SarvamServiceError("Sarvam AI request failed.") from error
    if not isinstance(result, dict):
        raise SarvamServiceError("Sarvam AI returned an invalid response.")
    return result


def translate_text(text: str, language: str, api_key: str) -> str:
    target_language_code = {"hi": "hi-IN", "pa": "pa-IN"}.get(language)
    if not target_language_code:
        raise ValueError("Unsupported translation language.")
    result = _request_json(
        "/translate",
        api_key,
        payload={
            "input": text,
            "source_language_code": "auto",
            "target_language_code": target_language_code,
            "model": "mayura:v1",
            "mode": "modern-colloquial",
            "numerals_format": "international",
        },
    )
    translated = result.get("translated_text")
    if not isinstance(translated, str) or not translated.strip():
        raise SarvamServiceError("Sarvam AI returned an empty translation.")
    return translated.strip()


def chat_completion(messages: list[dict[str, str]], api_key: str) -> str:
    result = _request_json(
        "/v1/chat/completions",
        api_key,
        payload={
            "model": "sarvam-105b-conversations",
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": 700,
        },
    )
    choices = result.get("choices")
    content = choices[0].get("message", {}).get("content") if isinstance(choices, list) and choices else None
    if not isinstance(content, str) or not content.strip():
        raise SarvamServiceError("Sarvam AI returned an empty assistant response.")
    return content.strip()


def transcribe_audio(audio: bytes, content_type: str, language: str, api_key: str) -> str:
    language_code = {"en": "en-IN", "hi": "hi-IN", "pa": "pa-IN"}[language]
    extension = {
        "audio/webm": "webm",
        "audio/mp4": "mp4",
        "audio/ogg": "ogg",
        "audio/wav": "wav",
        "audio/mpeg": "mp3",
        "audio/aac": "aac",
    }.get(content_type.split(";", 1)[0].strip().lower())
    if not extension:
        raise ValueError("Unsupported audio format.")
    result = _request_json(
        "/speech-to-text",
        api_key,
        files={"file": (f"voice.{extension}", audio, content_type)},
        data={"model": "saaras:v4", "mode": "transcribe", "language_code": language_code},
    )
    transcript = result.get("transcript")
    if not isinstance(transcript, str) or not transcript.strip():
        raise SarvamServiceError("Sarvam AI could not transcribe the audio.")
    return transcript.strip()
