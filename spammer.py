#!/usr/bin/env python3
"""
keyspam - configurable key spamer for the WoW window (Windows 10/11 + macOS).

The key is configurable. GUI: click "set key", then press any key
(digits, letters, F1-F12, arrows, numpad, space, tab, enter, ...).
Console: --key NAME (e.g. --key 6, --key n, --key KP_6; --numpad is
the old shortcut for --key KP_6).

v6: Mac support, same mechanism as fishbot (pyobjc-framework-quartz):
  * window discovery via CGWindowListCopyWindowInfo (no permission)
  * real keypresses via CGEventPost to the HID tap (no permission,
    no hooks, no helpers)
  * POST mode via CGEventPostToPid: the key goes straight to WoW's
    pid, works even while it is in the background, zero focus changes
  * focus grabs via NSWorkspace activation
  FLASH = activate WoW -> press -> hand focus back (~150 ms settle per
  press, so keep the rate modest in this mode).
  POST  = zero tug: the key is posted to WoW's pid, no focus changes.
  HOLD  = only press while WoW is front.
On Mac: pip install pyobjc-framework-quartz (only dependency).
On Windows everything is as before: SendInput / PostMessage, stdlib
only, low-level input, jittered interval (55%-145% of base), 6-25 ms
down/up gap, 5 s ease-in ramp, no admin, no hooks, no DLLs.

Modes:
  GUI:        spammer            (or: python keyspam.py)
  console:    spammer --console [rate/s] [--key NAME]
              (--numpad, --postmsg = post, --hold, --force)
              Ctrl+C stops.

  Config (key, rate, mode flags) persists between runs at:
    macOS:   ~/Library/Application Support/keyspam/config.json
    Windows: %APPDATA%\\keyspam\\config.json
    Linux:   ~/.config/keyspam/config.json
"""

import json
import os
import random
import sys
import threading
import time
import tkinter as tk
import tkinter.ttk as ttk

IS_MAC = sys.platform == "darwin"

# owner names that identify the client (fishbot's WOW_APP_NAMES)
WOW_NAMES = {"wow", "world of warcraft"}


def is_wow_name(name):
    return (name or "").lower() in WOW_NAMES


def config_path():
    if IS_MAC:
        return os.path.expanduser(
            "~/Library/Application Support/keyspam/config.json")
    if sys.platform == "win32":
        return os.path.join(
            os.environ.get("APPDATA", os.path.expanduser("~")),
            "keyspam", "config.json")
    return os.path.join(os.path.expanduser("~"), ".config", "keyspam",
                       "config.json")


def load_config():
    try:
        with open(config_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    try:
        os.makedirs(os.path.dirname(config_path()), exist_ok=True)
        with open(config_path(), "w") as f:
            json.dump(cfg, f)
    except OSError:
        pass

# --------------------------------------------------------------------------
# key table: keysym -> (label, win_vk, mac_keycode, unicode_or_None)
# --------------------------------------------------------------------------

def _build_keytable():
    t = {}
    mac_digits = [29, 18, 19, 20, 21, 23, 43, 42, 41, 44]
    mac_numpad = [82, 83, 84, 85, 86, 87, 88, 89, 90, 91]
    for i in range(10):
        d = str(i)
        t[d] = (d, 0x30 + i, mac_digits[i], d)
        t["KP_" + d] = ("numpad " + d, 0x60 + i, mac_numpad[i], d)
    # a b c d e f g h i j k l m n o p q r s t u v w x y z
    mac_letters = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16,
                   17, 18, 19, 20, 21, 22, 23, 24, 25, 26]
    for i in range(26):
        ch = chr(ord("a") + i)
        t[ch] = (ch, 0x41 + i, mac_letters[i], ch)
    mac_f = [122, 120, 99, 119, 116, 114, 115, 118, 120, 121, 122, 123]
    for i in range(12):
        t["F%d" % (i + 1)] = ("F%d" % (i + 1), 0x70 + i, mac_f[i], None)
    t["space"] = ("space", 0x20, 49, " ")
    t["Tab"] = ("tab", 0x09, 48, None)
    t["Return"] = ("enter", 0x0D, 36, None)
    t["BackSpace"] = ("backspace", 0x08, 51, None)
    t["Delete"] = ("delete", 0x2E, 117, None)
    t["Escape"] = ("esc", 0x1B, 53, None)
    t["Up"] = ("up", 0x26, 126, None)
    t["Down"] = ("down", 0x28, 125, None)
    t["Left"] = ("left", 0x25, 123, None)
    t["Right"] = ("right", 0x27, 124, None)
    t["Home"] = ("home", 0x24, 115, None)
    t["End"] = ("end", 0x23, 119, None)
    t["Prior"] = ("page up", 0x21, 116, None)
    t["Next"] = ("page down", 0x22, 121, None)
    t["KP_Enter"] = ("numpad enter", 0x0D, 76, None)
    t["KP_Decimal"] = ("numpad .", 0x6E, 67, ".")
    return t


KEYTABLE = _build_keytable()

# --------------------------------------------------------------------------
# Windows backend (stdlib ctypes, as before)
# --------------------------------------------------------------------------

if not IS_MAC:
    import ctypes
    from ctypes.wintypes import BOOL, DWORD, HWND, LPARAM, WORD

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    # HWND is pointer-sized; default c_int restype/argtypes truncate on x64.
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p,
                                               ctypes.POINTER(DWORD)]
    user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                   ctypes.c_void_p, ctypes.c_ssize_t]
    user32.EnumWindows.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.GetCurrentThreadId.restype = DWORD

    VK_RETURN = 0x0D
    VK_MENU = 0x12

    WM_KEYDOWN = 0x0100
    WM_KEYUP = 0x0101
    WM_CHAR = 0x0102

    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002
    SW_RESTORE = 9

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", DWORD),
            ("time", DWORD),
            ("dwExtraInfo", ctypes.c_ssize_t),
        ]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", DWORD),
            ("dwFlags", DWORD),
            ("time", DWORD),
            ("dwExtraInfo", ctypes.c_ssize_t),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", DWORD),
            ("wParamL", ctypes.c_ubyte),
            ("wParamH", WORD),
        ]

    class _INPUT(ctypes.Structure):
        class _U(ctypes.Union):
            _fields_ = [
                ("ki", _KEYBDINPUT),
                ("mi", _MOUSEINPUT),
                ("hi", _HARDWAREINPUT),
            ]
        _fields_ = [("type", DWORD), ("u", _U)]

    def _send_key(vk, up):
        inp = _INPUT()
        inp.type = INPUT_KEYBOARD
        inp.u.ki = _KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if up else 0, 0, 0)
        return user32.SendInput(1, ctypes.byref(inp),
                               ctypes.sizeof(_INPUT)) == 1

    def tap(vk):
        _send_key(vk, up=False)
        time.sleep(0.012)
        _send_key(vk, up=True)

    def press(vk):
        if not _send_key(vk, up=False):
            return False
        time.sleep(random.uniform(0.006, 0.025))
        return _send_key(vk, up=True)

    def post_key(hwnd, vk):
        """Full synthetic keypress straight to the window thread:
        WM_KEYDOWN -> WM_CHAR -> WM_KEYUP. lParam: bit 0 = previous
        state, bit 16 = transition state, bits 24-31 = scan code, bit
        31 = previous state set on keyup. Zero focus changes."""
        l_down = (1 << 16) | 1
        l_up = (1 << 16) | (1 << 31)
        ok = user32.PostMessageW(hwnd, WM_KEYDOWN, vk, l_down)
        ok = ok and user32.PostMessageW(hwnd, WM_CHAR, vk, l_down)
        time.sleep(random.uniform(0.006, 0.025))
        ok = ok and user32.PostMessageW(hwnd, WM_KEYUP, vk, l_up)
        return bool(ok)

    def find_wow_windows():
        found = []

        @ctypes.WINFUNCTYPE(BOOL, HWND, LPARAM)
        def cb(hwnd, lparam):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0 and user32.IsWindowVisible(hwnd):
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value
                if "world of warcraft" in title.lower():
                    found.append((hwnd, title))
            return True

        user32.EnumWindows(cb, 0)
        games = [w for w in found if "battle.net" not in w[1].lower()]
        games.sort(key=lambda w: w[1] != "World of Warcraft")
        launchers = [w for w in found if w not in games]
        return games + launchers

    def to_front_win(hwnd):
        """Bring hwnd to front, least visible disturbance first.
        Ladder:
          1. plain SetForegroundWindow - succeeds when THIS process
             holds the input lock (user just clicked in our window).
          2. AttachThreadInput to the CURRENT FOREGROUND thread (the
             documented Win10/11 foreground-lock recipe) + retry.
          3. Alt-tap (one real Alt press into the current foreground)
             + retry - the proven last resort."""
        user32.ShowWindow(hwnd, SW_RESTORE)
        if user32.SetForegroundWindow(hwnd):
            return True
        fg = user32.GetForegroundWindow()
        if fg:
            fg_tid = user32.GetWindowThreadProcessId(fg, None)
            my_tid = kernel32.GetCurrentThreadId()
            if fg_tid and fg_tid != my_tid:
                if user32.AttachThreadInput(my_tid, fg_tid, True):
                    ok = bool(user32.SetForegroundWindow(hwnd))
                    user32.AttachThreadInput(my_tid, fg_tid, False)
                    if ok:
                        return True
        tap(VK_MENU)
        return bool(user32.SetForegroundWindow(hwnd))

    def find_target_windows():
        return find_wow_windows()

    def get_fg():
        return user32.GetForegroundWindow()

    def to_front(handle):
        return to_front_win(handle)

    def real_press(key, target=0):
        return press(key[1])

    def post_press(target, key):
        return post_key(target, key[1])

    def tap_key():
        tap(VK_RETURN)

    SETTLE = 0.02

# --------------------------------------------------------------------------
# macOS backend (pyobjc Quartz/AppKit, same mechanism as fishbot)
# --------------------------------------------------------------------------

if IS_MAC:
    try:
        import Quartz
        from AppKit import NSWorkspace
    except ImportError:
        raise SystemExit(
            "macOS: pyobjc is required. Install it with: "
            "pip install pyobjc-framework-quartz")

    _source = Quartz.CGEventSourceCreate(
        Quartz.kCGEventSourceStateHIDSystemState)

    def _fire(keycode, unicode_str, gap, pid=None):
        down = Quartz.CGEventCreateKeyboardEvent(_source, keycode, True)
        up = Quartz.CGEventCreateKeyboardEvent(_source, keycode, False)
        if unicode_str:
            Quartz.CGEventKeyboardSetUnicodeString(down, 1, unicode_str)
            Quartz.CGEventKeyboardSetUnicodeString(up, 1, unicode_str)
        if pid:
            # fishbot's trick: post straight to the app's pid, works
            # even while the app is in the background
            Quartz.CGEventPostToPid(pid, down)
            time.sleep(gap)
            Quartz.CGEventPostToPid(pid, up)
        else:
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
            time.sleep(gap)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
        return True

    def find_target_windows():
        # one entry per pid: the largest on-screen window (the game
        # itself, not the login/patcher chrome)
        infos = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionAll, Quartz.kCGNullWindowID)
        best = {}
        for w in infos:
            owner = w.get("kCGWindowOwnerName") or ""
            if not is_wow_name(owner):
                continue
            pid = int(w.get("kCGWindowOwnerPID") or 0)
            if not pid:
                continue
            b = w.get("kCGWindowBounds") or {}
            area = b.get("width", 0) * b.get("height", 0)
            title = w.get("kCGWindowName") or ""
            if w.get("kCGWindowIsOnscreen"):
                cur = best.get(pid)
                if cur is None or area > cur[1]:
                    best[pid] = (title or owner, area)
        out = [(pid, t) for pid, (t, _) in best.items()]
        out.sort(key=lambda w: w[1] != "World of Warcraft")
        return out

    def get_fg():
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        return int(app.processIdentifier()) if app else 0

    def to_front(handle):
        for app in NSWorkspace.sharedWorkspace().runningApplications():
            if app.processIdentifier() == handle:
                return bool(app.activateWithOptions_(1))
        return False

    def real_press(key, target=0):
        # pid post (fishbot's way): the key lands in WoW's process
        # directly, even while it is in the background - it can never
        # leak into the focused app (your terminal, etc)
        return _fire(key[2], key[3] or "", random.uniform(0.006, 0.025),
                    pid=target or None)

    def post_press(target, key):
        # posted straight to WoW's pid; no focus changes
        return _fire(key[2], key[3] or "", random.uniform(0.006, 0.025),
                    pid=target)

    def tap_key(target=0):
        _fire(36, "", 0.012, pid=target or None)  # Return, US layout

    SETTLE = 0.15


class Spammer:
    def __init__(self):
        self.enabled = False
        self.target = 0
        self.force = False
        self.hold = False
        self.postmsg = False
        self.rate = 5.0
        self.key = KEYTABLE["6"]
        self.keysym = "6"
        self.sent = 0
        self.skipped = 0
        self.flash_fails = 0
        self.post_fails = 0
        self.last_pre_fg = 0  # window flash handed focus back to

    def mode_name(self):
        if self.postmsg:
            if IS_MAC:
                return "POST (zero tug, goes to focused app)"
            return "POSTMSG (zero tug)"
        if self.hold:
            return "HOLD (wait for WoW front)"
        return "FLASH (%d ms per press)" % int(SETTLE * 1000)

    def run(self):
        ramp_until = None
        while True:
            if not self.enabled:
                ramp_until = None
                time.sleep(0.05)
                continue
            fg = get_fg()
            if self.postmsg and self.target:
                if post_press(self.target, self.key):
                    self.sent += 1
                else:
                    self.post_fails += 1
            elif fg == self.target or self.force:
                if real_press(self.key, self.target):
                    self.sent += 1
            elif self.hold:
                self.skipped += 1
                time.sleep(0.05)
                continue
            else:
                # flash: grab WoW, press, hand focus back at once
                pre = fg
                if to_front(self.target):
                    time.sleep(SETTLE)
                    if real_press(self.key, self.target):
                        self.sent += 1
                    if pre and pre != self.target:
                        to_front(pre)
                        self.last_pre_fg = pre
                else:
                    self.flash_fails += 1
                    # grab lost the API fight: fall back to a posted key
                    if post_press(self.target, self.key):
                        self.sent += 1
            if ramp_until is None:
                ramp_until = time.time() + 5.0
            base = 1.0 / max(self.rate, 0.1)
            mult = random.uniform(0.55, 1.45)
            if time.time() < ramp_until:
                mult *= 1.8
            time.sleep(base * mult)

    def restore_focus(self):
        if (self.last_pre_fg and self.last_pre_fg != self.target
                and get_fg() == self.target):
            to_front(self.last_pre_fg)
        self.last_pre_fg = 0


FONT = "Helvetica Neue" if IS_MAC else "Segoe UI"
BG = "#131418"
CARD = "#1d1f26"
EDGE = "#2a2d36"
FG = "#e9ebf1"
DIM = "#8a8f9c"
ACCENT = "#ff9f45"
ACCENT_HOVER = "#ffb066"
OFFBG = "#333742"
OFFBG_HOVER = "#3d414e"
ONBG = "#3ecf7e"
ONBG_HOVER = "#5ad695"
ONFG = "#10131a"


def _rrect(c, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r,
           x2, y2, x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r,
           x1, y1]
    return c.create_polygon(pts, smooth=True, **kw)


class FlatButton(tk.Canvas):
    """Flat rounded button drawn on a card."""

    def __init__(self, master, text, command, w=88, h=30, bg=OFFBG,
                 fg=FG, size=12, bold=False):
        super().__init__(master, width=w, height=h, bg=CARD,
                          highlightthickness=0)
        self.command = command
        self.w = w
        self.h = h
        self.bg = bg
        self.fg = fg
        self.size = size
        self.bold = bold
        self.text = text
        self._draw()
        self.bind("<Button-1>", lambda e: self.command())

    def _draw(self):
        self.delete("all")
        _rrect(self, 1, 1, self.w - 1, self.h - 1, 8,
               fill=self.bg, outline="")
        self.create_text(self.w / 2, self.h / 2 + 1, text=self.text,
                         fill=self.fg, font=(FONT, self.size,
                                             "bold" if self.bold else ""))

    def set(self, text, bg=None, fg=None):
        self.text = text
        if bg is not None:
            self.bg = bg
        if fg is not None:
            self.fg = fg
        self._draw()


class App:
    M = 14  # side margin

    def __init__(self, root):
        self.root = root
        self.sp = Spammer()
        self._constructed = False
        self._last_cfg = None
        threading.Thread(target=self.sp.run, daemon=True).start()

        W, H = 440, 392
        root.title("keyspam")
        root.geometry("%dx%d" % (W, H))
        root.configure(bg=BG)
        root.attributes("-topmost", True)

        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TCombobox", fieldbackground=CARD,
                        background=EDGE, foreground=FG, arrowcolor=FG,
                        bordercolor=EDGE, lightcolor=EDGE, darkcolor=EDGE,
                        relief="flat", padding=4)
        style.map("TCombobox", fieldbackground=[("readonly", CARD)],
                  background=[("readonly", EDGE)])
        style.configure("TScale", background=CARD,
                        troughcolor=OFFBG, slidercolor=ACCENT,
                        lightcolor=OFFBG, darkcolor=OFFBG, borderwidth=0)
        style.configure("Opt.TCheckbutton", background=CARD, foreground=FG,
                        checkcolor=OFFBG, indicatorcolor=OFFBG)
        style.map("Opt.TCheckbutton",
                  checkcolor=[("selected", ACCENT)],
                  indicatorcolor=[("selected", ACCENT)])

        self.c = tk.Canvas(root, width=W, height=H, bg=BG,
                           highlightthickness=0)
        self.c.pack(fill="both", expand=True)

        # header
        self.c.create_text(self.M, 24, anchor="w", text="KEYSPAM",
                           fill=FG, font=(FONT, 15, "bold"))
        self.c.create_text(W - self.M, 24, anchor="e", text="key spamer",
                           fill=DIM, font=(FONT, 11))
        self.dot = self.c.create_oval(W - self.M - 118, 17, W - self.M - 106,
                                      29, fill=DIM, outline="")

        CW = W - 2 * self.M
        x = self.M

        # card: target
        y = 42
        self._card(x, y, CW, 42)
        self.c.create_text(x + 14, y + 21, anchor="w", text="TARGET",
                           fill=DIM, font=(FONT, 10, "bold"))
        self.winvar = tk.StringVar()
        self.winbox = ttk.Combobox(self.c, textvariable=self.winvar,
                                   state="readonly",
                                   style="TCombobox", width=22)
        self.c.create_window(x + 84, y + 21, anchor="w", window=self.winbox)
        self.btn_refresh = FlatButton(self.c, "refresh", self.refresh_windows,
                                     w=66, h=28)
        self.c.create_window(x + CW - 44, y + 21, anchor="center",
                             window=self.btn_refresh)

        # card: key
        y = 92
        self._card(x, y, CW, 54)
        self.c.create_text(x + 14, y + 14, anchor="w", text="KEY",
                           fill=DIM, font=(FONT, 10, "bold"))
        self.keylabel = self.c.create_text(x + 30, y + 34, anchor="w",
                                           text="6", fill=ACCENT,
                                           font=(FONT, 18, "bold"))
        self.btn_setkey = FlatButton(self.c, "set key", self.on_set_key,
                                    w=80, h=28)
        self.c.create_window(x + CW - 158, y + 27, anchor="center",
                             window=self.btn_setkey)
        self.btn_test = FlatButton(self.c, "test", self.on_test, w=66, h=28)
        self.c.create_window(x + CW - 44, y + 27, anchor="center",
                             window=self.btn_test)

        # card: rate
        y = 154
        self._card(x, y, CW, 42)
        self.c.create_text(x + 14, y + 21, anchor="w", text="RATE",
                           fill=DIM, font=(FONT, 10, "bold"))
        self.ratevar = tk.DoubleVar(value=5.0)
        self.slider = ttk.Scale(self.c, from_=1, to=15,
                               variable=self.ratevar,
                               command=self.on_rate, style="TScale")
        self.c.create_window(x + 84, y + 21, anchor="w", window=self.slider)
        self.ratelabel = self.c.create_text(x + CW - 24, y + 21,
                                            anchor="e", text="5",
                                            fill=FG,
                                            font=(FONT, 13, "bold"))
        self.slider.set(5.0)

        # card: options
        y = 204
        self._card(x, y, CW, 96)
        self.postvar = tk.BooleanVar(value=False)
        self.holdvar = tk.BooleanVar(value=False)
        self.forcevar = tk.BooleanVar(value=False)
        self.chatvar = tk.BooleanVar(value=False)
        posttext = ("POST: zero tug, key posted to WoW's pid"
                    if IS_MAC else
                    "POSTMSG: zero tug, experimental")
        opts = [
            (posttext, self.postvar, self.on_post),
            ("HOLD: only press while WoW is front", self.holdvar,
             self.on_hold),
            ("FORCE: press anyway, no grabs", self.forcevar, self.on_force),
            ("CHAT: open chat line first", self.chatvar, None),
        ]
        for i, (text, var, cmd) in enumerate(opts):
            cb = ttk.Checkbutton(self.c, text=text, variable=var,
                                 style="Opt.TCheckbutton",
                                 command=cmd)
            self.c.create_window(x + 24, y + 14 + i * 22, anchor="w",
                                 window=cb)

        # big toggle
        y = 310
        self.toggle = FlatButton(self.c, "OFF  -  click to spam",
                                self.on_toggle, w=CW, h=46, bg=OFFBG,
                                size=14, bold=True)
        self.c.create_window(x + CW // 2, y + 23, anchor="center",
                             window=self.toggle)

        # status
        self.status = self.c.create_text(self.M + 4, 374, anchor="w",
                                         text="starting", fill=DIM,
                                         font=(FONT, 11))

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._apply_saved()
        self._constructed = True
        self.refresh_windows()
        root.after(200, self.tick)

    def _apply_saved(self):
        cfg = load_config()
        if not cfg:
            return
        ks = cfg.get("key")
        if ks in KEYTABLE:
            self.sp.key = KEYTABLE[ks]
            self.sp.keysym = ks
            self.c.itemconfigure(self.keylabel, text=KEYTABLE[ks][0])
        rate = cfg.get("rate")
        if isinstance(rate, (int, float)) and 1 <= rate <= 15:
            self.sp.rate = float(rate)
            self.ratevar.set(rate)
            self.slider.set(rate)
            self.c.itemconfigure(self.ratelabel, text=str(int(rate)))
        self.postvar.set(bool(cfg.get("post", False)))
        self.holdvar.set(bool(cfg.get("hold", False)))
        self.forcevar.set(bool(cfg.get("force", False)))
        self.chatvar.set(bool(cfg.get("chat", False)))
        self.sp.postmsg = bool(cfg.get("post", False))
        self.sp.hold = bool(cfg.get("hold", False))
        self.sp.force = bool(cfg.get("force", False))
        self.c.itemconfigure(self.status,
                            text="restored last config from "
                            + config_path())

    def save_cfg(self):
        # slider's command fires during __init__ before _apply_saved;
        # then only remember (writing would clobber the file the
        # restore just read). Also, the checkbox vars may not exist
        # yet, so default them.
        def _b(name):
            v = getattr(self, name, None)
            return bool(v.get()) if v is not None else False
        cfg = {
            "key": self.sp.keysym,
            "rate": round(self.sp.rate, 2),
            "post": _b("postvar"),
            "hold": _b("holdvar"),
            "force": _b("forcevar"),
            "chat": _b("chatvar"),
        }
        if not self._constructed:
            self._last_cfg = cfg
            return
        if cfg != getattr(self, "_last_cfg", None):
            self._last_cfg = cfg
            save_config(cfg)

    def _card(self, x, y, w, h):
        _rrect(self.c, x, y, x + w, y + h, 10, fill=CARD, outline=EDGE)

    def refresh_windows(self):
        self.wins = find_target_windows()
        self.winbox["values"] = [t for _, t in self.wins]
        if self.wins:
            self.winbox.current(0)
        self.update_status()

    def on_rate(self, _):
        # the slider's command also fires during __init__ construction
        if not hasattr(self, "ratelabel"):
            return
        try:
            self.sp.rate = float(self.ratevar.get())
        except tk.TclError:
            pass
        self.c.itemconfigure(self.ratelabel,
                            text=str(int(self.sp.rate)))
        self.save_cfg()

    def on_set_key(self):
        self.root.bind_all("<Key>", self._capture_key, add="+")
        self.c.itemconfigure(self.status, text="press any key now...")

    def _capture_key(self, event):
        ks = event.keysym
        # modifier-only presses (Shift_L etc.) are not in the table;
        # just keep waiting
        if ks not in KEYTABLE:
            return
        self.root.unbind_all("<Key>")
        self.sp.key = KEYTABLE[ks]
        self.sp.keysym = ks
        self.c.itemconfigure(self.keylabel, text=self.sp.key[0])
        self.save_cfg()
        self.c.itemconfigure(self.status,
                            text="key set to %s" % self.sp.key[0])

    def on_post(self):
        self.sp.postmsg = bool(self.postvar.get())
        self.save_cfg()

    def on_hold(self):
        self.sp.hold = bool(self.holdvar.get())
        self.save_cfg()

    def on_force(self):
        self.sp.force = bool(self.forcevar.get())
        self.save_cfg()

    def on_test(self):
        # one end-to-end press at the target, least disturbance possible
        if not self.wins:
            self.refresh_windows()
        if not self.wins:
            self.c.itemconfigure(self.status,
                                text="no WoW window found - press refresh")
            return
        idx = self.winbox.current()
        if idx < 0 or idx >= len(self.wins):
            idx = 0
        tgt = self.wins[idx][0]
        if self.sp.postmsg:
            ok = post_press(tgt, self.sp.key)
            self.c.itemconfigure(
                self.status,
                text=("POST test delivered - check if the macro fired. "
                     "If not: uncheck POST" if ok else
                     "POST test FAILED"))
        else:
            pre = get_fg()
            if pre != tgt:
                to_front(tgt)
                time.sleep(SETTLE)
            real_press(self.sp.key)
            if pre != tgt and pre:
                to_front(pre)
            self.c.itemconfigure(
                self.status,
                text="test press sent (WoW fronted, focus returned)")

    def on_toggle(self):
        if self.sp.enabled:
            self.sp.enabled = False
            self.sp.restore_focus()
            self.toggle.set("OFF  -  click to spam", bg=OFFBG)
            self.c.itemconfigure(self.dot, fill=DIM)
        else:
            if not self.wins:
                self.refresh_windows()
            if not self.wins:
                self.c.itemconfigure(
                    self.status,
                    text="no WoW window found - launch the game, "
                        "press refresh")
                return
            idx = self.winbox.current()
            if idx < 0 or idx >= len(self.wins):
                idx = 0
            self.sp.target = self.wins[idx][0]
            if self.chatvar.get() and not self.sp.postmsg:
                pre = get_fg()
                if pre != self.sp.target:
                    to_front(self.sp.target)
                    time.sleep(SETTLE)
                tap_key(self.sp.target)
                if pre and pre != self.sp.target:
                    to_front(pre)
            self.sp.enabled = True
            self.toggle.set("ON  -  spamming  (click to stop)", bg=ONBG,
                           fg=ONFG)
            self.c.itemconfigure(self.dot, fill=ONBG)
        self.update_status()

    def on_close(self):
        self.sp.enabled = False
        self.sp.restore_focus()
        self.save_cfg()
        self.root.destroy()

    def update_status(self):
        if self.sp.enabled:
            msg = self.sp.mode_name() + "  -  " + str(self.sp.sent) + " sent"
            if self.sp.postmsg:
                if self.sp.post_fails:
                    msg += "  -  post FAILS x" + str(self.sp.post_fails)
                else:
                    msg += ("  -  is the macro firing? if not, uncheck "
                            "POST")
            elif self.sp.hold and get_fg() != self.sp.target:
                msg += "  -  HOLDING (WoW not front)"
            elif self.sp.flash_fails:
                msg += "  -  grab fails x" + str(self.sp.flash_fails)
            self.c.itemconfigure(self.status, text=msg)
        elif self.wins:
            idx = self.winbox.current()
            if idx < 0 or idx >= len(self.wins):
                idx = 0
            self.c.itemconfigure(self.status,
                                text="ready  -  targeting: "
                                + self.wins[idx][1])
        else:
            self.c.itemconfigure(self.status,
                                text="no WoW window found - press refresh")

    def tick(self):
        self.update_status()
        self.root.after(200, self.tick)



def console_mode(args):
    cfg = load_config()
    rate = 5.0
    key_name = cfg.get("key") or "6"
    if key_name not in KEYTABLE:
        key_name = "6"
    postmsg = hold = force = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--numpad":
            key_name = "KP_6"
        elif a == "--key":
            i += 1
            key_name = args[i]
        elif a == "--postmsg":
            postmsg = True
        elif a == "--hold":
            hold = True
        elif a == "--force":
            force = True
        elif a.replace(".", "", 1).isdigit():
            rate = float(a)
        i += 1
    if key_name not in KEYTABLE:
        print("unknown key '%s'. Available: %s"
              % (key_name, ", ".join(sorted(KEYTABLE))))
        return
    # persist explicit console choices so the GUI starts with them
    merged = dict(cfg)
    merged["key"] = key_name
    merged["rate"] = round(rate, 2)
    save_config(merged)
    target = 0
    if not force:
        wins = find_target_windows()
        if not wins:
            print("no WoW window found - launch the game first.")
            return
        target = wins[0][0]
        print("targeting '" + wins[0][1] + "'")
    mode = ("post (zero tug)" if postmsg
            else "hold (front-only)" if hold
            else "flash (grab-press-return per press)")
    print("spaming %s at ~%s presses/s (jittered), mode: %s. "
          "Ctrl+C to stop." % (key_name, rate, mode))
    sent = 0
    ramp_until = time.time() + 5.0
    last_pre = 0
    try:
        while True:
            fg = get_fg()
            if postmsg and target:
                if post_press(target, KEYTABLE[key_name]):
                    sent += 1
            elif fg == target or force:
                if real_press(KEYTABLE[key_name]):
                    sent += 1
            elif hold:
                time.sleep(0.05)
            else:
                pre = fg
                if to_front(target):
                    time.sleep(SETTLE)
                    if real_press(KEYTABLE[key_name]):
                        sent += 1
                    if pre and pre != target:
                        to_front(pre)
                        last_pre = pre
            base = 1.0 / max(rate, 0.1)
            mult = random.uniform(0.55, 1.45)
            if time.time() < ramp_until:
                mult *= 1.8
            time.sleep(base * mult)
    except KeyboardInterrupt:
        if target and last_pre and get_fg() == target:
            to_front(last_pre)
        print("stopped, %s presses sent." % sent)


def main() -> None:
    if "--console" in sys.argv:
        console_mode([a for a in sys.argv[1:] if a != "--console"])
    else:
        root = tk.Tk()
        App(root)
        root.mainloop()


if __name__ == "__main__":
    main()
