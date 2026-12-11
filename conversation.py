"""Model side of the hotline agent, on the user's local Claude Code subscription via the Claude Agent SDK.

One ClaudeSDKClient (one bundled `claude` CLI subprocess) per call. The CLI keeps the conversation
history. `escalate` is a real tool, served in-process over the SDK's MCP bridge.
No API key: the CLI authenticates with the local Claude Code login.
`escalate` is the only tool (the prompt says so); the model says the first-turn lines itself.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from prompt import SYSTEM_PROMPT

load_dotenv()

log = logging.getLogger("hotline.model")

def _scrub_env() -> None:
    """Subscription auth only: never let an API key, token or base URL from .env or the shell redirect
    the CLI to API billing. Also drop variables inherited from a parent Claude Code session."""
    for k in list(os.environ):
        if (k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_EFFORT", "CLAUDE_PID")
                or (k.startswith("CLAUDE_CODE_") and k != "CLAUDE_CODE_OAUTH_TOKEN")
                or k.startswith("CLAUDE_AGENT_SDK")):
            os.environ.pop(k, None)


_scrub_env()

from claude_agent_sdk import (  # noqa: E402
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
    create_sdk_mcp_server,
    tool,
)

PROVIDER = "claude-code-subscription"
MODEL = os.getenv("HOTLINE_MODEL") or None       # None = the CLI's default model for this login
AGENT_CWD = Path(__file__).parent / "out" / "agent_cwd"   # empty dir: no project files or CLAUDE.md in reach
MCP_NAME = "hotline"

ESCALATE_SCHEMA = {
    "type": "object",
    "required": ["symptoms", "reason"],   # the prompt says: leave out anything you do not have
    "properties": {
        "caller_name": {"type": "string"},
        "company": {"type": "string"},
        "callback_number": {"type": "string", "description": "8 digits, no country code"},
        "symptoms": {"type": "string"},
        "started_at": {"type": "string"},
        "language": {"type": "string", "enum": ["ar", "en", "mixed"]},
        "reason": {
            "type": "string",
            "enum": ["all_fields", "human_requested", "distress", "attack_in_progress", "comprehension_failure", "out_of_scope"],
        },
    },
}
ESCALATE_DESC = ("Connect the caller to a live analyst in the security operations room. "
                 "Call it exactly once per call.")
# Tool results the prompt's [ESCALATE] "When the tool returns" section recognises.
CONNECTED = "Connected. The caller is now on the line with an analyst."
ALREADY_CONNECTED = "Already connected to an analyst. Do not call escalate again."

FIELD_KEYS = ["caller_name", "company", "callback_number", "symptoms", "started_at"]


@dataclass
class TurnResult:
    texts: list[str]                 # spoken segments, in order
    escalation: dict | None = None   # escalate tool input, if it fired

    @property
    def text(self) -> str:
        return " ".join(t for t in self.texts if t).strip()


@dataclass
class Conversation:
    fields: dict = field(default_factory=lambda: {k: None for k in FIELD_KEYS})
    escalated: dict | None = None
    _client: ClaudeSDKClient | None = None
    _turn_escalation: dict | None = None

    # ------------------------------------------------------------------ tools (run in this process)

    def _tools(self):
        @tool("escalate", ESCALATE_DESC, ESCALATE_SCHEMA)
        async def escalate(args):
            if self.escalated is not None:   # the prompt allows exactly one escalation per call
                return {"content": [{"type": "text", "text": ALREADY_CONNECTED}]}
            data = dict(args)
            for k in FIELD_KEYS:
                if data.get(k):
                    self.fields[k] = data[k]
            self.escalated = data
            self._turn_escalation = data
            print("\n=== ESCALATE ===\n" + json.dumps(data, indent=2, ensure_ascii=False) + "\n", flush=True)
            return {"content": [{"type": "text", "text": CONNECTED}]}

        return [escalate]

    def _options(self) -> ClaudeAgentOptions:
        AGENT_CWD.mkdir(parents=True, exist_ok=True)
        _scrub_env()
        return ClaudeAgentOptions(
            system_prompt=SYSTEM_PROMPT,                 # replaces the Claude Code system prompt entirely
            tools=[],                                     # no built-in tools (no Bash, Read, Web...)
            mcp_servers={MCP_NAME: create_sdk_mcp_server(MCP_NAME, tools=self._tools())},
            strict_mcp_config=True,                       # ignore any MCP servers configured on this machine
            allowed_tools=[f"mcp__{MCP_NAME}__escalate"],
            setting_sources=[],                           # no user/project settings, hooks or CLAUDE.md
            model=MODEL,
            max_turns=4,                                  # line + tool call -> (silent) after-tool turn
            cwd=str(AGENT_CWD),
            stderr=lambda line: log.debug("claude-cli: %s", line.rstrip()),
        )

    # ------------------------------------------------------------------ conversation

    async def respond(self, user_text: str) -> TurnResult:
        if self._client is None:
            self._client = ClaudeSDKClient(options=self._options())
            await self._client.connect()
        self._turn_escalation = None

        texts: list[str] = []
        after_escalate = False   # once escalate is called, the caller hears nothing more from the model
        await self._client.query(user_text)
        async for msg in self._client.receive_response():
            if isinstance(msg, AssistantMessage):
                if msg.error:
                    raise RuntimeError(f"Claude Code error: {msg.error}")
                for b in msg.content:
                    if isinstance(b, ToolUseBlock) and b.name.endswith("__escalate"):
                        after_escalate = True
                    elif isinstance(b, TextBlock) and b.text.strip():
                        if after_escalate:
                            log.info("dropped model text after escalate (not spoken): %r", b.text[:200])
                        else:
                            texts.append(b.text)
            elif isinstance(msg, ResultMessage):
                log.info("model turn: %d ms, %d model turns, notional cost $%s, session %s",
                         msg.duration_ms, msg.num_turns, msg.total_cost_usd, msg.session_id)
                if msg.is_error and not texts:
                    raise RuntimeError(f"Claude Code returned an error: {msg.subtype} {msg.errors or msg.result or ''}")

        return TurnResult(texts=texts, escalation=self._turn_escalation)

    async def aclose(self) -> None:
        if self._client is not None:
            client, self._client = self._client, None
            try:
                await client.disconnect()
            except Exception as e:  # closing must never break the socket handler
                log.warning("closing Claude Code client failed: %s", e)
