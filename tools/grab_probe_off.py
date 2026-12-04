"""全自动测试「关掉显示器之后还能不能截到游戏画面」。

你不用守在电脑前 —— 脚本会自己把显示器关掉，等几秒，在关屏状态下抓图，
再把显示器打开。跑完直接看结果就行。

它做的事：

    1. 抓一组「亮屏基准」（确认两条通道本来都正常）
    2. 广播 SC_MONITORPOWER 关掉显示器，等 6 秒（可调）
    3. 关屏状态下再用两条通道各抓一张
    4. 恢复显示器
    5. 对比亮像素占比，直接给结论

用法：

    python tools/grab_probe_off.py                  # 自动找游戏窗口
    python tools/grab_probe_off.py Mad5             # 指定角色
    python tools/grab_probe_off.py Mad5 --wait 30   # 30 秒后才关屏，方便先走开

产出（都在当前目录）：

    off_base_print.bmp / off_base_bitblt.bmp   亮屏基准
    off_dark_print.bmp / off_dark_bitblt.bmp   关屏状态

结论怎么看：

    BitBlt 变全黑  + PrintWindow 还有画面  → 相机 A 可用，改一行代码就解决
    BitBlt 变全黑  + PrintWindow 也全黑    → 两条都断，得上虚拟显示器
    BitBlt 没变黑                           → 关屏没生效，这次测试作废

万一中途被 Ctrl+C 或者报错，脚本也会在 finally 里把显示器打开。
真要是进程被强杀、屏幕黑着，动一下鼠标就亮了。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import os
import struct
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app import vision  # noqa: E402

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SendMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
_user32.SendMessageW.restype = w.LPARAM
_user32.IsWindowVisible.argtypes = [w.HWND]
_user32.IsWindowVisible.restype = w.BOOL
_user32.GetForegroundWindow.restype = w.HWND

WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170
HWND_BROADCAST = 0xFFFF
MONITOR_ON = -1
MONITOR_OFF = 2


def set_monitor(on: bool) -> None:
    """广播关/开显示器。不需要管理员权限，也不改电源设置。

    lParam 必须是**有符号**的：开屏是 -1，传成 0xFFFFFFFF 会被当成无效值。
    """
    value = MONITOR_ON if on else MONITOR_OFF   # -1 或 2
    _user32.SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, value)


def save_bmp(path: str, width: int, height: int, data: bytes) -> None:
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
    lit = total = 0
    for y in range(0, height, 8):
        base = y * width * 4
        for x in range(0, width, 8):
            i = base + x * 4
            if data[i] > 8 or data[i + 1] > 8 or data[i + 2] > 8:
                lit += 1
            total += 1
    return lit / max(1, total)


def shoot(hwnd: int, tag: str) -> dict[str, float]:
    """两条通道各抓一张，返回 {通道名: 亮像素比例}；抓不到记 -1。"""
    out: dict[str, float] = {}
    for label, grab, name in (
        ("PrintWindow", vision.capture_window, f"{tag}_print.bmp"),
        ("屏幕BitBlt", vision.capture_quick, f"{tag}_bitblt.bmp"),
    ):
        try:
            width, height, data = grab(hwnd)
        except Exception as exc:  # noqa: BLE001
            print(f"    {label:<10} 抓图失败：{exc}")
            out[label] = -1.0
            continue
        ratio = lit_ratio(width, height, data)
        save_bmp(name, width, height, data)
        print(f"    {label:<10} {width}x{height}  亮像素 {ratio * 100:6.2f}%   → {name}")
        out[label] = ratio
    return out


def main() -> int:
    args = [a for a in sys.argv[1:]]
    wait = 0.0
    if "--wait" in args:
        i = args.index("--wait")
        try:
            wait = float(args[i + 1])
            del args[i:i + 2]
        except (IndexError, ValueError):
            print("--wait 后面要跟秒数，例如 --wait 30")
            return 2
    who = args[0] if args else ""

    hwnd = vision.find_game_window(who, visible_only=False)
    if not hwnd:
        print(f"没找到游戏窗口（角色「{who or '任意'}」）。先确认草球伴侣和游戏在跑。")
        return 1
    print(f"游戏窗口 {hwnd}（可见 {bool(_user32.IsWindowVisible(hwnd))}"
          f" · 前台 {_user32.GetForegroundWindow() == hwnd}）")

    if wait > 0:
        print(f"\n{wait:.0f} 秒后关屏，你可以先走开……")
        time.sleep(wait)

    print("\n[1/4] 亮屏基准")
    base = shoot(hwnd, "off_base")

    print("\n[2/4] 关闭显示器，等 6 秒（屏幕应该会黑掉）")
    try:
        set_monitor(False)
        time.sleep(6.0)

        print("\n[3/4] 关屏状态下抓图")
        dark = shoot(hwnd, "off_dark")
    finally:
        print("\n[4/4] 恢复显示器")
        for _ in range(3):
            set_monitor(True)
            time.sleep(0.25)

    # ---- 结论 ----
    print("\n========== 结论 ==========")
    bit_bl = base.get("屏幕BitBlt", 0) or 0
    bit_dk = dark.get("屏幕BitBlt", -1)
    pr_bl = base.get("PrintWindow", 0) or 0
    pr_dk = dark.get("PrintWindow", -1)

    if bit_dk < 0 or pr_dk < 0:
        print("  有通道抓图直接报错，测试没跑完整，把上面的报错发我看。")
        return 1

    off_worked = bit_dk < 0.02 and bit_bl > 0.05
    print(f"  亮屏 BitBlt {bit_bl * 100:.2f}%  →  关屏 BitBlt {bit_dk * 100:.2f}%")
    print(f"  亮屏 PrintWindow {pr_bl * 100:.2f}%  →  关屏 PrintWindow {pr_dk * 100:.2f}%")

    if not off_worked:
        print("\n  ⚠ 关屏没生效（BitBlt 没变黑），这次测试作废。")
        print("     有可能是显卡驱动不认 SC_MONITORPOWER，或者屏幕被别的程序唤醒了。")
        print("     手动关屏（电源键 / 设 1 分钟自动关）后再跑一次 tools/grab_probe.py。")
        return 1

    print("\n  ✓ 关屏已生效（BitBlt 全黑了）")
    if pr_dk > 0.02:
        print("  ✓ PrintWindow 还有画面 —— 相机 A 可用！")
        print("     下一步：把 vision.capture_for_text 改成强制走 PrintWindow，问题解决。")
        print(f"     打开 off_dark_print.bmp 确认一下确实是游戏画面（不是杂色）。")
    else:
        print("  ✗ PrintWindow 也全黑了 —— 两条通道都断。")
        print("     下一步只能二选一：HDMI 虚拟显示器插头，或换台机器/VM 跑。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
