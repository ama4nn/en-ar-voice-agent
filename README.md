# Securado hotline voice POC

## Setup

Needs Python 3.12, Google Chrome, and Claude Code installed and logged in
(the agent runs on your Claude subscription, no Anthropic API key needed).

1. Clone and install:
   git clone https://github.com/ama4nn/securado-hotline-poc.git
   cd securado-hotline-poc
   python -m venv .venv
   .venv\Scripts\pip install -r requirements.txt

2. Add your Munsit key:
   copy .env.example .env
   Open .env and put your key after MUNSIT_API_KEY=  (no quotes, no spaces)

3. Run (Windows: do not add --reload):
   .venv\Scripts\python -m uvicorn server:app --port 8000

4. Open http://localhost:8000 in Chrome.

> **⚠ Before the CEO hears the demo:** two Arabic out-of-scope lines in `prompt.py` have not been reviewed
> by a native speaker (PROMPT-SPEC.md Section 5):
> - السموحة، هالخط بس للحوادث الأمنية.. هالشي خارج اللي أقدر آخذه. في شي صاير عندكم في الأنظمة؟
> - ولا يهمك، بحوّلك على واحد يقدر يفيدك بهالموضوع.

## What we learned about the Munsit API

Source: https://docs.munsit.com, plus `openapi.json` and `llms-full.txt` from the same site.
Facts confirmed against the live API are marked **(verified)**.

- **Base URLs:**
  - Global: `https://api.munsit.com/api/v1`
  - UAE: `https://ae.api.munsit.com/api/v1`
  - Keys are region-bound. Our key works on **global (verified)**. `munsit.py` probes global first, then UAE.
- **Auth:** an `x-api-key: <key>` header on every REST call **(verified)**.
- **STT:**
  - `POST /audio/transcribe`, `multipart/form-data`, with field `file` (or `audio_url`), `model`, and optionally `language`.
  - Models:
    - `munsit` (default): Arabic only.
    - `munsit-en-ar`: Arabic, English and code-switching, with `language=auto|ar|en`. We use `munsit-en-ar` + `auto`.
  - Containers: mp3, wav, m4a, flac, ogg, opus, webm, aac, amr, wma, mp2, m4r.
  - Recognition runs at 16 kHz mono and anything higher is downsampled. The browser sends 16 kHz mono PCM16 WAV.
  - Transcript is in `data.transcription`.
- **Streaming STT:** `wss://api.munsit.com/api/v1/listen` takes raw linear16/mulaw/alaw at 8 or 16 kHz, with `speech_final` as the end-of-turn signal. Not used in this POC.
- **TTS:**
  - `POST /text-to-speech/{model_id}` with a JSON body. The only documented model is `faseeh-v1-preview`.
  - Body fields: `voice_id`, `text`, `stability`, `speed` (0.7–1.2), `streaming`, `sample_rate` (8000–48000, default 24000), `dialect` (`auto|emirati|fusha`).
  - With `streaming:false` the response is a complete WAV file **(verified, 24 kHz mono)**. With `streaming:true` it is raw PCM16.
  - Text must have at least 3 words and 10 characters.
- **Voices:**
  - `GET /voices` lists them. Voice IDs are opaque, so never construct one.
  - `munsit.py` picks the first voice tagged with both `ar` and `en`. Override with `MUNSIT_VOICE_ID`.
- **English:** the docs describe TTS text as "Arabic text", but English TTS works in practice. An English sentence round-tripped TTS→STT with an exact match **(verified)**.
- **Errors:** `{ "errorCode": 40001, "errorMessage": "..." }`.
- **Cost:** STT is 100 credits/min, and 20,000 credits = $1. Streaming TTS concurrency is limited by plan.
- **Data location:** Munsit's cloud processes audio in the UAE. That is fine for a scripted demo but not for real client calls.

## Run

The model is your local Claude Code subscription, via the Claude Agent SDK. You need no API key, but Claude Code must be logged in on this machine.

```
.venv/Scripts/python -m uvicorn server:app --port 8000
```

On Windows, don't add `--reload`. It switches uvicorn to an event loop that can't start the Claude Code process.

The fixed first message (`fixed_lines.py`) is rendered through Munsit once, at speed 1.1 (`FIRST_MESSAGE_SPEED`),
cached in `out/cache/`, and replayed from disk on every call. Delete `out/cache/` to force a re-render.

_Share and the Meet runbook are written in Stage 8._
