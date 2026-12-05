"""几十毫秒判断「对话框弹出来了没有」，用来校验缓存坐标。

点完一步都要确认「界面变了没有」：右键 NPC 之后菜单该出来，点完菜单项之后
确认框该出来（卖垃圾点道具货郎、石碑右键裂缝都是这个套路）。原来全靠 OCR 确认，
一次 3~4 秒；其实这类对话框的配色极其固定，数一下采样点里有多少个「面板色」
就够了：

    面板色（浅蓝底 + 青边）：亮、低饱和、蓝分量不低于红
    金色（确认框的 确定 / 取消 按钮）：红高、蓝低

实测一帧 818x647 的画面（对话框在 x 36%~66%、y 33%~75% 这块）：

    没有对话框    面板色 0.03   金色 0.00
    菜单弹出来    面板色 0.84   金色 0.00
    确认框弹出    面板色 0.74   金色 0.02

所以：面板色 > 0.55 就是「有对话框」，再加上金色 > 0.012 就是「确认框」。
这只是个便宜的前置校验——过不了就退回 OCR 慢速路径，绝不因为判断错了去乱点。
"""

from __future__ import annotations

from . import vision

# 对话框内部（不含底部「关闭」按钮）。各类对话框高度略有差别，取它们的交集：
# 实测传送菜单那份 y 0.30~0.73、确认框那份 y 0.32~0.77，交集即下面这个矩形。
PANEL_RECT = (0.36, 0.33, 0.66, 0.75)

PANEL_ON = 0.55    # 面板色占比超过这个数就算「有对话框」
GOLD_ON = 0.012    # 确认框里那两颗金色按钮

NONE = "none"
MENU = "menu"
CONFIRM = "confirm"


def _ratios(
    width: int, height: int, data: bytes, step: int = 3
) -> tuple[float, float]:
    """统计面板色 / 金色的占比。抽样步长 3，一帧不到 1 万次循环。"""
    return panel_ratio(width, height, data, PANEL_RECT, step), _gold_ratio(
        width, height, data, PANEL_RECT, step
    )


def _count(
    width: int, height: int, data: bytes,
    rect: tuple[float, float, float, float], step: int,
) -> tuple[int, int, int]:
    """在 rect（画面比例）里抽样，数「总点数 / 面板色 / 金色」。"""
    x0, y0, x1, y1 = rect
    left = max(0, min(width - 1, int(width * x0)))
    top = max(0, min(height - 1, int(height * y0)))
    right = max(left + 1, min(width, int(width * x1)))
    bottom = max(top + 1, min(height, int(height * y1)))

    total = panel = gold = 0
    row_stride = width * 4
    for y in range(top, bottom, step):
        row = y * row_stride
        for x in range(left, right, step):
            i = row + x * 4
            b = data[i]
            g = data[i + 1]
            r = data[i + 2]
            total += 1
            v = r if r > g else g
            if b > v:
                v = b
            if v <= 150:
                continue
            mn = r if r < g else g
            if b < mn:
                mn = b
            # 浅蓝面板：亮、饱和度低（用 v-mn 近似）、蓝不低于红
            if v - mn < 60 and b >= r - 10:
                panel += 1
                continue
            # 金色按钮：红高、绿中、蓝低
            if r > 170 and g > 120 and b < 110 and r - b > 80:
                gold += 1
    return total, panel, gold


def panel_ratio(
    width: int, height: int, data: bytes, rect: tuple[float, float, float, float],
    step: int = 3,
) -> float:
    """任意一块画面里「面板色」占多少（判断某种窗口开没开时用）。"""
    total, panel, _ = _count(width, height, data, rect, step)
    return panel / total if total > 0 else 0.0


def _gold_ratio(
    width: int, height: int, data: bytes, rect: tuple[float, float, float, float],
    step: int = 3,
) -> float:
    total, _, gold = _count(width, height, data, rect, step)
    return gold / total if total > 0 else 0.0


def ratios(width: int, height: int, data: bytes) -> tuple[float, float]:
    return _ratios(width, height, data)


def state(width: int, height: int, data: bytes) -> str:
    """这一帧上是「没对话框 / 菜单 / 二次确认」。"""
    panel, gold = _ratios(width, height, data)
    if panel < PANEL_ON:
        return NONE
    return CONFIRM if gold >= GOLD_ON else MENU


def state_of(hwnd: int) -> str:
    """抓一张画面直接判断（调用方要先保证窗口在前台）。"""
    width, height, data = vision.capture_for_text(hwnd)
    return state(width, height, data)


__all__ = [
    "state", "state_of", "ratios", "panel_ratio", "PANEL_RECT",
    "NONE", "MENU", "CONFIRM",
]
