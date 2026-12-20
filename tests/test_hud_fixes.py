"""Panel placement, window titles, YouTube, the log file and audio settings. Offline, no sound.

    .venv/Scripts/python.exe tests/test_hud_fixes.py
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["SDL_AUDIODRIVER"] = "dummy"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt5.QtCore import QRect, QSize

from core import logfile
from core.providers.base import ToolCall
from core.redact import redact
from core.tools.registry import ToolRegistry
from platform_desktop import gui, system
from ui.placement import EDGE, keep_inside, panel_position
from ui.widgets import ORB_SIZE, PANEL_H, PANEL_W, SHADOW
from voice import tts

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ok   " if cond else "  FAIL ") + name + (f"  -> {detail}" if detail and not cond else ""))


print("[the panel is always fully on screen]")
PANEL = QSize(PANEL_W + SHADOW * 2, PANEL_H + SHADOW * 2)
SCREENS = {
    "150% rounded to 200%, where it went under": QRect(0, 0, 1280, 684), "150%": QRect(0, 0, 1707, 912),
    "full HD": QRect(0, 0, 1920, 1040), "small laptop": QRect(0, 0, 1093, 574),
    "second screen on the left": QRect(-1920, 0, 1920, 1040), "taskbar on the left": QRect(62, 0, 1304, 768),
}
for name, area in SCREENS.items():
    bad, covered = [], []
    for fx in (0, 0.25, 0.5, 0.75, 1):
        for fy in (0, 0.25, 0.5, 0.75, 1):
            orb = QRect(int(area.left() + fx * (area.width() - ORB_SIZE)),
                        int(area.top() + fy * (area.height() - ORB_SIZE)), ORB_SIZE, ORB_SIZE)
            frame = QRect(panel_position(orb, PANEL, area, SHADOW), PANEL)
            visible = frame.adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW)
            if not area.contains(visible):
                bad.append((fx, fy, frame))
            if visible.intersects(orb):
                covered.append((fx, fy, frame))
    check(f"{name}: all 25 orb positions", not bad, bad)
    check(f"{name}: the panel never covers the orb", not covered, covered)

area = SCREENS["full HD"]
orb = QRect(area.right() - ORB_SIZE - 28, area.bottom() - ORB_SIZE - 28, ORB_SIZE, ORB_SIZE)
pos = panel_position(orb, PANEL, area, SHADOW)
check("with room it still opens above the orb", pos.y() + PANEL.height() < orb.top(), pos)
check("an orb dragged off the edge comes back",
      area.contains(QRect(keep_inside(QRect(1900, 1030, ORB_SIZE, ORB_SIZE), area), QSize(ORB_SIZE, ORB_SIZE))))

print("\n[finding a window while its page loads]")


def window(title, pid=-5, hwnd=1):
    return gui.Window(hwnd=hwnd, title=title, process="brave.exe", pid=pid, rect=(0, 0, 100, 100))


LOADING, LOADED = window("youtube.com/results?search_query=x - Brave"), window("x - YouTube - Brave")
titles = [LOADED]
gui.top_level_windows = lambda: list(titles)
check("a site's address finds its window by name", gui.resolve_window("youtube.com").title == LOADED.title)
check("...so does a full link", gui.resolve_window("https://www.youtube.com/results?x=1").title == LOADED.title)
check("an exact match wins over the site name",
      gui.title_needles("youtube.com") == ["youtube.com", "youtube"] and gui.title_needles("notes.txt") == ["notes.txt"])
titles[:] = []
threading.Timer(0.4, lambda: titles.append(LOADED)).start()
check("a window that appears a moment later is found", gui.resolve_window("YouTube").title == LOADED.title)
t0 = time.monotonic()
try:
    gui.resolve_window("no_such_window")
    said = ""
except Exception as e:
    said = str(e)
took = time.monotonic() - t0
check("a miss gives up soon and names what is open", "x - YouTube" in said and took < gui.WINDOW_WAIT_S + 1, (said, took))

print("\n[file paths]")
from core.agent import Agent
from core.config import Settings
from core.memory import Memory
from platform_desktop.paths import resolve

agent = Agent(None, ToolRegistry(), Memory(Path(tempfile.mkdtemp()) / "m.db"), Settings(username="Someone Else"))
check("the model is told how to reach the home folder", "~/Downloads" in agent._system())
check("...and tools understand it", resolve("~/Downloads") == (Path.home() / "Downloads").resolve(), resolve("~/Downloads"))

print("\n[keys are hidden]")
FAKE = "gsk_" + "A1b2C3d4" * 4
check("a key in a window title is hidden", redact(f"*{FAKE} - Notepad") == "*[hidden key] - Notepad", redact(FAKE))
check("...even when Notepad cut it short", "A1b2" not in redact("*" + FAKE[:20] + " - Notepad"))
check("ordinary titles are untouched",
      redact("task-manager - sk-learn - Visual Studio Code") == "task-manager - sk-learn - Visual Studio Code")

print("\n[playing on YouTube]")
PAGE = ('"adSlotRenderer":{"videoId":"AAAAAAAAAAA"} "videoRenderer":{"videoId":"gu2_z0AK0qc","thumbnail":{},'
        '"title":{"runs":[{"text":"Laagi \\"Laagi\\" \\u0926"}]} "videoRenderer":{"videoId":"BBBBBBBBBBB"')
check("the first real result is chosen, not the advert", system.first_video(PAGE) == ("gu2_z0AK0qc", 'Laagi "Laagi" द'),
      system.first_video(PAGE))
opened = []
system.webbrowser.open = opened.append
reg = ToolRegistry()
system.register(reg)


def play(page):
    def results(_query):
        if isinstance(page, Exception):
            raise page
        return page
    system.youtube_results = results
    return reg.execute(ToolCall("t", "play_youtube", {"query": "lagi lagi"}))


out = play(PAGE)
check("it opens the video itself", opened == ["https://www.youtube.com/watch?v=gu2_z0AK0qc"] and "Laagi" in out, (out, opened))
for name, page in (("a changed page", "<html>"), ("no internet", OSError("offline"))):
    out = play(page)
    check(f"{name} opens the results and says nothing is playing",
          opened[-1].endswith("search_query=lagi+lagi") and "Nothing is playing" in out, out)

print("\n[the log file]")
folder = Path(tempfile.mkdtemp())
path = logfile.install(folder)
logging.getLogger("bantu.test").warning("model refused %s", FAKE)
thread = threading.Thread(target=lambda: 1 / 0)
thread.start()
thread.join()
try:
    raise ValueError("clicked")
except ValueError:
    sys.excepthook(*sys.exc_info())
text = path.read_text(encoding="utf-8")
check("warnings are written", "model refused" in text)
check("...without the key", "A1b2" not in text and "[hidden key]" in text)
check("a crash on another thread is written", "ZeroDivisionError" in text)
check("a crash in the interface is written", "ValueError: clicked" in text)

print("\n[audio]")
import pygame

asked = []
real_init, pygame.mixer.init = pygame.mixer.init, lambda **kw: asked.append((os.environ.get("SDL_AUDIODRIVER"), kw))
tts.Speaker._open_mixer()
check("a driver the user chose is respected", asked == [("dummy", tts.MIXER)], asked)
del os.environ["SDL_AUDIODRIVER"]
asked.clear()
tts.Speaker._open_mixer()
check("speech uses DirectSound at the voice's own rate",
      asked == [("directsound", tts.MIXER)] and tts.MIXER["frequency"] == 24000, asked)


def refuse(**kw):
    asked.append(os.environ.get("SDL_AUDIODRIVER"))
    if asked[-1] == "directsound":
        raise pygame.error("no such driver")


pygame.mixer.init = refuse
asked.clear()
tts.Speaker._open_mixer()
check("without DirectSound it falls back to the default", asked == ["directsound", None], asked)
pygame.mixer.init = real_init

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
for f in FAIL:
    print("  FAILED:", f)
sys.stdout.flush()
os._exit(1 if FAIL else 0)
