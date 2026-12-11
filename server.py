"""Securado hotline voice POC: FastAPI app.

GET /   -> static/index.html
WS  /ws -> conversation socket
  client -> server: binary WAV (one utterance) | {"type":"reset"}
  server -> client: {"type":"status"|"transcript"|"audio"|"escalate"|"turn_done"|"error", ...}

Run: uvicorn server:app --reload --port 8000
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402

import munsit  # noqa: E402
from conversation import MODEL, PROVIDER, Conversation  # noqa: E402
from fixed_lines import FIRST_MESSAGE  # noqa: E402

log = logging.getLogger("hotline")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

STATIC = Path(__file__).parent / "static"
TIMINGS_LOG = Path(__file__).parent / "out" / "timings.jsonl"

app = FastAPI(title="Securado hotline POC")


@app.on_event("startup")
async def _startup() -> None:
    # No network calls here: Munsit region/voice are resolved lazily on the first call.
    log.info("Model: %s, model=%s", PROVIDER, MODEL or "CLI default")
    loop = asyncio.get_running_loop()
    if sys.platform == "win32" and not isinstance(loop, asyncio.ProactorEventLoop):
        log.error("Event loop is %s: the Claude Agent SDK cannot spawn its CLI on Windows with it. "
                  "Run without --reload: uvicorn server:app --port 8000", type(loop).__name__)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", media_type="text/html")


async def _tts_or_none(text: str) -> tuple[bytes | None, str | None]:
    try:
        return await munsit.tts(text), None
    except munsit.MunsitError as e:
        return None, str(e)


# The fixed first message is rendered through Munsit once, then replayed from disk on every call.
# The cache key covers everything that changes the audio; delete out/cache/ to force a re-render.
CACHE_DIR = Path(__file__).parent / "out" / "cache"
FIRST_MESSAGE_SPEED = float(os.getenv("FIRST_MESSAGE_SPEED", "1.1"))   # PROMPT-SPEC Section 4: 1.1 on the greeting
_first_audio: bytes | None = None
_first_lock = asyncio.Lock()


def first_message_path() -> Path:
    voice = os.getenv("MUNSIT_VOICE_ID") or "auto"
    key = hashlib.sha1(f"{munsit.TTS_MODEL}|{voice}|{munsit.TTS_SAMPLE_RATE}|{FIRST_MESSAGE_SPEED}|{FIRST_MESSAGE}"
                       .encode("utf-8")).hexdigest()[:16]
    return CACHE_DIR / f"first_message_{key}.wav"


async def first_message_audio() -> bytes:
    global _first_audio
    if _first_audio is not None:
        return _first_audio
    async with _first_lock:
        if _first_audio is None:
            path = first_message_path()
            if path.exists():
                _first_audio = path.read_bytes()
                log.info("first message: cached audio %s", path.name)
            else:
                audio = await munsit.tts(FIRST_MESSAGE, speed=FIRST_MESSAGE_SPEED)   # the one-time render
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(audio)
                tmp.replace(path)
                _first_audio = audio
                log.info("first message: rendered once and cached to %s", path.name)
    return _first_audio


async def speak_first_message(ws: WebSocket) -> None:
    """Play the fixed first message (never model-generated) from the disk cache."""
    t = time.perf_counter()
    try:
        audio_out, err = await first_message_audio(), None
    except munsit.MunsitError as e:
        audio_out, err = None, str(e)
    await _send_fixed(ws, FIRST_MESSAGE, audio_out, err, (time.perf_counter() - t) * 1000)


async def _send_fixed(ws: WebSocket, text: str, audio_out: bytes | None, err: str | None, tts_ms: float) -> None:
    await ws.send_json({"type": "transcript", "role": "agent", "text": text})
    if audio_out:
        await ws.send_json({"type": "audio", "format": "wav", "data": base64.b64encode(audio_out).decode()})
    else:
        await ws.send_json({"type": "error", "message": err or "TTS failed"})
    await ws.send_json({"type": "turn_done", "timings": {"tts_ms": tts_ms, "total_ms": tts_ms}, "opening": True})


async def handle_turn(ws: WebSocket, convo: Conversation, audio: bytes) -> dict:
    t0 = time.perf_counter()
    timings = {"stt_ms": 0.0, "claude_ms": 0.0, "tts_ms": 0.0, "total_ms": 0.0}
    await ws.send_json({"type": "status", "state": "thinking"})

    t = time.perf_counter()
    try:
        transcript = await munsit.stt(audio)
    except munsit.MunsitError as e:
        await ws.send_json({"type": "error", "message": str(e)})
        transcript = ""
    timings["stt_ms"] = (time.perf_counter() - t) * 1000
    if not transcript:
        timings["total_ms"] = (time.perf_counter() - t0) * 1000
        await ws.send_json({"type": "turn_done", "timings": timings, "empty": True})
        return timings
    await ws.send_json({"type": "transcript", "role": "caller", "text": transcript})

    t = time.perf_counter()
    result = await convo.respond(transcript)
    timings["claude_ms"] = (time.perf_counter() - t) * 1000

    segments = result.texts or []
    if segments:
        await ws.send_json({"type": "transcript", "role": "agent", "text": result.text})
        t = time.perf_counter()
        # Synthesise all segments in parallel, send in order.
        clips = await asyncio.gather(*(_tts_or_none(s) for s in segments))
        timings["tts_ms"] = (time.perf_counter() - t) * 1000
        for audio_out, err in clips:
            if audio_out:
                await ws.send_json({"type": "audio", "format": "wav", "data": base64.b64encode(audio_out).decode()})
            elif err:
                await ws.send_json({"type": "error", "message": err})
    if result.escalation:
        await ws.send_json({"type": "escalate", "fields": result.escalation})

    timings["total_ms"] = (time.perf_counter() - t0) * 1000
    await ws.send_json({"type": "turn_done", "timings": timings})
    log.info(
        "turn: stt=%.0fms claude=%.0fms tts=%.0fms total=%.0fms | caller=%r | agent=%r",
        timings["stt_ms"], timings["claude_ms"], timings["tts_ms"], timings["total_ms"], transcript, result.text,
    )
    TIMINGS_LOG.parent.mkdir(exist_ok=True)
    with TIMINGS_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.time(), **timings}) + "\n")
    return timings


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    convo = Conversation()
    try:
        await speak_first_message(ws)  # the agent speaks first, before any caller audio or model call
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes"):
                try:
                    await handle_turn(ws, convo, msg["bytes"])
                except Exception as e:
                    log.exception("turn failed")
                    await ws.send_json({"type": "error", "message": f"{type(e).__name__}: {e}"})
                    await ws.send_json({"type": "turn_done", "timings": {}, "failed": True})
            elif msg.get("text"):
                try:
                    data = json.loads(msg["text"])
                except json.JSONDecodeError:
                    continue
                if data.get("type") == "reset":
                    await convo.aclose()
                    convo = Conversation()
                    await speak_first_message(ws)
    except WebSocketDisconnect:
        pass
    finally:
        await convo.aclose()  # stop this call's Claude Code CLI process
