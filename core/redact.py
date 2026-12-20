"""Hide API keys in text that is about to be logged or sent to a model.

A window title is enough to leak one: Notepad titles an unsaved note with its
first line, so a key pasted there reached the model through list_windows.
"""

from __future__ import annotations

import re

#: Shapes of the keys Bantu's users are likely to have. Cut-off ones count too.
_KEYS = re.compile(
    r"\b(?:gsk_|AIza|AQ\.|sk-(?:ant-|proj-)?|gh[pousr]_|github_pat_|xox[abprs]-|AKIA)[\w\-]{12,}"
)


def redact(text: str) -> str:
    return _KEYS.sub("[hidden key]", text or "")
