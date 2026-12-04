"""按住方向键，走到地图上的指定坐标。

坐标就是右上角地图栏里的「碗子山黄金塔 (190, 45)」。读它很便宜：只剪那一小块
白底文字做纯识别（不做版面检测），实测 90~150ms，所以可以边走边读：

    读坐标 → 还差多少 → 按住方向键一小段 → 再读坐标 → 校正

默认**只管横坐标**（`fix_y=False`）：目标里的 y 只当参考，不刻意对 y。角色走位
经常被地形挡住、上下挪不动，硬要对 y 只会白等超时；实际需要的是「横坐标落在
某个区间」—— 比如 65~120 都算到位，那 tolerance 给 6 就够了（走到 ≤120 就停）。

每走一步都用真实位移反过来校正「按住 1 秒走几格」的估计，机器忙的时候游戏
走得更慢，这个估计会自己跟上；方向键和坐标轴的正负关系也会在第一次走错的
时候自动纠正并记住。

游戏读的是真实键盘状态（DirectInput），按键必须窗口在前台 —— send_key 会自己
把窗口切到前台，切不过去就报错停下，不会闭着眼睛乱走。万一按键卡住（一步
走出的距离远超估计），会立刻补发抬起事件并停下，不让角色一直跑。
"""

from __future__ import annotations

import threading
import time
import unicodedata
from typing import Callable

from . import keypress, vision

Emit = Callable[[str, object], None]

MAX_HOLD = 1.4      # 单步最多按住这么久（秒），太长容易冲过头
MIN_HOLD = 0.06
STALL_LIMIT = 3     # 连续几次一步都没挪动就当被挡住了
READ_TRIES = 4      # 读坐标最多试几次（刚切前台时画面可能还没画出来）

# 最近一次走位校准出来的速度（格/秒），上层拿它写进缓存，下次直接用
_last_speed = 0.0


def last_speed() -> float:
    return _last_speed


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").replace(" ", "")


def read_coords(
    hwnd: int, tries: int = READ_TRIES, expect_map: str = ""
) -> tuple[int, int] | None:
    """读当前坐标；读不到就等一会儿再试。

    刚从最小化切回来、或者上一帧还没画好的时候，抓到的是一张空白图，
    OCR 会返回空字符串 —— 等一会儿再来一次就好，不用当失败。

    `expect_map` 给定时还会核对地图名：抓错画面（窗口被藏起来时抓到桌面上
    别人的字）也会解析出「坐标」，那种数字拿去走位会把角色带到别处，
    所以名字对不上就当作没读到。
    """
    want = _norm(expect_map)
    for attempt in range(max(1, tries)):
        try:
            info = vision.read_map_info(hwnd)
            if not want or want in _norm(info.map_name):
                return info.x, info.y
        except Exception:  # noqa: BLE001
            pass
        if attempt + 1 >= tries:
            return None
        time.sleep(0.3)
    return None


def ensure_front(hwnd: int, tries: int = 8) -> bool:
    """把游戏窗口真正弄到最前面。

    草球伴侣平时把这些游戏窗口**隐藏**着（IsWindowVisible=False）。隐藏着的
    窗口 `GetForegroundWindow()` 也可能等于它，光看「抢到前台」会误判成功，
    结果抓图抓到的是桌面。所以每次都先 ShowWindow 把它显出来，再看它是不是
    真的露在最上面。
    """
    for attempt in range(max(1, tries)):
        vision.restore_window(hwnd)
        if keypress.force_foreground(hwnd) and keypress.on_top_of_screen(hwnd):
            time.sleep(0.25)   # 让这一帧画完
            return True
        time.sleep(0.3)
    return False


def walk_to(
    hwnd: int,
    target: tuple[int, int] | list[int],
    stop: threading.Event,
    emit: Emit,
    tolerance: int = 6,
    timeout: float = 90.0,
    speed: float = 13.0,
    fix_y: bool = False,
    expect_map: str = "",
    recover: Callable[[], bool] | None = None,
) -> bool:
    """走到 target=(x, y) 附近。

    tolerance 是允许的误差（格）。`fix_y=False` 时只看横坐标，y 不校正。
    `recover` 是「读不到坐标」时的补救动作（比如草球伴侣把窗口收起来了，
    要先点「显示」再读），返回 True 表示补救成功、可以重读一次。
    """
    global _last_speed

    tx, ty = int(target[0]), int(target[1])
    tol = max(0, int(tolerance))

    def _read(tries: int = READ_TRIES) -> tuple[int, int] | None:
        got = read_coords(hwnd, tries=tries, expect_map=expect_map)
        if got is None and recover is not None:
            try:
                if not recover():
                    return None
            except Exception:  # noqa: BLE001
                return None
            got = read_coords(hwnd, tries=tries, expect_map=expect_map)
        return got

    # 读坐标要靠抓图，抓图要求窗口在前台（不在前台要么抓黑、要么抓到别人）
    if not ensure_front(hwnd):
        emit("error", "走位：游戏窗口没露在最前面（有别的窗口压着），停下")
        return False

    # 上一轮如果被中途打断，方向键可能还压在下面，先把它们抬起来
    keypress.release_keys()

    cur = _read()
    if cur is None:
        emit("error", "走位：读不到右上角的地图坐标（窗口可能还没画出来）")
        return False

    if fix_y:
        emit("log", f"走位：当前 ({cur[0]}, {cur[1]})，目标 ({tx}, {ty})")
    else:
        emit("log", f"走位：当前 ({cur[0]}, {cur[1]})，目标横坐标 {tx}（±{tol}）")

    # DOWN 让 y 变大（屏幕坐标向下），第一次按起来不对就交换
    up_key, down_key = "UP", "DOWN"
    speed = max(3.0, float(speed))
    _last_speed = speed
    deadline = time.monotonic() + max(5.0, float(timeout))
    stalls = 0
    steps = 0

    while True:
        if stop.is_set():
            keypress.release_keys()
            return False

        dx = tx - cur[0]
        dy = ty - cur[1]
        if abs(dx) <= tol and (not fix_y or abs(dy) <= tol):
            emit("log", f"走位：已到达 ({cur[0]}, {cur[1]})")
            return True

        if time.monotonic() >= deadline:
            emit("error", f"走位超时：还差 ({dx}, {dy})，停在 ({cur[0]}, {cur[1]})")
            keypress.release_keys()
            return False

        horizontal = abs(dx) > tol
        if horizontal:
            key = "LEFT" if dx < 0 else "RIGHT"
            distance = abs(dx)
        else:
            key = up_key if dy < 0 else down_key
            distance = abs(dy)

        # 只走 75% 的估算量，宁可多读一次坐标，也别冲过头来回摆
        hold = distance / speed * 0.75
        hold = min(MAX_HOLD, max(MIN_HOLD, hold))
        if distance <= 3:
            hold = min(hold, 0.08)   # 快到位了就点一下

        ok, how = keypress.send_key(hwnd, key, hold=hold)
        if not ok:
            emit("error", f"走位：{how}")
            keypress.release_keys()
            return False
        if "窗口消息" in how:
            emit("error", f"走位：按键没真正送进游戏（{how}）")
            keypress.release_keys()
            return False

        if stop.wait(0.10):
            keypress.release_keys()
            return False
        nxt = _read(tries=2)
        if nxt is None:
            emit("error", "走位：读不到地图坐标了，停下")
            keypress.release_keys()
            return False

        moved = (nxt[0] - cur[0], nxt[1] - cur[1])
        cur = nxt
        steps += 1

        axis = 0 if horizontal else 1
        expected = speed * hold
        if abs(moved[axis]) > expected * 2.0 + 8:
            # 两种可能：速度估计偏小（机器不忙时游戏走得更快），或者按键卡住了。
            # 区别很简单：不再按任何键，隔一会儿再读一次 —— 还在动就是卡住了。
            time.sleep(0.25)
            probe = _read(tries=2)
            if probe is not None:
                drift = abs(probe[axis] - cur[axis])
                cur = probe
                if drift >= 3:
                    emit(
                        "error",
                        f"走位：没按键它还在朝一个方向跑（又挪了 {drift} 格），"
                        f"方向键卡住了，已停下并补发抬起",
                    )
                    keypress.release_keys()
                    return False
            emit(
                "log",
                f"走位：这一步走了 {abs(moved[axis])} 格（估计 {expected:.0f} 格），"
                f"按实测速度重算",
            )
            speed = min(40.0, max(5.0, abs(moved[axis]) / max(0.02, hold)))
            _last_speed = speed
            stalls = 0
            continue

        if moved[axis] == 0:
            stalls += 1
            if stalls >= STALL_LIMIT:
                emit(
                    "error",
                    f"走位：按「{key}」连着走不动，可能被挡住了"
                    f"（停在 ({cur[0]}, {cur[1]})）",
                )
                keypress.release_keys()
                return False
        else:
            stalls = 0
            unit = abs(moved[axis]) / max(0.02, hold)
            correct = (moved[axis] < 0) == (key in ("LEFT", up_key))
            if correct:
                speed = min(40.0, max(3.0, 0.6 * speed + 0.4 * unit))
            elif horizontal:
                # LEFT 应该减 x，反了说明这地图的坐标方向和预想不同
                emit("log", f"走位：按「{key}」走反了，改用另一侧")
                speed = min(40.0, max(3.0, unit))
            else:
                emit("log", "走位：上下键的方向和预想相反，已记住")
                up_key, down_key = down_key, up_key
                speed = min(40.0, max(3.0, unit))

        if steps % 3 == 0:
            emit(
                "log",
                f"走位：({cur[0]}, {cur[1]})，还差 ({tx - cur[0]}, {ty - cur[1]})",
            )
        _last_speed = speed


__all__ = ["walk_to", "read_coords", "last_speed"]
