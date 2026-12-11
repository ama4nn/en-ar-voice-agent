"""Thin async client for the Munsit REST API (docs.munsit.com).

Auth: `x-api-key` header. STT: POST /audio/transcribe (multipart). TTS:
POST /text-to-speech/{model_id} (JSON) -> complete WAV when streaming=false.
"""
from __future__ import annotations

import os

import httpx
from dotenv import load_dotenv

load_dotenv()

BASE_URLS = {
    "global": "https://api.munsit.com/api/v1",
    "uae": "https://ae.api.munsit.com/api/v1",
}
TTS_MODEL = os.getenv("MUNSIT_TTS_MODEL", "faseeh-v1-preview")
# munsit-en-ar handles Arabic, English and code-switching in one model.
STT_MODEL = os.getenv("MUNSIT_STT_MODEL", "munsit-en-ar")
TTS_SAMPLE_RATE = int(os.getenv("MUNSIT_TTS_SAMPLE_RATE", "24000"))


class MunsitError(RuntimeError):
    pass


def _key() -> str:
    key = os.getenv("MUNSIT_API_KEY")
    if not key:
        raise MunsitError("MUNSIT_API_KEY is not set")
    return key


_http: httpx.AsyncClient | None = None
_base: str | None = os.getenv("MUNSIT_BASE_URL")
VOICE_ID: str | None = os.getenv("MUNSIT_VOICE_ID")


def http() -> httpx.AsyncClient:
    global _http
    if _http is None:
        _http = httpx.AsyncClient(timeout=60.0, headers={"x-api-key": _key()})
    return _http


def _raise(r: httpx.Response, what: str) -> None:
    if r.status_code >= 400:
        try:
            body = r.json()
            msg = f"{body.get('errorCode')} {body.get('errorMessage')}"
        except Exception:
            msg = r.text[:300]
        raise MunsitError(f"{what} failed: HTTP {r.status_code}: {msg}")


async def base_url() -> str:
    """Keys are region-bound. Probe global first, then UAE, and remember the one that works."""
    global _base
    if _base:
        return _base
    errors = []
    for name, url in BASE_URLS.items():
        r = await http().get(f"{url}/voices")
        if r.status_code < 400:
            _base = url
            return url
        errors.append(f"{name}: HTTP {r.status_code} {r.text[:200]}")
    raise MunsitError("No Munsit region accepted the key: " + "; ".join(errors))


async def list_voices() -> list[dict]:
    r = await http().get(f"{await base_url()}/voices")
    _raise(r, "list voices")
    data = r.json()
    if isinstance(data, dict):
        data = data.get("data", data.get("voices", data))
        if isinstance(data, dict):
            data = data.get("voices", [])
    return data


async def pick_voice() -> str:
    """Pick a bilingual (ar+en) voice from GET /voices; voice ids are opaque, never constructed."""
    global VOICE_ID
    if VOICE_ID:
        return VOICE_ID
    voices = await list_voices()
    if not voices:
        raise MunsitError("GET /voices returned no voices")

    def score(v: dict) -> tuple:
        langs = [str(x).lower() for x in (v.get("languages") or [])]
        return ("ar" in langs and "en" in langs, "ar" in langs, not v.get("is_cloned", False))

    VOICE_ID = max(voices, key=score)["voice_id"]
    return VOICE_ID


async def tts(text: str, *, speed: float = 1.0) -> bytes:
    """Return a complete WAV file for `text`."""
    body = {
        "voice_id": await pick_voice(),
        "text": text,
        "stability": 0.5,
        "speed": speed,
        "streaming": False,
        "sample_rate": TTS_SAMPLE_RATE,
    }
    r = await http().post(f"{await base_url()}/text-to-speech/{TTS_MODEL}", json=body)
    _raise(r, "TTS")
    if not r.content.startswith(b"RIFF"):
        raise MunsitError(f"TTS returned non-WAV content-type={r.headers.get('content-type')}")
    return r.content


async def stt(audio: bytes, filename: str = "audio.wav", language: str = "auto") -> str:
    files = {"file": (filename, audio, "audio/wav")}
    data = {"model": STT_MODEL, "return_timestamps": "false"}
    if STT_MODEL == "munsit-en-ar":
        data["language"] = language
    r = await http().post(f"{await base_url()}/audio/transcribe", files=files, data=data)
    _raise(r, "STT")
    return (r.json().get("data") or {}).get("transcription", "").strip()
