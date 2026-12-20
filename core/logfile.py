"""A small log on disk. `start.bat` uses pythonw, which throws console output away."""

from __future__ import annotations

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .redact import redact

NAME = "bantu.log"


class _Formatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def install(folder: Path) -> Path | None:
    """Log warnings and crashes to `folder`. Never stops Bantu from starting."""
    path = folder / NAME
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=500_000, backupCount=1, encoding="utf-8", delay=True)
    except OSError:
        return None
    handler.setLevel(logging.WARNING)
    handler.setFormatter(_Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(handler)

    crash = logging.getLogger("bantu.crash")

    def on_error(kind, value, trace) -> None:
        if not issubclass(kind, KeyboardInterrupt):
            crash.error("unhandled error", exc_info=(kind, value, trace))

    # Also keeps PyQt from ending the whole app over one failed click handler.
    sys.excepthook = on_error
    threading.excepthook = lambda a: None if a.exc_type is SystemExit else on_error(
        a.exc_type, a.exc_value, a.exc_traceback)
    return path
