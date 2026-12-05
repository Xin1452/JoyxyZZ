"""读取游戏窗口右上角的地图信息：地图名 + 坐标。

游戏画面是整窗绘制的（窗口里没有任何子控件），文字只能从像素上识别，流程是：

1. PrintWindow 抓窗（窗口被遮挡也能拿到，且不受 DPI 虚拟化影响）
2. 找画面实际范围（PrintWindow 按逻辑像素只画左上角一块，四周是黑边）
3. 按比例定位右上角那条地图栏，再切出栏内白底文字区（去掉两侧的箭头按钮）
4. 灰度 → 放大 → 交给 OCR，用正则拆成「地图名 (x, y)」

OCR 引擎优先用 RapidOCR（对这个像素字体基本是 1.00 置信度），没装则退回
Windows 自带的 Windows.Media.Ocr（只认得清坐标，地名常失败）。
"""

from __future__ import annotations

import ctypes
import re
import threading
import time
import unicodedata
from ctypes import wintypes as w
from dataclasses import dataclass

try:  # 高 DPI 下坐标才准
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:  # noqa: BLE001
    pass

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.GetWindowDC.argtypes = [w.HWND]
_user32.GetWindowDC.restype = w.HDC
_user32.GetDC.argtypes = [w.HWND]
_user32.GetDC.restype = w.HDC
_user32.ReleaseDC.argtypes = [w.HWND, w.HDC]
_user32.PrintWindow.argtypes = [w.HWND, w.HDC, w.UINT]
_user32.PrintWindow.restype = w.BOOL
_user32.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
_user32.GetClientRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
_user32.ClientToScreen.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
_user32.IsWindowVisible.argtypes = [w.HWND]
_user32.IsWindowVisible.restype = w.BOOL
_user32.IsWindow.argtypes = [w.HWND]
_user32.IsWindow.restype = w.BOOL
_user32.IsIconic.argtypes = [w.HWND]
_user32.IsIconic.restype = w.BOOL
_user32.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
_user32.ShowWindow.restype = w.BOOL
_user32.GetForegroundWindow.restype = w.HWND
_user32.SetForegroundWindow.argtypes = [w.HWND]
_user32.AttachThreadInput.argtypes = [w.DWORD, w.DWORD, w.BOOL]
_user32.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
_user32.GetWindowTextLengthW.argtypes = [w.HWND]
_user32.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
_user32.EnumWindows.argtypes = [
    ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM), w.LPARAM
]

_gdi32.CreateCompatibleDC.argtypes = [w.HDC]
_gdi32.CreateCompatibleDC.restype = w.HDC
_gdi32.CreateDIBSection.argtypes = [
    w.HDC, ctypes.c_void_p, w.UINT, ctypes.POINTER(ctypes.c_void_p), w.HANDLE, w.DWORD
]
_gdi32.CreateDIBSection.restype = w.HANDLE
_gdi32.SelectObject.argtypes = [w.HDC, w.HANDLE]
_gdi32.SelectObject.restype = w.HANDLE
_gdi32.BitBlt.argtypes = [
    w.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    w.HDC, ctypes.c_int, ctypes.c_int, w.DWORD,
]
_gdi32.DeleteObject.argtypes = [w.HANDLE]
_gdi32.DeleteDC.argtypes = [w.HDC]


class _BMIH(ctypes.Structure):
    _fields_ = [
        ("biSize", w.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
        ("biPlanes", w.WORD), ("biBitCount", w.WORD), ("biCompression", w.DWORD),
        ("biSizeImage", w.DWORD), ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", w.DWORD),
        ("biClrImportant", w.DWORD), ("rgb", w.DWORD * 3),
    ]


class DependencyMissing(RuntimeError):
    """缺少 OCR 依赖。"""


class MapNotFound(RuntimeError):
    """没能在画面中识别出地图信息。"""


@dataclass
class MapInfo:
    map_name: str
    x: int
    y: int

    def __str__(self) -> str:
        return f"{self.map_name} ({self.x}, {self.y})"


# ------------------------------------------------------------------ 窗口

def find_game_window(character: str = "", visible_only: bool = True) -> int:
    """找出该角色对应的游戏窗口（标题形如「JoyXY KFXY1195 Mad2」）。

    指定角色时必须精确匹配标题里的一段，不能退而求其次拿第一个 —— 多开时
    别的角色的窗口也长一样，认错了就会把别人的坐标当成自己的。
    visible_only=False 时连被隐藏 / 最小化的窗口一起找（用于把它拉回来）。
    """
    hits: list[tuple[int, str, bool]] = []

    def cb(hwnd, _l):
        visible = bool(_user32.IsWindowVisible(hwnd))
        if visible_only and not visible:
            return True
        length = _user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
        if "joyxy" not in title.lower():
            return True
        rect = w.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(rect))
        # 登录器还有一个 -40000 位置的小窗口，尺寸能区分开；
        # 被最小化的窗口会缩成 199x34 挂在 -32000，也要排除掉。
        if rect.right - rect.left < 500 or rect.bottom - rect.top < 400:
            return True
        hits.append((hwnd, title, visible))
        return True

    _user32.EnumWindows(ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)(cb), 0)
    if not hits:
        return 0
    if character:
        want = character.strip().lower()
        hits = [h for h in hits if any(p.lower() == want for p in h[1].split())]
        if not hits:
            return 0
    for hwnd, _title, visible in hits:
        if visible:
            return hwnd
    return hits[0][0]


def restore_window(hwnd: int) -> None:
    """把被隐藏 / 最小化的游戏窗口拉回屏幕。"""
    if not _user32.IsWindow(hwnd):
        return
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    else:
        _user32.ShowWindow(hwnd, 5)  # SW_SHOW
    bring_to_front(hwnd)


def hide_window(hwnd: int) -> None:
    """把游戏窗口藏起来（对应草球伴侣的「隐藏」）。

    只在点不动面板按钮时兜底用：效果一样是看不见，下次 ensure_shown 会把它
    重新拉出来。挂机不受影响 —— 草球伴侣本身就是靠窗口句柄发消息的。
    """
    if not _user32.IsWindow(hwnd):
        return
    _user32.ShowWindow(hwnd, 0)  # SW_HIDE


def bring_to_front(hwnd: int) -> None:
    """尽量把窗口切到最前（屏幕抓图需要它不被遮挡）。"""
    if _user32.GetForegroundWindow() == hwnd:
        return
    _user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    prev = _user32.GetForegroundWindow()
    cur = _kernel32.GetCurrentThreadId()
    prev_thread = _user32.GetWindowThreadProcessId(prev, None) if prev else 0
    attached = False
    if prev_thread and prev_thread != cur:
        attached = bool(_user32.AttachThreadInput(cur, prev_thread, True))
    try:
        _user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            _user32.AttachThreadInput(cur, prev_thread, False)


def client_box(hwnd: int) -> tuple[int, int, int, int]:
    """客户区相对窗口矩形的偏移与客户区尺寸。"""
    rect = w.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    point = w.POINT(0, 0)
    _user32.ClientToScreen(hwnd, ctypes.byref(point))
    client = w.RECT()
    _user32.GetClientRect(hwnd, ctypes.byref(client))
    return point.x - rect.left, point.y - rect.top, client.right, client.bottom


# ------------------------------------------------------------------ 抓图

def _grab(width: int, height: int, src_dc, src_x: int, src_y: int, print_hwnd: int) -> bytes:
    mem_dc = _gdi32.CreateCompatibleDC(src_dc)
    header = _BMIH()
    header.biSize = 40
    header.biWidth = width
    header.biHeight = -height  # 自上而下
    header.biPlanes = 1
    header.biBitCount = 32
    header.biCompression = 0
    bits = ctypes.c_void_p()
    bitmap = _gdi32.CreateDIBSection(
        src_dc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0
    )
    _gdi32.SelectObject(mem_dc, w.HANDLE(bitmap))
    if print_hwnd:
        _user32.PrintWindow(print_hwnd, mem_dc, 2)  # PW_RENDERFULLCONTENT
    else:
        _gdi32.BitBlt(mem_dc, 0, 0, width, height, src_dc, src_x, src_y, 0x00CC0020)
    data = ctypes.string_at(bits, width * height * 4)
    _gdi32.DeleteObject(w.HANDLE(bitmap))
    _gdi32.DeleteDC(mem_dc)
    return data


def capture_screen(hwnd: int) -> tuple[int, int, bytes]:
    """屏幕 1:1 抓取窗口所在区域（先把窗口切到最前）。"""
    bring_to_front(hwnd)
    time.sleep(0.35)  # 等 DWM 把新的一帧合成出来，否则可能抓到旧画面
    rect = w.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        raise RuntimeError("窗口尺寸异常")
    desk = _user32.GetDC(None)
    try:
        data = _grab(width, height, desk, rect.left, rect.top, 0)
    finally:
        _user32.ReleaseDC(None, desk)
    return width, height, data


def capture_window(hwnd: int) -> tuple[int, int, bytes]:
    """PrintWindow 抓图：窗口被遮挡也能用，但部分是缩放后的画面。"""
    rect = w.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        raise RuntimeError("窗口尺寸异常")
    dc = _user32.GetWindowDC(hwnd)
    try:
        data = _grab(width, height, dc, 0, 0, hwnd)
    finally:
        _user32.ReleaseDC(hwnd, dc)
    return width, height, data


def capture_quick(hwnd: int) -> tuple[int, int, bytes]:
    """不等合成、不切前台的屏幕抓图。

    找屏幕上的文字要边找边重试，每次都睡 0.35 秒太慢；调用方（找字流程）
    自己保证窗口已经在前台，这里只负责把当前这一帧拿下来。
    """
    rect = w.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        raise RuntimeError("窗口尺寸异常")
    desk = _user32.GetDC(None)
    try:
        data = _grab(width, height, desk, rect.left, rect.top, 0)
    finally:
        _user32.ReleaseDC(None, desk)
    return width, height, data


def _is_blank(width: int, height: int, data: bytes) -> bool:
    """整幅图是不是基本全黑（PrintWindow 抓 DirectDraw 窗口落空时的样子）。"""
    lit = total = 0
    for y in range(0, height, 16):
        row = y * width * 4
        for x in range(0, width, 16):
            i = row + x * 4
            if data[i] > 8 or data[i + 1] > 8 or data[i + 2] > 8:
                lit += 1
            total += 1
    return total > 0 and lit < total * 0.02


# 强制只用相机 A（PrintWindow）的开关，由 config.grab_print_only 决定，
# 用 set_print_only() 改。默认 False = 老行为（A 黑了退回 B）。
PRINT_ONLY = False


def capture_for_text(hwnd: int) -> tuple[int, int, bytes]:
    """抓一张「能看清画面内容」的图，给 OCR 用。

    优先 PrintWindow（相机 A）：它让窗口自己画一遍，哪怕上面盖着别的窗口也能拿到
    正确画面（屏幕抓取会把盖在上面的窗口拍下来，之前就因此把工作台的字当成游戏
    文字认过）。窗口不在前台时 PrintWindow 会拿到全黑，这种情况再退回屏幕抓取
    （相机 B）。

    用户约定（2026-12-04）：程序里留一个 `set_print_only(True)` 开关，强制只用
    相机 A、黑图也照用不退回 B —— 专门用来验证「熄屏 / 锁屏之后相机 A 还能不能
    拍到画面」。默认关，行为跟以前完全一样。
    """
    try:
        width, height, data = capture_window(hwnd)
        if not _is_blank(width, height, data):
            return width, height, data
        if PRINT_ONLY:
            return width, height, data
    except Exception:  # noqa: BLE001
        if PRINT_ONLY:
            raise
    return capture_quick(hwnd)


def set_print_only(flag: bool) -> None:
    """强制只走相机 A（PrintWindow），不退回屏幕抓图。"""
    global PRINT_ONLY
    PRINT_ONLY = bool(flag)


def lit_ratio(width: int, height: int, data: bytes, step: int = 16) -> float:
    """亮像素占比（0~1）：0 附近=整张全黑，正常游戏画面通常 0.5 以上。"""
    lit = total = 0
    for y in range(0, height, step):
        row = y * width * 4
        for x in range(0, width, step):
            i = row + x * 4
            if data[i] > 8 or data[i + 1] > 8 or data[i + 2] > 8:
                lit += 1
            total += 1
    return (lit / total) if total else 0.0


def input_desktop_name() -> str:
    """当前「输入桌面」的名字。

    没锁屏时是 `Default`；用 Win+L 锁屏或停在登录界面时是 `Winlogon`；
    屏保要求登录时可能拿到 `Screen-saver`。取不到就返回空字符串
    （锁屏状态下本进程有时连 OpenInputDesktop 都失败，本身也是线索）。
    """
    try:
        _user32.OpenInputDesktop.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        _user32.OpenInputDesktop.restype = w.HANDLE
        _user32.CloseDesktop.argtypes = [w.HANDLE]
        _user32.GetUserObjectInformationW.argtypes = [
            w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD,
            ctypes.POINTER(w.DWORD),
        ]
        # DESKTOP_READOBJECTS = 0x0001
        desk = _user32.OpenInputDesktop(0, False, 0x0001)
        if not desk:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(256)
            need = w.DWORD(0)
            ok = _user32.GetUserObjectInformationW(
                desk, 2, buf, ctypes.sizeof(buf), ctypes.byref(need)  # UOI_NAME
            )
            return buf.value if ok else ""
        finally:
            _user32.CloseDesktop(desk)
    except Exception:  # noqa: BLE001
        return ""


def probe_capture(hwnd: int) -> dict[str, object]:
    """两条抓图通道各试一次，回报尺寸、亮像素占比、是否全黑。

    给「熄屏 / 锁屏之后到底哪条通道断了」这个问题用：不需要人盯着屏幕，
    结果直接写进 zz.log，回来翻日志就能定性。
    """
    info: dict[str, object] = {"desktop": input_desktop_name()}
    for name, fn in (("print", capture_window), ("screen", capture_quick)):
        try:
            width, height, data = fn(hwnd)
            info[name] = {
                "ok": True,
                "w": width,
                "h": height,
                "lit": lit_ratio(width, height, data),
                "blank": _is_blank(width, height, data),
            }
        except Exception as exc:  # noqa: BLE001
            info[name] = {"ok": False, "error": str(exc)}
    return info


def describe_probe(info: dict[str, object]) -> str:
    """把 `probe_capture()` 的结果压成一行中文，直接写日志。"""
    desktop = str(info.get("desktop") or "")
    if desktop.lower() == "default":
        desk = "Default（已解锁）"
    elif not desktop:
        desk = "读不到（很可能是锁屏，没有权限打开输入桌面）"
    elif desktop.lower() == "winlogon":
        desk = "Winlogon（已锁屏）"
    elif "screen" in desktop.lower():
        desk = f"{desktop}（屏保桌面，等于锁屏）"
    else:
        desk = f"{desktop}（不是 Default，可能已锁屏）"

    parts = [f"输入桌面={desk}"]
    for name, caption in (("print", "相机A PrintWindow"), ("screen", "相机B 屏幕抓取")):
        item = info.get(name)
        if not isinstance(item, dict):
            parts.append(f"{caption} 没测")
            continue
        if not item.get("ok"):
            parts.append(f"{caption} 失败（{item.get('error')}）")
            continue
        lit = float(item.get("lit") or 0.0) * 100
        state = "全黑" if item.get("blank") else "有画面"
        parts.append(f"{caption} 亮 {lit:.1f}%（{state}）")
    return " · ".join(parts)



# ------------------------------------------------------------------ 定位

def content_box(width: int, height: int, data: bytes) -> tuple[int, int, int, int]:
    """游戏画面的实际范围（PrintWindow 只画左上角一块，右边和下边是黑边）。"""
    min_x, min_y, max_x, max_y = width, height, 0, 0
    for y in range(0, height, 2):
        row = y * width * 4
        for x in range(0, width, 2):
            i = row + x * 4
            if data[i] > 8 or data[i + 1] > 8 or data[i + 2] > 8:
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
    if max_x <= min_x or max_y <= min_y:
        raise MapNotFound("抓到的画面是空的")
    return min_x, min_y, max_x - min_x + 1, max_y - min_y + 1


def _light(x: int, y: int, width: int, data: bytes) -> bool:
    i = (y * width + x) * 4
    b, g, r = data[i], data[i + 1], data[i + 2]
    return ((r * 299 + g * 587 + b * 114) // 1000 > 190
            and (max(r, g, b) - min(r, g, b)) < 45)


def caption_height(
    width: int, x0: int, y0: int, w: int, data: bytes
) -> int:
    """窗口标题栏高度：顶部连续、几乎占满整宽的浅灰行。"""
    cap = 0
    for y in range(y0, y0 + 80):
        sample = range(x0 + 20, x0 + w - 20, 7)
        total = len(list(sample))
        if total <= 0:
            break
        ratio = sum(1 for x in sample if _light(x, y, width, data)) / total
        if ratio > 0.75:
            cap = y - y0 + 1
        elif cap:
            break
    return cap


def map_bar_rect(
    width: int, data: bytes, box: tuple[int, int, int, int]
) -> tuple[int, int, int, int]:
    """地图栏在画面里的位置。

    游戏窗口 1020x799，客户端区 1000x750，地图栏贴在客户区右上角，
    位置基本固定；按画面尺寸的比例算，换分辨率也能跟着走。
    """
    x0, y0, cw, ch = box
    cap = caption_height(width, x0, y0, cw, data)
    surface_h = max(1, ch - cap)

    bar_w = max(60, int(cw * 0.215))
    bar_h = max(12, int(surface_h * 0.036) + 2)
    left = x0 + cw - bar_w - 2
    top = y0 + cap + int(surface_h * 0.008)

    left = max(0, min(left, width - 10))
    top = max(0, min(top, len(data) // (width * 4) - 8))
    bar_w = min(bar_w, width - left)
    bar_h = min(bar_h, len(data) // (width * 4) - top)
    return left, top, bar_w, bar_h


def plate_box(gray: list[int], cw: int, ch: int) -> tuple[int, int, int, int]:
    """地图栏里那块白底文字的矩形。

    栏的两侧各有一个箭头按钮（左边翻页、右边下拉），白底部分才是
    「地图名 (x, y)」——把它单独切出来，OCR 就不会被箭头上的图形带偏。
    找不到白底时退回整块。
    """
    ratios = []
    for x in range(cw):
        bright = 0
        for y in range(ch):
            if gray[y * cw + x] > 200:
                bright += 1
        ratios.append(bright / ch)

    best = (0, 0)
    start = None
    for x, ratio in enumerate(ratios + [0.0]):
        if ratio > 0.5:
            if start is None:
                start = x
        elif start is not None:
            if x - start > best[1] - best[0]:
                best = (start, x)
            start = None
    x0, x1 = best
    if x1 - x0 < cw * 0.3:
        return 0, 0, cw, ch

    rows = [
        y for y in range(ch)
        if any(gray[y * cw + x] < 120 for x in range(x0, x1, 2))
    ]
    if not rows:
        return x0, 0, x1 - x0, ch
    y0 = max(0, rows[0] - 1)
    y1 = min(ch, rows[-1] + 2)
    return x0 + 1, y0, max(1, x1 - x0 - 1), max(1, y1 - y0)


# ------------------------------------------------------------------ 图像

def _gray_crop(width: int, data: bytes, x0: int, y0: int, cw: int, ch: int) -> list[int]:
    gray: list[int] = []
    for y in range(y0, y0 + ch):
        row = (y * width) * 4
        for x in range(x0, x0 + cw):
            i = row + x * 4
            gray.append((data[i + 2] * 299 + data[i + 1] * 587 + data[i] * 114) // 1000)
    return gray


def _bilinear(gray: list[int], cw: int, ch: int, k: int) -> tuple[list[int], int, int]:
    ow, oh = cw * k, ch * k
    out = [0] * (ow * oh)
    for j in range(oh):
        fy = max(0.0, (j + 0.5) / k - 0.5)
        y0 = min(ch - 1, int(fy))
        y1 = min(ch - 1, y0 + 1)
        wy = fy - y0
        for i in range(ow):
            fx = max(0.0, (i + 0.5) / k - 0.5)
            x0 = min(cw - 1, int(fx))
            x1 = min(cw - 1, x0 + 1)
            wx = fx - x0
            v = (gray[y0 * cw + x0] * (1 - wx) + gray[y0 * cw + x1] * wx) * (1 - wy) + (
                gray[y1 * cw + x0] * (1 - wx) + gray[y1 * cw + x1] * wx
            ) * wy
            out[j * ow + i] = int(v)
    return out, ow, oh


def _stretch(gray: list[int]) -> list[int]:
    lo, hi = min(gray), max(gray)
    if hi - lo < 1:
        return [0 if v < 128 else 255 for v in gray]
    return [(v - lo) * 255 // (hi - lo) for v in gray]


def _binarize(gray: list[int], threshold: int) -> list[int]:
    return [0 if v < threshold else 255 for v in gray]


def _to_bgra(gray: list[int]) -> bytes:
    out = bytearray(len(gray) * 4)
    for i, v in enumerate(gray):
        p = i * 4
        out[p] = out[p + 1] = out[p + 2] = v
        out[p + 3] = 255
    return bytes(out)


def _gray_to_rgb_bytes(gray: list[int], cw: int, ch: int) -> bytes:
    out = bytearray(cw * ch * 3)
    for i, v in enumerate(gray):
        out[i * 3] = out[i * 3 + 1] = out[i * 3 + 2] = v
    return bytes(out)


# ------------------------------------------------------------------ OCR

_rapid = None
_win_engine = None

# onnxruntime 的会话不是线程安全的：读地图线程和传送线程同时推理会用同一份
# session state 互相踩（轻则认错字，重则直接崩）。所有 OCR 调用统一走这一把锁。
# 放在这里而不是 locate.py，是因为 vision 自己的 _ocr_rapid（读地图栏那种
# 纯识别）以前**没上锁**，正好和 locate.ocr_blocks 撞在一起。
OCR_LOCK = threading.Lock()
_engine_lock = threading.Lock()

# 单次推理用几个核。实测（6 物理核、游戏五开、CPU 已占 74%）：
#   1 线程 5323ms / 2 线程 2850ms / 4 线程 3012ms / 6 线程 2770ms（818x647 全幅）
# 2 线程已经跑满收益，再多只是白占游戏的核 —— 小图推理的瓶颈是线程同步不是算力。
OCR_THREADS = 2


def set_ocr_threads(n: int) -> None:
    """改推理线程数（下一次取引擎时生效）。夹在 1~8，解析不了就回默认 2。"""
    global OCR_THREADS, _rapid
    try:
        value = int(n)
    except (TypeError, ValueError):
        value = OCR_THREADS
    value = max(1, min(8, value))
    if value == OCR_THREADS:
        return
    with _engine_lock:
        OCR_THREADS = value
        _rapid = None   # 旧会话是按旧线程数建的，丢掉重建


def _rapid_engine():
    global _rapid
    if _rapid is not None:
        return _rapid
    with _engine_lock:
        if _rapid is not None:      # 等锁的这会儿别人可能已经建好了
            return _rapid
        try:
            from rapidocr_onnxruntime import RapidOCR
        except Exception:  # noqa: BLE001
            return None
        try:
            _rapid = RapidOCR(intra_op_num_threads=OCR_THREADS)
        except Exception:  # noqa: BLE001  老版本不认这个参数，退回默认
            _rapid = RapidOCR()
        return _rapid


def _windows_engine():
    global _win_engine
    if _win_engine is not None:
        return _win_engine
    try:
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine
    except ImportError as exc:
        raise DependencyMissing(
            "缺少 OCR 组件，请运行：pip install -r requirements.txt"
        ) from exc

    engine = None
    for tag in ("zh-Hans", "zh-CN"):
        try:
            engine = OcrEngine.try_create_from_language(Language(tag))
        except Exception:  # noqa: BLE001
            engine = None
        if engine is not None:
            break
    if engine is None:
        engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise DependencyMissing("系统没有中文 OCR 语言包")
    _win_engine = engine
    return engine


def _ocr_rapid(gray: list[int], cw: int, ch: int, scale: int = 2) -> str:
    """RapidOCR 纯识别模式：整块当一行字读，不做版面检测。"""
    engine = _rapid_engine()
    if engine is None:
        return ""
    import numpy as np

    arr = np.frombuffer(bytes(bytearray(gray)), dtype=np.uint8).reshape(ch, cw)
    if scale > 1:
        import cv2

        arr = cv2.resize(arr, (cw * scale, ch * scale), interpolation=cv2.INTER_NEAREST)
    with OCR_LOCK:   # 读地图线程会和其他 OCR 撞车，必须串行
        result, _ = engine(arr, use_det=False, use_cls=False, use_rec=True)
    if not result:
        return ""
    parts: list[str] = []
    for item in result:
        if isinstance(item, (list, tuple)) and item:
            parts.append(str(item[0]))
        elif isinstance(item, str):
            parts.append(item)
    return " ".join(parts)


def _ocr_windows(gray: list[int], cw: int, ch: int) -> str:
    from winrt.windows.graphics.imaging import (
        BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap,
    )
    from winrt.windows.storage.streams import DataWriter

    writer = DataWriter()
    writer.write_bytes(_to_bgra(gray))
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        writer.detach_buffer(), BitmapPixelFormat.BGRA8, cw, ch,
        BitmapAlphaMode.PREMULTIPLIED,
    )

    import asyncio

    async def run() -> str:
        result = await _windows_engine().recognize_async(bitmap)
        return result.text or ""

    return asyncio.run(run())


# ------------------------------------------------------------------ 解析

_COORD_RE = re.compile(r"(\d{1,4})\s*[,，、.。]\s*(\d{1,4})")


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").replace(" ", "")


def parse_map_text(raw: str) -> MapInfo | None:
    """把 OCR 文本解析成「地图名 + 坐标」。"""
    text = _normalize(raw)
    if not text:
        return None
    matches = list(_COORD_RE.finditer(text))
    if not matches:
        return None
    match = matches[-1]
    name = text[: match.start()].strip("()（）[]【】·.、,，:：|/-— ")
    x, y = int(match.group(1)), int(match.group(2))
    if x > 9999 or y > 9999:
        return None
    # 名字没识别出来也先返回坐标，界面会显示成「—」
    return MapInfo(map_name=name, x=x, y=y)


# ------------------------------------------------------------------ 主流程

def read_map_info(hwnd: int, debug_out: str = "") -> MapInfo:
    """读取指定游戏窗口右上角的地图名与坐标。

    先试 PrintWindow（被别的窗口压着也能拿到画面）；DirectDraw 窗口不在前台时
    PrintWindow 会返回全黑，这时退回屏幕抓图 —— 走位时窗口本来就在前台
    （按键要求前台），这条退路刚好补上，否则一帧黑图就被判成「读不到坐标」。
    """
    errors: list[str] = []
    last: Exception | None = None
    for grab in (capture_window, capture_quick):
        try:
            width, height, data = grab(hwnd)
            box = content_box(width, height, data)
            left, top, cw, ch = map_bar_rect(width, data, box)
            gray = _gray_crop(width, data, left, top, cw, ch)
            if debug_out:
                _save_debug(debug_out, gray, cw, ch)
            info = _recognize_crop(gray, cw, ch, errors)
        except Exception as exc:  # noqa: BLE001
            last = exc
            continue
        if info is not None:
            return info

    detail = "；".join(repr(e) for e in errors[-3:]) or repr(last)
    raise MapNotFound("识别失败：" + detail)


def _recognize_crop(
    gray: list[int], cw: int, ch: int, errors: list[str]
) -> MapInfo | None:
    """识别栏内白底文字区。"""
    x0, y0, tw, th = plate_box(gray, cw, ch)
    crop = [gray[(y0 + j) * cw + x0 + i] for j in range(th) for i in range(tw)]

    if _rapid_engine() is not None:
        best: MapInfo | None = None
        for scale in (2, 3, 1):
            raw = _ocr_rapid(crop, tw, th, scale)
            errors.append(raw)
            info = parse_map_text(raw)
            if info is None:
                continue
            if info.map_name:
                return info
            best = best or info  # 认出了坐标但没认出地名，先留着
        return best

    # 没装 RapidOCR：多组预处理各识别一遍，按「坐标一致 + 名字多数」投票
    from collections import Counter

    found: list[MapInfo] = []
    for scale, threshold in ((6, 120), (8, 120), (7, 150), (5, 140)):
        up, uw, uh = _bilinear(crop, tw, th, scale)
        binary = _binarize(_stretch(up), threshold)
        raw = _ocr_windows(binary, uw, uh)
        errors.append(raw)
        info = parse_map_text(raw)
        if info is not None:
            found.append(info)

    if not found:
        return None
    coords = Counter((item.x, item.y) for item in found)
    (x, y), _ = coords.most_common(1)[0]
    names = [item.map_name for item in found if (item.x, item.y) == (x, y) and item.map_name]
    name = Counter(names).most_common(1)[0][0] if names else ""
    return MapInfo(map_name=name, x=x, y=y)


def dump_frame(hwnd: int, path: str) -> bool:
    """把当前这一帧（整窗）存成 BMP —— 只有「读不到坐标」时才调，用来留证据。

    用户看到的只有一句「读不到坐标」，可到底是画面被弹窗盖住了、游戏在过场、
    还是角色躺下了，光看日志分不出来。留一张图，下次直接看就行了。
    没装 numpy 就放弃（不影响主流程）。
    """
    import struct

    try:
        import numpy as np

        width, height, data = capture_quick(hwnd)
        if width <= 0 or height <= 0:
            return False
        arr = np.frombuffer(data, dtype=np.uint8)[: width * height * 4]
        frame = arr.reshape(height, width, 4)[:, :, :3]   # BGR
        stride = (width * 3 + 3) & ~3
        pad = b"\x00" * (stride - width * 3)
        body = b"".join(
            frame[y].tobytes() + pad for y in range(height - 1, -1, -1)
        )
        with open(path, "wb") as fh:
            fh.write(struct.pack("<2sIHHI", b"BM", 54 + len(body), 0, 0, 54))
            fh.write(struct.pack(
                "<IiiHHIIiiII", 40, width, height, 1, 24, 0, len(body), 0, 0, 0, 0,
            ))
            fh.write(body)
        return True
    except Exception:  # noqa: BLE001
        return False


def _save_debug(path: str, gray: list[int], cw: int, ch: int) -> None:
    import struct

    stride = (cw * 3 + 3) & ~3
    pad = b"\x00" * (stride - cw * 3)
    rows = []
    for y in range(ch - 1, -1, -1):
        rgb = bytearray()
        for x in range(cw):
            v = gray[y * cw + x]
            rgb += bytes((v, v, v))
        rows.append(bytes(rgb) + pad)
    body = b"".join(rows)
    with open(path, "wb") as f:
        f.write(struct.pack("<2sIHHI", b"BM", 54 + len(body), 0, 0, 54))
        f.write(struct.pack("<IiiHHIIiiII", 40, cw, ch, 1, 24, 0, len(body), 0, 0, 0, 0))
        f.write(body)
