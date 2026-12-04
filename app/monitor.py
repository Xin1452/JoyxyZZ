"""后台轮询线程：定时扫描进程，把结果投递给界面线程。

界面线程只负责渲染，扫描放在独立线程里，避免刷新时窗口卡顿。
支持「暂停自动刷新 + 手动单次刷新」。
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

from . import scanner


class Monitor:
    """周期性扫描目标进程，结果通过队列交给 UI 消费。"""

    def __init__(
        self,
        targets_getter: Callable[[], list[str]],
        mode_getter: Callable[[], str],
        interval_getter: Callable[[], int],
        namer: Callable[[list[int]], dict[int, str]] | None = None,
        name_ttl: float = 3.0,
    ) -> None:
        self._targets_getter = targets_getter
        self._mode_getter = mode_getter
        self._interval_getter = interval_getter
        self._namer = namer
        self._name_ttl = name_ttl
        # PID → (角色名, 取到时间)；读窗口文字比扫进程慢，缓存几秒
        self._names: dict[int, tuple[str, float]] = {}

        self._queue: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._paused = threading.Event()
        self._thread: threading.Thread | None = None

    # -------------------------------------------------- 生命周期

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop, name="process-monitor", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._paused.set()
        else:
            self._paused.clear()
            self._wake_event.set()

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    def request_refresh(self) -> None:
        """立刻执行一次扫描，不等下一个周期。"""
        self._wake_event.set()

    # -------------------------------------------------- 结果队列

    def drain(self) -> list[tuple[str, object]]:
        items: list[tuple[str, object]] = []
        while True:
            try:
                items.append(self._queue.get_nowait())
            except queue.Empty:
                return items

    # -------------------------------------------------- 内部循环

    def _attach_names(self, result: "scanner.ScanResult") -> None:
        """给每个进程补上角色名（读窗口文字较慢，按 PID 缓存几秒）。"""
        if not self._namer or not result.targets:
            return

        now = time.monotonic()
        pids = [p.pid for p in result.targets]
        stale = [
            pid for pid in pids
            if pid not in self._names or now - self._names[pid][1] > self._name_ttl
        ]
        if stale:
            try:
                fresh = self._namer(stale) or {}
            except Exception:  # 读名字失败不能影响进程统计
                fresh = {}
            for pid in stale:
                self._names[pid] = (fresh.get(pid, ""), now)

        alive = set(pids)
        for pid in [k for k in self._names if k not in alive]:
            self._names.pop(pid, None)

        for proc in result.targets:
            proc.character = self._names.get(proc.pid, ("", 0.0))[0]

    def _scan_once(self) -> None:
        try:
            result = scanner.scan(self._targets_getter(), self._mode_getter())
            self._attach_names(result)
            self._queue.put(("result", result))
        except Exception as exc:  # 单次失败不应让线程退出
            self._queue.put(("error", str(exc)))

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            if self._paused.is_set():
                # 暂停期间：只响应手动刷新，不占用 CPU
                self._wake_event.wait()
                self._wake_event.clear()
                if self._stop_event.is_set():
                    break
                self._scan_once()
                continue

            tick = time.perf_counter()
            self._scan_once()

            interval = max(0.2, float(self._interval_getter() or 1))
            elapsed = time.perf_counter() - tick
            self._wake_event.wait(timeout=max(0.05, interval - elapsed))
            self._wake_event.clear()
