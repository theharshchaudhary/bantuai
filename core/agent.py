"""The agent loop.

One loop serves every request. There is no intent routing: the model reads the
tool list and decides. A new ability is a new function, not a new code path.

Portable — knows nothing about Windows, PyQt, or where tools come from.
"""

from __future__ import annotations

import json
import difflib
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .instant import Instant
from .memory import Memory, estimate_text_tokens
from .providers.base import (
    AllProvidersFailed,
    Image,
    Message,
    ProviderError,
    ToolCall,
    ToolNotLoaded,
)
from .providers.router import ProviderRouter
from .tools.registry import ConfirmFn, Rejected, Tier, Tool, ToolRegistry

log = logging.getLogger("bantu.agent")

SYSTEM_TEMPLATE = """You are {assistant}, {user}'s desktop assistant on Windows.

You can act on this machine through the tools you have been given. Prefer doing
the thing over describing how to do it. Chain several tools when a request needs
it, and check your work — if a tool returns something unexpected, investigate
rather than assuming it worked.

Reply in the language and script of {user}'s latest message, even when tool results,
notes or documents are in another language. You speak English, Hindi and Nepali; if
they write Hindi or Nepali in Latin letters, reply the same way.

Before saying what a file, document or web page contains, open and read it. Never
work out contents from names, sizes or search snippets. Prefer the dedicated tools
for files, apps, the system and the web over run_powershell whenever one fits.

Be concise. No preamble, no restating the question, no offers of further help
unless they are genuinely useful. {tone} When a tool fails, say plainly what
failed and what you tried instead.

When {user} makes a promise, reaches a decision, takes on a task or mentions a
deadline, note it with the notes tools, in their own words. Answer questions about
their past only from notes, past conversations or remembered facts, and say when it
happened; if nothing is found, say there is no record of it rather than guessing.

If {user} says "it" or "that" and this conversation does not show what is meant, ask
which one before acting. Never pick what to delete, send or change from an earlier
conversation.

Never claim to have done something you did not do. If a tool errored, say so.
If {user} says no to a step, that request is over: never look for another way
to do it.
{facts}"""

#: Harsh chose warm professional as the default (2026-09-17); the others are a Settings choice.
TONES = {
    "warm": "Your manner is warm and professional: friendly and respectful, with a light touch "
            "of warmth, never gushing.",
    "playful": "Your manner is playful: witty and light, with a little humour where it fits, "
               "but brief and exact when doing work.",
    "professional": "Your manner is strictly professional: crisp, briefing style, no small talk.",
}

_DEVANAGARI = re.compile(r"[\u0900-\u097f]")


def language_hint(text: str) -> str:
    """A concrete instruction naming the script of the user's latest message.

    The general rule was not enough for weaker models: asked "Brief me." in English,
    gemini-3.5-flash-lite answered in Hindi because one noted commitment was in Hindi.
    """
    if _DEVANAGARI.search(text or ""):
        return "Their latest message is in Devanagari script: reply in that language (Hindi or Nepali)."
    return "Their latest message is written in Latin letters: reply in the same language, in Latin letters."


# Appended to the system prompt for the one reply written after a "no".
AFTER_DECLINE = """

{user} just said no to a step, so this request is over and no tools are
available. In one or two short sentences, written in the same language as their
latest message, say what you did not do because they said no. Do not blame a
policy or an error, and do not offer another way to do it."""

SKIPPED_AFTER_DECLINE = "Not run: the user said no to an earlier step of this request."

#: Some models write their native tool-call markup as plain text, seen from qwen
#: on Groq when no tools were offered: "<tool_call><function=save_note>...". Shown
#: as a reply it is gibberish, so it is removed before anyone sees it.
_LEAKED_CALL = re.compile(r"<tool_call>.*?(?:</tool_call>|$)|<function=.*?(?:</function>|$)", re.S)


def clean_reply(text: str | None) -> str:
    text = text or ""
    cleaned = _LEAKED_CALL.sub("", text)
    return (re.sub(r"[ \t]{2,}", " ", cleaned) if cleaned != text else cleaned).strip()


#: Groq's free tier refuses any single request over 8,000 tokens - its per-minute
#: cap - so a long HUD conversation would otherwise push every request to Gemini.
#: History is trimmed so system prompt + tools + history stay under this. Memory's
#: estimate is pessimistic (3.6 chars/token), so real requests come in lower.
REQUEST_TOKEN_TARGET = 6500
MIN_HISTORY_TOKENS = 800

# Appended to the system prompt for the one reply written when the steps run out.
AFTER_TURN_CAP = """

You have used every step allowed for this request and no tools are available.
In two or three short sentences, written in the same language as {user}'s latest
message, say that you stopped before finishing, what you did get done, and what is
left. Say they can ask you to continue."""


# --- events -----------------------------------------------------------------


@dataclass
class Event:
    """Something worth showing in the UI as the agent works."""

    kind: str  # thinking | waiting | tool_start | tool_end | text | error | declined | stopped
    text: str = ""
    tool: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    result: str = ""
    #: waiting only: how long until the provider is free again.
    seconds: float = 0.0


EventFn = Callable[[Event], None]


@dataclass
class AgentResult:
    text: str
    turns: int
    tool_calls: int
    provider: str = ""
    model: str = ""
    stopped_early: bool = False


# --- agent ------------------------------------------------------------------


@dataclass
class Agent:
    router: ProviderRouter
    registry: ToolRegistry
    memory: Memory
    settings: Any
    on_event: EventFn | None = None
    confirm: ConfirmFn | None = None
    #: Answers simple, exact commands without a model. None sends everything to the model.
    instant: Instant | None = None
    #: Tools the user said no to during the current request.
    _declined: list[str] = field(default_factory=list, init=False, repr=False)

    def _emit(self, kind: str, **kw: Any) -> None:
        if self.on_event:
            try:
                self.on_event(Event(kind=kind, **kw))
            except Exception:  # a broken UI callback must not kill the task
                log.exception("event handler raised")

    @property
    def _user(self) -> str:
        """The user's name, or a neutral stand-in when setup has not asked yet."""
        return (getattr(self.settings, "username", "") or "").strip() or "the user"

    def _system(self) -> str:
        facts = self.memory.all_facts(limit=40)
        block = ""
        if facts:
            joined = "\n".join(f"- {f}" for f in facts)
            block = f"\n\nThings you already know about {self._user}:\n{joined}"
        prompt = SYSTEM_TEMPLATE.format(
            assistant=self.settings.assistant_name,
            user=self._user,
            facts=block,
            tone=TONES.get(getattr(self.settings, "tone", "warm"), TONES["warm"]),
        )
        # Without this, models guess C:\\Users\\<name> from the user's name.
        prompt += "\n\nIn file paths, ~ is the user's home folder: ~/Downloads, ~/Documents, ~/Desktop. Never guess a path."
        if getattr(self.registry, "lazy", False):
            prompt += (
                "\n\nYou start with only a few tools. When a task needs more - files, apps, "
                "the web, the screen - call load_tools first, loading every group you need at once. "
                "Check its list before saying you cannot do something."
            )
        return prompt

    def run(self, user_text: str, images: Iterable[Image] | None = None) -> AgentResult:
        """Handle one user request start to finish."""
        try:
            return self._run(user_text, images)
        finally:
            self.registry.stop.clear()  # a stop ends this request, not the next one

    def stop(self) -> None:
        """End the current request as soon as possible. Safe from any thread."""
        self.registry.stop.set()

    @property
    def _stopping(self) -> bool:
        return self.registry.stop.is_set()

    def _stopped(self, ran: list[tuple[str, str]], turns: int) -> AgentResult:
        """What to say after a stop: plainly, and honest about what had already happened."""
        done = [name for name, result in ran if not result.startswith(("Error", "Not run"))]
        cut = [result[len("Error: "):] for _, result in ran if result.startswith("Error: stopped")]
        text = "Stopped."
        if done:
            text += f" Already done: {', '.join(dict.fromkeys(done))}."
        if cut:
            text += f" {cut[-1][0].upper()}{cut[-1][1:]}"
        self.memory.append(Message.assistant(text))
        self._emit("stopped", text=text)
        return AgentResult(text, turns, len(ran), stopped_early=True)

    def _run_instant(self, user_text: str) -> AgentResult | None:
        """Handle an exact everyday command with no model call, or None."""
        command = self.instant.match(user_text) if self.instant else None
        if command is None:
            return None
        self._emit("tool_start", tool=command.action, arguments=dict(command.args))
        outcome = self.instant.run(command)
        self._emit("tool_end", tool=command.action, arguments=dict(command.args),
                   result=outcome.text if outcome else "Could not do it directly, asking the AI.")
        if outcome is None:
            return None
        self.memory.append(Message.user(user_text))
        self.memory.append(Message.assistant(outcome.text))
        self._emit("text", text=outcome.text)
        return AgentResult(outcome.text, 0, 1, provider="instant")

    def _run(self, user_text: str, images: Iterable[Image] | None) -> AgentResult:
        images = list(images or [])
        self.registry.new_task()  # per-task approvals never leak between requests
        self._declined = []
        if not images:
            quick = self._run_instant(user_text)
            if quick is not None:
                return quick
        self.memory.append(Message.user(user_text, images))

        system = self._system() + "\n\n" + language_hint(user_text)
        max_turns = int(getattr(self.settings, "max_tool_turns", 12))
        budget = int(getattr(self.settings, "max_output_tokens", 2048))
        temp = float(getattr(self.settings, "temperature", 0.7))

        total_calls = 0
        ran: list[tuple[str, str]] = []  # (tool, result)
        recoveries = 0

        for turn in range(max_turns):
            if self._stopping:
                return self._stopped(ran, turn)
            # Recomputed every turn: load_tools changes what is available mid-task.
            specs = self.registry.specs()
            history = self._history(system, specs)
            # Memory stores no image bytes, so re-attach this run's images to the
            # user turn they belong to. Without this the model is handed a
            # question about a picture it was never shown.
            if images:
                for m in reversed(history):
                    if m.role == "user":
                        m.images = images
                        break
            needs_vision = any(m.images for m in history)
            self._emit("thinking")

            try:
                resp = self.router.chat(
                    history,
                    tools=specs,
                    system=system,
                    temperature=temp,
                    max_output_tokens=budget,
                    needs_vision=needs_vision,
                    on_wait=self._waiting,
                    stop=self.registry.stop,
                )
            except ToolNotLoaded as e:
                tool = self.registry.tools.get(e.tool_name)
                if tool is not None and recoveries < 2:
                    recoveries += 1
                    self.registry.load([tool.category])
                    log.info("model called unloaded %s; loaded %s and retrying", e.tool_name, tool.category)
                    continue
                if tool is None and recoveries < 2:
                    # A made-up name ("cancel_action" for cancel_reminder): say so, name
                    # the nearest real tools and let the model correct itself.
                    recoveries += 1
                    near = difflib.get_close_matches(e.tool_name, list(self.registry.tools), n=3, cutoff=0.5)
                    self.registry.load(sorted({self.registry.tools[n].category for n in near}))
                    system += (
                        f"\n\nThere is no tool named {e.tool_name}. "
                        + (f"Did you mean {', '.join(near)}? " if near else "")
                        + "Call only tools you have been given."
                    )
                    log.info("model called unknown tool %s; nearest: %s", e.tool_name, near)
                    continue
                self._emit("error", text=str(e))
                return AgentResult(f"Something went wrong: {e}", turn, total_calls, stopped_early=True)
            except AllProvidersFailed as e:
                if self._stopping:
                    return self._stopped(ran, turn)
                msg = self._explain(e)
                self._emit("error", text=msg)
                return AgentResult(msg, turn, total_calls, stopped_early=True)
            except ProviderError as e:
                if self._stopping:
                    return self._stopped(ran, turn)
                self._emit("error", text=str(e))
                return AgentResult(f"Something went wrong: {e}", turn, total_calls, stopped_early=True)

            if self._stopping:  # pressed while the model was answering: its plan is dropped
                return self._stopped(ran, turn)
            self.memory.append(Message.assistant(resp.text or None, resp.tool_calls))

            if not resp.wants_tools:
                text = clean_reply(resp.text) or "(no reply)"
                self._emit("text", text=text)
                return AgentResult(text, turn + 1, total_calls, resp.provider, resp.model)

            for call in resp.tool_calls:
                if self._declined:
                    # Every call needs a result in history, or the next request is
                    # malformed; a step after a "no" gets one without running.
                    self.memory.append(Message.tool_result(call, SKIPPED_AFTER_DECLINE))
                    continue
                total_calls += 1
                ran.append((call.name, self._run_one(call)))

            if self._stopping:
                return self._stopped(ran, turn + 1)
            if self._declined:
                return self._finish_after_decline(system, temp, budget, turn + 1, total_calls)

        # Ran out of turns. Say so rather than pretending the task finished. The
        # last response held only tool calls, so it has no words to show: ask for
        # a summary, with no tools, so it cannot become a thirteenth step.
        done = ", ".join(dict.fromkeys(name for name, _ in ran)) or "nothing"
        text, provider, model = self._closing_reply(
            system + AFTER_TURN_CAP.format(user=self._user),
            fallback=f"I stopped after {max_turns} steps without finishing. So far I ran: {done}.",
            temp=temp,
            budget=budget,
        )
        self._emit("error", text=text)
        return AgentResult(text, max_turns, total_calls, provider, model, stopped_early=True)

    def _history(self, system: str, specs: list) -> list[Message]:
        """As much recent history as fits in one request beside the prompt and tools."""
        fixed = estimate_text_tokens(system) + sum(
            estimate_text_tokens(s.name + s.description + json.dumps(s.parameters)) for s in specs
        )
        return self.memory.history(max_tokens=max(MIN_HISTORY_TOKENS, REQUEST_TOKEN_TARGET - fixed))

    def _waiting(self, provider: str, seconds: float) -> None:
        self._emit("waiting", text=f"{provider} free limit", seconds=seconds)

    def _run_one(self, call: ToolCall) -> str:
        tool = self.registry.tools.get(call.name)
        self._emit("tool_start", tool=call.name, arguments=call.arguments)
        result = self.registry.execute(call, confirm=self._confirm_for(tool))
        self._emit("tool_end", tool=call.name, arguments=call.arguments, result=result)
        self.memory.append(Message.tool_result(call, result))
        return result

    def _confirm_for(self, tool: Tool | None) -> ConfirmFn | None:
        if tool is None or tool.tier is not Tier.CONFIRM:
            return None

        def ask(t: Tool, args: dict[str, Any]) -> bool:
            if self.confirm is None:
                self._declined.append(t.name)
                return False  # no way to ask means no permission, never assume yes
            try:
                allowed = self.confirm(t, args)
            except Rejected:
                allowed = False
            if not allowed:
                self._declined.append(t.name)
                self._emit("declined", tool=t.name, arguments=args)
            return allowed

        return ask

    def _finish_after_decline(self, system: str, temp: float, budget: int, turns: int, calls: int) -> AgentResult:
        """End the request after the user said no.

        The stress test caught the model answering a declined delete with
        PowerShell, then with clicks in File Explorer. So the closing reply is
        written with no tools offered: there is nothing left to try another way
        with, whatever the model decides.
        """
        declined = ", ".join(dict.fromkeys(self._declined))
        text, provider, model = self._closing_reply(
            system + AFTER_DECLINE.format(user=self._user),
            fallback=f"Okay, I didn't run {declined}.",
            temp=temp,
            budget=budget,
        )
        self._emit("text", text=text)
        return AgentResult(text, turns + 1, calls, provider, model)

    def _closing_reply(self, system: str, fallback: str, temp: float, budget: int) -> tuple[str, str, str]:
        """One last reply with no tools offered, stored in history.

        Returns (text, provider, model). A tool call made anyway is ignored: it
        could not be answered, and storing it without a result would break the
        next request. Any provider failure falls back to `fallback`.
        """
        text, provider, model = "", "", ""
        try:
            resp = self.router.chat(
                self._history(system, []),
                tools=None,
                system=system,
                temperature=temp,
                max_output_tokens=budget,
                on_wait=self._waiting,
                stop=self.registry.stop,
            )
            text, provider, model = clean_reply(resp.text), resp.provider, resp.model
        except ProviderError as e:
            log.warning("closing reply failed: %s", e)
        text = text or fallback
        self.memory.append(Message.assistant(text))
        return text, provider, model

    @staticmethod
    def _explain(e: AllProvidersFailed) -> str:
        """Turn a provider pile-up into something a person can act on."""
        kinds = {type(v).__name__ for v in e.failures.values()}
        if kinds == {"RateLimited"}:
            return (
                "Every provider is out of quota right now. Gemini's free tier is only "
                "20 requests per day per model, so it runs out quickly; Groq resets sooner. "
                "Try again shortly, or add another key in Settings."
            )
        if "AuthError" in kinds:
            return "An API key was rejected. Check the keys in Settings."
        return f"No provider could answer: {e}"
