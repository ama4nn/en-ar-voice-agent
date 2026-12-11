"""Generate and cache caller audio fixtures for every scripted caller line, then STT-check them.

Run: PYTHONIOENCODING=utf-8 .venv/Scripts/python make_fixtures.py
Prints line | file | duration | STT transcript. Exits non-zero if any line failed to generate.
"""
from __future__ import annotations

import asyncio
import sys

import fixtures
import munsit
import scripts


async def main() -> int:
    voice_id = await fixtures.caller_voice()
    agent_voice = await munsit.pick_voice()
    info = fixtures.voice_info(voice_id, await munsit.list_voices())
    print(f"caller voice: {voice_id} name={info.get('name')!r} gender={info.get('gender')!r} "
          f"languages={info.get('languages')} dialect={info.get('dialect')!r}")
    print(f"agent voice:  {agent_voice}")
    if voice_id == agent_voice:
        print("WARNING: caller voice equals agent voice")

    lines = scripts.all_lines()
    failures: list[tuple[str, str]] = []
    rows = []
    for line in lines:
        try:
            wav = await fixtures.caller_audio(line)
        except Exception as e:
            failures.append((line, f"{type(e).__name__}: {e}"))
            print(f"FAIL generate {line!r}: {e}", flush=True)
            continue
        name = fixtures.fixture_name(voice_id, line)
        dur = fixtures.wav_duration(wav)
        try:
            transcript = await munsit.stt(wav, filename=name)
        except Exception as e:
            transcript = f"<STT error: {e}>"
        rows.append((line, name, dur, transcript))
        print(f"{line} | {name} | {dur:.2f}s | {transcript}", flush=True)

    s = fixtures.stats
    print()
    print(f"lines: {len(lines)}  generated ok: {len(rows)}  failed: {len(failures)}")
    print(f"cache hits: {s['cache_hits']}  TTS calls: {s['tts_calls']}")
    for p in s["padded"]:
        print(f"padded short line: {p['line']!r} -> sent {p['sent']!r}")
    for line, err in failures:
        print(f"FAILED: {line!r}: {err}")
    return 1 if failures else 0


async def run() -> int:
    try:
        return await main()
    finally:
        await munsit.http().aclose()


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
