"""Native macOS helpers for Yomi.

capture(): screenshot of the main display through ScreenCaptureKit, leaving out the windows
    of chosen processes (our on-screen pointer), so the AI never sees its own pointer while
    a screen recording still does.
list_elements() / press(): read the frontmost app's accessibility tree (buttons, fields,
    checkboxes...) and press an element directly, instead of guessing pixel coordinates.

Both need the permissions the terminal already has (Screen Recording, Accessibility).
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass

import Quartz
from AppKit import NSWorkspace
from ApplicationServices import (
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    AXValueGetValue,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)
from PIL import Image
from ScreenCaptureKit import (
    SCContentFilter,
    SCScreenshotManager,
    SCShareableContent,
    SCStreamConfiguration,
)

# ------------------------------------------------------------- screenshots ---


def _wait(start, timeout: float = 5.0):
    """Run an async ScreenCaptureKit call and wait for its completion handler."""
    done = threading.Event()
    box: dict = {}

    def handler(value, error):
        box["value"], box["error"] = value, error
        done.set()

    start(handler)
    if not done.wait(timeout):
        raise TimeoutError("ScreenCaptureKit did not answer")
    if box["error"] is not None or box["value"] is None:
        raise PermissionError(str(box["error"]))
    return box["value"]


def capture(exclude_pids: tuple[int, ...] = ()) -> Image.Image:
    """Full-resolution image of the main display without the windows of exclude_pids."""
    content = _wait(lambda h: SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
        False, True, h))
    main_id = Quartz.CGMainDisplayID()
    display = next(d for d in content.displays() if d.displayID() == main_id)
    hidden = [a for a in content.applications() if a.processID() in exclude_pids]
    content_filter = SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_(display, hidden, [])

    mode = Quartz.CGDisplayCopyDisplayMode(main_id)
    config = SCStreamConfiguration.alloc().init()
    config.setWidth_(Quartz.CGDisplayModeGetPixelWidth(mode))
    config.setHeight_(Quartz.CGDisplayModeGetPixelHeight(mode))
    config.setShowsCursor_(False)

    cg_image = _wait(lambda h: SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
        content_filter, config, h))
    width, height = Quartz.CGImageGetWidth(cg_image), Quartz.CGImageGetHeight(cg_image)
    data = Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(cg_image))
    row = Quartz.CGImageGetBytesPerRow(cg_image)
    return Image.frombuffer("RGBA", (width, height), bytes(data), "raw", "BGRA", row, 1).convert("RGB")


# ----------------------------------------------------------- accessibility ---

ACTIONABLE = {
    "AXButton": "按钮", "AXCheckBox": "勾选框", "AXRadioButton": "单选", "AXPopUpButton": "下拉选单",
    "AXMenuButton": "选单按钮", "AXComboBox": "组合框", "AXTextField": "输入框", "AXTextArea": "文字区",
    "AXSearchField": "搜索框", "AXSecureTextField": "密码框", "AXLink": "链接", "AXTab": "分页",
    "AXSlider": "滑杆", "AXDisclosureTriangle": "展开", "AXIncrementor": "增减", "AXSwitch": "开关",
    "AXMenuBarItem": "菜单",
}
TEXT_ROLES = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXSecureTextField"}
MAX_NODES = 4000
MAX_SECONDS = 2.0


@dataclass
class Element:
    ref: object
    role: str
    name: str
    x: float  # center, screen points
    y: float
    enabled: bool


_last: list[Element] = []
_last_app = ""


def _attr(element, name: str):
    err, value = AXUIElementCopyAttributeValue(element, name, None)
    return value if err == 0 else None


def _frame(element) -> tuple[float, float, float, float] | None:
    pos, size = _attr(element, "AXPosition"), _attr(element, "AXSize")
    if pos is None or size is None:
        return None
    ok1, p = AXValueGetValue(pos, kAXValueCGPointType, None)
    ok2, s = AXValueGetValue(size, kAXValueCGSizeType, None)
    if not (ok1 and ok2):
        return None
    return p.x, p.y, s.width, s.height


def _name(element, role: str) -> str:
    for key in ("AXTitle", "AXDescription", "AXHelp", "AXPlaceholderValue", "AXIdentifier"):
        value = _attr(element, key)
        if isinstance(value, str) and value.strip():
            return value.strip().replace("\n", " ")[:60]
    if role in TEXT_ROLES:
        value = _attr(element, "AXValue")
        if isinstance(value, str):
            return ("内容：" + value.strip().replace("\n", " "))[:60]
    return ""


def find_app(name: str = ""):
    """A running app by (part of) its name, or the frontmost app when no name is given."""
    workspace = NSWorkspace.sharedWorkspace()
    if not name:
        return workspace.frontmostApplication()
    wanted = name.lower().removesuffix(".app")
    apps = [a for a in workspace.runningApplications() if a.activationPolicy() == 0]  # regular apps only
    for exact in (True, False):
        for a in apps:
            names = {(a.localizedName() or "").lower(), (a.bundleURL().lastPathComponent() or "").lower().removesuffix(".app")}
            if any(n == wanted if exact else wanted in n for n in names if n):
                return a
    raise ValueError(f'no running app named "{name}"; open it first')


_SQUARE = re.compile(r"\b[a-h][1-8]$")


def _unflip_chess(app, found: list[Element]) -> None:
    """Apple's Chess reports its squares upside down inside the board view; put them where they are drawn."""
    if app.bundleIdentifier() != "com.apple.Chess":
        return
    for e in found:
        if _SQUARE.search(e.name):
            view = _frame(_attr(e.ref, "AXParent"))
            if view:
                e.y = 2 * view[1] + view[3] - e.y


def list_elements(screen_w: float, screen_h: float, limit: int = 150, query: str = "",
                  app_name: str = "") -> tuple[str, list[Element]]:
    """Actionable, visible elements of an app (default: the frontmost one), in reading order."""
    global _last, _last_app
    app = find_app(app_name)
    root = AXUIElementCreateApplication(app.processIdentifier())
    _last_app = app.localizedName() or "?"
    found: list[Element] = []
    queue = [root]
    seen = 0
    deadline = time.monotonic() + MAX_SECONDS
    while queue and seen < MAX_NODES and time.monotonic() < deadline:
        element = queue.pop(0)
        seen += 1
        role = _attr(element, "AXRole") or ""
        if role in ACTIONABLE:
            frame = _frame(element)
            if frame:
                x, y, w, h = frame
                cx, cy = x + w / 2, y + h / 2
                if w > 1 and h > 1 and 0 <= cx <= screen_w and 0 <= cy <= screen_h:
                    name = _name(element, role)
                    if not query or query.lower() in name.lower():
                        enabled = _attr(element, "AXEnabled")
                        found.append(Element(element, role, name, cx, cy, enabled is not False))
        if role in ("AXMenuBar",):  # menus are reachable by keyboard; skip their huge subtree
            continue
        children = _attr(element, "AXChildren") or []
        queue.extend(children)
    _unflip_chess(app, found)
    found.sort(key=lambda e: (round(e.y / 8), e.x))
    _last = found[:limit]
    return _last_app, _last


def element(index: int) -> Element:
    if not 0 <= index < len(_last):
        raise ValueError(f"no element {index}; call list again (ids change after every list)")
    return _last[index]


def press(index: int) -> str:
    """Press an element: AXPress for buttons and the like, focus for text fields."""
    e = element(index)
    if e.role in TEXT_ROLES:
        if AXUIElementSetAttributeValue(e.ref, "AXFocused", True) == 0:
            return "focused"
        return "fallback"
    for action in ("AXPress", "AXConfirm", "AXPick"):
        if AXUIElementPerformAction(e.ref, action) == 0:
            return "pressed"
    return "fallback"
