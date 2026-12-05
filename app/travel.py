"""回城 → 找土地公 → 选目的地 → 二次确认，一段接一段地跑完一条路线。

默认两段：平顶山土地 → 宝象国，再从宝象国土地 → 碗子山黄金塔。

**角色躺着的时候走另一条路**（用户实测 2026-12-04）：挂机被怪打死之后按 A 没
任何反应（人死了走不动），游戏给的出口是死亡提示框上的「去与阎王谈判」——
点它进阎王殿，右键阎王点「复活到主城」，人就在碗子山黄金塔的土地公旁边站起来
了。那两段 NPC 传送等于被这一下省掉，只剩最后那段走位。所以每趟开跑先看一眼
有没有死亡提示：有就走 revive.py 那条支线，落地后再看它在哪张地图、把对应的
几段跳过；没有就还是老老实实按 A 回城。详见 `_pipeline` 和 `_pending_after_revive`。

为什么这么绕：游戏是 DirectDraw 自绘，画面里一个控件都没有，所以每一步都是
「截图 → OCR 找到那几个字 → 按字的位置真实点鼠标」。好处是换分辨率、窗口
挪位置、窗口被拖小了都还能对上，不用维护一堆硬编码坐标。

前提是窗口必须在前台 —— 后台点鼠标会点到别的程序上，所以每一步点击前都会
再确认一次前台，切不过去就立刻停下报错。
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

from . import (
    automation, detect, gamewindow, keypress, locate, mouse, revive, routecache,
    sell, vision, walk,
)

# NPC 名字牌出现在画面中下部，聊天栏和快捷栏都在更下面，裁掉
NPC_ROI = (0.05, 0.26, 0.95, 0.72)
# 弹窗基本占满画面中部，只留边上一点余量
DIALOG_ROI = (0.03, 0.05, 0.97, 0.92)

CONFIRM_KEYWORD = "确定"

# 对话框右下角「关闭」按钮的位置（画面比例）。两个土地公的对话框都一样大，
# 按钮就贴在同一个角落；画面上残留对话框时点它收掉，免得后面的点击点到对话框上。
CLOSE_POINT = (0.636, 0.754)


def _legs_from(opts: dict[str, object]) -> list[dict[str, object]]:
    """从任务参数里取出路线；没有 route 就退回单段（npc + target），兼容老调用。"""
    legs: list[dict[str, object]] = []
    raw = opts.get("route")
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if not isinstance(item, dict):
                continue
            npc = str(item.get("npc") or "").strip()
            target = str(item.get("target") or "").strip()
            if not (npc and target):
                continue
            leg: dict[str, object] = {"npc": npc, "target": target}
            dest = item.get("walk")
            if isinstance(dest, (list, tuple)) and len(dest) == 2:
                try:
                    leg["walk"] = (int(dest[0]), int(dest[1]))
                except (TypeError, ValueError):
                    pass
            legs.append(leg)
    if not legs:
        npc = str(opts.get("npc") or "").strip()
        target = str(opts.get("target") or "").strip()
        if npc and target:
            legs.append({"npc": npc, "target": target})
    return legs


def _pending_after_revive(
    legs: list[dict[str, object]], map_name: str
) -> tuple[list[dict[str, object]], bool]:
    """复活之后还剩哪几段传送要跑。

    复活在「主城」，而主城往往正好是路线里某一段的目的地（默认路线里就是最后
    那段：碗子山黄金塔）。所以从「目的地 = 当前地图」那一段开始接着跑，它前面
    的段整段跳过；**但那一段自己的走位还要走** —— 复活点在土地公旁边
    (130, 45) 附近，走位目标是 (114, 30)，不是同一个地方。返回的第二个值就是
    「第一段只走位、不用再找土地公」。

    一张都对不上（比如复活点被改到别的城）就整条路线照跑，不做假设。
    """
    here = locate.normalize(map_name)
    if not here:
        return legs, False
    for index, leg in enumerate(legs):
        target = locate.normalize(str(leg.get("target") or ""))
        # 「碗子山黄金塔」既是地图名也是菜单行；OCR 少认一个字也算对上
        if target and (target in here or here in target):
            return legs[index:], True
    return legs, False


class TravelRunner:
    """一次「回城传送」任务，跑在后台线程里，进度通过队列回传。"""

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

    # -------------------------------------------------- 生命周期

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
            target=self._run, name="travel-runner", daemon=True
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

    def _wait(self, seconds: float) -> bool:
        """等一会儿；返回 True 表示期间被要求停止。"""
        return self._stop.wait(max(0.0, seconds))

    # -------------------------------------------------- 主流程

    def _run(self) -> None:
        # 流程全程把光标留在游戏里：游戏弹窗鼠标一移出窗口就自己收起，
        # 点完立刻挪回去等于刚打开就关掉。结束（成功或失败）再挪回原处。
        spot = mouse.cursor_pos()
        try:
            self._pipeline()
        except vision.DependencyMissing as exc:
            self._emit("error", str(exc))
        except Exception as exc:  # noqa: BLE001
            self._emit("error", f"回城传送失败：{exc}")
        finally:
            try:
                mouse.move_cursor(*spot)
            except Exception:  # noqa: BLE001
                pass
            self._emit("done", None)

    def _pipeline(self) -> None:
        opts = self._opts
        key = str(opts.get("key", "A"))
        travel_wait = float(opts.get("travel_wait", 3.0))  # type: ignore[arg-type]
        ui_wait = float(opts.get("ui_wait", 0.7))  # type: ignore[arg-type]
        leg_wait = float(opts.get("leg_wait", 3.5))  # type: ignore[arg-type]
        walk_wait = float(opts.get("walk_wait", 2.5))  # type: ignore[arg-type]
        walk_tolerance = int(opts.get("walk_tolerance", 1))  # type: ignore[arg-type]
        walk_timeout = float(opts.get("walk_timeout", 90.0))  # type: ignore[arg-type]
        walk_speed = float(opts.get("walk_speed", 13.0))  # type: ignore[arg-type]
        walk_fix_y = bool(opts.get("walk_fix_y", False))
        legs = _legs_from(opts)
        if not legs:
            self._emit("error", "没有配置传送路线（route 是空的），不知道要去哪")
            return

        panel = gamewindow.panel_of(self._pid, self._targets_getter)
        if panel is None:
            self._emit("error", "这一行的草球伴侣已经不在运行了")
            return
        who = panel.name or f"PID {panel.pid}"
        if not panel.name:
            self._emit("error", f"{who}：读不到角色名，不知道哪个游戏窗口是它的")
            return

        # 普通权限下 UIPI 会把鼠标注入静默丢掉（SetCursorPos 直接返回失败），
        # 点了也白点、还等半天超时，不如当场说清楚。
        if not automation.is_elevated():
            self._emit(
                "error",
                "权限不足：回城传送要点游戏画面里的鼠标，本程序必须和游戏一样以"
                "管理员身份运行。请关掉后用「运行.bat」重新启动（会自动提权）。",
            )
            return

        hwnd = gamewindow.prepare(
            panel, who, self._stop, self._emit, self.window_timeout
        )
        if not hwnd:
            self._emit("error", f"{who}：没找到它的游戏窗口，可能这个角色还没进游戏")
            return
        if self._stop.is_set():
            return

        # 1. 先看角色是不是躺着。躺着的时候按 A 完全没反应（人死了走不动），
        #    只能点死亡提示框上的「去与阎王谈判」→ 阎王殿 → 右键阎王 → 复活到主城。
        #    用户约定（2026-12-04）：这条路走完之后角色已经在主城（碗子山黄金塔）
        #    的土地公旁边，所以路线里前面那几段传送整段省掉，直接接最后那段走位。
        pending = legs
        skip_first_leg = False
        if revive.probe_death(hwnd, who, self._stop, self._emit):
            landing = revive.run(
                hwnd, who, self._stop, self._emit,
                retries=int(  # type: ignore[arg-type]
                    opts.get("revive_retries") or opts.get("retries") or 3
                ),
            )
            if landing is None:
                return
            if self._stop.is_set():
                return
            pending, skip_first_leg = _pending_after_revive(legs, landing.map_name)
            left = len(pending) - (1 if skip_first_leg else 0)
            self._emit(
                "action",
                f"{who}：复活流程走完，现在在 {landing} —— "
                + (
                    "已经站在目的地，不用再找土地公，直接走位"
                    if left <= 0
                    else f"还剩 {left} 段土地公传送要跑"
                ),
            )
        else:
            # 正常的回城（只在第一段之前按一次）
            self._emit("action", f"{who}：按 {keypress.describe_key(key)} 回城")
            ok, how = keypress.send_key(hwnd, key)
            if not ok:
                self._emit("error", f"{who}：{how}")
                return
            if "窗口消息" in how:
                # 键没真正送进去，后面必然找不到 NPC，别浪费时间
                self._emit("error", f"{who}：{how}")
                return
            if self._wait(travel_wait):
                return

        # 2. 一段一段地传送：每段都是「右键土地公 → 点菜单里的目的地 → 确定」
        total = len(pending)
        last_walk: tuple[int, int] | None = None
        for index, leg in enumerate(pending, 1):
            # 上一段点完确定后游戏在切场景，等它加载完再找下一个土地公
            if index > 1 and self._wait(leg_wait):
                return
            tag = who if total == 1 else f"{who} [{index}/{total}]"
            npc = str(leg.get("npc") or "")
            target = str(leg.get("target") or "")
            if index == 1 and skip_first_leg:
                # 复活后已经站在这段的目的地上了，只差走位
                self._emit("log", f"{tag}：已经在「{target}」，不用再找「{npc}」")
            elif not self._do_leg(hwnd, tag, npc, target, ui_wait):
                return

            dest = leg.get("walk")
            if isinstance(dest, (list, tuple)) and len(dest) == 2:
                # 刚落地时场景还在加载，地图栏的坐标要等它稳定了才准
                if self._wait(walk_wait):
                    return
                last_walk = (int(dest[0]), int(dest[1]))
                self._emit("action", f"{who}：走位到 ({dest[0]}, {dest[1]})")
                arrived = walk.walk_to(
                    hwnd, (int(dest[0]), int(dest[1])), self._stop, self._emit,
                    tolerance=walk_tolerance, timeout=walk_timeout,
                    speed=routecache.walk_speed(walk_speed), fix_y=walk_fix_y,
                    # 坐标只在「确实站在目标地图上」时才可信
                    expect_map=target,
                )
                # 这次实测出来的速度记下来，下次第一步就能按住差不多的时长
                if walk.last_speed() >= 3.0:
                    routecache.set_walk_speed(walk.last_speed())
                if not arrived:
                    return

        # 3. 顺路卖垃圾：到站后找「道具货郎」清背包（配置里 auto_sell 打开才做）
        if opts.get("sell"):
            self._emit("action", f"{who}：传送和走位都完成了，接着找道具货郎卖垃圾")
            # 把这一段要走到的位置告诉卖垃圾流程：自动售卖这一阵子角色可能被
            # 带着走开，它靠这个坐标自己判断要不要先走回来
            if not sell.run(hwnd, who, self._stop, self._emit, {
                "sell_wait": opts.get("sell_wait", 60.0),
                "sell_check_every": opts.get("sell_check_every", sell.CHECK_EVERY),
                "skill_junk": opts.get("sell_skill_junk", "Q"),
                "skill_equip": opts.get("sell_skill_equip", "F"),
                "skill_after": opts.get("sell_skill_after", "W"),
                # 卖完顺带上坐骑（默认 D），键名同样跟配置走
                "mount_key": opts.get("sell_mount_key", "D"),
                "ui_wait": ui_wait,
                "anchor": last_walk,
                "retries": opts.get("retries", 5),
            }):
                return

        self._report_map(hwnd, who)

    def _shot(self, hwnd: int) -> tuple[int, int, bytes]:
        """抓一帧干净画面：先把窗口真正弄到最前，再把光标挪开。"""
        # 草球伴侣平时把游戏窗口隐藏着，隐藏窗口也可能「有前台」，光看前台
        # 会抓到桌面上的字，所以这里统一走 ensure_front（会先 ShowWindow）
        if not walk.ensure_front(hwnd):
            raise RuntimeError(locate.FRONT_LOST)
        # 光标停在哪就压住哪里的字，先挪到画面上方空白处
        mouse.park(hwnd)
        time.sleep(0.08)
        return vision.capture_for_text(hwnd)

    def _do_leg(
        self, hwnd: int, who: str, npc: str, target: str, ui_wait: float
    ) -> bool:
        """走完一段传送。

        有记住的位置就照着点（一步 2 秒），没有才逐字识别（一步 13 秒）；
        照着点没点中的话自动退回识别，并且重新记一遍位置。
        """
        try:
            cw, ch, data = self._shot(hwnd)
        except RuntimeError as exc:
            self._emit("error", f"{who}：{exc}")
            return False

        cached = routecache.points(npc, target, (cw, ch))
        if not cached:
            return self._leg_ocr(hwnd, who, npc, target, ui_wait)

        self._emit("action", f"{who}：按记住的位置直接传送（不认字）")
        state = self._leg_cached(
            hwnd, who, npc, target, ui_wait, cached, (cw, ch, data)
        )
        if state == "ok":
            return True
        if state == "error":
            return False
        if state == "no_menu":
            self._emit(
                "log", f"{who}：记住的位置没点开菜单，改用逐字识别（也会重新记一遍）",
            )
            return self._leg_ocr(hwnd, who, npc, target, ui_wait)
        # no_confirm：菜单还开着，只差二次确认那一下
        self._emit("log", f"{who}：菜单开了但没等到确认框，直接找「确定」")
        return self._confirm_by_ocr(hwnd, who)

    def _leg_cached(
        self,
        hwnd: int,
        who: str,
        npc: str,
        target: str,
        ui_wait: float,
        cached: dict[str, tuple[float, float]],
        first: tuple[int, int, bytes],
    ) -> str:
        """照着记住的位置点一遍。

        返回 "ok" / "no_menu" / "no_confirm" / "error"，让上层决定退到哪一步。
        每一步都用像素校验（detect）确认界面真的变了才往下走 —— 校验只要几十
        毫秒，过不了就退回 OCR，不会因为判断错了乱点。
        """
        cw, ch, data = first

        # 画面上残留着对话框时先关掉：这时候右键 NPC 会点在对话框上，
        # 接着再点「菜单位置」就可能点到别的目的地，白花钱
        if detect.state(cw, ch, data) != detect.NONE:
            self._emit("log", f"{who}：画面上还开着对话框，先点「关闭」")
            ok, how = mouse.click(
                hwnd, cw, ch, cw * CLOSE_POINT[0], ch * CLOSE_POINT[1],
                "left", restore=False,
            )
            if not ok:
                self._emit("error", f"{who}：{how}")
                return "error"
            mouse.park(hwnd)
            if self._wait(0.4):
                return "error"
            cw, ch, data = self._shot(hwnd)
            if detect.state(cw, ch, data) != detect.NONE:
                self._emit(
                    "error", f"{who}：那个对话框关不掉，先手动关一下再点传送",
                )
                return "error"

        # 1. 右键土地公
        px = cached["npc"][0] * cw
        py = cached["npc"][1] * ch
        ok, how = mouse.click(hwnd, cw, ch, px, py, "right", restore=False)
        if not ok:
            self._emit("error", f"{who}：{how}")
            return "error"
        mouse.park(hwnd)
        self._emit("log", f"{who}：{how}（记住的位置），等菜单")
        if self._wait(ui_wait):
            return "error"
        cw, ch, data = self._shot(hwnd)
        if detect.state(cw, ch, data) == detect.NONE:
            return "no_menu"
        self._emit("log", f"{who}：菜单已弹出")

        # 2. 点菜单里的目的地
        mx, my = cached["menu"][0] * cw, cached["menu"][1] * ch
        ok, how = mouse.click(hwnd, cw, ch, mx, my, "left", restore=False)
        if not ok:
            self._emit("error", f"{who}：{how}")
            return "error"
        mouse.park(hwnd)
        if self._wait(0.55):
            return "error"
        cw, ch, data = self._shot(hwnd)
        if detect.state(cw, ch, data) != detect.CONFIRM:
            return "no_confirm"

        # 3. 点二次确认
        fx, fy = cached["confirm"][0] * cw, cached["confirm"][1] * ch
        ok, how = mouse.click(hwnd, cw, ch, fx, fy, "left", restore=False)
        if not ok:
            self._emit("error", f"{who}：{how}")
            return "error"
        self._emit("action", f"{who}：已点确定（走的是记住的位置），这一段完成")
        return "ok"

    def _leg_ocr(
        self, hwnd: int, who: str, npc: str, target: str, ui_wait: float
    ) -> bool:
        """逐字识别走完一段（慢，但不需要事先知道任何位置）。"""
        # 找土地公（画面里 OCR 认名字牌）
        # 单次 OCR 要 3~4 秒（五开游戏时 CPU 很吃紧），所以超时都按「至少认两遍」给
        self._emit("action", f"{who}：在画面里找「{npc}」")
        block, size = locate.find(
            hwnd, npc, NPC_ROI, timeout=13.0, interval=0.5,
            prefer="bottom", prefer_exact=True, stop=self._stop,
        )
        if block is None:
            self._dump(hwnd, NPC_ROI, who, f"画面里没找到「{npc}」")
            return False
        cw, ch = size
        self._emit("log", f"{who}：找到 {block}（分数 {block.score:.2f}），右键点它")

        # 名字牌在脚边，真正的可点区域在它上面；第一次点得偏了再往上补一次
        menu = None
        hit: tuple[float, float] | None = None
        for lift in (0.45, 1.35):
            px = block.cx
            py = block.top - block.height * lift
            ok, how = mouse.click(hwnd, cw, ch, px, py, "right", restore=False)
            if not ok:
                self._emit("error", f"{who}：{how}")
                return False
            # 光标停在这块名字牌上会压住刚弹出来的菜单文字，先挪开再去认
            mouse.park(hwnd)
            self._emit("log", f"{who}：{how}，等菜单弹出来")
            if self._wait(ui_wait):
                return False
            # 排除确认框那句「传送至碗子山黄金塔将花费2银」，它含地名
            menu, size = locate.find(
                hwnd, target, DIALOG_ROI, timeout=7.0, interval=0.4,
                exclude=("传送", "确定", "花费"), stop=self._stop,
            )
            if menu is not None:
                hit = (px, py)
                break
            self._emit("log", f"{who}：没弹菜单，换个位置再点一次")
        if menu is None:
            self._dump(hwnd, DIALOG_ROI, who, f"右键「{npc}」后没等到菜单")
            return False
        cw, ch = size
        self._emit("action", f"{who}：点菜单「{menu.text}」")
        menu_xy = (menu.cx, menu.cy)

        # 点目的地
        ok, how = mouse.click(hwnd, cw, ch, menu.cx, menu.cy, "left", restore=False)
        if not ok:
            self._emit("error", f"{who}：{how}")
            return False
        # 光标正压在菜单项上，会把弹出来的确认框按钮文字挡住（「确定」只剩「确」）
        mouse.park(hwnd)
        if self._wait(ui_wait):
            return False

        confirm, size = self._find_confirm(hwnd, who)
        if confirm is None:
            return False
        cw, ch = size
        ok, how = self._click_confirm(hwnd, cw, ch, confirm)
        if not ok:
            self._emit("error", f"{who}：{how}")
            return False
        self._emit("action", f"{who}：已点确定，这一段传送完成")

        # 这一趟点过的三个位置记下来，下次直接照着点（一段 2 秒）
        if hit and routecache.remember(npc, target, (cw, ch), {
            "npc": (hit[0] / cw, hit[1] / ch),
            "menu": (menu_xy[0] / cw, menu_xy[1] / ch),
            "confirm": (confirm.cx / cw, confirm.cy / ch),
        }):
            self._emit("log", f"{who}：已记住这段的位置，下次不用再认字")
        return True

    def _find_confirm(self, hwnd: int, who: str):
        """在画面里找二次确认弹窗的「确定」按钮。"""
        confirm, size = locate.find(
            hwnd, CONFIRM_KEYWORD, DIALOG_ROI, timeout=7.0, interval=0.4,
            exact=True, exclude=("传送", "花费", "吗"), stop=self._stop,
        )
        if confirm is None:
            self._dump(hwnd, DIALOG_ROI, who, "没等到二次确认弹窗")
        else:
            self._emit("log", f"{who}：确认弹窗 {confirm}")
        return confirm, size

    def _click_confirm(self, hwnd: int, cw: int, ch: int, confirm) -> tuple[bool, str]:
        click_x = confirm.cx
        if locate.normalize(confirm.text) != locate.normalize(CONFIRM_KEYWORD):
            # 按钮字只认出「确」这种缺字块时，它偏在按钮左侧，往右补半个字宽才是正中
            click_x += max(1, confirm.width // 2)
        return mouse.click(hwnd, cw, ch, click_x, confirm.cy, "left", restore=False)

    def _confirm_by_ocr(self, hwnd: int, who: str) -> bool:
        """菜单已经开着，只差确认那一下：认一下「确定」再点。"""
        confirm, size = self._find_confirm(hwnd, who)
        if confirm is None:
            return False
        cw, ch = size
        ok, how = self._click_confirm(hwnd, cw, ch, confirm)
        if not ok:
            self._emit("error", f"{who}：{how}")
            return False
        self._emit("action", f"{who}：已点确定，这一段传送完成")
        return True

    # -------------------------------------------------- 收尾

    def _report_map(self, hwnd: int, who: str) -> None:
        """传送完顺手读一眼地图栏，让人知道到底到没到。"""
        # 跨地图传送要等场景加载完，地图栏才更新
        if self._wait(2.2):
            return
        try:
            info = vision.read_map_info(hwnd)
        except Exception:  # noqa: BLE001
            self._emit("log", f"{who}：传送已提交（地图栏没读出来，自己看一眼）")
            return
        self._emit("arrived", (who, info))

    def _dump(
        self,
        hwnd: int,
        roi: tuple[float, float, float, float],
        who: str,
        reason: str,
    ) -> None:
        """失败时把这一帧认出来的字打出来，省得靠猜。"""
        try:
            if not keypress.force_foreground(hwnd):
                self._emit("error", f"{who}：{reason}（{locate.FRONT_LOST}）")
                return
            time.sleep(0.12)
            # 先把光标挪开：它可能正压在某行字上，挡住的就是要看的那一行
            cw, ch, _ = vision.capture_for_text(hwnd)
            mouse.park(hwnd)
            time.sleep(0.1)
            cw, ch, data = vision.capture_for_text(hwnd)
            blocks = locate.ocr_blocks(cw, ch, data, roi)
            self._emit(
                "error",
                f"{who}：{reason}。当前画面认到的是：{locate.describe(blocks)}",
            )
        except Exception:  # noqa: BLE001
            self._emit("error", f"{who}：{reason}")


__all__ = ["TravelRunner", "NPC_ROI", "DIALOG_ROI"]
