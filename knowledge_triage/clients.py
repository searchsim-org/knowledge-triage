"""Unified chat-completion client interface across four providers.

All clients expose `complete(messages, **kwargs) -> ChatResult`. Each call is
recorded in the spend ledger. Retries on transient errors via tenacity.
"""
from __future__ import annotations

import json
import pathlib
import re
import time
from dataclasses import dataclass
from typing import Any

from tenacity import retry, stop_after_attempt, wait_exponential

from .secrets import get, repo_root
from .spend import CallRecord, estimate_cost, record


@dataclass
class ChatResult:
    text: str
    prompt_tokens: int
    completion_tokens: int
    raw: Any = None


class BaseClient:
    provider: str = ""
    model: str = ""

    def complete(self, messages: list[dict], *, max_tokens: int = 1024,
                 temperature: float = 0.0, purpose: str = "", transcript_id: str = "",
                 cap_usd: float = 30.0) -> ChatResult:
        raise NotImplementedError


# ---------- OpenAI / OpenAI-compatible (Passau) ---------------------------

class OpenAICompatibleClient(BaseClient):
    """Works for openai.com, the Passau gateway, and any /v1/chat/completions endpoint.

    Handles the GPT-5.x / o-series parameter shift: newer OpenAI models
    require `max_completion_tokens` instead of `max_tokens`, and many of them
    do not accept temperature=0 (they fix temperature internally).
    """

    def __init__(self, model: str, *, provider: str, api_key: str, base_url: str | None = None):
        from openai import OpenAI
        self.provider = provider
        self.model = model
        self._client = OpenAI(api_key=api_key, base_url=base_url, timeout=120.0)

    def _uses_new_token_param(self) -> bool:
        m = self.model.lower()
        # gpt-5.x and o1/o3/o4 use max_completion_tokens, not max_tokens
        return (
            m.startswith("gpt-5")
            or m.startswith("o1")
            or m.startswith("o3")
            or m.startswith("o4")
        )

    def _supports_temperature(self) -> bool:
        # GPT-5.x and o-series ignore/reject temperature; only accept default
        return not self._uses_new_token_param()

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=20))
    def complete(self, messages, *, max_tokens=1024, temperature=0.0, purpose="",
                 transcript_id="", cap_usd=30.0):
        kwargs: dict = {"model": self.model, "messages": messages}
        if self._uses_new_token_param():
            kwargs["max_completion_tokens"] = max_tokens
        else:
            kwargs["max_tokens"] = max_tokens
        if self._supports_temperature():
            kwargs["temperature"] = temperature
        resp = self._client.chat.completions.create(**kwargs)
        usage = getattr(resp, "usage", None)
        pt = getattr(usage, "prompt_tokens", 0) if usage else 0
        ct = getattr(usage, "completion_tokens", 0) if usage else 0
        cost = estimate_cost(self.provider, self.model, pt, ct)
        record(
            CallRecord(self.provider, self.model, pt, ct, cost, purpose, transcript_id),
            cap_usd=cap_usd,
        )
        text = resp.choices[0].message.content or ""
        return ChatResult(text=text, prompt_tokens=pt, completion_tokens=ct, raw=resp)


def openai_client(model: str = "gpt-4o-mini") -> OpenAICompatibleClient:
    return OpenAICompatibleClient(
        model=model,
        provider="openai",
        api_key=get("OPENAI_API_KEY", required=True),
    )


def passau_client(model: str = "qwen35-397b") -> OpenAICompatibleClient:
    return OpenAICompatibleClient(
        model=model,
        provider="passau",
        api_key=get("CUSTOM_LLM_API_KEY", required=True),
        base_url=get("CUSTOM_LLM_ENDPOINT", required=True).rstrip("/") + "/v1",
    )


# ---------- Anthropic API direct ------------------------------------------

class AnthropicClient(BaseClient):
    def __init__(self, model: str = "claude-sonnet-4-6"):
        from anthropic import Anthropic
        self.provider = "anthropic"
        self.model = model
        self._client = Anthropic(api_key=get("ANTHROPIC_API_KEY", required=True))

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=20))
    def complete(self, messages, *, max_tokens=1024, temperature=0.0, purpose="",
                 transcript_id="", cap_usd=30.0):
        # Split out system prompt if present (Anthropic API takes it separately)
        sys_blocks = [m["content"] for m in messages if m["role"] == "system"]
        rest = [m for m in messages if m["role"] != "system"]
        kwargs = dict(model=self.model, messages=rest, max_tokens=max_tokens, temperature=temperature)
        if sys_blocks:
            kwargs["system"] = "\n\n".join(sys_blocks)
        resp = self._client.messages.create(**kwargs)
        pt = resp.usage.input_tokens
        ct = resp.usage.output_tokens
        cost = estimate_cost(self.provider, self.model, pt, ct)
        record(
            CallRecord(self.provider, self.model, pt, ct, cost, purpose, transcript_id),
            cap_usd=cap_usd,
        )
        text = "".join(b.text for b in resp.content if hasattr(b, "text"))
        return ChatResult(text=text, prompt_tokens=pt, completion_tokens=ct, raw=resp)


# ---------- Claude Code Agent SDK (Max-200 subscription) -------------------

# Persistent state for rate-limit awareness. Stored as JSON so a long batch
# resumed in a new process keeps the same window-end memory.
_RATE_STATE = repo_root() / "experiments" / "results" / "claude_code_rate.json"


def _load_rate_state() -> dict:
    if _RATE_STATE.exists():
        try:
            return json.loads(_RATE_STATE.read_text())
        except Exception:
            return {}
    return {}


def _save_rate_state(state: dict) -> None:
    _RATE_STATE.parent.mkdir(parents=True, exist_ok=True)
    _RATE_STATE.write_text(json.dumps(state, indent=2))


_RATE_LIMIT_MARKERS = (
    "rate limit",
    "rate_limit",
    "quota",
    "usage limit",
    "5-hour",
    "5 hour",
    "Claude usage limit reached",
    "limit reached",
    "Please wait",
    "try again later",
)


def _looks_like_rate_limit(err_msg: str) -> bool:
    low = err_msg.lower()
    return any(m.lower() in low for m in _RATE_LIMIT_MARKERS)


def _parse_reset_time(err_msg: str) -> float | None:
    """Try to parse a reset epoch from an error message. Returns seconds-from-now
    until reset, or None if unparseable. Looks for patterns like
    'reset at 2026-05-03 18:00:00' or 'try again in 1h 23m'.
    """
    # Pattern: "in Xh Ym" or "in Xh"
    m = re.search(r"in\s+(\d+)\s*h(?:\s*(\d+)\s*m)?", err_msg, re.I)
    if m:
        hours = int(m.group(1))
        mins = int(m.group(2) or 0)
        return hours * 3600 + mins * 60
    # Pattern: epoch hint
    m = re.search(r"reset.*?(\d{10,})", err_msg, re.I)
    if m:
        epoch = int(m.group(1))
        return max(0, epoch - time.time())
    return None


class ClaudeUsageLimitReached(RuntimeError):
    """Raised when the Max-200 quota is exhausted. Carries seconds_until_reset
    if known, else None."""

    def __init__(self, msg: str, seconds_until_reset: float | None = None):
        super().__init__(msg)
        self.seconds_until_reset = seconds_until_reset


class ClaudeCodeSDKClient(BaseClient):
    """Uses the Claude Agent SDK against the user's Max-200 subscription.

    Cost is recorded as 0 (subscription) but token counts are still logged so
    quota usage can be tracked. Implements rate-limit awareness:

      * Records the time of last rate-limit error and the parsed reset window
        in `experiments/results/claude_code_rate.json` so a resumed batch
        does not keep slamming the API.
      * If `wait_on_limit=True`, blocks until the window resets (sleeps with
        a 30-second poll cadence so the user can interrupt).
      * If `wait_on_limit=False`, raises `ClaudeUsageLimitReached` so a
        runner can decide to skip-and-resume later.
    """

    def __init__(self, model: str = "claude-sonnet-4-6", *, wait_on_limit: bool = False,
                 max_wait_sec: float = 6 * 3600):
        self.provider = "claude_code_sdk"
        self.model = model
        self.wait_on_limit = wait_on_limit
        self.max_wait_sec = max_wait_sec

    def _check_window(self) -> None:
        state = _load_rate_state()
        reset_at = state.get("reset_at")
        if reset_at is None:
            return
        remaining = reset_at - time.time()
        if remaining <= 0:
            # Window expired — clear it
            _save_rate_state({})
            return
        if self.wait_on_limit and remaining <= self.max_wait_sec:
            self._sleep_until(reset_at)
            _save_rate_state({})
        else:
            raise ClaudeUsageLimitReached(
                f"Claude Code subscription quota exhausted; resets in "
                f"{int(remaining)}s (~{remaining / 3600:.1f}h). Skipping.",
                seconds_until_reset=remaining,
            )

    def _sleep_until(self, epoch: float) -> None:
        while True:
            remaining = epoch - time.time()
            if remaining <= 0:
                return
            poll = min(30.0, remaining)
            print(
                f"[claude_code_sdk] quota window: sleeping {poll:.0f}s "
                f"({remaining / 60:.1f}m remaining)"
            )
            time.sleep(poll)

    def complete(self, messages, *, max_tokens=1024, temperature=0.0, purpose="",
                 transcript_id="", cap_usd=30.0):
        del max_tokens, temperature  # SDK manages model-side; cap_usd kept for ledger
        self._check_window()

        import asyncio

        try:
            from claude_agent_sdk import query, ClaudeAgentOptions
        except ImportError as e:
            raise RuntimeError(
                "claude-agent-sdk not installed; run `pip install claude-agent-sdk`"
            ) from e

        sys_blocks = [m["content"] for m in messages if m["role"] == "system"]
        sys_prompt = "\n\n".join(sys_blocks)
        prompt_parts = []
        for m in messages:
            if m["role"] == "system":
                continue
            prompt_parts.append(f"[{m['role'].upper()}] {m['content']}")
        flattened = "\n\n".join(prompt_parts)

        async def _run() -> str:
            opts = ClaudeAgentOptions(
                system_prompt=sys_prompt or None,
                model=self.model,
                max_turns=1,
            )
            chunks: list[str] = []
            async for msg in query(prompt=flattened, options=opts):
                if hasattr(msg, "content"):
                    for block in msg.content or []:
                        if hasattr(block, "text"):
                            chunks.append(block.text)
            return "".join(chunks)

        try:
            text = asyncio.run(_run())
        except Exception as e:
            err_msg = str(e)
            if _looks_like_rate_limit(err_msg):
                # Parse reset, persist, raise structured error
                reset_in = _parse_reset_time(err_msg)
                state: dict[str, Any] = {"last_limit_at": time.time(), "raw_error": err_msg[:400]}
                if reset_in is not None:
                    state["reset_at"] = time.time() + reset_in
                else:
                    # Unknown reset → conservatively assume 5h window
                    state["reset_at"] = time.time() + 5 * 3600
                _save_rate_state(state)
                if self.wait_on_limit:
                    self._sleep_until(state["reset_at"])
                    _save_rate_state({})
                    text = asyncio.run(_run())
                else:
                    remaining = state["reset_at"] - time.time()
                    raise ClaudeUsageLimitReached(
                        f"Claude Code subscription quota exhausted; resets in "
                        f"{int(remaining)}s (~{remaining / 3600:.1f}h).",
                        seconds_until_reset=remaining,
                    ) from e
            else:
                raise

        pt = max(1, sum(len(m["content"]) for m in messages) // 4)
        ct = max(1, len(text) // 4)
        record(
            CallRecord(self.provider, self.model, pt, ct, 0.0, purpose, transcript_id),
            cap_usd=cap_usd if cap_usd is not None else 1e9,
        )
        return ChatResult(text=text, prompt_tokens=pt, completion_tokens=ct)


# ---------- Factory -------------------------------------------------------

def get_client(spec: str, **kwargs) -> BaseClient:
    """Spec format: 'provider:model', e.g.
       openai:gpt-5.4-nano
       openai:gpt-5.4-mini
       passau:qwen3-next-80b-a3b-instruct
       anthropic:claude-haiku-4-5
       claude_code:claude-sonnet-4-6   (uses Max-200 subscription)

    Provider-specific kwargs are forwarded:
       claude_code accepts wait_on_limit (default False) and max_wait_sec.
    """
    provider, model = spec.split(":", 1)
    if provider == "openai":
        return openai_client(model)
    if provider == "passau":
        return passau_client(model)
    if provider == "anthropic":
        return AnthropicClient(model)
    if provider == "claude_code":
        return ClaudeCodeSDKClient(model, **kwargs)
    raise ValueError(f"Unknown provider {provider!r}")
