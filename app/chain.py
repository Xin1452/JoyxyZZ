"""完整一条龙：显示窗口 → 记下起步层数 → 停止挂机 → 死亡回城 / 卖垃圾 / 石碑 /
蜘蛛之屋 → 回到蜘蛛洞六后跑回起步那一层 → 点「开始」恢复挂机 → 点「隐藏」收起窗口。

用户约定（2026-12-03）：起步时**先点「显示」把游戏窗口叫出来，趁角色还在挂机
位置读一次 Y 坐标、判断它当前在第几层，然后才点「停止」**。这个层数要一路带到
最后：等一趟流程跑完、重新回到蜘蛛洞六时，就以它为「跑楼层」的目标层数，跑回
原来那层再开挂机，而不是用界面上选的层数。

用户约定（2026-12-05）：**层数每个角色只读一次**，读到就进 `_floors` 缓存；
后面接着轮询几轮、再点一次「zz清垃圾」都沿用缓存，不再重读（死亡回城之后角色
是复活在主城的，那时读 Y 只有主城坐标）。

为什么要在停挂机之前读：挂机停在洞里第几层就是这一趟想回到的位置，一旦点了停止、
角色就不在洞里了。

用户约定（2026-12-05）：④ 从「回城传送（按 A 土地符）」换成**死亡回城** ——
按自杀键把角色弄死，等死亡弹窗，再从阎王殿复活到主城，然后走位到 (114, 30)。
见 `deathreturn.py`。**老的「回城传送」整段已删除**（v1.31.0）：它要找土地公、
点菜单、认确定，既用不上也是 OCR 大户；土地公那套的 NPC 名字与路线配置一并清掉，
复活后的落点改由 `config.home_point` 一个坐标描述。

实现上不改动各段流程：chain 自己跑在后台线程里，按顺序创建各段的 Runner，
用 start() 启动、轮询 drain() 转发日志、等它发 done 再进下一段。各段内部都会调
gamewindow.prepare()（显示 + 停止），这时窗口已显示、挂机已停，两步都是幂等的，
不会重复点按钮。

容错（用户约定 2026-12-03）：**每个步骤最多重试 5 次**。以前某一段报一次 error
（典型是卖垃圾按 ESC 没关掉窗口）整条龙就停死，现在会先恢复画面再重跑这一段，
重试都过不去才真正停下 —— 停的时候挂机依旧保持停止，不会把角色丢在半路。
次数和间隔在 config.json 的 `retry_times` / `retry_wait` 里改。

界面上还有「暂停 / 继续」和「停止」两个键：暂停会把当前段**正在等待的动作一起
冻住**（这一段的所有 `stop.wait()` 都挂在 ChainGate 上，鼠标键盘不会继续动），
恢复后从原处接着跑；停止则整条龙收工，挂机保持停止。

多选（用户约定 2026-12-04）：列表里可以 Ctrl / Shift 多选几个角色，一条龙按
**列表从上到下**一个一个跑 —— 某个角色整趟跑完（成功或重试耗尽）才轮到下一个，
绝不并行抢鼠标键盘。所有角色共用一个暂停 / 停止闸门：暂停冻住当前角色，停止则
整批收工、后续角色都不跑；某个角色没跑完时它自己的挂机保持停止，但会接着跑
下一个角色，最后汇总成功 / 失败数。
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

from . import automation, config, gamewindow, keypress, mouse, revive, vision, walk
from . import sell as sell_mod
from . import tower as tower_mod
from .deathreturn import DeathRunner
from .sell import SellRunner
from .spider import SpiderRunner
from .stele import SteleRunner
from .tower import TowerRunner

Emit = Callable[[str, object], None]

# 「死亡回城」取代了原来的「回城传送」④（用户约定 2026-12-05）：
# 死了就按自杀键 → 等死亡弹窗 → 阎王殿复活到主城，**不再按土地符 A**。
# 老的 travel 段已在 v1.31.0 整段删除，这里只剩真正在跑的几段。
ALL_STAGES: tuple[str, ...] = ("death", "sell", "stele", "spider", "tower")
DEFAULT_STAGES: tuple[str, ...] = ("death", "sell", "stele", "spider", "tower")
STAGE_LABELS: dict[str, str] = {
    "death": "死亡回城",
    "sell": "卖垃圾",
    "stele": "石碑",
    "spider": "进屋跳跃 + 传送",
    "tower": "跑楼层",
}


def fmt_span(seconds: float) -> str:
    """把秒数说成人话：45 秒 / 2 分 13 秒 / 1 小时 02 分。

    用户约定（2026-12-05）：日志里要能直接看出一个角色跑了多久。
    """
    total = int(round(max(0.0, seconds)))
    if total < 1:
        return "不到 1 秒"
    if total < 60:
        return f"{total} 秒"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} 分 {sec:02d} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes:02d} 分"


class ChainGate:
    """把「停止」和「暂停」合成一个 threading.Event 形状的对象，注入各段 Runner。

    各段流程只认 `stop.is_set()` / `stop.wait(t)` / `stop.set()`，全部经过这里：

    - `is_set()` / `set()` / `wait()` 里的「停止」= 一条龙真正被叫停（和原来一样）
    - **暂停时 `wait()` 挂起，不消耗等待时间**：按暂停时正在等 60 秒的自动售卖、
      等弹窗、重试间隔都会原地冻住，恢复后接着把剩下的时间等完，不会白等也不会
      提前往下跑
    - `clear()` 故意是空操作：chain 的停止标志只在 `ChainRunner.start()` 里清一次，
      段 Runner 的 `start()` 里那句 `self._stop.clear()` 不能把用户刚点的「停止」抹掉

    这样暂停是「真的不动鼠标键盘」，而不是只在两段之间不推进。
    """

    _TICK = 0.12

    def __init__(self, stop: threading.Event, paused: threading.Event) -> None:
        self._stop = stop
        self._paused = paused

    def is_set(self) -> bool:
        return self._stop.is_set()

    def set(self) -> None:
        self._stop.set()

    def clear(self) -> None:
        pass   # 见类说明：停止标志由 ChainRunner 统一管理

    def wait(self, timeout: float | None = None) -> bool:
        if self._stop.is_set():
            return True
        # 用「还剩多久」倒计时而不是绝对截止时间：暂停期间不扣时间，
        # 恢复后接着把剩下的等完（原来用 deadline 会让暂停的几十秒白白算进去）
        remaining = None if timeout is None else max(0.0, float(timeout))
        while True:
            if self._stop.is_set():
                return True
            if self._paused.is_set():
                time.sleep(self._TICK)
                continue
            if remaining is not None and remaining <= 0:
                return False
            step = self._TICK if remaining is None else min(self._TICK, remaining)
            t0 = time.monotonic()
            if self._stop.wait(step):
                return True
            if remaining is not None:
                remaining -= max(0.0, time.monotonic() - t0)


def read_start_floor(
    hwnd: int, who: str, stop: threading.Event, emit: Emit,
) -> int | None:
    """显示窗口之后、停止挂机之前读一次 Y，判断当前在蜘蛛洞六第几层。

    读不到（地图不对 / 画面还没画出来 / y 对不上 1~5 层）返回 None，由编排层
    用配置里的目标层兜底，不把整条流程卡死在第一步。单独抽成函数方便验证。
    """
    if not walk.ensure_front(hwnd):
        emit("log", f"{who}：游戏窗口没能切到最前面，读坐标再试一次")

    cur = None
    for _ in range(3):
        cur = walk.read_coords(hwnd, tries=3, expect_map=tower_mod.MAP_NAME)
        if cur is not None:
            break
        if stop.wait(0.4):
            return None

    if cur is None:
        try:
            info = vision.read_map_info(hwnd)
            detail = f"现在在「{info.map_name}」({info.x}, {info.y})"
        except Exception:  # noqa: BLE001
            detail = "连地图名都读不到"
        emit("log", f"{who}：起步没读到蜘蛛洞六的坐标（{detail}），这层记录用配置兜底")
        return None

    level = tower_mod.floor_of(cur[1])
    if level is None:
        emit(
            "log",
            f"{who}：起步 Y={cur[1]} 对不上蜘蛛洞六的 1~5 层，用配置里的目标层兜底",
        )
        return None

    emit(
        "action",
        f"{who}：起步在 ({cur[0]}, {cur[1]})，Y={cur[1]} → 第 {level} 层；"
        "记下来，等回到蜘蛛洞六就跑回这一层",
    )
    return level


def options_from_config(cfg, who: str, stages=None) -> dict[str, object]:
    """把配置对象摊成一条龙要的 options（界面和命令行共用这一处）。"""
    opts: dict[str, object] = {
        "who": who,
        "key": cfg.send_key,
        # 复活后要走到的位置，也是卖垃圾那一段的锚点（默认 (114, 30)）
        "home_point": list(cfg.home_point),
        "ui_wait": cfg.ui_wait,
        "walk_tolerance": cfg.walk_tolerance,
        "walk_timeout": cfg.walk_timeout,
        "walk_speed": cfg.walk_speed,
        "walk_fix_y": cfg.walk_fix_y,
        "sell_wait": cfg.sell_wait,
        "sell_check_every": cfg.sell_check_every,
        "sell_skill_junk": cfg.sell_skill_junk,
        "sell_skill_equip": cfg.sell_skill_equip,
        "sell_skill_after": cfg.sell_skill_after,
        "sell_mount_key": cfg.sell_mount_key,
        # 死亡回城：自杀键 / 按键间隔 / 等死轮询 / 兜底超时（没有次数上限）
        "death_key": cfg.death_key,
        "death_press_wait": cfg.death_press_wait,
        "death_check_every": cfg.death_check_every,
        "death_timeout": cfg.death_timeout,
        "stele_point": list(cfg.stele_point),
        "stele_entry": list(cfg.stele_entry),
        "stele_walk": list(cfg.stele_walk),
        "stele_nudge_units": cfg.stele_nudge_units,
        "stele_nudge_steps": cfg.stele_nudge_steps,
        "spider_walk": list(cfg.spider_walk),
        "spider_tolerance": cfg.spider_tolerance,
        "spider_y": list(cfg.spider_y),
        "spider_jump": cfg.spider_jump,
        "spider_portal": list(cfg.spider_portal),
        "spider_portal_tolerance": cfg.spider_portal_tolerance,
        "spider_up": cfg.spider_up,
        "shift": cfg.tower_shift,
        # 容错：每段最多重试几次、重试之间等几秒
        "retry_times": cfg.retry_times,
        "retry_wait": cfg.retry_wait,
        # 起步读不到层数时才用界面上选的层数兜底
        "fallback_target": cfg.tower_target,
    }
    if stages is not None:
        opts["stages"] = list(stages)
    return opts


class ChainRunner:
    """一次完整一条龙，跑在后台线程里，进度通过队列回传。"""

    def __init__(
        self,
        targets_getter: Callable[[], list[str]],
        window_timeout: float = 10.0,
    ) -> None:
        self._targets_getter = targets_getter
        self.window_timeout = window_timeout
        self._queue: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self._stop = threading.Event()
        self._paused = threading.Event()
        # 所有段共用这一个闸门：暂停时连正在等待的那一段一起冻住
        self._gate = ChainGate(self._stop, self._paused)
        self._thread: threading.Thread | None = None
        # 一次可以跑多个角色：按列表顺序一个一个来，绝不并行
        self._targets: list[tuple[int, str]] = []
        self._opts_factory: Callable[[str], dict[str, object]] = lambda _who: {}
        self._progress: tuple[int, int] = (0, 0)
        # 起步层数缓存：用户名 → 第几层。用户约定（2026-12-05）：
        # 只在第一次跑到这个角色时读一次（那会儿它还在挂机位置，Y 才准），
        # 之后无论接着轮询几轮、还是再点一次「zz清垃圾」，都沿用这个数、不再重读。
        # 因为死亡回城之后角色是复活在主城的，那时读 Y 只会读到主城的坐标。
        self._floors: dict[str, int] = {}
        # 当前角色的游戏窗口句柄：_run_one 存一份，_pipeline 收尾时要拿它
        # 把 V 藏起来的路人放出来（多角色串行，覆盖着用没问题）
        self._hwnd: int = 0

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    @property
    def progress(self) -> tuple[int, int]:
        """(当前第几个角色, 一共几个角色)；没在跑时是 (0, 0)。"""
        return self._progress

    def start(
        self,
        targets: int | list[tuple[int, str]],
        options: dict[str, object] | Callable[[str], dict[str, object]],
    ) -> bool:
        """开跑。

        `targets` 给一个 PID（命令行 / 老用法）或 `[(PID, 角色名), ...]`（界面多选）。
        `options` 可以是固定 dict，也可以是**按角色名生成 options 的函数** —— 多选时
        每个角色的 `who` 不一样，界面要按角色各生成一份。
        """
        if self.running:
            return False
        if isinstance(targets, int):
            who = ""
            if isinstance(options, dict):
                who = str(options.get("who") or "")
            self._targets = [(targets, who)]
        else:
            try:
                self._targets = [(int(pid), str(name)) for pid, name in targets]
            except (TypeError, ValueError):
                return False
        if not self._targets:
            return False
        if callable(options):
            self._opts_factory = options
        else:
            base = dict(options or {})
            self._opts_factory = lambda _who: dict(base)
        self._stop.clear()
        self._paused.clear()
        self._progress = (0, len(self._targets))
        self._thread = threading.Thread(
            target=self._run, name="chain-runner", daemon=True
        )
        self._thread.start()
        return True

    def pause(self) -> None:
        """暂停：当前段的每一个等待都原地冻住，恢复后接着跑。"""
        self._paused.set()

    def resume(self) -> None:
        """继续：解除暂停。"""
        self._paused.clear()

    def stop(self) -> None:
        """停止：整条龙收工，挂机保持停止。顺手解除暂停，让段线程能立刻退出。"""
        self._paused.clear()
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
        except Exception as exc:  # noqa: BLE001
            self._emit("error", f"zz清垃圾失败：{exc}")
        finally:
            try:
                mouse.move_cursor(*spot)
            except Exception:  # noqa: BLE001
                pass
            self._emit("done", None)

    # -------------------------------------------------------------- 编排

    def _pipeline(self) -> None:
        """按列表顺序逐个角色跑完整趟，一个跑完才轮到下一个（绝不并行）。"""
        total = len(self._targets)
        failed: list[str] = []
        began = time.monotonic()
        for index, (pid, hint) in enumerate(self._targets, 1):
            if self._stop.is_set():
                return
            # 暂停中不启动下一个角色（当前角色的等待已被闸门冻住）
            if self._wait_if_paused():
                return
            self._progress = (index, total)
            label = hint or f"PID {pid}"
            if total > 1:
                self._emit(
                    "action", f"===== zz清垃圾 {index}/{total} 个角色：{label} =====",
                )
            try:
                opts = self._opts_factory(hint)
            except Exception as exc:  # noqa: BLE001
                self._emit("error", f"{label}：生成配置失败：{exc}")
                opts = {}
            # 攒这一趟的跨段状态：目前只有「别的角色是不是已经被 V 藏起来了」。
            # 按 V 在死亡回城段（复活后），还原在跑楼层之前；中途失败 / 停止时
            # 由 _pipeline 兜底还原，否则下一趟再按 V 会反过来把路人放出来。
            state: dict[str, bool] = {}
            opts["_state"] = state
            started = time.monotonic()
            ok = self._run_one(pid, hint, opts)
            spent = time.monotonic() - started
            if state.get("others_hidden"):
                # 没跑到「跑楼层」就结束了（中途失败 / 被叫停）：这时路人还藏着，
                # 必须放出来，否则下一趟再按 V 会反过来把路人放回去、藏起自己人。
                if self._stop.is_set():
                    self._emit(
                        "log",
                        f"{label}：已停止，别的角色还藏着，自己按一下 "
                        f"{sell_mod.HIDE_KEY} 还原",
                    )
                else:
                    self._release_others(self._hwnd, label, state)
            if self._stop.is_set():
                # 用户点了「停止」：这一段是被强行掐断的，既不算完成也不算失败，
                # 别打「完成！！！」，免得他以为这一趟真跑完了。
                return
            if ok:
                # 用户约定（2026-12-05）：一个角色整趟跑完要有一行**一眼能看见**的
                # 日志，多角色时还要直接告诉他下一个是谁 —— 日志框只有 4 行高，
                # 普通色的「完成」两秒就被刷走了，所以单独发一个 milestone 事件，
                # 由界面用加粗大字画出来。
                nxt = ""
                if index < total:
                    nxt = f"　→ 下一个：{self._targets[index][1]}"
                self._emit(
                    "milestone",
                    f"角色【{label}】清理垃圾完成！！！"
                    f"用时 {fmt_span(spent)}{nxt}",
                )
            else:
                failed.append(label)
                self._emit(
                    "milestone_bad",
                    f"角色【{label}】这一趟没跑完（跑了 {fmt_span(spent)}），"
                    "挂机保持停止",
                )
            if index < total:
                if self._gate.wait(1.5):
                    return
        if total > 1:
            total_span = fmt_span(time.monotonic() - began)
            if failed:
                self._emit(
                    "error",
                    f"zz清垃圾跑完 {total} 个角色（总耗时 {total_span}），"
                    f"其中 {len(failed)} 个没跑完："
                    f"{'、'.join(failed)}（它们的挂机保持停止）",
                )
            else:
                self._emit(
                    "action",
                    f"zz清垃圾：{total} 个角色全部跑完（总耗时 {total_span}）",
                )

    def _run_one(
        self, pid: int, hint: str, opts: dict[str, object],
    ) -> bool:
        """一个角色跑完整趟 ①~⑥；返回是否全部走完。

        某个角色失败只记一笔，不打断后面角色 —— 它自己的挂机保持停止、不会点
        「开始」，由 `_pipeline` 接着跑列表里的下一个。
        """
        panel = gamewindow.panel_of(pid, self._targets_getter)
        if panel is None:
            self._emit("error", "这一行的草球伴侣已经不在运行了")
            return False
        who = str(opts.get("who") or hint or panel.name or f"PID {pid}")
        if not panel.name:
            self._emit("error", f"{who}：读不到角色名，不知道哪个游戏窗口是它的")
            return False
        if not automation.is_elevated():
            self._emit(
                "error",
                "权限不足：zz清垃圾要真实点鼠标键盘、点草球伴侣的按钮，本程序必须和"
                "游戏一样以管理员身份运行。请关掉后用「运行.bat」重新启动。",
            )
            return False

        raw_stages = opts.get("stages")
        if isinstance(raw_stages, str):
            raw_stages = [raw_stages]
        stages = [s for s in (raw_stages or DEFAULT_STAGES) if s in ALL_STAGES]
        if not stages:
            stages = list(DEFAULT_STAGES)
        total = len(stages)
        self._emit(
            "action",
            f"{who}：zz清垃圾开始 —— " + " → ".join(STAGE_LABELS[s] for s in stages),
        )

        # ① 显示游戏窗口（还不停挂机）
        hwnd = gamewindow.ensure_shown(
            who, getattr(panel, "button", None), self._gate, self._emit,
            self.window_timeout,
        )
        if not hwnd:
            self._emit("error", f"{who}：没找到它的游戏窗口，zz清垃圾停下")
            return False
        # 收尾兜底要用（中途失败时把 V 藏起来的路人放出来）
        self._hwnd = hwnd
        if self._stop.is_set():
            return False

        # ①.5 画面自检：两条抓图通道各试一次，结论直接写进日志。
        # 用户约定（2026-12-04）：锁屏 / 熄屏实验就靠这条日志定性 ——
        # 输入桌面是不是 Default、相机 A 是不是全黑、相机 B 拍到的是什么。
        self._probe_and_report(hwnd, who)

        # ② 起步层数：每个角色只读一次，之后一直沿用（不再重读）。
        #    必须趁「还挂在挂机位置」时读 —— 死亡回城之后角色在复活点，读 Y 没意义。
        remembered = self._floors.get(who)
        if remembered is not None:
            level: int | None = remembered
            self._emit(
                "log",
                f"{who}：沿用上次记住的第 {level} 层（不重新读坐标，"
                "角色这会儿可能已经不在挂机位置了）",
            )
        else:
            level = read_start_floor(hwnd, who, self._gate, self._emit)
            if level is not None:
                self._floors[who] = level
                self._emit(
                    "action",
                    f"{who}：记住这一趟的起步层数 = 第 {level} 层"
                    "（以后每趟都用它，不再重读）",
                )
        if self._stop.is_set():
            return False

        # ③ 再点「停止」停挂机
        if not gamewindow.ensure_stopped(who, panel, self._gate, self._emit):
            self._emit("error", f"{who}：挂机没停下来，zz清垃圾不往下跑")
            return False
        if self._stop.is_set():
            return False

        try:
            fallback = int(opts.get("fallback_target", 5))
        except (TypeError, ValueError):
            fallback = 5
        target = level if level is not None else fallback
        target = max(1, min(tower_mod.TOP_FLOOR, target))
        if level is None:
            self._emit("log", f"{who}：起步层数没读到，改用第 {target} 层当目标")
        else:
            self._emit(
                "action",
                f"{who}：这一趟的目标层数 = 起步记录的第 {target} 层"
                "（不看界面上选的层数）",
            )

        # ④ 一段一段往下跑。用户约定（2026-12-03）：**每个步骤最多重试 5 次**。
        # 以前某一段只要报一次 error（例如卖垃圾按 ESC 没关掉窗口）整条龙就停死，
        # 现在先恢复画面再重跑这一段；重试都过不去才真正停下，且挂机保持停止。
        try:
            retries = int(opts.get("retry_times", 5) or 5)
        except (TypeError, ValueError):
            retries = 5
        retries = max(1, min(10, retries))
        try:
            retry_wait = float(opts.get("retry_wait", 2.0) or 2.0)
        except (TypeError, ValueError):
            retry_wait = 2.0
        retry_wait = max(0.2, min(15.0, retry_wait))

        # 每段实际花了多久（含段内重试）—— 跑完在日志里报一次，方便看哪段最拖
        spent: dict[str, float] = {}
        for index, stage in enumerate(stages, 1):
            if self._stop.is_set():
                return False
            label = STAGE_LABELS[stage]
            stage_started = time.monotonic()
            seg_opts = self._stage_options(stage, opts, who, target)
            # 跑楼层之前把 V 藏起来的路人放出来（用户约定 2026-12-05）：
            # 前面卖垃圾 / 石碑 / 进屋都在主城或洞里跟人挤，藏着更清爽；
            # 到了洞六要一层层爬、又要恢复挂机，一直藏着自己看着也别扭。
            # 只在这一段**开始前**按一次，段内重试不会再按（否则又藏回去了）。
            if stage == "tower" and isinstance(opts.get("_state"), dict):
                self._release_others(hwnd, who, opts["_state"])  # type: ignore[arg-type]
            ok = False
            for attempt in range(1, retries + 1):
                if self._stop.is_set():
                    return False
                # 暂停中不启动下一段（当前段正在跑时，它自己的等待已被闸门冻住）
                if self._wait_if_paused():
                    return False
                if attempt == 1:
                    self._emit(
                        "action", f"===== zz清垃圾 {index}/{total}：{label} =====",
                    )
                else:
                    self._emit(
                        "action",
                        f"===== zz清垃圾 {index}/{total}：{label}"
                        f" 第 {attempt}/{retries} 次重试 =====",
                    )
                runner = self._make_runner(stage)
                if runner is None:
                    ok = True      # stages 已过滤，理论不会发生
                    break
                if self._drive(runner, pid, seg_opts):
                    ok = True
                    break
                if self._stop.is_set():
                    return False
                if attempt < retries:
                    # 「读不到坐标」的常见原因之一是角色半路躺下了：死亡遮罩把整个
                    # 画面压暗，右上角地图栏跟着糊掉，于是每一段都只会报读不到。
                    # 这时再重试 4 次纯属白等（实测石碑那段烧了 29 秒），所以先探
                    # 一眼死活，躺下了就直接停、把原因写清楚。
                    dead = revive.looks_dead(hwnd)
                    if dead:
                        self._emit(
                            "error",
                            f"{who}：「{label}」没跑完，而且角色已经躺下了"
                            f"（{dead}）—— 死亡遮罩会把地图栏压糊，"
                            "所以这一段一直「读不到坐标」。"
                            "这一趟停下，挂机保持停止；重新点 zz清垃圾 会从"
                            "「死亡回城」重新跑一遍",
                        )
                        return False
                    self._emit(
                        "log",
                        f"{who}：「{label}」第 {attempt} 次没跑完，"
                        f"{retry_wait:.0f} 秒后重跑（还剩 {retries - attempt} 次机会）",
                    )
                    # 锁屏 / 切到登录界面时两路抓图都是黑的，读坐标必然失败。
                    # 用户是开着轮询跑一整晚的，中途锁屏很正常 —— 这种情况等解锁，
                    # 不要把 5 次重试白烧掉（实测 2026-12-05 石碑那段 29 秒全废）。
                    self._wait_unlocked(who)
                    if self._gate.wait(retry_wait):
                        return False
                    self._recover(hwnd, panel, who)
            spent[label] = time.monotonic() - stage_started
            if not ok:
                self._emit(
                    "error",
                    f"{who}：「{label}」重试 {retries} 次都没跑完，"
                    f"zz清垃圾停在这里（这一段耗了 {fmt_span(spent[label])}），"
                    "挂机保持停止",
                )
                return False
            self._emit(
                "log",
                f"===== zz清垃圾 {index}/{total}：{label} 完成"
                f"（{fmt_span(spent[label])}） =====",
            )

        # 五段各花了多久，一次报清楚 —— 想优化哪一段，看这条就够了
        self._emit(
            "log",
            f"{who}：各段耗时 "
            + " / ".join(f"{name} {fmt_span(span)}" for name, span in spent.items()),
        )

        # ⑤ 点「开始」恢复挂机（跑楼层那段自己也点，这里幂等兜底）
        if self._stop.is_set():
            return False
        if not gamewindow.ensure_running(who, panel, self._gate, self._emit):
            self._emit("error", f"{who}：最后没点成「开始」，手动点一下")
            self._report_map(hwnd, who)
            return False
        self._emit("action", f"{who}：挂机已恢复")
        # 先读一次最终位置（截图要求窗口还露着），再收窗口
        self._report_map(hwnd, who)

        # ⑥ 第 10 步：点「隐藏」把游戏窗口收起来 —— 挂机已经在跑了，
        #    留着窗口只是占着屏幕。藏不起来不影响这一趟的结果。
        if self._stop.is_set():
            return True
        gamewindow.ensure_hidden(
            who, getattr(panel, "button", None), self._gate, self._emit,
        )
        # 这里不再重复打「全部完成」：_pipeline 会给每个跑完的角色发一条
        # 醒目的 milestone（那条才是用户要看的），这里只留一句普通日志。
        self._emit("log", f"{who}：窗口已隐藏")
        return True

    def _wait_unlocked(self, who: str, timeout: float = 900.0) -> None:
        """屏幕锁着就等着，解锁了再让这一段重试。

        锁屏（Win+L）或屏保要求登录时，输入桌面会从 Default 变成 Winlogon：
        PrintWindow 和屏幕抓取都只能拿到黑图，于是每一段都报「读不到坐标」。
        以前这种情形只会把 5 次重试烧完然后收工 —— 可人只是走开了一下。
        这里最多等 `timeout` 秒，等到了就继续；等不到还是照常报错停下。
        """
        desk = vision.input_desktop_name()
        if not desk or desk.lower() == "default":
            return
        minutes = max(1, int(round(timeout / 60)))
        self._emit(
            "log",
            f"{who}：屏幕锁上了（输入桌面={desk}），抓不到游戏画面 —— "
            f"解锁后自动接着跑，最多等 {minutes} 分钟",
        )
        deadline = time.monotonic() + max(30.0, float(timeout))
        while time.monotonic() < deadline:
            if self._stop.is_set():
                return
            if self._gate.wait(3.0):
                return
            desk = vision.input_desktop_name()
            if not desk or desk.lower() == "default":
                self._emit("action", f"{who}：屏幕解锁了，接着跑")
                return
        self._emit("error", f"{who}：等了 {minutes} 分钟还没解锁，这一趟停下")

    def _make_runner(self, stage: str):
        getter = self._targets_getter
        if stage == "death":
            return DeathRunner(getter, window_timeout=self.window_timeout)
        if stage == "sell":
            return SellRunner(getter, window_timeout=self.window_timeout)
        if stage == "stele":
            return SteleRunner(getter, window_timeout=self.window_timeout)
        if stage == "spider":
            return SpiderRunner(getter, window_timeout=self.window_timeout)
        if stage == "tower":
            return TowerRunner(getter, window_timeout=self.window_timeout)
        return None

    def _stage_options(
        self, stage: str, opts: dict[str, object], who: str, target: int,
    ) -> dict[str, object]:
        """把一条龙的配置拆成某一段要用的 options（和各段按钮传的保持一致）。"""
        base: dict[str, object] = {
            "who": who,
            # 段内动作（收窗等）的重试次数跟段级重试保持一致
            "retries": opts.get("retry_times", 5),
            # 跨段的可变状态（目前就一个 others_hidden）：死亡回城按 V 藏人时
            # 要在这个 dict 上打标记，跑楼层之前 / 收尾兜底再据此还原
            "_state": opts.get("_state"),
        }
        if stage == "death":
            base.update({
                "death_key": opts.get("death_key", config.DEATH_KEY_DEFAULT),
                "death_press_wait": opts.get(
                    "death_press_wait", config.DEATH_PRESS_WAIT
                ),
                "death_check_every": opts.get(
                    "death_check_every", config.DEATH_CHECK_DEFAULT
                ),
                "death_timeout": opts.get("death_timeout", config.DEATH_TIMEOUT),
                # 复活后要走到的位置（默认 (114, 30)）
                "anchor": opts.get("home_point"),
                "walk_tolerance": opts.get("walk_tolerance", 6),
                "walk_timeout": opts.get("walk_timeout", 90.0),
                "walk_speed": opts.get("walk_speed", 13.0),
                "walk_fix_y": opts.get("walk_fix_y", False),
            })
        elif stage == "sell":
            base.update({
                "ui_wait": opts.get("ui_wait", 0.7),
                "sell_wait": opts.get("sell_wait", 60.0),
                "sell_check_every": opts.get("sell_check_every", sell_mod.CHECK_EVERY),
                # 三个技能键：仙体 / 莲花咒 / 吃蜘蛛药
                "skill_junk": opts.get("sell_skill_junk", "Q"),
                "skill_equip": opts.get("sell_skill_equip", "F"),
                "skill_after": opts.get("sell_skill_after", "W"),
                # 卖完垃圾、还原「隐藏别的角色」之后按一下：上坐骑
                "mount_key": opts.get("sell_mount_key", "D"),
                "anchor": opts.get("home_point"),
            })
        elif stage == "stele":
            base.update({
                "ui_wait": opts.get("ui_wait", 0.7),
                "point": list(opts.get("stele_point") or [0.210, 0.455]),
                "entry": list(opts.get("stele_entry") or [35, 24]),
                "walk": list(opts.get("stele_walk") or [25, 26]),
                "nudge_units": opts.get("stele_nudge_units", 10),
                "nudge_steps": opts.get("stele_nudge_steps", 5),
            })
        elif stage == "spider":
            base.update({
                "walk": list(opts.get("spider_walk") or [56, 26]),
                "tolerance": opts.get("spider_tolerance", 4),
                "y_range": list(opts.get("spider_y") or [27, 31]),
                "jump": opts.get("spider_jump", "SPACE"),
                "portal": list(opts.get("spider_portal") or [73, 31]),
                "portal_tolerance": opts.get("spider_portal_tolerance", 1),
                "up": opts.get("spider_up", "UP"),
            })
        elif stage == "tower":
            # 关键：目标层数用起步记录的那层，不是界面上选的层数
            base.update({
                "target": target,
                "shift": opts.get("shift", tower_mod.SHIFT_DISTANCE),
                "up": "UP",
            })
        return base

    def _wait_if_paused(self) -> bool:
        """暂停中一直挂起；返回 True 表示被叫停，False 表示可以继续。"""
        while self._paused.is_set():
            if self._stop.is_set():
                return True
            time.sleep(0.12)
        return self._stop.is_set()

    def _probe_and_report(self, hwnd: int, who: str) -> None:
        """两条抓图通道各试一次，把「现在能不能看清画面」写进日志。

        这一步只读不写（不点鼠标、不按键、不挪窗口），所以锁屏实验里放在最前面
        最安全：它不会把系统从锁屏状态弄醒，也不会影响后面的判定。
        """
        try:
            probe = vision.probe_capture(hwnd)
        except Exception as exc:  # noqa: BLE001
            self._emit("log", f"{who}：画面自检失败（{exc}）")
            return

        self._emit("log", f"{who}：画面自检 —— " + vision.describe_probe(probe))
        desktop = str(probe.get("desktop") or "")
        if desktop and desktop.lower() != "default":
            self._emit(
                "error",
                f"{who}：当前不在 Default 桌面（{desktop}），说明电脑处于锁屏 / 屏保"
                "登录界面：截图只能拿到登录界面，OCR 一定认不出游戏里的字。"
                "鼠标键盘事件通常也进不去游戏，这一趟大概率要卡住",
            )
            return

        print_item = probe.get("print")
        if isinstance(print_item, dict) and print_item.get("ok"):
            if print_item.get("blank"):
                self._emit(
                    "log",
                    f"{who}：相机 A（PrintWindow）这次是全黑，已按配置"
                    + (
                        "强制使用（grab_print_only=true，黑图也交给 OCR）"
                        if vision.PRINT_ONLY
                        else "自动退回相机 B（屏幕抓取）"
                    ),
                )
        else:
            self._emit("log", f"{who}：相机 A（PrintWindow）抓不到，只能用相机 B")

    def _recover(self, hwnd: int, panel, who: str) -> None:
        """某一段失败、准备重跑之前，把画面恢复成干净状态。

        段失败时常常伴着「窗口被收起 / 残留对话框没关 / 焦点跑到别的窗口」，
        直接重跑会一直卡在同一个地方。这里做三件幂等的事：把游戏窗口叫回来、
        切回前台、按几下 ESC 把残留窗口收掉。恢复动作的日志用静默 emit 吞掉，
        免得重试期间刷出一堆「按了 ESC 窗口还开着」之类的红字干扰判断；
        任何一步失败都不影响重试本身。
        """
        quiet: Emit = lambda _kind, _payload: None
        self._emit("log", f"{who}：重跑前先恢复画面（叫回窗口 / 切前台 / 收残留窗口）")
        try:
            gamewindow.ensure_shown(
                who, getattr(panel, "button", None), self._gate, quiet,
                self.window_timeout,
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            walk.ensure_front(hwnd)
        except Exception:  # noqa: BLE001
            pass
        try:
            sell_mod._esc(hwnd, who, self._gate, quiet, retries=2)
        except Exception:  # noqa: BLE001
            pass

    def _release_others(self, hwnd: int, who: str, state: dict[str, bool]) -> None:
        """按一下 V 把藏起来的别的角色放出来（跑楼层之前 / 中途失败时兜底）。

        V 是**开关**：重生段按下去是「藏」，再按一下才是「放」。所以这里只在
        `state['others_hidden']` 为真时才按，按完立刻把标记清掉 —— 同一趟里
        被调用两次也不会把路人又藏回去（段内重试、收尾兜底都会走这里）。

        按不进去不算致命：留一句提示让人自己按一下，流程照旧往下走。
        """
        if not state.get("others_hidden"):
            return
        key = sell_mod.HIDE_KEY
        if not hwnd:
            state["others_hidden"] = False
            self._emit("log", f"{who}：没拿到游戏窗口，角色显示自己按 {key} 还原一下")
            return
        try:
            walk.ensure_front(hwnd)
            ok, how = keypress.send_key(hwnd, key)
        except Exception as exc:  # noqa: BLE001
            self._emit("log", f"{who}：还原角色显示失败（{exc}）")
            return
        if ok and "窗口消息" not in how:
            state["others_hidden"] = False
            self._emit("action", f"{who}：按 {key} 把别的角色放出来")
        else:
            self._emit(
                "log", f"{who}：没能自动还原角色显示（{how}），自己按一下 {key}"
            )

    def _drive(self, runner, pid: int, options: dict[str, object]) -> bool:
        """同步驱动一个段：转发日志，等它结束；出错 / 被叫停就返回 False。

        各段失败时都会发 error；成功时一般还会发一次 arrived（带最终地图位置）。
        个别情况下点完「开始」窗口被收起，arrived 读不出来，这时只要没报 error
        就仍然算这段走完了，只是补一条日志说明没拿到最终位置。

        暂停靠注入闸门实现：各 Runner 都把 stop 存在 `_stop` 上、`start()` 里只
        clear 不重新赋值，所以把闸门塞进去，段流程里所有 `stop.wait()` 就都会在
        暂停时原地冻住 —— 不用改 5 个 Runner。
        """
        runner._stop = self._gate
        if not runner.start(pid, options):
            self._emit("error", "这一段没能启动（上一段可能还在跑）")
            return False
        failed = False
        arrived = False

        def _pump() -> None:
            nonlocal failed, arrived
            for kind, payload in runner.drain():
                if kind == "done":
                    continue
                if kind == "error":
                    failed = True
                elif kind == "arrived":
                    arrived = True
                self._emit(kind, payload)

        while True:
            _pump()
            if not runner.running:
                _pump()  # 收尾再排一次，别丢最后一两条日志
                break
            if self._stop.is_set():
                runner.stop()
                deadline = time.monotonic() + 8.0
                while runner.running and time.monotonic() < deadline:
                    time.sleep(0.1)
                _pump()
                return False
            self._stop.wait(0.15)

        if not failed and not arrived:
            self._emit(
                "log",
                "这一段没报错但也没报最终位置（窗口可能被收起来了），接着往下走",
            )
        return not failed

    def _report_map(self, hwnd: int, who: str) -> None:
        try:
            info = vision.read_map_info(hwnd)
        except Exception:  # noqa: BLE001
            return
        self._emit("arrived", (who, info))


__all__ = [
    "ChainRunner", "ChainGate", "read_start_floor", "options_from_config",
    "ALL_STAGES", "STAGE_LABELS",
]
