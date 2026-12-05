"""在游戏画面里「找字」。

回城传送这条链路要点的三个东西（土地公、菜单项、确认按钮）都在游戏自绘的
画面里，没有任何控件可以按。好在它们都有文字，OCR 能读出来，就当坐标用：

    「平顶山土地」  → NPC 名字牌，点它上方一点就是 NPC 本人
    「宝象国」      → 弹窗菜单里的目的地那一行
    「确定」        → 二次确认弹窗的按钮

OCR 一次要 0.5~1.5 秒，游戏也可能还没把弹窗画出来，所以 find() 是「截图 →
识别 → 没找到就等一下再来」的轮询，直到超时。
"""

from __future__ import annotations

import threading
import time
import unicodedata
from dataclasses import dataclass

from . import keypress, vision

# RapidOCR 的会话不是按线程隔离的，两个线程同时推理会互相踩，
# 这里串行化（读地图线程和传送线程可能同时跑）。
# 锁本体在 vision 里 —— 它自己的纯识别路径（_ocr_rapid）也要用同一把，
# 否则两把锁等于没锁。
_ocr_lock = vision.OCR_LOCK

# 抓图前必须保证窗口真的在最上面：
#   PrintWindow 对 DirectDraw 窗口在非前台时拿到的是全黑，
#   屏幕抓取在窗口被遮挡时拿到的是别人的画面。
# 所以只能「切到前台 + 屏幕抓取」，切不过去就直接报错，别去乱点。
FRONT_LOST = (
    "游戏窗口没在最上面（有窗口压着它，可能是本程序开了置顶）——"
    "为避免对着别人的画面乱点已停下"
)


@dataclass
class Block:
    """OCR 认出来的一块文字，坐标是「窗口截图」里的像素。"""

    text: str
    score: float
    left: int
    top: int
    right: int
    bottom: int

    @property
    def cx(self) -> int:
        return (self.left + self.right) // 2

    @property
    def cy(self) -> int:
        return (self.top + self.bottom) // 2

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    def __str__(self) -> str:
        return f"「{self.text}」({self.cx}, {self.cy})"


def normalize(text: str) -> str:
    """全角转半角、去掉所有空格 —— OCR 出来的「宝象国 （2 银」和原文要能对上。"""
    return unicodedata.normalize("NFKC", text or "").replace(" ", "")


def ocr_blocks(
    width: int,
    height: int,
    data: bytes,
    roi: tuple[float, float, float, float] | None = None,
) -> list[Block]:
    """对截图跑一次带版面检测的 OCR，返回所有文字块。

    roi 是相对整幅画面的比例范围 (x0, y0, x1, y1)，用来裁掉聊天栏、快捷栏
    这些无关区域：既快一些，也少些误匹配。
    """
    engine = vision._rapid_engine()
    if engine is None:
        raise vision.DependencyMissing(
            "缺少 OCR 组件，请运行：pip install -r requirements.txt"
        )

    import cv2
    import numpy as np

    # CreateDIBSection 给的是 BGRA，从上到下
    arr = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 4)[:, :, :3]
    ox = oy = 0
    if roi:
        x0, y0, x1, y1 = roi
        px0 = max(0, min(width - 1, int(width * x0)))
        py0 = max(0, min(height - 1, int(height * y0)))
        px1 = max(px0 + 2, min(width, int(width * x1)))
        py1 = max(py0 + 2, min(height, int(height * y1)))
        arr = arr[py0:py1, px0:px1]
        ox, oy = px0, py0

    gray = cv2.cvtColor(np.ascontiguousarray(arr), cv2.COLOR_BGR2GRAY)
    with _ocr_lock:
        # det_limit_side_len 默认 736，这台机器上五开游戏时单次要 2~7 秒；
        # 压到 448 后明显快一些，14px 的游戏字还认得出来。
        # use_cls=False：游戏文字全是横排，跳过方向分类那一遍推理。
        result, _ = engine(gray, det_limit_side_len=448, use_cls=False)

    blocks: list[Block] = []
    for item in result or []:
        try:
            box, text, score = item[0], item[1], item[2]
            xs = [float(point[0]) for point in box]
            ys = [float(point[1]) for point in box]
        except (TypeError, ValueError, IndexError):
            continue
        blocks.append(
            Block(
                text=str(text),
                score=float(score),
                left=int(min(xs)) + ox,
                top=int(min(ys)) + oy,
                right=int(max(xs)) + ox,
                bottom=int(max(ys)) + oy,
            )
        )
    return blocks


def _matches(text: str, key: str, exact: bool, exclude: tuple[str, ...]) -> bool:
    if not text:
        return False
    if any(word and word in text for word in exclude):
        return False
    if exact:
        # 「确定」按钮 vs 正文里那句「确定要传送吗」
        if text == key:
            return True
        # 按钮文字认多了一点（「确定」→「确定 」「确定一」）
        if text.startswith(key) and len(text) - len(key) <= 1:
            return True
        # 按钮字被花纹吃掉一截，只认出第一个字（「确定」→「确」）。
        # 二次确认弹窗里黄色按钮就是这么被认的，不放宽就永远点不到。
        if key.startswith(text) and len(key) - len(text) <= 1:
            return True
        return False
    return key in text


def pick(
    blocks: list[Block],
    keyword: str,
    exact: bool = False,
    exclude: tuple[str, ...] = (),
    prefer: str = "top",
    prefer_exact: bool = False,
) -> Block | None:
    """从识别结果里挑出目标那一块。

    多个命中时 `prefer="top"` 取最靠上的、`"bottom"` 取最靠下的。找土地公要用
    bottom：弹窗标题也叫「平顶山土地」，它在上面，地面上的名字牌在下面。

    `prefer_exact=True` 时先找「整块文字就是关键词」的，有就只用它们，没有再退回
    包含匹配。找 NPC 必须这样：弹窗开着时画面里有整句「我是宝象国土地，我可以
    送你到想去的地方。」，包含匹配会把它当成名字牌，右键就点到了对话框上。
    """
    key = normalize(keyword)
    if not key:
        return None
    words = tuple(normalize(e) for e in exclude)
    hits: list[Block] = []
    if prefer_exact:
        hits = [
            b for b in blocks
            if normalize(b.text) == key
            and not any(word and word in normalize(b.text) for word in words)
        ]
    if not hits:
        hits = [
            b for b in blocks
            if _matches(normalize(b.text), key, exact, words)
        ]
    if not hits:
        return None
    if prefer == "bottom":
        return max(hits, key=lambda b: (b.top, -b.score))
    return min(hits, key=lambda b: (b.top, -b.score))


def find(
    hwnd: int,
    keyword: str,
    roi: tuple[float, float, float, float] | None = None,
    timeout: float = 6.0,
    interval: float = 0.45,
    exact: bool = False,
    exclude: tuple[str, ...] = (),
    prefer: str = "top",
    prefer_exact: bool = False,
    ensure_front: bool = True,
    stop: threading.Event | None = None,
) -> tuple[Block | None, tuple[int, int]]:
    """在窗口画面里反复找这块文字。

    返回 (命中的文字块, (截图宽, 截图高))。没找到时文字块是 None，截图尺寸
    仍是最后一次成功抓到的（用来判断是不是窗口没了）。
    """
    deadline = time.monotonic() + max(0.5, timeout)
    size = (0, 0)
    # 画面一个像素都没变时，上一次认出来的结果就是不认的正确答案 —— 直接复用，
    # 省掉一整次检测+识别（全幅 2.5~3.5 秒）。等弹窗时这一步最值钱。
    seen: int | None = None
    blocks: list[Block] = []
    while True:
        if stop is not None and stop.is_set():
            return None, size
        if ensure_front:
            if not keypress.force_foreground(hwnd):
                raise RuntimeError(FRONT_LOST)
            # 有焦点 ≠ 看得见：带「总在最前」属性的窗口照样盖在游戏上面，
            # 这时截图抓到的是别人的画面，认出来的字也是别人的，必须停下。
            # 另外草球伴侣平时把游戏窗口隐藏着，隐藏窗口也可能「有前台」，
            # 先 ShowWindow 把它显出来再看一次。
            if not keypress.on_top_of_screen(hwnd):
                vision.restore_window(hwnd)
                time.sleep(0.25)
                if not keypress.on_top_of_screen(hwnd):
                    raise RuntimeError(FRONT_LOST)
                time.sleep(0.1)  # 刚把窗口叫到前台，画面还没合成完
        try:
            cw, ch, data = vision.capture_for_text(hwnd)
            size = (cw, ch)
        except Exception:  # noqa: BLE001
            cw, ch, data = 0, 0, b""
        if cw:
            digest = hash(data)
            if digest != seen:
                seen = digest
                blocks = ocr_blocks(cw, ch, data, roi)
            block = pick(
                blocks, keyword, exact, exclude, prefer, prefer_exact,
            )
            if block is not None:
                return block, size
        if time.monotonic() >= deadline:
            return None, size
        time.sleep(max(0.15, interval))


# ---------------------------------------------------------------- 只认几行字

# 聊天框那种「一行行等距横排」的界面不需要版面检测：
# 实测 556x156 的聊天区，检测 1832ms、纯识别 79ms —— 检测占了整次 OCR 的七成。
# 所以先用像素把文字行切出来，再逐行「纯识别」，只要检测那一步的三分之一。
WARM_R, WARM_G = 150, 130      # 黄字：红高、绿中、蓝低
WHITE = 210                    # 白字：三个通道都很亮
LINE_MIN_H = 7                 # 行高不足这么多像素的当噪点（那条「一」）
LINE_GAP = 2                   # 上下相隔几行以内算同一行


def _ink_mask(arr):
    """亮且暖的像素（聊天框里黄字/白字都算），返回 bool 数组。"""
    import numpy as np

    b = arr[:, :, 0].astype(np.int16)
    g = arr[:, :, 1].astype(np.int16)
    r = arr[:, :, 2].astype(np.int16)
    warm = (r > WARM_R) & (g > WARM_G) & (b < 140) & (r - b > 50)
    white = (r > WHITE) & (g > WHITE) & (b > 200)
    return np.asarray(warm | white)


def ocr_text_lines(
    width: int,
    height: int,
    data: bytes,
    roi: tuple[float, float, float, float],
    max_lines: int = 3,
) -> list[Block] | None:
    """只读 roi 里**最下面几行横排文字**（不做版面检测）。

    返回 None 表示「像素没找到像文字的行」—— 这时调用方该退回 `ocr_blocks`
    老老实实检测一遍，避免因为配色判断失手而漏读。
    """
    engine = vision._rapid_engine()
    if engine is None:
        return None

    import cv2
    import numpy as np

    arr = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 4)[:, :, :3]
    x0, y0, x1, y1 = roi
    px0 = max(0, min(width - 1, int(width * x0)))
    py0 = max(0, min(height - 1, int(height * y0)))
    px1 = max(px0 + 2, min(width, int(width * x1)))
    py1 = max(py0 + 2, min(height, int(height * y1)))
    crop = np.ascontiguousarray(arr[py0:py1, px0:px1])
    ch, cw = crop.shape[:2]
    if cw < 8 or ch < 8:
        return None

    ink = _ink_mask(crop)
    # 只拿左半边判行：右边是立绘和滚动条，颜色也暖，会把整片都算成字
    rows = np.where(ink[:, : int(cw * 0.55)].sum(axis=1) >= 6)[0]
    if rows.size == 0:
        return None

    bands: list[tuple[int, int]] = []
    start = prev = int(rows[0])
    for value in rows[1:]:
        value = int(value)
        if value - prev > LINE_GAP:
            bands.append((start, prev))
            start = value
        prev = value
    bands.append((start, prev))
    bands = [(a, b) for a, b in bands if b - a >= LINE_MIN_H][-max(0, max_lines):]
    if not bands:
        return None

    crops = [crop[max(0, a - 3): min(ch, b + 4), :] for a, b in bands]
    with _ocr_lock:
        result, _ = engine.text_rec(crops)

    blocks: list[Block] = []
    for (a, _b), item in zip(bands, result or []):
        text = str(item[0]) if isinstance(item, (list, tuple)) and item else ""
        if not text.strip():
            continue
        blocks.append(
            Block(
                text=text,
                score=float(item[1]) if len(item) > 1 else 0.0,
                left=px0,
                top=py0 + a,
                right=px1,
                bottom=py0 + _b,
            )
        )
    return blocks or None


def describe(blocks: list[Block], limit: int = 12) -> str:
    """把识别结果拼成一行，出错时打进日志方便定位问题。"""
    if not blocks:
        return "（画面里没认出任何文字）"
    texts = [b.text for b in sorted(blocks, key=lambda b: (b.top, b.left))][:limit]
    return " / ".join(texts)
