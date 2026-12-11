"""Stage 2: prove Munsit TTS and STT work. (The model is the local Claude Code subscription; not exercised here.)

Run: .venv/Scripts/python smoke_test.py
"""
import asyncio
import difflib
import io
import re
import sys
import time
import wave
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

import munsit  # noqa: E402

OUT = Path(__file__).parent / "out"
ARABIC_TEXT = "مرحبا، هذا خط المساعدة الخاص بشركة سكيورادو للأمن السيبراني."
ENGLISH_TEXT = "Hello, this is the Securado hotline. How can I help you today?"


def wav_info(data: bytes) -> tuple[int, int, float]:
    with wave.open(io.BytesIO(data)) as w:
        return w.getframerate(), w.getnchannels(), w.getnframes() / w.getframerate()


_AR_DIACRITICS = re.compile(r"[ً-ْـ]")


def normalise(s: str) -> str:
    s = _AR_DIACRITICS.sub("", s)
    s = re.sub(r"[أإآ]", "ا", s).replace("ة", "ه").replace("ى", "ي")
    s = re.sub(r"[^\w\s]", " ", s.lower())
    return " ".join(s.split())


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, normalise(a), normalise(b)).ratio()


async def main() -> int:
    OUT.mkdir(exist_ok=True)
    base = await munsit.base_url()
    voice = await munsit.pick_voice()
    print(f"Munsit base URL: {base}")
    print(f"TTS model: {munsit.TTS_MODEL}, voice: {voice}, STT model: {munsit.STT_MODEL}")

    # 1. Arabic TTS
    t = time.perf_counter()
    audio = await munsit.tts(ARABIC_TEXT)
    tts_ms = (time.perf_counter() - t) * 1000
    path = OUT / "tts_test.wav"
    path.write_bytes(audio)
    rate, ch, dur = wav_info(audio)
    print(f"[1] TTS ok: {path.name} {len(audio)} bytes, {rate} Hz, {ch} ch, {dur:.2f} s ({tts_ms:.0f} ms)")
    assert len(audio) > 1000 and dur > 0.5

    # 2. STT round-trip
    t = time.perf_counter()
    transcript = await munsit.stt(audio)
    stt_ms = (time.perf_counter() - t) * 1000
    sim = similarity(ARABIC_TEXT, transcript)
    print(f"[2] STT ok ({stt_ms:.0f} ms): {transcript!r}  similarity={sim:.2f}")
    assert sim >= 0.6, f"STT transcript does not match TTS text (similarity {sim:.2f})"

    # 2b. English TTS/STT (not required by the spec; the docs don't say whether English TTS works)
    try:
        en_audio = await munsit.tts(ENGLISH_TEXT)
        en_text = await munsit.stt(en_audio)
        en_sim = similarity(ENGLISH_TEXT, en_text)
        print(f"[2b] English round-trip: {en_text!r} similarity={en_sim:.2f}")
    except munsit.MunsitError as e:
        print(f"[2b] English round-trip FAILED: {e}")

    # 3. The model now runs on the local Claude Code subscription (Agent SDK); it is tested by voice, not here.

    print("SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
