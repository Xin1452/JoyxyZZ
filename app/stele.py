"""碗子山黄金塔 —— 往石碑的裂缝里塞信纸（「妖界书信」任务）。

用户约定（2026-12-03）：找石碑不靠「挪鼠标点击点」的像素级扫描，而是**移动角色**：

    先把角色走到横坐标 0~30 这个范围 → 在石碑固定点右键
    点不到 → 角色往左走约 10 个横坐标单位 → 再右键同一个固定点
    还不行就一档一档继续往左（默认最多 5 档），直到「石碑」菜单弹出来

用户约定（2026-12-04）：**第五步卖完垃圾后角色往往没在预想位置**，所以正式找石碑
之前必须先做一次前置走位 —— 把角色至少走到 (35, 24)，确认横坐标 **≤35** 才允许
开始找石碑。走位容差是对称的，走到 35 附近可能停在 36~40，所以走完必须再读一次
坐标，还不满足就换个更靠左的目标再走一轮（最多 3 轮）。找石碑档位的起点也会被
压到 ≤35，避免把刚走到位的角色又拉回右边。

站位一变，画面就跟着平移，固定点自然对上石碑；所以「点不到」的正确反应是
让角色走，而不是把鼠标往左挪 10 像素。原来那套 10px 细扫已经删掉。

用户约定（2026-12-05）：固定点的**高度**要按实测重新标（原来点的是石碑下方的
石台），而且相机随角色 y 上下平移，石碑在屏幕上会上下飘几十像素，所以每档不再
是「同一点连按几次」，而是**同一点上下几个高度各点一次**（`PROBE_DY`），
点开之后记住真正有效的那个高度，后面正式塞信纸都用它。

    右键石碑 →「石碑上的裂缝」→ 第一次还要点「接受」
    再右键石碑 →「石碑上的裂缝」→ 窗口里出现「你将信纸塞到缝中」「妖界书信 1/1」

菜单 / 确认框 / 结果窗口还是那套浅蓝面板，所以「窗口开没开」数像素就行
（几十毫秒）；只有「点的是哪一行」「这一步成没成」才认字。
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

from . import detect, locate, mouse, routecache, sell, walk

Emit = Callable[[str, object], None]

MAP_NAME = "碗子山黄金塔"

# 石碑**刻字面板中部**（画面比例）。2026-12-05 按 800x600 截图重新标定：
# 石碑面板横向约 115~215px、纵向约 170~345px，中点 (165, 258) → (0.206, 0.430)。
# 旧值 0.595 点在了石碑下方的石台/台阶上（比面板低 100 多像素），右键当然没反应。
STELE_PT = (0.210, 0.455)

# 固定点在**上下几个高度**各试一次（画面比例偏移）。相机跟着角色走，角色 y 差
# 几格、站位不同，石碑在屏幕上就上下飘几十像素；只认一个高度很容易一整档都点空
# （2026-12-05 那次 5 次全点在石碑下方）。所以把「同一点连按 5 次」改成
# 「同一点上下 5 个高度各按一次」，耗时不变、容错大一圈。
PROBE_DY = (0.0, -0.06, 0.06, -0.12, 0.12)
# 站位：用户给的横坐标范围是 0~30。默认取 25，往左 10/20 格后是 15/5，
# 三档都还落在 0~30 内；再往左会走出地图（x<0）就停。y 不管。
WALK_TARGET = (25, 26)
WALK_TOLERANCE = 15     # 走位没走准时，差 15 格内也认（宽松兜底）
WALK_CLOSE = 5          # 真要挪的时候收到 ±5 格，保证「左移 10 格」是新位置

# 卖完垃圾之后、找石碑之前的**强制前置走位**：至少走到 (35, 24)，
# 并且横坐标必须 ≤35 才允许开始找石碑。可在 config.json 的 stele_entry 里改。
ENTRY_TARGET = (35, 24)

# 右键没弹出石碑菜单时，让**角色**往左走这么多横坐标单位再试（不是像素！）。
# 默认一档 10 格、最多 5 档；两项都能在 config.json 里改。
NUDGE_UNITS = 10
NUDGE_STEPS = 5

# 菜单里的那一行。OCR 偶尔认掉一个字，所以给几个写法。
CRACK = ("石碑上的裂缝", "石碑上的缝", "石碑上的裂")
ACCEPT = "接受"
CONTINUE = "继续"   # 结果窗口底部那颗按钮
FINISH = "完成"     # 点完「继续」之后那段剧情的按钮
DONE_MARKS = ("妖界书信", "信纸塞", "塞到缝")
# 点「继续」之后新弹出来的那段剧情（「……你走了进去……」）
STORY_MARKS = ("秘道", "走了进去", "信纸消失", "巨响")

# 菜单窗口：标题在 y 0.32，两行文字在 y 0.42~0.48，底部「关闭」在 y 0.74
MENU_ROI = (0.28, 0.30, 0.74, 0.50)
# 二次确认框：「接受 / 取消」两颗金色按钮在 y 0.74 左右
CONFIRM_ROI = (0.26, 0.62, 0.78, 0.86)
# 结果窗口的正文（「你将信纸塞到缝中」「妖界书信 1/1」）
RESULT_ROI = (0.24, 0.30, 0.76, 0.64)
# 底部「关闭」按钮
CLOSE_ROI = (0.30, 0.60, 0.85, 0.90)

# 别把这些当成要点/要找的东西
LINE_EXCLUDE = ("你看到", "恰好", "塞进去")
CONFIRM_EXCLUDE = ("要不要", "试试")


def _point(options: dict) -> tuple[float, float]:
    raw = options.get("point")
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        try:
            x, y = float(raw[0]), float(raw[1])
            if 0.0 < x < 1.0 and 0.0 < y < 1.0:
                return x, y
        except (TypeError, ValueError):
            pass
    return STELE_PT


def _find_crack(
    hwnd: int, stop: threading.Event, timeout: float = 4.0
) -> tuple[locate.Block | None, tuple[int, int]]:
    """在菜单里找「石碑上的裂缝」那一行。"""
    deadline = time.monotonic() + max(0.6, timeout)
    size: tuple[int, int] = (0, 0)
    while True:
        if stop.is_set():
            return None, size
        cw, ch, data = sell._shot(hwnd)
        size = (cw, ch)
        blocks = locate.ocr_blocks(cw, ch, data, MENU_ROI)
        for keyword in CRACK:
            block = locate.pick(blocks, keyword, exclude=LINE_EXCLUDE, prefer="top")
            if block is not None:
                return block, size
        if time.monotonic() >= deadline:
            return None, size
        stop.wait(0.3)


def _click_block(
    hwnd: int,
    who: str,
    emit: Emit,
    block: locate.Block,
    size: tuple[int, int],
    label: str = "",
) -> bool:
    ok, how = mouse.click(
        hwnd, size[0], size[1], block.cx, block.cy, "left", restore=False
    )
    if not ok:
        emit("error", f"{who}：{how}")
        return False
    mouse.park(hwnd)
    emit("log", f"{who}：点了「{block.text}」{label}")
    return True


def _probe_points(
    point: tuple[float, float], tries: int
) -> list[tuple[float, float]]:
    """固定点 + 上下几个高度，凑够 `tries` 个候选点（用完就循环）。"""
    n = max(1, int(tries or 1))
    out: list[tuple[float, float]] = []
    for dy in PROBE_DY:
        y = min(0.92, max(0.10, point[1] + dy))
        out.append((point[0], y))
    while len(out) < n:
        out.append(out[len(out) % len(PROBE_DY)])
    return out[:n]


def _open_menu(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    point: tuple[float, float],
    timeout: float = 1.6,
    retries: int = 5,
) -> tuple[tuple[int, int], tuple[float, float]] | None:
    """在石碑固定点附近右键，直到「石碑」菜单真的弹出来。

    返回 (截图尺寸, 真正点开菜单的那个点)。用户约定：**不做像素级扫描**，
    只在这个点、以及它上下几个高度上试（`PROBE_DY`）。点不到石碑时由上层
    `_find_stele_spot` 移动角色换站位；这一档失败不报 error，交给档位循环判断。
    """
    points = _probe_points(point, retries)
    for attempt, (px, py) in enumerate(points, 1):
        if stop.is_set():
            return None
        try:
            cw, ch, _ = sell._shot(hwnd)
        except RuntimeError as exc:
            # 前台偶发被别的窗口压住：这一下先不点（不闭着眼睛乱点）
            emit("log", f"{who}：{exc}，这一下先不点，等一下再试")
            if stop.wait(1.0):
                return None
            continue
        cx, cy = px * cw, py * ch
        ok, how = mouse.click(hwnd, cw, ch, cx, cy, "right", restore=False)
        if not ok:
            emit("error", f"{who}：{how}")
            return None
        mouse.park(hwnd)
        if attempt == 1:
            emit("action", f"{who}：右键点石碑 ({cx:.0f}, {cy:.0f})")
        else:
            dy = py - point[1]
            hint = "换同一高度"
            if dy < -0.005:
                hint = f"往上试一档（{py:.2f} 屏高）"
            elif dy > 0.005:
                hint = f"往下试一档（{py:.2f} 屏高）"
            emit(
                "log",
                f"{who}：这个高度没点到石碑，{hint}再点一次"
                f"（第 {attempt}/{len(points)} 次）",
            )

        # 先数像素看窗口出来没有（几十毫秒），出来了再认字确认是哪块石碑
        opened = False
        deadline = time.monotonic() + max(0.8, timeout)
        while time.monotonic() < deadline:
            if stop.is_set():
                return None
            if detect.state_of(hwnd) != detect.NONE:
                opened = True
                break
            stop.wait(0.18)
        if not opened:
            continue

        line, size = _find_crack(hwnd, stop, timeout=2.5)
        if line is not None:
            emit("log", f"{who}：石碑菜单已弹出（认到「{line.text}」）")
            return size, (px, py)

        # 弹出来的是别的窗口（不小心点到别的东西了）：先关掉，再试下一个位置
        emit("log", f"{who}：弹出的是别的窗口，先关掉")
        sell._esc(hwnd, who, stop, emit, retries=retries)
    return None


def _entry(options: dict) -> tuple[int, int]:
    """卖完垃圾后的前置走位目标；x 同时是「开始找石碑」的横坐标上限。"""
    raw = options.get("entry")
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        try:
            x, y = int(raw[0]), int(raw[1])
            if 0 <= x <= 9999 and 0 <= y <= 9999:
                return x, y
        except (TypeError, ValueError):
            pass
    return ENTRY_TARGET


def _ensure_entry(
    hwnd: int, who: str, stop: threading.Event, emit: Emit,
    max_x: int, y: int,
) -> bool:
    """卖垃圾收尾后站位不可信：先走到 (max_x, y) 附近，确认 x ≤ max_x 才继续。

    只管横坐标（y 不刻意对）。`walk_to` 的容差是对称的，目标 35 时可能停在
    36~40，所以每轮走完都要再读一次坐标；仍超标就换个更靠左的目标再走一轮，
    最多 3 轮。读不到坐标先切一次前台重读，还读不到就报错停下，不闭着眼睛走位。
    """
    def _read() -> tuple[int, int] | None:
        def _note(why: str) -> None:
            emit("log", f"{who}：{why}")

        got = walk.read_coords(hwnd, tries=3, expect_map=MAP_NAME, note=_note)
        if got is None:
            walk.ensure_front(hwnd)
            got = walk.read_coords(hwnd, tries=3, expect_map=MAP_NAME, note=_note)
        return got

    for round_no in range(1, 4):
        if stop.is_set():
            return False
        cur = _read()
        if cur is None:
            emit(
                "error",
                f"{who}：找石碑之前读不到当前坐标，先停下（不闭着眼睛走位）",
            )
            return False
        if cur[0] <= max_x:
            emit(
                "log",
                f"{who}：已经站在 ({cur[0]}, {cur[1]})，横坐标 ≤{max_x}，"
                "可以开始找石碑",
            )
            return True
        # 第一轮按约定走到 (35,24)；还超标就一档比一档往左收，保证最终 ≤max_x
        want_x = max_x if round_no == 1 else max_x - 6 * (round_no - 1)
        tol = 5 if round_no == 1 else 3
        emit(
            "action",
            f"{who}：卖完垃圾先走到 ({want_x}, {y}) 附近，现在 x={cur[0]}，"
            f"要求 x≤{max_x} 才开始找石碑（第 {round_no}/3 轮）",
        )
        arrived = walk.walk_to(
            hwnd, (want_x, y), stop, emit,
            tolerance=tol, timeout=45.0,
            speed=routecache.walk_speed(13.0), expect_map=MAP_NAME,
            recover=lambda: walk.ensure_front(hwnd),
        )
        if walk.last_speed() >= 3.0:
            routecache.set_walk_speed(walk.last_speed())
        if stop.is_set():
            return False
        if not arrived:
            emit("error", f"{who}：没走到 ({max_x}, {y}) 附近，找石碑前先停下")
            return False
    emit("error", f"{who}：走了 3 轮横坐标还是 >{max_x}，先停下")
    return False


def _walk_to_x(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    want_x: int,
    y: int,
    tolerance: int = WALK_CLOSE,
) -> bool:
    """把角色的横坐标收到 want_x 附近（y 不管）。用真实方向键走位。"""
    def _note(why: str) -> None:
        emit("log", f"{who}：{why}")

    cur = walk.read_coords(hwnd, expect_map=MAP_NAME, tries=2, note=_note)
    if cur is not None and abs(cur[0] - want_x) <= tolerance:
        emit("log", f"{who}：已经站在 ({cur[0]}, {cur[1]})，不用再挪")
        return True
    if cur is not None:
        emit("action", f"{who}：把角色走到横坐标 {want_x} 附近（现在 {cur[0]}）")
    arrived = walk.walk_to(
        hwnd, (want_x, y), stop, emit,
        tolerance=tolerance, timeout=45.0,
        speed=routecache.walk_speed(13.0), expect_map=MAP_NAME,
    )
    if walk.last_speed() >= 3.0:
        routecache.set_walk_speed(walk.last_speed())
    if not arrived:
        now = walk.read_coords(hwnd, expect_map=MAP_NAME, tries=2, note=_note)
        if now is None or abs(now[0] - want_x) > WALK_TOLERANCE:
            emit("error", f"{who}：没走到横坐标 {want_x} 附近，先停下")
            return False
        emit("log", f"{who}：停在 ({now[0]}, {now[1]})，在容差内，继续")
    return not stop.is_set()


def _probe_stele(
    hwnd: int, who: str, stop: threading.Event, emit: Emit,
    point: tuple[float, float], retries: int = 5,
) -> tuple[float, float] | None:
    """在当前站位试一次右键：能弹出石碑菜单就把窗口收掉，返回有效的那个点。"""
    got = _open_menu(hwnd, who, stop, emit, point, retries=retries)
    if got is None:
        return None
    _, used = got
    sell._esc(hwnd, who, stop, emit, retries=retries)
    return used


def _find_stele_spot(
    hwnd: int, who: str, stop: threading.Event, emit: Emit,
    point: tuple[float, float], base_x: int, y: int,
    nudge_units: int, nudge_steps: int, retries: int = 5,
) -> tuple[float, float] | None:
    """走位到 0~30 找石碑；点不到就让角色往左 nudge_units 格一档一档试。

    返回真正能点开石碑菜单的那个点（试探窗口已收掉，可以正式跑两轮塞信纸）；
    返回 None 表示所有档位都没点到。
    """
    for step in range(max(0, nudge_steps) + 1):
        if stop.is_set():
            return None
        want_x = base_x - nudge_units * step
        if want_x < 0:
            emit("log", f"{who}：横坐标已经到 0 了，不能再往左走")
            break
        if step == 0:
            emit(
                "action",
                f"{who}：开始找石碑（这一档目标横坐标 {want_x}）",
            )
        else:
            emit(
                "action",
                f"{who}：石碑还是点不到，角色往左走 {nudge_units} 个横坐标，"
                f"目标 {want_x}",
            )
        if not _walk_to_x(hwnd, who, stop, emit, want_x, y):
            return None
        used = _probe_stele(hwnd, who, stop, emit, point, retries=retries)
        if used is not None:
            emit(
                "log",
                f"{who}：在横坐标 {want_x} 附近点到了石碑"
                f"（点 {used[0]:.2f}, {used[1]:.2f}）",
            )
            return used
        emit("log", f"{who}：横坐标 {want_x} 这一档没点到石碑")
    emit(
        "error",
        f"{who}：从横坐标 {base_x} 起往左试了 {nudge_steps} 档"
        f"（每档 {nudge_units} 格）都没点到石碑",
    )
    return None


def _click_confirm(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    keyword: str,
    timeout: float,
) -> bool:
    """点确认框左边那颗按钮（「接受」或「继续」）。

    找到就点并返回 True；没找到返回 False，不报错（由调用方决定算不算失败）。
    """
    block, size = locate.find(
        hwnd, keyword, CONFIRM_ROI, timeout=timeout, interval=0.3,
        exclude=CONFIRM_EXCLUDE, stop=stop,
    )
    if block is None:
        return False
    # 「接受」「取消」经常被认成一整块，那就按位置取左边那颗按钮
    text = locate.normalize(block.text)
    x = block.left + block.width * 0.25 if "取消" in text else block.cx
    ok, how = mouse.click(hwnd, size[0], size[1], x, block.cy, "left", restore=False)
    if not ok:
        emit("error", f"{who}：{how}")
        return False
    mouse.park(hwnd)
    emit("log", f"{who}：点了「{keyword}」")
    return True


def _wait_done(hwnd: int, stop: threading.Event, timeout: float = 6.0) -> bool:
    """第二轮点完裂缝后，等窗口里出现「你将信纸塞到缝中」。"""
    deadline = time.monotonic() + max(1.0, timeout)
    while True:
        if stop.is_set():
            return False
        cw, ch, data = sell._shot(hwnd)
        blocks = locate.ocr_blocks(cw, ch, data, RESULT_ROI)
        joined = " ".join(locate.normalize(b.text) for b in blocks)
        if any(locate.similar(joined, mark) for mark in DONE_MARKS):
            return True
        if time.monotonic() >= deadline:
            return False
        stop.wait(0.4)


def _wait_story(hwnd: int, stop: threading.Event, timeout: float = 8.0) -> bool:
    """点完「继续」之后，等那段新剧情出现。"""
    deadline = time.monotonic() + max(1.0, timeout)
    while True:
        if stop.is_set():
            return False
        cw, ch, data = sell._shot(hwnd)
        blocks = locate.ocr_blocks(cw, ch, data, RESULT_ROI)
        joined = " ".join(locate.normalize(b.text) for b in blocks)
        if any(locate.similar(joined, mark) for mark in STORY_MARKS):
            return True
        if time.monotonic() >= deadline:
            return False
        stop.wait(0.4)


def _close_window(
    hwnd: int, who: str, stop: threading.Event, emit: Emit,
    retries: int = 5,
) -> None:
    """结果看完就把窗口关掉（点「关闭」，认不出再按 ESC）。"""
    try:
        if not sell._state(hwnd)[0]:
            return
        block, size = locate.find(
            hwnd, "关闭", CLOSE_ROI, timeout=2.5, interval=0.3, stop=stop
        )
        if block is not None:
            if _click_block(hwnd, who, emit, block, size):
                stop.wait(0.8)
            return
        sell._esc(hwnd, who, stop, emit, retries=retries)
    except Exception:  # noqa: BLE001
        pass


def _round(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    point: tuple[float, float],
    ui_wait: float,
    want_accept: bool,
    retries: int = 5,
) -> bool:
    """一轮：右键石碑 → 点「石碑上的裂缝」→（要的话）点「接受」。"""
    got = _open_menu(hwnd, who, stop, emit, point, retries=retries)
    if got is None:
        emit("error", f"{who}：石碑菜单没弹出来，这一轮停下")
        return False
    size, _used = got

    line, size = _find_crack(hwnd, stop, timeout=3.0)
    if line is None:
        sell._dump(hwnd, who, emit, "菜单里没认出「石碑上的裂缝」")
        return False
    if not _click_block(hwnd, who, emit, line, size):
        return False
    if stop.wait(ui_wait):
        return False

    if not want_accept:
        return True   # 第二轮点完裂缝直接出结果，等着点「继续」就行

    if not _click_confirm(hwnd, who, stop, emit, ACCEPT, 6.0):
        sell._dump(hwnd, who, emit, "点完「石碑上的裂缝」没等到「接受」")
        return False
    return not stop.wait(ui_wait + 0.6)


def run(
    hwnd: int, who: str, stop: threading.Event, emit: Emit, options: dict
) -> bool:
    """走位找石碑 → 右键 → 塞信纸 → 再塞一次。返回是否全部走完。"""
    ui_wait = max(0.3, float(options.get("ui_wait", 0.7) or 0.7))
    point = _point(options)
    try:
        nudge_units = int(options.get("nudge_units", NUDGE_UNITS))
    except (TypeError, ValueError):
        nudge_units = NUDGE_UNITS
    nudge_units = max(1, min(30, nudge_units))
    try:
        nudge_steps = int(options.get("nudge_steps", NUDGE_STEPS))
    except (TypeError, ValueError):
        nudge_steps = NUDGE_STEPS
    nudge_steps = max(0, min(10, nudge_steps))
    try:
        retries = int(options.get("retries", 5) or 5)
    except (TypeError, ValueError):
        retries = 5
    retries = max(1, min(10, retries))

    target = options.get("walk")
    if not (isinstance(target, (list, tuple)) and len(target) == 2):
        target = WALK_TARGET
    try:
        tx, ty = int(target[0]), int(target[1])
    except (TypeError, ValueError):
        tx, ty = WALK_TARGET
    ex, ey = _entry(options)

    try:
        # 0. 清场：上一步留下的窗口会挡住石碑
        if not sell._clear(hwnd, who, stop, emit, retries=retries):
            return False

        # 0.5 第五步卖完垃圾后角色常常没在预想位置：先强制收到 (ex, ey) 附近，
        #     确认 x≤ex 才允许开始找石碑（用户约定 2026-12-04）
        if not _ensure_entry(hwnd, who, stop, emit, ex, ey):
            return False

        # 找点第一档不能超过前置上限，否则会把刚走到位的角色又拉回右边
        base_x = min(tx, ex)
        if base_x != tx:
            emit(
                "log",
                f"{who}：找石碑起点 {tx} 超过前置上限 {ex}，改用 {base_x}",
            )

        # 1. 站位 + 找石碑：先走到横坐标 0~30 范围，点不到就让**角色**往左
        #    nudge_units 格一档一档试（用户约定，替代原来的 10px 像素细扫）。
        #    返回的是真正点开了菜单的那个点（含上下试出来的高度），后面两轮都用它。
        used = _find_stele_spot(
            hwnd, who, stop, emit, point, base_x, ty,
            nudge_units, nudge_steps, retries,
        )
        if used is None:
            return False
        if tuple(round(v, 3) for v in used) != tuple(round(v, 3) for v in point):
            emit(
                "log",
                f"{who}：石碑固定点改用 ({used[0]:.3f}, {used[1]:.3f}) 这个高度",
            )
        point = used
        # 试探时弹出的菜单已经收掉，正式开跑前再清一次场
        if not sell._clear(hwnd, who, stop, emit, retries=retries):
            return False

        # 2. 第一轮：右键 → 点裂缝 → 接受
        if not _round(
            hwnd, who, stop, emit, point, ui_wait,
            want_accept=True, retries=retries,
        ):
            return False

        # 3. 第二轮：右键 → 再点一次裂缝，这次窗口里会出现「你将信纸塞到缝中」
        if not _round(
            hwnd, who, stop, emit, point, ui_wait,
            want_accept=False, retries=retries,
        ):
            return False
        if not _wait_done(hwnd, stop):
            sell._dump(hwnd, who, emit, "第二次点「石碑上的裂缝」没看到「妖界书信」")
            return False
        emit("log", f"{who}：窗口里出现了「妖界书信 1/1」")

        # 4. 点「继续」交任务
        if not _click_confirm(hwnd, who, stop, emit, CONTINUE, 6.0):
            sell._dump(hwnd, who, emit, "结果窗口里没认出「继续」")
            return False
        if stop.wait(ui_wait + 0.6):
            return False

        # 5. 又弹一段剧情（「……你走了进去……」），点「完成」
        if not _wait_story(hwnd, stop):
            sell._dump(hwnd, who, emit, "点完「继续」没等到下一段剧情")
            return False
        if not _click_confirm(hwnd, who, stop, emit, FINISH, 6.0):
            sell._dump(hwnd, who, emit, "剧情窗口里没认出「完成」")
            return False
        if stop.wait(ui_wait + 1.5):
            return False

        # 6. 收尾：还有窗口就关掉（点「完成」之后多半已经进秘道了）
        _close_window(hwnd, who, stop, emit, retries=retries)
    except RuntimeError as exc:
        emit("error", f"{who}：{exc}")
        return False
    except Exception as exc:  # noqa: BLE001
        emit("error", f"{who}：石碑任务失败：{exc}")
        return False

    emit("action", f"{who}：信纸已经塞进石碑的裂缝里了")
    return True


# ------------------------------------------------------------------ 后台线程


class SteleRunner:
    """一次「石碑塞信纸」任务，跑在后台线程里，进度通过队列回传。"""

    def __init__(
        self,
        targets_getter: Callable[[], list[str]],
        window_timeout: float = 10.0,
    ) -> None:
        self._targets_getter = targets_getter
        self.window_timeout = window_timeout
        self._queue: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pid = 0
        self._opts: dict[str, object] = {}

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self, pid: int, options: dict[str, object]) -> bool:
        if self.running:
            return False
        self._pid = pid
        self._opts = options
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="stele-runner", daemon=True
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def drain(self) -> list[tuple[str, object]]:
        items: list[tuple[str, object]] = []
        while True:
            try:
                items.append(self._queue.get_nowait())
            except queue.Empty:
                return items

    def _emit(self, kind: str, payload: object) -> None:
        self._queue.put((kind, payload))

    def _run(self) -> None:
        spot = mouse.cursor_pos()
        try:
            self._pipeline()
        except sell.vision.DependencyMissing as exc:
            self._emit("error", str(exc))
        except Exception as exc:  # noqa: BLE001
            self._emit("error", f"石碑任务失败：{exc}")
        finally:
            try:
                mouse.move_cursor(*spot)
            except Exception:  # noqa: BLE001
                pass
            self._emit("done", None)

    def _pipeline(self) -> None:
        opts = self._opts
        panel = sell.gamewindow.panel_of(self._pid, self._targets_getter)
        if panel is None:
            self._emit("error", "这一行的草球伴侣已经不在运行了")
            return
        who = str(opts.get("who") or panel.name or f"PID {panel.pid}")
        if not panel.name:
            self._emit("error", f"{who}：读不到角色名，不知道哪个游戏窗口是它的")
            return
        if not sell.automation.is_elevated():
            self._emit(
                "error",
                "权限不足：点游戏画面里的鼠标要求本程序和游戏一样以管理员身份运行。"
                "请关掉后用「运行.bat」重新启动（会自动提权）。",
            )
            return

        hwnd = sell.gamewindow.prepare(
            panel, who, self._stop, self._emit, self.window_timeout
        )
        if not hwnd:
            self._emit("error", f"{who}：没找到它的游戏窗口，可能这个角色还没进游戏")
            return
        if self._stop.is_set():
            return

        if run(hwnd, who, self._stop, self._emit, opts):
            self._report_map(hwnd, who)

    def _report_map(self, hwnd: int, who: str) -> None:
        try:
            info = sell.vision.read_map_info(hwnd)
        except Exception:  # noqa: BLE001
            return
        self._emit("arrived", (who, info))


__all__ = [
    "SteleRunner", "run", "STELE_PT", "WALK_TARGET", "ENTRY_TARGET", "MAP_NAME",
]
