"""Simple commands done on this Mac without asking the AI: free, and about a second.

match(text) returns an Intent only when the WHOLE sentence is understood; anything else
returns None and goes to the AI as before. Nothing here deletes, sends or buys anything.

Instant commands without a model are an idea from Freefall (github.com/walidboulanouar/freefall,
MIT); the Chinese rules and the code here are our own.
"""

from __future__ import annotations

import re
import subprocess
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from urllib.parse import quote

from AppKit import NSRunningApplication
from ApplicationServices import (
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementSetAttributeValue,
)
from Foundation import NSBundle, NSFileManager, NSString


@dataclass
class Intent:
    kind: str  # open_app, quit_app, open_folder, open_url, calc, volume, clock
    args: dict = field(default_factory=dict)


# ------------------------------------------------------------------- text ---

_LEAD = re.compile(r"^(?:yomi|sky ?dive|嘿|嗨|你好|请你?|麻烦你?|你|能不能|能|可不可以|可以|帮我|帮忙|给我|替我|现在就?|我想要?|[\s,.!:])+", re.I)
_TAIL = re.compile(r"(?:好吗|可以吗|行吗|谢谢你?|一下|吧|吗|呢|啊|呀|哦|[\s,.!?;。])+$")
_FORCE_AI = re.compile(r"^\s*(?:请)?(?:用|让|叫|问)\s*ai\s*(?:来|去|帮我)?[\s,:，：]*", re.I)


def force_ai(text: str) -> str | None:
    """'用AI 打开计算器' -> '打开计算器' (skip the shortcuts); None when not asked for."""
    m = _FORCE_AI.match(text)
    return text[m.end():].strip() if m and text[m.end():].strip() else None


def _simplified(s: str) -> str:
    out = str(NSString.stringWithString_(s).stringByApplyingTransform_reverse_("Hant-Hans", False) or s)
    return out if len(out) == len(s) else s  # keep positions aligned with the original


def _key(name: str) -> str:
    return re.sub(r"[\s·]+", "", _simplified(unicodedata.normalize("NFKC", name))).lower()


# ------------------------------------------------------------------- apps ---

APP_FOLDERS = ["/Applications", "/Applications/Utilities", "/System/Applications",
               "/System/Applications/Utilities", str(Path.home() / "Applications")]
# What people say -> bundle file name. Used only when that app is installed.
ALIASES = {
    "计算器": "Calculator", "计算机": "Calculator", "备忘录": "Notes", "日历": "Calendar",
    "行事历": "Calendar", "提醒事项": "Reminders", "照片": "Photos", "相册": "Photos", "地图": "Maps",
    "天气": "Weather", "时钟": "Clock", "音乐": "Music", "播客": "Podcasts", "邮件": "Mail",
    "信息": "Messages", "短信": "Messages", "通讯录": "Contacts", "预览": "Preview", "访达": "Finder",
    "系统设置": "System Settings", "设置": "System Settings", "系统偏好设置": "System Settings",
    "终端": "Terminal", "终端机": "Terminal", "活动监视器": "Activity Monitor", "文本编辑": "TextEdit",
    "语音备忘录": "Voice Memos", "快捷指令": "Shortcuts", "股市": "Stocks", "图书": "Books",
    "便笺": "Stickies", "词典": "Dictionary", "无边记": "Freeform", "谷歌浏览器": "Google Chrome",
    "chrome": "Google Chrome", "safari浏览器": "Safari", "微信": "WeChat", "剪映": "CapCut",
    "quicktime": "QuickTime Player", "app store": "App Store", "应用商店": "App Store",
}
# Quitting these could close this page or Yomi itself: leave them to the person or the AI.
NEVER_QUIT = {"finder", "terminal", "iterm", "safari", "googlechrome", "firefox", "microsoftedge",
              "arc", "bravebrowser", "claude", "chatgpt", "chatgptatlas", "skydive", "yomiskydive"}
_apps: dict[str, str] = {}
_apps_at = -1e9


def apps() -> dict[str, str]:
    """Spoken name -> app path, refreshed once a minute."""
    global _apps, _apps_at
    if time.monotonic() - _apps_at < 60:
        return _apps
    found = {"finder": "/System/Library/CoreServices/Finder.app"}
    files = NSFileManager.defaultManager()
    for folder in APP_FOLDERS:
        for path in sorted(Path(folder).glob("*.app")):
            shown = str(files.displayNameAtPath_(str(path))).removesuffix(".app")
            for name in (path.stem, shown):
                found.setdefault(_key(name), str(path))
    for spoken, name in ALIASES.items():
        if _key(name) in found:
            found.setdefault(_key(spoken), found[_key(name)])
    _apps, _apps_at = found, time.monotonic()
    return found


def _app(name: str) -> str | None:
    key = _key(name)
    return apps().get(key) or apps().get(re.sub(r"(?:这个)?(?:app|应用|软件|程序)$", "", key))


# ------------------------------------------------------------------ sites ---

SITES = {
    "youtube": "https://www.youtube.com", "油管": "https://www.youtube.com",
    "谷歌": "https://www.google.com", "google": "https://www.google.com",
    "github": "https://github.com", "b站": "https://www.bilibili.com", "bilibili": "https://www.bilibili.com",
    "哔哩哔哩": "https://www.bilibili.com", "推特": "https://x.com", "twitter": "https://x.com",
    "gmail": "https://mail.google.com", "chatgpt": "https://chatgpt.com", "claude": "https://claude.ai",
    "openrouter": "https://openrouter.ai", "tradingview": "https://www.tradingview.com",
    "coinmarketcap": "https://coinmarketcap.com", "coingecko": "https://www.coingecko.com",
    "维基百科": "https://zh.wikipedia.org",
}
SEARCH = {
    "google": "https://www.google.com/search?q=", "谷歌": "https://www.google.com/search?q=",
    "youtube": "https://www.youtube.com/results?search_query=",
    "油管": "https://www.youtube.com/results?search_query=",
    "github": "https://github.com/search?q=", "b站": "https://search.bilibili.com/all?keyword=",
    "bilibili": "https://search.bilibili.com/all?keyword=",
}
FOLDERS = {"下载": "Downloads", "桌面": "Desktop", "文稿": "Documents", "文档": "Documents",
           "图片": "Pictures", "影片": "Movies"}
_DOMAIN = re.compile(r"^(?:https?://)?(?:[a-z0-9-]+\.)+(?:com|org|net|io|ai|co|app|dev|cn|tw|hk|tv|me|xyz)$")
# A search that is really a bigger job (read it, compare it, look on this Mac): for the AI.
_BIGGER = re.compile(r"[,;。]|然后|并|再|告诉|总结|比较|整理|打开|点开|第一个|看看|文件|电脑|桌面|邮件|备忘录|聊天|订单")

# ------------------------------------------------------------- arithmetic ---

_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")} | {"〇": 0, "两": 2}
_UNITS = {"十": 10, "百": 100, "千": 1000}
_BIG = {"万": 10**4, "亿": 10**8}
_NUMBER = re.compile(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?[百千]?[万亿]?|[零〇一二两三四五六七八九十百千万亿]+(?:点[零〇一二三四五六七八九]+)?")
_MONEY = re.compile(r"块钱|美元|美金|人民币|台币|块|元|刀")
_OPS = [("乘以", "*"), ("乘上", "*"), ("乘", "*"), ("×", "*"), ("x", "*"), ("*", "*"),
        ("除以", "/"), ("÷", "/"), ("/", "/"), ("加上", "+"), ("加", "+"), ("+", "+"),
        ("减去", "-"), ("减掉", "-"), ("减", "-"), ("-", "-")]
_CALC_LEAD = re.compile(
    r"^(?P<app>(?:打开|开启|启动|用|在)?\s*计算[器机](?:里面|里|上)?)?[\s,]*(?:然后|再|来)?\s*(?:帮我|给我|替我)?\s*"
    r"(?P<cue>(?:计算|算|输入)(?:一下|一算|出)?)?[\s,:]*")
_CALC_TAIL = re.compile(r"[\s,]*(?P<eq>(?:一共|总共)?(?:等于|是|得|=)?\s*(?:多少|几)(?:钱|块|元)?|等于|=)$")


def _chinese_number(s: str) -> Fraction | None:
    whole, _, decimals = s.partition("点")
    total = section = 0
    digit: int | None = None
    last_unit = 0  # the unit just before the current digit, for 三千二 = 3200
    limit = section_limit = 10**12
    zero = False
    for c in whole:
        if c in _DIGITS:
            if digit is not None and not zero:
                return None  # 一二三 read digit by digit: not sure, let the AI decide
            if _DIGITS[c] == 0:
                zero, digit = True, None
            else:
                digit = _DIGITS[c]
        elif c in _UNITS:
            unit = _UNITS[c]
            if unit >= section_limit or (digit is None and c != "十"):
                return None
            section += (1 if digit is None else digit) * unit
            section_limit, last_unit, digit, zero = unit, unit, None, False
        else:
            unit = _BIG[c]
            section += digit or 0
            if unit >= limit or not section:
                return None
            total += section * unit
            section, digit, limit, section_limit, last_unit, zero = 0, None, unit, 10**12, unit, False
    if digit is not None:
        section += digit * (last_unit // 10 if last_unit >= 100 and not zero else 1)
    value = Fraction(total + section)
    if decimals:
        value += Fraction(int("".join(str(_DIGITS[c]) for c in decimals)), 10 ** len(decimals))
    return value


def _number(s: str) -> Fraction | None:
    if not s[0].isdigit():
        return _chinese_number(s)
    scale = 1
    while s[-1] in "百千万亿":
        scale *= {**_UNITS, **_BIG}[s[-1]]
        s = s[:-1]
    return Fraction(s.replace(",", "")) * scale


def _expression(s: str) -> list | None:
    """'3280乘12加450' -> [3280, '*', 12, '+', 450]. None unless every character is understood."""
    money = set(_MONEY.findall(s))
    if len(money) > 1:
        return None  # mixed currencies need an exchange rate
    s = _MONEY.sub("", s)
    out: list = []
    pos = 0
    while pos < len(s):
        if s[pos].isspace():
            pos += 1
            continue
        if len(out) % 2 == 0:
            m = _NUMBER.match(s, pos)
            value = _number(m.group()) if m else None
            if value is None:
                return None
            out.append(value)
            pos = m.end()
        else:
            m = re.compile(r"(?:[\s,]|然后|再|最后)+").match(s, pos)
            step = bool(m and re.search(r"[,然再最]", m.group()))
            pos = m.end() if m else pos
            for word, op in _OPS:
                if s.startswith(word, pos):
                    break
            else:
                return None
            if step and op in "*/" and any(o in ("+", "-") for o in out[1::2]):
                return None  # "100加20，再乘3" means (100+20)*3, not the written order
            out.append(op)
            pos += len(word)
    return out if len(out) >= 3 and len(out) % 2 == 1 else None


def evaluate(tokens: list) -> Fraction:
    terms = [tokens[0]]
    for op, value in zip(tokens[1::2], tokens[2::2]):
        if op == "*":
            terms[-1] *= value
        elif op == "/":
            terms[-1] /= value
        else:
            terms.append(value if op == "+" else -value)
    return sum(terms, Fraction(0))


def show(value: Fraction, commas: bool = False) -> str:
    text = f"{float(value):.6f}" if value.denominator != 1 else str(value.numerator)
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if commas:
        whole, dot, rest = text.partition(".")
        text = f"{int(whole):,}{dot}{rest}" if whole not in ("-0",) else text
    return text


# ------------------------------------------------------------------ match ---


def match(text: str) -> Intent | None:
    original = unicodedata.normalize("NFKC", text).strip()
    if not original or len(original) > 80 or "\n" in original:
        return None
    s = _simplified(original).lower()
    if len(s) != len(original):
        return None
    lead = _LEAD.match(s)
    start = lead.end() if lead else 0
    tail = _TAIL.search(s, start)
    end = tail.start() if tail else len(s)
    s, original = s[start:end], original[start:end]
    if not s:
        return None

    # clock
    if re.fullmatch(r"(?:现在|目前)?(?:是)?(?:几点(?:钟|了)*|什么时间|什么时候了)", s):
        return Intent("clock", {"what": "time"})
    if re.fullmatch(r"今天(?:是)?(?:几月)?(?:几号|几日|星期几|礼拜几|周几|什么日子|多少号)了?", s):
        return Intent("clock", {"what": "date"})

    # volume
    if re.fullmatch(r"(?:打开|开启)?静音", s) or re.fullmatch(r"(?:把)?(?:声音|音量)(?:关掉|关了|关闭|静音)", s):
        return Intent("volume", {"mute": True})
    if re.fullmatch(r"(?:取消|解除|关闭|关掉)静音", s):
        return Intent("volume", {"mute": False})
    m = re.fullmatch(r"(?:把)?(?:声音|音量)(?:调|开|弄|再|变)*(?:得|到)?(大|高|小|低)(?:一?点儿?|一?些)?", s) or \
        re.fullmatch(r"(?:调|开)?(大|高|小|低)(?:一?点儿?|一?些)?(?:声音|音量|声)", s)
    if m:
        return Intent("volume", {"step": 12 if m.group(1) in "大高" else -12})
    m = re.fullmatch(r"(?:把)?(?:声音|音量)(?:调|开|设|设置|改)*(?:到|成|为)\s*(?:(\d{1,3})\s*%?|百分之([一二两三四五六七八九十百]+))", s)
    if m:
        level = Fraction(int(m.group(1))) if m.group(1) else _chinese_number(m.group(2))
        return Intent("volume", {"level": int(level)}) if level is not None and level <= 100 else None

    # arithmetic
    m = _CALC_LEAD.match(s)
    body = s[m.end():]
    t = _CALC_TAIL.search(body)
    if m.group("cue") or t:
        tokens = _expression(body[:t.start()] if t else body)
        if tokens:
            return Intent("calc", {"tokens": tokens, "app": bool(m.group("app"))})

    # search
    m = re.fullmatch(r"(?:(?:在|用|打开|去)\s*([a-z0-9]+|谷歌|油管|b站)\s*(?:上面|上|里)?[\s,]*)?(?:搜索|搜寻|搜一下|搜一搜|搜)\s*[:\"“]?(.+?)[\"”]?", s)
    if m:
        site = m.group(1) or "google"
        browser = {"safari": "Safari", "chrome": "Google Chrome"}.get(site)
        base = SEARCH["google"] if browser else SEARCH.get(site)
        query = original[m.start(2):m.end(2)].strip()
        if not base or not query or _BIGGER.search(s[m.start(2):m.end(2)]):
            return None
        args = {"url": base + quote(query), "name": f"搜索「{query}」"}
        if browser:
            args["app"] = _app(browser)
        return Intent("open_url", args)

    # open / quit
    m = re.fullmatch(r"(?:打开|开启|启动|开一下|运行)\s*(.+)", s)
    if m:
        name = original[m.start(1):m.end(1)].strip()
        low = _key(name)
        folder = FOLDERS.get(re.sub(r"(?:文件夹|资料夹|目录)$", "", low))
        if folder and low != "图片":
            return Intent("open_folder", {"path": str(Path.home() / folder), "name": name})
        path = _app(name)
        if path:
            return Intent("open_app", {"path": path, "name": name})
        site = SITES.get(re.sub(r"(?:的)?(?:网站|官网|网页|首页)$", "", low))
        if site or _DOMAIN.match(low):
            return Intent("open_url", {"url": site or (low if "://" in low else "https://" + low), "name": name})
        return None
    m = re.fullmatch(r"(?:关闭|关掉|退出|结束)\s*(.+)", s) or re.fullmatch(r"把\s*(.+?)\s*(?:关闭|关掉|关了|退出)", s)
    if m:
        name = original[m.start(1):m.end(1)].strip()
        path = _app(name)
        if path and _key(Path(path).stem) not in NEVER_QUIT:
            return Intent("quit_app", {"path": path, "name": name})
    return None


# ---------------------------------------------------------------- execute ---


class Failed(Exception):
    """The shortcut did not work; the message is for the person."""


def _bundle_id(path: str) -> str:
    bundle = NSBundle.bundleWithPath_(path)
    return str(bundle.bundleIdentifier() or "") if bundle else ""


def _running(path: str) -> list:
    return [a for a in NSRunningApplication.runningApplicationsWithBundleIdentifier_(_bundle_id(path))
            if not a.isTerminated()]


def _front_pid() -> int:
    """The app that receives the keyboard now, asked fresh each time.

    (The topmost window is not reliable: a full-screen browser on a second display always
    lists first. NSWorkspace needs a run loop to stay up to date.)
    """
    front = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True).stdout.strip()
    info = subprocess.run(["lsappinfo", "info", "-only", "pid", front], capture_output=True, text=True).stdout
    m = re.search(r"=\s*(\d+)", info)
    return int(m.group(1)) if m else -1


def _texts(pid: int) -> list[str]:
    """Every text shown in an app's windows (used to read Calculator's display)."""
    def attr(element, name):
        err, value = AXUIElementCopyAttributeValue(element, name, None)
        return value if err == 0 else None

    found, queue = [], [AXUIElementCreateApplication(pid)]
    for _ in range(500):
        if not queue:
            break
        element = queue.pop(0)
        role = attr(element, "AXRole")
        if role == "AXStaticText":
            found.append(str(attr(element, "AXValue") or ""))
        if role != "AXMenuBar":
            queue.extend(attr(element, "AXChildren") or [])
    return found


def _on_display(pid: int, result: Fraction) -> bool:
    for text in _texts(pid):
        plain = re.sub(r"[^\d.\-]", "", text.replace("−", "-"))
        try:
            if abs(Fraction(plain) - result) <= max(abs(result), 1) / 10**6:
                return True
        except (ValueError, ZeroDivisionError):
            continue
    return False


def _to_front(path: str, nap, seconds: float = 6) -> bool:
    """Bring an app forward. `open` from a background program leaves it behind the current window."""
    def check() -> bool:
        pids = [a.processIdentifier() for a in _running(path)]
        if _front_pid() in pids:
            return True
        for pid in pids:
            AXUIElementSetAttributeValue(AXUIElementCreateApplication(pid), "AXFrontmost", True)
        return False

    return _until(check, seconds, nap)


def _until(check, seconds: float, nap) -> bool:
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() > deadline:
            return False
        nap(0.05)
    return True


def _open(*what: str) -> None:
    done = subprocess.run(["open", *what], capture_output=True, text=True)
    if done.returncode != 0:
        raise Failed("打不开：" + (done.stderr.strip().splitlines() or ["未知原因"])[-1])


def _volume() -> tuple[int | None, bool]:
    out = subprocess.run(["osascript", "-e", "set v to (get volume settings)", "-e",
                          "(output volume of v as text) & \",\" & (output muted of v as text)"],
                         capture_output=True, text=True).stdout.strip()
    level, _, muted = out.partition(",")
    return (int(level) if level.isdigit() else None), muted == "true"


def run(intent: Intent, act, nap) -> tuple[str, str]:
    """Do it. act(name, **input) performs one keyboard action. Returns (text to show, text to speak)."""
    a = intent.args
    match intent.kind:
        case "clock":
            now = datetime.now()
            if a["what"] == "time":
                text = f"现在 {now.hour} 点 {now.minute:02d} 分"
            else:
                text = f"今天是 {now.year} 年 {now.month} 月 {now.day} 日，星期{'一二三四五六日'[now.weekday()]}"
            return text, text
        case "open_app":
            _open("-a", a["path"])
            if not _until(lambda: _running(a["path"]), 8, nap):
                raise Failed(f"{a['name']} 没有打开")
            _to_front(a["path"], nap, 3)  # an app without a window still counts as open
            text = f"已打开{a['name']}"
            return text, text
        case "open_folder":
            _open(a["path"])
            return f"已打开{a['name']}", f"已打开{a['name']}"
        case "open_url":
            _open(*(["-a", a["app"]] if a.get("app") else []), a["url"])
            text = ("已" if a["name"].startswith("搜索") else "已打开 ") + a["name"]
            return text, text
        case "quit_app":
            running = _running(a["path"])
            if not running:
                return f"{a['name']}本来就没开", f"{a['name']}本来就没开"
            for _ in range(3):  # an app that is still starting up ignores the first request
                for app in _running(a["path"]):
                    app.terminate()  # same as Cmd+Q: the app still asks about unsaved work
                if _until(lambda: not _running(a["path"]), 1.5, nap):
                    break
            else:
                raise Failed(f"{a['name']}还没关，它可能在等你确认要不要保存")
            return f"已关闭{a['name']}", f"已关闭{a['name']}"
        case "volume":
            level, _ = _volume()
            if "mute" in a:
                command = f"set volume output muted {'true' if a['mute'] else 'false'}"
                text = "已静音" if a["mute"] else "已取消静音"
            else:
                if level is None:
                    raise Failed("现在的音频输出设备不能用电脑调音量")
                target = max(0, min(100, a["level"] if "level" in a else level + a["step"]))
                command = f"set volume output volume {target} without output muted"
                text = f"音量 {level} → {target}"
            subprocess.run(["osascript", "-e", command], capture_output=True)
            now, muted = _volume()
            if ("mute" in a and muted != a["mute"]) or ("mute" not in a and abs((now or 0) - target) > 3):
                raise Failed("音量没有改成功")
            return text, ""  # nothing to say out loud
        case "calc":
            tokens = a["tokens"]
            try:
                result = evaluate(tokens)
            except ZeroDivisionError:
                return "除数不能是 0", "除数不能是零"
            if a["app"]:
                path = _app("Calculator")
                if not path:
                    raise Failed("找不到计算器")
                _open("-a", path)

                def ready() -> bool:
                    return _front_pid() in {p.processIdentifier() for p in _running(path)}

                if not _to_front(path, nap):  # never type into whatever else is in front
                    raise Failed("计算器没有跑到最前面，所以没有输入")
                nap(0.3)
                act("key", text="Escape", repeat=2)
                act("type", text="".join(t if isinstance(t, str) else show(t) for t in tokens))
                if not ready():
                    raise Failed("输入时计算器被切走了，请再试一次")
                act("key", text="Return")
                if not _until(lambda: _on_display(_front_pid(), result), 2, nap):
                    raise Failed(f"我算的是 {show(result, True)}，但计算器上显示的不一样，请看一下")
            pretty = {"*": "×", "/": "÷", "+": "+", "-": "−"}
            line = " ".join(pretty[t] if isinstance(t, str) else show(t, True) for t in tokens)
            exact = show(result, True)
            sign = "=" if Fraction(exact.replace(",", "")) == result else "≈"
            return f"{line} {sign} {exact}", f"等于{show(result)}"
    raise Failed(f"unknown shortcut {intent.kind}")
