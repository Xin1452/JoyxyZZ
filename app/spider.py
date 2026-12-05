"""蜘蛛之屋 —— 进屋后往右走到横坐标 50~62，按空格跳上平台。

从碗子山黄金塔的石碑进秘道，落地在蜘蛛之屋的 (40, 25) 附近。进屋后要往右走
一小段，到横坐标 50~62 之间按一下空格跳上去 —— 跳成功了 y 会落到 27~31。

    横坐标收到 50~62 → 按一下空格 → y 落在 27~31 就算成功

判据是「跳完之后 y 落在 27~31」：位置不对（还没走到位）、或者站的地方没台阶，
按空格跳起来会落回原来的 y，这时重试几步再跳，跳不成才报错。

坐标还是读右上角那小块文字（150 毫秒一次），走位走 walk.walk_to（只管横坐标，
tolerance 6 正好把 56 摊成 50~62）。
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

from . import keypress, locate, mouse, routecache, sell, walk

Emit = Callable[[str, object], None]

MAP_NAME = "蜘蛛之屋"

# 走位目标：横坐标 56 上下 4 格 = 52~60（用户给的区间是 50~62，往里收一点，
# 免得刚好停在边沿上：实测从 39 出发第一次停的就是 51）
WALK_TARGET = (56, 26)
WALK_TOLERANCE = 4
# 跳上去之后 y 应该落在这一段
Y_RANGE = (27, 31)
# 跳跃键
JUMP_KEY = "SPACE"
# 跳几次还不成就算了（每次跳完都会读坐标，失败会先挪一点再跳）
JUMP_TRIES = 5
# 跳完等多久才读坐标：等它真的落地，别读到半空中的数
LAND_WAIT = 1.1
# 落地后连读几次，最后一次才算数（防止刚好读到落地瞬间的抖动）
SETTLE_READS = 3
SETTLE_GAP = 0.3

# 平台上的传送点：横坐标 73 上下 1 格 = 72~74，站上去按「上」就换地图
PORTAL_TARGET = (73, 31)
PORTAL_TOLERANCE = 1
UP_KEY = "UP"
PORTAL_TRIES = 3        # 按几次「上」还不传送就算了
LOAD_WAIT = 2.6         # 按完「上」等新地图加载
MAP_WAIT = 8.0          # 最多等多久确认地图变了


def _in_range(y: int, span: tuple[int, int]) -> bool:
    low, high = span
    return low <= y <= high


def _on_platform(cur: tuple[int, int], y_range: tuple[int, int]) -> bool:
    """y 落在 27~31 就认为已经在那个平台上了。

    进屋站在地面时 y 是 25，只有跳上去才会落到 27~31，所以单看 y 够用；
    而且这个判断只用来「避免重复跳」，判错也就是少走一步，不会乱跑。
    """
    return _in_range(cur[1], y_range)


def _read(hwnd: int, tries: int = 3) -> tuple[int, int] | None:
    """读坐标，并且核对地图名 —— 读到别的地图就当没读到。"""
    return walk.read_coords(hwnd, tries=tries, expect_map=MAP_NAME)


def _settle(hwnd: int) -> tuple[int, int] | None:
    """跳完落地：连读几次，返回最后一次的坐标。"""
    last: tuple[int, int] | None = None
    for i in range(SETTLE_READS):
        if i:
            time.sleep(SETTLE_GAP)
        cur = _read(hwnd, tries=2)
        if cur is not None:
            last = cur
    return last


def _approach(hwnd: int, who: str, stop: threading.Event, emit: Emit,
              target: tuple[int, int], tolerance: int, speed: float) -> bool:
    """把横坐标收到 target±tolerance。已经在区间里就不动。"""
    cur = _read(hwnd)
    if cur is None:
        emit("error", f"{who}：读不到坐标，确认一下角色是不是在「{MAP_NAME}」里")
        return False

    if abs(cur[0] - target[0]) <= tolerance:
        emit("log", f"{who}：已经站在 ({cur[0]}, {cur[1]})，不用再挪")
        return True

    side = "右" if cur[0] < target[0] else "左"
    emit(
        "action",
        f"{who}：往{side}走到横坐标 {target[0]} 附近"
        f"（现在 {cur[0]}，容差 {target[0] - tolerance}~{target[0] + tolerance}）",
    )
    arrived = walk.walk_to(
        hwnd, target, stop, emit,
        tolerance=tolerance, timeout=60.0, speed=speed,
        expect_map=MAP_NAME,
    )
    if walk.last_speed() >= 3.0:
        routecache.set_walk_speed(walk.last_speed())
    if not arrived:
        emit("error", f"{who}：没走到横坐标 {target[0]} 附近，先停下")
    return arrived


def _pair(raw: object, fallback: tuple[int, int]) -> tuple[int, int]:
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        try:
            return (int(raw[0]), int(raw[1]))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            pass
    return fallback


def _int(raw: object, fallback: int) -> int:
    try:
        return int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback


def _map_name(hwnd: int) -> str:
    """读右上角的地图名；读不到返回空串。"""
    try:
        return (sell.vision.read_map_info(hwnd).map_name or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _left_room(hwnd: int) -> bool:
    """地图名已经不是「蜘蛛之屋」= 已经传送到新地图了。

    名字按 locate.same_map() 比，不要求一字不差：这几个字被认成半个错字
    是常态（实测「蜘蛛洞六」会被认成「期间六」），硬比对会让人明明已经离开、
    却一直以为还没进屋。
    """
    name = _map_name(hwnd)
    return bool(name) and not locate.same_map(name, MAP_NAME)


def _wait_map_change(
    hwnd: int, stop: threading.Event, timeout: float = MAP_WAIT
) -> str:
    """等地图名变化，变了就返回新地图名，超时返回空串。"""
    deadline = time.monotonic() + max(1.0, timeout)
    while True:
        if stop.is_set():
            return ""
        if _left_room(hwnd):
            return _map_name(hwnd)
        if time.monotonic() >= deadline:
            return ""
        stop.wait(0.5)


def _climb(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    target: tuple[int, int],
    tolerance: int,
    y_range: tuple[int, int],
    jump_key: str,
) -> bool:
    """走位到 target → 空格跳 → 用 y 坐标确认上了平台。"""
    # 已经站在平台上了（y 落在 27~31）：别再跳一下，跳歪了反而掉下去
    here = _read(hwnd)
    if here is not None and _on_platform(here, y_range):
        emit(
            "log",
            f"{who}：已经在平台上（{here[0]}, {here[1]}），不用再跳",
        )
        return True

    if not _approach(hwnd, who, stop, emit, target, tolerance,
                     routecache.walk_speed(13.0)):
        return False
    if stop.is_set():
        return False

    # 走过来的路上可能就顺着台阶上去了
    here = _read(hwnd)
    if here is not None and _on_platform(here, y_range):
        emit(
            "action",
            f"{who}：走到 ({here[0]}, {here[1]}) 就已经在平台上了，不用跳",
        )
        return True

    tried = 0
    after: tuple[int, int] | None = None
    while tried < JUMP_TRIES:
        if stop.is_set():
            return False
        tried += 1

        before = _read(hwnd)
        if before is None:
            emit("error", f"{who}：读不到坐标，停下")
            return False

        keypress.release_keys()
        stop.wait(0.12)
        emit("action", f"{who}：按 {jump_key} 跳一下")
        ok, how = keypress.send_key(hwnd, jump_key, hold=0.06)
        if not ok:
            emit("error", f"{who}：{how}")
            return False
        if "窗口消息" in how:
            emit("error", f"{who}：{jump_key} 没真正送进游戏（{how}）")
            return False
        if stop.wait(LAND_WAIT):
            return False

        after = _settle(hwnd)
        if after is None:
            emit("error", f"{who}：跳完读不到坐标，停下")
            return False

        emit(
            "log",
            f"{who}：跳之前 ({before[0]}, {before[1]})，"
            f"跳之后 ({after[0]}, {after[1]})",
        )
        if _in_range(after[1], y_range):
            emit(
                "action",
                f"{who}：跳上去了 —— 落在 ({after[0]}, {after[1]})，"
                f"y 在 {y_range[0]}~{y_range[1]} 之间",
            )
            return True

        if tried >= JUMP_TRIES:
            break

        # 没跳上去：可能是横坐标差了一点点、站到了台阶边上，挪一小段再试
        emit(
            "log",
            f"{who}：y 还在 {after[1]}，没跳上去，挪一点再来一次"
            f"（第 {tried}/{JUMP_TRIES} 次）",
        )
        if abs(after[0] - target[0]) > tolerance:
            if not _approach(hwnd, who, stop, emit, target, tolerance,
                             routecache.walk_speed(13.0)):
                return False
        else:
            # 已经在区间里还是没跳上去：往右点一小步，换个落脚点
            stop.wait(0.2)
            keypress.send_key(hwnd, "RIGHT", hold=0.10)
            stop.wait(0.5)

    tail = f"（最后一次 {after[0]}, {after[1]}）" if after else ""
    emit(
        "error",
        f"{who}：跳了 {tried} 次 y 都不在 {y_range[0]}~{y_range[1]}{tail}，"
        "先停下，手动看一眼站位",
    )
    return False


def _enter_portal(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    target: tuple[int, int],
    tolerance: int,
    up_key: str,
) -> bool:
    """走到传送点（横坐标 72~74），按「上」换地图。"""
    for attempt in range(1, PORTAL_TRIES + 1):
        if stop.is_set():
            return False

        cur = _read(hwnd)
        if cur is None:
            if _left_room(hwnd):
                emit("action", f"{who}：已经传送到「{_map_name(hwnd)}」了")
                return True
            emit("error", f"{who}：读不到坐标，确认一下是不是还在「{MAP_NAME}」里")
            return False

        if abs(cur[0] - target[0]) <= tolerance:
            emit("log", f"{who}：已经站在 ({cur[0]}, {cur[1]})，就在传送点上")
        else:
            if not _approach(hwnd, who, stop, emit, target, tolerance,
                             routecache.walk_speed(13.0)):
                return False
            if stop.is_set():
                return False

        keypress.release_keys()
        stop.wait(0.12)
        emit("action", f"{who}：按 {up_key} 进传送点")
        ok, how = keypress.send_key(hwnd, up_key, hold=0.07)
        if not ok:
            emit("error", f"{who}：{how}")
            return False
        if "窗口消息" in how:
            emit("error", f"{who}：{up_key} 没真正送进游戏（{how}）")
            return False

        if stop.wait(LOAD_WAIT):
            return False
        name = _wait_map_change(hwnd, stop)
        if name:
            emit("action", f"{who}：传送成功，现在在「{name}」")
            return True
        emit(
            "log",
            f"{who}：还没传过去（地图还是「{_map_name(hwnd) or '读不到'}」），"
            f"再试一次（{attempt}/{PORTAL_TRIES}）",
        )

    emit(
        "error",
        f"{who}：按了 {PORTAL_TRIES} 次 {up_key} 都没传送到新地图，先停下",
    )
    return False


def run(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    options: dict[str, object] | None = None,
) -> bool:
    """进屋 → 走位 → 空格跳上平台 → 右走到传送点 → 按「上」换地图。"""
    options = options or {}

    target = _pair(options.get("walk"), WALK_TARGET)
    tolerance = _int(options.get("tolerance"), WALK_TOLERANCE)
    y_range = _pair(options.get("y_range"), Y_RANGE)
    jump_key = str(options.get("jump") or JUMP_KEY)
    portal = _pair(options.get("portal"), PORTAL_TARGET)
    portal_tol = _int(options.get("portal_tolerance"), PORTAL_TOLERANCE)
    up_key = str(options.get("up") or UP_KEY)

    if not walk.ensure_front(hwnd):
        emit("error", "游戏窗口没露在最前面（有别的窗口压着），停下")
        return False
    keypress.release_keys()

    # 已经进了新地图（上一轮跑过）：别再往回折腾
    name = _map_name(hwnd)
    if name and not locate.same_map(name, MAP_NAME):
        emit(
            "action",
            f"{who}：已经不在「{MAP_NAME}」了（现在在「{name}」），不用再进屋",
        )
        return True

    # 已经站在传送点上（横坐标在 72~74、人也在平台上）：直接按「上」，
    # 别先往跳台那边跑一趟 —— 实测那样会白走 20 格再走回来。
    here = _read(hwnd)
    if (here is not None and _on_platform(here, y_range)
            and abs(here[0] - portal[0]) <= portal_tol):
        emit(
            "action",
            f"{who}：已经站在传送点 ({here[0]}, {here[1]}) 上，直接按 {up_key}",
        )
        return _enter_portal(hwnd, who, stop, emit, portal, portal_tol, up_key)

    if not _climb(hwnd, who, stop, emit, target, tolerance, y_range, jump_key):
        return False
    if stop.is_set():
        return False

    return _enter_portal(hwnd, who, stop, emit, portal, portal_tol, up_key)


# ------------------------------------------------------------------ 后台线程


class SpiderRunner:
    """一次「进屋 → 走位 → 跳跃」任务，跑在后台线程里，进度通过队列回传。"""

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
            target=self._run, name="spider-runner", daemon=True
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
            self._emit("error", f"蜘蛛之屋任务失败：{exc}")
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

        if run(hwnd, who, self._stop, self._emit, opts):
            self._report_map(hwnd, who)

    def _report_map(self, hwnd: int, who: str) -> None:
        try:
            info = sell.vision.read_map_info(hwnd)
        except Exception:  # noqa: BLE001
            return
        self._emit("arrived", (who, info))


__all__ = [
    "SpiderRunner", "run", "MAP_NAME", "WALK_TARGET", "WALK_TOLERANCE", "Y_RANGE",
]
