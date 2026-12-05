"""把界面日志同时写进软件同目录的 `zz.log`（用户约定 2026-12-04）。

界面上的日志关掉窗口就没了，跑一轮出了问题想回头看很难。所以每一条 `_log()`
都顺手追加一行到 `zz.log`：

    2026-12-04 06:12:33  [info] 卖垃圾（Mad5）：显示窗口 → 停止挂机 → …
    2026-12-04 06:13:02  [error] Mad5：按了 5 次 ESC 窗口还开着…

几条规矩：

* **追加写**，关掉程序再开继续往后接，不清空；
* 文件超过 5 MB 就改名成 `zz.log.1`（只留一份旧的），避免越拖越大；
* 写日志是「顺手的事」，任何 IO 异常都吞掉 —— 不能因为磁盘满 / 文件被占用
  把主流程带崩。
"""

from __future__ import annotations

import datetime as dt
import os
import threading

FILENAME = "zz.log"
BACKUP = "zz.log.1"
MAX_BYTES = 5 * 1024 * 1024

_lock = threading.Lock()

_KIND_TAG = {
    "error": "error", "on": "ok", "off": "info", "info": "info",
    # 角色整趟跑完 / 没跑完（用户约定 2026-12-05）：zz.log 里也留个明显的标记，
    # 事后回头翻的时候能一眼看出每趟的边界
    "milestone": "done", "milestone_bad": "fail",
}


def path() -> str:
    """zz.log 的完整路径：跟 main.py 同一个目录（不是当前工作目录）。"""
    from . import config

    return os.path.join(config.project_root(), FILENAME)


def _rotate(target: str) -> None:
    """太大了就把旧的改名留一份，新文件从空的开始写。"""
    try:
        if os.path.getsize(target) < MAX_BYTES:
            return
        backup = os.path.join(os.path.dirname(target), BACKUP)
        if os.path.exists(backup):
            os.remove(backup)
        os.replace(target, backup)
    except OSError:
        pass


def write(message: str, kind: str = "info") -> None:
    """追加一行。绝不抛异常。"""
    text = str(message or "").replace("\r", " ").replace("\n", " ")
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tag = _KIND_TAG.get(str(kind or "info"), "info")
    line = f"{stamp}  [{tag}] {text}\n"
    with _lock:
        target = path()
        try:
            _rotate(target)
            with open(target, "a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass


def session(app_version: str) -> None:
    """程序启动时打一条分隔行，方便在一大段日志里找到每趟的起点。"""
    try:
        write("-" * 60, "info")
        write(f"程序启动 · 版本 {app_version}", "info")
    except Exception:  # noqa: BLE001
        pass


__all__ = ["write", "session", "path", "FILENAME"]
