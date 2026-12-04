"""记住「上一次这几个点在哪」，下次照着点。

每次用 OCR 走通一段传送，就把三个实际点击位置按画面比例记下来：

    平顶山土地|宝象国 → npc(0.503, 0.512)  menu(0.500, 0.590)  confirm(0.500, 0.548)

下次直接照着点，再用 detect 的像素校验确认点中了没有——两步都不用 OCR，
一段传送从 13 秒降到 2 秒左右。

存比例而不是像素：窗口挪位置、拖动大小之后照样能用。窗口尺寸变化超过 2%
就当作缓存失效，退回 OCR 重新学一遍（毕竟连对话框位置都可能跟着变）。
"""

from __future__ import annotations

import json
import os

from . import config

CACHE_FILENAME = "route_cache.json"
VERSION = 1
SIZE_TOLERANCE = 0.02   # 画面尺寸变化超过 2% 就不信缓存了
POINT_KEYS = ("npc", "menu", "confirm")

_data: dict | None = None


def cache_path() -> str:
    return os.path.join(config.project_root(), CACHE_FILENAME)


def leg_key(npc: str, target: str) -> str:
    return f"{npc}|{target}"


def _blank() -> dict:
    return {
        "version": VERSION, "walk_speed": 0.0, "sell_lift": 0.0,
        "sell_tag": [], "legs": {},
    }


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
                if isinstance(raw.get("legs"), dict):
                    data["legs"] = raw["legs"]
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


def _size_ok(cached: object, size: tuple[int, int]) -> bool:
    if not isinstance(cached, (list, tuple)) or len(cached) != 2:
        return False
    try:
        cw, ch = float(cached[0]), float(cached[1])
    except (TypeError, ValueError):
        return False
    if cw <= 0 or ch <= 0:
        return False
    w, h = size
    return (
        abs(w - cw) / cw <= SIZE_TOLERANCE
        and abs(h - ch) / ch <= SIZE_TOLERANCE
    )


def points(npc: str, target: str, size: tuple[int, int]) -> dict[str, tuple[float, float]] | None:
    """取出这一段缓存的三个点击点（比例坐标）；没有或尺寸对不上就返回 None。"""
    entry = _load()["legs"].get(leg_key(npc, target))
    if not isinstance(entry, dict):
        return None
    if not _size_ok(entry.get("size"), size):
        return None
    raw = entry.get("points")
    if not isinstance(raw, dict):
        return None
    result: dict[str, tuple[float, float]] = {}
    for name in POINT_KEYS:
        pair = raw.get(name)
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return None
        try:
            rx, ry = float(pair[0]), float(pair[1])
        except (TypeError, ValueError):
            return None
        if not (0.0 < rx < 1.0 and 0.0 < ry < 1.0):
            return None
        result[name] = (rx, ry)
    return result


def remember(
    npc: str,
    target: str,
    size: tuple[int, int],
    points_: dict[str, tuple[float, float]],
) -> bool:
    """记下这一段的位置（比例坐标）。"""
    data = _load()
    key = leg_key(npc, target)
    old = data["legs"].get(key)
    hits = 1
    if isinstance(old, dict):
        try:
            hits = int(old.get("hits") or 0) + 1
        except (TypeError, ValueError):
            hits = 1
    data["legs"][key] = {
        "size": [int(size[0]), int(size[1])],
        "points": {k: [round(v[0], 4), round(v[1], 4)] for k, v in points_.items()},
        "hits": hits,
    }
    return save()


def hits(npc: str, target: str) -> int:
    entry = _load()["legs"].get(leg_key(npc, target))
    if isinstance(entry, dict):
        try:
            return int(entry.get("hits") or 0)
        except (TypeError, ValueError):
            return 0
    return 0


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


def forget() -> None:
    """清空缓存（换分辨率、换角色之后想重新学一遍时用）。"""
    global _data
    _data = _blank()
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
    "points", "remember", "hits", "forget",
    "walk_speed", "set_walk_speed", "sell_lift", "set_sell_lift",
    "sell_tag", "set_sell_tag",
    "leg_key", "cache_path",
]
