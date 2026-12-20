"""Instant commands: everyday requests answered without calling an AI model.

"Scroll down" or "volume 40" needs no reasoning, so it should not cost a request
from a free daily limit or wait for a reply. This is deliberately *not* intent
routing: a request counts only when the WHOLE sentence is one of the phrases
below. Anything longer, vaguer or combined ("open notepad and type hi") returns
None and goes to the model as before. A missed match costs one request; a wrong
match does the wrong thing, so when in doubt this module stays out of it.

Only automatic-tier tools run from here, through the registry, so permission
tiers hold. If an instant command fails, the model gets the request instead.

Portable: keys and scrolling come in as callables from the platform layer.
"""

from __future__ import annotations

import ast
import datetime
import operator
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import quote_plus

from .providers.base import ToolCall
from .tools.registry import Tier, ToolError, ToolRegistry

#: "again" repeats the last scroll, zoom or volume step this soon after it.
REPEAT_WITHIN_S = 20.0

VOLUME_STEP = 10


@dataclass(frozen=True)
class Command:
    """What to do. `action` is a tool name, or one of the built-in kinds in Instant._perform."""

    action: str
    args: dict[str, Any] = field(default_factory=dict)
    repeatable: bool = False


@dataclass
class Outcome:
    command: Command
    text: str


# --- phrases ----------------------------------------------------------------

_KEYS = {
    "next tab": ("next tab", "go to the next tab", "go to next tab", "switch to the next tab"),
    "previous tab": ("previous tab", "go to the previous tab", "go to previous tab"),
    "new tab": ("new tab", "open a new tab", "open new tab"),
    "back": ("go back", "go back a page", "previous page"),
    "forward": ("go forward", "go forward a page"),
    "refresh": ("refresh", "reload", "refresh the page", "reload the page", "refresh this page"),
    "zoom in": ("zoom in",),
    "zoom out": ("zoom out",),
    "reset zoom": ("reset zoom", "reset the zoom", "normal zoom"),
    "page down": ("page down",),
    "page up": ("page up",),
    "top": ("scroll to the top", "scroll to top", "go to the top", "go to top"),
    "bottom": ("scroll to the bottom", "scroll to bottom", "go to the bottom", "go to bottom"),
}
_MEDIA = {
    "next": ("next song", "next track", "skip song", "skip this song", "play the next song"),
    "previous": ("previous song", "previous track", "last song", "play the previous song"),
    "playpause": (
        "pause music", "pause the music", "pause song", "pause the song", "pause video", "pause the video",
        "resume music", "resume the music", "resume the song", "resume video", "resume the video",
    ),
}
#: Names as AppOpener lists them. Only common apps: it opens the closest name it
#: knows, so an unusual one could open the wrong program.
_APPS = {
    "notepad": "notepad", "calculator": "calculator", "the calculator": "calculator", "paint": "paint",
    "file explorer": "file explorer", "explorer": "file explorer", "settings": "settings",
    "windows settings": "settings", "chrome": "google chrome", "google chrome": "google chrome",
    "edge": "microsoft edge", "microsoft edge": "microsoft edge",
    "vs code": "visual studio code", "vscode": "visual studio code", "visual studio code": "visual studio code",
}
_SITES = {
    "youtube": "https://www.youtube.com", "google": "https://www.google.com",
    "gmail": "https://mail.google.com", "github": "https://github.com",
    "facebook": "https://www.facebook.com", "instagram": "https://www.instagram.com",
    "chatgpt": "https://chatgpt.com", "google maps": "https://maps.google.com",
    "google drive": "https://drive.google.com", "linkedin": "https://www.linkedin.com",
}
_SEARCH = {
    "youtube": "https://www.youtube.com/results?search_query=",
    "google": "https://www.google.com/search?q=",
}

_SIMPLE: dict[str, Command] = {}
for _key, _phrases in _KEYS.items():
    for _p in _phrases:
        _SIMPLE[_p] = Command("key", {"name": _key}, repeatable=_key not in ("top", "bottom", "refresh"))
for _act, _phrases in _MEDIA.items():
    for _p in _phrases:
        _SIMPLE[_p] = Command("media_control", {"action": _act})
for _said, _app in _APPS.items():
    for _verb in ("open", "launch", "start"):
        _SIMPLE[f"{_verb} {_said}"] = Command("open_app", {"name": _app})
for _said, _url in _SITES.items():
    for _verb in ("open", "go to"):
        _SIMPLE[f"{_verb} {_said}"] = Command("open_url", {"url": _url})


def _phrases(command: Command, *said: str) -> None:
    for p in said:
        _SIMPLE[p] = command


_phrases(Command("mute", {"on": True}), "mute", "mute the sound", "mute the volume", "mute the computer")
_phrases(Command("mute", {"on": False}), "unmute", "unmute the sound", "unmute the volume")
_phrases(Command("volume", {"step": VOLUME_STEP}, True),
         "volume up", "turn up the volume", "turn the volume up", "increase the volume", "louder")
_phrases(Command("volume", {"step": -VOLUME_STEP}, True),
         "volume down", "turn down the volume", "turn the volume down", "decrease the volume", "quieter")
_phrases(Command("get_volume"), "what is the volume", "volume level")
_phrases(Command("time"), "time", "what time is it", "what is the time", "what is the time now", "tell me the time")
_phrases(Command("date"), "what is the date", "what is the date today", "what is today's date", "what day is it",
         "what day is it today", "what day is today", "what is today")
_phrases(Command("battery"), "battery", "battery level", "how much battery do i have",
         "how much battery is left", "what is my battery", "what is my battery level", "what is the battery level")
_phrases(Command("system_info"), "system info", "system status")
_phrases(Command("list_reminders"), "my reminders", "show reminders", "show my reminders", "list reminders",
         "list my reminders", "what are my reminders", "what reminders do i have")
_phrases(Command("take_screenshot"), "take a screenshot", "screenshot", "take screenshot")
_phrases(Command("get_weather"), "weather", "what is the weather", "what is the weather today", "how is the weather",
         "how is the weather today", "what is the weather like", "what is the weather like today")

_AMOUNT = {
    "": 5, "a bit": 2, "a little": 2, "a little bit": 2, "slightly": 2, "more": 5, "a little more": 2,
    "a bit more": 2, "a lot": 15,
}
_SCROLL = re.compile(r"(?:scroll|scroll the page) (up|down)(?: (?:by )?(.+))?")
_VOLUME = re.compile(r"(?:set )?(?:the )?volume (?:to |at )?(\d{1,3}) ?(?:%|percent)?")
_WEATHER = re.compile(r"(?:what is the |how is the )?weather (?:like )?in ([a-z][a-z' -]{1,30})")
_NOT_A_CITY = re.compile(
    r"\b(today|tonight|tomorrow|yesterday|now|next|this|week|weekend|month|morning|evening|afternoon|night|and|or|my|the)\b"
)
_DURATION = r"(\d{1,4}) ?(minutes?|mins?|hours?|hrs?)"
_REMIND_A = re.compile(rf"remind me in {_DURATION} (?:to|about) (.+)", re.I | re.S)
_REMIND_B = re.compile(rf"remind me (?:to|about) (.+) in {_DURATION}", re.I | re.S)
#: A second instruction hiding in the reminder text is the model's job to untangle.
_COMPOUND = re.compile(r"\b(and|then|also|every|daily|weekly|tomorrow|tonight|today|at \d)\b|[.;\n]", re.I)
_SEARCH_A = re.compile(r"search (youtube|google) for (.+)", re.I | re.S)
_SEARCH_B = re.compile(r"search for (.+) on (youtube|google)", re.I | re.S)
_PLAY_A = re.compile(r"play (.+) (?:on|in|from) youtube", re.I | re.S)
_PLAY_B = re.compile(r"(?:open|go to) youtube and play (.+)", re.I | re.S)
#: "play it" and "play a song" name nothing to look for.
_VAGUE = re.compile(
    r"(?:it|this|that|these|those|them|something|anything|music|videos?|songs?|(?:a|an|the|some|any|my|this|that)"
    r" (?:\w+ )?(?:songs?|videos?|music|playlists?|one))", re.I)
_AGAIN = {"again", "do that again", "once more", "more", "a little more", "a bit more", "keep going"}


def _clean(text: str, assistant: str = "Bantu") -> str:
    """One line with politeness and the assistant's name removed, original case kept."""
    t = " ".join((text or "").replace("\u2019", "'").split())
    name = re.escape((assistant or "Bantu").strip() or "Bantu")
    t = re.sub(rf"^(?:(?:hey|ok|okay|hi)[ ,]+)?{name}[ ,:]+", "", t, flags=re.I)
    t = re.sub(r"^(?:please|can you|could you|can you please|could you please)[ ,]+", "", t, flags=re.I)
    t = re.sub(rf"(?:[ ,]+(?:please|{name}|now please))+[.!?]*$", "", t, flags=re.I)
    return t.strip().rstrip(".!?").strip()


# --- arithmetic -------------------------------------------------------------

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_SUM = re.compile(r"(what is |calculate |how much is )?([\d\s.,+\-*/x\u00d7\u00f7()]+?)(?: ?=)?", re.I)
_PERCENT = re.compile(r"(?:what is |calculate |how much is )?([\d.]+) ?(?:%|percent) of ([\d,.]+)", re.I)
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{2,3}(?:\D|$))")


def _evaluate(expression: str) -> float | int | None:
    """+ - * / and brackets on plain numbers only. No powers, so no runaway results."""

    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            return -walk(node.operand) if isinstance(node.op, ast.USub) else walk(node.operand)
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](walk(node.left), walk(node.right))
        raise ValueError("not plain arithmetic")

    try:
        return walk(ast.parse(expression, mode="eval"))
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError, RecursionError, MemoryError):
        return None


def _number(value: float | int) -> str:
    if isinstance(value, int):
        return f"{value:,}"
    rounded = round(value, 6)
    return f"{int(rounded):,}" if rounded == int(rounded) else f"{rounded:,.6f}".rstrip("0")


def _arithmetic(text: str) -> str | None:
    m = _PERCENT.fullmatch(text)
    if m:
        try:
            part, whole = float(m.group(1)), float(m.group(2).replace(",", ""))
        except ValueError:
            return None
        return f"{m.group(1)}% of {_number(whole)} is {_number(part * whole / 100)}."
    m = _SUM.fullmatch(text)
    if not m or len(text) > 80:
        return None
    asked, raw = m.group(1), m.group(2).strip()
    # "9/11", "12/25/2026" and "98-41234" are dates and phone numbers unless spaced out as sums.
    if re.fullmatch(r"[\d/\-]+", raw) and not (asked or "").lower().startswith("calculate"):
        return None
    if not re.search(r"\d\s*\)*\s*[+\-*/x\u00d7\u00f7]\s*\(*\s*-?[\d.]", raw, re.I):
        return None
    expression = re.sub(r"[x\u00d7]", "*", _THOUSANDS.sub("", raw), flags=re.I).replace("\u00f7", "/")
    if "," in expression or "**" in expression or "//" in expression:
        return None
    value = _evaluate(expression)
    return None if value is None else f"{raw} = {_number(value)}"


# --- matching ---------------------------------------------------------------


def match(text: str, assistant: str = "Bantu") -> Command | None:
    """The command this sentence is, or None when a model should read it."""
    said = _clean(text, assistant)
    if not said or len(said) > 160:
        return None
    low = re.sub(r"\bwhat's\b", "what is", said.lower())
    low = re.sub(r"\bhow's\b", "how is", low)

    hit = _SIMPLE.get(low)
    if hit:
        return hit

    m = _SCROLL.fullmatch(low)
    if m:
        amount = (m.group(2) or "").strip()
        if amount in _AMOUNT:
            return Command("scroll", {"direction": m.group(1), "notches": _AMOUNT[amount]}, True)
        if amount.isdigit() and 1 <= int(amount) <= 50:
            return Command("scroll", {"direction": m.group(1), "notches": int(amount)}, True)
        return None

    m = _VOLUME.fullmatch(low)
    if m:
        return Command("set_volume", {"level": int(m.group(1))}) if int(m.group(1)) <= 100 else None

    m = _WEATHER.fullmatch(low)
    if m and not _NOT_A_CITY.search(m.group(1)):
        return Command("get_weather", {"city": m.group(1).strip().title()})

    for pattern, number, unit, what in ((_REMIND_A, 1, 2, 3), (_REMIND_B, 2, 3, 1)):
        m = pattern.fullmatch(said)
        if m:
            message = m.group(what).strip()
            if _COMPOUND.search(message) or int(m.group(number)) < 1:
                return None
            word = "hours" if m.group(unit).lower().startswith("h") else "minutes"
            return Command("set_reminder", {"when": f"in {int(m.group(number))} {word}", "message": message})

    m = _SEARCH_A.fullmatch(said)
    site, query = (m.group(1), m.group(2)) if m else (None, None)
    if m is None:
        m = _SEARCH_B.fullmatch(said)
        if m:
            site, query = m.group(2), m.group(1)
    if site and query and not re.search(r"\b(and|then)\b", query, re.I):
        return Command("open_url", {"url": _SEARCH[site.lower()] + quote_plus(query.strip())})

    m = _PLAY_B.fullmatch(said) or _PLAY_A.fullmatch(said)
    if m:
        query = m.group(1).strip()
        if not _VAGUE.fullmatch(query) and not re.search(r"\b(and then|then|youtube)\b|[;\n]", query, re.I):
            return Command("play_youtube", {"query": query})

    answer = _arithmetic(re.sub(r"^what's\b", "what is", said, flags=re.I))
    return Command("answer", {"text": answer}) if answer else None


# --- running ----------------------------------------------------------------


class Instant:
    """Runs matched commands. The agent asks it first and falls back to a model."""

    def __init__(
        self,
        registry: ToolRegistry,
        press: Callable[[str], str] | None = None,
        scroll: Callable[[str, int], str] | None = None,
        assistant: Callable[[], str] = lambda: "Bantu",
    ):
        self.registry = registry
        self.press = press
        self.scroll = scroll
        self.assistant = assistant
        self._last: tuple[Command, float] | None = None

    def match(self, text: str) -> Command | None:
        low = _clean(text, self.assistant()).lower()
        if low in _AGAIN:
            if self._last and time.monotonic() - self._last[1] <= REPEAT_WITHIN_S:
                return self._last[0]
            return None
        return match(text, self.assistant())

    def run(self, command: Command) -> Outcome | None:
        """Do it. None means it did not work and nothing changed, so a model should try."""
        try:
            text = self._perform(command)
        except ToolError:
            return None
        if text is None:
            return None
        self._last = (command, time.monotonic()) if command.repeatable else None
        return Outcome(command, text)

    def _tool(self, name: str, args: dict[str, Any] | None = None) -> str | None:
        tool = self.registry.tools.get(name)
        if tool is None or tool.tier is not Tier.AUTO:
            return None
        loaded = dict(self.registry._loaded)
        result = self.registry.execute(ToolCall("instant", name, dict(args or {})))
        # Running a tool marks its group as in use, which would send that group's
        # schemas with the next model request for no reason.
        self.registry._loaded = loaded
        return None if result.startswith(("Error", "Not run")) else result

    def _perform(self, c: Command) -> str | None:
        now = datetime.datetime.now()
        if c.action == "answer":
            return c.args["text"]
        if c.action == "time":
            return f"It's {now:%I:%M %p}.".replace(" 0", " ")
        if c.action == "date":
            return f"It's {now:%A}, {now.day} {now:%B %Y}."
        if c.action == "key":
            return self.press(c.args["name"]) if self.press else None
        if c.action == "scroll":
            return self.scroll(c.args["direction"], c.args["notches"]) if self.scroll else None
        if c.action == "volume":
            found = re.search(r"(\d+)%", self._tool("get_volume") or "")
            if not found:
                return None
            return self._tool("set_volume", {"level": max(0, min(100, int(found.group(1)) + c.args["step"]))})
        if c.action == "battery":
            found = re.search(r"Battery\s+(\d+% \([^)]*\))", self._tool("system_info") or "")
            return f"Battery is at {found.group(1)}." if found else None
        return self._tool(c.action, c.args)
