"""System, GPU, port, and terminal/process/log monitoring agent for Deepsiki.

Zero extra pip dependencies (uses Windows APIs via ctypes + nvidia-smi + netstat + tasklist)
and 0 GB VRAM. Supports both on-demand status queries and proactive SSE voice alerts when
a watched process finishes/fails, a watched log emits an error/completion line, or hardware
resources (GPU temp / VRAM / RAM) cross safety thresholds.
"""

from __future__ import annotations

import asyncio
import csv
import ctypes
import io
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Processes of interest when inspecting active terminal/dev workloads
_DEV_PROCESS_KEYWORDS = (
    "python", "node", "npm", "pnpm", "yarn", "bun", "deno",
    "cargo", "rustc", "go.exe", "java", "dotnet", "msbuild", "cmake", "ninja",
    "ffmpeg", "git", "gh.exe", "llama-server", "ollama",
    "powershell", "pwsh", "cmd.exe", "windowsterminal", "wt.exe", "conhost",
    "code.exe", "electron", "docker", "winget", "curl", "robocopy",
)

# Terminal window class/process hints for Win32 EnumWindows
_TERMINAL_WINDOW_PROCS = {
    "windowsterminal.exe", "wt.exe", "powershell.exe", "pwsh.exe",
    "cmd.exe", "mintty.exe", "alacritty.exe", "wezterm-gui.exe", "code.exe",
}

_LOG_ERROR_RE = re.compile(
    r"(?:\b(?:ERROR|CRITICAL|FATAL|FAILED|Traceback|Exception|SyntaxError|"
    r"ModuleNotFoundError|ImportError|NameError|TypeError|ValueError|"
    r"RuntimeError|AssertionError|ConnectionRefusedError|OOM|CUDA error|panic:)\b|"
    r"ERR_[A-Z0-9_]+|ExitCode\s*[:=]\s*[1-9])",
    re.IGNORECASE,
)

_LOG_DONE_RE = re.compile(
    r"(?:\b(?:BUILD SUCCEEDED|Successfully built|Compiled successfully|"
    r"ALL TESTS PASSED|tests passed|Deployment complete|Download complete)\b|"
    r"Done in \d|Finished (?:dev|release|building))",
    re.IGNORECASE,
)

_PRIORITY_DEV_PORTS = {
    3000, 3001, 4000, 4173, 5000, 5173, 5432, 6379, 8000, 8080, 8081,
    8443, 8888, 9000, 9222, 9223, 11434, 48920,
}


def _run_hidden(cmd: list[str], timeout: float = 4.0) -> str:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        raw = proc.stdout or b""
        for enc in ("utf-8", "cp949", "mbcs"):
            try:
                return raw.decode(enc)
            except Exception:
                continue
        return raw.decode("utf-8", errors="ignore")
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# 1. Hardware Telemetry: GPU (nvidia-smi), RAM & CPU (Win32 ctypes), Ports
# ---------------------------------------------------------------------------
def get_gpu_stats() -> Optional[dict[str, Any]]:
    """Query NVIDIA GPU VRAM, temperature, and utilization via nvidia-smi."""
    out = _run_hidden(
        [
            "nvidia-smi",
            "--query-gpu=name,memory.used,memory.total,temperature.gpu,utilization.gpu",
            "--format=csv,noheader,nounits",
        ],
        timeout=3.5,
    ).strip()
    if not out:
        return None
    first_line = out.splitlines()[0]
    parts = [p.strip() for p in first_line.split(",")]
    if len(parts) < 5:
        return None
    try:
        used_mb = int(float(parts[1]))
        total_mb = max(1, int(float(parts[2])))
        temp_c = int(float(parts[3]))
        util_pct = int(float(parts[4]))
        return {
            "name": parts[0],
            "vram_used_mb": used_mb,
            "vram_total_mb": total_mb,
            "vram_pct": round(used_mb * 100.0 / total_mb, 1),
            "temp_c": temp_c,
            "gpu_util_pct": util_pct,
        }
    except ValueError:
        return None


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", ctypes.c_ulong),
        ("dwHighDateTime", ctypes.c_ulong),
    ]


def _filetime_to_int(ft: _FILETIME) -> int:
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


def get_ram_stats() -> dict[str, Any]:
    if os.name != "nt":
        return {"ram_used_gb": 0.0, "ram_total_gb": 0.0, "ram_pct": 0.0}
    st = _MEMORYSTATUSEX()
    st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
    total_gb = st.ullTotalPhys / (1024 ** 3)
    avail_gb = st.ullAvailPhys / (1024 ** 3)
    used_gb = max(0.0, total_gb - avail_gb)
    return {
        "ram_used_gb": round(used_gb, 1),
        "ram_total_gb": round(total_gb, 1),
        "ram_pct": round(float(st.dwMemoryLoad), 1),
    }


def get_cpu_pct(sample_sec: float = 0.15) -> float:
    """Measure overall Windows CPU utilization via GetSystemTimes (zero subprocesses)."""
    if os.name != "nt":
        return 0.0
    try:
        k32 = ctypes.windll.kernel32
        idle1, kern1, user1 = _FILETIME(), _FILETIME(), _FILETIME()
        idle2, kern2, user2 = _FILETIME(), _FILETIME(), _FILETIME()
        k32.GetSystemTimes(ctypes.byref(idle1), ctypes.byref(kern1), ctypes.byref(user1))
        time.sleep(max(0.05, min(0.5, sample_sec)))
        k32.GetSystemTimes(ctypes.byref(idle2), ctypes.byref(kern2), ctypes.byref(user2))
        d_idle = _filetime_to_int(idle2) - _filetime_to_int(idle1)
        d_kern = _filetime_to_int(kern2) - _filetime_to_int(kern1)
        d_user = _filetime_to_int(user2) - _filetime_to_int(user1)
        total = d_kern + d_user
        if total <= 0:
            return 0.0
        busy = max(0, total - d_idle)
        return round(busy * 100.0 / total, 1)
    except Exception:
        return 0.0


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _get_pid_mem_mb(pid: int) -> float:
    if os.name != "nt" or pid <= 0:
        return 0.0
    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return 0.0
    try:
        pmc = _PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
        if k32.K32GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
            return round(pmc.WorkingSetSize / (1024 * 1024), 1)
    except Exception:
        pass
    finally:
        k32.CloseHandle(handle)
    return 0.0


def _list_all_processes() -> list[dict[str, Any]]:
    """Ultra-fast (~3ms) Win32 Toolhelp process snapshot with tasklist fallback."""
    procs: list[dict[str, Any]] = []
    if os.name == "nt":
        try:
            k32 = ctypes.windll.kernel32
            snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
            if snap and snap != ctypes.c_void_p(-1).value:
                try:
                    entry = _PROCESSENTRY32W()
                    entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
                    if k32.Process32FirstW(snap, ctypes.byref(entry)):
                        while True:
                            pid = int(entry.th32ProcessID)
                            name = entry.szExeFile.strip()
                            if pid > 0 and name:
                                procs.append({
                                    "pid": pid,
                                    "name": name,
                                    "mem_mb": _get_pid_mem_mb(pid),
                                })
                            if not k32.Process32NextW(snap, ctypes.byref(entry)):
                                break
                finally:
                    k32.CloseHandle(snap)
            if procs:
                return procs
        except Exception:
            pass

    out = _run_hidden(["tasklist", "/FO", "CSV", "/NH"], timeout=4.0)
    if not out:
        return procs
    reader = csv.reader(io.StringIO(out))
    for row in reader:
        if len(row) < 5:
            continue
        name = row[0].strip()
        try:
            pid = int(row[1].strip())
        except ValueError:
            continue
        mem_digits = re.sub(r"[^\d]", "", row[4])
        mem_mb = round(int(mem_digits) / 1024.0, 1) if mem_digits else 0.0
        procs.append({"pid": pid, "name": name, "mem_mb": mem_mb})
    return procs


def _pid_name_map(procs: Optional[list[dict[str, Any]]] = None) -> dict[int, str]:
    items = procs if procs is not None else _list_all_processes()
    return {p["pid"]: p["name"] for p in items}


def get_listening_ports(port_filter: Optional[int] = None) -> list[dict[str, Any]]:
    """Return TCP LISTENING ports with owning PID and process name."""
    out = _run_hidden(["netstat", "-ano", "-p", "tcp"], timeout=4.0)
    if not out:
        return []
    pid_map = _pid_name_map()
    seen: set[tuple[int, int]] = set()
    rows: list[dict[str, Any]] = []
    for line in out.splitlines():
        if "LISTENING" not in line.upper():
            continue
        cols = line.split()
        if len(cols) < 5:
            continue
        local_addr = cols[1]
        pid_str = cols[-1]
        if ":" not in local_addr:
            continue
        port_str = local_addr.rsplit(":", 1)[-1]
        try:
            port = int(port_str)
            pid = int(pid_str)
        except ValueError:
            continue
        if port_filter is not None and port != port_filter:
            continue
        key = (port, pid)
        if key in seen:
            continue
        seen.add(key)
        rows.append({
            "port": port,
            "pid": pid,
            "process": pid_map.get(pid, "unknown"),
            "addr": local_addr,
        })
    rows.sort(key=lambda r: (0 if r["port"] in _PRIORITY_DEV_PORTS else 1, r["port"]))
    return rows


def get_open_terminal_windows() -> list[dict[str, Any]]:
    """List visible Windows Terminal / PowerShell / CMD / VS Code window titles."""
    if os.name != "nt":
        return []
    user32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    pid_map = _pid_name_map()
    results: list[dict[str, Any]] = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pname = pid_map.get(pid.value, "")
        if pname.lower() in _TERMINAL_WINDOW_PROCS:
            results.append({"pid": pid.value, "process": pname, "title": title[:90]})
        return True

    try:
        user32.EnumWindows(EnumWindowsProc(_cb), 0)
    except Exception:
        pass
    return results


def get_dev_processes() -> list[dict[str, Any]]:
    """List active developer/terminal processes sorted by memory usage."""
    self_pid = os.getpid()
    procs = _list_all_processes()
    matched = []
    for p in procs:
        if p["pid"] == self_pid:
            continue
        low = p["name"].lower()
        if any(kw in low for kw in _DEV_PROCESS_KEYWORDS):
            matched.append(p)
    matched.sort(key=lambda x: x["mem_mb"], reverse=True)
    return matched


def format_system_status(scope: str = "all") -> str:
    """Format concise Korean hardware/port status for LLM response."""
    s = (scope or "all").strip().lower()
    # Check for specific port query: "port:8080" or "8080"
    m_port = re.search(r"(?:port\s*[:=]?\s*)?(\d{2,5})", s)
    if m_port and ("port" in s or "포트" in s or s.isdigit()):
        port_num = int(m_port.group(1))
        rows = get_listening_ports(port_filter=port_num)
        if not rows:
            return f"TCP {port_num} 포트는 현재 비어 있습니다 (사용 중인 프로세스 없음)."
        desc = ", ".join(f"{r['process']} (PID {r['pid']})" for r in rows[:4])
        return f"TCP {port_num} 포트 사용 중: {desc}"

    parts: list[str] = []
    if s in ("all", "gpu", "vram", "temp"):
        gpu = get_gpu_stats()
        if gpu:
            parts.append(
                f"GPU({gpu['name']}): 온도 {gpu['temp_c']}°C, 사용률 {gpu['gpu_util_pct']}%, "
                f"VRAM {gpu['vram_used_mb']}/{gpu['vram_total_mb']}MB ({gpu['vram_pct']}%)"
            )
        else:
            parts.append("GPU: nvidia-smi 정보를 읽지 못했습니다")

    if s in ("all", "ram", "cpu", "mem"):
        ram = get_ram_stats()
        cpu = get_cpu_pct(0.12)
        parts.append(
            f"CPU: {cpu}%, RAM: {ram['ram_used_gb']}/{ram['ram_total_gb']}GB ({ram['ram_pct']}%)"
        )
        if s in ("ram", "cpu", "mem"):
            top = sorted(_list_all_processes(), key=lambda x: x["mem_mb"], reverse=True)[:5]
            top_str = ", ".join(f"{p['name']}({int(p['mem_mb'])}MB)" for p in top)
            parts.append(f"메모리 상위: {top_str}")

    if s in ("ports", "port"):
        rows = get_listening_ports()
        if not rows:
            parts.append("열린 TCP 리스닝 포트가 없습니다.")
        else:
            brief = ", ".join(f":{r['port']}({r['process']})" for r in rows[:10])
            parts.append(f"주요 열린 포트({len(rows)}개 중 상위): {brief}")

    if not parts:
        return format_system_status("all")
    return " | ".join(parts)


def get_git_status_summary(repo_dir: Path) -> str:
    """Return a concise Korean summary of git branch, changed files, and last 3 commits."""
    repo = str(repo_dir)
    status_out = _run_hidden(["git", "-C", repo, "status", "-sb"], timeout=3.0).strip()
    if not status_out:
        return "Git 저장소 상태를 읽지 못했습니다."
    lines = [ln.rstrip() for ln in status_out.splitlines() if ln.strip()]
    branch_line = lines[0].lstrip("# ").strip() if lines else "unknown"
    changed = lines[1:]
    parts = [f"브랜치: {branch_line}"]
    if not changed:
        parts.append("변경된 파일 없음(깨끗한 상태)")
    else:
        preview = ", ".join(ln.strip() for ln in changed[:8])
        more = f" 외 {len(changed) - 8}개" if len(changed) > 8 else ""
        parts.append(f"변경 {len(changed)}개: {preview}{more}")

    log_out = _run_hidden(["git", "-C", repo, "log", "-n", "3", "--oneline"], timeout=3.0).strip()
    if log_out:
        commits = " / ".join(ln.strip() for ln in log_out.splitlines() if ln.strip())
        parts.append(f"최근 커밋: {commits}")
    return " | ".join(parts)


# ---------------------------------------------------------------------------
# 2. Win32 Fast Process Liveness Check (Zero Subprocesses)
# ---------------------------------------------------------------------------
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259


def _check_pid_status(pid: int) -> tuple[bool, Optional[int]]:
    """Return (is_alive, exit_code_if_exited). Zero subprocess overhead."""
    if os.name != "nt":
        return False, None
    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False, None
    try:
        code = ctypes.c_ulong(0)
        ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
        if not ok:
            return False, None
        if code.value == STILL_ACTIVE:
            return True, None
        return False, int(code.value)
    finally:
        k32.CloseHandle(handle)


def _format_duration(seconds: float) -> str:
    sec = max(1, int(round(seconds)))
    if sec >= 3600:
        return f"{sec // 3600}시간 {(sec % 3600) // 60}분"
    if sec >= 60:
        return f"{sec // 60}분 {sec % 60}초"
    return f"{sec}초"


# ---------------------------------------------------------------------------
# 3. Proactive Terminal / Process / Log / Resource Monitor Manager
# ---------------------------------------------------------------------------
@dataclass
class WatchedProcess:
    pid: int
    name: str
    started_at: float = field(default_factory=time.time)


@dataclass
class WatchedLog:
    path: Path
    offset: int = 0
    started_at: float = field(default_factory=time.time)
    last_error_alert_at: float = 0.0
    last_done_alert_at: float = 0.0


AlertCallback = Callable[[str, str, str], Awaitable[None]]  # (text, emotion, action)


class TerminalMonitorManager:
    """Async background monitor for processes, log files, and hardware health."""

    def __init__(self, workspace_root: Path, data_dir: Path) -> None:
        self.workspace_root = workspace_root
        self.data_dir = data_dir
        self._proc_watches: dict[int, WatchedProcess] = {}
        self._log_watches: dict[str, WatchedLog] = {}
        self._alert_cb: Optional[AlertCallback] = None
        self._settings_getter: Optional[Callable[[], dict[str, Any]]] = None
        self._task: Optional[asyncio.Task] = None
        self._last_resource_alerts: dict[str, float] = {}
        self._last_resource_check: float = 0.0

    def start(
        self,
        alert_cb: AlertCallback,
        settings_getter: Callable[[], dict[str, Any]],
    ) -> None:
        self._alert_cb = alert_cb
        self._settings_getter = settings_getter
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    # -- Watch Management ---------------------------------------------------
    def watch_process(self, target: str) -> str:
        t = (target or "").strip()
        if not t:
            return "감시할 프로세스 이름이나 PID를 알려주세요. (예: python, node, cargo, ffmpeg)"

        self_pid = os.getpid()
        procs = _list_all_processes()
        matches: list[dict[str, Any]] = []
        if t.isdigit():
            want_pid = int(t)
            matches = [p for p in procs if p["pid"] == want_pid and p["pid"] != self_pid]
        else:
            low = t.lower().replace(".exe", "")
            matches = [
                p for p in procs
                if p["pid"] != self_pid and low in p["name"].lower().replace(".exe", "")
            ]

        if not matches:
            return f"현재 실행 중인 '{t}' 프로세스를 찾지 못했습니다."

        # Watch up to 3 largest matching instances (avoid flooding if 20 helper processes exist)
        matches.sort(key=lambda x: x["mem_mb"], reverse=True)
        picked = matches[:3]
        for p in picked:
            self._proc_watches[p["pid"]] = WatchedProcess(pid=p["pid"], name=p["name"])
        desc = ", ".join(f"{p['name']}(PID {p['pid']})" for p in picked)
        return f"프로세스 감시 시작: {desc}. 종료되거나 오류가 나면 바로 알려드릴게요."

    def _resolve_log_path(self, raw: str) -> Optional[Path]:
        s = (raw or "").strip().strip("'\"")
        if s and s.lower() not in ("auto", "latest", "최근", "자동"):
            p = Path(s)
            if not p.is_absolute():
                for base in (self.workspace_root, self.data_dir):
                    cand = base / p
                    if cand.exists() and cand.is_file():
                        return cand.resolve()
            if p.exists() and p.is_file():
                return p.resolve()
            # Try substring match against recent .log files
            low = s.lower()
            for cand in self._find_recent_logs():
                if low in cand.name.lower():
                    return cand
            return None
        recent = self._find_recent_logs()
        return recent[0] if recent else None

    def _find_recent_logs(self) -> list[Path]:
        candidates: list[Path] = []
        search_dirs = [self.data_dir, self.workspace_root]
        for d in search_dirs:
            if not d.exists():
                continue
            try:
                for p in d.glob("*.log"):
                    if p.is_file():
                        candidates.append(p.resolve())
                # Also check 1 level down (e.g. logs/*.log)
                for sub in d.iterdir():
                    if sub.is_dir() and sub.name.lower() in ("logs", "log", "data"):
                        for p in sub.glob("*.log"):
                            if p.is_file():
                                candidates.append(p.resolve())
            except Exception:
                continue
        unique = list({p: p for p in candidates}.values())
        unique.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return unique

    def watch_log(self, raw_path: str = "auto") -> str:
        target = self._resolve_log_path(raw_path)
        if not target:
            return f"감시할 로그 파일('{raw_path}')을 찾지 못했습니다. 파일 경로를 알려주세요."
        try:
            size = target.stat().st_size
        except OSError as exc:
            return f"로그 파일을 열 수 없습니다: {exc}"
        key = str(target)
        self._log_watches[key] = WatchedLog(path=target, offset=size)
        return f"로그 감시 시작: {target.name}. 새로 에러나 완료 메시지가 찍히면 바로 알려드릴게요."

    def read_log_tail(self, raw_path: str = "auto", max_lines: int = 15) -> str:
        target = self._resolve_log_path(raw_path)
        if not target:
            return f"읽을 로그 파일('{raw_path}')을 찾지 못했습니다."
        try:
            with target.open("rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                read_len = min(size, 12000)
                f.seek(max(0, size - read_len))
                text = f.read().decode("utf-8", errors="ignore")
        except OSError as exc:
            return f"로그 읽기 실패: {exc}"
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if not lines:
            return f"{target.name} 로그가 비어 있습니다."
        tail = lines[-max_lines:]
        err_lines = [ln for ln in tail if _LOG_ERROR_RE.search(ln)]
        summary = f"[{target.name} 최근 {len(tail)}줄]"
        if err_lines:
            summary += f" 에러 {len(err_lines)}건 감지: {err_lines[-1][:180]}"
        else:
            summary += f" 특이 에러 없음. 마지막 줄: {tail[-1][:180]}"
        return summary

    def stop_watch(self, target: str = "") -> str:
        t = (target or "").strip().lower()
        if not t or t in ("all", "전부", "모두"):
            n_p = len(self._proc_watches)
            n_l = len(self._log_watches)
            self._proc_watches.clear()
            self._log_watches.clear()
            if n_p + n_l == 0:
                return "현재 감시 중인 항목이 없습니다."
            return f"프로세스 {n_p}개, 로그 {n_l}개 감시를 모두 중지했습니다."

        removed = []
        for pid in list(self._proc_watches):
            w = self._proc_watches[pid]
            if t == str(pid) or t in w.name.lower():
                removed.append(f"{w.name}({pid})")
                del self._proc_watches[pid]
        for k in list(self._log_watches):
            if t in k.lower():
                removed.append(Path(k).name)
                del self._log_watches[k]
        if not removed:
            return f"'{target}'에 해당하는 감시 항목을 찾지 못했습니다."
        return f"감시 중지 완료: {', '.join(removed)}"

    def get_status_dict(self) -> dict[str, Any]:
        return {
            "processes": [
                {
                    "pid": w.pid,
                    "name": w.name,
                    "watching_sec": int(time.time() - w.started_at),
                }
                for w in self._proc_watches.values()
            ],
            "logs": [
                {
                    "path": str(w.path),
                    "name": w.path.name,
                    "watching_sec": int(time.time() - w.started_at),
                }
                for w in self._log_watches.values()
            ],
            "terminals": get_open_terminal_windows(),
        }

    def format_watch_status(self) -> str:
        parts: list[str] = []
        if self._proc_watches:
            p_str = ", ".join(f"{w.name}(PID {w.pid})" for w in self._proc_watches.values())
            parts.append(f"감시 중 프로세스: {p_str}")
        if self._log_watches:
            l_str = ", ".join(w.path.name for w in self._log_watches.values())
            parts.append(f"감시 중 로그: {l_str}")
        if not parts:
            parts.append("현재 감시 중인 프로세스·로그 없음")
        terms = get_open_terminal_windows()
        if terms:
            t_str = ", ".join(f"{t['title'][:35]}" for t in terms[:4])
            parts.append(f"열린 터미널 창({len(terms)}): {t_str}")
        return " | ".join(parts)

    def format_procs_overview(self) -> str:
        procs = get_dev_processes()[:8]
        terms = get_open_terminal_windows()[:4]
        parts: list[str] = []
        if terms:
            parts.append("열린 터미널: " + ", ".join(t["title"][:40] for t in terms))
        if procs:
            parts.append(
                "실행 중 개발/터미널 프로세스: "
                + ", ".join(f"{p['name']}(PID {p['pid']}, {int(p['mem_mb'])}MB)" for p in procs)
            )
        else:
            parts.append("실행 중인 주요 개발 프로세스가 없습니다.")
        return " | ".join(parts)

    def handle_tool_command(self, raw_arg: str) -> str:
        """Dispatcher for `[TOOL:terminal_watch|...]`."""
        a = (raw_arg or "status").strip()
        low = a.lower()
        if low in ("status", "상태", "목록", ""):
            return self.format_watch_status()
        if low in ("procs", "proc", "list", "프로세스", "터미널"):
            return self.format_procs_overview()
        if low.startswith("watch_proc"):
            target = a.split(":", 1)[1].strip() if ":" in a else a.replace("watch_proc", "", 1).strip()
            return self.watch_process(target)
        if low.startswith("watch_log"):
            target = a.split(":", 1)[1].strip() if ":" in a else "auto"
            return self.watch_log(target)
        if low.startswith("tail"):
            target = a.split(":", 1)[1].strip() if ":" in a else "auto"
            return self.read_log_tail(target)
        if low.startswith("stop") or low.startswith("unwatch") or "중지" in low or "꺼" in low:
            target = a.split(":", 1)[1].strip() if ":" in a else ""
            return self.stop_watch(target)
        # Smart fallback: if it looks like a file path or .log, watch_log; otherwise watch_process
        if a.endswith(".log") or "\\" in a or "/" in a:
            return self.watch_log(a)
        return self.watch_process(a)

    # -- Background Poll Loop -----------------------------------------------
    async def _emit(self, text: str, emotion: str, action: str) -> None:
        if self._alert_cb:
            try:
                await self._alert_cb(text, emotion, action)
            except Exception as exc:
                print(f"[deepsiki/monitor] alert error: {exc}")

    async def _poll_processes(self) -> None:
        for pid in list(self._proc_watches):
            w = self._proc_watches.get(pid)
            if not w:
                continue
            alive, exit_code = await asyncio.to_thread(_check_pid_status, pid)
            if not alive:
                dur = _format_duration(time.time() - w.started_at)
                del self._proc_watches[pid]
                if exit_code is not None and exit_code != 0:
                    await self._emit(
                        f"주인님! 지켜보던 {w.name} 작업이 오류 코드 {exit_code}로 끝났어요. 터미널 확인해 보세요!",
                        "surprised",
                        "lean",
                    )
                else:
                    await self._emit(
                        f"주인님! 지켜보던 {w.name} 작업이 방금 끝났어요. {dur} 걸렸네요!",
                        "excited",
                        "bounce",
                    )

    async def _poll_logs(self) -> None:
        now = time.time()
        for key in list(self._log_watches):
            w = self._log_watches.get(key)
            if not w or not w.path.exists():
                continue
            try:
                size = w.path.stat().st_size
                if size < w.offset:
                    w.offset = 0  # log rotated/truncated
                if size == w.offset:
                    continue
                with w.path.open("rb") as f:
                    f.seek(w.offset)
                    chunk = f.read(min(size - w.offset, 32768))
                w.offset = size
            except OSError:
                continue

            text = chunk.decode("utf-8", errors="ignore")
            err_line = ""
            done_line = ""
            for ln in text.splitlines():
                s = ln.strip()
                if not s:
                    continue
                if not err_line and _LOG_ERROR_RE.search(s):
                    err_line = s
                elif not done_line and _LOG_DONE_RE.search(s):
                    done_line = s

            if err_line and (now - w.last_error_alert_at) >= 25.0:
                w.last_error_alert_at = now
                short = err_line[:90]
                await self._emit(
                    f"주인님! {w.path.name} 로그에 에러가 떴어요. {short}",
                    "surprised",
                    "lean",
                )
            elif done_line and (now - w.last_done_alert_at) >= 25.0:
                w.last_done_alert_at = now
                await self._emit(
                    f"주인님! {w.path.name} 로그에 완료 메시지가 떴어요. 확인해 보세요!",
                    "happy",
                    "bounce",
                )

    async def _poll_resource_health(self) -> None:
        now = time.time()
        if now - self._last_resource_check < 30.0:
            return
        self._last_resource_check = now
        cfg = self._settings_getter() if self._settings_getter else {}
        if not bool(cfg.get("resource_alert_enabled", True)):
            return

        gpu_temp_limit = int(cfg.get("gpu_temp_warn_c") or 83)
        ram_limit = int(cfg.get("ram_warn_pct") or 92)
        cooldown = 300.0  # 5 minutes per category

        gpu = await asyncio.to_thread(get_gpu_stats)
        if gpu and gpu["temp_c"] >= gpu_temp_limit:
            if now - self._last_resource_alerts.get("gpu_temp", 0.0) >= cooldown:
                self._last_resource_alerts["gpu_temp"] = now
                await self._emit(
                    f"주인님, GPU 온도가 {gpu['temp_c']}도까지 올라갔어요! 열 좀 식히시는 게 좋겠어요.",
                    "sad",
                    "lean",
                )

        ram = await asyncio.to_thread(get_ram_stats)
        if ram["ram_pct"] >= ram_limit:
            if now - self._last_resource_alerts.get("ram", 0.0) >= cooldown:
                self._last_resource_alerts["ram"] = now
                await self._emit(
                    f"주인님, 램 사용량이 {int(ram['ram_pct'])}퍼센트까지 찼어요! 안 쓰는 창 좀 정리해 보세요.",
                    "surprised",
                    "tilt",
                )

    async def _loop(self) -> None:
        while True:
            try:
                if self._proc_watches:
                    await self._poll_processes()
                if self._log_watches:
                    await self._poll_logs()
                await self._poll_resource_health()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[deepsiki/monitor] loop warning: {exc}")
            await asyncio.sleep(3.0)
