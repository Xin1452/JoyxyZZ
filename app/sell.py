"""到碗子山黄金塔之后，找「道具货郎」把背包里的垃圾卖掉。

整条流程（角色站在 (114, 30) 附近，道具货郎就在屏幕左下角）：

    右键道具货郎 →「挂完蜘蛛卖垃圾」 → 等聊天框「系统：自动售卖完成！」 → ESC 收窗
    右键道具货郎 →「卖掉背包里所有装备」 → 二次确认点「确定」
                                        → 等聊天框「系统：自动售卖装备完成！」 → ESC 收窗

这条路上还顺手放三个技能（用户约定 2026-12-04，键名可在 config.json 里改）：

    点「挂完蜘蛛卖垃圾」之前  → 仙体（默认 Q）
    点「卖掉背包里所有装备」之前 → 莲花咒（默认 F）
    卖完装备、离开这一步之前 → 吃蜘蛛药（默认 W）

最后再按一下上坐骑（用户约定 2026-12-04，默认 D，配置项 sell_mount_key）。
顺序是**先还原「隐藏别的角色」（V）再上坐骑**：V 是开关，带着「只看自己」的
状态按坐骑键容易被吃掉；而且后面三段（石碑 / 进屋 / 跑楼层）都要走路，早点
骑上能省时间。

两趟原先各干等 60 秒，现在改成**每隔一段时间看一眼左下角聊天框**：游戏把完成提示
打出来就立刻进下一步，不用把 60 秒耗完；`sell_wait` 退成兜底上限 —— 万一聊天框
的字没认出来，仍旧等满这个时间再往下走，不会把流程卡死。

这个间隔（用户约定 2026-12-05）**卖蜘蛛垃圾和卖装备共用同一个 x**，默认 10 秒，
在界面上「卖垃圾每 [x] 秒看聊天框」里直接改，存进 `config.json` 的
`sell_check_every`（可填 2~60 秒）。下限取 2 秒是因为单次聊天框 OCR 实测约 3.3 秒，
再小也是白转。

用户约定（2026-12-03）：完成提示**不需要完整 / 精确匹配，只要聊天框里出现那几个
字就算完成**（OCR 认成「系统: 自动售卖装备完成! 」也能过，标点、空格、"系统"前缀
都无所谓）。所以只取聊天框最新几行做子串包含判断，不再拿整行文字去比、也不再要求
「这一帧必须和上帧不同」—— 后者曾把真正的完成提示卡住（聊天框三行一直没变时，
新刷出的完成提示被认为「没有新消息」而继续干等）。

和回城传送一样，游戏是整窗自绘的，没有控件可按，全靠「截图 → OCR 认字 →
按字的位置点鼠标」。这里有两件事要特别小心：

1. **ESC 是危险键**。画面上没有窗口时按它，游戏会弹出「游戏登录」系统菜单
   （比按错别的键麻烦得多）。所以每次按之前都先确认窗口真的开着，按完再读一遍
   画面确认收掉了；万一系统菜单真被叫出来，就点「返回游戏画面」退回去。
2. **名字牌不等于能点的位置**。名字牌画在 NPC 脚边，可点的是身上那一块，要往上
   抬大约两个名字牌的高度。抬多少是试出来的，试准了记进 route_cache.json，
   以后一次点中。
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

from . import (
    automation, config, detect, gamewindow, keypress, locate, mouse, routecache,
    vision, walk,
)

Emit = Callable[[str, object], None]

NPC_NAME = "道具货郎"
MAP_NAME = "碗子山黄金塔"
# 角色可能被队长带着走 / 被怪推着走，飘远了这个距离就先走回来再卖
DRIFT_LIMIT = 25

# 对话框里要点的那两行。用户说的是「第二行」和「倒数第二行」，
# 按文字找比按行号找稳：菜单行数变了也不会点错。
# 游戏里的字是像素字体，OCR 偶尔会认错一个字（「蜘」认成「螂」），所以每行给几个
# 候选写法，命中哪个都算。
SELL_LINES = ("挂完蜘蛛", "卖垃圾", "蜘蛛卖垃圾")      # 第二行：挂完蜘蛛卖垃圾
JUNK_LINES = ("所有装备", "卖掉背包", "背包里所有")    # 倒数第二行：卖掉背包里所有装备
CONFIRM = "确定"

# 找名字牌的范围。上边界取 0.28 是为了避开摊位窗口的标题 —— 那三个字也叫
# 「道具货郎」，认错成名字牌就会去点窗口标题（等于拖窗口，点出一堆乱子）。
# 左右给得很宽：角色站位（以及被队长带着走）会让 NPC 在屏幕上左右挪好几百像素。
NPC_ROI = (0.02, 0.28, 0.98, 0.72)
# 道具货郎的菜单窗口：实测在 x 0.33~0.68、y 0.29~0.79，四周留点余量
LINE_ROI = (0.30, 0.26, 0.72, 0.82)
# 二次确认框比菜单小，只占中间一小块
CONFIRM_ROI = (0.34, 0.40, 0.72, 0.64)
# 对话框 / 摊位窗口基本占满画面中部（认整屏字时用）
DIALOG_ROI = (0.02, 0.03, 0.98, 0.96)

# 右键 NPC 时往上抬多少（倍数 × 名字牌高度）。名字牌在脚边（实测牌高 18px，
# NPC 身体中心在牌子上方约 38px），第一个值就是按这个量出来的。
NPC_LIFTS = (2.0, 1.3, 2.6, 0.8, 1.8, 3.2)

# 画面上出现这些字，就说明「还开着窗口」
OPEN_MARKS = (
    "商品包", "挂完蜘蛛", "所有装备", "自动卖出", "欢迎光临", "装扮",
    # 碗子山黄金塔那个石碑的窗口（stele.py 也在用这里的收窗逻辑）
    "石碑上的", "妖界书信", "你将信纸", "塞到缝", "走了进去", "秘道",
)
# ESC 误开系统菜单时的退路
BACK_HOME = "返回游戏画面"
# 隐藏别的角色的键：人多的时候他们会把道具货郎连名字牌一起挡住
HIDE_KEY = "V"

# 这条链路上顺手放的三个技能（用户约定 2026-12-04）：
#   点「挂完蜘蛛卖垃圾」之前 → 仙体（Q）
#   点「卖掉背包里所有装备」之前 → 莲花咒（F）
#   卖完装备、离开这一步之前 → 吃蜘蛛药（W）
# 三个键都能在 config.json 里改成别的键，写空字符串就是不按。
SKILL_JUNK = "Q"
SKILL_EQUIP = "F"
SKILL_AFTER = "W"
SKILL_WAIT = 0.8     # 按完等一会儿，让技能 / 药真的生效再点菜单

# 卖完垃圾、把「隐藏别的角色」还原之后按一下：上坐骑（用户约定 2026-12-04）。
# 后面三段（石碑 / 进屋 / 跑楼层）全是长距离走路，骑着走省时间。
# 键名在 config.json 的 sell_mount_key 里改，写空字符串 = 不上坐骑。
MOUNT_KEY = "D"
MOUNT_WAIT = 0.6     # 上坐骑也有个动作过程，等它播完再交给下一步

# 摊位窗口的标题栏（浅色）在那一条窄带上，关掉之后那里是游戏场景（深色）。
# 实测占比：开着 0.347，菜单开着 0.000，什么都没有 0.000 —— 拿它专门判断
# 「摊位窗口在不在」比认字快 100 倍，也不会和道具货郎的菜单搞混。
SHOP_TITLE_RECT = (0.15, 0.22, 0.60, 0.26)
SHOP_TITLE_ON = 0.12

# 找菜单行时排掉的字：二次确认框的正文里也有「所有装备」，不能当菜单行点
LINE_EXCLUDE = ("自动卖出", "会逐个", "请务必", "通往", "传送", "花费")
CONFIRM_EXCLUDE = ("要开始", "看清楚", "传送", "花费", "吗", "逐个")

# 左下角聊天框：自动售卖的完成提示就在这一块里刷出来。
# 实测 814x645 的窗口，聊天框占 x 0.01~0.68、y 0.70~0.94；里面那几行
# 「系统：自动售卖完成！」「系统：自动售卖装备完成！」都是像素彩色小字，
# RapidOCR 灰度识别置信度 0.99，不用额外做图像增强。
CHAT_ROI = (0.01, 0.70, 0.68, 0.94)
CHAT_TAIL_LINES = 3      # 只认最新这几行：聊天框会留着上一趟/上一轮的完成提示
# 认过的聊天框：整帧像素指纹 -> (归一文本, 原文)。画面一模一样时直接命中，
# 一次 OCR 都不用做。只保留最近几帧，多开时几个角色轮流也不会撑大。
_CHAT_MEMO: dict[int, tuple[str, str]] = {}
# 每几秒看一次聊天框：默认 10 秒，user 可在界面上改（config.sell_check_every）。
# 卖蜘蛛垃圾、卖装备这两趟**共用这一档**，不再各写一个常量。
CHECK_EVERY = config.SELL_CHECK_DEFAULT
# 聊天框里的完成提示：**只要包含这几个字就算**，不做整行精确匹配。
# 两趟天然互斥：「自动售卖完成」里没有连续的「售卖装备完成」，
# 「自动售卖装备完成」里也没有连续的「售卖完成」（中间隔着「装备」二字）。
# 每趟给几个由长到短的写法，OCR 掉字、多认前缀/标点都还能命中。
JUNK_DONE = ("自动售卖完成", "售卖完成")
EQUIP_DONE = ("自动售卖装备完成", "售卖装备完成", "装备完成")


# ------------------------------------------------------------------ 小工具


def _shot(hwnd: int) -> tuple[int, int, bytes]:
    """抓一帧干净画面：窗口真在最前，光标先挪开（别压住要认的字）。"""
    if not walk.ensure_front(hwnd):
        raise RuntimeError(locate.FRONT_LOST)
    mouse.park(hwnd)
    time.sleep(0.08)
    return vision.capture_for_text(hwnd)


def _read(hwnd: int) -> tuple[str, list[locate.Block], tuple[int, int]]:
    """读一遍整屏文字，返回（拼成一行的大写文字, 所有文字块, 截图尺寸）。"""
    cw, ch, data = _shot(hwnd)
    blocks = locate.ocr_blocks(cw, ch, data, None)
    joined = " ".join(locate.normalize(b.text) for b in blocks)
    return joined, blocks, (cw, ch)


def _state(hwnd: int) -> tuple[bool, bool]:
    """花几十毫秒看一眼画面：返回（有没有窗口, 是不是摊位窗口）。

    游戏里这两种窗口的配色极其固定，数一下像素就够，不用认字（认一次 3 秒）：

        摊位窗口   标题栏那条窄带是浅色 —— 占比 0.35；关着时 0.00
        道具货郎菜单 / 二次确认框   中间一大片浅蓝面板 —— 0.83；关着时 0.05

    实测三种状态：没窗口 (0.00, 0.05) / 菜单 (0.00, 0.83) / 摊位 (0.35, 0.29)。
    """
    cw, ch, data = _shot(hwnd)
    shop = detect.panel_ratio(cw, ch, data, SHOP_TITLE_RECT) >= SHOP_TITLE_ON
    other = detect.state(cw, ch, data) != detect.NONE
    return bool(shop or other), bool(shop)


def _window_open(joined: str) -> bool:
    return any(mark in joined for mark in OPEN_MARKS)


def _left(out: float) -> str:
    return f"{max(0, int(out))} 秒"


def _dump(hwnd: int, who: str, emit: Emit, reason: str) -> None:
    """失败时把这一帧认到的字打出来，省得靠猜。"""
    try:
        joined, _, _ = _read(hwnd)
        emit("error", f"{who}：{reason}。当前画面认到的是：{joined[:180] or '（什么都没有）'}")
    except Exception:  # noqa: BLE001
        emit("error", f"{who}：{reason}")


# ------------------------------------------------------------------ 找字 / 点击


def _find_line(
    hwnd: int,
    keywords: tuple[str, ...],
    stop: threading.Event,
    timeout: float = 4.0,
) -> tuple[locate.Block | None, tuple[int, int]]:
    """在画面里找菜单中的那一行（几个候选写法，命中哪个算哪个）。"""
    deadline = time.monotonic() + max(0.6, timeout)
    size: tuple[int, int] = (0, 0)
    seen: int | None = None
    blocks: list[locate.Block] = []
    while True:
        if stop.is_set():
            return None, size
        cw, ch, data = _shot(hwnd)
        size = (cw, ch)
        digest = hash(data)
        if digest != seen:      # 画面没变就别重认，等下一帧
            seen = digest
            blocks = locate.ocr_blocks(cw, ch, data, LINE_ROI)
        for keyword in keywords:
            block = locate.pick(
                blocks, keyword, exclude=LINE_EXCLUDE, prefer="top",
            )
            if block is not None:
                return block, size
        if time.monotonic() >= deadline:
            return None, size
        stop.wait(0.3)


def _find_confirm(
    hwnd: int, stop: threading.Event, timeout: float = 8.0
) -> tuple[locate.Block | None, tuple[int, int]]:
    """找二次确认框上的「确定」。

    这颗按钮经常和「取消」被认成一整块（「确定取消」），所以用包含匹配，
    再在点击时按位置拆开。
    """
    return locate.find(
        hwnd, CONFIRM, CONFIRM_ROI, timeout=timeout, interval=0.35,
        exclude=CONFIRM_EXCLUDE, stop=stop,
    )


def _confirm_x(block: locate.Block) -> float:
    """算出「确定」按钮的点击横坐标。"""
    text = locate.normalize(block.text)
    if "取消" in text:
        # 两颗按钮被认成一整块：确定在左半边，取左侧 27% 处
        return block.left + block.width * 0.27
    if text == locate.normalize(CONFIRM):
        return block.cx
    # 按钮字被花纹吃掉一截，只认出「确」—— 它偏在按钮左侧，往右补半个字宽
    return block.cx + max(1, block.width // 2)


def _back_home(
    hwnd: int,
    who: str,
    emit: Emit,
    blocks: list[locate.Block],
    size: tuple[int, int],
    stop: threading.Event,
) -> bool:
    """点「返回游戏画面」退出系统菜单。"""
    block = locate.pick(blocks, BACK_HOME)
    if block is None:
        emit("error", f"{who}：画面上是系统菜单，但没认出「{BACK_HOME}」")
        return False
    cw, ch = size
    ok, how = mouse.click(hwnd, cw, ch, block.cx, block.cy, "left", restore=False)
    if not ok:
        emit("error", f"{who}：{how}")
        return False
    mouse.park(hwnd)
    emit("log", f"{who}：已点「{block.text}」回到游戏画面")
    stop.wait(1.0)
    return True


# ------------------------------------------------------------------ 四步动作


def _esc(
    hwnd: int, who: str, stop: threading.Event, emit: Emit,
    retries: int = 5,
) -> bool:
    """按 ESC 收起窗口，最多重试 `retries` 次（默认 5 次）。

    ESC 在没有窗口时会叫出「游戏登录」系统菜单，所以每按一次之前都先用**像素法**
    看一眼画面上是不是真有窗口；按完再认一遍字，专门抓系统菜单。

    这里有个踩过的坑：以前按完用「整屏 OCR 里有没有 OPEN_MARKS 的字」判断窗口
    还在不在，结果游戏 HUD 上常驻的字（角色名 / 地图 / HP AP MP / 装扮 / 商品包
    之类）也会被一起认进来，明明窗口已经收掉了却报「按了 ESC 窗口还开着」，
    把整条一条龙掐死。现在**窗口收没收掉以 `_state()` 的像素判断为准**，认字
    只用来找「返回游戏画面」系统菜单，不再拿常驻字样当判据。

    一次没关掉（ESC 被窗口吃掉、画面还没刷新、又弹出一层）就再按一次，最多
    `retries` 次；全试完还开着才报错让人手动收。
    """
    tries = max(1, int(retries or 1))
    detail = ""
    for attempt in range(1, tries + 1):
        if stop.is_set():
            return False

        # 像素法：还有没有窗口？没有就不必按 ESC（避免误开系统菜单）
        try:
            opened = _state(hwnd)[0]
        except Exception:  # noqa: BLE001  抓图 / 前台偶发失败，当作还要再试一次
            opened = True
        if not opened:
            if attempt == 1:
                emit("log", f"{who}：画面上已经没有窗口，不用按 ESC")
            else:
                emit("log", f"{who}：窗口已收起（第 {attempt} 次确认）")
            return True

        if attempt == 1:
            emit("action", f"{who}：按 ESC 收起窗口")
        else:
            emit("action", f"{who}：窗口还在，第 {attempt}/{tries} 次按 ESC")
        ok, how = keypress.send_key(hwnd, "ESC")
        if not ok or "窗口消息" in how:
            emit("log", f"{who}：ESC 没真正送进游戏（{how}），稍后再试")
            if stop.wait(0.8):
                return False
            continue
        if stop.wait(1.0):
            return False
        mouse.park(hwnd)

        # 先看像素：窗口已经收掉了就直接收工，**一秒 OCR 都不用花**。
        # 顺序反过来（先认字再判像素）是以前的做法：ESC 成功收掉窗口这种最常见的
        # 情况，本来几十毫秒就能确认，却要先赔上一次整屏识别（实测 2.5~3.5 秒）。
        try:
            still = _state(hwnd)[0]
        except Exception:  # noqa: BLE001  抓图偶发失败，当作还开着、走慢路径
            still = True
        if not still:
            emit("log", f"{who}：窗口已收起")
            return True

        # 还开着：只有认字才能分辨「系统菜单（要点返回游戏画面）」还是别的窗口
        detail = ""
        try:
            joined, blocks, size = _read(hwnd)
            detail = joined[:60]
            if BACK_HOME in joined and blocks and size[0]:
                emit("log", f"{who}：ESC 把系统菜单叫出来了，点「返回游戏画面」退回去")
                if not _back_home(hwnd, who, emit, blocks, size, stop):
                    return False
                if stop.wait(0.5):
                    return False
                continue
        except Exception:  # noqa: BLE001  认字失败不终止，交给下面的像素复判
            pass

        try:
            still = _state(hwnd)[0]
        except Exception:  # noqa: BLE001
            still = True
        if not still:
            emit("log", f"{who}：窗口已收起")
            return True
        if attempt < tries:
            emit("log", f"{who}：窗口还没收掉，再按一次 ESC")
            if stop.wait(0.6):
                return False

    emit(
        "error",
        f"{who}：按了 {tries} 次 ESC 窗口还开着"
        f"（{detail or '这一帧没认到字'}），先手动收一下",
    )
    return False


def _clear(
    hwnd: int, who: str, stop: threading.Event, emit: Emit,
    retries: int = 5,
) -> bool:
    """开跑前把画面上残留的窗口收掉，不然右键会点在窗口上。"""
    for _ in range(max(1, int(retries or 1))):
        if stop.is_set():
            return False
        if not _state(hwnd)[0]:
            return True   # 干净的，不用认字
        joined, blocks, size = _read(hwnd)
        if BACK_HOME in joined:
            emit("log", f"{who}：画面上是系统菜单，先点「{BACK_HOME}」")
            if not _back_home(hwnd, who, emit, blocks, size, stop):
                return False
            continue
        if not _window_open(joined):
            # 像素看着像窗口、但认不到窗口里的字：可能是别的界面，别硬按 ESC
            emit("error", f"{who}：画面上有窗口但认不出是什么，先手动关掉再跑")
            return False
        emit("log", f"{who}：画面上还开着窗口，先收掉")
        if not _esc(hwnd, who, stop, emit, retries=retries):
            return False
    return not _state(hwnd)[0]


def _try_lifts(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    keywords: tuple[str, ...],
    cx: float,
    tag_top: float,
    tag_h: float,
    size: tuple[int, int],
) -> tuple[locate.Block, tuple[int, int]] | None:
    """在 (cx, tag_top) 这个「名字牌」上反复试右键，直到菜单弹出来。"""
    lift_hint = routecache.sell_lift()
    lifts: list[float] = [lift_hint] if lift_hint > 0 else []
    lifts += [k for k in NPC_LIFTS if abs(k - lift_hint) > 0.05]

    for lift in lifts:
        # 名字牌在脚边，往上抬 lift 个牌高才是 NPC 身上
        ok, how = mouse.click(hwnd, size[0], size[1], cx, tag_top - tag_h * lift,
                              "right", restore=False)
        if not ok:
            emit("error", f"{who}：{how}")
            return None
        mouse.park(hwnd)
        emit("log", f"{who}：{how}（往上抬 {lift:g} 个名字牌高），等菜单")
        if stop.wait(0.7):
            return None
        line, found_size = _find_line(hwnd, keywords, stop)
        if line is not None:
            if abs(lift - lift_hint) > 0.05:
                routecache.set_sell_lift(lift)
                emit("log", f"{who}：记住了这个点法（抬 {lift:g} 个牌高），下次直接点")
            emit("log", f"{who}：菜单已弹出")
            return line, found_size
        emit("log", f"{who}：没弹菜单，往上/往下挪一点再点一次")
    return None


def _open_menu(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    keywords: tuple[str, ...],
) -> tuple[locate.Block, tuple[int, int]] | None:
    """右键道具货郎，直到菜单弹出来；返回要点的那一行。"""
    emit("action", f"{who}：在画面里找「{NPC_NAME}」")
    mouse.park(hwnd)
    block, size = locate.find(
        hwnd, NPC_NAME, NPC_ROI, timeout=8.0, interval=0.5,
        prefer="bottom", prefer_exact=True, stop=stop,
    )
    cw, ch = size
    if block is not None:
        emit("log", f"{who}：找到 {block}，右键点它")
        # 记下名字牌的位置（比例）：下次它被别的玩家挡住时照着点
        routecache.set_sell_tag(
            (block.cx / cw, block.top / ch, max(6, block.height) / ch)
        )
        found = _try_lifts(
            hwnd, who, stop, emit, keywords,
            block.cx, block.top, block.height, (cw, ch),
        )
        if found is not None:
            return found
        _dump(hwnd, who, emit, f"右键「{NPC_NAME}」几次都没弹出菜单")
        return None

    # 名字牌没认出来：多半是被别的玩家 / 怪物挡住了（这个游戏里人挤人是常态）。
    # 站在同一个位置时 NPC 就在那儿，按上次记下的位置盲点一次，成不成看菜单。
    tag = routecache.sell_tag()
    if tag is None:
        _dump(hwnd, who, emit, f"画面里没找到「{NPC_NAME}」的名字牌")
        return None
    cw, ch, _ = _shot(hwnd)
    rx, ry, rh = tag
    emit(
        "log",
        f"{who}：名字牌没认出来（可能被挡住了），按记住的位置"
        f"({int(rx * cw)}, {int(ry * ch)}) 点一次",
    )
    found = _try_lifts(
        hwnd, who, stop, emit, keywords, rx * cw, ry * ch, rh * ch, (cw, ch),
    )
    if found is not None:
        return found
    _dump(hwnd, who, emit, f"「{NPC_NAME}」既认不出来、按记住的位置也点不开菜单")
    return None


def _wait_shop(hwnd: int, stop: threading.Event, timeout: float = 10.0) -> bool:
    """等摊位窗口出来（确认那一下真的点中了）。像素判断，几十毫秒一次。"""
    deadline = time.monotonic() + max(1.0, timeout)
    while True:
        if stop.is_set():
            return False
        if _state(hwnd)[1]:
            return True
        if time.monotonic() >= deadline:
            return False
        stop.wait(0.25)


def _stay_put(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    anchor: tuple[int, int] | None,
) -> bool:
    """卖之前确认角色还站在 NPC 附近。

    实测角色会被队长带着走 / 被怪推着走 —— 自动售卖这一阵子人可能已经飘到
    几十格外，NPC 就出画面了。所以每一趟开卖前读一眼坐标（150 毫秒），
    偏得多了先走回来。`anchor` 由「顺路卖垃圾」从路线的 walk 目标传进来，
    单独点「卖垃圾」时没有这个值，就跳过这一步。
    """
    if not anchor:
        return True
    cur = walk.read_coords(hwnd, expect_map=MAP_NAME, tries=3)
    if cur is None:
        return True   # 读不到坐标就照常往下走，别把流程卡死
    ax, ay = int(anchor[0]), int(anchor[1])
    if abs(cur[0] - ax) <= DRIFT_LIMIT:
        return True
    emit("log", f"{who}：角色飘到 ({cur[0]}, {cur[1]}) 了，先走回 ({ax}, {ay}) 再卖")
    arrived = walk.walk_to(
        hwnd, (ax, ay), stop, emit,
        tolerance=6, timeout=60.0, speed=routecache.walk_speed(13.0),
        expect_map=MAP_NAME,
    )
    if walk.last_speed() >= 3.0:
        routecache.set_walk_speed(walk.last_speed())
    if not arrived:
        emit("error", f"{who}：走不回 ({ax}, {ay})，卖垃圾先停下")
    return arrived


def _round(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    ui_wait: float,
    keywords: tuple[str, ...],
    expect_confirm: bool,
    anchor: tuple[int, int] | None = None,
) -> bool:
    """右键 NPC → 点菜单里的那一行 →（要的话）点二次确认。"""
    if not _stay_put(hwnd, who, stop, emit, anchor):
        return False
    found = _open_menu(hwnd, who, stop, emit, keywords)
    if found is None:
        return False
    line, (cw, ch) = found

    emit("action", f"{who}：点「{line.text}」")
    ok, how = mouse.click(hwnd, cw, ch, line.cx, line.cy, "left", restore=False)
    if not ok:
        emit("error", f"{who}：{how}")
        return False
    mouse.park(hwnd)
    if stop.wait(ui_wait):
        return False

    if expect_confirm:
        confirm, size = _find_confirm(hwnd, stop)
        if confirm is None:
            # 背包里一件装备都没有时，游戏可能根本不弹确认框 —— 这不算失败
            emit(
                "log",
                f"{who}：点了「{line.text}」没等到二次确认框"
                f"（背包里可能已经没有装备了），这一趟跳过",
            )
            return True
        cw, ch = size
        emit("log", f"{who}：确认框 {confirm}，点「确定」")
        ok, how = mouse.click(
            hwnd, cw, ch, _confirm_x(confirm), confirm.cy, "left", restore=False,
        )
        if not ok:
            emit("error", f"{who}：{how}")
            return False
        mouse.park(hwnd)
        emit("action", f"{who}：已点确定，开始自动卖装备")
        if stop.wait(1.2):
            return False

    # 摊位窗口得真的出来，不然这一步等于没做
    if _wait_shop(hwnd, stop, timeout=8.0):
        emit("log", f"{who}：摊位窗口已打开")
        return True
    joined, _, _ = _read(hwnd)
    if any(locate.normalize(k) in joined for k in keywords):
        _dump(hwnd, who, emit, f"点完「{line.text}」菜单还开着，这一下没点上")
        return False
    # 菜单收了但没看到摊位：这一步的点击是生效的，只是没窗口可关，
    # 后面按 ESC 那一步会自己发现「没有窗口」并跳过，不会误开系统菜单。
    emit(
        "log",
        f"{who}：点完「{line.text}」没看到摊位窗口，但菜单已经收了，继续往下走",
    )
    return True


def _toggle_others(
    hwnd: int, who: str, stop: threading.Event, emit: Emit, hide: bool
) -> bool:
    """按一下 V：藏起 / 放出别的角色。返回这一下有没有真的按进去。"""
    emit("action", f"{who}：按 {HIDE_KEY} {'隐藏别的角色' if hide else '恢复显示别的角色'}")
    ok, how = keypress.send_key(hwnd, HIDE_KEY)
    if not ok:
        emit("error", f"{who}：{how}")
        return False
    if "窗口消息" in how:
        emit("log", f"{who}：{HIDE_KEY} 没真正送进游戏（{how}），先把角色挡着也得卖")
        return False
    stop.wait(0.5)
    return True


def _cast(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    key: str,
    label: str,
    wait: float = SKILL_WAIT,
) -> bool:
    """放一次技能 / 吃一颗药（仙体 Q、莲花咒 F、吃蜘蛛药 W 就靠它）。

    这是「顺带加一口」，不是关键动作：按不进去（窗口没前台 / 键名写错 / 游戏
    正好在过场）只记一句提示就继续卖，**不会**因此把整条流程掐死。键名写成空
    字符串表示这一步不按，直接返回 True。
    """
    name = str(key or "").strip()
    if not name:
        return True
    shown = keypress.describe_key(name)
    emit("action", f"{who}：按 {shown} {label}")
    ok, how = keypress.send_key(hwnd, name)
    if not ok:
        emit("log", f"{who}：{label}没按成（{how}），跳过继续卖")
        return False
    if "窗口消息" in how:
        emit("log", f"{who}：{shown} 没真正送进游戏（{how}），先继续")
        return False
    return not stop.wait(max(0.0, wait))


def _release_others(hwnd: int, who: str, emit: Emit) -> None:
    """收尾时把「隐藏别的角色」还原。

    画面上还开着窗口时按键可能被窗口吃掉，所以先确认画面上是干净的；
    实在按不进去就留一句提示，让人自己按一下。
    """
    try:
        if _state(hwnd)[0]:
            emit("log", f"{who}：还有窗口开着，先不还原角色显示（自己按一下 {HIDE_KEY}）")
            return
        if not _toggle_others(hwnd, who, threading.Event(), emit, hide=False):
            emit("log", f"{who}：没能自动还原角色显示，需要的话自己按一下 {HIDE_KEY}")
    except Exception:  # noqa: BLE001
        pass


def _chat_text(cw: int, ch: int, data: bytes) -> tuple[str, str]:
    """从一帧画面里读聊天框**最新几行**，返回（归一后的拼接文本, 原文）。

    只取最下面 `CHAT_TAIL_LINES` 行：完成提示是刚刷出来的新消息，总在底部；
    上一趟 / 上一轮留下的同款提示早被顶上去了，取全部行会误判成这次完成。
    抽成纯函数是为了能拿一帧现成的截图离线验证，不用真的开游戏。

    两处提速（v1.30.0）：

    1. **画面没变就不重认**。轮询里大多数时候聊天框是静止的（没新消息），
       整帧像素一字节都没变，那上一次认出来的结果就是这次的结果 —— 直接命中
       缓存，整轮 OCR 都不用做。
    2. **像素找行 + 逐行纯识别**。聊天框是等距横排文字，不需要版面检测；
       实测同一帧「检测+识别 2631ms」对「找行后逐行识别 1114ms」，
       且认出来的字一致。找不到行时退回原来的整段识别，不影响正确性。
    """
    if not cw:
        return "", ""
    digest = hash(data)
    hit = _CHAT_MEMO.get(digest)
    if hit is not None:
        return hit

    text, raw = _chat_read(cw, ch, data)
    if len(_CHAT_MEMO) >= 8:      # 只在轮询里用，几帧的容量就够
        _CHAT_MEMO.clear()
    _CHAT_MEMO[digest] = (text, raw)
    return text, raw


def _chat_read(cw: int, ch: int, data: bytes) -> tuple[str, str]:
    """真正去认一帧：先走「像素找行」，不行再整段检测。"""
    blocks = None
    try:
        blocks = locate.ocr_text_lines(cw, ch, data, CHAT_ROI, CHAT_TAIL_LINES)
    except Exception:  # noqa: BLE001  快路径出任何问题都退回慢路径
        blocks = None
    if blocks is None:
        blocks = locate.ocr_blocks(cw, ch, data, CHAT_ROI)
        blocks = sorted(blocks, key=lambda b: (b.top, b.left))[-CHAT_TAIL_LINES:]
    text = " ".join(locate.normalize(b.text) for b in blocks)
    raw = " / ".join(b.text for b in blocks)
    return text, raw


def _chat_tail(hwnd: int) -> tuple[str, str]:
    cw, ch, data = _shot(hwnd)
    return _chat_text(cw, ch, data)


def _han(text: str) -> str:
    """只留中文和数字，剔掉冒号 / 感叹号 / 空格 / 全角标点。

    OCR 常把「系统：自动售卖装备完成！」认成「系统: 自动售卖装备完成! 」，
    字里还可能夹空格。把这些杂符去掉之后再比，就能做到用户要的
    「只要获取到售卖完成的字段就行，不需要完整匹配」。
    """
    return "".join(
        ch for ch in (text or "")
        if "\u4e00" <= ch <= "\u9fff" or ch.isdigit()
    )


def _done(text: str, marks: tuple[str, ...]) -> bool:
    """聊天框里**包含**本趟完成提示的字样就算完成，不做整行精确匹配。"""
    packed = _han(locate.normalize(text))
    return any(_han(mark) in packed for mark in marks)


def _wait_sell_done(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    seconds: float,
    every: float,
    marks: tuple[str, ...],
    label: str,
) -> bool:
    """等聊天框打出完成提示，看到就提前收工。

    `every` 是检查间隔（默认 10 秒）；`seconds` 只是**兜底上限** —— 聊天框一直
    认不到字时按老规矩等满，照常往下走，不把整条流程卡死。

    用户约定：只要当前这一帧的聊天框里认到本趟完成提示的**字样**就立刻收工，
    不做完整 / 精确匹配，也不再要求「文本必须和开跑前不同」。以前那道基线比较
    会把真完成卡住：聊天框留着上一轮的同款提示、本次新刷出的行又和旧行内容
    相同时，`text != baseline` 永远不成立，日志就会一直刷「还没等到完成提示」
    （明明括号里已经能看到「自动售卖装备完成!」）。基线现在只用来打一句提示。
    """
    if seconds <= 0:
        return True
    step_time = max(1.0, float(every))
    deadline = time.monotonic() + float(seconds)
    emit(
        "action",
        f"{who}：{label}，每 {step_time:.0f} 秒看一次聊天框等完成提示"
        f"（最多等 {_left(seconds)}）",
    )

    try:
        baseline, raw = _chat_tail(hwnd)
    except Exception:  # noqa: BLE001
        baseline, raw = "", ""
    if _done(baseline, marks):
        emit(
            "log",
            f"{who}：开跑前聊天框里已经有完成提示（{raw}），"
            "按约定只要认到本趟字样就直接进下一步",
        )

    while True:
        if stop.is_set():
            return False
        left = deadline - time.monotonic()
        step = min(step_time, max(0.0, left))
        if step > 0 and stop.wait(step):
            return False
        try:
            text, raw = _chat_tail(hwnd)
        except Exception:  # noqa: BLE001  抓图 / 前台偶发失败，下一轮再看
            text, raw = "", ""
        if _done(text, marks):
            emit("log", f"{who}：聊天框出现完成提示（{raw}），提前进入下一步")
            return True
        emit("log", f"{who}：{label}中，聊天框还没等到完成提示：{raw or '（没认到字）'}")
        if time.monotonic() >= deadline:
            emit(
                "log",
                f"{who}：{label}等满 {_left(seconds)} 也没认到完成提示，"
                "按兜底时间继续往下走",
            )
            return True


# ------------------------------------------------------------------ 主流程


def _skill_of(options: dict, name: str, fallback: str) -> str:
    """从 options 里取技能键：没配这一项才用 fallback，配成空字符串就是「不按」。"""
    if name not in options:
        return fallback
    value = options.get(name)
    if value is None:
        return fallback
    return str(value).strip()


def run(
    hwnd: int, who: str, stop: threading.Event, emit: Emit, options: dict
) -> bool:
    """跑完整的一条「卖垃圾」流程。返回是否全部走完。"""
    wait = max(0.0, float(options.get("sell_wait", 60.0) or 0.0))
    check = max(1.0, float(options.get("sell_check_every", CHECK_EVERY) or CHECK_EVERY))
    ui_wait = max(0.2, float(options.get("ui_wait", 0.7) or 0.7))
    try:
        retries = int(options.get("retries", 5) or 5)
    except (TypeError, ValueError):
        retries = 5
    retries = max(1, min(10, retries))
    anchor = options.get("anchor")
    if not (isinstance(anchor, (list, tuple)) and len(anchor) == 2):
        anchor = None
    else:
        try:
            anchor = (int(anchor[0]), int(anchor[1]))
        except (TypeError, ValueError):
            anchor = None

    # 三个技能键 + 上坐骑键（都能在 config.json 里改；空 = 不按）
    skill_junk = _skill_of(options, "skill_junk", SKILL_JUNK)
    skill_equip = _skill_of(options, "skill_equip", SKILL_EQUIP)
    skill_after = _skill_of(options, "skill_after", SKILL_AFTER)
    mount_key = _skill_of(options, "mount_key", MOUNT_KEY)

    hidden = False
    try:
        # 0. 清场：上一步留下的窗口会挡住 NPC
        if not _clear(hwnd, who, stop, emit, retries=retries):
            return False

        # 0.5 按 V 把别的角色藏起来 —— 人一多，道具货郎连名字牌都被挡住，
        # OCR 认不出来就没法右键。收尾时再按一次 V 还原（同一个键是开关，
        # 一进一出正好抵消，不会把你平时的显示习惯改掉）。
        hidden = _toggle_others(hwnd, who, stop, emit, hide=True)

        # 0.6 先放一次「仙体」（默认 Q），加好状态再卖蜘蛛垃圾
        _cast(hwnd, who, stop, emit, skill_junk, "仙体")

        # 1. 第一趟：挂完蜘蛛卖垃圾（聊天框出现「自动售卖完成！」就提前收工）
        if not _round(
            hwnd, who, stop, emit, ui_wait, SELL_LINES,
            expect_confirm=False, anchor=anchor,
        ):
            return False
        if not _wait_sell_done(
            hwnd, who, stop, emit, wait, check, JUNK_DONE, "挂蜘蛛卖垃圾"
        ):
            return False
        if not _esc(hwnd, who, stop, emit, retries=retries):
            return False

        # 1.5 再放一次「莲花咒」（默认 F），然后才点「卖掉背包里所有装备」
        _cast(hwnd, who, stop, emit, skill_equip, "莲花咒")

        # 2. 第二趟：卖掉背包里所有装备（这一下要过二次确认，等「自动售卖装备完成！」）
        if not _round(
            hwnd, who, stop, emit, ui_wait, JUNK_LINES,
            expect_confirm=True, anchor=anchor,
        ):
            return False
        if not _wait_sell_done(
            hwnd, who, stop, emit, wait, check, EQUIP_DONE, "自动卖装备"
        ):
            return False
        if not _esc(hwnd, who, stop, emit, retries=retries):
            return False

        # 2.5 两趟都完了：吃一颗蜘蛛药（默认 W）再离开这一步
        _cast(hwnd, who, stop, emit, skill_after, "蜘蛛药")

        # 2.6 先把「隐藏别的角色」还原（V），再上坐骑。
        #     用户约定顺序（2026-12-04）：吃蜘蛛药 → 还原 V → 按 D 上坐骑。
        #     V 是开关，正常路径下这里主动还原一次，finally 里那句就成了兜底
        #     （中途出错时才轮到它）。
        if hidden:
            _release_others(hwnd, who, emit)
            hidden = False

        # 2.7 上坐骑：后面石碑 / 进屋 / 跑楼层三段全是长距离走路，骑着跑省时间。
        #     按下这一下就往下走，不确认有没有真骑上 —— 游戏里的坐骑状态没有
        #     可靠的字可以认（坐骑名会飘在角色身上、还会被怪挡住），硬认反而
        #     容易误判成「没骑上」白等。真是没骑上，影响也只是后面几段走得慢点。
        _cast(hwnd, who, stop, emit, mount_key, "上坐骑", wait=MOUNT_WAIT)
    except RuntimeError as exc:
        emit("error", f"{who}：{exc}")
        return False
    except Exception as exc:  # noqa: BLE001
        emit("error", f"{who}：卖垃圾失败：{exc}")
        return False
    finally:
        if hidden:
            _release_others(hwnd, who, emit)

    emit("action", f"{who}：垃圾和装备都处理完了")
    return True


# ------------------------------------------------------------------ 后台线程


class SellRunner:
    """一次「卖垃圾」任务，跑在后台线程里，进度通过队列回传。"""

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
            target=self._run, name="sell-runner", daemon=True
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

    def _run(self) -> None:
        spot = mouse.cursor_pos()
        try:
            self._pipeline()
        except vision.DependencyMissing as exc:
            self._emit("error", str(exc))
        except Exception as exc:  # noqa: BLE001
            self._emit("error", f"卖垃圾失败：{exc}")
        finally:
            try:
                mouse.move_cursor(*spot)
            except Exception:  # noqa: BLE001
                pass
            self._emit("done", None)

    def _pipeline(self) -> None:
        opts = self._opts
        panel = gamewindow.panel_of(self._pid, self._targets_getter)
        if panel is None:
            self._emit("error", "这一行的草球伴侣已经不在运行了")
            return
        who = str(opts.get("who") or panel.name or f"PID {panel.pid}")
        if not panel.name:
            self._emit("error", f"{who}：读不到角色名，不知道哪个游戏窗口是它的")
            return
        if not automation.is_elevated():
            self._emit(
                "error",
                "权限不足：卖垃圾要点游戏画面里的鼠标，本程序必须和游戏一样以"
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

        ok = run(hwnd, who, self._stop, self._emit, opts)
        if ok:
            self._report_map(hwnd, who)

    def _report_map(self, hwnd: int, who: str) -> None:
        try:
            info = vision.read_map_info(hwnd)
        except Exception:  # noqa: BLE001
            return
        self._emit("arrived", (who, info))


__all__ = [
    "SellRunner", "run", "NPC_NAME", "NPC_ROI", "LINE_ROI", "CONFIRM_ROI",
]
