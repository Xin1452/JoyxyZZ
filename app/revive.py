"""角色死亡后的复活支线：点「去与阎王谈判」→ 阎王殿 → 右键阎王 → 复活到主城。

以前第 ④ 步是「按 A 土地符回城」，但角色在蜘蛛洞六挂机时会被怪打死，躺着的
时候按 A 一点反应都没有 —— 人已经死了，走不动、也回不了城。游戏给的出口是死亡
提示框上的那颗按钮：

    呜哇！我要去和阎王谈判！     [使用免死金牌]   [去与阎王谈判]

点「去与阎王谈判」直接被送进阎王殿；右键阎王，点窗口里第一行「复活到主城」，
人就复活在主城（碗子山黄金塔）的土地公旁边（用户实测截图 2026-12-04）。
复活点本来就在卖垃圾的主城，所以不需要任何传送，走位到 `home_point` 就够了
—— 这也是 v1.29.0 干脆把整段「回城传送」换成「死亡回城」的原因。

**判断放宽一点**（用户约定 2026-12-04）：看到这个弹窗就说明人躺下了，不用抠得
多准 —— 认到「阎王谈判」「谈判」「免死金牌」任何一个都算死。原因是游戏的像素
字体经常把「阎」认成「间」（实测日志读出来是「鸣哇！我要去和间王谈判！」
「去与间王谈判」），按整句精确匹配会一直判成「活着」，于是流程照样按 A、照样
去按 A 回城、白跑一趟。所以下面所有比对都先过 `_norm`：全角转半角、去
空格，再把「阎 / 间」折成同一个字。

整个过程还是「截图 → OCR 认字 → 按字的位置点鼠标」，不写死坐标；唯一的一次
像素判断只用来省掉「肯定没死」时的 OCR（这台机器上一次 OCR 要 6~7 秒）。
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from . import detect, locate, mouse, vision, walk

Emit = Callable[[str, object], None]

# ---------------------------------------------------------------- 死亡提示框
# 「阎王谈判」在正文和按钮上都有；认错字时靠「谈判」「免死金牌」兜底
# （「免死金牌」那颗按钮只有死了才出现，最不容易误判）。
DEATH_KEY = "阎王谈判"
DEATH_MARKERS = (DEATH_KEY, "谈判", "免死金牌")
# 要点的按钮以「去与」开头；另一颗「使用免死金牌」点了没用，挑候选时排掉
DEATH_BUTTON_HEAD = "去与"
DEATH_BUTTON_SKIP = ("免死金牌", "使用")

# OCR 常认错的字：左边是字库里的，右边是它认出来的样子
_CONFUSABLE = str.maketrans({"阎": "间"})

# 提示框在画面中部（实测窗口 800x600：x 0.22~0.73、y 0.41~0.65）。
# 下边界卡在 0.66：再往下就是左下角聊天框，里面可能留着上一次的「阎王谈判」字样。
DEATH_ROI = (0.08, 0.28, 0.94, 0.66)

# 便宜的前置判断：死亡提示框是一大块亮蓝面板。这块矩形整个落在提示框内部，
# 实测「躺着」0.36、「阎王殿 / 碗子山 / 洞里」都 ≤0.04，一眼就能分开。
# 判错只会多花一次 OCR，不会点错东西。
DEATH_PANEL = (0.30, 0.42, 0.68, 0.56)
DEATH_PANEL_ON = 0.12

# ---------------------------------------------------------------- 阎王殿
# 名字牌贴在阎王脚边，能点的是上面那一块身体；倍数 × 牌高，逐个试
YAMA_NAME = "阎王"
# 上边界 0.12：右上角地图栏（y≈0.09）里那块字也叫「阎王殿」，实测会被认成
# 「间王股（116,20）」，压在 ROI 里纯属干扰，抬上来就干净了。
# 下边界 0.86：再往下是左下角聊天框，那里面也可能蹦出带「王」的字。
YAMA_ROI = (0.04, 0.12, 0.99, 0.86)
YAMA_LIFTS = (2.0, 3.0, 1.2)

# 「阎」这个字用像素字体画出来，OCR 基本认不对（实测 2026-12-05：名字牌上的
# 「阎王」被认成 **「图王」**，地图上的「阎王殿」被认成「间王股」）。所以不能
# 只认「阎王」两个字，得放宽成「以王结尾的 2~3 个字」（用户建议）——
# 「阎王 / 间王 / 图王 / 阁王」都能进来。
YAMA_TAIL = "王"
YAMA_MIN_SCORE = 0.5
# 这些词里含「王」但不是阎王，宽松匹配时排掉（防「龙王」「王子」之类）
YAMA_NOT = ("无常", "殿", "朝", "国", "府", "子", "爷", "龙王")

# 阎王殿里最好认的标志（用户建议 2026-12-05）：黑无常 / 白无常 那两块橙底
# 名字牌实测 score = 1.00，一万次都认得出来，拿它判断「人已经站进阎王殿了」，
# 比认「阎王」靠谱得多。找不到阎王时靠它把错误说清楚：是没进门，还是字认错。
HALL_MARKERS = ("黑无常", "白无常", "阎王殿")

# 名字牌彻底认不出来时的最后一档：拿「白无常」当参照点，按实测偏移推算阎王
# 身上该点哪儿（白无常 → 阎王 ≈ 右 0.36 屏、下 0.44 屏，2026-12-05 实测）。
# 只剩黑无常认得出时也能凑：它比白无常靠左 77px（≈0.12 屏），横坐标补回来再推。
GUARD_ANCHOR = "白无常"
GUARD_MATE = "黑无常"
GUARD_GAP = 0.12
YAMA_FROM_GUARD = (0.36, 0.44)

# 右键阎王之后那个窗口（实测 x 0.33~0.76、y 0.32~0.78），第一行就是「复活到主城」
REVIVE_LINE = "复活到主城"
REVIVE_MARKERS = ("复活到主城", "复活到", "主城")
REVIVE_SKIP = ("花费", "金币", "原地")   # 「花费11金币原地复活」是另一行，点错要花钱
DIALOG_ROI = (0.22, 0.22, 0.86, 0.84)

CONFIRM_KEY = "确定"
CONFIRM_EXCLUDE = ("复活", "花费", "主城", "吗")

REVIVE_WAIT = 5.0      # 点完「复活到主城」等场景加载（秒）
CLICK_WAIT = 1.0       # 点完「去与阎王谈判」等传送（秒）
MAP_TRIES = 4          # 复活后读地图最多试几次
OCR_TRIES = 2          # 死亡判断最多认几遍（第一遍可能画面还没画完）


# ---------------------------------------------------------------- 小工具


def _norm(text: str) -> str:
    """认字结果归一化：全角转半角、去空格，再把「阎 / 间」当成同一个字。"""
    return locate.normalize(text).translate(_CONFUSABLE)


def _fresh(hwnd: int) -> tuple[int, int, bytes]:
    """抓一帧干净画面：先把窗口真正弄到最前，再把光标挪开（会压住字）。"""
    if not walk.ensure_front(hwnd):
        raise RuntimeError(locate.FRONT_LOST)
    mouse.park(hwnd)
    time.sleep(0.08)
    return vision.capture_for_text(hwnd)


def _blocks(hwnd: int, roi: tuple[float, float, float, float]):
    """抓一帧 + 在这块范围里认一遍字，返回 (文字块列表, 截图尺寸)。"""
    cw, ch, data = _fresh(hwnd)
    return locate.ocr_blocks(cw, ch, data, roi), (cw, ch)


def _has_death(blocks: list[locate.Block]) -> bool:
    """画面里有死亡提示框的任何字样。"""
    for block in blocks:
        text = _norm(block.text)
        if any(locate.similar(text, _norm(m)) for m in DEATH_MARKERS):
            return True
    return False


def _death_candidates(blocks: list[locate.Block]) -> list[locate.Block]:
    """死亡提示框里能点的候选，按「最可能是那颗按钮」排好序。

    按钮那一行以「去与」开头（正文是「呜哇！我要去和阎王谈判！」）；认不出来时
    就用位置：按钮永远在正文下面。排好序之后，第一次点不上还能换下一个候选。
    「使用免死金牌」那颗按钮排掉 —— 点它什么也不会发生。
    """
    hits: list[locate.Block] = []
    for block in blocks:
        text = _norm(block.text)
        if not any(locate.similar(text, _norm(m)) for m in DEATH_MARKERS):
            continue
        if any(word in text for word in DEATH_BUTTON_SKIP):
            continue
        hits.append(block)
    hits.sort(key=lambda b: (
        0 if _norm(b.text).startswith(DEATH_BUTTON_HEAD) else 1,
        -b.top,
    ))
    return hits


def _panel_on(hwnd: int) -> bool | None:
    """死亡提示框那块区域有没有亮面板；抓不到画面时返回 None。"""
    try:
        cw, ch, data = _fresh(hwnd)
    except Exception:  # noqa: BLE001
        return None
    return detect.panel_ratio(cw, ch, data, DEATH_PANEL) >= DEATH_PANEL_ON


# ---------------------------------------------------------------- 对外两步


def looks_dead(hwnd: int) -> str:
    """轻量探一次「是不是躺下了」，返回一句人能看懂的原因（活着/判不了返回空串）。

    给「读不到坐标」这种失败收尾用：实测（2026-12-05）石碑那段连挂 5 次，
    真因是角色半路死了 —— 死亡遮罩把整个画面压暗，右上角地图栏一起糊掉，
    `read_coords` 只会一直说「读不到」。这条判断只做一次像素 + 一次 OCR，
    不到 1 秒，专门用来把「读不到」翻译成「角色死了」。
    """
    panel = _panel_on(hwnd)
    if panel is False:
        return ""
    if panel is None:
        return ""
    try:
        blocks, _ = _blocks(hwnd, DEATH_ROI)
    except Exception:  # noqa: BLE001
        return ""
    if _has_death(blocks):
        return f"画面上有死亡提示框（{locate.describe(blocks, limit=4)}）"
    return ""


def probe_death(
    hwnd: int, who: str, stop: threading.Event, emit: Emit,
) -> bool:
    """画面上有没有死亡提示 —— 有就说明角色躺着，得走复活支线。

    先做一次几乎免费的像素判断：中间那块连亮面板都没有就直接判「没死」，
    正常一趟流程不用为这一步多花 6~7 秒的 OCR。
    """
    if stop.is_set():
        return False
    panel = _panel_on(hwnd)
    if panel is False:
        return False
    if panel is None:
        emit("log", f"{who}：抓不到画面，先按「还活着」处理（下一轮再判）")
        return False

    blocks: list[locate.Block] = []
    for attempt in range(1, OCR_TRIES + 1):
        try:
            blocks, _ = _blocks(hwnd, DEATH_ROI)
        except Exception as exc:  # noqa: BLE001
            emit("log", f"{who}：{exc}，先按「还活着」处理（下一轮再判）")
            return False
        if _has_death(blocks):
            emit(
                "log",
                f"{who}：画面里有死亡提示框（{locate.describe(blocks, limit=6)}），"
                "角色是躺着的，改走复活支线",
            )
            return True
        if attempt < OCR_TRIES and stop.wait(0.4):
            return False
    emit(
        "log",
        f"{who}：中间那块有弹窗，但认出来不是死亡提示"
        f"（{locate.describe(blocks, limit=6)}），按活着处理",
    )
    return False


def run(
    hwnd: int,
    who: str,
    stop: threading.Event,
    emit: Emit,
    retries: int = 3,
) -> vision.MapInfo | None:
    """从「躺着」走到「复活在主城」。

    成功时返回落地后的地图信息（deathreturn 用它记日志、并带着它走位）；
    失败时返回 None，并且已经发过 error 让上层重试这一段。
    """
    tries = max(1, min(5, int(retries or 1)))

    # 1. 点「去与阎王谈判」→ 直接被送进阎王殿
    emit("action", f"{who}：角色死了，点死亡提示框上的「去与阎王谈判」去阎王殿复活")
    if not _leave_death_dialog(hwnd, who, stop, emit, tries):
        return None
    if stop.wait(CLICK_WAIT):
        return None
    # 万一游戏还要一次「确定」（用户实测没有，但点错了不能白等）
    _click_confirm_if_any(hwnd, who, stop, emit, timeout=1.5)

    # 2. 阎王殿：右键阎王，等他把窗口打开（窗口里第一行就是「复活到主城」）
    got = _open_yama_window(hwnd, who, stop, emit)
    if got is None:
        return None
    line, (cw, ch) = got

    # 3. 点第一行「复活到主城」
    emit("action", f"{who}：点「{line.text}」复活到主城")
    ok, how = mouse.click(hwnd, cw, ch, line.cx, line.cy, "left", restore=False)
    if not ok:
        emit("error", f"{who}：{how}")
        return None
    mouse.park(hwnd)
    if stop.wait(0.6):
        return None
    _click_confirm_if_any(hwnd, who, stop, emit, timeout=2.0)

    # 4. 等场景加载完，读一眼落点（哪张地图、什么坐标）
    if stop.wait(REVIVE_WAIT):
        return None
    info = _landing(hwnd)
    if info is None:
        emit(
            "error",
            f"{who}：复活后没读到右上角地图栏，不知道落在哪（下一轮会重新判断）",
        )
        return None
    emit("action", f"{who}：已复活，现在在 {info}")
    return info


# ---------------------------------------------------------------- 内部步骤


def _button_beside_death_guard(blocks: list[locate.Block]):
    """「使用免死金牌」右边紧挨着就是「去与阎王谈判」：字认不出来时按位置点。

    两颗按钮同一行、等宽，所以从左边那颗的右边缘再往右走半颗按钮，就落在右边
    那颗的中间偏左，点得着。
    """
    for block in blocks:
        if locate.similar(_norm(block.text), "免死金牌"):
            return block.right + max(8.0, block.width * 0.45), float(block.cy)
    return None


def _leave_death_dialog(
    hwnd: int, who: str, stop: threading.Event, emit: Emit, tries: int,
) -> bool:
    """点掉死亡提示框上的「去与阎王谈判」，点完确认提示框真的没了。"""
    tried: set[tuple[int, int]] = set()
    for attempt in range(1, tries + 1):
        try:
            blocks, (cw, ch) = _blocks(hwnd, DEATH_ROI)
        except Exception as exc:  # noqa: BLE001
            emit("error", f"{who}：{exc}")
            return False

        candidates = [
            b for b in _death_candidates(blocks)
            if (b.cx, b.cy) not in tried
        ]
        if candidates:
            button = candidates[0]
            point = (float(button.cx), float(button.cy))
            note = str(button)
        else:
            # 字实在认不出来时退一步：按「免死金牌」右边那颗按钮的位置点
            point = _button_beside_death_guard(blocks)
            note = "「免死金牌」右边那颗按钮（字没认出来，按位置点）"
            if point is None:
                emit(
                    "error",
                    f"{who}：没找到「去与阎王谈判」按钮。当前画面认到的是："
                    f"{locate.describe(blocks)}",
                )
                return False
            if (int(point[0]), int(point[1])) in tried:
                emit("error", f"{who}：死亡提示框点了 {attempt - 1} 次都还开着")
                return False
        tried.add((int(point[0]), int(point[1])))

        emit("log", f"{who}：点 {note}（第 {attempt}/{tries} 次）")
        ok, how = mouse.click(
            hwnd, cw, ch, point[0], point[1], "left", restore=False,
        )
        if not ok:
            emit("error", f"{who}：{how}")
            return False
        # 光标压在按钮上会把字挡住，挪开再去确认
        mouse.park(hwnd)
        if stop.wait(CLICK_WAIT):
            return False
        if _death_gone(hwnd):
            return True
        emit("log", f"{who}：死亡提示框还开着，说明没点中，再点一次")
    emit("error", f"{who}：点了 {tries} 次「去与阎王谈判」，死亡提示框都还在")
    return False


def _death_gone(hwnd: int) -> bool:
    """死亡提示框收掉了没有。"""
    panel = _panel_on(hwnd)
    if panel is False:
        return True
    try:
        blocks, _ = _blocks(hwnd, DEATH_ROI)
    except Exception:  # noqa: BLE001
        return False
    return not _has_death(blocks)


def _click_confirm_if_any(
    hwnd: int, who: str, stop: threading.Event, emit: Emit, timeout: float = 2.0,
) -> bool:
    """画面上要是冒出二次确认框就点「确定」。

    这里的每一步理论上都是「点完就走」，但点错了、或者游戏版本多问一句，会挂着
    一个「确定」不放，后面的流程就会一直对着弹窗点空。超时时间给得短：正常情况
    下本来就没有这个框。
    """
    confirm, size = locate.find(
        hwnd, CONFIRM_KEY, DIALOG_ROI, timeout=timeout, interval=0.4,
        exact=True, exclude=CONFIRM_EXCLUDE, stop=stop,
    )
    if confirm is None:
        return False
    cw, ch = size
    emit("log", f"{who}：还要点一次「确定」{confirm}")
    ok, how = mouse.click(hwnd, cw, ch, confirm.cx, confirm.cy, "left", restore=False)
    if not ok:
        emit("error", f"{who}：{how}")
        return False
    mouse.park(hwnd)
    stop.wait(0.5)
    return True


def _is_yama(block: locate.Block, cw: int = 0, ch: int = 0) -> bool:
    """这块文字像不像阎王的名字牌。

    实测（2026-12-05，真机截图）：「阎王」两个字被 OCR 认成 **「图王」**，
    所以判断放宽成——**以「王」结尾的 2~3 个字**都算（「阎王 / 图王 / 阁王」）。
    地图名「阎王殿」是三个字但结尾是「殿」，不会误命中。

    再挡一层：左下角聊天框（x 很左、y 很下）里出现带「王」的字一律不算，
    那块区域是刷屏的地方，不是名字牌。
    """
    text = _norm(block.text)
    if not text or len(text) > 3:
        return False
    if any(word in text for word in YAMA_NOT):
        return False
    if cw and ch and block.cx < cw * 0.30 and block.top > ch * 0.70:
        return False          # 聊天框那片
    if locate.similar(text, _norm(YAMA_NAME)):
        return True
    return text.endswith(YAMA_TAIL) and block.score >= YAMA_MIN_SCORE


def _best_yama(hits: list[locate.Block]) -> locate.Block:
    """从几个候选里挑最像阎王的：先把「正好认出阎王」的排在前面，
    其次取**最靠下**的那块（名字牌在脚边，比窗口标题 / 墙上匾额都低）。"""
    want = _norm(YAMA_NAME)
    return max(hits, key=lambda b: (
        1 if locate.similar(_norm(b.text), want) else 0,
        b.top,
        -b.score,
    ))


def _hall_marks(blocks: list[locate.Block]) -> list[str]:
    """画面里认到了哪些阎王殿的标志物（黑无常 / 白无常 / 阎王殿）。"""
    found: list[str] = []
    for block in blocks:
        text = _norm(block.text)
        for marker in HALL_MARKERS:
            if locate.similar(text, _norm(marker)):
                if marker not in found:
                    found.append(marker)
                break
    return found


def _find_yama(
    hwnd: int, stop: threading.Event, timeout: float = 12.0, interval: float = 0.5,
):
    """找阎王的名字牌。

    返回 (名字牌 | None, 截图尺寸, 最后一帧认到的所有文字块) —— 最后一项是给
    报错用的：找不到的时候得让人看见「到底认到了什么」，否则只能瞎猜。

    timeout 给到 12 秒是因为点完「去与阎王谈判」到人真正站进阎王殿有一段过场，
    太早 OCR 只是对着还在加载的画面白认字。
    """
    deadline = time.monotonic() + max(0.5, timeout)
    size = (0, 0)
    last: list[locate.Block] = []
    while True:
        try:
            blocks, size = _blocks(hwnd, YAMA_ROI)
        except Exception:  # noqa: BLE001
            blocks = []
        last = blocks
        cw, ch = size
        hits = [b for b in blocks if _is_yama(b, cw, ch)]
        if hits:
            return _best_yama(hits), size, blocks
        if time.monotonic() >= deadline or stop.is_set():
            return None, size, last
        time.sleep(max(0.2, interval))


def _find_revive_line(
    hwnd: int, stop: threading.Event, timeout: float = 4.5, interval: float = 0.5,
):
    """在阎王的窗口里找第一行「复活到主城」（取最靠上的那一行）。"""
    deadline = time.monotonic() + max(0.5, timeout)
    size = (0, 0)
    while True:
        try:
            blocks, size = _blocks(hwnd, DIALOG_ROI)
        except Exception:  # noqa: BLE001
            blocks = []
        hits = [
            b for b in blocks
            if any(locate.similar(_norm(b.text), _norm(m)) for m in REVIVE_MARKERS)
            and not any(word in b.text for word in REVIVE_SKIP)
        ]
        if hits:
            return min(hits, key=lambda b: (b.top, -b.score)), size
        if time.monotonic() >= deadline or stop.is_set():
            return None, size
        time.sleep(max(0.2, interval))


def _open_yama_window(
    hwnd: int, who: str, stop: threading.Event, emit: Emit,
):
    """右键阎王，直到窗口弹出来；返回 (第一行文字块, 截图尺寸)。"""
    seen: list[locate.Block] = []
    size = (0, 0)
    missing = False
    for attempt, lift in enumerate(YAMA_LIFTS, 1):
        # 每次都重新找一遍名字牌：上一次要是点空了，角色会走到那个点上，
        # 画面跟着滚，沿用旧坐标就会点偏
        block, size, seen = _find_yama(
            hwnd, stop, timeout=12.0 if attempt == 1 else 6.0,
        )
        if block is None:
            # 名字牌彻底认不出来：不再傻等，改用黑白无常当锚点推一次（见下）
            _report_no_yama(who, emit, seen)
            missing = True
            break
        cw, ch = size
        # 名字牌贴在脚边，真正的可点区域在它上面
        px = block.cx
        py = block.top - block.height * lift
        if attempt == 1:
            emit("log", f"{who}：找到 {block}（分数 {block.score:.2f}），右键点它")
        ok, how = mouse.click(hwnd, cw, ch, px, py, "right", restore=False)
        if not ok:
            emit("error", f"{who}：{how}")
            return None
        mouse.park(hwnd)
        emit("log", f"{who}：{how}（名字牌上方 {lift:g} 倍牌高），等阎王开口")
        if stop.wait(0.8):
            return None
        line, size = _find_revive_line(hwnd, stop, timeout=4.5)
        if line is not None:
            emit("log", f"{who}：阎王的窗口开了，第一行是 {line}")
            return line, size
        emit("log", f"{who}：窗口没弹出来，换个位置再点一次")

    # 最后一档（用户建议 2026-12-05）：名字牌被角色 / 特效挡住时干脆认不出来，
    # 但黑无常 / 白无常那两块橙牌实测 score = 1.00，几乎不可能认错。它们和阎王
    # 都钉在同一个场景上，同一镜头里相对位置是固定的，所以拿白无常当锚点推。
    # 只有「压根没认出名字牌」才走这一档 —— 认出来了却点不开窗口时，推算点和
    # 刚才点的位置几乎重合，再点一次纯属白等。
    point = _yama_beside_guards(seen, size) if missing else None
    if point is not None:
        cw, ch = size
        emit(
            "log",
            f"{who}：改用黑白无常当参照点推算阎王的位置 ({int(point[0])}, {int(point[1])})，"
            "右键一次试试",
        )
        ok, how = mouse.click(
            hwnd, cw, ch, point[0], point[1], "right", restore=False,
        )
        if ok:
            mouse.park(hwnd)
            if stop.wait(0.9):
                return None
            line, size = _find_revive_line(hwnd, stop, timeout=4.5)
            if line is not None:
                emit("log", f"{who}：阎王的窗口开了（推算点也点中了），第一行是 {line}")
                return line, size
    emit("error", f"{who}：右键阎王之后没等到「{REVIVE_LINE}」那一行")
    return None


def _yama_beside_guards(
    seen: list[locate.Block], size: tuple[int, int],
) -> tuple[float, float] | None:
    """用「白无常」（或「黑无常」）的位置推算阎王身上该点哪儿。

    实测（2026-12-05 真机截图，638×510）：白无常名字牌在 (0.44, 0.20)，
    阎王身体的可点区域在 (0.80, 0.64)，两者差「右 0.36 屏、下 0.44 屏」。
    这张图是同一个镜头，画面滚动时两者一起移动，所以偏移不变。
    黑无常在那张图里比白无常靠左 77px（≈ 0.12 屏），所以拿它当锚点时横坐标
    再补上这一段。
    """
    cw, ch = size
    if not cw or not ch:
        return None
    anchor = _guard_anchor(seen)
    if anchor is None:
        return None
    block, (dx, dy) = anchor
    return (block.cx + cw * dx, block.cy + ch * dy)


def _guard_anchor(
    seen: list[locate.Block],
) -> tuple[locate.Block, tuple[float, float]] | None:
    """从画面里挑出当锚点的那个无常，返回 (它, 到阎王的偏移)。

    这里不能直接 `similar(白无常)`：「黑无常」和「白无常」只差中间一个字，
    模糊匹配两个都命中，而两块牌在画面上左右差 0.12 屏 —— 拿黑无常当白无常，
    推算点会整体左移，右键就落到阎王旁边的空地上了。所以先按颜色字分家：
    带「黑」的当黑无常，带「白」的才当白无常，白无常优先。
    """
    white: locate.Block | None = None
    black: locate.Block | None = None
    for block in seen:
        text = _norm(block.text)
        if "黑" in text:
            if black is None and locate.similar(text, _norm(GUARD_MATE)):
                black = block
        elif "白" in text:
            if white is None and locate.similar(text, _norm(GUARD_ANCHOR)):
                white = block
    if white is not None:
        return white, YAMA_FROM_GUARD
    if black is not None:
        return black, (YAMA_FROM_GUARD[0] + GUARD_GAP, YAMA_FROM_GUARD[1])
    return None


def _report_no_yama(who: str, emit: Emit, seen: list[locate.Block]) -> None:
    """没找到阎王时，把「到底认到了什么」写进日志。

    分成两种情况说清楚，省得下次又对着一句「没找到」瞎猜：
    - 认到了黑无常 / 白无常 / 阎王殿 → 人已经在殿里，是名字牌被认错了；
    - 什么都没认到 → 大概率还没从死亡界面传过来。

    这里故意只用 `log` 不用 `error`：后面还有一档「按白无常推算着点」的兜底，
    真正成败要等兜底跑完才知道 —— 提前报 error 会让 chain 把这一段判成失败，
    哪怕兜底点中了也白搭。
    """
    marks = _hall_marks(seen)
    detail = locate.describe(seen, limit=8) or "（一个字都没认到）"
    if marks:
        emit(
            "log",
            f"{who}：人已经在阎王殿了（认到{'、'.join(marks)}），"
            f"但没认出阎王的名字牌 —— 这一帧认到的字：{detail}",
        )
    else:
        emit(
            "log",
            f"{who}：没认出阎王的名字牌，也没看到黑无常 / 白无常，"
            f"可能还没传进来 —— 这一帧认到的字：{detail}",
        )


def _landing(hwnd: int) -> vision.MapInfo | None:
    """复活后读右上角地图栏（刚落地时画面可能还没画完，多试几次）。"""
    for attempt in range(MAP_TRIES):
        try:
            return vision.read_map_info(hwnd)
        except Exception:  # noqa: BLE001
            if attempt + 1 >= MAP_TRIES:
                return None
            time.sleep(0.8)
    return None


__all__ = ["probe_death", "run", "DEATH_KEY", "DEATH_ROI", "REVIVE_LINE"]
