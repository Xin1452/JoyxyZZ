"""往某个角色的游戏窗口里发一次按键，跑在后台线程里。"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

from . import automation, gamewindow, keypress


class KeyRunner:
    """一次按键任务。界面点一下按钮就走一遍，结果通过队列回传。"""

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
        self._key = "A"

    # -------------------------------------------------- 生命周期

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self, pid: int, key: str) -> bool:
        if self.running:
            return False
        self._pid = pid
        self._key = key
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="key-runner", daemon=True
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

    # -------------------------------------------------- 主流程

    def _run(self) -> None:
        try:
            panel = gamewindow.panel_of(self._pid, self._targets_getter)
            if panel is None:
                self._emit("error", "这一行的草球伴侣已经不在运行了")
                return

            who = panel.name or f"PID {panel.pid}"
            if not panel.name:
                self._emit(
                    "error",
                    f"{who}：读不到角色名，无法确定哪个游戏窗口是它的，先跳过",
                )
                return

            # 游戏是提权进程，普通权限抢不到它的前台，按键也就送不进去。
            # 不硬拦（对方万一是同等权限就还能发），但先把话说在前面。
            if not automation.is_elevated():
                self._emit(
                    "log",
                    "提醒：当前是普通权限，游戏窗口大概率抢不到前台，"
                    "按键可能不生效（用「运行.bat」启动可自动提权）",
                )

            hwnd = gamewindow.open_window(
                who, panel.button, self._stop, self._emit, self.window_timeout
            )
            if not hwnd:
                self._emit(
                    "error",
                    f"{who}：没找到它的游戏窗口，可能这个角色还没进游戏",
                )
                return
            if self._stop.is_set():
                return

            time.sleep(0.2)  # 窗口刚切到前台，给它一点时间准备好
            ok, how = keypress.send_key(hwnd, self._key)
            if not ok:
                self._emit("error", f"{who}：{how}")
                return
            self._emit("sent", (panel.pid, who, keypress.describe_key(self._key), how))
        except Exception as exc:  # noqa: BLE001
            self._emit("error", f"发送按键失败：{exc}")
        finally:
            self._emit("done", None)
