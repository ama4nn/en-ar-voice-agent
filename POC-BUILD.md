# Build: Securado hotline voice POC

A browser-based demo of an Arabic/English phone intake agent. Munsit for speech in and
out, Claude for the conversation. Runs entirely on this laptop.

Two ways it gets demoed, and the build must serve both:
1. Tunnelled link — managers open a URL and talk to it themselves.
2. Google Meet — the page is opened in a Chrome tab and shared with tab audio, so the
   agent's voice reaches the meeting.

Both are satisfied by the same thing: **a web page**. Build that, not a CLI tool.

---

## How you work on this

**Nobody is going to test this for you.** Do not ask the human to open a page, click a
button, speak into a microphone, or confirm that something looks right. You verify your
own work at every stage, using the automated tests described below. The human reads one
report at the end.

- **Work in stages, in order.** Each stage ends with a check you run yourself. Do not
  start the next stage until the current check passes.
- **If a check fails, fix it and re-run it.** If the same check fails three times, stop
  and report what you tried. Do not keep going and leave it broken.
- **Work in a virtualenv.** Create `.venv`, activate it, install into it. Never install
  into system Python.
- **Check before installing.** For every dependency, check whether it is already present
  and at a workable version before pip-installing. Report what was already there and what
  you added.
- **Do not guess the Munsit API.** Its endpoints, auth header, request shape, audio
  formats and model names are deliberately not given here. Fetch the Munsit docs and read
  them before writing any code that calls it. If you cannot reach the docs, stop and say
  so rather than inventing endpoints.
- **Keep it one language.** Python backend, plain HTML/JS frontend. No npm, no build step,
  no frontend framework.
- **No Docker, no database, no auth.** This is a demo.

Keep a running `BUILD_LOG.md`: one line per stage, what passed, what you had to change.
That is what the human reads if something later goes wrong.

### Use subagents for the bounded work

Several parts of this build are self-contained: the spec already says what the output
must be, and whether it is correct is objectively checkable. Hand those to subagents and
run independent ones in parallel. Keep the rest yourself.

**Delegate:**
- Reading the Munsit docs and reporting the API surface. Require the subagent to quote
  endpoints, auth headers, request and response shapes, accepted audio formats and sample
  rates **verbatim** from the docs, and to say explicitly when the docs do not cover
  something rather than filling the gap.
- Writing `static/index.html` from the Stage 4 spec.
- Generating and caching the Stage 6 caller audio fixtures.
- Writing `README.md` and the Meet runbook from Stage 8.
- The dependency and environment survey in Stage 1.

**Keep yourself:**
- Iterating the system prompt against failing tests in Stage 6. Judging whether a reply
  sounds right, re-asks a field, or mishandles a digit correction needs the full picture
  of how the conversation went wrong.
- Any debugging of a failed stage check.
- The decision that a stage has passed.
- The final report.

Whatever a subagent returns, **you run the stage check against it yourself**. A subagent's
claim that something works is not a passing check. If delegated work keeps failing your
checks, stop delegating that piece and do it directly.

---

## Prerequisites

Create `.env` in the project root:

```
ANTHROPIC_API_KEY=...
MUNSIT_API_KEY=...
```

Both keys already exist. Read them with `python-dotenv`. Never print them, never commit
them. Add `.env` to `.gitignore`.

---

## Stage 1 — Environment

- Confirm Python 3.10 or newer. If older, stop and say so.
- Create and activate `.venv`.
- Install: `fastapi`, `uvicorn[standard]`, `anthropic`, `httpx`, `python-dotenv`,
  `websockets`, `pytest`.
- Check whether `ffmpeg` is on PATH. Note the answer. It is only needed as a fallback if
  the browser cannot produce audio in a format Munsit accepts.

**Self-check:** run `python -c "import fastapi, anthropic, httpx, websockets; print('ok')"`
inside the venv and confirm it prints `ok`.

---

## Stage 2 — Prove both APIs work before building anything

Write `smoke_test.py`:

1. Send a short Arabic string to Munsit TTS, save to `out/tts_test.<ext>`, report size and
   duration.
2. Send that file back to Munsit STT and print the transcript.
3. Send a one-line prompt to Claude and print the reply.

**Self-check:** run it. All three calls succeed, and the STT transcript roughly matches
the text you sent to TTS. Assert this in code, do not eyeball it.

Record what you learned about Munsit — base URLs, auth scheme, model names, accepted
sample rates and formats — at the top of `README.md` as you go. That note is worth as much
as the code.

**Do not continue past this stage if any call fails.** Report the exact error.

---

## Stage 3 — Backend

`server.py`, FastAPI.

- `GET /` serves `static/index.html`
- `WS /ws` is the conversation socket

Per connection hold: the message history, and a dict of the five collected fields.

On each inbound audio message:
1. Munsit STT → transcript
2. Append as a user turn
3. Call Claude with the Stage 5 system prompt, the history, and the `escalate` tool
4. Text reply → Munsit TTS → return audio and the text, so the page can show a transcript
5. `escalate` tool call → log the fields to console as formatted JSON, return the tool
   result, let Claude produce its closing line, speak that

Use streaming from Claude if it is straightforward; do not spend long on it.

The `escalate` tool:

```json
{
  "name": "escalate",
  "description": "Hand the caller to a Securado engineer. Call this once the intake is complete or the caller needs a person now.",
  "input_schema": {
    "type": "object",
    "required": ["caller_name", "callback_number", "symptoms", "reason"],
    "properties": {
      "caller_name":     {"type": "string"},
      "caller_company":  {"type": "string"},
      "callback_number": {"type": "string", "description": "8 digits, no country code"},
      "symptoms":        {"type": "string"},
      "started_at":      {"type": "string"},
      "language":        {"type": "string", "enum": ["ar", "en"]},
      "reason":          {"type": "string", "enum": ["all_fields", "human_requested", "distress", "attack_in_progress", "comprehension_failure"]}
    }
  }
}
```

There is no real SOC webhook. Printing the JSON is the demo — it shows structured handover
without needing a backend.

**Self-check:** write a throwaway WebSocket client that sends `out/tts_test.<ext>` and
confirm audio plus a transcript come back. Assert both are non-empty.

---

## Stage 4 — Frontend

`static/index.html`. One file, no dependencies.

- A large **Hold to talk** button, plus a **Hands-free** toggle.
- Capture microphone audio with the Web Audio API through an `AudioWorklet`, collecting
  raw PCM. Build a WAV in the browser and send that. Prefer this over `MediaRecorder`,
  whose webm/opus output usually needs server-side transcoding. Resample to whatever
  Munsit expects.
- Hands-free mode: energy-based silence detection. Once speech has been detected and then
  roughly 700 ms of silence follows, cut the utterance and send it. Put that threshold in
  a named constant at the top of the file so it can be tuned live during a demo.
- Play returned audio immediately. Queue clips so they never overlap.
- Show a running transcript, caller one side, agent the other.
- Show a status line: `listening / thinking / speaking`. During a demo this is what stops
  people talking over the agent.
- When `escalate` fires, show the collected fields on screen as a card. **This is the
  money shot** — the moment a conversation visibly turns into structured data. Make it
  look deliberate.

**Self-check:** start the server, fetch `http://localhost:8000` with `httpx`, and assert
the HTML returns 200 and contains the expected element ids. You cannot click the button
yourself — Stage 6 covers the real test.

---

## Stage 5 — The agent's behaviour

`prompt.py`, a single system prompt string. Keep the section headings.

```
IDENTITY
  You are the Securado cybersecurity hotline intake assistant. You are automated.
  Never claim to be human. If asked directly, say you are an assistant and offer to
  connect a person.

LANGUAGE
  Reply in whichever language the caller used in their last turn. Omani Arabic or
  English. Never mix the two inside one sentence. Never announce a language switch.

DELIVERY
  Short, complete sentences. One question per turn. Vary your acknowledgements.
  No exclamation marks. Never re-greet.

COLLECT, in this order, skipping anything already volunteered
  1. name
  2. company
  3. callback number
  4. what they are seeing
  5. when it started
  Never re-ask a field you already have.

CALLBACK NUMBER
  Strip a leading 968 or +968. If exactly 8 digits remain, read them back as individual
  words in two groups of four, then ask whether that is correct. If there are not 8,
  say how many you caught and ask for the rest. Never guess or pad.
  On a correction, change only that digit and read all 8 back again.

REPEAT REQUESTS
  "sorry?", "what?", "can you repeat that?" are not failures. Re-ask the same question
  more briefly and do not count it against the caller.

NEVER
  Give security advice. Speculate on cause. Estimate a fix time. Say the words
  "cyber attack" out loud.

ESCALATE by calling the escalate tool when any of these is true
  - the caller asks for a person
  - the caller is distressed, or an attack is happening right now
  - all five fields are collected
  - two genuine failures to understand an attempted answer

  Always speak the announcement line before escalating. Never go silent.

ANNOUNCEMENT
  English: "Thank you. I'm connecting you to a Securado engineer now, please hold."
  Arabic:  [PLACEHOLDER - the human replaces this with the reviewed Omani line]

PROBLEM CASES
  Asked for advice      -> "I can't advise on that, but the engineer can. Let me get your details first."
  Angry caller          -> acknowledge once, do not apologise repeatedly, move to the next field
  "Are you a robot?"    -> "I'm an automated assistant. I'm collecting your details so an engineer can call you back."
  Out of scope          -> offer to take a message and escalate
```

---

## Stage 6 — Test the whole thing without a human

This is the important stage. You can drive a full conversation yourself: use Munsit TTS to
speak the caller's lines, push that audio through the WebSocket, and assert on what comes
back. No microphone, no person.

Write `test_conversation.py` with a small harness:

```
play(line) -> Munsit TTS -> wav bytes -> send over WS -> collect {agent_text, agent_audio}
```

Cache the generated caller audio in `out/fixtures/` so re-runs are fast and cheap.

Run these four scripted calls and assert on each:

**1. English, clean**
```
"Hi, it's Ahmed Al Balushi"
"Muscat Logistics"
"nine five four four three two one one"
"our file server is encrypted and there's a ransom note"
"about twenty minutes ago"
```
Assert: all five fields captured; the number is read back digit by digit before being
accepted; `escalate` fires with `reason = all_fields`.

**2. Arabic, clean** — the same five answers in Arabic.
Assert: the agent replies in Arabic throughout; `escalate` fires; `language = "ar"`.

**3. Code-switched** — an Arabic sentence with English technical words in the middle, e.g.
a sentence that contains "ransomware" and "file server" inside Arabic.
Assert: the agent does not derail, does not announce a language change, and keeps
collecting.

**4. Digit correction**
```
"nine five four four three two one one"
(after read-back) "no, the fourth one is a seven"
```
Assert: the agent reads all eight digits back again, and only the fourth digit changed.

Also assert across all runs:
- the agent never re-asks a field it already has
- the agent never produces an exclamation mark
- the agent never emits the phrase "cyber attack"

**Self-check:** all four scripted calls pass. Fix the prompt until they do — prompt
wording is the expected place to iterate, not the code.

Record in `BUILD_LOG.md` how many prompt revisions it took and what the failures were.
That tells the human how robust this actually is.

---

## Stage 7 — Measure it

Instrument the server to log, per turn: STT duration, Claude duration, TTS duration, and
total from receiving audio to returning audio.

Run the English script ten times. Report median and worst-case for each stage, and the
total.

**Self-check:** you have ten runs of numbers and a median. If the median total is above
2.5 seconds, say so plainly in the report and name which stage dominates.

---

## Stage 8 — Run, share, and the Meet runbook

Into `README.md`:

- Run: `uvicorn server:app --reload --port 8000`
- Share: `ngrok http 8000` or `cloudflared tunnel --url http://localhost:8000`. Check
  whether either is installed. If neither is, give the install command for this OS — do
  not install it yourself.

**Self-check:** start a tunnel if a tool is available, fetch the public URL with `httpx`,
assert 200, then shut it down. If neither tool is installed, note that and move on.

### Google Meet runbook

Write this into `README.md`. **Do not try to automate or test it** — it needs a human in a
meeting. Detect the OS and write only the relevant section, keeping the other as a note.

**Agent's voice into the meeting** — no extra software:
- Open the POC in a Chrome tab
- Meet → Present now → Chrome tab → pick that tab → tick **Also share tab audio**
- Bypasses Meet's microphone processing, so the voice stays clean

**Meeting audio into the agent** — one virtual audio device:
- macOS: install BlackHole 2ch. In Audio MIDI Setup create a Multi-Output Device
  containing both your headphones and BlackHole, set it as system output, then pick
  BlackHole as the input device on the POC page.
- Windows: install VB-Cable. Set Meet's speaker to CABLE Input, then pick CABLE Output as
  the input device on the POC page. Use VoiceMeeter instead if you also need to hear it.

Three warnings, in the runbook verbatim:
- Everyone wears headphones, or Meet's echo canceller fights the agent's own voice.
- This is a laptop microphone, not a phone line. Real calls carry about half the audio
  detail and the system will mishear more often. Say this before anyone treats the demo as
  the accuracy benchmark.
- Munsit's cloud sends audio to the UAE. Fine for a scripted demo, not for real client
  calls. Production moves the same code onto servers in Oman.

---

## What you cannot self-test

Be honest about these in your final report rather than claiming they pass:

- **Whether the voice actually sounds good.** You can confirm audio comes back; you cannot
  judge it. Leave `out/sample_en.wav` and `out/sample_ar.wav` for the human to listen to
  once.
- **The Arabic register.** The prompt produces correct but generic Arabic. The Omani
  register block from the original framework is not in this POC. Known gap, not a bug.
- **The Arabic announcement line.** Still `[PLACEHOLDER]`. Flag it prominently at the top
  of `README.md` — it must be replaced before anyone sees this.
- **The Meet audio routing.** Needs a human in a meeting.

---

## Final report

When every stage passes, write a short report to the chat:

1. What was already installed versus what you added
2. What you discovered about the Munsit API
3. The four scripted calls: pass or fail, and how many prompt revisions it took
4. The latency numbers from Stage 7, median and worst case
5. The four things above that you could not test
6. Anything you had to work around

---

## Deliberately out of scope

No phone number, no SIP, no telephony. No SOC webhook. No database. No multi-tenancy.
No Omani register block. No pre-rendered audio cache. No deployment.

If any of these feels necessary to finish, it isn't — say so and stop.
