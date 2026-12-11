"""Cached caller-audio fixtures for the scripted voice-agent tests.

`await caller_audio(line)` returns WAV bytes for a caller line, spoken by a CALLER voice
that differs from the agent's voice (munsit.pick_voice()), so a test call sounds like two
people. Files are cached at out/fixtures/<sha1(voice_id|line)[:16]>.wav with an index.json
mapping filename -> {line, voice_id}. A cache hit makes no API call.

Override the caller voice with env FIXTURE_VOICE_ID.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import wave
from pathlib import Path

import munsit

FIXTURE_DIR = Path(__file__).resolve().parent / "out" / "fixtures"
INDEX_PATH = FIXTURE_DIR / "index.json"
MIN_DURATION_S = 0.4

# Munsit TTS needs >= 3 words and >= 10 characters. For shorter lines the spoken words stay
# the same; we append unspoken SSML-style pause tags (documented for Munsit TTS) as padding.
MIN_WORDS, MIN_CHARS = 3, 10
PAUSE_PAD = ' <break time="300ms"/> <break time="300ms"/>'

_caller_voice: str | None = None
stats = {"cache_hits": 0, "tts_calls": 0, "padded": []}


class FixtureError(RuntimeError):
    pass


async def caller_voice() -> str:
    """A bilingual (ar+en), non-cloned voice, preferably male, other than the agent voice."""
    global _caller_voice
    if _caller_voice:
        return _caller_voice
    env = os.getenv("FIXTURE_VOICE_ID")
    if env:
        _caller_voice = env
        return env
    agent = await munsit.pick_voice()
    voices = await munsit.list_voices()

    def langs(v: dict) -> set[str]:
        return {str(x).lower() for x in (v.get("languages") or [])}

    candidates = [
        v for v in voices
        if v.get("voice_id") != agent and not v.get("is_cloned", False) and {"ar", "en"} <= langs(v)
    ]
    if not candidates:
        raise FixtureError(
            f"No bilingual (ar+en) non-cloned voice other than the agent voice {agent!r}; "
            "set FIXTURE_VOICE_ID"
        )
    male = [v for v in candidates if str(v.get("gender", "")).lower() == "male"]
    _caller_voice = (male or candidates)[0]["voice_id"]
    return _caller_voice


def voice_info(voice_id: str, voices: list[dict]) -> dict:
    return next((v for v in voices if v.get("voice_id") == voice_id), {})


def fixture_name(voice_id: str, line: str) -> str:
    return hashlib.sha1(f"{voice_id}|{line}".encode("utf-8")).hexdigest()[:16] + ".wav"


def wav_duration(data: bytes) -> float:
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def validate_wav(data: bytes, what: str) -> float:
    if not data.startswith(b"RIFF"):
        raise FixtureError(f"{what}: not a RIFF/WAV file")
    try:
        dur = wav_duration(data)
    except Exception as e:  # wave.Error, EOFError, ...
        raise FixtureError(f"{what}: wave could not parse it: {e}") from e
    if dur <= MIN_DURATION_S:
        raise FixtureError(f"{what}: duration {dur:.3f}s <= {MIN_DURATION_S}s")
    return dur


def _too_short(line: str) -> bool:
    return len(line.split()) < MIN_WORDS or len(line) < MIN_CHARS


def _looks_like_length_error(msg: str) -> bool:
    m = msg.lower()
    return any(k in m for k in ("short", "minimum", "at least", "min_", "words", "characters", "length"))


async def _tts(voice_id: str, text: str) -> bytes:
    body = {
        "voice_id": voice_id,
        "text": text,
        "stability": 0.5,
        "speed": 1.0,
        "streaming": False,
        "sample_rate": munsit.TTS_SAMPLE_RATE,
    }
    stats["tts_calls"] += 1
    r = await munsit.http().post(
        f"{await munsit.base_url()}/text-to-speech/{munsit.TTS_MODEL}", json=body
    )
    munsit._raise(r, "TTS")
    if not r.content.startswith(b"RIFF"):
        raise FixtureError(f"TTS returned non-WAV content-type={r.headers.get('content-type')}")
    return r.content


async def _synthesize(voice_id: str, line: str) -> tuple[bytes, str]:
    """Returns (wav, text_sent). Pads short lines with unspoken pause tags, never new words."""
    if _too_short(line):
        text = line + PAUSE_PAD
        return await _tts(voice_id, text), text
    try:
        return await _tts(voice_id, line), line
    except munsit.MunsitError as e:
        if not _looks_like_length_error(str(e)):
            raise
        text = line + PAUSE_PAD
        return await _tts(voice_id, text), text


def _load_index() -> dict:
    if INDEX_PATH.exists():
        return json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    return {}


def _save_index(index: dict) -> None:
    tmp = INDEX_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(INDEX_PATH)


def fixture_path(voice_id: str, line: str) -> Path:
    return FIXTURE_DIR / fixture_name(voice_id, line)


async def caller_audio(line: str) -> bytes:
    """WAV bytes for a caller line, from the on-disk cache or freshly generated."""
    voice_id = await caller_voice()
    path = fixture_path(voice_id, line)
    if path.exists():
        data = path.read_bytes()
        validate_wav(data, f"cached {path.name}")
        stats["cache_hits"] += 1
        return data

    data, sent = await _synthesize(voice_id, line)
    validate_wav(data, f"TTS for {line!r}")
    if sent != line:
        stats["padded"].append({"line": line, "sent": sent})

    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".wav.tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    index = _load_index()
    entry = {"line": line, "voice_id": voice_id}
    if sent != line:
        entry["tts_text"] = sent
    index[path.name] = entry
    _save_index(index)
    return data
