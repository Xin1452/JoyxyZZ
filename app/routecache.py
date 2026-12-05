"""几次跑下来学到的常数，存起来下次直接用。

现在记三样，都是「试准一次、以后照抄」的量：

    walk_speed  按住方向键一秒走几格（第一次走完自动校准）
    sell_lift   右键「道具货郎」要往上抬几个名字牌高
    sell_tag    「道具货郎」名字牌的比例坐标（被别的玩家挡住时盲点用）

全部存成比例 / 与窗口尺寸无关的值，窗口挪位置、改大小都还能用。

v1.31.0 删掉了原来的「传送各段三个点击点」缓存（npc / menu / confirm）——
那套只服务「回城传送」，而那段已经整段下线了。
"""

from __future__ import annotations

import json
import os

from . import config

CACHE_FILENAME = "route_cache.json"
VERSION = 2

_data: dict | None = None


def cache_path() -> str:
    return os.path.join(config.project_root(), CACHE_FILENAME)


def _blank() -> dict:
    return {"version": VERSION, "walk_speed": 0.0, "sell_lift": 0.0, "sell_tag": []}


def _load() -> dict:
    global _data
    if _data is not None:
        return _data
    path = cache_path()
    data = _blank()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                for name in ("walk_speed", "sell_lift"):
                    try:
                        data[name] = float(raw.get(name) or 0.0)
                    except (TypeError, ValueError):
                        data[name] = 0.0
                tag = raw.get("sell_tag")
                if isinstance(tag, (list, tuple)) and len(tag) == 3:
                    try:
                        data["sell_tag"] = [float(v) for v in tag]
                    except (TypeError, ValueError):
                        data["sell_tag"] = []
        except (OSError, json.JSONDecodeError):
            data = _blank()
    _data = data
    return data


def save() -> bool:
    path = cache_path()
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(_load(), fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def walk_speed(default: float) -> float:
    """走位速度估计（坐标格 / 秒）。第一次走完会记下来。"""
    try:
        value = float(_load().get("walk_speed") or 0.0)
    except (TypeError, ValueError):
        value = 0.0
    return value if 5.0 <= value <= 40.0 else float(default)


def set_walk_speed(speed: float) -> None:
    if 5.0 <= speed <= 40.0:
        _load()["walk_speed"] = round(float(speed), 2)
        save()


def sell_lift(default: float = 0.0) -> float:
    """右键「道具货郎」时往上抬几个名字牌高（试准了记下来，下次一次点中）。"""
    try:
        value = float(_load().get("sell_lift") or 0.0)
    except (TypeError, ValueError):
        value = 0.0
    return value if 0.3 <= value <= 6.0 else float(default)


def sell_tag() -> tuple[float, float, float] | None:
    """「道具货郎」名字牌的位置（比例 x, 比例 top, 比例高）。

    名字牌偶尔会被别的玩家挡住、认不出来，这时按这个位置盲点一次。
    """
    tag = _load().get("sell_tag")
    if not isinstance(tag, (list, tuple)) or len(tag) != 3:
        return None
    try:
        x, y, h = (float(v) for v in tag)
    except (TypeError, ValueError):
        return None
    if not (0.0 < x < 1.0 and 0.0 < y < 1.0 and 0.005 < h < 0.2):
        return None
    return x, y, h


def set_sell_tag(tag: tuple[float, float, float]) -> None:
    x, y, h = tag
    if 0.0 < x < 1.0 and 0.0 < y < 1.0 and 0.005 < h < 0.2:
        _load()["sell_tag"] = [round(x, 4), round(y, 4), round(h, 4)]
        save()


def set_sell_lift(lift: float) -> None:
    if 0.3 <= lift <= 6.0:
        _load()["sell_lift"] = round(float(lift), 2)
        save()


__all__ = [
    "walk_speed", "set_walk_speed", "sell_lift", "set_sell_lift",
    "sell_tag", "set_sell_tag", "cache_path",
]
