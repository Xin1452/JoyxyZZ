"""等屏幕变黑，然后自动抓图 —— 全程不用你动手。

为什么不用「脚本自己关屏」：广播关显示器会被安全策略拦掉（进程直接被终止），
而且万一脚本崩了屏幕会一直黑着。改成被动等待更稳：你自己让屏幕黑（或者本来
就设了自动关屏），脚本在旁边盯着，一黑就抓。

用法：

    python tools/grab_wait_dark.py                # 最多等 30 分钟
    python tools/grab_wait_dark.py Mad5           # 指定角色
    python tools/grab_wait_dark.py Mad5 --timeout 3600

跑起来之后你就可以走开了，不用守。抓完会自己退出。

产出（当前目录）：

    dark_print.bmp   关屏状态 · PrintWindow   ← 关键看这张
    dark_bitblt.bmp  关屏状态 · 屏幕 BitBlt

回来之后看 dark_print.bmp：

    有游戏画面  → 改代码强制走 PrintWindow，问题解决
    全黑        → 两条通道都断，得上虚拟显示器

如果它一直说「还没黑」，说明你的电脑没设自动关屏。临时去设一下：
    设置 → 系统 → 电源和电池 → 关闭我的屏幕 → 1 分钟
测完记得改回去。
"""

from __future__ import annotations

import os
import struct
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app import vision  # noqa: E402

DARK_RATIO = 0.03     # 亮像素低于 3% 就算屏幕黑了
POLL_EVERY = 1.5      # 每 1.5 秒瞄一眼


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


def main() -> int:
    args = list(sys.argv[1:])
    timeout = 1800.0
    if "--timeout" in args:
        i = args.index("--timeout")
        try:
            timeout = float(args[i + 1])
            del args[i:i + 2]
        except (IndexError, ValueError):
            print("--timeout 后面要跟秒数，例如 --timeout 1800")
            return 2
    who = args[0] if args else ""

    hwnd = vision.find_game_window(who, visible_only=False)
    if not hwnd:
        print(f"没找到游戏窗口（角色「{who or '任意'}」）。先确认草球伴侣和游戏在跑。")
        return 1

    print(f"游戏窗口 {hwnd}")
    print(f"开始盯着屏幕，等它变黑（最多等 {timeout / 60:.0f} 分钟）。")
    print("现在你可以走开了 —— 抓完会自动退出，不用守在这儿。")

    started = time.monotonic()
    last_note = 0.0
    while time.monotonic() - started < timeout:
        try:
            width, height, data = vision.capture_quick(hwnd)
            ratio = lit_ratio(width, height, data)
        except Exception as exc:  # noqa: BLE001
            print(f"  抓图失败（{exc}），继续等")
            time.sleep(POLL_EVERY)
            continue

        if ratio < DARK_RATIO:
            print(f"\n屏幕已黑（BitBlt 亮像素 {ratio * 100:.2f}%），开始抓图……")
            ok_print = ok_bit = False
            try:
                w2, h2, d2 = vision.capture_window(hwnd)
                r2 = lit_ratio(w2, h2, d2)
                save_bmp("dark_print.bmp", w2, h2, d2)
                ok_print = True
                print(f"  PrintWindow  {w2}x{h2}  亮像素 {r2 * 100:6.2f}%   → dark_print.bmp")
            except Exception as exc:  # noqa: BLE001
                print(f"  PrintWindow 抓图失败：{exc}")
            try:
                w3, h3, d3 = vision.capture_quick(hwnd)
                r3 = lit_ratio(w3, h3, d3)
                save_bmp("dark_bitblt.bmp", w3, h3, d3)
                ok_bit = True
                print(f"  屏幕BitBlt    {w3}x{h3}  亮像素 {r3 * 100:6.2f}%   → dark_bitblt.bmp")
            except Exception as exc:  # noqa: BLE001
                print(f"  屏幕BitBlt 抓图失败：{exc}")

            print("\n========== 结论 ==========")
            print_lit = ok_print and r2 > 0.02
            bit_lit = ok_bit and r3 > 0.02
            if print_lit:
                print("  ✓ PrintWindow 还有画面 —— 关屏不影响抓图，直接用它就行。")
            elif bit_lit:
                print("  ⚠ BitBlt 有画面、PrintWindow 全黑 —— 这不是关屏，是【锁屏】。")
                print("     系统把屏幕切到了锁屏桌面，游戏在另一个桌面上，")
                print("     DWM 停止合成那一层，所以任何抓图通道都拿不到游戏画面。")
                print("     解法：把自动锁屏全部关掉，只保留「关闭显示器」，然后重跑本脚本。")
                print("        · 屏保 → 取消「在恢复时显示登录屏幕」")
                print("        · 设置 → 账户 → 登录选项 → 动态锁 → 关")
                print("        · 组策略「交互式登录：计算机不活动限制」→ 0")
            else:
                print("  ✗ 两条通道都全黑 —— 真的关屏了，显卡也停止输出。")
                print("     下一步：HDMI 虚拟显示器插头，或换台机器 / VM 跑。")
            print("\n  回来动一下鼠标就能看结果了。")
            return 0

        elapsed = time.monotonic() - started
        if elapsed - last_note >= 30:
            last_note = elapsed
            print(f"  还在等…… 已 {elapsed / 60:.1f} 分钟（当前亮像素 {ratio * 100:.2f}%）")
        time.sleep(POLL_EVERY)

    print("\n等超时了，一直没检测到屏幕变黑。")
    print("说明这台机器没设自动关屏。临时去设一下：")
    print("  设置 → 系统 → 电源和电池 → 关闭我的屏幕 → 1 分钟")
    print("然后重新运行这个脚本，测完记得改回去。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
