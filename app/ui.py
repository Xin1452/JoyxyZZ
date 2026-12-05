"""主窗口：显示「草球伴侣大众版.exe」当前运行数量与详细信息。"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import time
import tkinter as tk
from tkinter import ttk

from . import (
    APP_NAME, __version__, automation, changelog, config, keypress, runlog,
    scanner, theme, vision,
)
from .keyrunner import KeyRunner
from .sell import SellRunner
from .stele import SteleRunner
from .spider import SpiderRunner
from .tower import TowerRunner
from . import chain
from .chain import ChainRunner
from .mapreader import MapReader
from .monitor import Monitor

APP_TITLE = f"{APP_NAME}  v{__version__}"


def _fmt_time(ts: float | None) -> str:
    if not ts:
        return "—"
    try:
        return dt.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return "—"


def _fmt_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()

        self.scale = theme.init_scale(self)
        self.cfg = config.load()
        self._family = theme.ui_family(self)
        self._mono = theme.mono_family(self)

        self._prev_pids: set[int] | None = None
        self._prev_names: dict[int, str] = {}
        self._peak = 0
        self._count = 0
        self._reading = False
        self._keying = False
        self._selling = False
        self._steleing = False
        self._spidering = False
        self._towering = False
        self._chaining = False
        self._chain_stopping = False      # 已点「停止」、还在等后台线程收尾
        # 轮询：到点自动跑一次一条龙。用 monotonic 计时刻，系统时间跳动不影响
        self._poll_next: float | None = None   # 下次到点的时间（None = 还没排上）
        self._poll_round = 0                   # 已经自动跑了几轮
        self._poll_painted = 0.0               # 倒计时标签上次刷新的时刻
        self._maps: dict[int, vision.MapInfo] = {}
        self._sort_desc = self.cfg.sort_desc
        self._started_at = dt.datetime.now()
        self._last_result: scanner.ScanResult | None = None

        self.monitor = Monitor(
            targets_getter=lambda: list(self.cfg.target_names),
            mode_getter=lambda: self.cfg.match_mode,
            interval_getter=lambda: self.cfg.refresh_interval,
            namer=automation.character_names,
        )
        self.reader = MapReader(
            targets_getter=lambda: list(self.cfg.target_names),
        )
        self.keyer = KeyRunner(
            targets_getter=lambda: list(self.cfg.target_names),
        )
        self.seller = SellRunner(
            targets_getter=lambda: list(self.cfg.target_names),
        )

        # 碗子山黄金塔那个石碑：塞信纸 → 进秘道
        self.stele = SteleRunner(
            targets_getter=lambda: list(self.cfg.target_names),
        )

        # 蜘蛛之屋：往右走到横坐标 56 附近 → 空格跳上平台
        self.spider = SpiderRunner(
            targets_getter=lambda: list(self.cfg.target_names),
        )

        # 蜘蛛洞六：一层一层往上，跑到指定层
        self.tower = TowerRunner(
            targets_getter=lambda: list(self.cfg.target_names),
        )

        # 完整一条龙：起步记层数 → 死亡回城 / 卖垃圾 / 石碑 / 蜘蛛之屋 →
        # 回到蜘蛛洞六跑回起步那层 → 点「开始」
        self.chain = ChainRunner(
            targets_getter=lambda: list(self.cfg.target_names),
        )

        self._setup_window()
        theme.apply_ttk_style(self, self.scale)
        self._build_header()
        self._build_hero()
        self._build_toolbar()
        self._build_table()
        self._build_log()

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._sync_controls()
        self.attributes("-topmost", self.cfg.keep_on_top)

        # 日志同时落到软件同目录的 zz.log（关掉窗口也能回头查）
        runlog.session(__version__)
        # 抓图通道：grab_print_only=true 时强制只用相机 A（PrintWindow）
        vision.set_print_only(self.cfg.grab_print_only)
        if self.cfg.grab_print_only:
            self._log(
                "抓图通道：强制只用相机 A（PrintWindow），黑图也直接交给 OCR"
                "（config.grab_print_only=true，用于熄屏 / 锁屏对比测试）",
                "on",
            )
        self._log(
            f"监控已启动 · 目标：{'、'.join(self.cfg.target_names)}"
            f" · 每 {self.cfg.refresh_interval} 秒刷新 · 日志 {runlog.FILENAME}",
            "on",
        )
        if not automation.is_elevated():
            self._log(
                "当前是普通权限：可以看进程，但点不动草球伴侣的「显示」按钮"
                "（它是管理员权限，消息会被系统丢弃）。用「运行.bat」启动可自动提权。",
                "error",
            )
        # 上次关窗口时轮询是开着的：重开后接着按间隔计时（不从 0 重新算）
        if self.cfg.poll_enabled:
            self._arm_poll()
            self._log(
                f"轮询是开启状态：每 {self.cfg.poll_interval_min} 分钟自动跑一次 zz清垃圾，"
                f"第一轮在 {_fmt_duration(self._poll_left())} 后",
                "on",
            )
        self._render_poll_hint(force=True)
        self.monitor.start()
        self.after(100, self._tick)

    # ------------------------------------------------------------------ 工具

    def px(self, value: float) -> int:
        return int(round(value * self.scale))

    def _skill_label(self, key: str, name: str) -> str:
        """日志里把技能写成「仙体(Q)」；键配成空就是这一步不放。"""
        shown = str(key or "").strip().upper()
        return f"{name}({shown})" if shown else f"{name}(已关闭)"

    # ------------------------------------------------------------------ 窗口

    def _setup_window(self) -> None:
        self.title(APP_TITLE)
        self.configure(bg=theme.BG)

        icon = os.path.join(config.project_root(), "assets", "app.ico")
        if os.path.exists(icon):
            try:
                self.iconbitmap(icon)
            except tk.TclError:
                pass

        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

        width = self.px(1420)
        height = self.px(740)
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        width = min(width, int(sw * 0.92))
        height = min(height, int(sh * 0.90))
        # 工具栏排成两行（上面一行全是流程按钮，下面一行是工具类），
        # 这样 1420 宽就够放下，不用跟屏幕抢宽度
        self.minsize(min(self.px(1400), width), min(self.px(640), height))

        x = max(0, (sw - width) // 2)
        y = max(0, (sh - height) // 3)
        self.geometry(f"{width}x{height}+{x}+{y}")

    # ------------------------------------------------------------------ 顶部

    def _build_header(self) -> None:
        bar = tk.Frame(self, bg=theme.BG)
        bar.grid(row=0, column=0, sticky="ew", padx=self.px(20),
                 pady=(self.px(18), self.px(12)))
        bar.columnconfigure(0, weight=1)

        left = tk.Frame(bar, bg=theme.BG)
        left.grid(row=0, column=0, sticky="w")

        tk.Label(
            left, text=APP_NAME, bg=theme.BG, fg=theme.TEXT,
            font=(self._family, 15, "bold"),
        ).pack(anchor="w")
        tk.Label(
            left, text="实时统计指定程序在任务管理器中出现的实例数量",
            bg=theme.BG, fg=theme.MUTED, font=(self._family, 9),
        ).pack(anchor="w", pady=(self.px(4), 0))

        # 标题右边：说明文档 + 关于/捐赠（后两个用浏览器打开 docs 里的 html）
        links = tk.Frame(bar, bg=theme.BG)
        links.grid(row=0, column=1, sticky="e", padx=(0, self.px(16)))
        self._doc_link(links, "流程说明", "流程说明.html")
        self._doc_link(links, "使用说明", "使用说明.html")
        self._changelog_link(links)
        self._text_link(
            links, "关于 · 捐赠", self._show_about, color=theme.AMBER,
        )

        self.status_chip = tk.Label(
            bar, text="●  等待首次扫描", bg=theme.SURFACE_2, fg=theme.MUTED,
            font=(self._family, 9), padx=self.px(14), pady=self.px(7),
        )
        self.status_chip.grid(row=0, column=2, sticky="e")

    def _doc_link(self, parent: tk.Misc, text: str, filename: str) -> None:
        """表头右边的一枚文字链：点一下用浏览器打开 docs 里对应的说明。"""
        self._text_link(parent, text, lambda: self._open_doc(filename))

    def _text_link(
        self, parent: tk.Misc, text: str, command, color: str = theme.BLUE,
        bg: str = theme.BG, side: str = "left",
    ) -> tk.Label:
        """一枚文字链：鼠标移上去变亮，点一下执行 command。"""
        label = tk.Label(
            parent, text=text, bg=bg, fg=color,
            font=(self._family, 9), cursor="hand2",
        )
        label.pack(side=side, padx=(self.px(14), 0))
        label.bind("<Button-1>", lambda _e: command())
        label.bind("<Enter>", lambda _e, w=label: w.configure(fg=theme.TEXT))
        label.bind(
            "<Leave>", lambda _e, w=label, c=color: w.configure(fg=c),
        )
        return label

    # ------------------------------------------------------------ 更新日志下拉

    # 下拉的尺寸（逻辑像素，会乘 DPI 缩放）
    CL_WIDTH = 560
    CL_HEIGHT = 430

    def _changelog_link(self, parent: tk.Misc) -> None:
        """表头的「更新日志」：鼠标移上去看每次更新，点一下把下拉固定住。

        约定（用户 2026-12-05）：悬停展开、点击固定、再点一下或按 Esc 收起；
        内容来自 `app/changelog.py`（每次发版在列表最上面加一条），顺序倒序。
        """
        self._cl_pop: tk.Toplevel | None = None
        self._cl_pinned = False
        self._cl_hide_job: str | None = None
        self._cl_click_id: str | None = None
        self._cl_esc_id: str | None = None
        self._cl_focus_id: str | None = None
        self._cl_hint: tk.Label | None = None
        self._cl_canvas: tk.Canvas | None = None

        self._cl_label = self._text_link(parent, "更新日志", self._cl_toggle)
        self._cl_label.bind("<Enter>", lambda _e: self._cl_enter(), add="+")
        self._cl_label.bind("<Leave>", lambda _e: self._cl_leave(), add="+")
        # 窗口移动 / 缩放时下拉跟着走
        self.bind("<Configure>", self._cl_layout, add="+")

    def _cl_alive(self) -> bool:
        pop = getattr(self, "_cl_pop", None)
        try:
            return bool(pop is not None and pop.winfo_exists())
        except tk.TclError:
            return False

    def _cl_enter(self) -> None:
        self._cl_cancel_hide()
        if not self._cl_alive():
            self._cl_show()

    def _cl_leave(self) -> None:
        if getattr(self, "_cl_pinned", False):
            return
        self._cl_hide_soon()

    def _cl_hide_soon(self) -> None:
        self._cl_cancel_hide()
        self._cl_hide_job = self.after(260, self._cl_close)

    def _cl_cancel_hide(self) -> None:
        job = getattr(self, "_cl_hide_job", None)
        if job:
            try:
                self.after_cancel(job)
            except tk.TclError:
                pass
        self._cl_hide_job = None

    def _cl_toggle(self) -> None:
        """点一下固定住，再点一下收起。"""
        if getattr(self, "_cl_pinned", False):
            self._cl_close()
            return
        self._cl_show()
        if not self._cl_alive():
            return
        self._cl_pinned = True
        self._cl_cancel_hide()
        self._cl_hint_text("已固定：再点「更新日志」或按 Esc 收起")
        try:
            self._cl_pop.configure(
                highlightthickness=1, highlightbackground=theme.AMBER
            )
            self._cl_label.configure(fg=theme.AMBER)
        except tk.TclError:
            pass
        # 固定时，点窗口别处 / 切到别的程序（比如回游戏里）也收起
        self._cl_click_id = self.bind("<Button-1>", self._cl_app_click, add="+")
        self._cl_focus_id = self.bind("<FocusOut>", self._cl_focus_out, add="+")

    def _cl_app_click(self, event) -> None:
        if not (getattr(self, "_cl_pinned", False) and self._cl_alive()):
            return
        try:
            widget = self.winfo_containing(event.x_root, event.y_root)
        except tk.TclError:
            widget = None
        if widget is None:
            return
        if widget is self._cl_label:
            return
        try:
            if widget.winfo_toplevel() is self._cl_pop:
                return
        except tk.TclError:
            pass
        self._cl_close()

    def _cl_focus_out(self, event) -> None:
        """焦点离开本程序（比如点回游戏）就把固定的下拉收起来，别挡在游戏画面上。"""
        if not getattr(self, "_cl_pinned", False) or event.widget is not self:
            return
        try:
            focus = self.focus_get()
        except (tk.TclError, KeyError):
            focus = None
        if focus is not None:
            try:
                if focus.winfo_toplevel() in (self, getattr(self, "_cl_pop", None)):
                    return
            except tk.TclError:
                pass
        self._cl_close()

    def _cl_close(self) -> None:
        self._cl_cancel_hide()
        self._cl_pinned = False
        if getattr(self, "_cl_click_id", None):
            try:
                self.unbind("<Button-1>", self._cl_click_id)
            except tk.TclError:
                pass
            self._cl_click_id = None
        if getattr(self, "_cl_focus_id", None):
            try:
                self.unbind("<FocusOut>", self._cl_focus_id)
            except tk.TclError:
                pass
            self._cl_focus_id = None
        if getattr(self, "_cl_esc_id", None):
            try:
                self.unbind("<Escape>", self._cl_esc_id)
            except tk.TclError:
                pass
            self._cl_esc_id = None
        pop, self._cl_pop = getattr(self, "_cl_pop", None), None
        if pop is not None:
            try:
                pop.destroy()
            except tk.TclError:
                pass
        try:
            self._cl_label.configure(fg=theme.BLUE)
        except (tk.TclError, AttributeError):
            pass

    def _cl_layout(self, _event=None) -> None:
        """贴在这枚按钮右下方；下面放不下就翻到上面，左右不越出屏幕。"""
        if not self._cl_alive():
            return
        if _event is not None and getattr(_event, "widget", None) is not self:
            return
        pop, lbl = self._cl_pop, self._cl_label
        px = self.px
        width = px(self.CL_WIDTH)
        height = min(px(self.CL_HEIGHT), int(self.winfo_screenheight() * 0.62))
        try:
            pop.geometry(f"{width}x{height}")
            pop.update_idletasks()
            x = lbl.winfo_rootx() + lbl.winfo_width() - width
            y = lbl.winfo_rooty() + lbl.winfo_height() + px(8)
        except tk.TclError:
            return
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        if y + height > sh - px(8):
            y = max(px(8), lbl.winfo_rooty() - height - px(8))
        x = max(px(8), min(x, sw - width - px(8)))
        try:
            pop.geometry(f"{width}x{height}+{x}+{y}")
        except tk.TclError:
            pass

    def _cl_show(self) -> None:
        if self._cl_alive():
            self._cl_layout()
            return
        px = self.px
        pop = tk.Toplevel(self)
        pop.withdraw()
        pop.overrideredirect(True)
        pop.configure(bg=theme.SURFACE, highlightthickness=1,
                      highlightbackground=theme.BORDER)
        try:
            pop.attributes("-topmost", True)
        except tk.TclError:
            pass
        self._cl_pop = pop
        self._cl_pinned = False

        head = tk.Frame(pop, bg=theme.SURFACE)
        head.pack(fill="x", padx=px(16), pady=(px(12), px(6)))
        tk.Label(
            head, text="更新日志", bg=theme.SURFACE, fg=theme.TEXT,
            font=(self._family, 11, "bold"),
        ).pack(anchor="w")
        self._cl_hint = tk.Label(
            head, text=self._cl_subtitle(), bg=theme.SURFACE, fg=theme.DIM,
            font=(self._family, 8),
        )
        self._cl_hint.pack(anchor="w", pady=(px(3), 0))

        body = tk.Frame(pop, bg=theme.SURFACE)
        body.pack(fill="both", expand=True, padx=(px(16), px(8)),
                  pady=(0, px(10)))
        canvas = tk.Canvas(body, bg=theme.SURFACE, highlightthickness=0, bd=0)
        bar = ttk.Scrollbar(
            body, orient="vertical", style="Dark.Vertical.TScrollbar",
            command=canvas.yview,
        )
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(canvas, bg=theme.SURFACE)
        window = canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind(
            "<Configure>",
            lambda _e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(window, width=e.width),
        )
        self._cl_canvas = canvas

        wrap = px(self.CL_WIDTH) - px(76)
        for entry in changelog.entries():
            self._cl_block(inner, entry, wrap)

        pop.bind("<Enter>", lambda _e: self._cl_cancel_hide(), add="+")
        pop.bind("<Leave>", lambda _e: self._cl_leave(), add="+")
        pop.bind("<Escape>", lambda _e: self._cl_close(), add="+")
        # 下拉没有焦点（不抢游戏 / 主窗口的焦点），所以 Esc 挂在主窗口上也收一份
        if not self._cl_esc_id:
            self._cl_esc_id = self.bind(
                "<Escape>", lambda _e: self._cl_close(), add="+"
            )
        self._cl_wheel_on(pop)

        self._cl_layout()
        try:
            pop.deiconify()
            pop.lift()
        except tk.TclError:
            pass

    def _cl_subtitle(self) -> str:
        rows = changelog.entries()
        newest = changelog.latest()
        return (
            f"共 {len(rows)} 个版本 · 最新 v{newest} · 鼠标移开自动收起，点一下固定"
        )

    def _cl_hint_text(self, suffix: str) -> None:
        if self._cl_hint is not None:
            try:
                self._cl_hint.configure(
                    text=f"共 {len(changelog.entries())} 个版本 · {suffix}"
                )
            except tk.TclError:
                pass

    def _cl_wheel_on(self, widget: tk.Misc) -> None:
        """滚轮：下拉里每个子控件都要单独绑（不然鼠标停在文字上就不滚）。"""
        try:
            widget.bind("<MouseWheel>", self._cl_wheel, add="+")
        except tk.TclError:
            return
        for child in widget.winfo_children():
            self._cl_wheel_on(child)

    def _cl_wheel(self, event) -> str:
        if self._cl_alive() and self._cl_canvas is not None:
            try:
                self._cl_canvas.yview_scroll(
                    -1 if getattr(event, "delta", 0) > 0 else 1, "units"
                )
            except tk.TclError:
                pass
        return "break"

    def _cl_block(self, parent: tk.Misc, entry: dict, wrap: int) -> None:
        """一条版本：版本号 + 日期 + 若干行「改了什么」。"""
        px = self.px
        version = str(entry.get("version", ""))
        current = version == __version__

        box = tk.Frame(parent, bg=theme.SURFACE)
        box.pack(fill="x", pady=(0, px(12)))

        line = tk.Frame(box, bg=theme.SURFACE)
        line.pack(fill="x")
        tk.Label(
            line, text=f"v{version}", bg=theme.SURFACE,
            fg=theme.GREEN if current else theme.BLUE,
            font=(self._family, 10, "bold"),
        ).pack(side="left")
        if current:
            tk.Label(
                line, text="当前版本", bg=theme.GREEN_BG, fg=theme.GREEN,
                font=(self._family, 8), padx=px(6), pady=px(1),
            ).pack(side="left", padx=(px(8), 0))
        tk.Label(
            line, text=str(entry.get("date", "")), bg=theme.SURFACE,
            fg=theme.DIM, font=(self._family, 8),
        ).pack(side="left", padx=(px(10), 0))

        for item in entry.get("items", []) or []:
            row = tk.Frame(box, bg=theme.SURFACE)
            row.pack(fill="x", pady=(px(4), 0))
            tk.Label(
                row, text="·", bg=theme.SURFACE, fg=theme.DIM,
                font=(self._family, 9),
            ).pack(side="left", anchor="n", padx=(0, px(2)))
            tk.Label(
                row, text=str(item), bg=theme.SURFACE, fg=theme.MUTED,
                font=(self._family, 9), justify="left", anchor="w",
                wraplength=wrap,
            ).pack(side="left", fill="x", expand=True, anchor="w")

        tk.Frame(box, bg=theme.BORDER, height=1).pack(
            fill="x", pady=(px(10), 0)
        )

    def _show_about(self) -> None:
        """作者署名、开源与免责声明、捐赠收款码。已经开着就抬到前面。"""
        if getattr(self, "_about", None) is not None:
            try:
                if self._about.winfo_exists():
                    self._about.deiconify()
                    self._about.lift()
                    self._about.focus_set()
                    return
            except tk.TclError:
                pass
        self._about = AboutDialog(self)

    def _open_doc(self, filename: str) -> None:
        """用系统默认程序打开 docs 下的说明（.html 就是浏览器）。"""
        path = os.path.join(config.project_root(), "docs", filename)
        if not os.path.exists(path):
            self._log(f"找不到说明文件：{path}", "error")
            return
        try:
            os.startfile(path)  # noqa: S606  Windows 专用，交给默认程序
        except OSError as exc:
            self._log(f"打不开 {filename}：{exc}", "error")

    # ------------------------------------------------------------------ 数量

    def _build_hero(self) -> None:
        card = tk.Frame(
            self, bg=theme.SURFACE, highlightthickness=1,
            highlightbackground=theme.BORDER,
        )
        card.grid(row=1, column=0, sticky="ew", padx=self.px(20),
                  pady=(0, self.px(14)))
        card.columnconfigure(1, weight=1)

        count_box = tk.Frame(card, bg=theme.SURFACE)
        count_box.grid(row=0, column=0, sticky="w",
                       padx=(self.px(24), 0), pady=self.px(18))

        self.count_label = tk.Label(
            count_box, text="—", bg=theme.SURFACE, fg=theme.DIM,
            font=(self._family, 42, "bold"),
        )
        self.count_label.pack(side="left")

        stack = tk.Frame(count_box, bg=theme.SURFACE)
        stack.pack(side="left", fill="y", padx=(self.px(16), 0),
                   pady=(self.px(8), 0))

        self.target_label = tk.Label(
            stack, text=self.cfg.target_names[0], bg=theme.SURFACE,
            fg=theme.DIM, font=(self._mono, 9), anchor="w",
        )
        self.target_label.pack(side="bottom", anchor="w", pady=(0, self.px(8)))
        tk.Label(
            stack, text="个进程正在运行", bg=theme.SURFACE, fg=theme.MUTED,
            font=(self._family, 11), anchor="w",
        ).pack(side="bottom", anchor="w")

        stats = tk.Frame(card, bg=theme.SURFACE)
        stats.grid(row=0, column=1, sticky="e", padx=(0, self.px(24)),
                   pady=self.px(18))
        self.stat_peak = self._stat_block(stats, "峰值", "0")
        self.stat_elapsed = self._stat_block(stats, "扫描耗时", "—")
        self.stat_total = self._stat_block(stats, "系统进程", "—")
        self.stat_uptime = self._stat_block(stats, "监控时长", "00:00")

    def _stat_block(self, parent: tk.Misc, caption: str, value: str) -> tk.Label:
        box = tk.Frame(parent, bg=theme.SURFACE)
        box.pack(side="left", padx=(self.px(26), 0))
        val = tk.Label(
            box, text=value, bg=theme.SURFACE, fg=theme.TEXT,
            font=(self._mono, 12, "bold"),
        )
        val.pack(anchor="e")
        tk.Label(
            box, text=caption, bg=theme.SURFACE, fg=theme.MUTED,
            font=(self._family, 8),
        ).pack(anchor="e", pady=(self.px(3), 0))
        return val

    # ------------------------------------------------------------------ 工具栏

    def _build_toolbar(self) -> None:
        bar = tk.Frame(self, bg=theme.BG)
        bar.grid(row=2, column=0, sticky="ew", padx=self.px(20),
                 pady=(0, self.px(12)))
        bar.columnconfigure(4, weight=1)

        # 各段的单独按钮（读取地图 / 卖垃圾 / 石碑 /
        # 进屋跳跃 / 第 N 层 · 挪 N 格 / 跑楼层 / 发送按键 / 按键 / 刷新 /
        # 自动刷新 / 间隔 / 置顶 / 匹配 / 候选进程）都是开发时用来一段一段试的
        # 调试入口。用户要求（2026-12-04）从界面上撤掉，只留「zz清垃圾」+ 暂停 /
        # 停止 + 顺带按的几个键 + 轮询。
        # 控件本身仍然创建、只是不 grid（不上屏）：各处 `_set_xxx` / `_sync_controls`
        # 还在 configure 它们，留着对象就不用到处加判断；要恢复某个按钮，把对应的
        # grid 加回来即可。
        self.btn_map = self._button(
            bar, "读取地图", self._read_map, accent=True
        )

        # 到碗子山黄金塔后找道具货郎清背包
        self.btn_sell = self._button(bar, "卖垃圾", self._sell)

        # 碗子山黄金塔的石碑：塞信纸进裂缝，然后进秘道
        self.btn_stele = self._button(bar, "石碑", self._stele_task)

        # 蜘蛛之屋里：往右走一小段，空格跳上平台
        self.btn_spider = self._button(bar, "进屋跳跃", self._spider_task)

        # 蜘蛛洞六：在一层一层往上爬到指定层
        floor_box = tk.Frame(bar, bg=theme.BG)
        tk.Label(
            floor_box, text="第", bg=theme.BG, fg=theme.MUTED,
            font=(self._family, 9),
        ).pack(side="left", padx=(0, self.px(4)))
        self.floor_var = tk.StringVar(value=str(self.cfg.tower_target))
        self.floor_spin = tk.Spinbox(
            floor_box, from_=1, to=5, width=3, justify="center",
            textvariable=self.floor_var, command=self._on_floor_change,
            bg=theme.SURFACE_2, fg=theme.TEXT, buttonbackground=theme.SURFACE_2,
            bd=0, highlightthickness=1, highlightbackground=theme.BORDER,
            highlightcolor=theme.GREEN, font=(self._mono, 9),
            disabledbackground=theme.SURFACE_2, disabledforeground=theme.DIM,
            readonlybackground=theme.SURFACE_2, wrap=True,
        )
        self.floor_spin.pack(side="left", ipady=self.px(4))
        # 手动敲数字也要生效，不用等点按钮
        self.floor_spin.bind("<Return>", self._on_floor_change)
        self.floor_spin.bind("<FocusOut>", self._on_floor_change)
        tk.Label(
            floor_box, text="层", bg=theme.BG, fg=theme.MUTED,
            font=(self._family, 9),
        ).pack(side="left", padx=(self.px(4), self.px(10)))

        # 到层之后往旁边挪多少格（2/4 层往右、3/5 层往左），可以自己改
        tk.Label(
            floor_box, text="挪", bg=theme.BG, fg=theme.MUTED,
            font=(self._family, 9),
        ).pack(side="left", padx=(0, self.px(4)))
        self.shift_var = tk.StringVar(value=str(self.cfg.tower_shift))
        self.shift_spin = tk.Spinbox(
            floor_box, from_=0, to=80, width=3, justify="center",
            textvariable=self.shift_var, command=self._on_shift_change,
            bg=theme.SURFACE_2, fg=theme.TEXT, buttonbackground=theme.SURFACE_2,
            bd=0, highlightthickness=1, highlightbackground=theme.BORDER,
            highlightcolor=theme.GREEN, font=(self._mono, 9),
            disabledbackground=theme.SURFACE_2, disabledforeground=theme.DIM,
            readonlybackground=theme.SURFACE_2, wrap=True,
        )
        self.shift_spin.pack(side="left", ipady=self.px(4))
        self.shift_spin.bind("<Return>", self._on_shift_change)
        self.shift_spin.bind("<FocusOut>", self._on_shift_change)
        tk.Label(
            floor_box, text="格", bg=theme.BG, fg=theme.MUTED,
            font=(self._family, 9),
        ).pack(side="left", padx=(self.px(4), 0))

        self.btn_tower = self._button(bar, "跑楼层", self._tower_task)

        # zz清垃圾（原「一条龙」）：起步先读当前层数，最后跑回那一层并开挂机
        self.btn_full_chain = self._button(
            bar, "zz清垃圾", self._full_chain_task, accent=True
        )
        self.btn_full_chain.grid(row=0, column=0, padx=(0, self.px(8)))

        # zz清垃圾运行中才可用：暂停 / 继续（同一个键）、停止
        self.btn_chain_pause = self._button(
            bar, "暂停", self._toggle_chain_pause
        )
        self.btn_chain_pause.grid(row=0, column=1, padx=(0, self.px(8)))
        self.btn_chain_stop = self._button(bar, "停止", self._stop_chain)
        self.btn_chain_stop.configure(
            bg=theme.RED_BG, fg=theme.RED,
            activebackground=theme.RED_BG, activeforeground=theme.RED,
        )
        self.btn_chain_stop.grid(row=0, column=2, padx=(0, self.px(8)))

        # 卖垃圾那一路上顺带按的键，界面上直接改（回车 / 点别处生效，写空 = 不按）
        skill_box = tk.Frame(bar, bg=theme.BG)
        skill_box.grid(row=0, column=3, padx=(0, self.px(8)))
        self.skill_vars: dict[str, tk.StringVar] = {}
        self._skill_entry(skill_box, "仙体", "sell_skill_junk")
        self._skill_entry(skill_box, "莲花咒", "sell_skill_equip")
        self._skill_entry(skill_box, "蜘蛛药", "sell_skill_after")
        self._skill_entry(skill_box, "坐骑", "sell_mount_key")
        # 死亡回城用的自杀键（用户约定 2026-12-05）：zz清垃圾 / 轮询不再按土地符回城，
        # 点「停止」之后按这个键把角色弄死，等死亡弹窗出来再走阎王殿复活。
        self._skill_entry(skill_box, "自杀", "death_key")

        self.btn_key = self._button(bar, f"发送按键 {self.cfg.send_key}", self._send_key)

        # 键名可以直接在这里改，回车或点别处生效
        key_box = tk.Frame(bar, bg=theme.BG)
        tk.Label(
            key_box, text="按键", bg=theme.BG, fg=theme.MUTED,
            font=(self._family, 9),
        ).pack(side="left", padx=(0, self.px(6)))

        self.key_var = tk.StringVar(value=self.cfg.send_key)
        self.key_entry = tk.Entry(
            key_box, textvariable=self.key_var, width=5, justify="center",
            bg=theme.SURFACE_2, fg=theme.TEXT, insertbackground=theme.TEXT,
            bd=0, highlightthickness=1, highlightbackground=theme.BORDER,
            highlightcolor=theme.GREEN, font=(self._mono, 9),
            disabledbackground=theme.SURFACE_2, disabledforeground=theme.DIM,
        )
        self.key_entry.pack(side="left", ipady=self.px(5))
        self.key_entry.bind("<Return>", self._apply_key)
        self.key_entry.bind("<FocusOut>", self._apply_key)

        self.btn_refresh = self._button(bar, "刷新", self._manual_refresh)

        self.btn_auto = self._button(bar, "自动刷新：开", self._toggle_auto)

        self.btn_interval = self._button(bar, "间隔 1 秒", self._cycle_interval)

        self.btn_top = self._button(bar, "置顶：关", self._toggle_topmost)

        self.btn_mode = self._button(bar, "匹配：完全一致", self._toggle_mode)

        self.btn_search = self._button(bar, "候选进程", self._open_candidates)

        # 轮询：每隔 N 分钟自动跑一次 zz清垃圾（默认 60 分钟）。到点按**当时**列表里
        # 选中的角色跑，所以中途换角色 / 新开号不用重新开轮询。
        self.btn_poll = self._button(bar, self._poll_label(), self._toggle_poll)
        self.btn_poll.grid(row=1, column=0, padx=(0, self.px(8)),
                           pady=(self.px(8), 0))

        poll_box = tk.Frame(bar, bg=theme.BG)
        poll_box.grid(row=1, column=1, padx=(0, self.px(10)),
                      pady=(self.px(8), 0))
        tk.Label(
            poll_box, text="每", bg=theme.BG, fg=theme.MUTED,
            font=(self._family, 9),
        ).pack(side="left", padx=(0, self.px(4)))

        self.poll_var = tk.StringVar(value=str(self.cfg.poll_interval_min))
        self.poll_spin = tk.Spinbox(
            poll_box, from_=config.POLL_MIN, to=config.POLL_MAX,
            increment=5, width=5, justify="center",
            textvariable=self.poll_var, command=self._on_poll_interval,
            bg=theme.SURFACE_2, fg=theme.TEXT, buttonbackground=theme.SURFACE_2,
            bd=0, highlightthickness=1, highlightbackground=theme.BORDER,
            highlightcolor=theme.GREEN, font=(self._mono, 9),
            disabledbackground=theme.SURFACE_2, disabledforeground=theme.DIM,
            readonlybackground=theme.SURFACE_2, wrap=True,
        )
        self.poll_spin.pack(side="left", ipady=self.px(4))
        # 手动敲数字也要生效，不用等点按钮
        self.poll_spin.bind("<Return>", self._on_poll_interval)
        self.poll_spin.bind("<FocusOut>", self._on_poll_interval)
        tk.Label(
            poll_box, text="分钟", bg=theme.BG, fg=theme.MUTED,
            font=(self._family, 9),
        ).pack(side="left", padx=(self.px(4), 0))

        self.poll_hint = tk.Label(
            bar, text="轮询未开启", bg=theme.BG, fg=theme.DIM,
            font=(self._family, 9),
        )
        self.poll_hint.grid(row=1, column=2, sticky="w", pady=(self.px(8), 0))

        # 第二行右边这几个「参数框」统一塞进 opt_box 里横着排。
        # 直接各自 grid 到 bar 的话，列宽会被第一行的技能框撑开，两个框之间
        # 会空出一大段（第一行「坐骑」那一格有 300 多像素宽），看着像掉了控件。
        opt_box = tk.Frame(bar, bg=theme.BG)
        opt_box.grid(row=1, column=3, sticky="w", padx=(self.px(14), 0),
                     pady=(self.px(8), 0))

        # 延迟开跑已按用户要求（2026-12-05）整个撤掉：界面上不再有勾选框，
        # 点「zz清垃圾」立刻开始动作。老配置里的 chain_delay_* 两个键留着也无害，
        # config 读的时候会忽略。原实现见 git 历史（v1.24.0 ~ v1.27.0）。

        # 卖垃圾看聊天框的间隔：卖蜘蛛垃圾、卖装备这**两趟共用**这一个数。
        # 用户约定（2026-12-05）：不要写死在代码里，界面上直接改，默认 10 秒。
        # 太小没意义 —— 单次聊天框 OCR 实测约 3.3 秒，设得比它还小只会连轴转。
        sell_box = tk.Frame(opt_box, bg=theme.BG)
        sell_box.pack(side="left", padx=(self.px(18), 0))
        tk.Label(
            sell_box, text="卖垃圾每", bg=theme.BG, fg=theme.MUTED,
            font=(self._family, 9),
        ).pack(side="left", padx=(0, self.px(4)))
        self.sell_check_var = tk.StringVar(
            value=self._fmt_sec(self.cfg.sell_check_every)
        )
        self.sell_check_spin = tk.Spinbox(
            sell_box, from_=config.SELL_CHECK_MIN, to=config.SELL_CHECK_MAX,
            increment=1, width=4, justify="center",
            textvariable=self.sell_check_var, command=self._on_sell_check_every,
            bg=theme.SURFACE_2, fg=theme.TEXT, buttonbackground=theme.SURFACE_2,
            bd=0, highlightthickness=1, highlightbackground=theme.BORDER,
            highlightcolor=theme.GREEN, font=(self._mono, 9),
            disabledbackground=theme.SURFACE_2, disabledforeground=theme.DIM,
            readonlybackground=theme.SURFACE_2, wrap=True,
        )
        self.sell_check_spin.pack(side="left", ipady=self.px(4))
        # 手动敲数字也要生效，不用等点按钮
        self.sell_check_spin.bind("<Return>", self._on_sell_check_every)
        self.sell_check_spin.bind("<FocusOut>", self._on_sell_check_every)
        tk.Label(
            sell_box, text="秒看聊天框", bg=theme.BG, fg=theme.MUTED,
            font=(self._family, 9),
        ).pack(side="left", padx=(self.px(4), 0))

        # 死亡回城：按完自杀键之后，每隔几秒看一次死亡弹窗（用户约定 2026-12-05）
        death_box = tk.Frame(opt_box, bg=theme.BG)
        death_box.pack(side="left", padx=(self.px(18), 0))
        tk.Label(
            death_box, text="等死每", bg=theme.BG, fg=theme.MUTED,
            font=(self._family, 9),
        ).pack(side="left", padx=(0, self.px(4)))
        self.death_check_var = tk.StringVar(
            value=self._fmt_sec(self.cfg.death_check_every)
        )
        self.death_check_spin = tk.Spinbox(
            death_box, from_=config.DEATH_CHECK_MIN, to=config.DEATH_CHECK_MAX,
            increment=1, width=4, justify="center",
            textvariable=self.death_check_var,
            command=self._on_death_check_every,
            bg=theme.SURFACE_2, fg=theme.TEXT, buttonbackground=theme.SURFACE_2,
            bd=0, highlightthickness=1, highlightbackground=theme.BORDER,
            highlightcolor=theme.GREEN, font=(self._mono, 9),
            disabledbackground=theme.SURFACE_2, disabledforeground=theme.DIM,
            readonlybackground=theme.SURFACE_2, wrap=True,
        )
        self.death_check_spin.pack(side="left", ipady=self.px(4))
        self.death_check_spin.bind("<Return>", self._on_death_check_every)
        self.death_check_spin.bind("<FocusOut>", self._on_death_check_every)
        tk.Label(
            death_box, text="秒查一次死亡", bg=theme.BG, fg=theme.MUTED,
            font=(self._family, 9),
        ).pack(side="left", padx=(self.px(4), 0))

    @staticmethod
    def _fmt_sec(value: float) -> str:
        """秒数显示：整数就不带小数点（10 而不是 10.0），有小数才保留一位。"""
        try:
            number = float(value)
        except (TypeError, ValueError):
            return "10"
        return str(int(number)) if abs(number - int(number)) < 1e-6 else f"{number:g}"

    def _on_sell_check_every(self, _event=None) -> None:
        """卖垃圾看聊天框的间隔改了：夹到 2~60 秒写回配置。

        用户约定（2026-12-05）：卖蜘蛛垃圾和卖装备两趟**共用同一个 x**，
        每次看聊天框都等这么久；认到完成提示就提前进下一步，不会傻等。
        """
        try:
            value = float(self.sell_check_var.get())
        except (TypeError, ValueError):
            value = self.cfg.sell_check_every
        value = max(config.SELL_CHECK_MIN, min(config.SELL_CHECK_MAX, value))
        self.sell_check_var.set(self._fmt_sec(value))
        if abs(value - self.cfg.sell_check_every) < 1e-6:
            return
        self.cfg.sell_check_every = value
        config.save(self.cfg)
        self._log(
            f"卖垃圾看聊天框的间隔改为每 {self._fmt_sec(value)} 秒一次"
            "（卖蜘蛛垃圾和卖装备共用这一档）",
            "off",
        )

    def _on_death_check_every(self, _event=None) -> None:
        """死亡回城的「等死轮询」间隔改了：夹到 2~60 秒写回配置。"""
        try:
            value = float(self.death_check_var.get())
        except (TypeError, ValueError):
            value = self.cfg.death_check_every
        value = max(config.DEATH_CHECK_MIN, min(config.DEATH_CHECK_MAX, value))
        self.death_check_var.set(self._fmt_sec(value))
        if abs(value - self.cfg.death_check_every) < 1e-6:
            return
        self.cfg.death_check_every = value
        config.save(self.cfg)
        self._log(
            f"死亡回城改成每 {self._fmt_sec(value)} 秒看一次死亡弹窗", "off",
        )

    def _skill_entry(self, parent: tk.Misc, caption: str, field_name: str) -> None:
        """卖垃圾这一路上顺带按的键各配一个输入框（仙体 / 莲花咒 / 蜘蛛药 / 坐骑）。

        用户约定（2026-12-04）：Q / F / W 要能在界面上改，不用去翻 config.json。
        规则和「发送按键」那个输入框一致：回车或点别处生效，写空字符串 = 不按，
        认不出来的键还原成原来的值并报一句。
        """
        tk.Label(
            parent, text=caption, bg=theme.BG, fg=theme.MUTED,
            font=(self._family, 9),
        ).pack(side="left", padx=(0, self.px(4)))

        var = tk.StringVar(value=str(getattr(self.cfg, field_name) or ""))
        entry = tk.Entry(
            parent, textvariable=var, width=4, justify="center",
            bg=theme.SURFACE_2, fg=theme.TEXT, insertbackground=theme.TEXT,
            bd=0, highlightthickness=1, highlightbackground=theme.BORDER,
            highlightcolor=theme.GREEN, font=(self._mono, 9),
            disabledbackground=theme.SURFACE_2, disabledforeground=theme.DIM,
        )
        entry.pack(side="left", ipady=self.px(5), padx=(0, self.px(12)))
        entry.bind("<Return>", lambda _e, f=field_name, v=var: self._apply_skill(f, v))
        entry.bind("<FocusOut>", lambda _e, f=field_name, v=var: self._apply_skill(f, v))
        self.skill_vars[field_name] = var

    def _apply_skill(self, field_name: str, var: tk.StringVar) -> None:
        """把技能输入框里的键名规整后写进配置（空 = 不按）。"""
        raw = var.get().strip()
        value = raw.upper()
        if value and keypress.parse_key(value) is None:
            self._log(
                f"认不出按键「{raw}」：可用字母 / 数字 / F1~F12，"
                "或 SPACE、ENTER、ESC 等；写空表示不按",
                "error",
            )
            var.set(str(getattr(self.cfg, field_name) or ""))
            return

        var.set(value)
        if value == getattr(self.cfg, field_name):
            return
        setattr(self.cfg, field_name, value)
        config.save(self.cfg)
        label = {
            "sell_skill_junk": "仙体",
            "sell_skill_equip": "莲花咒",
            "sell_skill_after": "蜘蛛药",
            "sell_mount_key": "坐骑",
            "death_key": "自杀",
        }.get(field_name, field_name)
        self._log(f"{label}的按键已改为 {value or '（不按）'}", "on")

    def _button(self, parent: tk.Misc, text: str, command,
                accent: bool = False) -> tk.Button:
        bg = theme.GREEN if accent else theme.SURFACE_2
        fg = "#08110d" if accent else theme.TEXT
        hover = "#63e9b3" if accent else theme.SURFACE_3
        return tk.Button(
            parent, text=text, command=command,
            bg=bg, fg=fg, activebackground=hover, activeforeground=fg,
            bd=0, relief="flat", highlightthickness=0, overrelief="flat",
            font=(self._family, 9), padx=self.px(14), pady=self.px(8),
            cursor="hand2",
        )

    # ------------------------------------------------------------------ 表格

    def _build_table(self) -> None:
        card = tk.Frame(
            self, bg=theme.SURFACE, highlightthickness=1,
            highlightbackground=theme.BORDER,
        )
        card.grid(row=3, column=0, sticky="nsew", padx=self.px(20),
                  pady=(0, self.px(14)))
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)

        head = tk.Frame(card, bg=theme.SURFACE)
        head.grid(row=0, column=0, sticky="ew", padx=self.px(16),
                  pady=(self.px(14), self.px(8)))
        head.columnconfigure(0, weight=1)

        self.table_title = tk.Label(
            head, text="运行中的进程", bg=theme.SURFACE, fg=theme.MUTED,
            font=(self._family, 9, "bold"),
        )
        self.table_title.grid(row=0, column=0, sticky="w")

        self.selected_hint = tk.Label(
            head,
            text="当前选中：—\n单击选中 · Ctrl/Shift 多选（zz清垃圾按列表顺序逐个跑）· 双击打开文件夹",
            bg=theme.SURFACE, fg=theme.DIM, font=(self._family, 8),
            justify="right",
        )
        self.selected_hint.grid(row=0, column=1, sticky="e")

        body = tk.Frame(card, bg=theme.SURFACE)
        body.grid(row=1, column=0, sticky="nsew",
                  padx=(self.px(14), self.px(8)), pady=(0, self.px(14)))
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)

        columns = (
            "character", "map", "coord", "pid", "mem", "threads", "started", "path",
        )
        self.tree = ttk.Treeview(
            body, columns=columns, show="headings",
            # extended：Ctrl / Shift 多选，一条龙可以一次挑几个角色按顺序跑
            style="Dark.Treeview", selectmode="extended",
        )
        headings = (
            ("character", "角色名", 84, "w"),
            ("map", "地图", 104, "w"),
            ("coord", "坐标", 88, "center"),
            ("pid", "PID", 62, "center"),
            ("mem", "内存", 78, "e"),
            ("threads", "线程", 52, "center"),
            ("started", "启动时间", 126, "w"),
            ("path", "可执行文件路径", 250, "w"),
        )
        for key, label, width, anchor in headings:
            if key == "character":
                # 只有「角色名」可点，点一下翻转正序 / 倒序
                self.tree.heading(
                    key, text=label, anchor=anchor, command=self._toggle_sort
                )
            else:
                self.tree.heading(key, text=label, anchor=anchor)
            self.tree.column(
                key, width=self.px(width), minwidth=self.px(width // 2),
                anchor=anchor, stretch=(key == "path"),
            )
        self._sync_sort_heading()

        self.tree.tag_configure("odd", background=theme.ROW_STRIP)
        self.tree.configure(height=7)  # 别让表格撑高到把下面的日志挤出窗口
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<Double-1>", self._open_folder)
        self.tree.bind(
            "<<TreeviewSelect>>", lambda _e: self._sync_selected_label()
        )

        scroll = ttk.Scrollbar(
            body, orient="vertical", command=self.tree.yview,
            style="Dark.Vertical.TScrollbar",
        )
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)

        self.empty_hint = tk.Label(
            self.tree, text="当前没有检测到目标进程", bg=theme.SURFACE,
            fg=theme.DIM, font=(self._family, 10),
        )

    # ------------------------------------------------------------------ 日志

    def _build_log(self) -> None:
        card = tk.Frame(
            self, bg=theme.SURFACE, highlightthickness=1,
            highlightbackground=theme.BORDER,
        )
        card.grid(row=4, column=0, sticky="ew", padx=self.px(20),
                  pady=(0, self.px(18)))
        card.columnconfigure(0, weight=1)

        tk.Label(
            card, text="变化记录", bg=theme.SURFACE, fg=theme.MUTED,
            font=(self._family, 9, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=self.px(16),
               pady=(self.px(12), self.px(4)))

        self.log_text = tk.Text(
            card, height=4, bg=theme.SURFACE, fg=theme.MUTED,
            bd=0, relief="flat", highlightthickness=0,
            font=(self._family, 9), padx=self.px(16), pady=0,
            spacing1=self.px(2), spacing3=self.px(2),
            wrap="word", state="disabled", cursor="arrow",
        )
        self.log_text.grid(row=1, column=0, sticky="ew",
                           pady=(0, self.px(4)))
        for tag, color in (
            ("info", theme.MUTED), ("on", theme.GREEN),
            ("off", theme.AMBER), ("error", theme.RED),
        ):
            self.log_text.tag_configure(tag, foreground=color)

        # 一个角色整趟跑完时那一行要够醒目（用户约定 2026-12-05）：
        # 日志框只有 4 行高，普通字号 / 颜色混在里面根本找不出来，
        # 所以单独用加粗大一号 + 上下留白画出来。
        for tag, color in (("milestone", theme.GREEN),
                           ("milestone_bad", theme.RED)):
            self.log_text.tag_configure(
                tag, foreground=color, font=(self._family, 10, "bold"),
                spacing1=self.px(5), spacing3=self.px(5),
            )

        # 卡片脚：一行常驻的署名 + 免责提示，右边挂着捐赠入口
        footer = tk.Frame(card, bg=theme.SURFACE)
        footer.grid(row=2, column=0, sticky="ew", padx=self.px(16),
                    pady=(0, self.px(10)))
        tk.Label(
            footer,
            text="作者 Mad · 免费开源 · 本程序按「现状」提供，"
                 "造成任何损失概不负责",
            bg=theme.SURFACE, fg=theme.DIM, font=(self._family, 8), anchor="w",
        ).pack(side="left")
        self._text_link(
            footer, "关于 · 捐赠", self._show_about,
            color=theme.AMBER, bg=theme.SURFACE, side="right",
        )

    # ------------------------------------------------------------------ 刷新

    def _tick(self) -> None:
        # 任何单个事件处理出错都不能让刷新循环停摆
        try:
            for kind, payload in self.monitor.drain():
                if kind == "result":
                    self._on_result(payload)  # type: ignore[arg-type]
                elif kind == "error":
                    self._log(f"扫描失败：{payload}", "error")

            for kind, payload in self.reader.drain():
                self._on_reader_event(kind, payload)

            for kind, payload in self.keyer.drain():
                self._on_keyer_event(kind, payload)

            for kind, payload in self.seller.drain():
                self._on_sell_event(kind, payload)

            for kind, payload in self.stele.drain():
                self._on_stele_event(kind, payload)

            for kind, payload in self.spider.drain():
                self._on_spider_event(kind, payload)

            for kind, payload in self.tower.drain():
                self._on_tower_event(kind, payload)

            for kind, payload in self.chain.drain():
                self._on_chain_event(kind, payload)

            # 轮询计时刻：到点就自动开一条龙（不打断正在跑的任何任务）
            self._poll_tick()
        except Exception as exc:  # noqa: BLE001
            self._log(f"界面刷新异常：{exc}", "error")
        finally:
            self.after(120, self._tick)

    def _on_reader_event(self, kind: str, payload: object) -> None:
        if kind == "action":
            self._log(str(payload), "on")
        elif kind == "log":
            self._log(str(payload), "info")
        elif kind == "error":
            self._log(str(payload), "error")
        elif kind == "result":
            pid, who, info = payload  # type: ignore[misc]
            self._maps[pid] = info
            self._log(f"{who}：{info}", "on")
            if self._last_result is not None:
                self._render_rows(self._last_result)
        elif kind == "done":
            self._set_reading(False)

    def _on_keyer_event(self, kind: str, payload: object) -> None:
        if kind == "action":
            self._log(str(payload), "on")
        elif kind == "log":
            self._log(str(payload), "info")
        elif kind == "error":
            self._log(str(payload), "error")
        elif kind == "sent":
            _pid, who, key, how = payload  # type: ignore[misc]
            if "窗口消息" in str(how):
                self._log(
                    f"{who}：按键 {key} 已发出，但{how}",
                    "error",
                )
            else:
                self._log(f"{who}：已发送按键 {key}（{how}）", "on")
        elif kind == "done":
            self._set_keying(False)

    def _on_sell_event(self, kind: str, payload: object) -> None:
        if kind == "action":
            self._log(str(payload), "on")
        elif kind == "log":
            self._log(str(payload), "info")
        elif kind == "error":
            self._log(str(payload), "error")
        elif kind == "arrived":
            who, info = payload  # type: ignore[misc]
            self._log(f"{who}：卖完之后所在 {info}", "on")
            if self._last_result is not None:
                for proc in self._last_result.targets:
                    if proc.character == who:
                        self._maps[proc.pid] = info
                self._render_rows(self._last_result)
        elif kind == "done":
            self._set_selling(False)

    def _on_stele_event(self, kind: str, payload: object) -> None:
        if kind == "action":
            self._log(str(payload), "on")
        elif kind == "log":
            self._log(str(payload), "info")
        elif kind == "error":
            self._log(str(payload), "error")
        elif kind == "arrived":
            who, info = payload  # type: ignore[misc]
            self._log(f"{who}：打开石碑之后所在 {info}", "on")
            if self._last_result is not None:
                for proc in self._last_result.targets:
                    if proc.character == who:
                        self._maps[proc.pid] = info
                self._render_rows(self._last_result)
        elif kind == "done":
            self._set_steleing(False)

    def _on_spider_event(self, kind: str, payload: object) -> None:
        if kind == "action":
            self._log(str(payload), "on")
        elif kind == "log":
            self._log(str(payload), "info")
        elif kind == "error":
            self._log(str(payload), "error")
        elif kind == "arrived":
            who, info = payload  # type: ignore[misc]
            self._log(f"{who}：跳到平台之后所在 {info}", "on")
            if self._last_result is not None:
                for proc in self._last_result.targets:
                    if proc.character == who:
                        self._maps[proc.pid] = info
                self._render_rows(self._last_result)
        elif kind == "done":
            self._set_spidering(False)

    def _on_tower_event(self, kind: str, payload: object) -> None:
        if kind == "action":
            self._log(str(payload), "on")
        elif kind == "log":
            self._log(str(payload), "info")
        elif kind == "error":
            self._log(str(payload), "error")
        elif kind == "arrived":
            who, info = payload  # type: ignore[misc]
            self._log(f"{who}：跑完之后所在 {info}", "on")
            if self._last_result is not None:
                for proc in self._last_result.targets:
                    if proc.character == who:
                        self._maps[proc.pid] = info
                self._render_rows(self._last_result)
        elif kind == "done":
            self._set_towering(False)

    def _on_chain_event(self, kind: str, payload: object) -> None:
        if kind in ("action", "log"):
            self._log(str(payload), "on" if kind == "action" else "info")
        elif kind == "error":
            self._log(str(payload), "error")
        elif kind in ("milestone", "milestone_bad"):
            # 角色跑完 / 没跑完的那一行：两边加长横线，加粗放大，扫一眼就能看到
            self._log(f"━━━━━ {payload} ━━━━━", kind)
        elif kind == "arrived":
            who, info = payload  # type: ignore[misc]
            self._log(f"{who}：所在位置 {info}", "on")
            if self._last_result is not None:
                for proc in self._last_result.targets:
                    if proc.character == who:
                        self._maps[proc.pid] = info
                self._render_rows(self._last_result)
        elif kind == "done":
            self._set_chaining(False)
            self._after_chain_done()

    def _on_result(self, result: scanner.ScanResult) -> None:
        self._last_result = result
        count = result.count
        self._peak = max(self._peak, count)

        self.count_label.configure(
            text=str(count), fg=theme.GREEN if count else theme.DIM
        )
        self._count = count
        self._render_chip()

        self.target_label.configure(text="、".join(self.cfg.target_names))
        self.table_title.configure(text=f"运行中的进程（{count}）")

        self.stat_peak.configure(text=str(self._peak))
        self.stat_elapsed.configure(text=f"{result.elapsed_ms:.0f} ms")
        self.stat_total.configure(text=str(result.total_processes))
        uptime = (dt.datetime.now() - self._started_at).total_seconds()
        self.stat_uptime.configure(text=_fmt_duration(uptime))

        self._render_rows(result)
        self._diff_log(result)

    def _render_rows(self, result: scanner.ScanResult) -> None:
        keep = list(self.tree.selection())
        self.tree.delete(*self.tree.get_children())

        # 按角色名排序，方向由表头点击切换；读不到名字的永远垫底
        rows = automation.sort_by_character(result.targets, self._sort_desc)

        for index, proc in enumerate(rows):
            info = self._maps.get(proc.pid)
            self.tree.insert(
                "", "end", iid=str(proc.pid),
                values=(
                    proc.character or "—",
                    (info.map_name or "—") if info else "—",
                    f"({info.x}, {info.y})" if info else "—",
                    proc.pid, f"{proc.memory_mb:.1f} MB",
                    proc.threads, _fmt_time(proc.created_ts),
                    proc.path or "（无权限读取）",
                ),
                tags=("odd",) if index % 2 else (),
            )

        # 列表每秒重建一次，iid 就是 PID 字符串：把选中状态按 PID 还回去，
        # 别让用户刚选中的角色在下次刷新时悄悄变回第一行。
        children = self.tree.get_children()
        present = [k for k in keep if self.tree.exists(k)]
        if present:
            # 多选也要按 PID 还原，别让每秒重建的表格把选中的几个悄悄吞掉
            self.tree.selection_set(*present)
            self.tree.focus(present[0])
        elif children and not self.tree.selection():
            self.tree.selection_set(children[0])
            self.tree.focus(children[0])
        self._sync_selected_label()

        if result.count:
            self.empty_hint.place_forget()
        else:
            self.empty_hint.place(relx=0.5, rely=0.5, anchor="center")

    # ------------------------------------------------------------ 选中角色

    def _sync_selected_label(self) -> None:
        """表头右上角显示选中了谁；多选时显示数量与名单（太长就截断）。"""
        if not hasattr(self, "selected_hint"):
            return   # 表格还没搭好，刷新循环偶尔会早到一步
        rows = self.tree.get_children()
        picked = [s for s in self.tree.selection() if s in rows]
        hint = (
            "单击选中 · Ctrl/Shift 多选（zz清垃圾按列表顺序逐个跑）· 双击打开文件夹"
        )
        if len(picked) > 1:
            names = []
            for row in picked:
                values = self.tree.item(row, "values")
                names.append(str(values[0]) if values else "—")
            joined = "、".join(names)
            if len(joined) > 26:
                joined = joined[:26] + "…"
            first = f"当前选中：{len(picked)} 个（{joined}）"
        elif picked or rows:
            values = self.tree.item(picked[0] if picked else rows[0], "values")
            who = str(values[0]) if values else "—"
            first = f"当前选中：{who}" if picked else f"未选中（默认第一行：{who}）"
        else:
            first = "当前选中：—"
        self.selected_hint.configure(
            text=first + "\n" + hint,
            fg=theme.AMBER if picked else theme.DIM,
        )

    def _selected_rows(self) -> list[tuple[int, str]]:
        """按**列表从上到下**返回所有选中行的 (PID, 角色名)。

        一条龙用它做多选批跑；其它按钮只取第一行。没选中任何行时回退第一行。
        注意这里刻意不按 `tree.selection()` 的顺序（那是用户点击的先后），而是按
        表格里行的实际顺序，保证「按列表从上到下一个一个执行」。
        """
        rows = self.tree.get_children()
        if not rows:
            return []
        chosen = set(self.tree.selection())
        picked = [row for row in rows if row in chosen] or [rows[0]]
        out: list[tuple[int, str]] = []
        for row in picked:
            try:
                pid = int(row)
            except (TypeError, ValueError):
                continue
            values = self.tree.item(row, "values")
            out.append((pid, str(values[0]) if values else "—"))
        return out

    def _selected_row(self) -> tuple[int, str] | None:
        """返回排在最前的那个选中行（PID, 角色名）；没选中就回退第一行。

        以前每个按钮都写死 `rows[0]`，只能操作第一行（截图里就是 Mad5）。
        现在单击列表里任意一行，读取地图 / 发送按键 / 回城 / 卖垃圾 / 石碑 /
        进屋跳跃 / 跑楼层 都会对**选中的那个角色**执行；多选时取列表里最靠上的。
        """
        rows = self._selected_rows()
        return rows[0] if rows else None

    # ------------------------------------------------------------------ 排序

    def _sync_sort_heading(self) -> None:
        """表头用箭头标出当前排序方向。"""
        arrow = "▼" if self._sort_desc else "▲"
        self.tree.heading("character", text=f"角色名 {arrow}")

    def _toggle_sort(self) -> None:
        """点「角色名」表头：正序 ↔ 倒序，并记住选择。"""
        self._sort_desc = not self._sort_desc
        self.cfg.sort_desc = self._sort_desc
        config.save(self.cfg)
        self._sync_sort_heading()
        if self._last_result is not None:
            self._render_rows(self._last_result)
        self._log(
            "排序切换为角色名倒序（↓ 从大到小）"
            if self._sort_desc else
            "排序切换为角色名正序（↑ 从小到大）",
            "info",
        )

    def _diff_log(self, result: scanner.ScanResult) -> None:
        current = {p.pid for p in result.targets}
        names = {p.pid: p.character for p in result.targets}

        if self._prev_pids is None:
            self._prev_pids = current
            self._prev_names = names
            if result.count:
                self._log(f"检测到 {result.count} 个进程正在运行", "on")
            else:
                self._log("未检测到目标进程，继续监控中", "info")
            return

        if current == self._prev_pids:
            self._prev_names = names
            return

        def label(pid: int, table: dict[int, str]) -> str:
            name = table.get(pid) or ""
            return f"{name}（{pid}）" if name else f"PID {pid}"

        added = current - self._prev_pids
        removed = self._prev_pids - current
        parts: list[str] = []
        if added:
            parts.append("新增 " + "、".join(label(p, names) for p in sorted(added)))
        if removed:
            parts.append("退出 " + "、".join(
                label(p, self._prev_names) for p in sorted(removed)
            ))

        self._log(
            f"数量 {len(self._prev_pids)} → {result.count} · " + "；".join(parts),
            "on" if added else "off",
        )
        self._prev_pids = current
        self._prev_names = names

    def _log(self, message: str, kind: str = "info") -> None:
        stamp = dt.datetime.now().strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"{stamp}  {message}\n", kind)
        if int(self.log_text.index("end-1c").split(".")[0]) > 400:
            self.log_text.delete("1.0", "80.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")
        # 同时写一份到软件同目录的 zz.log：界面日志关窗口就没了，这个留着
        runlog.write(message, kind)
        # 从命令行 / 调试启动.bat 打开时，同时打到控制台，方便看完整过程
        if sys.stderr is not None:
            try:
                print(f"{stamp}  {message}", file=sys.stderr, flush=True)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ 交互

    def _render_chip(self) -> None:
        if self._chaining:
            if self._chain_stopping:
                label, fg = "●  zz清垃圾停止中", theme.MUTED
            elif self.chain.paused:
                label, fg = "●  zz清垃圾已暂停", theme.MUTED
            else:
                index, total = self.chain.progress
                label = (
                    f"●  zz清垃圾运行中 {index}/{total}"
                    if total > 1 else "●  zz清垃圾运行中"
                )
                fg = theme.AMBER
            self.status_chip.configure(text=label, bg=theme.RED_BG, fg=fg)
            return
        if self._selling:
            self.status_chip.configure(
                text="●  卖垃圾中", bg=theme.RED_BG, fg=theme.AMBER
            )
            return
        if self._steleing:
            self.status_chip.configure(
                text="●  石碑任务中", bg=theme.RED_BG, fg=theme.AMBER
            )
            return
        if self._spidering:
            self.status_chip.configure(
                text="●  进屋跳跃中", bg=theme.RED_BG, fg=theme.AMBER
            )
            return
        if self._towering:
            self.status_chip.configure(
                text="●  跑楼层中", bg=theme.RED_BG, fg=theme.AMBER
            )
            return
        if self._keying:
            self.status_chip.configure(
                text="●  发送按键中", bg=theme.RED_BG, fg=theme.AMBER
            )
            return
        if self._reading:
            self.status_chip.configure(
                text="●  读取地图中", bg=theme.RED_BG, fg=theme.AMBER
            )
            return
        if self._count:
            self.status_chip.configure(
                text="●  运行中", bg=theme.GREEN_BG, fg=theme.GREEN
            )
        else:
            self.status_chip.configure(
                text="●  未运行", bg=theme.SURFACE_2, fg=theme.MUTED
            )

    def _busy(self, mine: str) -> str | None:
        """除了 mine 这项，还有哪个任务在跑？返回它的名字，没有就返回 None。

        所有流程都会切前台、抢鼠标键盘，同时跑两个必然互相打架，
        所以每个入口开跑前都先问一句。
        """
        jobs = (
            ("reader", self.reader.running, "读取地图"),
            ("keyer", self.keyer.running, "发送按键"),
            ("seller", self.seller.running, "卖垃圾"),
            ("stele", self.stele.running, "跑石碑"),
            ("spider", self.spider.running, "进屋跳跃"),
            ("tower", self.tower.running, "跑楼层"),
            ("chain", self.chain.running, "跑 zz清垃圾"),
        )
        for key, running, label in jobs:
            if key != mine and running:
                return label
        return None

    def _manual_refresh(self) -> None:
        self.monitor.request_refresh()

    # ------------------------------------------------------------- 读取地图

    def _read_map(self) -> None:
        if self.reader.running:
            return
        busy = self._busy("reader")
        if busy:
            self._log(f"正在{busy}，等它跑完再读取地图", "off")
            return

        picked = self._selected_row()
        if picked is None:
            self._log("列表是空的，先确认草球伴侣在运行", "error")
            return
        pid, character = picked

        self._set_reading(True)
        self._log(
            f"读取选中行（{character}）：先显示游戏窗口，再识别地图与坐标", "on"
        )
        if not self.reader.start(pid):
            self._set_reading(False)

    def _set_reading(self, reading: bool) -> None:
        self._reading = reading
        self.btn_map.configure(
            text="读取中…" if reading else "读取地图",
            bg=theme.SURFACE_3 if reading else theme.GREEN,
            fg=theme.MUTED if reading else "#08110d",
            state="disabled" if reading else "normal",
        )
        self._render_chip()

    # ------------------------------------------------------------- 发送按键

    def _apply_key(self, _event: object = None) -> None:
        """把输入框里的键名规范化后存起来。"""
        raw = self.key_var.get()
        if keypress.parse_key(raw) is None:
            if raw.strip():
                self._log(
                    f"认不出按键「{raw.strip()}」：可用字母 / 数字 / F1~F12，"
                    f"或 SPACE、ENTER、ESC、TAB、方向键等",
                    "error",
                )
            self.key_var.set(self.cfg.send_key)
            return

        key = keypress.describe_key(raw)
        self.key_var.set(key)
        if key != self.cfg.send_key:
            self.cfg.send_key = key
            config.save(self.cfg)
            self._log(f"发送键已改为 {key}", "info")
        self._sync_controls()

    def _send_key(self) -> None:
        if self.keyer.running:
            return
        busy = self._busy("keyer")
        if busy:
            self._log(f"正在{busy}，等它跑完再发送按键", "off")
            return

        picked = self._selected_row()
        if picked is None:
            self._log("列表是空的，先确认草球伴侣在运行", "error")
            return
        pid, character = picked
        key = self.cfg.send_key

        self._set_keying(True)
        self._log(f"向选中行（{character}）的游戏窗口发送按键 {key}", "on")
        if not self.keyer.start(pid, key):
            self._set_keying(False)

    def _set_keying(self, keying: bool) -> None:
        self._keying = keying
        self.btn_key.configure(
            text="发送中…" if keying else f"发送按键 {self.cfg.send_key}",
            bg=theme.SURFACE_3 if keying else theme.SURFACE_2,
            fg=theme.TEXT,
            state="disabled" if keying else "normal",
        )
        self.key_entry.configure(state="disabled" if keying else "normal")
        self._render_chip()

    # ------------------------------------------------------------- 卖垃圾

    def _sell(self) -> None:
        if self.seller.running:
            return
        busy = self._busy("seller")
        if busy:
            self._log(f"正在{busy}，等它跑完再卖垃圾", "off")
            return

        picked = self._selected_row()
        if picked is None:
            self._log("列表是空的，先确认草球伴侣在运行", "error")
            return
        pid, character = picked

        self._set_selling(True)
        every = self.cfg.sell_check_every
        self._log(
            f"卖垃圾（{character}）：显示窗口 → 停止挂机 → 找道具货郎 →"
            f" 放{self._skill_label(self.cfg.sell_skill_junk, '仙体')} → 挂完蜘蛛卖垃圾 →"
            f" 每 {every:.0f} 秒看聊天框等「自动售卖完成！」 → ESC →"
            f" 放{self._skill_label(self.cfg.sell_skill_equip, '莲花咒')} → 卖掉背包里所有装备"
            " → 确定 → 等「自动售卖装备完成！」 → ESC →"
            f" 放{self._skill_label(self.cfg.sell_skill_after, '蜘蛛药')} →"
            f" 还原角色显示 → 按{self._skill_label(self.cfg.sell_mount_key, '坐骑')}",
            "on",
        )
        self._log(
            f"看到完成提示就提前进下一步，不用干等；"
            f"认不到提示时最多等 {self.cfg.sell_wait:.0f} 秒兜底",
            "off",
        )
        self._log(
            "全程要切前台真实点鼠标，这期间请不要动鼠标 / 切窗口", "off",
        )
        # 主城落点（home_point）就是道具货郎所在的位置：
        # 自动售卖这一阵子角色可能被带着走开，卖垃圾时靠它自己走回来
        anchor = list(self.cfg.home_point)
        if not self.seller.start(pid, {
            "who": character,
            "ui_wait": self.cfg.ui_wait,
            "sell_wait": self.cfg.sell_wait,
            "sell_check_every": every,
            "skill_junk": self.cfg.sell_skill_junk,
            "skill_equip": self.cfg.sell_skill_equip,
            "skill_after": self.cfg.sell_skill_after,
            "mount_key": self.cfg.sell_mount_key,
            "anchor": anchor,
            "retries": self.cfg.retry_times,
        }):
            self._set_selling(False)

    def _set_selling(self, selling: bool) -> None:
        self._selling = selling
        self.btn_sell.configure(
            text="卖垃圾中…" if selling else "卖垃圾",
            bg=theme.SURFACE_3 if selling else theme.SURFACE_2,
            fg=theme.TEXT,
            state="disabled" if selling else "normal",
        )
        self._render_chip()

    # ------------------------------------------------------------- 石碑

    def _stele_task(self) -> None:
        if self.stele.running:
            return
        busy = self._busy("stele")
        if busy:
            self._log(f"正在{busy}，等它跑完再跑石碑", "off")
            return

        picked = self._selected_row()
        if picked is None:
            self._log("列表是空的，先确认草球伴侣在运行", "error")
            return
        pid, character = picked

        self._set_steleing(True)
        walk = self.cfg.stele_walk
        entry = self.cfg.stele_entry
        self._log(
            f"石碑（{character}）：显示窗口 → 停止挂机 → 先走到 ({entry[0]},{entry[1]}) 附近"
            f"（确认 x≤{entry[0]} 才继续）→ 找石碑时走到横坐标 0~30 范围"
            f"（目标 {walk[0]}）→ 右键石碑 → 点「石碑上的裂缝」→ 接受 →"
            " 再点一次裂缝 → 继续 → 完成",
            "on",
        )
        self._log(
            f"点不到石碑就让角色往左走 {self.cfg.stele_nudge_units} 个横坐标再试一档"
            f"（最多 {self.cfg.stele_nudge_steps} 档），不再做像素级扫描",
            "off",
        )
        self._log(
            "全程要切前台真实点鼠标，这期间请不要动鼠标 / 切窗口", "off",
        )
        if not self.stele.start(pid, {
            "who": character,
            "ui_wait": self.cfg.ui_wait,
            "point": list(self.cfg.stele_point),
            "entry": list(self.cfg.stele_entry),
            "walk": list(self.cfg.stele_walk),
            "nudge_units": self.cfg.stele_nudge_units,
            "nudge_steps": self.cfg.stele_nudge_steps,
            "retries": self.cfg.retry_times,
        }):
            self._set_steleing(False)

    # --------------------------------------------------------- 蜘蛛之屋跳跃

    def _spider_task(self) -> None:
        if self.spider.running:
            return
        busy = self._busy("spider")
        if busy:
            self._log(f"正在{busy}，等它跑完再进屋跳跃", "off")
            return

        picked = self._selected_row()
        if picked is None:
            self._log("列表是空的，先确认草球伴侣在运行", "error")
            return
        pid, character = picked

        self._set_spidering(True)
        walk = self.cfg.spider_walk
        tol = self.cfg.spider_tolerance
        y_range = self.cfg.spider_y
        self._log(
            f"进屋跳跃（{character}）：显示窗口 → 停止挂机 →"
            f" 走到横坐标 {walk[0] - tol}~{walk[0] + tol} →"
            f" 按 {self.cfg.spider_jump} 跳 → y 落在 {y_range[0]}~{y_range[1]} 算成功",
            "on",
        )
        self._log("要切前台真实按键，这期间请不要动鼠标 / 切窗口", "off")
        if not self.spider.start(pid, {
            "who": character,
            "walk": list(self.cfg.spider_walk),
            "tolerance": self.cfg.spider_tolerance,
            "y_range": list(self.cfg.spider_y),
            "jump": self.cfg.spider_jump,
            "portal": list(self.cfg.spider_portal),
            "portal_tolerance": self.cfg.spider_portal_tolerance,
            "up": self.cfg.spider_up,
        }):
            self._set_spidering(False)

    def _set_spidering(self, running: bool) -> None:
        self._spidering = running
        self.btn_spider.configure(
            text="跳跃中…" if running else "进屋跳跃",
            bg=theme.SURFACE_3 if running else theme.SURFACE_2,
            fg=theme.TEXT,
            state="disabled" if running else "normal",
        )
        self._render_chip()

    def _set_steleing(self, running: bool) -> None:
        self._steleing = running
        self.btn_stele.configure(
            text="石碑中…" if running else "石碑",
            bg=theme.SURFACE_3 if running else theme.SURFACE_2,
            fg=theme.TEXT,
            state="disabled" if running else "normal",
        )
        self._render_chip()

    # --------------------------------------------------------- 蜘蛛洞六跑楼层

    def _floor_value(self) -> int:
        """读「第 N 层」输入框，顺手清理成 1~5 并存进配置。"""
        try:
            value = int(self.floor_var.get())
        except (TypeError, ValueError):
            value = self.cfg.tower_target
        value = max(1, min(5, value))
        self.floor_var.set(str(value))
        if value != self.cfg.tower_target:
            self.cfg.tower_target = value
            config.save(self.cfg)
        return value

    def _on_floor_change(self, _event: object = None) -> None:
        self._floor_value()

    def _shift_value(self) -> int:
        """读「挪 N 格」输入框，顺手清理成 0~80 并存进配置。"""
        try:
            value = int(self.shift_var.get())
        except (TypeError, ValueError):
            value = self.cfg.tower_shift
        value = max(0, min(80, value))
        self.shift_var.set(str(value))
        if value != self.cfg.tower_shift:
            self.cfg.tower_shift = value
            config.save(self.cfg)
        return value

    def _on_shift_change(self, _event: object = None) -> None:
        self._shift_value()

    def _tower_task(self) -> None:
        if self.tower.running:
            return
        busy = self._busy("tower")
        if busy:
            self._log(f"正在{busy}，等它跑完再跑楼层", "off")
            return

        picked = self._selected_row()
        if picked is None:
            self._log("列表是空的，先确认草球伴侣在运行", "error")
            return
        pid, character = picked
        target = self._floor_value()
        shift = self._shift_value()

        self._set_towering(True)
        if target in (2, 4):
            plan = f"往右挪 {shift} 格" if shift else "不横移"
        elif target in (3, 5):
            plan = f"往左挪 {shift} 格" if shift else "不横移"
        else:
            plan = "不横移"
        self._log(
            f"跑楼层（{character}）：显示窗口 → 停止挂机 →"
            f" 从当前层一层一层往上，跑到第 {target} 层"
            f"（每层走到传送点按 ↑，按不动就左右挪 1~2 格再按）→ "
            f"到层后{plan} → 点「开始」开挂机",
            "on",
        )
        self._log("要切前台真实按键，这期间请不要动鼠标 / 切窗口", "off")
        if not self.tower.start(pid, {
            "who": character,
            "target": target,
            "shift": shift,
            "up": "UP",
        }):
            self._set_towering(False)

    def _set_towering(self, running: bool) -> None:
        self._towering = running
        self.btn_tower.configure(
            text="上行中…" if running else "跑楼层",
            bg=theme.SURFACE_3 if running else theme.SURFACE_2,
            fg=theme.TEXT,
            state="disabled" if running else "normal",
        )
        state = "disabled" if running else "normal"
        self.floor_spin.configure(state=state)
        self.shift_spin.configure(state=state)
        self._render_chip()

    # ------------------------------------------------------------- 完整一条龙

    def _full_chain_task(self) -> None:
        if self.chain.running:
            return
        busy = self._busy("chain")
        if busy:
            self._log(f"正在{busy}，等它跑完再跑 zz清垃圾", "off")
            return

        # 开跑瞬间把选中的行拍成快照：列表每秒重建，别让中途选中变化影响批跑。
        # _selected_rows() 已经按列表从上到下排好，ChainRunner 就照这个顺序串行跑。
        targets = self._selected_rows()
        if not targets:
            self._log("列表是空的，先确认草球伴侣在运行", "error")
            return

        self._set_chaining(True)
        if len(targets) > 1:
            self._log(
                f"zz清垃圾目标：选中 {len(targets)} 个角色，按列表从上到下逐个执行 —— "
                + " → ".join(name for _, name in targets),
                "off",
            )
            self._log(
                "一次只跑一个角色（不并行抢鼠标键盘），某个角色跑完才轮到下一个；"
                "它没跑完时挂机保持停止，但会接着跑后面的角色，最后汇总",
                "off",
            )
        else:
            self._log(
                f"zz清垃圾目标：列表选中行 {targets[0][1]}（PID {targets[0][0]}）",
                "off",
            )
        self._log(
            "zz清垃圾：显示窗口 → 读 Y 记下起步在第几层 → 停止挂机 →"
            f" 死亡回城（每 {self.cfg.death_press_wait:g} 秒按一次"
            f" {self.cfg.death_key} 自杀，不限次数、按到死为止 →"
            " 等死亡弹窗 → 点「去与阎王谈判」复活到主城 → 走位）→ 卖垃圾 →"
            " 石碑 → 进屋跳跃 + 传送 → 回到蜘蛛洞六后"
            f" 跑回起步那一层 → 往旁边挪 {self.cfg.tower_shift} 格 → 点「开始」"
            " → 点「隐藏」收起窗口",
            "on",
        )
        self._log(
            "注意：zz清垃圾用起步读到的层数当跑楼层的目标，界面上「第 N 层」不生效",
            "off",
        )
        self._log("全程要切前台真实点鼠标键盘，请不要动鼠标 / 切窗口", "off")
        self._log(
            f"容错：每一步失败会自动重试，最多 {self.cfg.retry_times} 次"
            f"（间隔 {self.cfg.retry_wait:.0f} 秒）；都失败才停，挂机保持停止",
            "off",
        )
        self._log(
            "运行中可点「暂停」冻住当前动作（再点「继续」接着跑），或点「停止」"
            "收工；两个键都不会自动点「开始」，停止对整批角色生效",
            "off",
        )

        # 一条龙用起步读到的层数当目标，界面上选的层数只作兜底；
        # 界面上刚改的值先写回配置；每个角色各生成一份 options（who 不同）
        self._shift_value()
        self._floor_value()
        factory = lambda who: chain.options_from_config(self.cfg, who)
        if not self.chain.start(targets, factory):
            self._set_chaining(False)

    def _set_chaining(self, running: bool) -> None:
        self._chaining = running
        self.btn_full_chain.configure(
            text="zz清垃圾中…" if running else "zz清垃圾",
            bg=theme.SURFACE_3 if running else theme.GREEN,
            fg=theme.TEXT if running else "#08110d",
            state="disabled" if running else "normal",
        )
        if running:
            self._chain_stopping = False
            self.btn_chain_pause.configure(text="暂停", state="normal")
            self.btn_chain_stop.configure(text="停止", state="normal")
        else:
            # 别把暂停状态带到下一趟（start() 也会清，这里双保险）
            self.chain.resume()
            self.btn_chain_pause.configure(text="暂停", state="disabled")
            self.btn_chain_stop.configure(text="停止", state="disabled")
        self._render_chip()

    def _toggle_chain_pause(self) -> None:
        """暂停 / 继续：暂停时当前段的每一个等待都原地冻住，鼠标键盘不再动。"""
        if not self._chaining or not self.chain.running or self._chain_stopping:
            return
        if self.chain.paused:
            self.chain.resume()
            self.btn_chain_pause.configure(text="暂停")
            self._log("zz清垃圾已继续，从刚才暂停的地方接着跑", "on")
        else:
            self.chain.pause()
            self.btn_chain_pause.configure(text="继续")
            self._log(
                "zz清垃圾已暂停：当前动作和等待都冻住了，点「继续」接着跑", "off"
            )
        self._render_chip()

    def _stop_chain(self) -> None:
        """停止：整条龙收工，挂机保持停止，不会自动点「开始」。"""
        if not self._chaining or not self.chain.running or self._chain_stopping:
            return
        self._chain_stopping = True
        self.chain.stop()
        self.btn_chain_pause.configure(state="disabled")
        self.btn_chain_stop.configure(text="停止中…", state="disabled")
        self._log(
            "已点「停止」：zz清垃圾收工，挂机保持停止（不会自动点开始）", "error"
        )
        if self.cfg.poll_enabled:
            self._log(
                f"轮询还开着（每 {self.cfg.poll_interval_min} 分钟），"
                "到点仍会自动再跑；想彻底停掉就把左边「轮询」关掉",
                "off",
            )
        self._render_chip()

    # ------------------------------------------------------------------ 轮询

    def _poll_label(self) -> str:
        # 间隔已经明明白白写在旁边的「每 N 分钟」里了，按钮上不用再重复一遍，
        # 短一点工具栏第一行那几个按钮才排得紧（v1.23.0 撤掉调试按钮后重排）
        return "轮询：开" if self.cfg.poll_enabled else "轮询：关"

    def _poll_seconds(self) -> float:
        minutes = max(config.POLL_MIN, min(config.POLL_MAX,
                                          int(self.cfg.poll_interval_min or 60)))
        return float(minutes) * 60.0

    def _arm_poll(self) -> None:
        """从现在起重新开始计时（开轮询、改间隔、每轮触发后都调它）。"""
        self._poll_next = time.monotonic() + self._poll_seconds()
        self._poll_painted = 0.0

    def _poll_left(self) -> int:
        """距下次到点还有几秒；没开 / 没排上就是 0。"""
        if not self.cfg.poll_enabled or self._poll_next is None:
            return 0
        return max(0, int(round(self._poll_next - time.monotonic())))

    def _render_poll_hint(self, force: bool = False) -> None:
        if not hasattr(self, "poll_hint"):
            return      # 工具栏还没搭好，刷新循环偶尔会早到一步
        now = time.monotonic()
        if not force and now - self._poll_painted < 1.0:
            return      # 倒计时每秒刷一次就够，tick 是 120ms 一次
        self._poll_painted = now
        if not self.cfg.poll_enabled:
            self.poll_hint.configure(text="轮询未开启", fg=theme.DIM)
            return
        self.poll_hint.configure(
            text=f"距下次 {_fmt_duration(self._poll_left())}", fg=theme.AMBER
        )

    def _poll_tick(self) -> None:
        """由 `_tick` 每 120ms 调一次：排点、到点触发、刷倒计时。"""
        if not self.cfg.poll_enabled:
            if self._poll_next is not None:
                self._poll_next = None
                self._poll_painted = 0.0   # 立刻把标签改回「轮询未开启」
            self._render_poll_hint()
            return
        if self._poll_next is None:
            self._arm_poll()
            self._render_poll_hint(force=True)
            return
        if time.monotonic() >= self._poll_next:
            # 先排下一轮再开跑：这一趟就算跑了一个多小时，也不会跑完立刻又触发
            self._arm_poll()
            self._poll_fire()
            return
        self._render_poll_hint()

    def _poll_fire(self) -> None:
        """到点了：看当时列表里选中的角色，开一趟一条龙。"""
        self._poll_round += 1
        self._log(
            f"⏰ 轮询到点（第 {self._poll_round} 轮，每 "
            f"{self.cfg.poll_interval_min} 分钟一次）",
            "on",
        )
        if self.chain.running:
            self._log(
                "上一趟 zz清垃圾还在跑，这一轮跳过；"
                f"{self.cfg.poll_interval_min} 分钟后再来", "off",
            )
            return
        busy = self._busy("chain")
        if busy:
            self._log(f"正在{busy}，这一轮跳过；{self.cfg.poll_interval_min} 分钟后再来", "off")
            return
        if not self._selected_rows():
            self._log("列表是空的（草球伴侣没在运行？），这一轮跳过", "off")
            return
        # 复用「一条龙」按钮那一套：目标角色、日志、暂停 / 停止都一样
        self._full_chain_task()

    def _after_chain_done(self) -> None:
        """一趟一条龙结束后的收尾：日志说明轮询还在，必要时把计时拉到下一轮。"""
        if not self.cfg.poll_enabled:
            return
        if self._poll_next is None:
            self._arm_poll()
        elif self._poll_left() <= 0:
            # 这一趟跑得比间隔还久，别立刻又开下一趟，从收工这刻重新计时
            self._arm_poll()
        self._log(
            f"轮询继续：下一趟在 {_fmt_duration(self._poll_left())} 后"
            "（按列表里当时选中的角色跑）",
            "info",
        )
        self._render_poll_hint(force=True)

    def _toggle_poll(self) -> None:
        # 先把输入框里的分钟数读进来，免得刚改完就点开关用的是旧值
        self._on_poll_interval(save_only=True)
        self.cfg.poll_enabled = not self.cfg.poll_enabled
        config.save(self.cfg)
        if self.cfg.poll_enabled:
            self._poll_round = 0
            self._arm_poll()
            self._log(
                f"轮询已开启：每 {self.cfg.poll_interval_min} 分钟自动跑一次 zz清垃圾，"
                f"第一轮在 {_fmt_duration(self._poll_left())} 后；"
                "到点按列表里「当时选中的角色」跑（多选就按从上到下逐个跑）",
                "on",
            )
            self._log(
                "到点时如果上一趟还没跑完 / 别的任务在跑，这一轮会跳过，不抢鼠标键盘",
                "off",
            )
        else:
            self._poll_next = None
            self._log(
                f"轮询已关闭（已经跑了 {self._poll_round} 轮），不会再自动跑 zz清垃圾",
                "off",
            )
        self._sync_controls()
        self._render_poll_hint(force=True)

    def _on_poll_interval(self, event=None, save_only: bool = False) -> None:
        """改间隔：1~1440 分钟，回车 / 点别处 / 点上下箭头都生效。"""
        raw = str(self.poll_var.get()).strip()
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = config.POLL_DEFAULT
        value = max(config.POLL_MIN, min(config.POLL_MAX, value))
        if raw != str(value):
            self.poll_var.set(str(value))
        changed = value != self.cfg.poll_interval_min
        self.cfg.poll_interval_min = value
        if save_only:
            return
        if changed:
            config.save(self.cfg)
            if self.cfg.poll_enabled:
                self._arm_poll()   # 改了间隔就从现在重新计时
            self._log(f"轮询间隔改为每 {value} 分钟跑一次", "info")
        self._sync_controls()
        self._render_poll_hint(force=True)

    def _toggle_auto(self) -> None:
        paused = not self.monitor.paused
        self.monitor.set_paused(paused)
        self._sync_controls()
        if paused:
            self._log("已暂停自动刷新", "off")
        else:
            self._log(f"已恢复自动刷新 · 每 {self.cfg.refresh_interval} 秒", "on")

    def _cycle_interval(self) -> None:
        options = list(config.ALLOWED_INTERVALS)
        try:
            index = options.index(self.cfg.refresh_interval)
        except ValueError:
            index = 0
        self.cfg.refresh_interval = options[(index + 1) % len(options)]
        config.save(self.cfg)
        self._sync_controls()
        self._log(f"刷新间隔调整为 {self.cfg.refresh_interval} 秒", "info")

    def _toggle_mode(self) -> None:
        self.cfg.match_mode = (
            "contains" if self.cfg.match_mode == "exact" else "exact"
        )
        config.save(self.cfg)
        self._prev_pids = None
        self.monitor.request_refresh()
        self._sync_controls()
        label = "完全一致" if self.cfg.match_mode == "exact" else "包含关键字"
        self._log(f"匹配方式切换为「{label}」", "info")

    def _sync_controls(self) -> None:
        self.btn_auto.configure(
            text="自动刷新：关" if self.monitor.paused else "自动刷新：开"
        )
        if not self._keying:
            self.btn_key.configure(text=f"发送按键 {self.cfg.send_key}")
        if not self._selling:
            self.btn_sell.configure(text="卖垃圾")
        if not self._steleing:
            self.btn_stele.configure(text="石碑")
        if not self._spidering:
            self.btn_spider.configure(text="进屋跳跃")
        if not self._towering:
            self.btn_tower.configure(text="跑楼层")
            self.floor_spin.configure(state="normal")
            self.shift_spin.configure(state="normal")
        if not self._chaining:
            self.btn_full_chain.configure(text="zz清垃圾")
            self.btn_chain_pause.configure(text="暂停", state="disabled")
            self.btn_chain_stop.configure(text="停止", state="disabled")
        elif not self._chain_stopping:
            self.btn_chain_pause.configure(
                text="继续" if self.chain.paused else "暂停", state="normal"
            )
            self.btn_chain_stop.configure(text="停止", state="normal")
        self.btn_poll.configure(
            text=self._poll_label(),
            bg=theme.GREEN if self.cfg.poll_enabled else theme.SURFACE_2,
            fg="#08110d" if self.cfg.poll_enabled else theme.TEXT,
            activebackground=(
                "#63e9b3" if self.cfg.poll_enabled else theme.SURFACE_3
            ),
        )
        self.btn_interval.configure(text=f"间隔 {self.cfg.refresh_interval} 秒")
        self.btn_top.configure(text="置顶：开" if self.cfg.keep_on_top else "置顶：关")
        mode = "完全一致" if self.cfg.match_mode == "exact" else "包含关键字"
        self.btn_mode.configure(text=f"匹配：{mode}")

    def _toggle_topmost(self) -> None:
        self.cfg.keep_on_top = not self.cfg.keep_on_top
        self.attributes("-topmost", self.cfg.keep_on_top)
        config.save(self.cfg)
        self._sync_controls()

    def _open_folder(self, event: tk.Event) -> None:
        row = self.tree.identify_row(event.y)
        if not row:
            return
        values = self.tree.item(row, "values")
        # values = (角色名, 地图, 坐标, PID, 内存, 线程, 启动时间, 可执行文件路径)
        path = values[7] if len(values) > 7 else ""
        if not path or path.startswith("（"):
            return
        try:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        except OSError:
            pass

    def _open_candidates(self) -> None:
        CandidateDialog(self)

    def apply_target_name(self, name: str) -> None:
        name = name.strip()
        if not name:
            return
        existing = {n.lower() for n in self.cfg.target_names}
        if name.lower() not in existing:
            self.cfg.target_names.append(name)
            config.save(self.cfg)
        self._prev_pids = None
        self.monitor.request_refresh()
        self._log(f"已加入监控目标：{name}", "on")

    def _on_close(self) -> None:
        try:
            config.save(self.cfg)
        finally:
            self.reader.stop()
            self.keyer.stop()
            self.seller.stop()
            self.stele.stop()
            self.spider.stop()
            self.tower.stop()
            self.chain.stop()
            self.monitor.stop()
            self.destroy()


# ---------------------------------------------------------------------- 弹窗


class CandidateDialog(tk.Toplevel):
    """按关键字搜索进程，帮用户确认目标进程的真实名称。"""

    def __init__(self, app: App) -> None:
        super().__init__(app)
        self.app = app
        self._family = app._family

        self.title("查找候选进程")
        self.configure(bg=theme.BG)
        self.geometry(
            f"{app.px(840)}x{app.px(520)}"
            f"+{app.winfo_x() + app.px(90)}+{app.winfo_y() + app.px(70)}"
        )
        self.minsize(app.px(620), app.px(420))
        self.transient(app)
        self.grab_set()

        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        tk.Label(
            self,
            text="始终检测不到时，可搜索关键字（如 草球 / 伴侣）确认真实进程名，选中后加入监控目标。",
            bg=theme.BG, fg=theme.MUTED, font=(self._family, 9),
        ).grid(row=0, column=0, sticky="w", padx=app.px(18),
               pady=(app.px(16), app.px(10)))

        bar = tk.Frame(self, bg=theme.BG)
        bar.grid(row=1, column=0, sticky="ew", padx=app.px(18),
                 pady=(0, app.px(12)))
        bar.columnconfigure(0, weight=1)

        self.keyword = tk.Entry(
            bar, bg=theme.SURFACE_2, fg=theme.TEXT, insertbackground=theme.TEXT,
            bd=0, highlightthickness=1, highlightbackground=theme.BORDER,
            highlightcolor=theme.GREEN, font=(self._family, 10),
        )
        self.keyword.grid(row=0, column=0, sticky="ew",
                          ipady=app.px(7), ipadx=app.px(8))
        self.keyword.insert(0, "草球")
        self.keyword.bind("<Return>", lambda _e: self._search())

        app._button(bar, "搜索", self._search).grid(
            row=0, column=1, padx=(app.px(8), 0)
        )

        body = tk.Frame(self, bg=theme.SURFACE)
        body.grid(row=2, column=0, sticky="nsew", padx=app.px(18))
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)

        self.tree = ttk.Treeview(
            body, columns=("pid", "name", "path"), show="headings",
            style="Dark.Treeview", selectmode="browse",
        )
        for key, label, width, anchor in (
            ("pid", "PID", 90, "center"),
            ("name", "进程名", 250, "w"),
            ("path", "可执行文件路径", 460, "w"),
        ):
            self.tree.heading(key, text=label, anchor=anchor)
            self.tree.column(
                key, width=app.px(width), minwidth=app.px(width // 2),
                anchor=anchor, stretch=(key == "path"),
            )
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(
            body, orient="vertical", command=self.tree.yview,
            style="Dark.Vertical.TScrollbar",
        )
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<Double-1>", lambda _e: self._use_selected())

        footer = tk.Frame(self, bg=theme.BG)
        footer.grid(row=3, column=0, sticky="ew", padx=app.px(18),
                    pady=app.px(14))
        footer.columnconfigure(0, weight=1)

        self.hint = tk.Label(
            footer, text="", bg=theme.BG, fg=theme.DIM,
            font=(self._family, 9),
        )
        self.hint.grid(row=0, column=0, sticky="w")

        app._button(footer, "关闭", self.destroy).grid(
            row=0, column=1, padx=(app.px(8), 0)
        )
        app._button(footer, "加入监控目标", self._use_selected, accent=True).grid(
            row=0, column=2, padx=(app.px(8), 0)
        )

        self.after(100, self._search)

    def _search(self) -> None:
        keyword = self.keyword.get().strip()
        words = [keyword] if keyword else ["草球", "伴侣"]
        try:
            rows = scanner.search_candidates(words)
        except OSError as exc:
            self.hint.configure(text=f"搜索失败：{exc}", fg=theme.RED)
            return

        self.tree.delete(*self.tree.get_children())
        for pid, name, path in rows:
            self.tree.insert("", "end", values=(pid, name, path))
        self.hint.configure(
            text=f"找到 {len(rows)} 个匹配进程",
            fg=theme.DIM if rows else theme.AMBER,
        )

    def _use_selected(self) -> None:
        selected = self.tree.selection()
        if not selected:
            self.hint.configure(text="请先选中一行", fg=theme.AMBER)
            return
        values = self.tree.item(selected[0], "values")
        name = values[1] if len(values) > 1 else ""
        if name:
            self.app.apply_target_name(name)
            self.destroy()


class AboutDialog(tk.Toplevel):
    """作者署名、免费开源与免责声明、两枚捐赠收款码。

    内容全是本地静态文字和 assets 里的两张 PNG。程序本身不联网（截图、识别、
    按键都在本机完成），所以这里能放心写「不收集、不上传任何数据」。
    """

    AUTHOR = "Mad"
    TAGLINE = (
        "免费开源 · 全程离线运行：只在本机读进程列表和游戏画面，不联网、不上传任何数据"
    )
    DISCLAIMER = (
        "本程序免费开源，仅供学习交流与个人自用。软件按「现状」提供，作者不作任何形式的"
        "担保，也不对使用结果作出承诺。因使用本程序造成的任何直接或间接损失"
        "（如账号封禁、装备或金币损失、进度回退、设备异常），作者概不负责。"
        "是否使用、如何使用，请自行判断并承担风险。"
    )
    DONATE = (
        "开发不易，一条流程要对着游戏画面反复调试几十遍才能跑顺。如果它确实帮你省下了"
        "时间，欢迎扫码请作者喝杯咖啡，金额随意，心意最重。"
    )
    CUSTOM = "有定制需求（改流程、加功能、适配新版本），欢迎在群里私聊 Mad。"
    CODES = (("微信支付", "qr_wechat.png"), ("支付宝", "qr_alipay.png"))

    def __init__(self, app: "App") -> None:
        super().__init__(app)
        self.app = app
        self._family = app._family
        self._images: list[tk.PhotoImage] = []
        px = app.px

        self.title(f"关于 {APP_NAME}")
        self.configure(bg=theme.BG)
        self.resizable(False, False)
        width = px(700)
        self.transient(app)
        self.grab_set()
        self.bind("<Escape>", lambda _e: self.destroy())
        self.columnconfigure(0, weight=1)

        # 卡片里的文字最大宽度：去掉外层 24 和内层 16 的边距
        wrap = width - 2 * px(24) - 2 * px(16) - px(4)

        # 1. 名称 + 作者
        head = tk.Frame(self, bg=theme.BG)
        head.grid(row=0, column=0, sticky="ew", padx=px(24),
                  pady=(px(18), px(2)))
        tk.Label(
            head, text=f"{APP_NAME}  v{__version__}", bg=theme.BG,
            fg=theme.TEXT, font=(self._family, 14, "bold"),
        ).pack(anchor="w")
        tk.Label(
            head, text=f"作者：{self.AUTHOR}", bg=theme.BG, fg=theme.GREEN,
            font=(self._family, 10, "bold"),
        ).pack(anchor="w", pady=(px(6), 0))
        tk.Label(
            head, text=self.TAGLINE, bg=theme.BG, fg=theme.MUTED,
            font=(self._family, 8),
        ).pack(anchor="w", pady=(px(4), 0))

        # 2. 免责声明
        body = self._card(px, row=1, pady=(px(12), 0))
        tk.Label(
            body, text="免责声明", bg=theme.SURFACE, fg=theme.AMBER,
            font=(self._family, 9, "bold"),
        ).pack(anchor="w")
        tk.Label(
            body, text=self.DISCLAIMER, bg=theme.SURFACE, fg=theme.MUTED,
            font=(self._family, 9), justify="left", wraplength=wrap,
        ).pack(anchor="w", pady=(px(6), 0))

        # 3. 捐赠：收款码并排
        body = self._card(px, row=2, pady=(px(10), 0))
        tk.Label(
            body, text="捐赠支持", bg=theme.SURFACE, fg=theme.AMBER,
            font=(self._family, 9, "bold"),
        ).pack(anchor="w")
        tk.Label(
            body, text=self.DONATE, bg=theme.SURFACE, fg=theme.MUTED,
            font=(self._family, 9), justify="left", wraplength=wrap,
        ).pack(anchor="w", pady=(px(6), 0))

        row = tk.Frame(body, bg=theme.SURFACE)
        row.pack(pady=(px(10), 0))
        for caption, filename in self.CODES:
            self._qr_block(row, px, caption, filename)

        tk.Label(
            body, text=self.CUSTOM, bg=theme.SURFACE, fg=theme.BLUE,
            font=(self._family, 9), justify="left", wraplength=wrap,
        ).pack(anchor="w", pady=(px(10), 0))

        # 4. 底部
        footer = tk.Frame(self, bg=theme.BG)
        footer.grid(row=3, column=0, sticky="ew", padx=px(24),
                    pady=(px(12), px(14)))
        footer.columnconfigure(0, weight=1)
        tk.Label(
            footer, text="感谢使用，祝刷图顺利。", bg=theme.BG, fg=theme.DIM,
            font=(self._family, 8),
        ).grid(row=0, column=0, sticky="w")
        app._button(footer, "关闭", self.destroy).grid(row=0, column=1, sticky="e")

        # 高度按内容实测：不同字体、不同缩放比例下都不会把「关闭」切掉
        self.update_idletasks()
        height = min(self.winfo_reqheight(), int(self.winfo_screenheight() * 0.92))
        self.geometry(
            f"{width}x{height}"
            f"+{app.winfo_x() + px(80)}+{app.winfo_y() + px(20)}"
        )

    def _card(self, px: int, row: int, pady: tuple[int, int]) -> tk.Frame:
        """一块带边框的卡片，返回可以往里塞东西的内层 Frame。"""
        outer = tk.Frame(
            self, bg=theme.SURFACE, highlightthickness=1,
            highlightbackground=theme.BORDER,
        )
        outer.grid(row=row, column=0, sticky="ew", padx=px(24), pady=pady)
        inner = tk.Frame(outer, bg=theme.SURFACE)
        inner.pack(fill="both", expand=True, padx=px(16), pady=px(12))
        return inner

    def _qr_block(
        self, parent: tk.Misc, px: int, caption: str, filename: str,
    ) -> None:
        """一枚收款码：图 + 下方文字。图缺失时贴一块占位提示，不许崩。"""
        box = tk.Frame(parent, bg=theme.SURFACE)
        box.pack(side="left", padx=px(10))

        path = os.path.join(config.project_root(), "assets", filename)
        image: tk.PhotoImage | None = None
        if os.path.exists(path):
            try:
                image = tk.PhotoImage(file=path)
            except tk.TclError:
                image = None
        if image is not None:
            self._images.append(image)  # 不留引用会被回收，图上就是一片空白
            tk.Label(box, image=image, bg=theme.SURFACE, bd=0).pack()
        else:
            tk.Label(
                box, text=f"缺少 assets/{filename}", bg=theme.SURFACE_2,
                fg=theme.AMBER, font=(self._family, 8),
                width=22, height=8,
            ).pack()
        tk.Label(
            box, text=caption, bg=theme.SURFACE, fg=theme.TEXT,
            font=(self._family, 9),
        ).pack(pady=(px(6), 0))


def run() -> None:
    App().mainloop()
