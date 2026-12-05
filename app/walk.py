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

import os
import threading
import time
from typing import Callable

from . import keypress, locate, vision

Emit = Callable[[str, object], None]

MAX_HOLD = 1.4      # 单步最多按住这么久（秒），太长容易冲过头
MIN_HOLD = 0.06
STALL_LIMIT = 3     # 连续几次一步都没挪动就当被挡住了
READ_TRIES = 4      # 读坐标最多试几次（刚切前台时画面可能还没画出来）

# 「读不到坐标」时留证据的图放在程序目录的 debug\ 里，最多留最新的几张
DEBUG_DIR = "debug"
DEBUG_KEEP = 6
DEBUG_EVERY = 8.0   # 最少隔这么久才存一张，免得一直失败时把磁盘写满

_dump_lock = threading.Lock()
_last_dump = 0.0

# 最近一次走位校准出来的速度（格/秒），上层拿它写进缓存，下次直接用
_last_speed = 0.0


def last_speed() -> float:
    return _last_speed


def read_coords(
    hwnd: int,
    tries: int = READ_TRIES,
    expect_map: str = "",
    note: Callable[[str], None] | None = None,
    tag: str = "",
) -> tuple[int, int] | None:
    """读当前坐标；读不到就等一会儿再试。

    刚从最小化切回来、或者上一帧还没画好的时候，抓到的是一张空白图，
    OCR 会返回空字符串 —— 等一会儿再来一次就好，不用当失败。

    `expect_map` 给定时还会核对地图名：抓错画面（窗口被藏起来时抓到桌面上
    别人的字）也会解析出「坐标」，那种数字拿去走位会把角色带到别处，
    所以名字对不上就当作没读到。

    名字用 locate.same_map() 比，不要求一字不差：实测地图栏的「碗子山黄金塔」
    会被认成「碗子山苗金塔」、「蜘蛛洞六」会被认成「期间六」，硬比对会让人
    明明站在对的地图上却一直「读不到坐标」。

    `note` 是「这次到底读到了什么」的回调：失败时把认到的地名 / 坐标，或者
    「压根没读到地图栏」的原因交出去。以前这里只有一句「读不到坐标」，
    实测（2026-12-05 石碑那段连挂 5 次）根本看不出是画面没画出来、地名不像，
    还是角色躺下了 —— 现在至少有话可说，并且会顺手存一张整帧图。
    """
    tries = max(1, int(tries))
    detail = "一次都没读到地图栏"
    for attempt in range(tries):
        try:
            info = vision.read_map_info(hwnd)
            if not expect_map or locate.same_map(info.map_name, expect_map):
                return info.x, info.y
            detail = (
                f"认到的是「{info.map_name or '（地名没认出来）'}」"
                f"({info.x}, {info.y})，和「{expect_map}」不像"
            )
        except Exception as exc:  # noqa: BLE001
            detail = f"这一帧没读到地图栏（{exc}）"
        if attempt + 1 >= tries:
            break
        # 读不到通常就是「画面还没画出来 / 窗口被收起来了」。以前固定等 0.3 秒、
        # 一共才 1 秒就撒手，游戏刚从最小化回来往往要好几分钟的十几倍才重画完，
        # 于是整段白等。现在先把它重新拉一次，再把等待拉开（0.4 / 1.2 秒）。
        if attempt == 0:
            vision.restore_window(hwnd)
            time.sleep(0.4)
        else:
            time.sleep(0.6 * attempt)

    if note is not None:
        shot = _dump_once(hwnd, tag)
        text = detail + "；" + _diagnose(hwnd)
        if shot:
            text += f"；这一帧存到 {shot}"
        try:
            note(text)
        except Exception:  # noqa: BLE001
            pass
    return None


def _diagnose(hwnd: int) -> str:
    """一句话说清「画面为什么没有」：当前输入桌面 + 两路抓图各有几成亮。

    用户看到的只有「读不到坐标」。可原因差得远：锁屏（输入桌面变成
    Winlogon，两路抓图全黑）、显示器关了、窗口被收起来了、游戏在过场……
    这三种都长得一模一样，所以失败时把这几个数打出来 ——
    实测 2026-12-05 石碑那段连挂 30 秒，光看日志谁也说不清是哪一种。
    """
    parts: list[str] = []
    try:
        desk = vision.input_desktop_name() or "取不到"
        if desk.lower() != "default":
            parts.append(f"输入桌面={desk}（锁屏了，抓不到游戏画面）")
        else:
            parts.append("输入桌面=Default（没锁屏）")
    except Exception:  # noqa: BLE001
        parts.append("输入桌面取不到")
    for name, grab in (
        ("相机A PrintWindow", vision.capture_window),
        ("相机B 屏幕抓取", vision.capture_quick),
    ):
        try:
            width, height, data = grab(hwnd)
            parts.append(f"{name} 亮 {vision.lit_ratio(width, height, data) * 100:.1f}%")
        except Exception as exc:  # noqa: BLE001
            parts.append(f"{name} 失败（{exc}）")
    return " · ".join(parts)


def _dump_once(hwnd: int, tag: str = "") -> str:
    """读不到坐标时存一张整帧图，返回路径（存不了就返回空串）。

    「读不到坐标」的日志只有一句话，事后分不清是弹窗挡住、过场没画完、
    还是角色躺下了。留张图，下次直接打开看。8 秒内只存一张、只留最新 6 张。
    """
    global _last_dump
    now = time.monotonic()
    with _dump_lock:
        if now - _last_dump < DEBUG_EVERY:
            return ""
        _last_dump = now
    try:
        from . import config

        folder = os.path.join(config.project_root(), DEBUG_DIR)
        os.makedirs(folder, exist_ok=True)
        name = f"{time.strftime('%m%d-%H%M%S')}-{tag or hwnd}.bmp"
        target = os.path.join(folder, name)
        if not vision.dump_frame(hwnd, target):
            return ""
        shots = sorted(
            (os.path.join(folder, f) for f in os.listdir(folder)
             if f.lower().endswith(".bmp")),
            key=os.path.getmtime,
        )
        for old in shots[:-DEBUG_KEEP]:
            try:
                os.remove(old)
            except OSError:
                pass
        return target
    except Exception:  # noqa: BLE001
        return ""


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
        got = read_coords(
            hwnd, tries=tries, expect_map=expect_map,
            note=lambda why: emit("log", f"走位：{why}"),
        )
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
