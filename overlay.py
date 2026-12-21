#!/usr/bin/env python3
"""Yomi on-screen cursor: a large pointer that shows where the AI is working.

Runs as its own process (AppKit needs the main thread). The parent writes one JSON
object per line to stdin:
  {"op": "glide", "x": 100, "y": 200, "label": "点击", "dur": 0.3}   # points, top-left origin
  {"op": "ripple"}                                                    # click pulse at the cursor
  {"op": "label", "text": "输入 Calculator"}
  {"op": "hide"}
The window ignores the mouse, never takes focus, and closes when stdin closes.
"""

from __future__ import annotations

import json
import queue
import signal
import sys
import threading
import time

import objc
from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSAttributedString,
    NSBackingStoreBuffered,
    NSBezierPath,
    NSColor,
    NSFont,
    NSFontAttributeName,
    NSForegroundColorAttributeName,
    NSGraphicsContext,
    NSRoundLineJoinStyle,
    NSScreen,
    NSScreenSaverWindowLevel,
    NSShadow,
    NSView,
    NSWindow,
    NSWindowCollectionBehaviorCanJoinAllSpaces,
    NSWindowCollectionBehaviorFullScreenAuxiliary,
    NSWindowCollectionBehaviorStationary,
    NSWindowStyleMaskBorderless,
)
from Foundation import NSMakePoint, NSMakeRect, NSMakeSize, NSObject, NSTimer

SCALE = 1.35          # pointer size; the tip sits exactly on the target point
ARROW = [(0, 0), (9, 32), (17, 17), (32, 9)]  # tip, lower wing, notch, right wing
RIPPLE_SECONDS = 0.5
LABEL_SECONDS = 2.2
BOX = 260             # half-size of the area redrawn around the pointer


class State:
    def __init__(self) -> None:
        self.x = self.y = self.fx = self.fy = self.tx = self.ty = 0.0
        self.t0 = 0.0
        self.dur = 0.3
        self.alpha = 0.0
        self.target_alpha = 0.0
        self.ripples: list[float] = []
        self.label = ""
        self.label_until = 0.0
        self.placed = False

    def busy(self, now: float) -> bool:
        return (now - self.t0 < self.dur or abs(self.alpha - self.target_alpha) > 0.01
                or bool(self.ripples) or (self.label and now < self.label_until + 0.3))


def arrow_path(x: float, y: float) -> NSBezierPath:
    path = NSBezierPath.bezierPath()
    for i, (px, py) in enumerate(ARROW):
        point = NSMakePoint(x + px * SCALE, y + py * SCALE)
        path.moveToPoint_(point) if i == 0 else path.lineToPoint_(point)
    path.closePath()
    path.setLineJoinStyle_(NSRoundLineJoinStyle)
    return path


def draw_state(st: State, now: float) -> None:
    a = st.alpha
    if a <= 0.01:
        return
    # click ripples
    for start in st.ripples:
        age = (now - start) / RIPPLE_SECONDS
        if 0 <= age < 1:
            r = 8 + 30 * age
            ring = NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(st.x - r, st.y - r, 2 * r, 2 * r))
            NSColor.colorWithCalibratedRed_green_blue_alpha_(0.25, 0.5, 1.0, 0.18 * (1 - age) * a).setFill()
            ring.fill()
            ring.setLineWidth_(3)
            NSColor.colorWithCalibratedRed_green_blue_alpha_(0.25, 0.5, 1.0, 0.7 * (1 - age) * a).setStroke()
            ring.stroke()

    # pointer: white rim with a soft shadow, then the dark body
    path = arrow_path(st.x, st.y)
    NSGraphicsContext.saveGraphicsState()
    shadow = NSShadow.alloc().init()
    shadow.setShadowBlurRadius_(10)
    shadow.setShadowOffset_(NSMakeSize(0, -3))
    shadow.setShadowColor_(NSColor.colorWithCalibratedWhite_alpha_(0, 0.35 * a))
    shadow.set()
    path.setLineWidth_(10)
    NSColor.colorWithCalibratedWhite_alpha_(1, 0.97 * a).setStroke()
    path.stroke()
    NSGraphicsContext.restoreGraphicsState()
    body = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.20, 0.20, 0.23, a)
    body.setFill()
    body.setStroke()
    path.setLineWidth_(4)
    path.fill()
    path.stroke()

    # label pill under the pointer
    if st.label and now < st.label_until + 0.3:
        fade = a * max(0.0, min(1.0, (st.label_until + 0.3 - now) / 0.3))
        attrs = {
            NSFontAttributeName: NSFont.systemFontOfSize_weight_(15, 0.3),
            NSForegroundColorAttributeName: NSColor.colorWithCalibratedWhite_alpha_(0.12, fade),
        }
        text = NSAttributedString.alloc().initWithString_attributes_(st.label, attrs)
        size = text.size()
        w, h = size.width + 26, size.height + 12
        left, top = st.x + 30 * SCALE, st.y + 30 * SCALE
        pill = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(left, top, w, h), h / 2, h / 2)
        NSGraphicsContext.saveGraphicsState()
        shadow = NSShadow.alloc().init()
        shadow.setShadowBlurRadius_(12)
        shadow.setShadowOffset_(NSMakeSize(0, -2))
        shadow.setShadowColor_(NSColor.colorWithCalibratedWhite_alpha_(0, 0.22 * fade))
        shadow.set()
        NSColor.colorWithCalibratedWhite_alpha_(1, 0.94 * fade).setFill()
        pill.fill()
        NSGraphicsContext.restoreGraphicsState()
        pill.setLineWidth_(1)
        NSColor.colorWithCalibratedWhite_alpha_(0, 0.08 * fade).setStroke()
        pill.stroke()
        text.drawAtPoint_(NSMakePoint(left + 13, top + 6))


class CursorView(NSView):
    def initWithFrame_(self, frame):
        self = objc.super(CursorView, self).initWithFrame_(frame)
        if self is None:
            return None
        self.st = State()
        return self

    def isFlipped(self):
        return True  # top-left origin, same as pyautogui

    def drawRect_(self, rect):
        draw_state(self.st, time.monotonic())


class Ticker(NSObject):
    @objc.python_method
    def setup(self, view, inbox):
        self.view = view
        self.inbox = inbox
        self.last_box = None
        return self

    def tick_(self, timer):
        st = self.view.st
        now = time.monotonic()
        changed = False
        while True:
            try:
                msg = self.inbox.get_nowait()
            except queue.Empty:
                break
            changed = True
            op = msg.get("op")
            if op == "quit":
                NSApplication.sharedApplication().terminate_(None)
                return
            if op == "glide":
                if not st.placed:  # first appearance: start right on the target
                    st.x, st.y, st.placed = float(msg["x"]), float(msg["y"]), True
                st.fx, st.fy = st.x, st.y
                st.tx, st.ty = float(msg["x"]), float(msg["y"])
                st.t0, st.dur = now, max(0.01, float(msg.get("dur", 0.3)))
                st.target_alpha = 1.0
                if msg.get("label"):
                    st.label, st.label_until = msg["label"], now + LABEL_SECONDS
            elif op == "ripple":
                st.ripples.append(now)
            elif op == "label" and st.placed:
                st.label, st.label_until = msg.get("text", ""), now + LABEL_SECONDS
                st.target_alpha = 1.0
            elif op == "hide":
                st.target_alpha = 0.0

        if not (changed or st.busy(now)):
            return
        p = min(1.0, (now - st.t0) / st.dur)
        e = 1 - (1 - p) ** 3  # ease-out
        st.x = st.fx + (st.tx - st.fx) * e
        st.y = st.fy + (st.ty - st.fy) * e
        step = 1 / 8
        st.alpha = min(st.target_alpha, st.alpha + step) if st.target_alpha > st.alpha else max(st.target_alpha, st.alpha - step)
        st.ripples = [r for r in st.ripples if now - r < RIPPLE_SECONDS]

        box = NSMakeRect(st.x - 60, st.y - 60, BOX * 2, BOX)
        self.view.setNeedsDisplayInRect_(box)
        if self.last_box is not None:
            self.view.setNeedsDisplayInRect_(self.last_box)
        self.last_box = box


def read_stdin(inbox: queue.Queue) -> None:
    for line in sys.stdin:
        try:
            inbox.put(json.loads(line))
        except json.JSONDecodeError:
            pass
    inbox.put({"op": "quit"})


def main() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the parent decides when we stop
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)  # no Dock icon, never steals focus

    frame = NSScreen.screens()[0].frame()  # the primary display, the one Yomi controls
    window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        frame, NSWindowStyleMaskBorderless, NSBackingStoreBuffered, False)
    window.setOpaque_(False)
    window.setBackgroundColor_(NSColor.clearColor())
    window.setLevel_(NSScreenSaverWindowLevel)
    window.setIgnoresMouseEvents_(True)
    window.setHasShadow_(False)
    window.setCollectionBehavior_(NSWindowCollectionBehaviorCanJoinAllSpaces
                                  | NSWindowCollectionBehaviorStationary
                                  | NSWindowCollectionBehaviorFullScreenAuxiliary)
    view = CursorView.alloc().initWithFrame_(NSMakeRect(0, 0, frame.size.width, frame.size.height))
    window.setContentView_(view)
    window.orderFrontRegardless()

    inbox: queue.Queue = queue.Queue()
    threading.Thread(target=read_stdin, args=(inbox,), daemon=True).start()
    ticker = Ticker.alloc().init().setup(view, inbox)
    NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(1 / 60, ticker, "tick:", None, True)
    app.run()


if __name__ == "__main__":
    main()
