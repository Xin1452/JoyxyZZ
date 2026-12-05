"""死亡回城：按自杀键把角色弄死 → 等死亡弹窗 → 阎王殿复活到主城。

用户约定（2026-12-05）：zz清垃圾 / 轮询**不再按土地符 A 回城**（平顶山土地 →
宝象国 → 碗子山黄金塔 那一段整个不跑了），改成这条路：

    ① 点「显示」        ← 由 chain 先做
    ③ 点「停止」        ← 由 chain 先做（挂机不停，角色会跑开，自杀也会被打断）
    1. 释放自杀键（默认 S）：每 3 秒一次，**没有次数上限**，按到角色死亡为止
    2. 一边按一边每 5 秒看一次画面，等「去与阎王谈判」那个弹窗出现
    3. 认到就交给 revive.run()：阎王殿 → 右键阎王 → 点「复活到主城」
    4. 复活落在碗子山黄金塔土地公旁边，再走位到 (114, 30)

第 1、2 步的几个数（自杀键、隔几秒按一次、隔几秒看一次）都按 config.json 走，
界面上也能改。用户约定（v1.37.0）：**不设按几次的上限** —— 有些角色血厚，
按固定次数还没死就会白等；现在一直按到死亡提示出现为止。`death_timeout`
只当兜底（默认 120 秒），到点还没死就判这一步失败：**不退回土地符**，
挂机保持停止，报错让人来看 —— 悄悄换回按 A 反而更危险（人死了按 A 是没反应的）。
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

from . import (
    automation, config, gamewindow, keypress, revive, routecache, vision, walk,
)
from .sell import HIDE_KEY

Emit = Callable[[str, object], None]


# ---------------------------------------------------------------- 主流程


def run(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    options: dict[str, object],
) -> vision.MapInfo | None:
    """从「活着」走到「复活在主城并站到卖垃圾的位置」。

    成功返回复活后的地图信息；失败返回 None（已经发过 error）。
    """
    key = str(options.get("death_key") or config.DEATH_KEY_DEFAULT)
    press_wait = _num(options.get("death_press_wait"), config.DEATH_PRESS_WAIT)
    check_every = _num(options.get("death_check_every"), config.DEATH_CHECK_DEFAULT)
    timeout = _num(options.get("death_timeout"), config.DEATH_TIMEOUT)
    press_wait = max(0.5, min(15.0, press_wait))
    check_every = max(1.0, min(60.0, check_every))
    timeout = max(5.0, min(600.0, timeout))

    # 1. 自杀 + 等死（用户约定 v1.37.0）：**每 press_wait 秒按一次，没有次数上限**，
    #    一边按一边每 check_every 秒看一眼死没死，按到角色真的死了为止。
    #    先判一次死活 —— 万一角色早就躺着了（上一趟没走完），别白按。
    presses = 0
    died = revive.probe_death(hwnd, who, stop, emit)
    if not died:
        if stop.is_set():
            return None
        emit(
            "action",
            f"{who}：开始死亡回城 —— 每 {press_wait:g} 秒按一次 {key} 自杀，"
            f"按到死为止（不限次数，最多等 {timeout:g} 秒），不按土地符回城",
        )
        deadline = time.monotonic() + timeout
        next_press = 0.0          # 0 = 马上按第一下
        next_check = 0.0          # 0 = 按完先看一眼
        while True:
            if stop.is_set():
                return None
            now = time.monotonic()
            if now >= deadline:
                break
            if now >= next_press:
                ok, how = keypress.send_key(hwnd, key)
                if not ok:
                    emit("error", f"{who}：{how}")
                    return None
                presses += 1
                next_press = time.monotonic() + press_wait
                emit(
                    "log",
                    f"{who}：第 {presses} 次按 {key}（每 {press_wait:g} 秒一次，"
                    "按到死为止）",
                )
            if now >= next_check:
                next_check = time.monotonic() + check_every
                if revive.probe_death(hwnd, who, stop, emit):
                    died = True
                    emit("log", f"{who}：按了 {presses} 次 {key}，角色已经死亡")
                    break
            # 0.2 秒一小步：既不空转，也不会把两次按键挤到一起
            if stop.wait(0.2):
                return None
    if stop.is_set():
        return None
    if not died:
        emit(
            "error",
            f"{who}：按了 {presses} 次 {key}、等了 {timeout:g} 秒也没等到死亡提示，"
            "这一步停下（不会偷偷退回土地符回城）",
        )
        return None
    emit("action", f"{who}：已经死亡，去阎王殿复活")

    # 3. 阎王殿复活：点「去与阎王谈判」→ 右键阎王 → 「复活到主城」
    try:
        retries = int(options.get("retries", 3) or 3)
    except (TypeError, ValueError):
        retries = 3
    landing = revive.run(hwnd, who, stop, emit, retries=retries)
    if landing is None:
        return None
    if stop.is_set():
        return None
    emit("action", f"{who}：死亡回城完成，复活在 {landing}")

    # 4. 先按 V 把别的角色（路人）藏起来，**然后**才走位。
    #    用户约定（2026-12-05）：V 从「卖垃圾」第一步挪到这儿 —— 复活后到货郎
    #    还要走一段路，路上站着的行人一样会挡住画面、挡住走位；而且走位一失败
    #    整段就重来，早一点藏掉能少踩一次坑。
    _hide_others(hwnd, who, stop, emit, options)

    # 5. 走到卖垃圾那一步要站的位置（默认 (114, 30)）。
    #    这段路原来归「回城传送」，现在回城改成死亡回城了，走位必须自己补上，
    #    否则卖垃圾会在主城里找不到道具货郎。
    if not _walk_to_anchor(hwnd, who, stop, emit, options, landing):
        return None
    return landing


def _hide_others(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    options: dict[str, object],
) -> bool:
    """按一下 V 把别的角色藏起来，一路保持到跑楼层之前（那边负责还原）。

    V 是**开关**，按第二次等于把人放出来。段级重试会把这段重跑一遍，所以
    「这一趟已经按过了」记在 `options['_state']` 里（由 chain 建、跨重试共用），
    有标记就不再按，免得第二次重试反而把路人放回画面。

    这一步按不进去不算致命：只记一句日志，走位照常往下走。
    """
    state = options.get("_state")
    if isinstance(state, dict) and state.get("others_hidden"):
        emit("log", f"{who}：这一趟已经藏过别的角色，不重复按 {HIDE_KEY}")
        return True

    emit(
        "action",
        f"{who}：按 {HIDE_KEY} 把别的角色藏起来（路人会挡住画面和走位）",
    )
    ok, how = keypress.send_key(hwnd, HIDE_KEY)
    if not ok or "窗口消息" in how:
        emit("log", f"{who}：{HIDE_KEY} 没真正送进游戏（{how}），先照常走位")
        return False
    if isinstance(state, dict):
        state["others_hidden"] = True
    stop.wait(0.5)
    return True


def _walk_to_anchor(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    options: dict[str, object],
    landing: vision.MapInfo,
) -> bool:
    """复活后走位到路线上最后一段的坐标（没有配就走位就跳过）。"""
    anchor = options.get("anchor")
    if not (isinstance(anchor, (list, tuple)) and len(anchor) == 2):
        emit("log", f"{who}：路线里没配走位坐标，复活后直接进下一步")
        return True
    try:
        dest = (int(anchor[0]), int(anchor[1]))
    except (TypeError, ValueError):
        return True

    tolerance = _num(options.get("walk_tolerance"), 6.0)
    timeout = _num(options.get("walk_timeout"), 90.0)
    speed = _num(options.get("walk_speed"), 13.0)
    fix_y = bool(options.get("walk_fix_y"))

    emit("action", f"{who}：走位到 ({dest[0]}, {dest[1]})")
    arrived = walk.walk_to(
        hwnd, dest, stop, emit,
        tolerance=int(tolerance), timeout=timeout,
        speed=routecache.walk_speed(speed), fix_y=fix_y,
        # 刚复活时地图栏的数字还没刷出来，只在目标地图上才认坐标
        expect_map=landing.map_name,
    )
    if walk.last_speed() >= 3.0:
        routecache.set_walk_speed(walk.last_speed())
    if not arrived:
        emit("error", f"{who}：复活后没走到 ({dest[0]}, {dest[1]})")
        return False
    return True


def _num(value: object, fallback: float) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return float(fallback)


# ---------------------------------------------------------------- 线程包装


class DeathRunner:
    """一次「死亡回城」任务，跑在后台线程里，进度通过队列回传。"""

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
            target=self._run, name="death-runner", daemon=True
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
        try:
            self._pipeline()
        except vision.DependencyMissing as exc:
            self._emit("error", str(exc))
        except Exception as exc:  # noqa: BLE001
            self._emit("error", f"死亡回城失败：{exc}")
        finally:
            self._emit("done", None)

    def _pipeline(self) -> None:
        opts = self._opts
        panel = gamewindow.panel_of(self._pid, self._targets_getter)
        if panel is None:
            self._emit("error", "这一行的草球伴侣已经不在运行了")
            return
        who = str(opts.get("who") or panel.name or f"PID {panel.pid}")
        if not panel.name:
            self._emit("error", f"{who}：读不到角色名，不知道哪个游戏窗口是它的")
            return
        if not automation.is_elevated():
            self._emit(
                "error",
                "权限不足：死亡回城要真实按键、点游戏画面里的鼠标，本程序必须和"
                "游戏一样以管理员身份运行。请关掉后用「运行.bat」重新启动。",
            )
            return

        # 注意：窗口在这之前已经由 chain 显示过、挂机也停过了。
        # 这里只负责「叫到前台」（按键要送进前台窗口），不再点显示 / 停止。
        hwnd = gamewindow.ensure_shown(
            who, getattr(panel, "button", None), self._stop, self._emit,
            self.window_timeout,
        )
        if not hwnd:
            self._emit("error", f"{who}：没找到它的游戏窗口，可能这个角色还没进游戏")
            return
        if self._stop.is_set():
            return

        landing = run(hwnd, who, self._stop, self._emit, opts)
        if landing is not None:
            self._emit("arrived", (who, landing))


__all__ = ["DeathRunner", "run"]
