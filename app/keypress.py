"""往游戏窗口里发按键。

游戏客户端读的是真实键盘状态（DirectInput），给窗口 `PostMessage(WM_KEYDOWN)`
通常没反应，所以这里走 `SendInput` 发真实的键盘事件 —— 前提是窗口在前台，
发送前先把它切到最前。

键名支持：单字母 `A`、数字 `1`、`F1`~`F12`，以及 SPACE / ENTER / ESC / TAB /
方向键 / HOME / END / PAGEUP / PAGEDOWN / INSERT / DELETE 等，
大小写和空格都不敏感（`space`、`Space`、`SPACE` 都行）。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import time

from . import vision

_user32 = ctypes.WinDLL("user32", use_last_error=True)

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101

# 具名键 → 虚拟键码（VK）
NAMED_KEYS: dict[str, int] = {
    "BACKSPACE": 0x08, "TAB": 0x09, "ENTER": 0x0D, "RETURN": 0x0D,
    "SHIFT": 0x10, "CTRL": 0x11, "CONTROL": 0x11, "ALT": 0x12,
    "CAPSLOCK": 0x14, "ESC": 0x1B, "ESCAPE": 0x1B, "SPACE": 0x20,
    "PAGEUP": 0x21, "PGUP": 0x21, "PAGEDOWN": 0x22, "PGDN": 0x22,
    "END": 0x23, "HOME": 0x24,
    "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28,
    "INSERT": 0x2D, "DELETE": 0x2E, "DEL": 0x2E,
    "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, "\\": 0xDC,
    ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF,
}
for _i in range(1, 13):
    NAMED_KEYS[f"F{_i}"] = 0x6F + _i  # F1 = 0x70 … F12 = 0x7B


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD),
        ("dwFlags", w.DWORD), ("time", w.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD),
        ("time", w.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", w.DWORD), ("wParamL", w.WORD), ("wParamH", w.WORD)]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT),
        ]

    _anonymous_ = ("u",)
    _fields_ = [("type", w.DWORD), ("u", _U)]


_user32.SendInput.argtypes = [w.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
_user32.SendInput.restype = w.UINT
_user32.MapVirtualKeyW.argtypes = [w.UINT, w.UINT]
_user32.MapVirtualKeyW.restype = w.UINT
_user32.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
_user32.PostMessageW.restype = w.BOOL
_user32.BringWindowToTop.argtypes = [w.HWND]
_user32.BringWindowToTop.restype = w.BOOL
_user32.SwitchToThisWindow.argtypes = [w.HWND, w.BOOL]
_user32.SwitchToThisWindow.restype = None
_user32.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
_user32.WindowFromPoint.argtypes = [w.POINT]
_user32.WindowFromPoint.restype = w.HWND
_user32.GetAncestor.argtypes = [w.HWND, w.UINT]
_user32.GetAncestor.restype = w.HWND

GA_ROOT = 2


def parse_key(name: str) -> int | None:
    """把「A」「space」「F5」这类写法转成虚拟键码，认不出返回 None。"""
    text = (name or "").strip().upper()
    if not text:
        return None
    if len(text) == 1:
        char = text
        if "A" <= char <= "Z" or "0" <= char <= "9":
            return ord(char)
        return NAMED_KEYS.get(char)
    return NAMED_KEYS.get(text)


def describe_key(name: str) -> str:
    """界面上显示的键名（认不出就返回原文）。"""
    text = (name or "").strip()
    if len(text) == 1:
        return text.upper()
    return text.upper() if text.upper() in NAMED_KEYS else text


def _send_events(vk: int, up: bool) -> None:
    flags = KEYEVENTF_KEYUP if up else 0
    scan = _user32.MapVirtualKeyW(vk, 0)
    item = _INPUT(type=INPUT_KEYBOARD)
    item.ki = _KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0,
                          dwExtraInfo=None)
    _user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(_INPUT))


VK_MENU = 0x12  # Alt


def force_foreground(hwnd: int, tries: int = 3) -> bool:
    """把窗口硬切到前台。

    `SetForegroundWindow` 有前台锁：后台进程直接调用会被系统拒绝（窗口只是闪一下
    任务栏按钮）。所以按可靠程度依次试：常规激活 → `SwitchToThisWindow`
    （不受前台锁限制）→ 先敲一下 Alt 让系统认为输入来自本进程，再切。
    """
    if _user32.GetForegroundWindow() == hwnd:
        return True

    for _ in range(tries):
        vision.bring_to_front(hwnd)
        _user32.BringWindowToTop(hwnd)
        time.sleep(0.1)
        if _user32.GetForegroundWindow() == hwnd:
            return True

        _user32.SwitchToThisWindow(hwnd, True)
        time.sleep(0.1)
        if _user32.GetForegroundWindow() == hwnd:
            return True

        # 最后手段：发一次 Alt 按键，系统会把「最后输入」算到本进程头上，
        # 前台锁随之解除。游戏一般不响应单独一下 Alt，副作用小。
        _send_events(VK_MENU, up=False)
        _send_events(VK_MENU, up=True)
        time.sleep(0.1)
        _user32.SetForegroundWindow(hwnd)
        time.sleep(0.1)
        if _user32.GetForegroundWindow() == hwnd:
            return True

    return _user32.GetForegroundWindow() == hwnd


def on_top_of_screen(hwnd: int) -> bool:
    """游戏窗口这一块屏幕上露出来的到底是不是它自己。

    抢到前台（有焦点）不等于看得见：本程序或别的窗口如果带「总在最前」属性，
    它照样会盖在游戏上面，这时候截图抓到的是**别人的画面**，OCR 认出来的字
    也是别人的（实测抓到了自己的聊天窗口，然后拿那些字去点，必然点空）。
    """
    if not _user32.IsWindow(hwnd):
        return False
    rect = w.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    probes = (
        ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2),
        (rect.left + (rect.right - rect.left) // 4, rect.top + (rect.bottom - rect.top) // 4),
        (rect.left + (rect.right - rect.left) * 3 // 4, rect.top + (rect.bottom - rect.top) // 4),
    )
    for x, y in probes:
        under = _user32.WindowFromPoint(w.POINT(x, y))
        root = _user32.GetAncestor(under, GA_ROOT) if under else 0
        if root != hwnd:
            return False
    return True


DIRECTION_KEYS = ("LEFT", "RIGHT", "UP", "DOWN")


def release_keys(keys: tuple[str, ...] = DIRECTION_KEYS) -> None:
    """补发一遍「抬起」事件。

    走位被中途打断、或者窗口在按键期间丢了前台，方向键可能还压在系统眼里，
    角色就会一直朝那个方向跑（实测跑出去一百多格）。补一遍 KEYUP 把它抬起来。
    """
    for name in keys:
        vk = parse_key(name)
        if vk is not None:
            _send_events(vk, up=True)


def send_key(hwnd: int, key: str, hold: float = 0.06) -> tuple[bool, str]:
    """激活窗口并敲一下这个键。

    返回 (是否成功, 说明)。窗口能切到前台就走真实键盘事件（游戏才认），
    切不到前台才退回 PostMessage（部分窗口程序认这个）。
    """
    vk = parse_key(key)
    if vk is None:
        return False, f"认不出这个键：{key}"
    if not _user32.IsWindow(hwnd):
        return False, "游戏窗口已经关闭了"

    vision.restore_window(hwnd)
    time.sleep(0.18)

    if force_foreground(hwnd):
        _send_events(vk, up=False)
        time.sleep(max(0.02, hold))
        _send_events(vk, up=True)
        return True, "真实键盘事件"

    # 切不到前台（被别的窗口抢焦点 / 权限限制），只能发窗口消息
    _user32.PostMessageW(hwnd, WM_KEYDOWN, vk, 0)
    time.sleep(max(0.02, hold))
    _user32.PostMessageW(hwnd, WM_KEYUP, vk, 0)
    return True, "窗口消息（窗口没能切到前台，游戏可能不认）"
