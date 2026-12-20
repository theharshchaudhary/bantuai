"""Finding buttons, links and fields through Windows UI Automation.

Windows apps describe their own controls to screen readers: name, type, position
and whether they can be used. Asking for that list beats reading pixels: it is
exact, it knows a label from a button, and it names icon buttons that have no
text on them at all. OCR stays as the fallback, because games, canvases and some
older apps describe nothing.

All UI Automation work happens on one background thread with a time limit. The
calls cross into the target app, and an app that has hung would otherwise hang
Bantu with it. Elements never leave that thread; callers get plain `Control`s.

Only names and positions are read, never what is typed in a field.
"""

from __future__ import annotations

import logging
import queue
import re
import sys
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger("bantu.uia")

#: Long web pages can take a while to list; past this, OCR is the better answer.
FIND_TIMEOUT_S = 3.0
#: The first use builds the interface definitions, which is slow once.
FIRST_TIMEOUT_S = 12.0
ACT_TIMEOUT_S = 3.0
MAX_CONTROLS = 3000

KINDS = {
    50000: "button", 50002: "checkbox", 50003: "dropdown", 50004: "field", 50005: "link",
    50007: "list item", 50011: "menu item", 50013: "option", 50015: "slider", 50016: "spinner",
    50019: "tab", 50024: "tree item", 50029: "row", 50031: "button", 50035: "column header",
    50006: "image", 50020: "text",
}
#: Things that are only there to be read. A real control with the same name wins.
PASSIVE = {"image", "text"}

_SHORTCUT = re.compile(r"\s*\((?:(?:ctrl|alt|shift|win|cmd)\s*\+[^)]*|f\d{1,2})\)\s*$", re.I)


class Unavailable(Exception):
    """UI Automation did not answer; read the screen instead."""


@dataclass(frozen=True)
class Control:
    name: str
    kind: str
    rect: tuple[int, int, int, int]
    enabled: bool = True
    offscreen: bool = False
    #: The top-level window it belongs to.
    hwnd: int = 0
    #: Looks the live element up on the UI Automation thread.
    key: int = field(default=-1, compare=False)

    @property
    def center(self) -> tuple[int, int]:
        return (self.rect[0] + self.rect[2]) // 2, (self.rect[1] + self.rect[3]) // 2

    @property
    def area(self) -> int:
        return max(0, self.rect[2] - self.rect[0]) * max(0, self.rect[3] - self.rect[1])

    @property
    def active(self) -> bool:
        return self.kind not in PASSIVE


def label(name: str) -> str:
    """A name as a person would say it: no shortcut hint, trailing dots or odd spacing."""
    text = _SHORTCUT.sub("", (name or "").split("\t")[0])
    return " ".join(text.lower().split()).strip(".:,;!?\u2026'\"()[]")


# --- the thread -------------------------------------------------------------


class _Job:
    def __init__(self, fn: Callable[[Any], Any]):
        self.fn = fn
        self.done = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None


class _Session:
    """One thread, one UI Automation object, and the elements found last."""

    def __init__(self) -> None:
        self.jobs: queue.Queue[_Job] = queue.Queue()
        self.ready = False
        self.elements: list[Any] = []
        self.api: Any = None
        self.client: Any = None
        threading.Thread(target=self._run, name="bantu-uia", daemon=True).start()

    def _start(self) -> None:
        if "comtypes" not in sys.modules:
            # comtypes initialises COM as it is imported, in the mode named here.
            sys.coinit_flags = 0  # type: ignore[attr-defined]  # multithreaded, as UIA clients should be
            import comtypes
            del sys.coinit_flags  # type: ignore[attr-defined]
        else:
            import comtypes

            comtypes.CoInitializeEx(0)
        import comtypes.client

        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as api

        self.api = api
        self.client = comtypes.client.CreateObject(api.CUIAutomation, interface=api.IUIAutomation)
        self.ready = True

    def _run(self) -> None:
        while True:
            job = self.jobs.get()
            try:
                if not self.ready:
                    self._start()
                job.result = job.fn(self)
            except BaseException as e:  # noqa: BLE001 - reported to the caller
                job.error = e
            job.done.set()

    def call(self, fn: Callable[[Any], Any], timeout: float) -> Any:
        job = _Job(fn)
        self.jobs.put(job)
        if not job.done.wait(timeout if self.ready else max(timeout, FIRST_TIMEOUT_S)):
            raise TimeoutError("the app did not answer in time")
        if job.error is not None:
            raise job.error
        return job.result


_session: _Session | None = None
_lock = threading.Lock()


def _call(fn: Callable[[Any], Any], timeout: float) -> Any:
    global _session
    with _lock:
        if _session is None:
            _session = _Session()
        session = _session
    try:
        return session.call(fn, timeout)
    except TimeoutError:
        with _lock:
            if _session is session:
                _session = None  # that thread is stuck inside another app; start afresh next time
        raise


# --- looking and acting -----------------------------------------------------


def controls(hwnds: list[int]) -> list[Control]:
    """Every named control, plus unnamed fields, in these top-level windows."""

    def work(s: _Session) -> list[Control]:
        api, client = s.api, s.client
        condition = None
        for type_id in KINDS:
            one = client.CreatePropertyCondition(api.UIA_ControlTypePropertyId, type_id)
            condition = one if condition is None else client.CreateOrCondition(condition, one)
        cache = client.CreateCacheRequest()
        for prop in (api.UIA_NamePropertyId, api.UIA_ControlTypePropertyId, api.UIA_BoundingRectanglePropertyId,
                     api.UIA_IsEnabledPropertyId, api.UIA_IsOffscreenPropertyId):
            cache.AddProperty(prop)

        s.elements = []
        out: list[Control] = []
        for hwnd in hwnds:
            found = client.ElementFromHandle(hwnd).FindAllBuildCache(api.TreeScope_Descendants, condition, cache)
            for i in range(min(found.Length, MAX_CONTROLS - len(out))):
                el = found.GetElement(i)
                try:
                    kind = KINDS.get(el.CachedControlType, "")
                    name = " ".join((el.CachedName or "").split())
                    r = el.CachedBoundingRectangle
                    control = Control(name[:160], kind, (r.left, r.top, r.right, r.bottom),
                                      bool(el.CachedIsEnabled), bool(el.CachedIsOffscreen), hwnd, len(s.elements))
                except Exception:  # one odd element must not hide the rest
                    continue
                if not kind or (not name and kind != "field") or (control.area == 0 and not control.offscreen):
                    continue
                s.elements.append(el)
                out.append(control)
        return out

    try:
        return _call(work, FIND_TIMEOUT_S)
    except Exception as e:
        raise Unavailable(f"{type(e).__name__}: {e}") from e


def _pattern(s: _Session, control: Control, pattern_id: int, interface: Any) -> Any:
    raw = s.elements[control.key].GetCurrentPattern(pattern_id)
    return raw.QueryInterface(interface) if raw else None


def press(control: Control) -> bool:
    """Press a control without the mouse. False when it has no such action."""

    def work(s: _Session) -> bool:
        api = s.api
        for pattern_id, interface, act in (
            (api.UIA_InvokePatternId, api.IUIAutomationInvokePattern, "Invoke"),
            (api.UIA_TogglePatternId, api.IUIAutomationTogglePattern, "Toggle"),
            (api.UIA_SelectionItemPatternId, api.IUIAutomationSelectionItemPattern, "Select"),
        ):
            pattern = _pattern(s, control, pattern_id, interface)
            if pattern is not None:
                getattr(pattern, act)()
                return True
        return False

    try:
        return _call(work, ACT_TIMEOUT_S)
    except TimeoutError:
        return True  # sent; some apps only return once the dialog it opened is closed
    except Exception as e:
        log.info("press %r: %s", control.name, e)
        return False


def scroll_into_view(control: Control) -> bool:
    def work(s: _Session) -> bool:
        pattern = _pattern(s, control, s.api.UIA_ScrollItemPatternId, s.api.IUIAutomationScrollItemPattern)
        if pattern is None:
            return False
        pattern.ScrollIntoView()
        return True

    try:
        return _call(work, ACT_TIMEOUT_S)
    except Exception as e:
        log.info("scroll to %r: %s", control.name, e)
        return False


# --- choosing ---------------------------------------------------------------


def rank(found: list[Control], wanted: str) -> tuple[list[Control], list[Control]]:
    """(exact, partial) matches for a name, best candidates only, top to bottom.

    A real control beats a label with the same name, one on screen beats one
    scrolled away, and a usable one beats a greyed-out one. A link inside a list
    item of the same name is one thing, not two.
    """
    target = label(wanted)
    if not target:
        return [], []
    exact = [c for c in found if label(c.name) == target]
    whole_word = re.compile(rf"(?<!\w){re.escape(target)}(?!\w)")
    partial = [c for c in found if c.active and c not in exact and whole_word.search(label(c.name))]

    def best(pool: list[Control]) -> list[Control]:
        for better in (lambda c: c.active, lambda c: not c.offscreen, lambda c: c.enabled):
            pool = [c for c in pool if better(c)] or pool
        kept: list[Control] = []
        for c in sorted(pool, key=lambda c: c.area):
            x1, y1, x2, y2 = c.rect
            if not any(x1 <= k.center[0] < x2 and y1 <= k.center[1] < y2 for k in kept):
                kept.append(c)
        return sorted(kept, key=lambda c: (c.rect[1] // 12, c.rect[0]))

    return best(exact), best(partial)
