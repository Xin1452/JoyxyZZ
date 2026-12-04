"""探针：显示器关掉 / 锁屏之后，还能不能截到游戏画面。

分别用两条通道各抓一张（都不切前台、不动鼠标），存成 bmp 并报亮像素比例：

    PrintWindow  让窗口自己画一遍，走 DWM 合成
    屏幕 BitBlt  从显卡实际输出的桌面 DC 拷，显示器关了往往整片黑

用法：

    python tools/grab_probe.py            # 自动找第一个游戏窗口
    python tools/grab_probe.py Mad5       # 指定角色

跑完看当前目录的 grab_print.bmp / grab_bitblt.bmp：

    哪张有游戏画面   →  说明这条通道在息屏下还能用，改代码强制走它就行
    两张都全黑       →  显卡已经停止输出，只能上虚拟显示器或换台机器跑
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app import vision  # noqa: E402

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.IsWindowVisible.argtypes = [w.HWND]
_user32.IsWindowVisible.restype = w.BOOL
_user32.IsIconic.argtypes = [w.HWND]
_user32.IsIconic.restype = w.BOOL
_user32.GetForegroundWindow.restype = w.HWND


def save_bmp(path: str, width: int, height: int, data: bytes) -> None:
    """BGRA、顶向下的原始像素 → 32 位 BMP（BMP 要求自底向上）。"""
    row = width * 4
    size = row * height
    file_header = b"BM" + struct.pack("<IHHI", 14 + 40 + size, 0, 0, 54)
    info = struct.pack(
        "<IiiHHIIiiII", 40, width, height, 1, 32, 0, size, 2835, 2835, 0, 0
    )
    body = bytearray()
    for y in range(height - 1, -1, -1):
        body += data[y * row:(y + 1) * row]
    with open(path, "wb") as fh:
        fh.write(file_header + info + body)


def lit_ratio(width: int, height: int, data: bytes) -> float:
    """亮像素占比，采样步长和 vision._is_blank 一致（1/8）。"""
    lit = total = 0
    for y in range(0, height, 8):
        base = y * width * 4
        for x in range(0, width, 8):
            i = base + x * 4
            if data[i] > 8 or data[i + 1] > 8 or data[i + 2] > 8:
                lit += 1
            total += 1
    return lit / max(1, total)


def probe(label: str, hwnd: int, grab, out_path: str) -> None:
    try:
        width, height, data = grab(hwnd)
    except Exception as exc:  # noqa: BLE001
        print(f"  {label:<10} 抓图失败：{exc}")
        return
    ratio = lit_ratio(width, height, data)
    save_bmp(out_path, width, height, data)
    verdict = "有画面" if ratio > 0.02 else "全黑"
    print(
        f"  {label:<10} {width}x{height}  亮像素 {ratio * 100:6.2f}%  "
        f"→ {verdict}   已存 {os.path.basename(out_path)}"
    )


def main() -> int:
    who = sys.argv[1] if len(sys.argv) > 1 else ""
    hwnd = vision.find_game_window(who, visible_only=False)
    if not hwnd:
        print(f"没找到游戏窗口（角色「{who or '任意'}」）。先确认草球伴侣和游戏在跑。")
        return 1
    print(f"游戏窗口 {hwnd}")
    print(
        "  可见 {} · 最小化 {} · 前台 {}".format(
            bool(_user32.IsWindowVisible(hwnd)),
            bool(_user32.IsIconic(hwnd)),
            _user32.GetForegroundWindow() == hwnd,
        )
    )
    print("两条通道各抓一张（不切前台、不动鼠标）：")
    probe("PrintWindow", hwnd, vision.capture_window, "grab_print.bmp")
    probe("屏幕BitBlt", hwnd, vision.capture_quick, "grab_bitblt.bmp")
    print()
    print("哪张 bmp 里有游戏画面，就说明那条通道在息屏/锁屏下还能用。")
    print("两张都全黑 → 显卡已停止输出，只能虚拟显示器或换机器跑。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
