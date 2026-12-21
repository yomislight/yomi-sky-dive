"""The person always wins: notices real mouse and keyboard input while the AI is working.

- Esc twice within a second stops the task.
- Any other input makes the AI wait until the person has been idle for a moment.

The event tap only listens; it never blocks or changes input, and it keeps no record of
which keys were pressed. Events posted by this process (the AI's own clicks and typing)
carry our process id, so they are ignored.

The idea (listen-only tap, double Esc, motion threshold) comes from Freefall
(github.com/walidboulanouar/freefall, MIT); this is our own implementation.
"""

from __future__ import annotations

import math
import os
import threading
import time
from typing import Callable

ESC = 53
DOUBLE_ESC_SECONDS = 1.0
IDLE_SECONDS = 1.5      # the AI continues after the person has been idle this long
MOVE_EVENTS = 3         # this many moves...
MOVE_WINDOW = 0.25      # ...within this time...
MOVE_DISTANCE = 6.0     # ...covering this many points count (a bumped desk does not)


class Guard:
    def __init__(self, on_stop: Callable[[], None]) -> None:
        self.on_stop = on_stop
        self.active = False       # only react while a task is running
        self.last_input = -math.inf
        self.touches = 0          # clicks, keys, scrolls, drags: the screen may have changed
        self.error: str | None = None
        self._last_esc = -math.inf
        self._moves: list[tuple[float, float, float]] = []
        self._ready = threading.Event()
        self._tap = None

    def begin(self) -> None:
        """A task starts: forget everything the person did before it."""
        self.last_input = self._last_esc = -math.inf
        self._moves.clear()
        self.touches = 0
        self.active = True

    def end(self) -> None:
        self.active = False

    def busy(self, now: float | None = None) -> bool:
        """Is the person using the mouse or keyboard right now?"""
        return (time.monotonic() if now is None else now) - self.last_input < IDLE_SECONDS

    def handle(self, kind: str, now: float, keycode: int | None = None,
               x: float = 0.0, y: float = 0.0, repeat: bool = False) -> None:
        """One real input event. kind: key, click, scroll, drag or move."""
        if not self.active:
            return
        if kind == "move":
            self._moves = [m for m in self._moves if now - m[0] <= MOVE_WINDOW] + [(now, x, y)]
            _, x0, y0 = self._moves[0]
            if len(self._moves) >= MOVE_EVENTS and math.hypot(x - x0, y - y0) >= MOVE_DISTANCE:
                self.last_input = now
            return
        self.last_input = now
        self.touches += 1
        if kind == "key" and not repeat:  # holding Esc down is one press, not two
            if keycode == ESC:
                if now - self._last_esc <= DOUBLE_ESC_SECONDS:
                    self._last_esc = -math.inf
                    self.on_stop()
                else:
                    self._last_esc = now
            else:
                self._last_esc = -math.inf

    def start(self) -> bool:
        """Start listening. False (with self.error set) when macOS does not allow it."""
        threading.Thread(target=self._listen, name="input-guard", daemon=True).start()
        if not self._ready.wait(3):
            self.error = "input guard did not start"
        return self.error is None

    def _listen(self) -> None:
        try:
            import Quartz as Q
        except ImportError as err:
            self.error = str(err)
            self._ready.set()
            return
        kinds = {
            Q.kCGEventKeyDown: "key",
            Q.kCGEventLeftMouseDown: "click", Q.kCGEventRightMouseDown: "click", Q.kCGEventOtherMouseDown: "click",
            Q.kCGEventLeftMouseDragged: "drag", Q.kCGEventRightMouseDragged: "drag",
            Q.kCGEventScrollWheel: "scroll", Q.kCGEventMouseMoved: "move",
        }
        me = os.getpid()

        def callback(_proxy, etype, event, _ref):
            if etype in (Q.kCGEventTapDisabledByTimeout, Q.kCGEventTapDisabledByUserInput):
                Q.CGEventTapEnable(self._tap, True)
                return event
            kind = kinds.get(etype)
            if (kind and self.active
                    and Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUnixProcessID) != me):
                code, repeat = None, False
                if kind == "key":
                    code = Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode)
                    repeat = bool(Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventAutorepeat))
                p = Q.CGEventGetLocation(event)
                self.handle(kind, time.monotonic(), code, p.x, p.y, repeat)
            return event

        mask = 0
        for t in kinds:
            mask |= Q.CGEventMaskBit(t)
        self._tap = Q.CGEventTapCreate(Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap,
                                       Q.kCGEventTapOptionListenOnly, mask, callback, None)
        if self._tap is None:
            self.error = "macOS did not allow listening to input"
            self._ready.set()
            return
        source = Q.CFMachPortCreateRunLoopSource(None, self._tap, 0)
        Q.CFRunLoopAddSource(Q.CFRunLoopGetCurrent(), source, Q.kCFRunLoopCommonModes)
        Q.CGEventTapEnable(self._tap, True)
        self._ready.set()
        Q.CFRunLoopRun()
