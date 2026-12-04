"""程序入口。

用法：
    python main.py              正常启动图形界面（会自动申请管理员权限）
    python main.py --check      命令行自检：打印当前检出结果后退出
    python main.py --candidates 列出名称含「草球 / 伴侣」的进程（核实用）
    python main.py --buttons    只探测窗口与「显示/隐藏」按钮位置，不点击
    python main.py --map Mad2   命令行读一次地图（不给角色名就读第一个面板）
    python main.py --key Mad2 C 命令行给某个角色发一次按键（省略按键则用配置里的）
    python main.py --travel Mad2 命令行跑一次完整路线（回城 → 两段传送 → 走位）
    python main.py --walk Mad2 114 30  命令行按住方向键走到 (114, 30)
    python main.py --sell Mad2   命令行在碗子山黄金塔卖垃圾（含仙体Q/莲花咒F/蜘蛛药W；聊天框认到「售卖完成」就走）
    python main.py --stele Mad2  命令行先走到 (35,24) 且 x≤35 → 0~30 找石碑 → 塞信纸 → 进秘道
    python main.py --spider Mad2 命令行进屋 → 跳上平台 → 走到 73 → 按「上」换地图
    python main.py --tower Mad2 3 30 命令行在蜘蛛洞六跑到第 3 层再往旁边挪 30 格
    python main.py --chain Mad2 命令行跑完整一条龙（起步记层数，最后跑回那层 → 点开始 → 点隐藏）
    python main.py --chain Mad2 tower 只跑指定几段（调试用：travel/sell/stele/spider/tower）
    python main.py --no-elevate 不提权（只看数量时用，点不动按钮）

轮询（每 N 分钟自动跑一次一条龙）只在图形界面里，用工具栏的「轮询」开关 +
「每 N 分钟」设置，状态存在 config.json 的 poll_enabled / poll_interval_min。

延迟开跑（chain_delay_enabled / chain_delay_sec）和抓图通道（grab_print_only）
都读 config.json：前者让 --chain 也先等几秒再动手，后者强制只用相机 A 抓图。
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading

# 允许直接双击 / 从任意工作目录启动
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import APP_NAME, __version__  # noqa: E402


def is_elevated() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def ensure_elevated() -> bool:
    """不是管理员就用 UAC 提权重启自己，返回 True 表示已交给新进程。

    为什么必须在 Python 里做而不是交给 .bat：bat 里走 PowerShell 的
    Start-Process -Verb RunAs 传中文路径很容易失败，而且失败是静默的
    （照样启动，只是还是普通权限）。ShellExecuteW 是 Unicode 接口，
    不会因为中文路径出问题。
    """
    if is_elevated() or "--no-elevate" in sys.argv:
        return False

    args = [a for a in sys.argv[1:] if a != "--no-elevate"]
    if getattr(sys, "frozen", False):
        # 打包成 exe：自己就是可执行文件，直接把参数原样传给自己。
        # 这时 sys.executable 是 exe 路径，__file__ 指向解包目录里的 main.py。
        target = sys.executable
        params = subprocess.list2cmdline(args)
        workdir = os.path.dirname(os.path.abspath(sys.executable))
    else:
        script = os.path.abspath(__file__)
        target = sys.executable
        params = subprocess.list2cmdline([script] + args)
        workdir = os.path.dirname(script)
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", target, params, workdir, 1
        )
    except Exception:  # noqa: BLE001
        return False
    # >32 才是成功；1223 是用户在 UAC 点了「否」
    return rc > 32


def enable_dpi_awareness() -> None:
    """按显示器 DPI 适配。

    必须是 per-monitor（2）而不是 system（1）：游戏窗口本身不感知 DPI，
    用 system 级别时抓图会被系统缩放，地图栏截出来是错的。
    """
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def _cli_check() -> int:
    from app import config, scanner

    cfg = config.load()
    result = scanner.scan(cfg.target_names, cfg.match_mode)
    print(f"{APP_NAME} v{__version__}")
    print(f"目标进程 : {'、'.join(cfg.target_names)}（匹配方式 {cfg.match_mode}）")
    print(f"命中数量 : {result.count}")
    print(f"系统进程 : {result.total_processes}    扫描耗时: {result.elapsed_ms} ms")
    for proc in result.targets:
        print(
            f"  PID {proc.pid:<7} {proc.name:<24} "
            f"{proc.memory_mb:>7.1f} MB  {proc.path or '（无权限）'}"
        )
    return 0


def _cli_candidates() -> int:
    from app import scanner

    rows = scanner.search_candidates(["草球", "伴侣", "companion"])
    print(f"名称含「草球 / 伴侣 / companion」的进程：{len(rows)} 个")
    for pid, name, path in rows:
        print(f"  PID {pid:<7} {name:<24} {path}")
    if not rows:
        print("  未找到，可确认目标程序是否已经启动。")
    return 0


def _cli_buttons() -> int:
    from app import automation, config, scanner

    cfg = config.load()
    pids = {p.pid for p in scanner.scan(cfg.target_names, cfg.match_mode).targets}
    windows = automation.find_target_windows(pids)
    print(f"运行中进程 {len(pids)} 个，识别到主窗口 {len(windows)} 个\n")
    for index, win in enumerate(windows, 1):
        button = automation.find_toggle_button(win)
        print(
            f"[{index}] PID {win.pid}  hwnd={win.hwnd}  标题={win.title!r}"
            f"  位置=({win.left},{win.top}) 尺寸={win.width}x{win.height}"
        )
        if button:
            print(
                f"     按钮「{button.text}」 hwnd={button.hwnd} "
                f"中心=({button.cx},{button.cy}) "
                f"距右下角=({win.right - button.cx},{win.bottom - button.cy})"
            )
        else:
            print("     未找到「显示/隐藏」按钮")
    return 0


def _pick_panel(who: str):
    """按角色名挑面板；指名道姓但没找到就报错，不再静默退回第一个。"""
    from app import automation, config

    cfg = config.load()
    panels = automation.collect_panels(list(cfg.target_names), cfg.match_mode)
    if not panels:
        print("没找到运行中的草球伴侣")
        return None
    if not who:
        return panels[0]

    for panel in panels:
        if (panel.name or "").lower() == who.strip().lower():
            return panel

    names = "、".join(
        f"{p.name or '（读不到名字）'}(PID {p.pid})" for p in panels
    )
    print(f"没有角色名是「{who}」的面板。当前读到的是：{names}")
    return None


def _cli_map() -> int:
    """命令行读一次地图：python main.py --map Mad2"""
    from app import config, mapreader

    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    panel = _pick_panel(args[0] if args else "")
    if panel is None:
        return 1

    cfg = config.load()
    reader = mapreader.MapReader(lambda: list(cfg.target_names))
    reader.start(panel.pid)
    code = 0
    while True:
        done = False
        for kind, payload in reader.drain():
            print(f"[{kind}] {payload}")
            if kind == "error":
                code = 1
            if kind == "done":
                done = True
        if done:
            return code
        import time

        time.sleep(0.2)


def _cli_key() -> int:
    """命令行发一次按键：python main.py --key Mad2 C"""
    from app import config, keyrunner

    cfg = config.load()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    who = args[0] if args else ""
    key = args[1] if len(args) > 1 else cfg.send_key

    panel = _pick_panel(who)
    if panel is None:
        return 1

    runner = keyrunner.KeyRunner(lambda: list(cfg.target_names))
    runner.start(panel.pid, key)
    code = 0
    while True:
        done = False
        for kind, payload in runner.drain():
            print(f"[{kind}] {payload}")
            if kind == "error":
                code = 1
            if kind == "done":
                done = True
        if done:
            return code
        import time

        time.sleep(0.2)


def _cli_walk() -> int:
    """命令行走到某个坐标：python main.py --walk Mad2 114 30"""
    from app import config, gamewindow, routecache, walk

    cfg = config.load()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) < 3:
        print("用法：python main.py --walk 角色名 X Y")
        return 2
    who, xs, ys = args[0], args[1], args[2]
    try:
        target = (int(xs), int(ys))
    except ValueError:
        print(f"坐标要是整数：{xs} {ys}")
        return 2

    panel = _pick_panel(who)
    if panel is None:
        return 1
    hwnd = gamewindow.open_window(
        who, panel.button, threading.Event(),
        lambda kind, payload: print(f"[{kind}] {payload}"),
    )
    if not hwnd:
        print("没找到它的游戏窗口")
        return 1

    ok = walk.walk_to(
        hwnd, target, threading.Event(),
        lambda kind, payload: print(f"[{kind}] {payload}"),
        tolerance=cfg.walk_tolerance, timeout=cfg.walk_timeout,
        speed=routecache.walk_speed(cfg.walk_speed), fix_y=cfg.walk_fix_y,
    )
    if walk.last_speed() >= 3.0:
        routecache.set_walk_speed(walk.last_speed())
    return 0 if ok else 1


def _cli_travel() -> int:
    """命令行跑一次回城传送：python main.py --travel Mad2"""
    from app import config, travel

    cfg = config.load()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    who = args[0] if args else ""

    panel = _pick_panel(who)
    if panel is None:
        return 1

    runner = travel.TravelRunner(lambda: list(cfg.target_names))
    runner.start(panel.pid, {
        "key": cfg.send_key,
        "route": [dict(x) for x in cfg.route],
        "travel_wait": cfg.travel_wait,
        "ui_wait": cfg.ui_wait,
        "leg_wait": cfg.leg_wait,
        "walk_tolerance": cfg.walk_tolerance,
        "walk_timeout": cfg.walk_timeout,
        "walk_wait": cfg.walk_wait,
        "walk_speed": cfg.walk_speed,
        "walk_fix_y": cfg.walk_fix_y,
        "sell": cfg.auto_sell,
        "sell_wait": cfg.sell_wait,
        "sell_check_every": cfg.sell_check_every,
        "sell_skill_junk": cfg.sell_skill_junk,
        "sell_skill_equip": cfg.sell_skill_equip,
        "sell_skill_after": cfg.sell_skill_after,
        "retries": cfg.retry_times,
    })
    code = 0
    while True:
        done = False
        for kind, payload in runner.drain():
            print(f"[{kind}] {payload}")
            if kind == "error":
                code = 1
            if kind == "done":
                done = True
        if done:
            return code
        import time

        time.sleep(0.2)


def _cli_sell() -> int:
    """命令行找道具货郎卖垃圾：python main.py --sell Mad2"""
    from app import config, sell

    cfg = config.load()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    who = args[0] if args else ""

    panel = _pick_panel(who)
    if panel is None:
        return 1

    runner = sell.SellRunner(lambda: list(cfg.target_names))
    runner.start(panel.pid, {
        "ui_wait": cfg.ui_wait,
        "sell_wait": cfg.sell_wait,
        "sell_check_every": cfg.sell_check_every,
        "skill_junk": cfg.sell_skill_junk,
        "skill_equip": cfg.sell_skill_equip,
        "skill_after": cfg.sell_skill_after,
        "retries": cfg.retry_times,
    })
    code = 0
    while True:
        done = False
        for kind, payload in runner.drain():
            print(f"[{kind}] {payload}")
            if kind == "error":
                code = 1
            if kind == "done":
                done = True
        if done:
            return code
        import time

        time.sleep(0.2)


def _cli_stele() -> int:
    """命令行塞信纸：python main.py --stele Mad2"""
    from app import config, stele

    cfg = config.load()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    who = args[0] if args else ""

    panel = _pick_panel(who)
    if panel is None:
        return 1

    runner = stele.SteleRunner(lambda: list(cfg.target_names))
    runner.start(panel.pid, {
        "ui_wait": cfg.ui_wait,
        "point": list(cfg.stele_point),
        "entry": list(cfg.stele_entry),
        "walk": list(cfg.stele_walk),
        "nudge_units": cfg.stele_nudge_units,
        "nudge_steps": cfg.stele_nudge_steps,
        "retries": cfg.retry_times,
    })
    code = 0
    while True:
        done = False
        for kind, payload in runner.drain():
            print(f"[{kind}] {payload}")
            if kind == "error":
                code = 1
            if kind == "done":
                done = True
        if done:
            return code
        import time

        time.sleep(0.2)


def _cli_spider() -> int:
    """命令行进屋跳跃：python main.py --spider Mad2"""
    from app import config, spider

    cfg = config.load()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    who = args[0] if args else ""

    panel = _pick_panel(who)
    if panel is None:
        return 1

    runner = spider.SpiderRunner(lambda: list(cfg.target_names))
    runner.start(panel.pid, {
        "walk": list(cfg.spider_walk),
        "tolerance": cfg.spider_tolerance,
        "y_range": list(cfg.spider_y),
        "jump": cfg.spider_jump,
        "portal": list(cfg.spider_portal),
        "portal_tolerance": cfg.spider_portal_tolerance,
        "up": cfg.spider_up,
    })
    code = 0
    while True:
        done = False
        for kind, payload in runner.drain():
            print(f"[{kind}] {payload}")
            if kind == "error":
                code = 1
            if kind == "done":
                done = True
        if done:
            return code
        import time

        time.sleep(0.2)


def _cli_tower() -> int:
    """命令行跑楼层：python main.py --tower Mad2 3 [横移格数]"""
    from app import config, tower

    cfg = config.load()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    who = args[0] if args else ""
    target = cfg.tower_target
    if len(args) > 1:
        try:
            target = int(args[1])
        except ValueError:
            print(f"层数要是整数：{args[1]}")
            return 2
    if not 1 <= target <= tower.TOP_FLOOR:
        print(f"层数只能是 1~{tower.TOP_FLOOR}")
        return 2
    shift = cfg.tower_shift
    if len(args) > 2:
        try:
            shift = int(args[2])
        except ValueError:
            print(f"横移格数要是整数：{args[2]}")
            return 2
    shift = max(0, min(80, shift))

    panel = _pick_panel(who)
    if panel is None:
        return 1

    runner = tower.TowerRunner(lambda: list(cfg.target_names))
    runner.start(panel.pid, {
        "who": panel.name or who,
        "target": target,
        "shift": shift,
        "up": "UP",
    })
    code = 0
    while True:
        done = False
        for kind, payload in runner.drain():
            print(f"[{kind}] {payload}")
            if kind == "error":
                code = 1
            if kind == "done":
                done = True
        if done:
            return code
        import time

        time.sleep(0.2)


def _cli_chain() -> int:
    """命令行跑完整一条龙：python main.py --chain Mad2 [只跑的段...]"""
    from app import chain, config

    cfg = config.load()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    who = args[0] if args else ""
    # 第二个参数起可以只挑几段跑，方便单独验证；不写就是完整五段
    stages = args[1:] or None
    if stages:
        bad = [s for s in stages if s not in chain.ALL_STAGES]
        if bad:
            print(f"不认识的段：{bad}，可选 {chain.ALL_STAGES}")
            return 2

    panel = _pick_panel(who)
    if panel is None:
        return 1

    # 抓图通道跟界面同一个开关：config 里 grab_print_only=true 就只用相机 A
    from app import vision

    vision.set_print_only(cfg.grab_print_only)
    if cfg.grab_print_only:
        print("[log] 抓图通道：强制只用相机 A（PrintWindow），黑图也直接交给 OCR")

    runner = chain.ChainRunner(lambda: list(cfg.target_names))
    opts = chain.options_from_config(cfg, panel.name or who, stages)
    runner.start(panel.pid, opts)
    code = 0
    while True:
        done = False
        for kind, payload in runner.drain():
            if kind != "done":
                print(f"[{kind}] {payload}")
            if kind == "error":
                code = 1
            if kind == "done":
                done = True
        if done:
            return code
        import time

        time.sleep(0.2)


def main() -> int:
    enable_dpi_awareness()

    # 只读的命令行模式不需要提权
    if "--check" in sys.argv:
        return _cli_check()
    if "--candidates" in sys.argv:
        return _cli_candidates()
    if "--buttons" in sys.argv:
        return _cli_buttons()

    # 下面这些要操作草球伴侣的窗口（点按钮 / 发按键），必须是管理员
    if ensure_elevated():
        return 0

    if "--map" in sys.argv:
        return _cli_map()
    if "--key" in sys.argv:
        return _cli_key()
    if "--travel" in sys.argv:
        return _cli_travel()
    if "--walk" in sys.argv:
        return _cli_walk()
    if "--sell" in sys.argv:
        return _cli_sell()
    if "--stele" in sys.argv:
        return _cli_stele()
    if "--spider" in sys.argv:
        return _cli_spider()
    if "--tower" in sys.argv:
        return _cli_tower()
    if "--chain" in sys.argv:
        return _cli_chain()

    from app.ui import run

    run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
