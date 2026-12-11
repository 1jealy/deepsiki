"""Deepsiki Core Desktop Agent Tools (Slim & High-Accuracy).

Zero VRAM overhead and strict safety guardrails:
  - Free real-time web search via `ddgs` (DuckDuckGo)
  - Pure Win32 media/volume controls
  - Safe allowlisted Windows app launching & quick URL open
  - Dangerous-click target guard (shared with browser_agent)
  - Natural Korean timer parsing ("10분 뒤에 알려줘")
  - Automatic [MEM:...] long-term memory tag extraction
  - Compact LLM `[TOOL:name|arg]` parser & slim prompt spec
"""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

# ---------------------------------------------------------------------------
# 1. Real-Time Web Search (ddgs / DuckDuckGo, free, 0GB VRAM)
# ---------------------------------------------------------------------------
_WEB_SEARCH_EXPLICIT_RE = re.compile(
    r"(?:웹\s*검색|검색해|찾아봐|찾아줘|알아봐|알아봐줘|검색\s*좀|서치해)"
)
_WEB_SEARCH_LIVE_RE = re.compile(
    r"(?:오늘\s*날씨|내일\s*날씨|이번\s*주\s*날씨|날씨\s*어때|미세먼지|"
    r"최신\s*뉴스|오늘\s*뉴스|속보|패치\s*노트|패치노트|업데이트\s*내용|"
    r"주가|코스피|나스닥|비트코인|이더리움|환율|달러\s*얼마|금값|"
    r"경기\s*결과|몇\s*대\s*몇|순위|개봉일|출시일|공략|레시피)"
)
_STRIP_SEARCH_NOISE_RE = re.compile(
    r"(?:딥식아|야|저기|좀|한번|인터넷에서|웹에서|구글에서|네이버에서|"
    r"검색해\s*줘|검색해줘|검색해|찾아봐\s*줘|찾아봐줘|찾아봐|찾아줘|알아봐\s*줘|알아봐줘|알아봐|"
    r"알려줘|알려\s*줘|어때\??|뭐야\??|얼마야\??)"
)


def extract_web_search_query(user_msg: str) -> Optional[str]:
    """Return a search query if the user wants live/web information, else None."""
    msg = user_msg.strip()
    if not msg:
        return None
    if re.search(r"(유튜브|브라우저|크롬|네이버|구글).*(열어|켜|틀어)", msg):
        return None
    if not (_WEB_SEARCH_EXPLICIT_RE.search(msg) or _WEB_SEARCH_LIVE_RE.search(msg)):
        return None
    q = _STRIP_SEARCH_NOISE_RE.sub(" ", msg)
    q = re.sub(r"[?!.,~]+", " ", q)
    q = re.sub(r"\s+", " ", q).strip()
    return q if len(q) >= 2 else msg


def web_search_sync(query: str, max_results: int = 4) -> str:
    """Run a fast DuckDuckGo search and return concise Korean-friendly snippets."""
    try:
        from ddgs import DDGS
    except ImportError:
        return ""

    t0 = time.perf_counter()
    results = []
    try:
        with DDGS() as ddgs:
            for r in ddgs.text(query, region="kr-kr", max_results=max_results):
                results.append(r)
    except Exception as exc:
        print(f"[deepsiki/tools] web_search error: {exc}")
        return ""

    if not results:
        return ""

    lines = []
    total_chars = 0
    for r in results[:max_results]:
        title = str(r.get("title") or "").strip()
        body = str(r.get("body") or "").strip()
        if not title and not body:
            continue
        snippet = f"- {title}: {body[:170]}"
        if total_chars + len(snippet) > 750:
            break
        lines.append(snippet)
        total_chars += len(snippet)

    dt_ms = round((time.perf_counter() - t0) * 1000)
    print(f"[deepsiki/tools] web_search({query!r}) -> {len(lines)} results in {dt_ms}ms")
    if not lines:
        return ""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    return f"[실시간 웹 검색 결과 ({now_str}, 검색어: {query})]\n" + "\n".join(lines)


# ---------------------------------------------------------------------------
# 2. Win32 Media & Volume Controls + Shared Click Safety Guard
# ---------------------------------------------------------------------------
_VK_VOLUME_MUTE = 0xAD
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF
_VK_MEDIA_NEXT = 0xB0
_VK_MEDIA_PREV = 0xB1
_VK_MEDIA_PLAY_PAUSE = 0xB3
_KEYEVENTF_KEYUP = 0x0002


def _send_vk(vk: int, repeat: int = 1) -> None:
    if os.name != "nt":
        return
    user32 = ctypes.windll.user32
    for _ in range(max(1, repeat)):
        user32.keybd_event(vk, 0, 0, 0)
        time.sleep(0.015)
        user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
        time.sleep(0.015)


def media_control(action: str) -> str:
    if action == "volume_up":
        _send_vk(_VK_VOLUME_UP, repeat=5)
        return "시스템 볼륨을 올렸습니다."
    if action == "volume_down":
        _send_vk(_VK_VOLUME_DOWN, repeat=5)
        return "시스템 볼륨을 내렸습니다."
    if action == "volume_mute":
        _send_vk(_VK_VOLUME_MUTE, repeat=1)
        return "시스템 음소거를 전환했습니다."
    if action == "play_pause":
        _send_vk(_VK_MEDIA_PLAY_PAUSE, repeat=1)
        return "미디어 재생/일시정지를 눌렀습니다."
    if action == "next_track":
        _send_vk(_VK_MEDIA_NEXT, repeat=1)
        return "다음 곡으로 넘겼습니다."
    if action == "prev_track":
        _send_vk(_VK_MEDIA_PREV, repeat=1)
        return "이전 곡으로 돌렸습니다."
    return ""


# Safety blocklist: never auto-click destructive/payment/power targets (shared with browser_agent)
_DANGEROUS_CLICK_RE = re.compile(
    r"(?:삭제|제거|초기화|포맷|결제|구매|송금|이체|주문|탈퇴|종료|다시\s*시작|"
    r"delete|remove|format|pay|purchase|buy|checkout|transfer|shutdown|restart)",
    re.IGNORECASE,
)


def is_dangerous_click_target(text: str) -> bool:
    return bool(_DANGEROUS_CLICK_RE.search(text or ""))


_CF_UNICODETEXT = 13
_SECRET_KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,})\b"
)


def redact_clipboard_secrets(text: str) -> str:
    return _SECRET_KEY_RE.sub("[REDACTED_KEY]", text or "")


def read_clipboard_text(max_chars: int = 1200) -> str:
    """Read UTF-16LE clipboard text via Win32 CF_UNICODETEXT and mask obvious API keys."""
    if os.name != "nt":
        return "클립보드 읽기는 Windows에서만 지원됩니다."
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
    user32.IsClipboardFormatAvailable.restype = ctypes.c_int
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_int
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int

    if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
        return "클립보드가 비어 있거나 텍스트가 아닙니다."
    if not user32.OpenClipboard(None):
        return "클립보드를 열지 못했습니다."
    try:
        handle = user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            return "클립보드가 비어 있거나 텍스트가 아닙니다."
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return "클립보드 메모리를 읽지 못했습니다."
        try:
            raw = ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()

    clean = redact_clipboard_secrets((raw or "").strip())
    if not clean:
        return "클립보드가 비어 있거나 텍스트가 아닙니다."
    if len(clean) > max_chars:
        clean = clean[:max_chars] + "…(이하 생략)"
    return f"[클립보드 내용 ({len(clean)}자)]\n{clean}"


# ---------------------------------------------------------------------------
# 3. Dynamic App & Website Resolver (Start Menu Scan + Live Web Search, No Hardcoding!)
# ---------------------------------------------------------------------------
# Tiny Korean->English hint map ONLY for Windows built-ins/common names whose .exe/.lnk is English
_KO_SEARCH_HINTS: dict[str, list[str]] = {
    "메모장": ["notepad"],
    "계산기": ["calc", "calculator"],
    "그림판": ["mspaint", "paint"],
    "탐색기": ["explorer"],
    "파일 탐색기": ["explorer"],
    "터미널": ["windows terminal", "wt"],
    "브레이브": ["brave"],
    "크롬": ["chrome", "google chrome"],
    "엣지": ["microsoft edge", "msedge"],
    "디스코드": ["discord"],
    "스팀": ["steam"],
    "카카오톡": ["kakaotalk"],
    "카톡": ["kakaotalk"],
    "스포티파이": ["spotify"],
    "코드": ["visual studio code", "vscode"],
    "vscode": ["visual studio code"],
    "작업 관리자": ["taskmgr"],
}

_BUILTIN_SAFE_EXES: dict[str, tuple[str, str]] = {
    "notepad": ("메모장", "notepad.exe"),
    "calc": ("계산기", "calc.exe"),
    "mspaint": ("그림판", "mspaint.exe"),
    "explorer": ("파일 탐색기", "explorer.exe"),
    "wt": ("Windows Terminal", "wt.exe"),
    "taskmgr": ("작업 관리자", "taskmgr.exe"),
}

_BLOCKED_APP_RE = re.compile(
    r"(?:uninstall|제거|삭제|uninst|setup|installer|regedit|diskpart|format|shutdown|bcdedit|powershell|cmd\.exe)",
    re.IGNORECASE,
)

_start_menu_cache: tuple[float, list[tuple[str, Path]]] = (0.0, [])


def _scan_start_menu_shortcuts() -> list[tuple[str, Path]]:
    """Scan installed Windows Start Menu shortcuts (.lnk), cached for 5 minutes."""
    global _start_menu_cache
    now = time.time()
    if _start_menu_cache[1] and (now - _start_menu_cache[0]) < 300.0:
        return _start_menu_cache[1]

    roots = [
        Path(os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs")),
        Path(os.path.expandvars(r"%ProgramData%\Microsoft\Windows\Start Menu\Programs")),
    ]
    found: list[tuple[str, Path]] = []
    for root in roots:
        try:
            if not root.exists():
                continue
            for lnk in root.rglob("*.lnk"):
                stem = lnk.stem.strip()
                if not stem or _BLOCKED_APP_RE.search(stem):
                    continue
                found.append((stem, lnk))
        except Exception:
            continue
    _start_menu_cache = (now, found)
    return found


def find_installed_app(query: str) -> Optional[tuple[str, str]]:
    """Find a locally installed Windows app (Start Menu .lnk or safe built-in exe).

    Returns (display_name, path_or_exe) or None if not installed locally.
    """
    q = query.strip()
    if not q or _BLOCKED_APP_RE.search(q):
        return None
    low = q.lower()
    terms = [low] + _KO_SEARCH_HINTS.get(low, [])

    # 1) Safe Windows built-ins
    for t in terms:
        if t in _BUILTIN_SAFE_EXES:
            label, exe = _BUILTIN_SAFE_EXES[t]
            resolved = shutil.which(exe) or exe
            return label, resolved

    # 2) Dynamic Start Menu shortcut search (finds ANY installed PC app automatically!)
    shortcuts = _scan_start_menu_shortcuts()
    best: Optional[tuple[int, str, Path]] = None
    for stem, lnk in shortcuts:
        s_low = stem.lower()
        for t in terms:
            if not t:
                continue
            if s_low == t:
                score = 100
            elif s_low.startswith(t):
                score = 85 - min(20, len(s_low) - len(t))
            elif t in s_low:
                score = 70 - min(25, len(s_low) - len(t))
            else:
                continue
            if best is None or score > best[0]:
                best = (score, stem, lnk)
    if best is not None:
        return best[1], str(best[2])
    return None


_NON_OFFICIAL_HOSTS = (
    "tistory.com", "blog.naver.com", "cafe.naver.com", "namu.wiki",
    "wikipedia.org", "velog.io", "brunch.co.kr", "dop.kr", "kin.naver.com",
)


def find_site_url_via_search(query: str) -> Optional[tuple[str, str]]:
    """Dynamically search the web (DuckDuckGo) for the official URL of any site/service.

    Scores clean root/official domains above blogs/wikis, and falls back to Google search
    so any arbitrary site name always opens cleanly without hardcoded mappings.
    """
    q = query.strip()
    if not q:
        return None
    try:
        from ddgs import DDGS
    except ImportError:
        return f"{q} 검색", "https://www.google.com/search?q=" + urllib.parse.quote_plus(q)

    best: Optional[tuple[int, str, str]] = None
    try:
        with DDGS() as ddgs:
            results = list(ddgs.text(f"{q} 공식 홈페이지", region="kr-kr", max_results=5))
            if not results:
                results = list(ddgs.text(q, max_results=5))
        for rank, r in enumerate(results):
            href = str(r.get("href") or r.get("url") or "").strip()
            title = str(r.get("title") or q).strip()
            if not href.startswith(("http://", "https://")):
                continue
            parsed = urllib.parse.urlparse(href)
            host = (parsed.netloc or "").lower()
            path = (parsed.path or "").strip("/")
            score = 50 - rank * 5
            if any(bad in host for bad in _NON_OFFICIAL_HOSTS):
                score -= 40
            if not path or path in ("app", "ko", "kr", "ko-kr"):
                score += 25  # root/official landing page
            if best is None or score > best[0]:
                best = (score, title[:60], href)
    except Exception as exc:
        print(f"[deepsiki/tools] site search error: {exc}")

    if best and best[0] >= 20:
        return best[1], best[2]
    return f"{q} 구글 검색", "https://www.google.com/search?q=" + urllib.parse.quote_plus(q)


def resolve_app_or_site(query: str) -> tuple[str, str, str]:
    """Dynamically resolve ANY app or website without hardcoded lists.

    Returns:
      ("app", message, "")          -> launched a local installed PC app
      ("url", title, "https://...") -> found official URL via live web search
      ("none", error_message, "")   -> could not resolve
    """
    q = query.strip()
    if not q:
        return "none", "실행할 앱이나 사이트 이름을 알려주세요.", ""

    # 1) Try locally installed PC app (Start Menu scan + safe built-ins)
    local = find_installed_app(q)
    if local:
        label, target = local
        try:
            if target.lower().endswith(".lnk") and os.name == "nt":
                os.startfile(target)
            else:
                si = None
                if os.name == "nt":
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    si.wShowWindow = 1  # SW_SHOWNORMAL
                subprocess.Popen([target], startupinfo=si)
            return "app", f"{label} 앱을 실행했습니다.", ""
        except Exception as exc:
            return "none", f"{label} 실행 중 오류: {exc}", ""

    # 2) Not a local app -> search the web directly for its official URL!
    found = find_site_url_via_search(q)
    if found:
        title, url = found
        return "url", title, url

    return "none", f"'{q}' 앱이나 웹사이트를 찾지 못했습니다.", ""


def launch_safe_app(alias_key: str) -> str:
    kind, info, url = resolve_app_or_site(alias_key)
    if kind == "app":
        return info
    if kind == "url" and url:
        if os.name == "nt":
            os.startfile(url)
        return f"'{info}'({url}) 페이지를 열었습니다."
    return info


def open_youtube(query: str = "") -> str:
    q = query.strip()
    if q:
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q)
        os.startfile(url)
        return f"유튜브에서 '{q}' 검색 페이지를 열었습니다."
    os.startfile("https://www.youtube.com")
    return "유튜브를 열었습니다."


def open_browser_search(site: str, query: str) -> str:
    q = query.strip()
    if site == "naver":
        url = (
            "https://search.naver.com/search.naver?query=" + urllib.parse.quote_plus(q)
            if q
            else "https://www.naver.com"
        )
        os.startfile(url)
        return f"네이버에서 '{q}' 페이지를 열었습니다." if q else "네이버를 열었습니다."
    url = (
        "https://www.google.com/search?q=" + urllib.parse.quote_plus(q)
        if q
        else "https://www.google.com"
    )
    os.startfile(url)
    return f"구글에서 '{q}' 검색 페이지를 열었습니다." if q else "구글을 열었습니다."


# ---------------------------------------------------------------------------
# 4. Korean Timer / Reminder Parser ("10분 뒤에 라면 끄라고 알려줘")
# ---------------------------------------------------------------------------
_TIMER_TRIGGER_RE = re.compile(r"(?:타이머|알람|알려\s*줘|알려줘|깨워\s*줘|깨워줘|리마인드|울려)")
_TIMER_DUR_RE = re.compile(
    r"(?:(\d+)\s*시간)?\s*(?:(\d+)\s*분)?\s*(?:(\d+)\s*초)?"
)


def parse_timer_request(user_msg: str) -> Optional[tuple[int, str]]:
    """Return (total_seconds, label) if user asks to set a timer/reminder, else None."""
    msg = user_msg.strip()
    if not _TIMER_TRIGGER_RE.search(msg):
        return None
    if not re.search(r"\d+\s*(?:시간|분|초)", msg):
        return None
    total = 0
    for m in _TIMER_DUR_RE.finditer(msg):
        h, mi, s = m.group(1), m.group(2), m.group(3)
        if h or mi or s:
            total += int(h or 0) * 3600 + int(mi or 0) * 60 + int(s or 0)
            break
    if total <= 0 or total > 12 * 3600:
        return None
    label = "타이머"
    m_lbl = re.search(r"(?:뒤에|후에)\s*(.+?)(?:라고\s*알려|알려|깨워|울려|$)", msg)
    if m_lbl:
        cand = m_lbl.group(1).strip(" .?!,")
        if cand:
            label = cand[:60]
    return total, label


# ---------------------------------------------------------------------------
# 5. Automatic Long-Term Memory Extractor ([MEM:...])
# ---------------------------------------------------------------------------
_MEM_TAG_RE = re.compile(r"\[MEM\s*:\s*([^\]]{2,80})\]", flags=re.IGNORECASE)


def extract_memory_tags(text: str) -> tuple[str, list[str]]:
    """Strip any [MEM:...] tags from model output and return (clean_text, facts)."""
    facts = [m.group(1).strip() for m in _MEM_TAG_RE.finditer(text) if m.group(1).strip()]
    cleaned = _MEM_TAG_RE.sub("", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned, facts


# ---------------------------------------------------------------------------
# 6. Slim Autonomous Tool Call Parser & Prompt Spec (~85 tokens)
# ---------------------------------------------------------------------------
_TOOL_CALL_RE = re.compile(r"\[TOOL\s*:\s*([a-zA-Z0-9_]+)(?:\s*\|\s*([^\]]*))?\]", flags=re.IGNORECASE)


def parse_tool_call(raw_text: str) -> Optional[tuple[str, str]]:
    """Find `[TOOL:name|arg]` anywhere in LLM output (start or end). Returns (name, arg) or None."""
    m = _TOOL_CALL_RE.search(raw_text)
    if not m:
        return None
    name = m.group(1).strip().lower()
    arg = (m.group(2) or "").strip()
    return name, arg


def strip_tool_calls(raw_text: str) -> str:
    """Remove all `[TOOL:...]` tags so they are never spoken or shown in subtitles."""
    cleaned = _TOOL_CALL_RE.sub("", raw_text)
    return re.sub(r"\s+", " ", cleaned).strip()


def build_tool_prompt_block(
    *,
    web_search_enabled: bool = True,
    pc_control_enabled: bool = True,
    browser_agent_enabled: bool = True,
    monitor_enabled: bool = True,
) -> str:
    """Ultra-compact (~85 tokens) core tool spec for fast prefill & high compliance."""
    items: list[str] = []
    if web_search_enabled:
        items.extend([
            "[TOOL:web_search|검색어]",
            "[TOOL:news_search|최신 뉴스 검색어]",
            "[TOOL:fetch_url|링크]",
        ])
    if browser_agent_enabled:
        items.extend([
            "[TOOL:youtube_play|곡명]",
            "[TOOL:browser_read|]",
            "[TOOL:browser_goal|URL또는목표]",
        ])
    if pc_control_enabled:
        items.extend([
            "[TOOL:media|volume_up/down/mute/play_pause/next/prev]",
            "[TOOL:launch_app|앱]",
            "[TOOL:clipboard_read|]",
        ])
    if monitor_enabled:
        items.extend([
            "[TOOL:sys_status|gpu/ram/ports/port:번호/all]",
            "[TOOL:terminal_watch|status/procs/watch_proc:이름/watch_log:경로/tail:경로/stop]",
            "[TOOL:git_status|]",
        ])
    items.append("[TOOL:timer|초|내용]")
    # hands a longer job to agent mode, which works in the background and reports back by voice
    items.append("[TOOL:agent|한 줄 요청]")
    return (
        "# 도구 (필요시 태그 1개 출력, 일반 수다는 [감정:행동] 대사만)\n"
        + " ".join(items)
        + "\n도구를 쓸 때는 대사보다 태그를 먼저 쓴다. 날씨·시세·오늘 소식처럼 지금 정보는 지어내지 말고 검색한다."
        + "\nagent: 여러 번 찾아 비교·정리하는 긴 조사나 사이트 분석은 에이전트에게 한 줄로 맡긴다 (결과는 나중에 알려줌)."
        + " 맡긴다고 말만 하지 말고 반드시 [TOOL:agent|요청]을 쓴다."
    )


def detect_and_run_pc_action(
    user_msg: str,
    *,
    pc_control_enabled: bool = True,
    schedule_timer_cb: Optional[Callable[[int, str], None]] = None,
) -> Optional[str]:
    """Fallback safety net for clear, unambiguous user commands if LLM skipped [TOOL:...]."""
    msg = user_msg.strip()
    if not msg:
        return None

    # 1) Timer / Reminder
    timer = parse_timer_request(msg)
    if timer and schedule_timer_cb:
        secs, label = timer
        schedule_timer_cb(secs, label)
        if secs >= 60:
            mins, rem = divmod(secs, 60)
            dur_str = f"{mins}분 {rem}초" if rem else f"{mins}분"
        else:
            dur_str = f"{secs}초"
        return f"{dur_str} 뒤 '{label}' 타이머를 설정했습니다."

    if not pc_control_enabled:
        return None

    # 2) Volume & Media Controls
    if re.search(r"(볼륨|소리).*(올려|키워|크게)", msg):
        return media_control("volume_up")
    if re.search(r"(볼륨|소리).*(내려|줄여|작게)", msg):
        return media_control("volume_down")
    if re.search(r"(음소거|소리\s*꺼|뮤트)", msg):
        return media_control("volume_mute")
    if re.search(r"(다음\s*곡|다음\s*노래|스킵|넘겨줘)", msg):
        return media_control("next_track")
    if re.search(r"(이전\s*곡|이전\s*노래)", msg):
        return media_control("prev_track")
    if re.search(r"(노래|음악|영상).*(멈춰|일시정지|재생해|틀어줘)$", msg) and "유튜브" not in msg:
        return media_control("play_pause")

    # 3) YouTube / Quick Browser Launch
    m_yt = re.search(r"유튜브(?:에서|로)?\s*(.*?)\s*(?:틀어|검색|열어|켜|보여)", msg)
    if m_yt:
        q = re.sub(r"(?:좀|한번|영상|노래|음악)$", "", m_yt.group(1)).strip()
        return open_youtube(q)

    m_naver = re.search(r"네이버(?:에서|로)?\s*(.*?)\s*(?:열어|켜|검색해\s*줘|띄워)", msg)
    if m_naver:
        return open_browser_search("naver", m_naver.group(1))

    m_google = re.search(r"구글(?:에서|로)?\s*(.*?)\s*(?:열어|켜|띄워)", msg)
    if m_google:
        return open_browser_search("google", m_google.group(1))

    # 4) Dynamic App Launcher (Start Menu + built-ins, no hardcoded paths!)
    m_open = re.search(r"([가-힣a-zA-Z0-9\s._-]{1,24}?)\s*(?:앱|프로그램)?\s*(?:켜\s*줘|켜줘|열어\s*줘|열어줘|실행해\s*줘|실행해|띄워\s*줘|띄워줘)", msg)
    if m_open:
        cand = re.sub(r"^(?:딥식아|야|좀|지금|바로)\s*", "", m_open.group(1)).strip()
        if cand and find_installed_app(cand):
            return launch_safe_app(cand)

    return None
