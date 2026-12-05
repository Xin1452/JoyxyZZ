"""蜘蛛洞六 —— 跑到指定的层数（第 1 层在最下面，第 5 层在最上面）。

用户给的规律（2026-12-03 口述）：

    1 层 y=32，传送点在最右边 (147, 32)
    2 层 y=46，传送点在最左边 (23, 45)
    3 层 y=60，传送点在最右边 (133, 60)
    4 层 y=73，传送点在最左边 (26, 73)
    5 层 y=90，传送点是摆设（按了没用）

在某一层的传送点上按方向键「上」，就上到下一层。所以「去第 N 层」= 从当前层
开始，一层一层往上走：走到本层传送点 → 按上 → 用 y 落到下一层的值确认。

认层用 y（误差 ±2）：y 就是「现在在第几层」的唯一凭据，比认图稳得多。
往右 x 增加、往左 x 减少，走位照旧只用横坐标。
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import Callable

from . import keypress, routecache, sell, walk

Emit = Callable[[str, object], None]

MAP_NAME = "蜘蛛洞六"

# y 的容差：用户说 ±2
Y_TOLERANCE = 2
# 走到传送点横坐标的容差（格）。实测 2 格按上去没反应，收到 1
PORTAL_TOLERANCE = 1
# 上行键
UP_KEY = "UP"
# 按完「上」等多久再读坐标（等新一层加载完）
STEP_WAIT = 2.5
# 按上没反应时，横坐标往左右各挪几格再试（0 = 原位置）
# 用户 2026-12-03：没传送就左右挪 1~2 个坐标点重按
MICRO_OFFSETS: tuple[int, ...] = (0, 1, -1, 2, -2)
# 一层最多试几次
STEP_TRIES = len(MICRO_OFFSETS)

# 到了目标层之后的收尾：2/4 层往右挪、3/5 层往左挪（1 层不用挪）
# 挪多少格是可配的（config.json 的 tower_shift），这里只是默认值
SHIFT_DISTANCE = 30
SHIFT_SIDE: dict[int, str] = {2: "RIGHT", 4: "RIGHT", 3: "LEFT", 5: "LEFT"}
# 收尾走位的容差（格）与超时（秒）
SHIFT_TOLERANCE = 2
SHIFT_TIMEOUT = 45.0
# 等 y 变成下一层的值最多等多久（秒）
FLOOR_WAIT = 5.0
# 走位最多花多久（秒），一层最宽 130 格
WALK_TIMEOUT = 40.0


@dataclass(frozen=True)
class Floor:
    level: int
    y: int
    portal: tuple[int, int] | None   # (x, y)；第 5 层没有传送点


FLOORS: tuple[Floor, ...] = (
    Floor(1, 32, (147, 32)),
    Floor(2, 46, (23, 45)),
    Floor(3, 60, (133, 60)),
    Floor(4, 73, (26, 73)),
    Floor(5, 90, None),
)

TOP_FLOOR = FLOORS[-1].level


def floor_of(y: int, tolerance: int = Y_TOLERANCE) -> int | None:
    """按 y 判断在第几层；对不上任何一层返回 None。"""
    for floor in FLOORS:
        if abs(y - floor.y) <= tolerance:
            return floor.level
    return None


def floor_at(level: int) -> Floor | None:
    for floor in FLOORS:
        if floor.level == level:
            return floor
    return None


def _read(
    hwnd: int,
    who: str = "",
    panel: object = None,
    stop: threading.Event | None = None,
    emit: Emit | None = None,
    tries: int = 3,
) -> tuple[int, int] | None:
    """读坐标，并核对地图名必须是「蜘蛛洞六」。

    按「上」传送之后，草球伴侣经常把游戏窗口又收起来（IsWindowVisible=False），
    这时抓出来是黑图、OCR 什么都认不到。所以读不到就点一下「显示」再读一次。
    """
    cur = walk.read_coords(
        hwnd, tries=tries, expect_map=MAP_NAME,
        note=(lambda why: emit("log", f"{who}：{why}")) if emit else None,
    )
    if cur is not None:
        return cur
    if panel is None or stop is None or emit is None:
        return None
    if sell.vision.find_game_window(who):
        return None

    emit("log", f"{who}：窗口被收起来了，点一下「显示」再读坐标")
    sell.gamewindow.ensure_shown(who, panel.button, stop, emit, 8.0)
    return walk.read_coords(
        hwnd, tries=tries, expect_map=MAP_NAME,
        note=lambda why: emit("log", f"{who}：{why}"),
    )


def _map_name(hwnd: int) -> str:
    try:
        return (sell.vision.read_map_info(hwnd).map_name or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _recover(hwnd: int, who: str, panel: object, stop: threading.Event,
             emit: Emit):
    """走位读到一半读不到坐标时的补救：点「显示」把窗口叫回来再拉到最前。"""
    if panel is None:
        return None

    def _do() -> bool:
        emit("log", f"{who}：走位时窗口被收起来了，点一下「显示」再继续")
        shown = sell.gamewindow.ensure_shown(
            who, getattr(panel, "button", None), stop, emit, 8.0
        )
        if not shown:
            return False
        return walk.ensure_front(hwnd)

    return _do


def _approach(
    hwnd: int, who: str, stop: threading.Event, emit: Emit,
    x: int, y: int, tolerance: int, speed: float, panel: object = None,
    exact: bool = False,
) -> bool:
    """把横坐标收到 x±tolerance；已经在里面就不动。

    `exact=True` 时不接受容差（微调 1~2 格时用）：差 1 格也要真的走过去，
    否则「已经在附近」会直接跳过，等于没微调。
    """
    tol = 0 if exact else tolerance
    cur = _read(hwnd, who, panel, stop, emit)
    if cur is None:
        emit("error", f"{who}：读不到坐标，确认一下角色是不是在「{MAP_NAME}」里")
        return False
    if abs(cur[0] - x) <= tol:
        emit("log", f"{who}：已经在传送点附近 ({cur[0]}, {cur[1]})，不用再挪")
        return True

    side = "右" if cur[0] < x else "左"
    where = f"横坐标 {x}" if exact else f"横坐标 {x}（容差 {x - tol}~{x + tol}）"
    emit("action", f"{who}：往{side}走到{where}，现在 {cur[0]}")
    arrived = walk.walk_to(
        hwnd, (x, y), stop, emit,
        tolerance=tol, timeout=WALK_TIMEOUT, speed=speed,
        expect_map=MAP_NAME, recover=_recover(hwnd, who, panel, stop, emit),
    )
    if walk.last_speed() >= 3.0:
        routecache.set_walk_speed(walk.last_speed())
    if not arrived:
        emit("error", f"{who}：没走到横坐标 {x} 附近")
    return arrived


def _press_up(hwnd: int, who: str, stop: threading.Event, emit: Emit) -> bool:
    keypress.release_keys()
    stop.wait(0.12)
    emit("action", f"{who}：按 {UP_KEY} 去上一层")
    ok, how = keypress.send_key(hwnd, UP_KEY, hold=0.07)
    if not ok:
        emit("error", f"{who}：{how}")
        return False
    if "窗口消息" in how:
        emit("error", f"{who}：{UP_KEY} 没真正送进游戏（{how}）")
        return False
    emit("log", f"{who}：{UP_KEY} 已发送（{how}）")
    return True


def _wait_floor(
    hwnd: int, level: int, stop: threading.Event, timeout: float = FLOOR_WAIT,
    who: str = "", panel: object = None, emit: Emit | None = None,
) -> tuple[int, int] | None:
    """等 y 落到第 level 层；等到了返回坐标，超时返回 None。"""
    deadline = time.monotonic() + max(1.0, timeout)
    while True:
        if stop.is_set():
            return None
        cur = _read(hwnd, who, panel, stop, emit, tries=2)
        if cur is not None and floor_of(cur[1]) == level:
            return cur
        if time.monotonic() >= deadline:
            return None
        stop.wait(0.4)


def _climb_one(
    hwnd: int, who: str, stop: threading.Event, emit: Emit,
    level: int, speed: float, up_key: str, panel: object = None,
) -> bool:
    """从第 level 层上到第 level+1 层。"""
    src = floor_at(level)
    dst = floor_at(level + 1)
    if src is None or dst is None or src.portal is None:
        emit("error", f"{who}：第 {level} 层没有可用的传送点")
        return False
    px, py = src.portal

    for attempt, offset in enumerate(MICRO_OFFSETS, 1):
        if stop.is_set():
            return False
        if attempt > 1:
            emit(
                "log",
                f"{who}：再试一次上到第 {dst.level} 层（{attempt}/{STEP_TRIES}）",
            )
        if offset:
            emit(
                "log",
                f"{who}：把横坐标从 {px} 挪到 {px + offset}（{offset:+d} 格）再按上",
            )

        if not _approach(
            hwnd, who, stop, emit, px + offset, py, PORTAL_TOLERANCE, speed,
            panel, exact=bool(offset),
        ):
            return False
        if stop.is_set():
            return False

        # 走过去的时候可能已经在上一层了（比如被传送点带上去了）
        cur = _read(hwnd, who, panel, stop, emit)
        if cur is not None and floor_of(cur[1]) == dst.level:
            emit("action", f"{who}：已经到第 {dst.level} 层了（{cur[0]}, {cur[1]}）")
            return True

        if not _press_up(hwnd, who, stop, emit):
            return False
        if stop.wait(STEP_WAIT):
            return False

        got = _wait_floor(hwnd, dst.level, stop, who=who, panel=panel, emit=emit)
        if got is not None:
            emit(
                "action",
                f"{who}：上到第 {dst.level} 层了 —— ({got[0]}, {got[1]})，"
                f"y 在 {dst.y}±{Y_TOLERANCE}",
            )
            return True

        now = _read(hwnd, who, panel, stop, emit)
        where = f"({now[0]}, {now[1]})" if now else "读不到坐标"
        emit("log", f"{who}：按了「上」还在原地 {where}，挪个位置再按")

    emit(
        "error",
        f"{who}：试了 {STEP_TRIES} 次都没上到第 {dst.level} 层，先停下",
    )
    return False


def _finish(
    hwnd: int, who: str, stop: threading.Event, emit: Emit,
    level: int, speed: float, panel: object = None, shift: int = SHIFT_DISTANCE,
) -> bool:
    """到目标层之后的收尾：2/4 层往右挪、3/5 层往左挪，最后点「开始」挂机。"""
    moved = True
    side = SHIFT_SIDE.get(level)
    if side is None:
        emit("log", f"{who}：第 {level} 层不用横移，直接开挂机")
    elif shift <= 0:
        emit("log", f"{who}：横移格数设的是 0，直接开挂机")
    else:
        cur = _read(hwnd, who, panel, stop, emit)
        if cur is None:
            emit("error", f"{who}：到层了但读不到坐标，没法横移 {shift} 格")
            moved = False
        else:
            delta = shift if side == "RIGHT" else -shift
            word = "右" if delta > 0 else "左"
            tx = cur[0] + delta
            emit(
                "action",
                f"{who}：第 {level} 层要往{word}挪 {shift} 格 —— "
                f"从 {cur[0]} 走到横坐标 {tx}",
            )
            moved = walk.walk_to(
                hwnd, (tx, cur[1]), stop, emit,
                tolerance=SHIFT_TOLERANCE, timeout=SHIFT_TIMEOUT, speed=speed,
                expect_map=MAP_NAME,
                recover=_recover(hwnd, who, panel, stop, emit),
            )
            if walk.last_speed() >= 3.0:
                routecache.set_walk_speed(walk.last_speed())
            if moved:
                now = _read(hwnd, who, panel, stop, emit)
                got = f"({now[0]}, {now[1]})" if now else "读不到坐标"
                emit("action", f"{who}：横移完成，现在在 {got}")
            else:
                emit(
                    "error",
                    f"{who}：往{word} {shift} 格没走完，先把挂机开起来",
                )

    if stop.is_set():
        return moved

    # 最后一步：切到草球伴侣点「开始」恢复挂机
    if panel is None:
        emit("log", f"{who}：没有面板对象，跳过点「开始」")
        return moved
    if not sell.gamewindow.ensure_running(who, panel, stop, emit):
        emit("error", f"{who}：没点成「开始」，挂机没开起来，手动点一下")
        return False
    return moved


def run(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    options: dict[str, object] | None = None,
) -> bool:
    """从当前层开始，一层一层往上，跑到目标层。"""
    options = options or {}
    try:
        target = int(options.get("target") or 1)
    except (TypeError, ValueError):
        target = 1
    target = max(1, min(TOP_FLOOR, target))
    try:
        shift = int(options.get("shift", SHIFT_DISTANCE))
    except (TypeError, ValueError):
        shift = SHIFT_DISTANCE
    shift = max(0, min(80, shift))
    speed = routecache.walk_speed(13.0)
    up_key = str(options.get("up") or UP_KEY)
    panel = options.get("panel")

    if not walk.ensure_front(hwnd):
        emit("error", "游戏窗口没露在最前面（有别的窗口压着），停下")
        return False
    keypress.release_keys()

    cur = _read(hwnd, who, panel, stop, emit)
    if cur is None:
        name = _map_name(hwnd)
        emit(
            "error",
            f"{who}：读不到坐标（现在的地图是「{name or '读不到'}」），"
            f"这个流程只认「{MAP_NAME}」",
        )
        return False

    here = floor_of(cur[1])
    if here is None:
        ys = "、".join(f"{f.level}层={f.y}" for f in FLOORS)
        emit("error", f"{who}：当前 y={cur[1]} 对不上任何一层（{ys}）")
        return False

    emit("action", f"{who}：现在在第 {here} 层 ({cur[0]}, {cur[1]})，目标第 {target} 层")
    if here > target:
        emit(
            "error",
            f"{who}：现在在第 {here} 层，比目标第 {target} 层还高；"
            "这条流程只会往上走，下不去",
        )
        return False
    if here == target:
        emit("action", f"{who}：已经在第 {target} 层了，直接做收尾动作")
    else:
        for level in range(here, target):
            if stop.is_set():
                return False
            if not _climb_one(hwnd, who, stop, emit, level, speed, up_key, panel):
                return False

        final = _read(hwnd, who, panel, stop, emit)
        if final is None:
            emit("error", f"{who}：上来了但读不到坐标")
            return False
        got = floor_of(final[1])
        if got != target:
            emit(
                "error",
                f"{who}：应该在 {target} 层，实际在 y={final[1]}（{got or '对不上'}）",
            )
            return False
        emit("action", f"{who}：到第 {target} 层了 ({final[0]}, {final[1]})")

    return _finish(hwnd, who, stop, emit, target, speed, panel, shift)


# ------------------------------------------------------------------ 后台线程


class TowerRunner:
    """一次「跑到第 N 层」任务，跑在后台线程里，进度通过队列回传。"""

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
            target=self._run, name="tower-runner", daemon=True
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
        spot = sell.mouse.cursor_pos()
        try:
            self._pipeline()
        except sell.vision.DependencyMissing as exc:
            self._emit("error", str(exc))
        except Exception as exc:  # noqa: BLE001
            self._emit("error", f"跑楼层失败：{exc}")
        finally:
            try:
                sell.mouse.move_cursor(*spot)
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
                "权限不足：按键要求本程序和游戏一样以管理员身份运行。"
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

        # 把面板一起传下去：读坐标时窗口如果被收起来了，要能点「显示」
        opts = dict(self._opts)
        opts["panel"] = panel
        if run(hwnd, who, self._stop, self._emit, opts):
            self._report_map(hwnd, who)

    def _report_map(self, hwnd: int, who: str) -> None:
        try:
            info = sell.vision.read_map_info(hwnd)
        except Exception:  # noqa: BLE001
            return
        self._emit("arrived", (who, info))


__all__ = [
    "TowerRunner", "run", "floor_of", "floor_at", "FLOORS", "MAP_NAME",
    "TOP_FLOOR",
]
