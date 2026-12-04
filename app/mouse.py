"""在游戏画面里点鼠标。

游戏是整窗自绘的，画面里没有任何可点的子控件 —— 「土地公」「宝象国」「确定」
全都只是像素，只能按屏幕坐标点下去。坐标来源是 OCR 在截图里找到的文字框，
而截图是「窗口矩形」的 1:1 拷贝，所以：

    屏幕坐标 = 窗口左上角 + 截图坐标

移动和点击都走 SendInput 真实事件（游戏读的是系统输入队列，PostMessage 那种
合成消息它不认），点完把光标挪回原处，尽量不干扰正在用电脑的人。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import time

from . import vision
from .keypress import _INPUT, _MOUSEINPUT, _user32, force_foreground

INPUT_MOUSE = 0

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_ABSOLUTE = 0x8000

# GetSystemMetrics：虚拟屏幕范围（多显示器时原点是负数）
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

BUTTONS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
}

_user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
_user32.SetCursorPos.restype = w.BOOL
_user32.GetCursorPos.argtypes = [ctypes.POINTER(w.POINT)]
_user32.GetCursorPos.restype = w.BOOL
_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetSystemMetrics.restype = ctypes.c_int
_user32.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
_user32.IsWindow.argtypes = [w.HWND]
_user32.IsWindow.restype = w.BOOL
_user32.WindowFromPoint.argtypes = [w.POINT]
_user32.WindowFromPoint.restype = w.HWND
_user32.GetAncestor.argtypes = [w.HWND, w.UINT]
_user32.GetAncestor.restype = w.HWND

GA_ROOT = 2


def _send_mouse(flags: int, dx: int = 0, dy: int = 0) -> None:
    item = _INPUT(type=INPUT_MOUSE)
    item.mi = _MOUSEINPUT(
        dx=dx, dy=dy, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=None
    )
    _user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(_INPUT))


def _move_to(sx: int, sy: int) -> None:
    """绝对移动。

    先用 SendInput 发一次（游戏若读原始输入，认的是这个），再用 SetCursorPos
    把像素落点校准到精确位置（SendInput 的绝对坐标按 65535 归一化，有小误差）。
    """
    vx = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = max(1, _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = max(1, _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    ax = int(round((sx - vx) * 65535 / max(1, vw - 1)))
    ay = int(round((sy - vy) * 65535 / max(1, vh - 1)))
    _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, ax, ay)
    _user32.SetCursorPos(int(sx), int(sy))


def to_screen(hwnd: int, cap_w: int, cap_h: int, x: float, y: float) -> tuple[int, int]:
    """截图坐标 → 屏幕坐标。

    抓图是按 GetWindowRect 的尺寸拿的，所以正常情况下直接加窗口原点；
    万一系统把图缩放过（某些 DPI 组合下会），按比例折算回来。
    """
    rect = w.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    win_w = max(1, rect.right - rect.left)
    win_h = max(1, rect.bottom - rect.top)
    sx = rect.left + x * win_w / max(1, cap_w)
    sy = rect.top + y * win_h / max(1, cap_h)
    return int(round(sx)), int(round(sy))


def cursor_pos() -> tuple[int, int]:
    point = w.POINT()
    _user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def move_cursor(x: int, y: int) -> None:
    _user32.SetCursorPos(int(x), int(y))


def park(hwnd: int) -> None:
    """把光标挪到画面上方中间的空处。

    点完 NPC / 菜单项后光标就停在原地，指针图案正好压住要 OCR 的那行字：
    右键土地公后「碗子山黄金塔」被手形光标盖住，整块菜单就认不出来；点完菜单项
    后「确定」被盖住，只能认到半个「确」。挪开再截图才认得到。

    但不能挪到窗口外 —— 游戏弹窗在鼠标离开窗口时会自己收起来。
    位置按窗口比例算（宽 50%、高 12%），和截图尺寸无关。
    """
    if not _user32.IsWindow(hwnd):
        return
    rect = w.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    win_w = max(1, rect.right - rect.left)
    win_h = max(1, rect.bottom - rect.top)
    _user32.SetCursorPos(
        int(rect.left + win_w * 0.5), int(rect.top + win_h * 0.12)
    )


def click(
    hwnd: int,
    cap_w: int,
    cap_h: int,
    x: float,
    y: float,
    button: str = "left",
    restore: bool = True,
) -> tuple[bool, str]:
    """在截图坐标 (x, y) 处点一下。

    返回 (是否成功, 说明)。窗口切不到前台就放弃 —— 这时候点下去会点到别的
    程序上，宁可不做。

    restore=False 时点完把光标**留在原地**。连点几步的流程要这么用：很多游戏
    的弹窗在鼠标移出窗口时会自己收起，点完立刻把光标挪回去等于刚打开就关掉。
    """
    if button not in BUTTONS:
        return False, f"不认识的鼠标键：{button}"
    if not _user32.IsWindow(hwnd):
        return False, "游戏窗口已经关闭了"
    if not force_foreground(hwnd):
        return False, "游戏窗口切不到前台，为避免乱点已停下"

    sx, sy = to_screen(hwnd, cap_w, cap_h, x, y)

    # 那个点上最上层的窗口必须就是游戏窗口。被别的窗口（比如本程序自己置顶了）
    # 压着的时候点下去会点到别人身上，宁可不做。
    under = _user32.WindowFromPoint(w.POINT(sx, sy))
    root = _user32.GetAncestor(under, GA_ROOT) if under else 0
    if root != hwnd:
        return False, (
            f"目标位置 ({sx}, {sy}) 被其他窗口挡住了 —— 请把盖住游戏窗口的程序"
            f"（包括本程序）最小化后重试"
        )

    spot = cursor_pos()
    down, up = BUTTONS[button]

    try:
        _move_to(sx, sy)
        time.sleep(0.05)
        _send_mouse(down)
        time.sleep(0.06)
        _send_mouse(up)
        time.sleep(0.05)
    finally:
        if restore:
            _user32.SetCursorPos(spot[0], spot[1])
    return True, f"{'右键' if button == 'right' else '左键'} ({sx}, {sy})"


__all__ = ["click", "to_screen", "cursor_pos", "move_cursor", "park", "BUTTONS"]
