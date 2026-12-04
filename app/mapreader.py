"""读地图：把某一行的游戏窗口显示出来，再识别右上角的地图名与坐标。"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

from . import gamewindow, vision


class MapReader:
    """一次读取任务，跑在后台线程里，结果通过队列交给界面。"""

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

    # -------------------------------------------------- 生命周期

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self, pid: int) -> bool:
        if self.running:
            return False
        self._pid = pid
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="map-reader", daemon=True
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
            self._emit("action", f"{who}：准备读取地图")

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

            info = self._read_with_retry(hwnd)
            self._emit("result", (panel.pid, who, info))
        except vision.DependencyMissing as exc:
            self._emit("error", str(exc))
        except Exception as exc:  # noqa: BLE001
            self._emit("error", f"读取失败：{exc}")
        finally:
            self._emit("done", None)

    def _read_with_retry(self, hwnd: int, tries: int = 4) -> vision.MapInfo:
        """刚显示出来的窗口头一帧可能是空的，失败就等一下再抓。"""
        last: Exception | None = None
        for index in range(tries):
            if self._stop.is_set():
                break
            time.sleep(0.45 if index == 0 else 0.7)
            try:
                return vision.read_map_info(hwnd)
            except vision.MapNotFound as exc:
                last = exc
        raise last or vision.MapNotFound("没抓到画面")
