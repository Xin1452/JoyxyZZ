"""把某个角色的游戏窗口弄到屏幕上 —— 读地图、发按键都要先过这一步。"""

from __future__ import annotations

import threading
from typing import Callable

from . import automation, vision

Emit = Callable[[str, object], None]


def panel_of(pid: int, targets_getter: Callable[[], list[str]]):
    """按 PID 找到对应面板；面板已经退出则返回 None。"""
    for panel in automation.collect_panels(targets_getter()):
        if panel.pid == pid:
            return panel
    return None


def wait_for_window(character: str, stop: threading.Event,
                    timeout: float = 10.0) -> int:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hwnd = vision.find_game_window(character)
        if hwnd:
            return hwnd
        if stop.wait(0.25):
            return 0
    return 0


def _button_text(button) -> str:
    """读按钮上现在的文字（「显示」还是「隐藏」、「停止」还是「开始」）。"""
    try:
        return automation.get_text(button.hwnd).strip()
    except Exception:  # noqa: BLE001
        return ""


def _join_ready(text: str) -> bool:
    """「开始」「开始挂机」都算已经停止挂机了。"""
    return text.startswith("开")


def _stopping(text: str) -> bool:
    """「停止」「停止挂机」= 正在挂机。"""
    return text.startswith("停")


def ensure_shown(who: str, button, stop: threading.Event,
                 emit: Emit, timeout: float = 10.0) -> int:
    """第 0 步之一：把游戏窗口弄出来，返回窗口句柄（失败返回 0）。

    按钮是开关，文字就是当前状态的反面：写着「显示」说明窗口藏着，点一下就出来；
    写着「隐藏」说明窗口本该是露着的（可能是被最小化/被别的窗口压住），
    这时候再点反而把它藏回去，所以换成直接把窗口拉出来。
    """
    import time

    hwnd = vision.find_game_window(who)
    if hwnd:
        emit("log", f"{who}：游戏窗口已经是显示状态，不用点「显示」")
        return hwnd

    if button is not None:
        # 草球伴侣是以管理员权限启动的，普通权限发过去的消息会被 UIPI
        # 静默丢弃（SendMessage 不报错，按钮也不动），必须先拦一道。
        if not automation.is_elevated():
            emit(
                "error",
                "权限不足：本程序需要以管理员身份运行才能点动草球伴侣的按钮"
                "（请关掉后用「运行.bat」重新启动，会提示提权）",
            )
            return 0
        text = _button_text(button)
        if text.startswith("隐"):
            # 按钮写着「隐藏」= 窗口本该露着，只是被最小化/压住了，别再点它
            emit("log", f"{who}：按钮是「{text}」，说明窗口只是被收起来了，直接拉出来")
        else:
            emit("action", f"{who}：点击「{text or '显示'}」显示游戏窗口")
            if automation.click_button(button):
                hwnd = wait_for_window(who, stop, timeout=6.0)
                if hwnd:
                    emit("action", f"{who}：游戏窗口已显示")
                    return hwnd
                emit("log", f"{who}：点了「{text or '显示'}」窗口还没出来，直接把它拉出来")
            else:
                emit("log", f"{who}：点击「{text or '显示'}」失败，直接尝试拉出窗口")
    else:
        emit("log", f"{who}：找不到「显示」按钮，直接尝试拉出窗口")

    hwnd = vision.find_game_window(who, visible_only=False)
    if not hwnd:
        emit("log", f"{who}：连隐藏的窗口也没找到，可能这个角色还没进游戏")
        return 0
    vision.restore_window(hwnd)
    time.sleep(0.2)
    return wait_for_window(who, stop, timeout=timeout)


def ensure_stopped(who: str, panel, stop: threading.Event,
                   emit: Emit, timeout: float = 3.0) -> bool:
    """第 0 步之二：点「停止」让角色别再挂机。

    按钮是开关：写着「停止」= 正在挂机，点一下变「开始」；已经写着「开始」就
    说明停过了，**绝对不能再点**（再点又开起挂机）。点完以「按钮变成开始」为准。
    """
    import time

    button = getattr(panel, "stop", None)
    if button is None:
        emit("log", f"{who}：面板上没找到「停止」按钮，跳过停止挂机这一步")
        return True

    text = _button_text(button)
    if _join_ready(text):
        emit("log", f"{who}：按钮是「{text}」，说明已经停止挂机了，不用再点")
        return True

    if not automation.is_elevated():
        emit(
            "error",
            "权限不足：本程序需要以管理员身份运行才能点动草球伴侣的按钮"
            "（请关掉后用「运行.bat」重新启动，会提示提权）",
        )
        return False

    for attempt in (1, 2):
        if stop.is_set():
            return False
        emit("action", f"{who}：点击「{text or '停止'}」停止挂机")
        if not automation.click_button(button):
            emit("log", f"{who}：点击停止按钮失败")
            break

        deadline = time.monotonic() + max(1.0, timeout)
        while time.monotonic() < deadline:
            if stop.wait(0.2):
                return False
            now = _button_text(button)
            if _join_ready(now):
                emit("action", f"{who}：挂机已停止（按钮变成「{now}」）")
                return True
        text = _button_text(button)
        if attempt == 1:
            emit("log", f"{who}：按钮还没变成「开始」（现在是「{text}」），再点一次")

    emit(
        "error",
        f"{who}：点了停止按钮但按钮没变成「开始」（现在是「{text}」），"
        "确认一下是不是还在挂机",
    )
    return False


def ensure_running(who: str, panel, stop: threading.Event,
                   emit: Emit, timeout: float = 3.0) -> bool:
    """最后一步：点「开始」恢复挂机。

    和 ensure_stopped 正好反过来：写着「开始」= 已经停了，点一下变「停止」；
    已经写着「停止」= 正在挂机，**一步都不点**（再点就把挂机停了）。
    """
    import time

    button = getattr(panel, "stop", None)
    if button is None:
        emit("log", f"{who}：面板上没找到「开始」按钮，跳过开挂机这一步")
        return True

    text = _button_text(button)
    if _stopping(text):
        emit("log", f"{who}：按钮是「{text}」，说明已经在挂机了，不用再点")
        return True

    if not automation.is_elevated():
        emit(
            "error",
            "权限不足：本程序需要以管理员身份运行才能点动草球伴侣的按钮"
            "（请关掉后用「运行.bat」重新启动，会提示提权）",
        )
        return False

    for attempt in (1, 2):
        if stop.is_set():
            return False
        emit("action", f"{who}：点一下草球伴侣的「{text or '开始'}」开始挂机")
        if not automation.click_button(button):
            emit("log", f"{who}：点击开始按钮失败")
            break

        deadline = time.monotonic() + max(1.0, timeout)
        while time.monotonic() < deadline:
            if stop.wait(0.2):
                return False
            now = _button_text(button)
            if _stopping(now):
                emit("action", f"{who}：挂机已开始（按钮变成「{now}」）")
                return True
        text = _button_text(button)
        if attempt == 1:
            emit("log", f"{who}：按钮还没变成「停止」（现在是「{text}」），再点一次")

    emit(
        "error",
        f"{who}：点了开始按钮但按钮没变成「停止」（现在是「{text}」），"
        "确认一下挂机有没有开起来",
    )
    return False


def _wait_hidden(who: str, stop: threading.Event, timeout: float) -> bool:
    """等游戏窗口变成「看不见」；返回是否已经藏好。"""
    import time

    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        if not vision.find_game_window(who):
            return True
        if stop.wait(0.2):
            return False
    return not vision.find_game_window(who)


def ensure_hidden(who: str, button, stop: threading.Event,
                  emit: Emit, timeout: float = 5.0) -> bool:
    """第 10 步：点「隐藏」把游戏窗口收起来（挂机已经在跑，不必占着屏幕）。

    按钮是开关：写着「隐藏」= 窗口露着，点一下收起来；写着「显示」= 已经藏好了，
    一下都不点（再点又把它叫出来）。点完以「窗口确实看不见了」为准，不认按钮文字
    自己变没变。点不动按钮（权限不足 / 找不到按钮）时直接用 ShowWindow 藏起来，
    对挂机没影响 —— 下次跑一条龙时 ensure_shown 会先把它叫出来。

    这一步只影响画面，藏不起来也不算一条龙失败。
    """
    hwnd = vision.find_game_window(who)
    if not hwnd:
        emit("log", f"{who}：游戏窗口已经是隐藏状态，不用点「隐藏」")
        return True

    if button is None:
        emit("log", f"{who}：面板上没找到「显示/隐藏」按钮，直接把窗口藏起来")
    elif not automation.is_elevated():
        emit(
            "log",
            f"{who}：权限不足点不动「隐藏」按钮，直接把窗口藏起来"
            "（挂机不受影响）",
        )
    else:
        for attempt in (1, 2):
            if stop.is_set():
                return True
            try:
                text = _button_text(button)
                if text.startswith("显"):
                    emit("log", f"{who}：按钮是「{text}」，说明窗口已经藏好了")
                    return True
                emit("action", f"{who}：点击「{text or '隐藏'}」收起游戏窗口")
                clicked = bool(automation.click_button(button))
            except Exception as exc:  # noqa: BLE001
                # 按钮句柄失效之类：别让收窗口这一步把整条龙带崩
                emit("log", f"{who}：点「隐藏」出错（{exc}），直接藏窗口")
                break
            if not clicked:
                emit("log", f"{who}：点击「隐藏」失败，直接把窗口藏起来")
                break
            if _wait_hidden(who, stop, timeout):
                emit("action", f"{who}：游戏窗口已隐藏")
                return True
            if attempt == 1:
                emit("log", f"{who}：点完「隐藏」窗口还露着，再点一次")

    try:
        hwnd = vision.find_game_window(who)
        if not hwnd:
            emit("action", f"{who}：游戏窗口已隐藏")
            return True
        vision.hide_window(hwnd)
    except Exception as exc:  # noqa: BLE001
        emit("log", f"{who}：藏窗口时出错（{exc}），这一步跳过，不影响挂机")
        return True
    if _wait_hidden(who, stop, 2.0):
        emit("action", f"{who}：游戏窗口已隐藏")
    else:
        emit("log", f"{who}：窗口没能收起来（不影响挂机），下次跑一条龙会自动处理")
    return True


def prepare(panel, who: str, stop: threading.Event,
            emit: Emit, timeout: float = 10.0) -> int:
    """一条龙的起手两步：先把游戏窗口显示出来，再把挂机停掉。

    顺序不能反：挂机没停，角色会自己跑开，后面走位全白走；窗口没显示，
    停止按钮虽然还能点（消息点击不依赖可见），但后面的截图读坐标没法做。
    """
    hwnd = ensure_shown(who, getattr(panel, "button", None), stop, emit, timeout)
    if not hwnd:
        return 0
    if not ensure_stopped(who, panel, stop, emit):
        # 挂机没停下来就别往下跑了：角色自己会跑，走位和点击全会乱
        emit("error", f"{who}：挂机没停下来，先不往下跑（手动点一下「停止」再试）")
        return 0
    return hwnd


def open_window(who: str, button, stop: threading.Event,
                emit: Emit, timeout: float = 10.0) -> int:
    """保证这个角色的游戏窗口在前台可见，返回窗口句柄（失败返回 0）。"""
    return ensure_shown(who, button, stop, emit, timeout)
