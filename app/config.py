"""配置读写：目标进程名、匹配方式、刷新间隔。"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field, asdict

DEFAULT_TARGET = "草球伴侣大众版.exe"
CONFIG_FILENAME = "config.json"

ALLOWED_INTERVALS = (1, 2, 3, 5, 10)
MATCH_MODES = ("exact", "contains")
DEFAULT_KEY = "A"

# 轮询（定时自动跑一条龙）：默认 1 小时一次，界面上可以自己改
POLL_MIN = 1                 # 最少 1 分钟（调试时够用）
POLL_MAX = 1440              # 最多 24 小时
POLL_DEFAULT = 60            # 默认 60 分钟 = 1 小时

# 卖垃圾看左下角聊天框的间隔（用户约定 2026-12-05：界面上可改，两趟共用）
# 下限 2 秒：单次聊天框 OCR 实测约 3.3 秒，设得比这更小只会连轴转、白占 CPU。
SELL_CHECK_MIN = 2.0
SELL_CHECK_MAX = 60.0
SELL_CHECK_DEFAULT = 10.0

# 死亡回城（v1.29.0，用户约定 2026-12-05）：不再按土地符回城，改成
# 「按自杀键把角色弄死 → 等死亡弹窗 → 阎王殿复活到主城」。
DEATH_KEY_DEFAULT = "S"      # 自杀键，界面上可改
DEATH_TIMES = 3              # 一共按几次（用户实测 3 次必死）
DEATH_PRESS_WAIT = 3.0       # 每次之间隔几秒
DEATH_CHECK_MIN = 2.0
DEATH_CHECK_MAX = 60.0
DEATH_CHECK_DEFAULT = 5.0    # 每隔几秒看一次有没有死，界面上可改
DEATH_TIMEOUT = 120.0        # 最多等多久，超时就判这一步失败

# 「回城传送」这条链路要认的三处文字，换地图时按需改
DEFAULT_NPC = "平顶山土地"
DEFAULT_TRANSFER = "宝象国"

# 默认路线 = 连着做两段：先在平顶山找土地公去宝象国，
# 落地后再找宝象国土地去碗子山黄金塔。每段都是「右键 NPC → 点菜单某一项 → 确定」。
# 每段还能带一个 walk=[x, y]：这一段落地后按住方向键走到那个坐标。
DEFAULT_ROUTE: tuple[dict[str, object], ...] = (
    {"npc": "平顶山土地", "target": "宝象国"},
    {"npc": "宝象国土地", "target": "碗子山黄金塔", "walk": [114, 30]},
)


def project_root() -> str:
    """程序和它的配置文件所在的目录。

    打包成 exe 之后 `__file__` 落在 PyInstaller 的临时解包目录里（每次运行都
    不一样、退出就删），所以那时要改用 exe 自己所在的目录 —— 否则 config.json
    读的是包内那份只读副本，改完存不回去，zz.log 也会写进临时目录里找不到。
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass
class Config:
    target_names: list[str] = field(default_factory=lambda: [DEFAULT_TARGET])
    match_mode: str = "exact"          # exact（完全一致）/ contains（包含关键字）
    refresh_interval: int = 1          # 秒
    keep_on_top: bool = False          # 窗口置顶
    sort_desc: bool = False            # 角色名列倒序
    send_key: str = "A"                # 「发送按键」用的键，可改成 F1、SPACE 等
    npc_name: str = DEFAULT_NPC        # 回城点上的 NPC 名字（右键点它）
    transfer_target: str = DEFAULT_TRANSFER  # 弹窗菜单里要点的那一行
    # 传送路线：一段接一段地跑，第一段之前先按回城键
    route: list[dict[str, object]] = field(
        default_factory=lambda: [dict(x) for x in DEFAULT_ROUTE]
    )
    travel_wait: float = 3.0           # 按回城键后等多久再找 NPC（秒）
    # 死亡回城（v1.29.0）：点「显示」→ 点「停止」之后，先按自杀键把角色弄死，
    # 等死亡弹窗出现就走阎王殿复活到主城；**不再按土地符 A 回城**。
    death_key: str = DEATH_KEY_DEFAULT  # 自杀键，写空 = 不按（那就永远等不到死，别这么配）
    death_times: int = DEATH_TIMES      # 一共按几次
    death_press_wait: float = DEATH_PRESS_WAIT   # 每次之间隔几秒
    death_check_every: float = DEATH_CHECK_DEFAULT  # 每隔几秒看一次死没死
    death_timeout: float = DEATH_TIMEOUT           # 最多等多久（秒）
    ui_wait: float = 0.7               # 每次点击后等弹窗出来（秒）
    leg_wait: float = 3.5              # 上一段传送完、等场景加载好再做下一段（秒）
    # OCR 推理线程数（v1.30.0）。实测 1 线程慢一倍，2 线程已跑满收益，
    # 再多只是和正在五开的游戏抢核，所以默认 2。
    ocr_threads: int = 2
    # 走位（按住方向键到指定坐标）
    walk_tolerance: int = 6            # 坐标误差多少格内算到了（x 落在 65~120 都算对）
    walk_timeout: float = 90.0         # 一次走位最多花多久（秒）
    walk_wait: float = 2.5             # 传送完等多久再开始走（等场景加载完）
    walk_speed: float = 13.0           # 按住 1 秒走几格（第一次的估计，之后会自己校准）
    walk_fix_y: bool = False           # 是否也校正 y（默认只管横坐标，y 不要求精度）
    # 卖垃圾（到碗子山黄金塔之后找「道具货郎」清背包）
    sell_wait: float = 60.0            # 等「自动售卖完成」的兜底上限（秒），认到提示就提前走
    sell_check_every: float = SELL_CHECK_DEFAULT  # 每几秒看一次左下角聊天框（秒，两趟共用）
    auto_sell: bool = False            # 「回城传送」跑完后顺路把垃圾卖掉
    # 卖垃圾这条链路上顺手放的三个技能（用户约定 2026-12-04），键名都能改，
    # 写空字符串 = 这一步不按。
    sell_skill_junk: str = "Q"         # 点「挂完蜘蛛卖垃圾」之前放一次：仙体
    sell_skill_equip: str = "F"        # 点「卖掉背包里所有装备」之前放一次：莲花咒
    sell_skill_after: str = "W"        # 卖完装备、进下一步之前放一次：吃蜘蛛药
    # 卖完垃圾、把「隐藏别的角色」还原之后按一下：上坐骑（用户约定 2026-12-04）。
    # 后面几段都是长距离走路，骑着走能省时间；写空字符串 = 不上坐骑。
    sell_mount_key: str = "D"
    # 石碑（碗子山黄金塔：往裂缝里塞信纸，进「蜘蛛之屋」）
    # 石碑在画面上的位置（比例坐标）。右键只点这一个固定点，不做像素级扫描。
    stele_point: list[float] = field(default_factory=lambda: [0.208, 0.595])
    # 卖完垃圾之后、找石碑之前的强制前置走位：至少走到 (35,24)，且 x≤35 才开始找
    stele_entry: list[int] = field(default_factory=lambda: [35, 24])
    # 找石碑档位的起始站位：横坐标 0~30 范围内（默认 25），起点不会超过 stele_entry 的 x
    stele_walk: list[int] = field(default_factory=lambda: [25, 26])
    # 点不到石碑时，角色往左走这么多「横坐标单位」再试一档（不是像素）
    stele_nudge_units: int = 10
    stele_nudge_steps: int = 5         # 最多往左挪几档
    # 蜘蛛之屋（进屋后往右走 → 空格跳上平台）
    spider_walk: list[int] = field(default_factory=lambda: [56, 26])
    spider_tolerance: int = 4          # 横坐标 56±4 = 52~60（用户区间 50~62 往里收）
    spider_y: list[int] = field(default_factory=lambda: [27, 31])
    spider_jump: str = "SPACE"
    spider_portal: list[int] = field(default_factory=lambda: [73, 31])
    spider_portal_tolerance: int = 1   # 横坐标 73±1 = 72~74
    spider_up: str = "UP"
    # 蜘蛛洞六：跑到第几层（1 在最下面，5 在最上面）
    tower_target: int = 5
    # 到目标层之后往旁边挪多少格（2/4 层往右、3/5 层往左）
    tower_shift: int = 30
    # 容错：一条龙每个步骤失败后最多重试几次；段内收窗等动作也用这个次数
    retry_times: int = 5
    retry_wait: float = 2.0            # 段级重试之间等几秒（顺便让画面刷新）

    # 轮询：每隔多少分钟自动跑一次完整一条龙（按当时列表里选中的角色）
    poll_enabled: bool = False         # 默认关，点一下「轮询：关」才开
    poll_interval_min: int = POLL_DEFAULT   # 默认 60 分钟 = 1 小时

    # 抓图通道：默认 false = 先 PrintWindow（相机 A）不行再退回屏幕抓图（相机 B）。
    # 设成 true = 强制只用相机 A，屏幕关掉 / 锁屏时也照给（黑图也认），
    # 专门用来验证「熄屏后相机 A 还能不能拍到画面」
    grab_print_only: bool = False

    # ---------------- 校验与规整 ----------------

    def sanitize(self) -> "Config":
        names = [n.strip() for n in (self.target_names or []) if n and n.strip()]
        self.target_names = names or [DEFAULT_TARGET]
        if self.match_mode not in MATCH_MODES:
            self.match_mode = "exact"
        if self.refresh_interval not in ALLOWED_INTERVALS:
            self.refresh_interval = min(
                ALLOWED_INTERVALS, key=lambda v: abs(v - int(self.refresh_interval or 1))
            )
        key = str(self.send_key or "").strip()
        self.send_key = (key.upper() if len(key) == 1 else key) or DEFAULT_KEY
        self.npc_name = str(self.npc_name or "").strip() or DEFAULT_NPC
        self.transfer_target = (
            str(self.transfer_target or "").strip() or DEFAULT_TRANSFER
        )
        # 路线为空时退回「只用第一段」，老配置也能跑
        self.route = _clean_route(self.route) or [
            {"npc": self.npc_name, "target": self.transfer_target}
        ]
        self.route = _with_default_walks(self.route)
        self.travel_wait = _clamp(self.travel_wait, 0.5, 20.0, 3.0)
        self.ocr_threads = _int_range(self.ocr_threads, 1, 8, 2)
        self.ui_wait = _clamp(self.ui_wait, 0.2, 8.0, 0.7)
        self.leg_wait = _clamp(self.leg_wait, 1.0, 20.0, 3.5)
        try:
            self.walk_tolerance = int(self.walk_tolerance)
        except (TypeError, ValueError):
            self.walk_tolerance = 6
        self.walk_tolerance = max(0, min(10, self.walk_tolerance))
        self.walk_timeout = _clamp(self.walk_timeout, 5.0, 300.0, 90.0)
        self.walk_wait = _clamp(self.walk_wait, 0.5, 15.0, 2.5)
        self.walk_speed = _clamp(self.walk_speed, 3.0, 40.0, 13.0)
        self.sell_wait = _clamp(self.sell_wait, 5.0, 600.0, 60.0)
        self.sell_check_every = _clamp(
            self.sell_check_every, SELL_CHECK_MIN, SELL_CHECK_MAX, SELL_CHECK_DEFAULT
        )
        # 三个技能键：允许写成空（= 不按），其余按「单字母大写 / 具名键大写」规整
        self.sell_skill_junk = _skill_key(self.sell_skill_junk, "Q")
        self.sell_skill_equip = _skill_key(self.sell_skill_equip, "F")
        self.sell_skill_after = _skill_key(self.sell_skill_after, "W")
        self.sell_mount_key = _skill_key(self.sell_mount_key, "D")
        # 死亡回城：自杀键 + 按几次 / 隔几秒 / 查多勤 / 等多久
        self.death_key = _skill_key(self.death_key, DEATH_KEY_DEFAULT)
        try:
            self.death_times = int(self.death_times)
        except (TypeError, ValueError):
            self.death_times = DEATH_TIMES
        self.death_times = max(1, min(10, self.death_times))
        self.death_press_wait = _clamp(
            self.death_press_wait, 0.5, 15.0, DEATH_PRESS_WAIT
        )
        self.death_check_every = _clamp(
            self.death_check_every, DEATH_CHECK_MIN, DEATH_CHECK_MAX,
            DEATH_CHECK_DEFAULT,
        )
        self.death_timeout = _clamp(self.death_timeout, 10.0, 600.0, DEATH_TIMEOUT)
        self.stele_point = _point_pair(self.stele_point) or [0.208, 0.595]
        self.stele_entry = _walk_pair(self.stele_entry) or [35, 24]
        self.stele_walk = _walk_pair(self.stele_walk) or [25, 26]
        try:
            self.stele_nudge_units = int(self.stele_nudge_units)
        except (TypeError, ValueError):
            self.stele_nudge_units = 10
        self.stele_nudge_units = max(1, min(30, self.stele_nudge_units))
        try:
            self.stele_nudge_steps = int(self.stele_nudge_steps)
        except (TypeError, ValueError):
            self.stele_nudge_steps = 5
        self.stele_nudge_steps = max(0, min(10, self.stele_nudge_steps))
        self.spider_walk = _walk_pair(self.spider_walk) or [56, 26]
        try:
            self.spider_tolerance = int(self.spider_tolerance)
        except (TypeError, ValueError):
            self.spider_tolerance = 4
        self.spider_tolerance = max(0, min(30, self.spider_tolerance))
        self.spider_y = _walk_pair(self.spider_y) or [27, 31]
        self.spider_jump = (
            str(self.spider_jump or "").strip().upper() or "SPACE"
        )
        self.spider_portal = _walk_pair(self.spider_portal) or [73, 31]
        try:
            self.spider_portal_tolerance = int(self.spider_portal_tolerance)
        except (TypeError, ValueError):
            self.spider_portal_tolerance = 1
        self.spider_portal_tolerance = max(0, min(10, self.spider_portal_tolerance))
        self.spider_up = str(self.spider_up or "").strip().upper() or "UP"
        try:
            self.tower_target = int(self.tower_target)
        except (TypeError, ValueError):
            self.tower_target = 5
        self.tower_target = max(1, min(5, self.tower_target))
        try:
            self.tower_shift = int(self.tower_shift)
        except (TypeError, ValueError):
            self.tower_shift = 30
        self.tower_shift = max(0, min(80, self.tower_shift))
        try:
            self.retry_times = int(self.retry_times)
        except (TypeError, ValueError):
            self.retry_times = 5
        self.retry_times = max(1, min(10, self.retry_times))
        self.retry_wait = _clamp(self.retry_wait, 0.2, 15.0, 2.0)
        self.poll_enabled = bool(self.poll_enabled)
        try:
            self.poll_interval_min = int(self.poll_interval_min)
        except (TypeError, ValueError):
            self.poll_interval_min = POLL_DEFAULT
        self.poll_interval_min = max(POLL_MIN, min(POLL_MAX, self.poll_interval_min))
        self.grab_print_only = bool(self.grab_print_only)
        return self


def _point_pair(raw: object) -> list[float] | None:
    """把石碑的点击位置洗成 [x, y]（画面比例，0~1）；不合法就当没有。"""
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    try:
        x, y = float(raw[0]), float(raw[1])  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not (0.0 < x < 1.0 and 0.0 < y < 1.0):
        return None
    return [round(x, 4), round(y, 4)]


def _skill_key(raw: object, fallback: str) -> str:
    """规整技能键：单字母写大写（q→Q），具名键写大写（space→SPACE）。

    约定：**空字符串是合法的**，意思是「这一步不按」，所以不能像 send_key 那样
    回退到默认值；只有值本身读不出来（None / 非字符串）才用 fallback。
    """
    if raw is None:
        return fallback
    text = str(raw).strip()
    if not text:
        return ""
    return text.upper()


def _walk_pair(raw: object) -> list[int] | None:
    """把 walk 洗成 [x, y]；不是两个整数就当没有。"""
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    try:
        x, y = int(raw[0]), int(raw[1])  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not (0 <= x <= 9999 and 0 <= y <= 9999):
        return None
    return [x, y]


def _clean_route(raw: object) -> list[dict[str, object]]:
    """把外面传进来的 route 洗成 [{"npc":..., "target":..., "walk": [x, y]?}]。"""
    legs: list[dict[str, object]] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if not isinstance(item, dict):
                continue
            npc = str(item.get("npc") or "").strip()
            target = str(item.get("target") or "").strip()
            if not (npc and target):
                continue
            leg: dict[str, object] = {"npc": npc, "target": target}
            dest = _walk_pair(item.get("walk"))
            if dest:
                leg["walk"] = dest
            legs.append(leg)
    return legs


def _with_default_walks(legs: list[dict[str, object]]) -> list[dict[str, object]]:
    """老配置里没有 walk：对得上默认路线的那几段顺手补上，省得手改。"""
    known = {
        (str(item["npc"]), str(item["target"])): item.get("walk")
        for item in DEFAULT_ROUTE
    }
    for leg in legs:
        if "walk" in leg:
            continue
        dest = _walk_pair(known.get((str(leg["npc"]), str(leg["target"]))))
        if dest:
            leg["walk"] = dest
    return legs


def _clamp(value: object, low: float, high: float, fallback: float) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    if number != number:  # NaN
        return fallback
    return round(min(high, max(low, number)), 2)


def _int_range(value: object, low: int, high: int, fallback: int) -> int:
    """把配置里的整数夹到 [low, high]；解析不了就给 fallback。"""
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, number))


# ---------------------------------------------------------------- 读写


def config_path() -> str:
    return os.path.join(project_root(), CONFIG_FILENAME)


def load() -> Config:
    path = config_path()
    if not os.path.exists(path):
        cfg = Config().sanitize()
        save(cfg)
        return cfg
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return Config().sanitize()

    cfg = Config()
    if isinstance(data.get("target_names"), list):
        cfg.target_names = [str(x) for x in data["target_names"]]
    cfg.match_mode = str(data.get("match_mode", cfg.match_mode))
    try:
        cfg.refresh_interval = int(data.get("refresh_interval", cfg.refresh_interval))
    except (TypeError, ValueError):
        cfg.refresh_interval = 1
    cfg.keep_on_top = bool(data.get("keep_on_top", False))
    cfg.sort_desc = bool(data.get("sort_desc", False))
    cfg.send_key = str(data.get("send_key", cfg.send_key))
    cfg.npc_name = str(data.get("npc_name", cfg.npc_name))
    cfg.transfer_target = str(data.get("transfer_target", cfg.transfer_target))
    cfg.route = _route_from(data, cfg.npc_name, cfg.transfer_target)
    cfg.travel_wait = data.get("travel_wait", cfg.travel_wait)
    cfg.ocr_threads = data.get("ocr_threads", cfg.ocr_threads)
    cfg.ui_wait = data.get("ui_wait", cfg.ui_wait)
    cfg.leg_wait = data.get("leg_wait", cfg.leg_wait)
    cfg.walk_tolerance = data.get("walk_tolerance", cfg.walk_tolerance)
    cfg.walk_timeout = data.get("walk_timeout", cfg.walk_timeout)
    cfg.walk_wait = data.get("walk_wait", cfg.walk_wait)
    cfg.walk_speed = data.get("walk_speed", cfg.walk_speed)
    cfg.walk_fix_y = bool(data.get("walk_fix_y", cfg.walk_fix_y))
    cfg.sell_wait = data.get("sell_wait", cfg.sell_wait)
    cfg.sell_check_every = data.get("sell_check_every", cfg.sell_check_every)
    cfg.sell_skill_junk = data.get("sell_skill_junk", cfg.sell_skill_junk)
    cfg.sell_skill_equip = data.get("sell_skill_equip", cfg.sell_skill_equip)
    cfg.sell_skill_after = data.get("sell_skill_after", cfg.sell_skill_after)
    cfg.sell_mount_key = data.get("sell_mount_key", cfg.sell_mount_key)
    cfg.death_key = data.get("death_key", cfg.death_key)
    cfg.death_times = data.get("death_times", cfg.death_times)
    cfg.death_press_wait = data.get("death_press_wait", cfg.death_press_wait)
    cfg.death_check_every = data.get("death_check_every", cfg.death_check_every)
    cfg.death_timeout = data.get("death_timeout", cfg.death_timeout)
    cfg.auto_sell = bool(data.get("auto_sell", cfg.auto_sell))
    cfg.stele_point = data.get("stele_point", cfg.stele_point)
    cfg.stele_entry = data.get("stele_entry", cfg.stele_entry)
    cfg.stele_walk = data.get("stele_walk", cfg.stele_walk)
    # 旧版字段叫 stele_nudge_px（其实是鼠标像素），新版改成角色横坐标单位；
    # 老配置里只有旧键时沿用它的数值，升级不用手改。
    cfg.stele_nudge_units = data.get(
        "stele_nudge_units", data.get("stele_nudge_px", cfg.stele_nudge_units)
    )
    cfg.stele_nudge_steps = data.get("stele_nudge_steps", cfg.stele_nudge_steps)
    cfg.spider_walk = data.get("spider_walk", cfg.spider_walk)
    cfg.spider_tolerance = data.get("spider_tolerance", cfg.spider_tolerance)
    cfg.spider_y = data.get("spider_y", cfg.spider_y)
    cfg.spider_jump = str(data.get("spider_jump", cfg.spider_jump))
    cfg.spider_portal = data.get("spider_portal", cfg.spider_portal)
    cfg.spider_portal_tolerance = data.get(
        "spider_portal_tolerance", cfg.spider_portal_tolerance
    )
    cfg.spider_up = str(data.get("spider_up", cfg.spider_up))
    cfg.tower_target = data.get("tower_target", cfg.tower_target)
    cfg.tower_shift = data.get("tower_shift", cfg.tower_shift)
    cfg.retry_times = data.get("retry_times", cfg.retry_times)
    cfg.retry_wait = data.get("retry_wait", cfg.retry_wait)
    cfg.poll_enabled = bool(data.get("poll_enabled", cfg.poll_enabled))
    cfg.poll_interval_min = data.get(
        "poll_interval_min", cfg.poll_interval_min
    )
    cfg.grab_print_only = bool(data.get("grab_print_only", cfg.grab_print_only))
    cfg = cfg.sanitize()
    _apply_runtime(cfg)
    return cfg


def _apply_runtime(cfg: Config) -> None:
    """把只在内存里生效的设置推给对应模块（不落盘、也不回写配置）。

    目前只有 OCR 线程数：每个入口（界面 / 命令行）都会走 load()，在这里应用
    一次就够，省得每个入口各写一遍。import 放在函数里是为了避免 config 与
    vision 在模块级互相拖累。
    """
    try:
        from . import vision

        vision.set_ocr_threads(cfg.ocr_threads)
    except Exception:  # noqa: BLE001  OCR 组件缺失时也不该让读配置失败
        pass


def _route_from(data: dict, npc: str, target: str) -> list[dict[str, object]]:
    """读路线。

    老版 config.json 里只有 npc_name / transfer_target，没有 route：这时把它当作
    第一段，再把默认路线里剩下的段接上，升级后不用手动改配置。
    """
    legs = _clean_route(data.get("route"))
    if legs:
        return legs
    legs = [
        {
            "npc": str(npc or DEFAULT_NPC).strip() or DEFAULT_NPC,
            "target": str(target or DEFAULT_TRANSFER).strip() or DEFAULT_TRANSFER,
        }
    ]
    seen = {leg["npc"] for leg in legs}
    for leg in DEFAULT_ROUTE[1:]:
        if leg["npc"] not in seen:
            legs.append(dict(leg))
    return legs


def save(cfg: Config) -> bool:
    """原子写入，**保留 config.json 里本版本不认识的字段**。

    以前用 `asdict(cfg)` 全量覆写：只要有一个旧版窗口还开着，它在界面上改个
    开关就会把新版加进 config.json 的字段整个抹掉（v1.16、v1.17 各被抹过一次）。
    现在先读回现有内容再 update，手工加的 / 其它版本留下的键都不会丢。
    """
    cfg.sanitize()
    path = config_path()
    tmp = path + ".tmp"
    try:
        existing: dict = {}
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    existing = data
            except (OSError, json.JSONDecodeError):
                existing = {}
        # 已经废弃的键顺手清掉，免得老版本 / 手工配置留着误导人
        # chain_delay_* 是 v1.28.0 撤掉的「延迟开跑」，老配置里还留着会自动清掉
        for stale in ("stele_nudge_px", "chain_delay_enabled", "chain_delay_sec"):
            existing.pop(stale, None)
        existing.update(asdict(cfg))
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(existing, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except OSError:
        return False
