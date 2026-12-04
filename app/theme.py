"""界面主题：深色配色、字体、DPI 缩放与 ttk 样式。"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

# ---------------------------------------------------------------- 颜色

BG = "#0e1016"          # 窗口底色
SURFACE = "#161a22"     # 卡片
SURFACE_2 = "#1e2430"   # 按钮/次级块
SURFACE_3 = "#2b3341"
BORDER = "#272e3c"

TEXT = "#e9ecf3"
MUTED = "#8c94a8"
DIM = "#5b6377"

GREEN = "#3ddc97"
GREEN_BG = "#12281f"
RED = "#f2555a"
RED_BG = "#2b1719"
AMBER = "#f5a524"
BLUE = "#5aa9f8"

ROW_STRIP = "#191e27"

# ---------------------------------------------------------------- 字体

UI_FONT = "Microsoft YaHei UI"
UI_FALLBACK = "Microsoft YaHei"

_preferred_mono = ("Cascadia Mono", "Consolas", "Courier New")


def ui_family(root: tk.Misc) -> str:
    """挑一个系统里真实存在的界面字体。"""
    try:
        families = set(tkfont.families(root))
    except tk.TclError:
        return "TkDefaultFont"
    for name in (UI_FONT, UI_FALLBACK, "SimHei"):
        if name in families:
            return name
    return "TkDefaultFont"


def mono_family(root: tk.Misc) -> str:
    try:
        families = set(tkfont.families(root))
    except tk.TclError:
        return "TkFixedFont"
    for name in _preferred_mono:
        if name in families:
            return name
    return "TkFixedFont"


def init_scale(root: tk.Misc) -> float:
    """按屏幕 DPI 设置 tk 缩放，返回相对 96dpi 的倍数。

    字体用 point 表示会自动跟随缩放，像素类的尺寸由调用方乘以该倍数。
    """
    try:
        dpi = float(root.winfo_fpixels("1i"))
    except (tk.TclError, ValueError):
        return 1.0
    if dpi <= 0:
        return 1.0
    scale = max(1.0, round(dpi / 96.0, 2))
    try:
        root.tk.call("tk", "scaling", dpi / 72.0)
    except tk.TclError:
        pass
    return scale


# ---------------------------------------------------------------- ttk 样式


def apply_ttk_style(root: tk.Misc, scale: float = 1.0) -> ttk.Style:
    """把 Treeview / 滚动条改成深色。"""
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    family = ui_family(root)
    px = lambda v: int(round(v * scale))  # noqa: E731

    style.configure(
        "Dark.Treeview",
        background=SURFACE,
        fieldbackground=SURFACE,
        foreground=TEXT,
        borderwidth=0,
        relief="flat",
        rowheight=px(30),
        font=(family, 9),
    )
    style.map(
        "Dark.Treeview",
        background=[("selected", SURFACE_3)],
        foreground=[("selected", TEXT)],
    )
    style.configure(
        "Dark.Treeview.Heading",
        background=SURFACE,
        foreground=MUTED,
        borderwidth=0,
        relief="flat",
        padding=(px(8), px(8)),
        font=(family, 9),
    )
    style.map(
        "Dark.Treeview.Heading",
        background=[("active", SURFACE_3)],
        relief=[("active", "flat")],
    )
    style.layout(
        "Dark.Treeview",
        [("Dark.Treeview.treearea", {"sticky": "nswe"})],
    )

    style.configure(
        "Dark.Vertical.TScrollbar",
        background=SURFACE_3,
        troughcolor=SURFACE,
        bordercolor=SURFACE,
        arrowcolor=MUTED,
        borderwidth=0,
        relief="flat",
        arrowsize=px(12),
        width=px(11),
    )
    style.map(
        "Dark.Vertical.TScrollbar",
        background=[("active", DIM), ("pressed", MUTED)],
    )
    return style
