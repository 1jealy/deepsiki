"""Deepsiki Desktop Agent Tools (Web Search, PC/App/Media Control, OCR Mouse/Keyboard, Timers, Auto-Memory).

Designed to work cleanly on Windows with zero VRAM overhead and strict safety guardrails:
  - Free real-time web search via `ddgs` (DuckDuckGo)
  - Safe allowlisted Windows app launching, YouTube & browser search
  - Pure Win32 media/volume controls (no extra dependencies)
  - OCR-coordinate screen clicking, scrolling, and Korean text input with dangerous-action blocklist
  - Natural Korean timer parsing ("10분 뒤에 알려줘")
  - Automatic [MEM:...] long-term memory tag extraction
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
from typing import Any, Callable, Optional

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
    # Don't run backend web search if user explicitly asked to open a browser/YouTube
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
# 2. Win32 Media, Volume, Mouse & Keyboard Helpers (Windows only, ctypes)
# ---------------------------------------------------------------------------
_VK_VOLUME_MUTE = 0xAD
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF
_VK_MEDIA_NEXT = 0xB0
_VK_MEDIA_PREV = 0xB1
_VK_MEDIA_PLAY_PAUSE = 0xB3
_KEYEVENTF_KEYUP = 0x0002
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_WHEEL = 0x0800

# Safety blocklist: refuse to click UI elements matching destructive/financial terms
DANGEROUS_CLICK_KEYWORDS = (
    "삭제", "제거", "포맷", "초기화", "결제", "구매", "송금", "이체", "주문",
    "종료", "다시 시작", "로그아웃", "탈퇴", "승인", "허용",
    "delete", "remove", "format", "reset", "pay", "purchase", "buy",
    "checkout", "transfer", "shutdown", "restart", "uninstall",
)


def _set_dpi_aware() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _tap_vk(vk: int, times: int = 1, delay: float = 0.03) -> None:
    if os.name != "nt":
        return
    user32 = ctypes.windll.user32
    for _ in range(max(1, times)):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
        if times > 1:
            time.sleep(delay)


def media_control(action: str) -> str:
    """Execute Windows volume or media playback controls."""
    if os.name != "nt":
        return "Windows 환경에서만 지원됨"
    if action == "volume_up":
        _tap_vk(_VK_VOLUME_UP, times=5)
        return "시스템 볼륨을 높였습니다 (+10%)."
    if action == "volume_down":
        _tap_vk(_VK_VOLUME_DOWN, times=5)
        return "시스템 볼륨을 낮췄습니다 (-10%)."
    if action == "volume_mute":
        _tap_vk(_VK_VOLUME_MUTE, times=1)
        return "시스템 음소거를 토글했습니다."
    if action == "play_pause":
        _tap_vk(_VK_MEDIA_PLAY_PAUSE, times=1)
        return "미디어 재생/일시정지를 눌렀습니다."
    if action == "next_track":
        _tap_vk(_VK_MEDIA_NEXT, times=1)
        return "다음 곡/영상으로 넘겼습니다."
    if action == "prev_track":
        _tap_vk(_VK_MEDIA_PREV, times=1)
        return "이전 곡/영상으로 돌아갔습니다."
    return ""


def mouse_scroll(direction: str = "down", steps: int = 6) -> str:
    """Scroll the mouse wheel up or down at screen center (away from Deepsiki's dock)."""
    if os.name != "nt":
        return "Windows 환경에서만 지원됨"
    _set_dpi_aware()
    user32 = ctypes.windll.user32
    sw = user32.GetSystemMetrics(0)
    sh = user32.GetSystemMetrics(1)
    if sw > 200 and sh > 200:
        user32.SetCursorPos(sw // 2, sh // 2)
        time.sleep(0.04)
    delta = 120 * max(1, min(15, int(steps)))
    if direction == "down":
        delta = -delta
    user32.mouse_event(_MOUSEEVENTF_WHEEL, 0, 0, delta, 0)
    return "화면 중앙에서 위로 스크롤했습니다." if direction == "up" else "화면 중앙에서 아래로 스크롤했습니다."


def mouse_wiggle() -> str:
    """Move the mouse cursor in a smooth visible circle so the user can see live control."""
    if os.name != "nt":
        return "Windows 환경에서만 지원됨"
    import math

    _set_dpi_aware()
    user32 = ctypes.windll.user32
    sw = user32.GetSystemMetrics(0) or 1920
    sh = user32.GetSystemMetrics(1) or 1080
    cx, cy = sw // 2, sh // 2
    radius = 120
    for i in range(25):
        angle = (2 * math.pi * i) / 24
        x = int(cx + math.cos(angle) * radius)
        y = int(cy + math.sin(angle) * radius)
        user32.SetCursorPos(x, y)
        time.sleep(0.02)
    return "화면 중앙에서 마우스 커서를 부드럽게 한 바퀴 움직였습니다."


def type_text_korean(text: str) -> str:
    """Type Unicode/Korean text cleanly into the focused window via clipboard + Ctrl+V."""
    if os.name != "nt":
        return "Windows 환경에서만 지원됨"
    clean = text.strip()
    if not clean:
        return ""
    if len(clean) > 200:
        clean = clean[:200]
    try:
        # Copy UTF-16 text to Windows clipboard via PowerShell (zero external deps, reliable Unicode)
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "Set-Clipboard -Value $input"],
            input=clean.encode("utf-8"),
            timeout=3,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        time.sleep(0.05)
        user32 = ctypes.windll.user32
        vk_ctrl = 0x11
        vk_v = 0x56
        user32.keybd_event(vk_ctrl, 0, 0, 0)
        user32.keybd_event(vk_v, 0, 0, 0)
        user32.keybd_event(vk_v, 0, _KEYEVENTF_KEYUP, 0)
        user32.keybd_event(vk_ctrl, 0, _KEYEVENTF_KEYUP, 0)
        return f"현재 커서 위치에 '{clean}'를 입력했습니다."
    except Exception as exc:
        return f"텍스트 입력 실패: {exc}"


def is_dangerous_click_target(text: str) -> bool:
    low = text.lower()
    return any(kw in low for kw in DANGEROUS_CLICK_KEYWORDS)


def click_screen_xy(x: int, y: int) -> None:
    if os.name != "nt":
        return
    _set_dpi_aware()
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    user32.mouse_event(_MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.03)
    user32.mouse_event(_MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def click_ocr_text(
    target: str,
    ocr_lines: list[tuple[int, int, int, int, str]],
    dry_run: bool = False,
) -> tuple[bool, str]:
    """Find `target` in OCR bounding boxes and left-click its center safely."""
    clean = target.strip()
    if not clean:
        return False, "클릭할 대상을 찾지 못했습니다."
    if is_dangerous_click_target(clean):
        return False, f"안전상 '{clean}' 같은 위험/결제/삭제 버튼은 자동으로 누르지 않도록 차단했습니다."

    low_target = clean.lower()
    best: Optional[tuple[int, int, int, int, str, int]] = None  # (x, y, w, h, text, score)
    for x, y, w, h, txt in ocr_lines:
        low_txt = txt.lower()
        if low_target == low_txt:
            score = 100
        elif low_target in low_txt:
            score = 80 - min(30, abs(len(low_txt) - len(low_target)))
        elif low_txt in low_target and len(low_txt) >= 2:
            score = 50
        else:
            continue
        if best is None or score > best[5]:
            best = (x, y, w, h, txt, score)

    if best is None:
        return False, f"화면에서 '{clean}' 글자를 찾지 못했습니다."

    x, y, w, h, matched, _ = best
    if is_dangerous_click_target(matched):
        return False, f"안전상 '{matched}' 버튼 클릭은 차단했습니다."

    cx, cy = x + w // 2, y + h // 2
    if not dry_run:
        click_screen_xy(cx, cy)
    return True, f"화면의 '{matched}' 위치({cx}, {cy})를 클릭했습니다."


# ---------------------------------------------------------------------------
# 3. Safe Allowlisted App Launcher & YouTube / Browser Control
# ---------------------------------------------------------------------------
_APP_ALIASES: dict[str, tuple[str, list[str]]] = {
    "메모장": ("메모장", ["notepad.exe"]),
    "notepad": ("메모장", ["notepad.exe"]),
    "계산기": ("계산기", ["calc.exe"]),
    "calc": ("계산기", ["calc.exe"]),
    "그림판": ("그림판", ["mspaint.exe"]),
    "탐색기": ("파일 탐색기", ["explorer.exe"]),
    "파일 탐색기": ("파일 탐색기", ["explorer.exe"]),
    "크롬": ("Chrome", [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "chrome.exe",
    ]),
    "chrome": ("Chrome", [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "chrome.exe",
    ]),
    "브레이브": ("Brave", [
        r"C:\Program Files\BraveSoftware\Brave-Origin\Application\brave.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Origin\Application\brave.exe"),
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
        "brave.exe",
    ]),
    "brave": ("Brave", [
        r"C:\Program Files\BraveSoftware\Brave-Origin\Application\brave.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Origin\Application\brave.exe"),
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
        "brave.exe",
    ]),
    "엣지": ("Edge", [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "msedge.exe",
    ]),
    "디스코드": ("Discord", [
        os.path.expandvars(r"%LOCALAPPDATA%\Discord\Update.exe"),
    ]),
    "discord": ("Discord", [
        os.path.expandvars(r"%LOCALAPPDATA%\Discord\Update.exe"),
    ]),
    "스팀": ("Steam", [
        r"C:\Program Files (x86)\Steam\steam.exe",
        r"C:\Program Files\Steam\steam.exe",
    ]),
    "steam": ("Steam", [
        r"C:\Program Files (x86)\Steam\steam.exe",
        r"C:\Program Files\Steam\steam.exe",
    ]),
    "카카오톡": ("카카오톡", [
        r"C:\Program Files (x86)\Kakao\KakaoTalk\KakaoTalk.exe",
        r"C:\Program Files\Kakao\KakaoTalk\KakaoTalk.exe",
    ]),
    "카톡": ("카카오톡", [
        r"C:\Program Files (x86)\Kakao\KakaoTalk\KakaoTalk.exe",
        r"C:\Program Files\Kakao\KakaoTalk\KakaoTalk.exe",
    ]),
    "스포티파이": ("Spotify", [
        os.path.expandvars(r"%APPDATA%\Spotify\Spotify.exe"),
    ]),
    "vscode": ("VS Code", [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"),
        "code",
    ]),
    "코드": ("VS Code", [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"),
    ]),
}


def launch_safe_app(alias_key: str) -> str:
    info = _APP_ALIASES.get(alias_key.lower())
    if not info:
        return ""
    label, candidates = info
    si = None
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 1  # SW_SHOWNORMAL (never inherit SW_HIDE from hidden backend)
    for cand in candidates:
        if cand.endswith("Discord\\Update.exe") and Path(cand).exists():
            subprocess.Popen([cand, "--processStart", "Discord.exe"], startupinfo=si)
            return f"{label} 앱을 실행했습니다."
        if Path(cand).exists():
            subprocess.Popen([cand], startupinfo=si)
            return f"{label} 앱을 실행했습니다."
        resolved = shutil.which(cand)
        if resolved:
            subprocess.Popen([resolved], startupinfo=si)
            return f"{label} 앱을 실행했습니다."
    return f"{label} 앱 실행 파일을 찾지 못했습니다."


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
    # Extract reminder label after "뒤에" / "후에"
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
# 6. Unified Autonomous Tool Call Parser & Executor (called by LLM [TOOL:...])
# ---------------------------------------------------------------------------
_TOOL_CALL_RE = re.compile(r"^\s*\[TOOL\s*:\s*([a-zA-Z0-9_]+)(?:\s*\|\s*([^\]]*))?\]", flags=re.IGNORECASE)


def parse_tool_call(raw_text: str) -> Optional[tuple[str, str]]:
    """Parse leading `[TOOL:name|arg]` emitted by the LLM. Returns (name, arg) or None."""
    m = _TOOL_CALL_RE.match(raw_text.strip())
    if not m:
        return None
    name = m.group(1).strip().lower()
    arg = (m.group(2) or "").strip()
    return name, arg


def build_tool_prompt_block(
    *,
    web_search_enabled: bool = True,
    pc_control_enabled: bool = True,
    browser_agent_enabled: bool = True,
) -> str:
    """Concise tool manual injected into SYSTEM_RULES_TEMPLATE so the LLM decides autonomously."""
    lines: list[str] = []
    if web_search_enabled:
        lines.append("- [TOOL:web_search|검색어] : 날씨, 뉴스, 최신 정보, 모르는 사실 검색")
    if browser_agent_enabled:
        lines.append("- [TOOL:youtube_play|검색어] : Brave 브라우저에서 유튜브 검색 후 첫 영상 바로 재생")
        lines.append("- [TOOL:browser_read|] : 현재 열린 브라우저 페이지 본문 읽기·요약")
        lines.append("- [TOOL:browser_goal|목표] : Brave 브라우저에서 사이트 이동·클릭·검색·탐색")
    if pc_control_enabled:
        lines.append("- [TOOL:media|동작] : volume_up / volume_down / volume_mute / play_pause / next_track / prev_track")
        lines.append("- [TOOL:launch_app|앱이름] : 메모장, 계산기, 브레이브, 크롬, 디스코드, 스팀, 카카오톡 등 실행")
        lines.append("- [TOOL:mouse_wiggle|] : 마우스 커서를 화면 중앙에서 한 바퀴 움직여 보이기")
        lines.append("- [TOOL:mouse_scroll|down 또는 up] : 화면 스크롤 내리기/올리기")
        lines.append("- [TOOL:click_text|글자] : 화면 OCR에서 해당 글자 버튼 클릭 (위험 버튼 자동 차단)")
        lines.append("- [TOOL:type_text|입력할 글자] : 현재 포커스된 입력창에 한글/텍스트 입력")
    lines.append("- [TOOL:timer|초|내용] : 지정한 초 뒤에 사용자에게 알림 (예: 10분 뒤 라면 -> [TOOL:timer|600|라면])")

    return (
        "# 직접 사용 가능한 도구 (필요할 때만 사용)\n"
        "사용자의 요청을 처리하기 위해 도구가 필요하다고 판단하면, 대사 대신 **오직 도구 태그 하나만** 출력한다.\n"
        "도구가 필요 없는 평범한 대화는 평소처럼 바로 [감정:행동] 대사로 답한다.\n"
        + "\n".join(lines)
    )


def needs_screen_for_click(user_msg: str) -> bool:
    return bool(re.search(r"(눌러\s*줘|눌러줘|클릭해\s*줘|클릭해줘|클릭해|눌러)", user_msg))


def detect_and_run_pc_action(
    user_msg: str,
    *,
    pc_control_enabled: bool = True,
    ocr_lines: Optional[list[tuple[int, int, int, int, str]]] = None,
    schedule_timer_cb: Optional[Callable[[int, str], None]] = None,
) -> Optional[str]:
    """Match safe, unambiguous user commands and execute them immediately.

    Returns a short Korean status string describing what was done (injected into
    the LLM context so 딥식이 responds naturally), or None if no action matched.
    """
    msg = user_msg.strip()
    if not msg:
        return None

    # 1) Timer / Reminder (always safe, works even if pc_control_enabled is False)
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

    # 3) YouTube / Browser Launch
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

    # 4) Safe Allowlisted App Launcher
    if re.search(r"(켜\s*줘|켜줘|열어\s*줘|열어줘|실행해\s*줘|실행해|띄워\s*줘|띄워줘)", msg):
        low = msg.lower()
        for alias in _APP_ALIASES:
            if alias in low:
                return launch_safe_app(alias)

    # 5) Mouse Wiggle & Mouse Scroll
    if re.search(r"(?:마우스|커서|한번|한\s*번).*(?:움직여|흔들어|돌려)", msg):
        return mouse_wiggle()
    if re.search(r"스크롤.*(내려|아래)", msg) or re.search(r"(화면|페이지).*(내려\s*줘|내려줘)", msg):
        return mouse_scroll("down", steps=6)
    if re.search(r"스크롤.*(올려|위)", msg) or re.search(r"(화면|페이지).*(올려\s*줘|올려줘)", msg):
        return mouse_scroll("up", steps=6)

    # 6) Korean Text Typing into Focused Input
    m_type = re.search(
        r"(?:여기에|검색창에|채팅창에)?\s*['\"“]?([^'\"“”]{1,80}?)['\"”]?\s*(?:라고|이라고)?\s*(?:쳐\s*줘|쳐줘|입력해\s*줘|입력해줘|타이핑해)",
        msg,
    )
    if m_type:
        text_to_type = m_type.group(1).strip()
        if text_to_type:
            return type_text_korean(text_to_type)

    # 7) OCR-Coordinate Screen Click ("'구독' 눌러줘", "설정 버튼 클릭해줘")
    if needs_screen_for_click(msg):
        m_click = re.search(
            r"(?:화면에서|저기|여기)?\s*['\"“]?([^'\"“”]{1,30}?)['\"”]?\s*(?:버튼|글자|메뉴|탭|링크)?\s*(?:좀\s*)?(?:눌러|클릭)",
            msg,
        )
        if m_click:
            target = m_click.group(1).strip()
            target = re.sub(r"^(화면에서|저기|여기)\s*", "", target).strip()
            if target:
                if ocr_lines:
                    _ok, info = click_ocr_text(target, ocr_lines)
                    return info
                return f"'{target}' 위치를 찾으려 했지만 화면 글자 인식 데이터가 아직 없었습니다."

    return None
