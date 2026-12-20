"""Where the orb and the chat panel may sit. Rectangles only, so it is easy to test."""

from __future__ import annotations

from PyQt5.QtCore import QPoint, QRect, QSize

GAP = 10
EDGE = 8


def keep_inside(rect: QRect, area: QRect) -> QPoint:
    """The nearest position that keeps `rect` fully on screen."""
    x = max(area.left(), min(rect.x(), area.left() + area.width() - rect.width()))
    y = max(area.top(), min(rect.y(), area.top() + area.height() - rect.height()))
    return QPoint(x, y)


def panel_position(orb: QRect, panel: QSize, area: QRect, shadow: int = 0) -> QPoint:
    """Above the orb, else below, else beside it; always fully on screen.

    The panel's transparent shadow may hang off the edge when space is short,
    so a small laptop screen still shows all of the part that matters.
    """
    w, h = panel.width(), panel.height()
    left, top = area.left(), area.top()
    right, bottom = left + area.width(), top + area.height()
    x = orb.center().x() - w // 2
    above = orb.top() - GAP - h
    below = orb.top() + orb.height() + GAP
    if above >= top + EDGE:
        y = above
    elif below + h <= bottom - EDGE:
        y = below
    else:
        y = orb.center().y() - h // 2
        to_left = orb.left() - GAP - w
        to_right = orb.left() + orb.width() + GAP
        x = to_left if to_left + shadow >= left or orb.left() - left > right - to_right else to_right

    room = area.adjusted(EDGE, EDGE, -EDGE, -EDGE)
    if h > room.height() or w > room.width():
        room = area.adjusted(-shadow, -shadow, shadow, shadow)
    return keep_inside(QRect(x, y, w, h), room)
