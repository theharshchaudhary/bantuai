"""Instant commands, stop, and finding controls. No API key, no mouse, no visible window.

    .venv/Scripts/python.exe tests/test_quick.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from core.agent import Agent
from core.instant import Command, Instant, match
from core.memory import Memory
from core.providers.base import LLMProvider, LLMResponse, Message, ProviderError, RateLimited, ToolCall
from core.providers.router import ProviderRouter
from core.tools.registry import Tier, ToolError, ToolRegistry

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ok   " if cond else "  FAIL ") + name + (f"  -> {detail}" if detail and not cond else ""))


def kind(text):
    c = match(text)
    return None if c is None else (c.action, *c.args.values())


# --- what counts as an instant command --------------------------------------

print("\n[exact commands need no model]")
for said, want in {
    "scroll down": ("scroll", "down", 5),
    "Scroll down a bit.": ("scroll", "down", 2),
    "Bantu, please scroll up 10": ("scroll", "up", 10),
    "next tab": ("key", "next tab"),
    "go back please": ("key", "back"),
    "Volume 40%": ("set_volume", 40),
    "set the volume to 65 percent": ("set_volume", 65),
    "volume up": ("volume", 10),
    "mute": ("mute", True),
    "next song": ("media_control", "next"),
    "open Notepad": ("open_app", "notepad"),
    "Open Chrome": ("open_app", "google chrome"),
    "open youtube": ("open_url", "https://www.youtube.com"),
    "What's the weather in Pokhara?": ("get_weather", "Pokhara"),
    "what time is it?": ("time",),
    "What\u2019s the date today?": ("date",),
    "how much battery do I have": ("battery",),
    "remind me in 30 minutes to drink water": ("set_reminder", "in 30 minutes", "drink water"),
    "Remind me to call Ram in 2 hours": ("set_reminder", "in 2 hours", "call Ram"),
    "search youtube for laravel tutorial": (
        "open_url", "https://www.youtube.com/results?search_query=laravel+tutorial"),
    "open youtube and play lagi lagi hindi song": ("play_youtube", "lagi lagi hindi song"),
    "play Resham Firiri on YouTube": ("play_youtube", "Resham Firiri"),
    "play salt and pepper on youtube": ("play_youtube", "salt and pepper"),
}.items():
    got = kind(said)
    check(said, got == want, got)

print("\n[anything less exact goes to the model]")
for said in (
    "open notepad and type hello", "scroll down until you see the price", "open my resume", "open the report",
    "what time is it in New York", "remind me in 10 minutes to call mom and then email Ram",
    "remind me tomorrow to pay rent", "weather in Pokhara tomorrow", "what's the weather in my city",
    "volume 400", "mute the meeting in zoom", "delete it", "stop", "yes", "", "   ", "play some music",
    "next", "back", "again", "close the tab", "shut down", "search google for shoes and buy them",
    "remind me in 0 minutes to blink", "play it on youtube", "play a song on youtube",
    "open youtube and play some nice music", "open youtube and play lagi lagi and then lower the volume", "what is love", "open example",
):
    check(repr(said), kind(said) is None, kind(said))

print("\n[arithmetic]")
for said, want in {
    "what is 25 * 4": "25 * 4 = 100",
    "what's 15% of 2,000?": "15% of 2,000 is 300.",
    "1,50,000 + 25,000": "1,50,000 + 25,000 = 175,000",
    "calculate 10 / 4": "10 / 4 = 2.5",
    "(2 + 3) x 4 =": "(2 + 3) x 4 = 20",
    "0.1 + 0.2": "0.1 + 0.2 = 0.3",
    "what is 10 - 12": "10 - 12 = -2",
}.items():
    got = kind(said)
    check(said, got == ("answer", want), got)
for said in ("9/11", "12/25/2026", "98-41234567", "what is 9/11", "5 / 0", "2 ** 999999", "42", "what is 7", "1.2.3 + 4"):
    check(f"{said!r} is not treated as a sum", kind(said) is None, kind(said))


# --- the agent ---------------------------------------------------------------


class Scripted(LLMProvider):
    name = "scripted"

    def __init__(self, script):
        self.script, self.calls = list(script), 0

    def available_models(self):
        return ["s"]

    def resolve_model(self, preferences):
        return "s"

    def supports_vision(self):
        return True

    def chat(self, messages, tools=None, system=None, **kw):
        self.calls += 1
        item = self.script.pop(0) if self.script else LLMResponse(text="from the model")
        if callable(item):
            item = item()
        if isinstance(item, Exception):
            raise item
        item.provider = self.name
        return item


class S:
    username, assistant_name = "Harsh", "Bantu"
    max_tool_turns, max_output_tokens, temperature = 5, 512, 0.7
    voice_enabled = True
    hotkey = "ctrl+alt+space"

    def save(self):
        pass


def make(script, press=None, scroll=None):
    reg, ran = ToolRegistry(), []

    @reg.register(tier=Tier.AUTO, category="system")
    def get_volume() -> str:
        """Volume."""
        return "Volume is 95%, not muted."

    @reg.register(tier=Tier.AUTO, category="system")
    def set_volume(level: int) -> str:
        """Set it.

        Args:
            level: Percent.
        """
        ran.append(level)
        return f"Volume set to {level}%."

    @reg.register(tier=Tier.CONFIRM, category="system")
    def take_screenshot() -> str:
        """Confirm tier here, to prove the instant path cannot skip a question."""
        ran.append("shot")
        return "Saved."

    @reg.register(tier=Tier.CONFIRM, category="system")
    def destroy(path: str) -> str:
        """Delete.

        Args:
            path: Target.
        """
        ran.append(f"destroy:{path}")
        return "gone"

    @reg.register(tier=Tier.AUTO, category="system")
    def slow() -> str:
        """Runs until stopped."""
        ran.append("slow")
        if reg.stop.wait(5):
            raise ToolError("stopped the slow thing partway through.")
        return "finished"

    provider = Scripted(script)
    agent = Agent(ProviderRouter([provider]), reg, Memory(Path(tempfile.mkdtemp()) / "h.db"), S(),
                  confirm=lambda t, a: True, instant=Instant(reg, press, scroll))
    return agent, provider, ran


print("\n[instant commands in the agent]")
agent, model, ran = make([])
r = agent.run("volume 40")
check("it ran", ran == [40] and r.text == "Volume set to 40%.", (ran, r.text))
check("...with no model request", model.calls == 0)
check("...and the chat remembers it",
      [m.role for m in agent.memory.history(max_tokens=1000)][-2:] == ["user", "assistant"])
agent.run("volume up")
check("volume up stops at 100", ran[-1] == 100, ran)
agent.registry.enable_lazy_loading(base={"core"})
agent.run("volume 30")
check("an instant command does not add its tool group to the next model request",
      "system" not in agent.registry.active_categories(), agent.registry.active_categories())
check("other sentences still reach the model", agent.run("how are you").text == "from the model" and model.calls == 1)
agent.run("take a screenshot")
check("a tool that needs approval never runs the instant way", "shot" not in ran and model.calls == 2, (ran, model.calls))

pressed = []


def no_browser(name):
    pressed.append(name)
    raise ToolError("only in a browser")


agent, model, ran = make([], press=no_browser)
r = agent.run("zoom in")
check("a command that cannot be done directly is handed to the model",
      pressed == ["zoom in"] and model.calls == 1 and r.text == "from the model", (pressed, model.calls, r.text))

moves = []
agent, model, ran = make([], scroll=lambda d, n: moves.append((d, n)) or f"Scrolled {d}.")
agent.run("again")
check("'again' with nothing to repeat goes to the model", model.calls == 1 and not moves)
agent.run("scroll down a bit")
agent.run("again")
check("'again' repeats the last scroll", moves == [("down", 2), ("down", 2)] and model.calls == 1, moves)
agent.instant._last = (agent.instant._last[0], time.monotonic() - 60)
agent.run("again")
check("...but not a minute later", len(moves) == 2 and model.calls == 2, moves)


# --- stop --------------------------------------------------------------------

print("\n[stop]")


def later(seconds, fn):
    t = threading.Timer(seconds, fn)
    t.daemon = True
    t.start()


agent, model, ran = make([LLMResponse(text="", tool_calls=[
    ToolCall("1", "set_volume", {"level": 10}), ToolCall("2", "slow", {}), ToolCall("3", "destroy", {"path": "x"})])])
later(0.3, agent.stop)
t0 = time.time()
r = agent.run("do three things")
check("a running tool ends early", time.time() - t0 < 2, f"{time.time() - t0:.1f}s")
check("...the steps after it never run", ran == [10, "slow"], ran)
check("...the model is not asked again", model.calls == 1, model.calls)
check("...and the reply says what had already happened",
      r.text == "Stopped. Already done: set_volume. Stopped the slow thing partway through.", r.text)
hist = agent.memory.history(max_tokens=4000)
calls = [c.id for m in hist for c in (m.tool_calls or [])]
answered = [m.tool_call_id for m in hist if m.role == "tool"]
check("every tool call still has a result, so the next request is well formed", sorted(calls) == sorted(answered),
      (calls, answered))
check("the next request works normally", agent.run("hello").text == "from the model")

agent, model, ran = make([])
model.script = [lambda: (agent.stop(), LLMResponse(text="", tool_calls=[ToolCall("1", "destroy", {"path": "y"})]))[1]]
r = agent.run("delete y")
check("a plan that arrives after the stop is dropped", ran == [] and r.text == "Stopped.", (ran, r.text))

agent, model, ran = make([LLMResponse(text="", tool_calls=[ToolCall("1", "destroy", {"path": "z"})])])
agent.confirm = lambda t, a: (agent.stop(), True)[1]
r = agent.run("delete z")
check("a yes that lands after the stop does not count", ran == [] and r.text == "Stopped.", (ran, r.text))

agent, model, ran = make([RateLimited("slow down", retry_after=8), LLMResponse(text="late")])
later(0.3, agent.stop)
t0 = time.time()
r = agent.run("anything")
check("a wait for the free limit ends at once", time.time() - t0 < 2 and r.text == "Stopped.",
      (round(time.time() - t0, 1), r.text))

from platform_desktop import shell

reg = ToolRegistry()
shell.register(reg)
marker = Path(tempfile.mkdtemp()) / "child.txt"
command = (f"$p = Start-Process powershell -WindowStyle Hidden -PassThru -ArgumentList '-NoProfile','-Command',"
           f"'Start-Sleep 40'; Set-Content '{marker}' $p.Id; Start-Sleep 40")
out = {}
t = threading.Thread(target=lambda: out.update(r=reg.execute(
    ToolCall("1", "run_powershell", {"command": command}), confirm=lambda t, a: True)))
t.start()
deadline = time.time() + 20
while time.time() < deadline and not (marker.exists() and marker.read_text().strip()):
    time.sleep(0.1)
reg.stop.set()
t.join(6)
import psutil

child = int(marker.read_text().strip()) if marker.exists() else 0
check("stop ends a PowerShell command", "partway" in out.get("r", ""), out)
time.sleep(0.2)
check("...and what it started", child and not psutil.pid_exists(child), child)
check("no tool starts while stopped",
      reg.execute(ToolCall("2", "run_powershell", {"command": "Get-Date"}), confirm=lambda t, a: True)
      .startswith("Not run"))
reg.stop.clear()
out = reg.execute(ToolCall("3", "run_powershell", {"command": "'hi'; [Console]::Error.WriteLine('oops'); exit 3"}),
                  confirm=lambda t, a: True)
check("ordinary commands still report output, errors and exit code",
      "hi" in out and "oops" in out and "exit code 3" in out, out)
out = reg.execute(ToolCall("4", "run_powershell", {"command": "Start-Sleep 20", "timeout_seconds": 1}),
                  confirm=lambda t, a: True)
check("a command that runs too long is still ended", "still running after 1s" in out, out)

import keyboard

from platform_desktop import gui

gui._tracker.start = lambda: None
greg = ToolRegistry()
gui.register(greg)
written = []
real_write, real_send = keyboard.write, keyboard.send
keyboard.write = lambda text, **k: (written.append(text), len(written) == 3 and greg.stop.set())
keyboard.send = lambda combo: written.append(combo)
try:
    try:
        gui._type("x" * 100)
        said = ""
    except ToolError as e:
        said = str(e)
    check("typing halts partway and says how far it got", said == "stopped after typing 36 of 100 characters.", said)
    written.clear()
    try:
        gui._send("enter")
        blocked = False
    except ToolError:
        blocked = True
    check("no key is pressed after a stop", blocked and written == [], written)
    greg.stop.clear()
    check("Bantu has not pressed Esc", not gui.own_escape())
    gui._send("esc")
    check("an Esc that Bantu presses is recognised as its own", gui.own_escape())
finally:
    keyboard.write, keyboard.send = real_write, real_send


# --- stop in the interface ----------------------------------------------------

print("\n[stop in the interface]")
from PyQt5.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)
from ui.app import BantuApp, DoublePress
from ui.widgets import ConfirmBar, State

d = DoublePress()
check("one press is not a stop", not d.event(True, 10.0))
check("holding the key down is not a second press", not d.event(True, 10.1) and not d.event(True, 10.2))
d.event(False, 10.3)
check("a second quick press is", d.event(True, 10.5))
d.event(False, 10.6)
check("a third press starts counting again", not d.event(True, 10.7))
d = DoublePress()
d.event(True, 10.0), d.event(False, 10.1)
check("two slow presses are not a stop", not d.event(True, 11.5))


def pump_until(pred, timeout=6.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return pred()


class Voice:
    def __init__(self):
        self.said, self.stops = [], 0

    def speak(self, text):
        self.said.append(text)

    def stop(self):
        self.stops += 1

    def is_speaking(self):
        return False

    def shutdown(self):
        pass


class Ear:
    device = None

    def listen(self, on_start=None, stop_event=None):
        stop_event.wait(5)
        return "delete everything"


class Esc:
    def __init__(self, event_type):
        self.event_type = event_type


def escape_twice(hud):
    """From another thread, as the keyboard library calls it."""
    def go():
        for e in ("down", "up", "down", "up"):
            hud._on_escape(Esc(e))
    threading.Thread(target=go).start()


gui._own_escape_until = 0.0
huds = []
for name, trigger in (("Esc twice", escape_twice), ("the stop button", lambda h: h.panel.stop.click())):
    agent, model, ran = make([LLMResponse(text="", tool_calls=[ToolCall("1", "slow", {}), ToolCall("2", "destroy", {"path": "a"})])])
    voice = Voice()
    hud = BantuApp(agent, S(), listener=Ear(), speaker=voice, install_hotkey=False, show_tray=False)
    huds.append(hud)
    hud.toggle_panel()
    check(f"{name}: the microphone button shows when idle", hud.panel.mic.isVisible() and not hud.panel.stop.isVisible())
    hud.ask("go")
    pump_until(lambda: "slow" in ran)
    check(f"{name}: a stop button replaces it while working", hud.panel.stop.isVisible() and not hud.panel.mic.isVisible())
    t0 = time.time()
    trigger(hud)
    check(f"{name}: the task ends quickly", pump_until(lambda: not hud.busy, 3), f"{time.time() - t0:.1f}s")
    check(f"{name}: nothing after it ran", ran == ["slow"], ran)
    check(f"{name}: Bantu does not talk about it", voice.said == [], voice.said)
    check(f"{name}: the screen is back to normal",
          pump_until(lambda: hud.orb.state is State.IDLE, 2) and hud.panel.entry.isEnabled() and hud.panel.mic.isVisible())
    hud.ask("hello")
    check(f"{name}: the next request works", pump_until(lambda: not hud.busy) and voice.said == ["from the model"], voice.said)

    model.script = [LLMResponse(text="", tool_calls=[ToolCall("3", "destroy", {"path": "b"})])]
    hud.ask("delete b")
    pump_until(lambda: any(isinstance(w, ConfirmBar) and w.isVisible() for w in hud.panel.items()))
    trigger(hud)
    check(f"{name}: a pending question is withdrawn as a no",
          pump_until(lambda: not hud.busy) and "destroy:b" not in ran
          and not any(isinstance(w, ConfirmBar) and w.isVisible() for w in hud.panel.items()), ran)

    before = model.calls
    hud.listen()
    pump_until(lambda: hud.orb.state is State.LISTENING)
    trigger(hud)
    check(f"{name}: listening ends and what was heard is not acted on",
          pump_until(lambda: not hud.busy) and model.calls == before, model.calls)

hud = huds[-1]
stops = hud.speaker.stops
escape_twice(hud)
pump_until(lambda: hud.speaker.stops > stops, 2)
check("Esc twice while idle only silences speech", hud.speaker.stops > stops and not agent.registry.stop.is_set())
for hud in huds:
    hud.shutdown()


# --- choosing a control -------------------------------------------------------

print("\n[choosing a control]")
from platform_desktop import uia
from platform_desktop.uia import Control

C = Control


def names(pool):
    return [(c.kind, c.name) for c in pool]


ex, part = uia.rank([C("Save As", "text", (0, 0, 90, 20)), C("Save", "button", (200, 200, 260, 230))], "save")
check("the Save button is exact, the Save As title is not", names(ex) == [("button", "Save")] and part == [], (ex, part))
ex, _ = uia.rank([C("Explorer (Ctrl+Shift+E)", "tab", (0, 0, 40, 40))], "Explorer")
check("a shortcut hint in the name is ignored", len(ex) == 1)
ex, _ = uia.rank([C("Username", "text", (0, 0, 80, 20)), C("Username", "field", (100, 0, 300, 20))], "username")
check("a field beats the label beside it", names(ex) == [("field", "Username")], names(ex))
ex, _ = uia.rank([C("Docs", "list item", (0, 0, 200, 30)), C("Docs", "link", (10, 5, 60, 25))], "Docs")
check("a link inside a list item of the same name counts once", names(ex) == [("link", "Docs")], names(ex))
ex, _ = uia.rank([C("OK", "button", (0, 0, 50, 20), enabled=False), C("OK", "button", (0, 100, 50, 120))], "OK")
check("a usable button beats a greyed-out one", len(ex) == 1 and ex[0].enabled)
ex, _ = uia.rank([C("Delete", "button", (0, 0, 50, 20)), C("Delete", "button", (0, 100, 50, 120))], "Delete")
check("two real matches stay ambiguous", len(ex) == 2)
_, part = uia.rank([C("Download for Windows", "link", (0, 0, 50, 20)), C("Downloads", "tab", (0, 50, 50, 70))], "download")
check("a partial match needs whole words", names(part) == [("link", "Download for Windows")], names(part))
check("an empty name matches nothing", uia.rank([C("", "field", (0, 0, 9, 9))], " ") == ([], []))

W = gui.Window(1, "App", 4242, "app.exe", (0, 0, 800, 600))
clicks, known, state = [], [], {"reach": True}
gui.resolve_window = lambda title="": W
gui.activate = lambda w: True
gui.window_controls = lambda w: list(known)
gui._reachable = lambda c: state["reach"]
gui._click = lambda x, y, b, d: clicks.append((x, y, b, d))
from platform_desktop.ocr import Word

gui.screen_passes = lambda w, scales=gui.OCR_SCALES: [[Word("Canvas", 10, 10, 40, 16, 0)]]
presses = []
uia.press = lambda c: presses.append(c.name) or True


def run(tool, **kw):
    return greg.execute(ToolCall("t", tool, kw), confirm=lambda t, a: True)


known[:] = [C("Settings", "button", (700, 10, 730, 40), hwnd=1)]
out = run("click_text", text="settings")
check("an icon button with no visible text is clicked by name", clicks == [(715, 25, "left", False)], (out, clicks))
state["reach"] = False
out = run("click_text", text="Settings")
check("a covered button is pressed without the mouse", presses == ["Settings"] and len(clicks) == 1, (out, clicks))
out = run("click_text", text="Settings", button="right")
check("...but a right-click that cannot land is refused", out.startswith("Error") and "covered" in out, out)
state["reach"] = True
known[:] = [C("Save", "button", (0, 0, 40, 20), enabled=False, hwnd=1)]
check("a greyed-out button is reported, not clicked",
      "greyed out" in run("click_text", text="Save") and len(clicks) == 1, clicks)
known[:] = [C("Go", "button", (0, 0, 40, 20)), C("Go", "button", (0, 99, 40, 120))]
out = run("click_text", text="Go")
check("two buttons are listed, not guessed", "2 places" in out and out.count("occurrence=") == 2 and len(clicks) == 1, out)
run("click_text", text="Go", occurrence=2)
check("occurrence picks the second", clicks[-1][:2] == (20, 109), clicks)
out = run("click_text", text="Canvas")
check("text only OCR can see is still clicked", clicks[-1][:2] == (30, 18), (out, clicks))
out = run("click_text", text="Missing")
check("a miss names the controls that do exist", "not visible" in out and "Controls: Go" in out, out)
known[:] = [C("Back", "button", (0, 0, 9, 9)), C("", "field", (20, 0, 90, 9)), C("Hello", "text", (0, 50, 9, 60))]
out = run("list_controls")
check("list_controls shows controls, not plain text", "button 'Back'" in out and "field with no name" in out and "Hello" not in out, out)
known[:] = []
check("an app that lists nothing points to the other tools", "read_screen" in run("list_controls"))

gui._tracker.last = None
sent = []
gui._send = sent.append
check("next tab works in any app", gui.quick_key("next tab") == "Next tab." and sent == ["ctrl+tab"], sent)
try:
    gui.quick_key("zoom out")
    refused = False
except ToolError:
    refused = True
check("Ctrl+minus is never sent outside a browser", refused and len(sent) == 1, sent)
W.process = "chrome.exe"
check("...and is in one", gui.quick_key("zoom out") == "Zoomed out." and sent[-1] == "ctrl+-", sent)
check("every quick key is a real key combination",
      all(gui.validate_keys(k) for k in (*gui.ANYWHERE.values(), *gui.IN_BROWSER.values())))
from core import instant as _instant

check("every phrase has a key behind it", set(_instant._KEYS) == set(gui.ANYWHERE) | set(gui.IN_BROWSER) == set(gui._DONE))

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
for f in FAIL:
    print("  FAILED:", f)
sys.stdout.flush()
os._exit(1 if FAIL else 0)
