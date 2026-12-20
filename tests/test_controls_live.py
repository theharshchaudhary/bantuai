"""Windows UI Automation against a real app, without moving the mouse or taking focus.

Opens the throwaway test app behind the other windows, reads its controls, and
presses some of them directly. Safe to run while using the PC. The mouse path is
covered by test_phase8_live.py.

    .venv/Scripts/python.exe tests/test_controls_live.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from platform_desktop import gui, uia  # noqa: E402

gui.ensure_dpi_awareness()

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ok   " if cond else "  FAIL ") + name + (f"  -> {detail}" if detail and not cond else ""), flush=True)


STATE = Path(tempfile.mkdtemp()) / "state.json"


def state() -> dict:
    for _ in range(40):
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            time.sleep(0.05)
    return {}


def settle(pred, timeout=4.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred(state()):
            return True
        time.sleep(0.05)
    return False


target = subprocess.Popen([sys.executable, str(ROOT / "tests" / "gui_target.py"), str(STATE)],
                          env={**os.environ, "BANTU_TEST_QUIET": "1"})
try:
    check("the test app starts", settle(lambda s: s.get("dot_center") is not None, 15))
    w = gui.resolve_window("Bantu GUI Test")
    t0 = time.time()
    found = gui.window_controls(w)
    first = time.time() - t0
    t0 = time.time()
    found = gui.window_controls(w)
    print(f"        {len(found)} controls, first look {first:.2f}s, then {time.time() - t0:.2f}s")
    check("its controls are listed", len(found) > 5, len(found))

    def one(name):
        exact, _ = uia.rank(found, name)
        return exact[0] if len(exact) == 1 else None

    gear = one("Gear settings")
    check("an icon button with no text is found by name", gear is not None and gear.kind == "button", gear)
    true = state()["gear_center"]
    check("...at its true position on screen",
          gear is not None and abs(gear.center[0] - true[0]) <= 3 and abs(gear.center[1] - true[1]) <= 3,
          (gear and gear.center, true))
    check("a greyed-out button is known to be greyed out", one("Not yet") is not None and not one("Not yet").enabled)
    check("two buttons with one name are both found", len(uia.rank(found, "Duplicate")[0]) == 2)

    check("a button is pressed with no mouse", uia.press(gear) and settle(lambda s: s.get("gear") == 1), state().get("gear"))
    second = uia.rank(found, "Duplicate")[0][1]
    check("the second duplicate is pressed, not the first",
          uia.press(second) and settle(lambda s: s.get("dup") == [0, 1]), state().get("dup"))

    done = {}

    def from_another_thread():
        done["n"] = len(gui.window_controls(w))

    t = threading.Thread(target=from_another_thread)
    t.start()
    t.join(10)
    check("it works from any thread, as the agent uses it", done.get("n") == len(found), done)

    dialog = one("Open dialog")
    check("a button that opens a dialog does not hang Bantu", uia.press(dialog) and settle(lambda s: s.get("dialog")))
    time.sleep(0.4)
    found = gui.window_controls(w)
    check("with a dialog open, its buttons are found", one("Confirm it") is not None, [c.name for c in found])
    check("...and the blocked window behind it is not offered", one("Launch probe") is None)
    if one("Confirm it"):
        uia.press(one("Confirm it"))
    check("the dialog's button works", settle(lambda s: s.get("dialog") is False), state().get("dialog"))

    import psutil

    target_process = psutil.Process(target.pid)
    family = [target_process, *target_process.children(recursive=True)]
    for p in family:
        p.suspend()
    t0 = time.time()
    try:
        hung = gui.window_controls(w)
        took = time.time() - t0
    finally:
        for p in family:
            p.resume()
    check("an app that has hung does not hang Bantu", hung == [] and took < 6, f"{took:.1f}s {len(hung)}")
    time.sleep(0.5)
    check("...and it works again afterwards", len(gui.window_controls(w)) > 5)
finally:
    target.terminate()
    try:
        target.wait(5)
    except subprocess.TimeoutExpired:
        target.kill()

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
for f in FAIL:
    print("  FAILED:", f)
sys.stdout.flush()
os._exit(1 if FAIL else 0)
