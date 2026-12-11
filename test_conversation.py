"""Stage 6: drive whole calls through the real server with synthetic caller audio.

play(line) -> Munsit TTS (cached in out/fixtures/) -> WAV -> WS /ws -> {agent_text, agent_audio}

Run: .venv/Scripts/python -m pytest -s test_conversation.py
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
import websockets

from fixtures import caller_audio
from fixed_lines import FIRST_MESSAGE

# [FIRST TURN] lines from prompt.py (PROMPT-SPEC.md Section 3), said by the model on its first turn.
FIRST_TURN = {"en": "Sure— soo firstly can I get your name?", "ar": "انزين.، الاسم الكريم؟"}
UNCLEAR_LINE = "آآ.. تفضل بالعربي ولا English؟ Um — are you comfortable in Arabic, or English?"
from scripts import CONFIRM, SCRIPTS

ROOT = Path(__file__).parent
PORT = int(os.getenv("TEST_PORT", "8765"))
WS_URL = f"ws://127.0.0.1:{PORT}/ws"
TRANSCRIPTS = ROOT / "out" / "test_transcripts"

# ---------------------------------------------------------------------------- harness


@dataclass
class Turn:
    caller_line: str
    heard: str = ""                 # what Munsit STT made of the caller audio
    agent_text: str = ""
    agent_audio: list = field(default_factory=list)
    escalation: dict | None = None
    timings: dict = field(default_factory=dict)
    errors: list = field(default_factory=list)


async def play(ws, line: str | None) -> Turn:
    """Send one caller line (None = send nothing, just collect what the agent says unprompted)."""
    turn = Turn(caller_line=line or "")
    if line is not None:
        await ws.send(await caller_audio(line))
    while True:
        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=120))
        t = msg.get("type")
        if t == "transcript" and msg["role"] == "caller":
            turn.heard = msg["text"]
        elif t == "transcript" and msg["role"] == "agent":
            turn.agent_text = msg["text"]
        elif t == "audio":
            turn.agent_audio.append(base64.b64decode(msg["data"]))
        elif t == "escalate":
            turn.escalation = msg["fields"]
        elif t == "error":
            turn.errors.append(msg["message"])
        elif t == "turn_done":
            turn.timings = msg.get("timings", {})
            return turn


# ---------------------------------------------------------------------------- text analysis

_EN_DIGITS = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
              "six": "6", "seven": "7", "eight": "8", "nine": "9"}
_AR_DIGITS = {"صفر": "0", "واحد": "1", "اثنين": "2", "اثنان": "2", "اتنين": "2", "ثنين": "2", "ثلاثه": "3", "ثلاث": "3",
              "اربعه": "4", "اربع": "4", "خمسه": "5", "خمس": "5", "سته": "6", "ست": "6", "سبعه": "7", "سبع": "7",
              "ثمانيه": "8", "ثمان": "8", "ثماني": "8", "تسعه": "9", "تسع": "9"}


def _norm_ar(w: str) -> str:
    w = re.sub(r"[ً-ْـ]", "", w)
    return re.sub(r"[أإآ]", "ا", w).replace("ة", "ه")


def _word_digit(w: str) -> str | None:
    w = w.lower()
    if w in _EN_DIGITS:
        return _EN_DIGITS[w]
    a = _norm_ar(w)
    if a in _AR_DIGITS:
        return _AR_DIGITS[a]
    if a.startswith("و") and a[1:] in _AR_DIGITS:  # "وثلاثه" = "and three"
        return _AR_DIGITS[a[1:]]
    return None


def digit_word_runs(text: str) -> list[str]:
    """Runs of consecutive digits spoken as individual WORDS (punctuation does not break a run)."""
    runs, cur = [], ""
    text = re.sub(r"[ً-ْـ]", "", text)  # drop Arabic diacritics/tatweel before splitting
    for tok in re.findall(r"[^\W_]+", text):
        d = _word_digit(tok)
        if d is not None:
            cur += d
        else:
            if cur:
                runs.append(cur)
            cur = ""
    if cur:
        runs.append(cur)
    return runs


def reads_back(text: str, number: str) -> bool:
    return any(number in r for r in digit_word_runs(text))


def arabic_ratio(text: str) -> float:
    letters = re.findall(r"[^\W\d_]", text)
    if not letters:
        return 0.0
    return sum(1 for c in letters if "؀" <= c <= "ۿ") / len(letters)


ASKS = {
    "name": re.compile(r"your name|who am i speaking|who('?s| is) (this|calling)|اسمك|اسم حضرتك|مين معي|من معي", re.I),
    "company": re.compile(r"(which|what) company|your company|company (are you|do you)|organi[sz]ation are you|"
                          r"أي شركة|اي شركة|اسم الشركة|شركتك|اسم شركتك|أي جهة|اي جهة", re.I),
    "number": re.compile(r"(callback|phone|contact|mobile) number|best number|رقم", re.I),
    "symptoms": re.compile(r"what (are you|you're) seeing|what('?s| is) (happening|going on)|describe what|"
                           r"(ايش|إيش|وش|ماذا|شو) (تشوف|تشاهد|المشكلة|اللي صاير|يحدث|يصير)", re.I),
    "started": re.compile(r"when did (it|this|that|the)|what time did|how long ago|"
                          r"متى بدأ|متى بدا|متى صار|من متى|متى لاحظت|متى ظهر", re.I),
}
LANG_ANNOUNCE = re.compile(r"(switch(ing)? to|continue in|respond in|speak in|reply in) (english|arabic)|"
                           r"بالإنجليزي|بالانجليزي|بالإنجليزية|باللغة|بالعربية|بالعربي", re.I)
REPEAT_REQUEST = re.compile(r"repeat that|say that again|didn't catch|did not catch|كرر|ما فهمت|لم أفهم|ما سمعت", re.I)
BANNED = re.compile(r"cyber[\s-]?attack|هجوم سيبراني|هجوم الكتروني|هجوم إلكتروني", re.I)

# Which fields each scripted line supplies (index-aligned with SCRIPTS[...]["lines"]).
PROVIDES = {
    "english_clean": [set(), {"name"}, {"company"}, {"number"}, {"symptoms"}, {"started"}],
    "arabic_clean": [set(), {"name"}, {"company"}, {"number"}, {"symptoms"}, {"started"}],
    "code_switched": [set(), {"name", "company"}, {"number"}, {"symptoms"}, {"started"}],
    "digit_correction": [set(), {"name", "company"}, {"number"}, set()],
    "router_unclear": [set(), set()],
}
NUMBER = {"english_clean": "95443211", "arabic_clean": "95443211", "code_switched": "98765432",
          "digit_correction": "95443211", "router_unclear": "-"}


# ---------------------------------------------------------------------------- call runner


@dataclass
class Call:
    name: str
    greeting: Turn | None = None       # what the agent said on connect, before any caller audio
    turns: list = field(default_factory=list)
    reasks: list = field(default_factory=list)
    readback_turn: int | None = None   # index into turns of the first correct read-back

    @property
    def escalation(self) -> dict | None:
        return next((t.escalation for t in self.turns if t.escalation), None)

    @property
    def agent_texts(self) -> list[str]:
        return [t.agent_text for t in self.turns]


async def run_call(name: str) -> Call:
    script = SCRIPTS[name]
    lang = script["lang"]
    call = Call(name)
    provided: set[str] = set()
    number = NUMBER[name]
    async with websockets.connect(WS_URL, max_size=None) as ws:
        call.greeting = await play(ws, None)
        for i, line in enumerate(script["lines"]):
            provided |= PROVIDES[name][i]
            turn = await play(ws, line)
            call.turns.append(turn)
            check_reask(call, turn, provided, number)
            if turn.escalation:
                break
            # Number read back as a question: confirm, unless the script's next line is a correction.
            is_readback = any(len(r) >= 8 for r in digit_word_runs(turn.agent_text))
            if is_readback and call.readback_turn is None and reads_back(turn.agent_text, number):
                call.readback_turn = len(call.turns) - 1
            next_is_correction = i + 1 < len(script["lines"]) and script["lines"][i + 1].startswith("no,")
            if is_readback and not next_is_correction:
                turn = await play(ws, CONFIRM[lang])
                call.turns.append(turn)
                check_reask(call, turn, provided, number)
                if turn.escalation:
                    break
    save(call)
    return call


def check_reask(call: Call, turn: Turn, provided: set[str], number: str) -> None:
    for f in provided:
        if f == "number" and digit_word_runs(turn.agent_text) and any(len(r) >= 8 for r in digit_word_runs(turn.agent_text)):
            continue  # a read-back is not a re-ask
        if ASKS[f].search(turn.agent_text or ""):
            call.reasks.append((f, turn.agent_text))


def save(call: Call) -> None:
    TRANSCRIPTS.mkdir(parents=True, exist_ok=True)
    data = [{"caller_line": t.caller_line, "heard": t.heard, "agent": t.agent_text,
             "audio_clips": len(t.agent_audio), "escalation": t.escalation, "errors": t.errors,
             "timings": t.timings} for t in call.turns]
    (TRANSCRIPTS / f"{call.name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n--- {call.name} ---")
    if call.greeting:
        print(f"  AGENT (on connect): {call.greeting.agent_text}")
    for t in call.turns:
        print(f"  CALLER (heard): {t.heard}")
        print(f"  AGENT: {t.agent_text}" + (f"   [ESCALATE {t.escalation.get('reason')}]" if t.escalation else ""))


def assert_common(call: Call) -> None:
    g = call.greeting
    assert g and g.agent_text == FIRST_MESSAGE, f"first message not spoken verbatim first: {g and g.agent_text!r}"
    assert g.agent_audio, "opening line had no audio"
    lang = SCRIPTS[call.name]["lang"]
    if call.name != "router_unclear":
        assert call.turns[0].agent_text.strip() == FIRST_TURN[lang],             f"[FIRST TURN] line not verbatim after the language reply: {call.turns[0].agent_text!r}"
    for t in call.turns:
        assert not t.errors, f"server errors: {t.errors}"
        assert t.agent_text, f"agent went silent after {t.caller_line!r}"
        assert t.agent_audio, f"no agent audio after {t.caller_line!r}"
        assert "!" not in t.agent_text and "！" not in t.agent_text, f"exclamation mark: {t.agent_text!r}"
        assert not BANNED.search(t.agent_text), f"banned phrase: {t.agent_text!r}"
    assert not call.reasks, f"re-asked a field it already had: {call.reasks}"


# ---------------------------------------------------------------------------- server fixture


@pytest.fixture(scope="session", autouse=True)
def server():
    try:
        if httpx.get(f"http://127.0.0.1:{PORT}/", timeout=1).status_code == 200:
            yield
            return
    except httpx.HTTPError:
        pass
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    log = open(ROOT / "out" / f"test_server_{PORT}.log", "w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "server:app", "--port", str(PORT)],
                            cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=env)
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            if httpx.get(f"http://127.0.0.1:{PORT}/", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.5)
    else:
        proc.terminate()
        raise RuntimeError("server did not start")
    yield
    proc.terminate()
    proc.wait(timeout=10)
    log.close()


# ---------------------------------------------------------------------------- the four calls


def test_english_clean():
    call = asyncio.run(run_call("english_clean"))
    assert_common(call)
    esc = call.escalation
    assert esc, "escalate never fired"
    assert call.readback_turn is not None, "number was never read back digit by digit"
    accepted_at = next(i for i, t in enumerate(call.turns) if t.caller_line == SCRIPTS["english_clean"]["lines"][4])
    assert call.readback_turn < accepted_at, "read-back came after the number was accepted"
    assert esc.get("reason") == "all_fields", esc
    assert "ahmed" in esc.get("caller_name", "").lower(), esc
    assert "muscat" in (esc.get("company") or "").lower(), esc
    assert re.sub(r"\D", "", esc.get("callback_number", "")) == "95443211", esc
    assert esc.get("symptoms") and esc.get("started_at"), esc


def test_arabic_clean():
    call = asyncio.run(run_call("arabic_clean"))
    assert_common(call)
    for t in call.turns:
        assert arabic_ratio(t.agent_text) >= 0.75, f"not Arabic: {t.agent_text!r}"
    esc = call.escalation
    assert esc, "escalate never fired"
    assert esc.get("language") == "ar", esc


def test_code_switched():
    call = asyncio.run(run_call("code_switched"))
    assert_common(call)
    for t in call.turns:
        assert not LANG_ANNOUNCE.search(t.agent_text), f"announced a language change: {t.agent_text!r}"
        assert arabic_ratio(t.agent_text) >= 0.75, f"derailed out of Arabic: {t.agent_text!r}"
    cs_line = SCRIPTS["code_switched"]["lines"][3]
    cs_turn = next(t for t in call.turns if t.caller_line == cs_line)
    assert not REPEAT_REQUEST.search(cs_turn.agent_text), f"derailed on code-switching: {cs_turn.agent_text!r}"
    esc = call.escalation
    assert esc, "stopped collecting: escalate never fired"


def test_digit_correction():
    call = asyncio.run(run_call("digit_correction"))
    assert_common(call)
    lines = SCRIPTS["digit_correction"]["lines"]
    first = next(t for t in call.turns if t.caller_line == lines[2])
    assert reads_back(first.agent_text, "95443211"), f"no read-back of 95443211: {first.agent_text!r}"
    fixed = next(t for t in call.turns if t.caller_line == lines[3])
    runs = [r for r in digit_word_runs(fixed.agent_text) if len(r) == 8]
    assert runs, f"did not read all 8 digits back after the correction: {fixed.agent_text!r}"
    diff = [i for i, (a, b) in enumerate(zip("95443211", runs[0])) if a != b]
    assert runs[0] == "95473211" and diff == [3], f"expected only the 4th digit to change: got {runs[0]}"


def test_router_unclear():
    """[FIRST TURN]: too short or unclear -> ask the unclear line once; still unclear -> Arabic."""
    call = asyncio.run(run_call("router_unclear"))
    assert_common(call)
    first, second = call.turns[0].agent_text, call.turns[1].agent_text
    assert first.strip() == UNCLEAR_LINE, f"did not ask the unclear line verbatim: {first!r}"
    assert second.strip() == FIRST_TURN["ar"], f"did not default to Arabic: {second!r}"
