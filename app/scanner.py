"""基于 Win32 API 的进程枚举（纯标准库 ctypes，无需 psutil）。

只依赖 Windows 系统自身的 kernel32 / psapi，速度快（单次快照通常在 10ms 以内），
可以精确拿到进程名、PID、线程数、内存占用、启动时间与可执行文件完整路径。
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes as w
from dataclasses import dataclass, field


# ---------------------------------------------------------------- Win32 常量

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MAX_PATH = 260
FILETIME_EPOCH_OFFSET = 11644473600  # 1601-01-01 → 1970-01-01 的秒数


# ---------------------------------------------------------------- 结构体定义


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", w.DWORD),
        ("cntUsage", w.DWORD),
        ("th32ProcessID", w.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", w.DWORD),
        ("cntThreads", w.DWORD),
        ("th32ParentProcessID", w.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", w.DWORD),
        ("szExeFile", w.WCHAR * MAX_PATH),
    ]


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", w.DWORD),
        ("PageFaultCount", w.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


# ---------------------------------------------------------------- API 绑定

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_psapi = ctypes.WinDLL("psapi", use_last_error=True)

_kernel32.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
_kernel32.CreateToolhelp32Snapshot.restype = w.HANDLE

_kernel32.Process32FirstW.argtypes = [w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_kernel32.Process32FirstW.restype = w.BOOL

_kernel32.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_kernel32.Process32NextW.restype = w.BOOL

_kernel32.CloseHandle.argtypes = [w.HANDLE]
_kernel32.CloseHandle.restype = w.BOOL

_kernel32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
_kernel32.OpenProcess.restype = w.HANDLE

_kernel32.QueryFullProcessImageNameW.argtypes = [
    w.HANDLE,
    w.DWORD,
    w.LPWSTR,
    ctypes.POINTER(w.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = w.BOOL

_kernel32.GetProcessTimes.argtypes = [
    w.HANDLE,
    ctypes.POINTER(w.FILETIME),
    ctypes.POINTER(w.FILETIME),
    ctypes.POINTER(w.FILETIME),
    ctypes.POINTER(w.FILETIME),
]
_kernel32.GetProcessTimes.restype = w.BOOL

_psapi.GetProcessMemoryInfo.argtypes = [
    w.HANDLE,
    ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
    w.DWORD,
]
_psapi.GetProcessMemoryInfo.restype = w.BOOL

_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


# ---------------------------------------------------------------- 数据模型


@dataclass
class ProcessInfo:
    """一个正在运行的同名进程的详细信息。"""

    pid: int
    name: str
    threads: int = 0
    memory_mb: float = 0.0
    created_ts: float | None = None
    path: str = ""
    details_ok: bool = True  # 是否有权限读取详细信息
    character: str = ""      # 角色名（由 automation 层从面板里读出来）


@dataclass
class ScanResult:
    """一次扫描的结果。"""

    targets: list[ProcessInfo] = field(default_factory=list)
    total_processes: int = 0
    elapsed_ms: float = 0.0

    @property
    def count(self) -> int:
        return len(self.targets)


# ---------------------------------------------------------------- 内部工具


def _basenames(required: int = 32768) -> tuple[ctypes.Array, ctypes.c_uint32]:
    return ctypes.create_unicode_buffer(required), w.DWORD(required)


def _filetime_to_ts(ft: w.FILETIME) -> float | None:
    value = (ft.dwHighDateTime << 32) | ft.dwLowDateTime
    if not value:
        return None
    return value / 10_000_000 - FILETIME_EPOCH_OFFSET


def _process_details(pid: int) -> tuple[str, float, float | None]:
    """读取单个进程的路径、内存、启动时间；无权限时返回空值而非抛异常。"""
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return "", 0.0, None
    try:
        buf, size = _basenames()
        path = ""
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            path = buf.value

        mem = PROCESS_MEMORY_COUNTERS()
        mem.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        memory_mb = 0.0
        if _psapi.GetProcessMemoryInfo(handle, ctypes.byref(mem), mem.cb):
            memory_mb = mem.WorkingSetSize / (1024 * 1024)

        created, exited, kernel_t, user_t = (
            w.FILETIME(),
            w.FILETIME(),
            w.FILETIME(),
            w.FILETIME(),
        )
        created_ts = None
        if _kernel32.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel_t),
            ctypes.byref(user_t),
        ):
            created_ts = _filetime_to_ts(created)

        return path, round(memory_mb, 1), created_ts
    except OSError:
        return "", 0.0, None
    finally:
        _kernel32.CloseHandle(handle)


# ---------------------------------------------------------------- 对外接口


def iter_processes() -> list[tuple[int, str, int]]:
    """枚举全部进程，返回 [(pid, exe 文件名, 线程数), ...]。"""
    snapshot = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == _INVALID_HANDLE_VALUE:
        raise OSError(ctypes.get_last_error(), "创建进程快照失败")

    rows: list[tuple[int, str, int]] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            rows.append(
                (int(entry.th32ProcessID), entry.szExeFile, int(entry.cntThreads))
            )
            ok = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snapshot)
    return rows


def normalize(name: str) -> str:
    """统一进程名比较口径：去空白、去路径、转小写、补 .exe。"""
    name = (name or "").strip().strip('"').replace("/", "\\")
    if "\\" in name:
        name = name.rsplit("\\", 1)[-1]
    name = name.lower()
    if name and not name.endswith(".exe"):
        name += ".exe"
    return name


def match_name(process_name: str, target: str, mode: str = "exact") -> bool:
    """判断进程名是否命中目标名。mode 支持 exact / contains。"""
    proc = normalize(process_name)
    aim = normalize(target)
    if not aim:
        return False
    if mode == "contains":
        stem = aim[:-4] if aim.endswith(".exe") else aim
        return stem in proc
    return proc == aim


def scan(targets: list[str], mode: str = "exact") -> ScanResult:
    """扫描并返回目标进程的完整信息。"""
    import time

    started = time.perf_counter()
    all_rows = iter_processes()

    hit: list[ProcessInfo] = []
    for pid, name, threads in all_rows:
        if pid == 0:
            continue
        if any(match_name(name, t, mode) for t in targets):
            path, memory_mb, created_ts = _process_details(pid)
            hit.append(
                ProcessInfo(
                    pid=pid,
                    name=name,
                    threads=threads,
                    memory_mb=memory_mb,
                    created_ts=created_ts,
                    path=path,
                    details_ok=bool(path),
                )
            )

    hit.sort(key=lambda p: p.created_ts or 0)
    elapsed = (time.perf_counter() - started) * 1000
    return ScanResult(
        targets=hit, total_processes=len(all_rows), elapsed_ms=round(elapsed, 1)
    )


def search_candidates(keywords: list[str], limit: int = 200) -> list[tuple[int, str, str]]:
    """按关键字模糊搜索进程（用于帮用户核对真实进程名）。

    返回 [(pid, 进程名, 完整路径), ...]，不含系统空闲进程。
    """
    lowered = [k.lower() for k in keywords if k.strip()]
    found: list[tuple[int, str, str]] = []
    for pid, name, _threads in iter_processes():
        if pid == 0 or not name:
            continue
        if any(k in name.lower() for k in lowered):
            path, _mem, _ts = _process_details(pid)
            found.append((pid, name, path))
        if len(found) >= limit:
            break
    found.sort(key=lambda r: r[1].lower())
    return found


def exe_dir_of(path: str) -> str:
    return os.path.dirname(path) if path else ""
