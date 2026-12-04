"""窗口自动化：定位草球伴侣主窗口的「显示/隐藏」「停止/开始」按钮，并模拟点击。

草球伴侣是 VB6 程序，主窗口类名为 ThunderRT6FormDC，按钮为
ThunderRT6CommandButton。同一个窗口里存在多个文字为「显示」的按钮
（其余在屏幕外的隐藏面板上），因此必须按位置筛选。

两个按钮都是**开关**，按钮上的文字就是当前状态的反面：

    显示 / 隐藏    —— 写着「显示」= 窗口藏着（点了会露出来），写着「隐藏」= 窗口露着
    停止 / 开始    —— 写着「停止」= 正在挂机（点了会停），写着「开始」= 已经停了

所以点之前必须先读文字，点错了就是反效果（把窗口藏起来 / 又开起挂机）。

点击用窗口消息（BM_CLICK），不移动鼠标、不抢焦点，窗口被遮挡也能点。
另外负责从面板顶部的角色选择框里读出角色名（自动化.py → read_character_name）。

⚠️ 必须管理员权限运行：草球伴侣和游戏客户端都是以管理员身份启动的，
Windows 的 UIPI 会静默丢弃低权限进程发往高权限窗口的消息——BM_CLICK 会
"发送成功"但对方根本收不到，表现就是点了完全没反应。
"""

from __future__ import annotations

import ctypes
import re
from ctypes import wintypes as w
from dataclasses import dataclass

from . import scanner

_user32 = ctypes.WinDLL("user32", use_last_error=True)

EnumProc = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
BM_CLICK = 0x00F5

TOGGLE_TEXTS = ("显示", "隐藏", "显示/隐藏")
# 「停止挂机」按钮：写着「停止」= 在挂机，写着「开始」= 已经停了
STOP_TEXTS = ("停止", "开始", "停止挂机", "开始挂机")

_user32.GetWindowTextLengthW.argtypes = [w.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int
_user32.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
_user32.GetClassNameW.restype = ctypes.c_int
_user32.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
_user32.GetWindowRect.restype = w.BOOL
_user32.IsWindowVisible.argtypes = [w.HWND]
_user32.IsWindowVisible.restype = w.BOOL
_user32.IsWindow.argtypes = [w.HWND]
_user32.IsWindow.restype = w.BOOL
_user32.SendMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
_user32.SendMessageW.restype = w.LPARAM
_user32.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
_user32.GetWindowThreadProcessId.restype = w.DWORD

# 单独绑定一个「可以传缓冲区指针」的发消息函数，用于 WM_GETTEXT 跨进程取文字。
# 用 SendMessageTimeout 而不是 SendMessage：万一某个面板卡死，最多等 150ms 就返回，
# 不会把监控线程永久挂住。
_send_msg = ctypes.WinDLL("user32", use_last_error=True).SendMessageTimeoutW
_send_msg.argtypes = [w.HWND, w.UINT, w.WPARAM, ctypes.c_void_p,
                      w.UINT, w.UINT, ctypes.POINTER(ctypes.c_size_t)]
_send_msg.restype = ctypes.c_ssize_t

SMTO_BLOCK = 0x0001
SMTO_ABORTIFHUNG = 0x0002


def _send_sync(hwnd: int, msg: int, wparam: int, lparam, timeout: int = 150) -> int:
    """给目标窗口发消息并等结果，超时返回 0。"""
    result = ctypes.c_size_t(0)
    ok = _send_msg(
        w.HWND(hwnd), msg, wparam, lparam,
        SMTO_BLOCK | SMTO_ABORTIFHUNG, timeout, ctypes.byref(result),
    )
    return int(result.value) if ok else 0


# ------------------------------------------------------------------ 数据模型


@dataclass
class WindowInfo:
    pid: int
    hwnd: int
    title: str
    cls: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def area(self) -> int:
        return self.width * self.height


@dataclass
class ButtonInfo:
    hwnd: int
    text: str
    cx: int
    cy: int


@dataclass
class PanelInfo:
    """一个草球伴侣面板：进程、窗口、角色名、显隐按钮、停止挂机按钮。"""

    pid: int
    name: str
    window: WindowInfo
    button: ButtonInfo | None = None
    stop: ButtonInfo | None = None


# ------------------------------------------------------------------ 基础查询


def get_text(hwnd: int) -> str:
    length = _user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def get_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def get_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = w.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return 0, 0, 0, 0
    return rect.left, rect.top, rect.right, rect.bottom


def _children(hwnd: int) -> list[int]:
    found: list[int] = []

    def cb(child, _l):
        found.append(child)
        return True

    _user32.EnumChildWindows(hwnd, EnumProc(cb), 0)
    return found


def _top_level_of(pid: int) -> list[int]:
    found: list[int] = []

    def cb(hwnd, _l):
        owner = w.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            found.append(hwnd)
        return True

    _user32.EnumWindows(EnumProc(cb), 0)
    return found


# ------------------------------------------------------------------ 按钮定位


def find_toggle_button(win: WindowInfo) -> ButtonInfo | None:
    """在主窗口内找出右下角的「显示/隐藏」按钮。

    同名的隐藏面板按钮会被「必须落在主窗口矩形内」这一条过滤掉，
    再按 (x + y) 取最靠右下角的一个。
    """
    candidates: list[ButtonInfo] = []
    for child in _children(win.hwnd):
        text = get_text(child).strip()
        if text not in TOGGLE_TEXTS:
            continue
        left, top, right, bottom = get_rect(child)
        if right <= left or bottom <= top:
            continue
        candidates.append(
            ButtonInfo(
                hwnd=child,
                text=text,
                cx=(left + right) // 2,
                cy=(top + bottom) // 2,
            )
        )

    if not candidates:
        return None

    inside = [
        c for c in candidates
        if win.left <= c.cx <= win.right and win.top <= c.cy <= win.bottom
    ]
    pool = inside or [c for c in candidates if c.cx > 0 and c.cy > 0] or candidates
    pool.sort(key=lambda c: (c.cx - win.left) + (c.cy - win.top))
    return pool[-1]


def find_stop_button(win: WindowInfo) -> ButtonInfo | None:
    """在主窗口内找出左下角的「停止/开始」按钮。

    和「显示」一样，同名按钮在屏幕外的隐藏面板上也有一份，靠「必须落在主窗口
    矩形内」过滤掉，再按位置取：最下面那一排（cy 最大）里最靠左的一个。
    """
    candidates: list[ButtonInfo] = []
    for child in _children(win.hwnd):
        text = get_text(child).strip()
        if text not in STOP_TEXTS:
            continue
        left, top, right, bottom = get_rect(child)
        if right <= left or bottom <= top:
            continue
        candidates.append(
            ButtonInfo(
                hwnd=child,
                text=text,
                cx=(left + right) // 2,
                cy=(top + bottom) // 2,
            )
        )

    if not candidates:
        return None

    inside = [
        c for c in candidates
        if win.left <= c.cx <= win.right and win.top <= c.cy <= win.bottom
    ]
    pool = inside or candidates
    pool.sort(key=lambda c: (-c.cy, c.cx))
    return pool[0]


def find_target_windows(pids: set[int]) -> list[WindowInfo]:
    """找出这些进程的主窗口（有「显示/隐藏」按钮的那个窗体），按屏幕位置排序。"""
    windows: list[WindowInfo] = []
    for pid in pids:
        best: WindowInfo | None = None
        for hwnd in _top_level_of(pid):
            if not _user32.IsWindowVisible(hwnd):
                continue
            cls = get_class(hwnd)
            if not cls.startswith("ThunderRT6Form"):
                continue
            left, top, right, bottom = get_rect(hwnd)
            if right - left < 150 or bottom - top < 200:
                continue
            info = WindowInfo(
                pid=pid, hwnd=hwnd, title=get_text(hwnd), cls=cls,
                left=left, top=top, right=right, bottom=bottom,
            )
            if find_toggle_button(info) is None:
                continue
            if best is None or info.area > best.area:
                best = info
        if best:
            windows.append(best)

    windows.sort(key=lambda x: (x.top, x.left))
    return windows


# ------------------------------------------------------------------ 角色名

# 角色选择框里的「【463204】」这种编号，解析名字时要先摘掉
_BRACKET_RE = re.compile(r"【[^】]*】|\[[^\]]*\]")


def control_text(hwnd: int) -> str:
    """跨进程读取控件文字。

    GetWindowText 对别的进程的文本框 / 下拉框无效（拿回来是空的），
    必须发 WM_GETTEXT 让目标窗口自己填缓冲区。
    """
    if not _user32.IsWindow(hwnd):
        return ""
    length = _send_sync(hwnd, WM_GETTEXTLENGTH, 0, 0)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(int(length) + 1)
    _send_sync(hwnd, WM_GETTEXT, length + 1, ctypes.byref(buf))
    return buf.value.strip()


def parse_character_name(raw: str) -> str:
    """从「JoyXY KFXY1194 Mad1 【529740】」这种文本里取出角色名。

    规则：先去掉【编号】部分；若出现 ※ 则取 ※ 之后；否则取最后一段。
    """
    text = (raw or "").strip()
    if "※" in text:
        text = text.split("※")[-1]
    text = _BRACKET_RE.sub(" ", text).strip()
    if not text:
        return ""
    return text.split()[-1].strip()


def read_character_name(win: WindowInfo) -> str:
    """读取面板当前角色的名字。

    面板里那行「Lv. 96 ※ Mad1」是程序自己用 GDI 画在 Frame 上的像素，
    没有对应控件、读不到文字；但同一个名字就在面板顶部的角色选择框里
    （如「JoyXY KFXY1194 Mad1 【529740】」），可以用 WM_GETTEXT 精确取到。
    """
    found: list[tuple[int, str]] = []
    for child in _children(win.hwnd):
        if "ComboBox" not in get_class(child):
            continue
        left, top, right, bottom = get_rect(child)
        if right <= left or bottom <= top:
            continue
        if not (win.left <= left and right <= win.right
                and win.top <= top and bottom <= win.bottom):
            continue
        name = parse_character_name(control_text(child))
        if name:
            found.append((top, name))

    if not found:
        return ""
    found.sort(key=lambda item: item[0])  # 最靠上的那个就是角色选择框
    return found[0][1]


def natural_key(text: str) -> tuple:
    """自然排序键：Mad2 排在 Mad10 前面，而不是按字符逐位比较。"""
    chunks: list[tuple] = []
    for part in re.split(r"(\d+)", text or ""):
        if not part:
            continue
        chunks.append((1, int(part)) if part.isdigit() else (0, part.lower()))
    return tuple(chunks)


def sort_key_of(name: str) -> tuple:
    """角色名升序；名字读不到的排在最后。"""
    return (0, natural_key(name)) if name else (1, ())


def sort_by_character(procs: list, descending: bool = False) -> list:
    """按角色名排序（自然序）。倒序时读不到名字的照样排在最后。

    直接用 sort(reverse=True) 会把「读不到名字」那批翻到最前面，看着很乱；
    所以分开排：有名字的按方向排，没名字的固定垫底、按 PID 保证顺序稳定。
    """
    named = [p for p in procs if getattr(p, "character", "")]
    unnamed = [p for p in procs if not getattr(p, "character", "")]
    named.sort(key=lambda p: natural_key(p.character), reverse=descending)
    unnamed.sort(key=lambda p: p.pid)
    return named + unnamed


def character_names(pids: set[int] | list[int]) -> dict[int, str]:
    """批量取「PID → 角色名」，读不到的不会出现在结果里。"""
    names: dict[int, str] = {}
    for win in find_target_windows(set(pids)):
        name = read_character_name(win)
        if name:
            names[win.pid] = name
    return names


def collect_panels(names: list[str], mode: str = "exact") -> list[PanelInfo]:
    """找出所有面板并按角色名升序排序（循环执行就按这个顺序）。"""
    pids = {p.pid for p in scanner.scan(names, mode).targets}
    panels: list[PanelInfo] = []
    for win in find_target_windows(pids):
        panels.append(
            PanelInfo(
                pid=win.pid,
                name=read_character_name(win),
                window=win,
                button=find_toggle_button(win),
                stop=find_stop_button(win),
            )
        )
    panels.sort(key=lambda p: sort_key_of(p.name))
    return panels


# ------------------------------------------------------------------ 权限


def is_elevated() -> bool:
    """当前进程是否以管理员身份运行。

    草球伴侣是提权启动的（完整性级别 High），普通权限进程给它发消息会被
    UIPI 直接丢弃，且 SendMessage 不会报错。所以这个判断必须做在点击之前，
    否则用户只会看到「点了没反应」。
    """
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ 点击


def click_button(button: ButtonInfo) -> bool:
    """给按钮发 BM_CLICK 消息。

    用消息而不是鼠标：不移动光标、不抢焦点，面板被游戏窗口挡住也能点。
    实测对 VB6 的 ThunderRT6CommandButton 有效——前提是本进程也是管理员权限。
    """
    if not _user32.IsWindow(button.hwnd):
        return False
    _user32.SendMessageW(button.hwnd, BM_CLICK, 0, 0)
    return True
