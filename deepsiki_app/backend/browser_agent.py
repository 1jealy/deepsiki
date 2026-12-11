"""Deepsiki Dual-Mode Playwright Browser Agent (Dedicated Window + Existing Browser CDP).

Supports two seamless modes selectable in Settings:
  1. "dedicated" (default): Launches a dedicated Chromium/Brave/Edge window with persistent
     profile (`deepsiki_app/data/browser_profile`) so cookies/logins are kept without
     touching the user's personal browser tabs.
  2. "cdp": Connects directly to the user's running Brave/Chrome via Chrome DevTools
     Protocol (`http://127.0.0.1:9222`, launched with `--remote-debugging-port=9222`).

Safety Guardrails:
  - Capped at 8 steps max (default 6) per user request
  - Blocks clicking elements containing destructive/financial keywords (삭제, 결제, 송금, etc.)
  - Blocks typing into password fields (<input type="password">)
  - Blocks non-HTTP(S) schemes (file://, chrome://, javascript:)
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import tools_agent

BROWSER_CANDIDATES = [
    r"C:\Program Files\BraveSoftware\Brave-Origin\Application\brave.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Origin\Application\brave.exe"),
    r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

# "clean" mode (agent page switch): a separate Google Chrome with its own empty profile on its
# own CDP port, for looking into sites without the user's logins, cookies, extensions or Brave
# Shields (which block scripts and requests and change what the page does).
CLEAN_CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]
CLEAN_CDP_PORT = 9224
CLEAN_CDP_URL = f"http://127.0.0.1:{CLEAN_CDP_PORT}"


def find_clean_chrome() -> Optional[str]:
    return next((p for p in CLEAN_CHROME_CANDIDATES if p and Path(p).exists()), None)


_DOM_SNAPSHOT_JS = r"""() => {
  const els = [];
  window.__dsAgentEls = [];
  const sel = [
    'a[href]', 'button', 'input:not([type="hidden"])', 'textarea', 'select',
    '[role="button"]', '[role="link"]', '[role="tab"]', '[role="menuitem"]',
    '[role="option"]', '[role="checkbox"]', '[contenteditable="true"]'
  ].join(', ');
  const nodes = document.querySelectorAll(sel);
  for (const el of nodes) {
    if (els.length >= 45) break;
    const rect = el.getBoundingClientRect();
    if (rect.width < 6 || rect.height < 6) continue;
    if (rect.bottom < 0 || rect.top > window.innerHeight + 220) continue;
    const style = window.getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none' || style.opacity === '0') continue;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && type === 'password') continue; // never expose password inputs
    let label = (
      el.innerText ||
      el.getAttribute('aria-label') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('title') ||
      el.value ||
      ''
    ).replace(/\s+/g, ' ').trim().slice(0, 64);
    if (tag === 'select') {
      const opts = Array.from(el.options || []).slice(0, 6).map(o => (o.text || o.value || '').trim()).filter(Boolean);
      label = (label ? label + ' ' : '') + '(옵션: ' + opts.join(', ') + ')';
    }
    if (!label && tag !== 'input' && tag !== 'textarea' && tag !== 'select' && !el.isContentEditable) continue;
    const idx = window.__dsAgentEls.length;
    window.__dsAgentEls.push(el);
    els.push({ idx, tag, type, label: label || '(입력창)' });
  }
  const mainText = (document.body ? document.body.innerText : '')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 1500);
  return {
    title: document.title || '',
    url: location.href || '',
    elements: els,
    text: mainText,
  };
}"""

_BROWSER_AGENT_RE = re.compile(
    r"(?:브라우저(?:로|에서|애서)?|웹\s*페이지|이\s*페이지|지금\s*페이지|방금\s*연\s*페이지|"
    r"페이지\s*(?:요약|읽어|정리|내용)|사이트\s*(?:들어가|열어서|가서|요약)|"
    r"유튜브|들어가서.*(?:눌러|클릭|검색|읽어|찾아|요약|틀어)|"
    r"열어서.*(?:눌러|클릭|검색|읽어|찾아|요약|틀어)|"
    r"(?:노래|음악|영상|브금|bgm).*(?:틀어|재생)|"
    r"링크\s*(?:눌러|클릭|열어)|뒤로\s*가)",
    flags=re.IGNORECASE,
)

_PAGE_READ_RE = re.compile(
    r"(?:이\s*페이지|지금\s*페이지|방금\s*연\s*페이지|현재\s*페이지|기사|웹\s*페이지).*(?:요약|읽어|정리|뭐야|내용)"
)

_YT_PLAY_TRIGGER_RE = re.compile(r"(?:틀어|재생|켜\s*줘|켜줘|보여\s*줘|보여줘|검색)")
_YT_NOISE_RE = re.compile(
    r"(?:유튜브(?:에서|애서|로)?|브라우저(?:에서|로)?|첫\s*번째\s*영상|바로|좀|한번|다시|"
    r"노래|음악|영상|뮤비|브금|bgm|"
    r"틀어\s*줄래|틀어줄래|틀어\s*줘|틀어줘|틀어\s*봐|틀어|"
    r"재생해\s*줄래|재생해줄래|재생해\s*줘|재생해줘|재생해|"
    r"켜\s*줄래|켜줄래|켜\s*줘|켜줘|검색해\s*줘|검색해줘|검색해)",
    flags=re.IGNORECASE,
)


def _extract_youtube_query(goal: str) -> Optional[str]:
    if not _YT_PLAY_TRIGGER_RE.search(goal):
        return None
    if not re.search(r"(?:유튜브|노래|음악|영상|뮤비|브금|bgm)", goal, flags=re.IGNORECASE):
        return None
    q = _YT_NOISE_RE.sub(" ", goal)
    q = re.sub(r"[?!.,~\"']+", " ", q)
    q = re.sub(r"\s+", " ", q).strip()
    return q if len(q) >= 1 else None

_AGENT_SYSTEM_PROMPT = """너는 브라우저 미세조작 에이전트야. 사용자의 목표를 달성하기 위해 현재 웹페이지의 탭·DOM 목록을 보고 **딱 하나의 JSON 행동**만 출력해.
가능한 행동:
- {"action":"goto","url":"https://..."}
- {"action":"click","index":번호}
- {"action":"hover","index":번호}
- {"action":"type","index":번호,"text":"입력할 텍스트","enter":true}
- {"action":"select","index":번호,"value":"옵션 텍스트 또는 값"}
- {"action":"press","key":"Enter 또는 Escape 또는 Space 또는 Tab 또는 ArrowDown"}
- {"action":"scroll","direction":"down 또는 up"}
- {"action":"switch_tab","index":탭번호}
- {"action":"new_tab","url":"https://..."}
- {"action":"close_tab"}
- {"action":"back"}
- {"action":"wait","ms":1500}
- {"action":"done","summary":"완료 결과 또는 페이지 핵심 요약(한국어 1~2문장)"}

규칙:
- 반드시 JSON 객체 하나만 출력해 (마크다운·설명 금지).
- 목표를 이미 달성했거나 페이지 내용을 읽었으면 즉시 {"action":"done","summary":"..."}를 출력해.
- 결제·구매·삭제·송금·로그인 버튼은 절대 클릭하지 마."""


_AD_HOST_RE = re.compile(
    r"(?:doubleclick\.net|googlesyndication\.com|googleadservices\.com|"
    r"adservice\.google\.|youtube\.com/pagead/|youtube\.com/api/stats/ads|"
    r"youtube\.com/ptracking|taboola\.com|outbrain\.com)",
    flags=re.IGNORECASE,
)

_YT_AD_SKIP_JS = r"""() => {
  if (window.__dsYtAdSkip) return;
  window.__dsYtAdSkip = setInterval(() => {
    const skip = document.querySelector(
      '.ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern, button.ytp-ad-overlay-close-button'
    );
    if (skip) skip.click();
    const adShowing = document.querySelector('.ad-showing video');
    if (adShowing && Number.isFinite(adShowing.duration) && adShowing.duration > 0) {
      adShowing.muted = true;
      adShowing.currentTime = adShowing.duration;
    }
  }, 400);
}"""


async def _fetch_first_youtube_video(query: str) -> Optional[tuple[str, str]]:
    """Fetch the first YouTube watch URL & title via plain HTTP (~0.4s, no extra browser!)."""
    import aiohttp

    url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "ko-KR,ko;q=0.9",
    }
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
            async with session.get(url, headers=headers) as resp:
                if resp.status != 200:
                    return None
                html = await resp.text()
        m_id = re.search(r'"videoRenderer":\{"videoId":"([a-zA-Z0-9_-]{11})"', html)
        if not m_id:
            return None
        vid_id = m_id.group(1)
        m_title = re.search(
            r'"videoRenderer":\{"videoId":"' + re.escape(vid_id) + r'".*?"title":\{"runs":\[\{"text":"([^"]+)"',
            html,
        )
        title = m_title.group(1) if m_title else query
        return f"https://www.youtube.com/watch?v={vid_id}", title
    except Exception as exc:
        print(f"[deepsiki/browser] YouTube HTTP lookup skipped: {exc}")
        return None


def find_browser_executable() -> Optional[str]:
    for p in BROWSER_CANDIDATES:
        if p and Path(p).exists():
            return p
    return None


def is_browser_agent_request(user_msg: str) -> bool:
    return bool(_BROWSER_AGENT_RE.search(user_msg.strip()))


def _is_safe_http_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def _extract_json_action(raw: str) -> Optional[dict[str, Any]]:
    text = raw.strip()
    m = re.search(r"\{[^{}]*\}", text, flags=re.DOTALL)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


_SKIP_PAGE_PREFIXES = ("devtools://", "chrome-extension://", "edge://", "brave://extensions")
# 딥식이's own pages (the agent-only app window, /remote, ...) are served by this backend and
# open in the same Brave profile as the browser tools: never pick, list, read or drive them.
_OWN_PORT = os.environ.get("DEEPSIKI_PORT", "48920")
_OWN_PAGE_PREFIXES = tuple(f"{s}://{h}:{_OWN_PORT}" for s in ("http", "https") for h in ("127.0.0.1", "localhost"))


def _is_own_url(url: str) -> bool:
    return (url or "").lower().startswith(_OWN_PAGE_PREFIXES)


def _is_own_page(page: Any) -> bool:
    try:
        return _is_own_url(page.url)
    except Exception:
        return False


def _user_pages(pages: list[Any]) -> list[Any]:
    """Tabs the browser tools may use: all pages but 딥식이's own app windows."""
    return [p for p in pages if not _is_own_page(p)]


def _pick_best_page(pages: list[Any]):
    """Pick the most recent normal user tab, skipping devtools/extension background pages and
    딥식이's own windows. None when there is no such tab: the caller opens a new one."""
    pages = _user_pages(pages)
    if not pages:
        return None
    normal = []
    for p in pages:
        try:
            url = (p.url or "").lower()
        except Exception:
            url = ""
        if url.startswith(_SKIP_PAGE_PREFIXES):
            continue
        normal.append(p)
    http_pages = [p for p in normal if (getattr(p, "url", "") or "").lower().startswith(("http://", "https://"))]
    if http_pages:
        return http_pages[-1]
    if normal:
        return normal[-1]
    return pages[-1]


class BrowserAgentManager:
    """Manages a persistent Playwright browser session in either Dedicated or CDP mode."""

    def __init__(self, profile_dir: Path) -> None:
        self.profile_dir = profile_dir
        self._lock = asyncio.Lock()
        self._pw: Any = None
        self._mode: Optional[str] = None
        self._cdp_url: Optional[str] = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._proc: Optional[subprocess.Popen] = None
        self._dedicated_port = 9223
        self.clean_profile_dir = profile_dir.parent / "chrome_clean_profile"
        # DevTools-style logs per page (agent mode's devtools tools), filled by listeners
        self._devlogs: dict[int, dict[str, Any]] = {}
        self._watched_context: Any = None
        # live view (agent page's side panel): one CDP screencast on the agent's page while
        # at least one panel is open; frames and click/type marks go to every open panel
        self._cast_subs: set[asyncio.Queue] = set()
        self._cast_page: Any = None
        self._cast_cdp: Any = None
        self._cast_last: Optional[dict[str, Any]] = None  # newest frame, for a panel that opens later
        self._cast_at = 0.0  # when it arrived (monotonic)

    # ---------- live view
    @property
    def cast_active(self) -> bool:
        return bool(self._cast_subs) and self._cast_cdp is not None

    def cast_subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=4)
        self._cast_subs.add(q)
        if self._cast_last is not None and self._cast_cdp is not None:
            q.put_nowait(self._cast_last)
        return q

    def cast_unsubscribe(self, q: asyncio.Queue) -> None:
        self._cast_subs.discard(q)

    def _cast_emit(self, ev: dict[str, Any]) -> None:
        if ev.get("type") == "frame":
            self._cast_last, self._cast_at = ev, time.monotonic()
        for q in list(self._cast_subs):
            if q.full():  # a slow panel skips old frames instead of queueing them up
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(ev)

    def _mark(self, kind: str, x: float, y: float, text: str = "") -> None:
        """Click/type position (CSS px in the page's viewport) for the live view's marker."""
        if self._cast_subs:
            self._cast_emit({"type": "action", "kind": kind, "x": round(x), "y": round(y), "text": text[:60]})

    async def cast_sync(self) -> None:
        """Run the screencast on the agent's current page while a panel is open; stop it when
        the last panel closes or move it when the agent switches tabs."""
        page = self._page
        try:
            if page is not None and page.is_closed():
                page = None
        except Exception:
            page = None
        want = page if self._cast_subs else None
        if want is self._cast_page and (want is None or self._cast_cdp is not None):
            return
        await self._cast_stop()
        if want is None:
            return
        try:
            cdp = await want.context.new_cdp_session(want)

            def on_frame(p: dict[str, Any]) -> None:
                asyncio.create_task(self._cast_ack(cdp, p.get("sessionId")))
                meta = p.get("metadata") or {}
                self._cast_emit({"type": "frame", "data": p.get("data", ""),
                                 "w": meta.get("deviceWidth", 0), "h": meta.get("deviceHeight", 0)})

            cdp.on("Page.screencastFrame", on_frame)
            await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 60, "maxWidth": 960,
                                                    "maxHeight": 960, "everyNthFrame": 2})
            self._cast_page, self._cast_cdp = want, cdp
            self._cast_emit({"type": "page", "url": want.url or "", "title": (await want.title())[:80]})
        except Exception:
            self._cast_page, self._cast_cdp = None, None

    async def cast_refresh(self) -> None:
        """The screencast sends frames only when the page repaints (and none for a tab in the
        background): with nothing new for 3s, send one small still instead."""
        cdp = self._cast_cdp
        if cdp is None or time.monotonic() - self._cast_at < 3.0:
            return
        self._cast_at = time.monotonic()
        try:
            m = await cdp.send("Page.getLayoutMetrics")
            vp = m.get("cssLayoutViewport") or m.get("layoutViewport") or {}
            w, h = vp.get("clientWidth") or 1280, vp.get("clientHeight") or 720
            shot = await cdp.send("Page.captureScreenshot", {
                "format": "jpeg", "quality": 60,
                "clip": {"x": vp.get("pageX", 0), "y": vp.get("pageY", 0), "width": w, "height": h,
                         "scale": min(1.0, 960 / w)}})
            if cdp is self._cast_cdp:
                self._cast_emit({"type": "frame", "data": shot.get("data", ""), "w": w, "h": h})
        except Exception:
            pass

    @staticmethod
    async def _cast_ack(cdp: Any, session_id: Any) -> None:
        try:
            await cdp.send("Page.screencastFrameAck", {"sessionId": session_id})
        except Exception:
            pass

    async def _cast_stop(self) -> None:
        cdp, self._cast_cdp, self._cast_page = self._cast_cdp, None, None
        self._cast_last, self._cast_at = None, 0.0
        if cdp is None:
            return
        try:
            await cdp.send("Page.stopScreencast")
        except Exception:
            pass
        try:
            await cdp.detach()
        except Exception:
            pass

    async def close(self) -> None:
        try:
            if self._browser is not None:
                await self._browser.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                await self._pw.stop()
        except Exception:
            pass
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self._mode = None

    async def _connect_cdp_with_retry(self, cdp_url: str, timeout_sec: float = 8.0):
        deadline = time.monotonic() + timeout_sec
        last_err: Optional[Exception] = None
        while time.monotonic() < deadline:
            try:
                return await self._pw.chromium.connect_over_cdp(cdp_url, timeout=2500)
            except Exception as exc:
                last_err = exc
                await asyncio.sleep(0.25)
        raise RuntimeError(f"CDP({cdp_url}) 연결 시간 초과: {last_err}")

    async def _ensure_page(self, mode: str, cdp_url: str):
        from playwright.async_api import async_playwright

        # Reconnect if mode or CDP URL changed or existing page was closed
        if self._page is not None:
            try:
                if (
                    self._mode == mode
                    and (mode != "cdp" or self._cdp_url == cdp_url)
                    and not self._page.is_closed()
                ):
                    if self._mode in ("cdp", "clean") and self._context is not None:
                        picked = _pick_best_page(self._context.pages)
                        if picked is not None and picked != self._page:
                            self._page = picked
                    if _is_own_page(self._page):
                        self._page = _pick_best_page(self._context.pages) or await self._context.new_page()
                    return self._page
            except Exception:
                pass
            await self.close()

        self._pw = await async_playwright().start()
        self._mode = mode
        self._cdp_url = cdp_url

        if mode == "clean":
            self._cdp_url = CLEAN_CDP_URL
            try:
                self._browser = await self._pw.chromium.connect_over_cdp(CLEAN_CDP_URL, timeout=900)
            except Exception:
                exe = find_clean_chrome()
                if not exe:
                    await self.close()
                    raise RuntimeError("Google Chrome이 설치되어 있지 않아 깨끗한 크롬을 열지 못했습니다.")
                self.clean_profile_dir.mkdir(parents=True, exist_ok=True)
                args = [f"--remote-debugging-port={CLEAN_CDP_PORT}", f"--user-data-dir={self.clean_profile_dir}",
                        "--no-first-run", "--no-default-browser-check", "--disable-extensions",
                        "--disable-sync", "about:blank"]
                if os.name == "nt":
                    import ctypes

                    # shown on the user's desktop even though the backend runs hidden
                    ctypes.windll.shell32.ShellExecuteW(
                        None, "open", exe, " ".join(f'"{a}"' if " " in a else a for a in args), None, 1)
                else:
                    self._proc = subprocess.Popen([exe, *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self._browser = await self._connect_cdp_with_retry(CLEAN_CDP_URL, timeout_sec=10.0)
            contexts = self._browser.contexts
            self._context = contexts[0] if contexts else await self._browser.new_context()
            self._page = _pick_best_page(self._context.pages) or await self._context.new_page()
            return self._page

        if mode == "cdp":
            try:
                self._browser = await self._pw.chromium.connect_over_cdp(cdp_url, timeout=3500)
            except Exception as exc:
                await self.close()
                raise RuntimeError(
                    f"기존 브라우저 CDP({cdp_url}) 연결 실패. "
                    f"start_browser_cdp.bat으로 브라우저를 켜거나 설정에서 '전용 창' 모드를 선택해 주세요."
                ) from exc
            contexts = self._browser.contexts
            self._context = contexts[0] if contexts else await self._browser.new_context()
            pages = self._context.pages
            self._page = _pick_best_page(pages) or await self._context.new_page()
            return self._page

        # Dedicated mode: FIRST try attaching to the user's own Brave/Chrome on 9222 if open!
        # Otherwise launch a dedicated Brave window on 9223 via Windows Shell.
        if cdp_url:
            try:
                self._browser = await self._pw.chromium.connect_over_cdp(cdp_url, timeout=900)
                self._mode = "cdp"
                contexts = self._browser.contexts
                self._context = contexts[0] if contexts else await self._browser.new_context()
                pages = self._context.pages
                self._page = _pick_best_page(pages) or await self._context.new_page()
                return self._page
            except Exception:
                pass

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        dedicated_cdp = f"http://127.0.0.1:{self._dedicated_port}"
        try:
            self._browser = await self._pw.chromium.connect_over_cdp(dedicated_cdp, timeout=1200)
        except Exception:
            exe = find_browser_executable()
            if not exe:
                await self.close()
                raise RuntimeError("설치된 Brave/Chrome/Edge 브라우저를 찾지 못했습니다.")
            # Launch via Windows Shell (ShellExecuteW SW_SHOWMAXIMIZED) so Brave ALWAYS
            # appears visibly on the user's interactive desktop even if app.py is hidden!
            args_str = (
                f'--remote-debugging-port={self._dedicated_port} '
                f'--user-data-dir="{self.profile_dir}" '
                '--start-maximized --no-first-run --no-default-browser-check about:blank'
            )
            if os.name == "nt":
                import ctypes

                ctypes.windll.shell32.ShellExecuteW(None, "open", exe, args_str, None, 3)
            else:
                self._proc = subprocess.Popen(
                    [
                        exe,
                        f"--remote-debugging-port={self._dedicated_port}",
                        f"--user-data-dir={self.profile_dir}",
                        "--start-maximized",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "about:blank",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            self._browser = await self._connect_cdp_with_retry(dedicated_cdp, timeout_sec=8.0)

        contexts = self._browser.contexts
        self._context = contexts[0] if contexts else await self._browser.new_context()
        pages = self._context.pages
        self._page = _pick_best_page(pages) or await self._context.new_page()
        try:
            await self._context.route(
                _AD_HOST_RE,
                lambda route: asyncio.create_task(route.abort()),
            )
            await self._context.add_init_script(_YT_AD_SKIP_JS)
            await self._page.evaluate(_YT_AD_SKIP_JS)
        except Exception:
            pass
        try:
            await self._page.bring_to_front()
        except Exception:
            pass
        return self._page

    # ------------------------------------------------------------------
    # DevTools (read-only): console, network and DOM of the page the agent works on
    # ------------------------------------------------------------------
    def _watch_page(self, page) -> dict[str, Any]:
        key = id(page)
        log = self._devlogs.get(key)
        if log is not None:
            return log
        from collections import deque

        # network rows: (time, method, status, type, url, failure, response or None, #number)
        log = {"console": deque(maxlen=300), "network": deque(maxlen=400), "doc_headers": {},
               "since": time.time(), "seq": 0, "ws": deque(maxlen=300), "doc_resp": None}
        self._devlogs[key] = log

        def on_console(msg):
            try:
                loc = msg.location or {}
                where = f" ({loc.get('url', '')[-60:]}:{loc.get('lineNumber', '')})" if loc.get("url") else ""
                log["console"].append((time.time(), msg.type, (msg.text or "")[:500] + where))
            except Exception:
                pass

        def on_pageerror(err):
            log["console"].append((time.time(), "exception", str(err)[:600]))

        def on_response(resp):
            try:
                req = resp.request
                log["seq"] += 1
                log["network"].append(
                    (time.time(), req.method, resp.status, req.resource_type, resp.url[:200], "", resp, log["seq"])
                )
                if req.resource_type == "document" and req.frame == page.main_frame:
                    log["doc_headers"] = {"url": resp.url, "status": resp.status, "headers": dict(resp.headers)}
                    log["doc_resp"] = resp
            except Exception:
                pass

        def on_failed(req):
            try:
                log["seq"] += 1
                log["network"].append(
                    (time.time(), req.method, 0, req.resource_type, req.url[:200], req.failure or "failed", None, log["seq"])
                )
            except Exception:
                pass

        def on_close(_p=None):
            self._devlogs.pop(key, None)

        page.on("console", on_console)
        page.on("pageerror", on_pageerror)
        page.on("response", on_response)
        page.on("requestfailed", on_failed)
        def on_websocket(ws):
            url = ws.url[:160]
            log["ws"].append((time.time(), "open", url, ""))

            def frame(direction):
                def h(payload):
                    data = payload if isinstance(payload, str) else f"(바이너리 {len(payload)}바이트)"
                    log["ws"].append((time.time(), direction, url, data[:600]))
                return h

            ws.on("framesent", frame("보냄"))
            ws.on("framereceived", frame("받음"))
            ws.on("close", lambda _w=None: log["ws"].append((time.time(), "close", url, "")))

        page.on("close", on_close)
        page.on("websocket", on_websocket)
        return log

    def _watch_context(self) -> None:
        ctx = self._context
        if ctx is None:
            return
        for p in ctx.pages:
            self._watch_page(p)
        if self._watched_context is not ctx:
            self._watched_context = ctx
            ctx.on("page", self._watch_page)

    async def devtools(self, kind: str, arg: str, *, mode: str, cdp_url: str) -> str:
        """DevTools for the agent: console, network (and #n request detail), dom, storage,
        sources (list, read, search loaded scripts), perf (read) or eval (runs JS)."""
        async with self._lock:
            try:
                page = await self._ensure_page(mode, cdp_url)
            except Exception as exc:
                return f"브라우저에 연결하지 못했습니다: {exc}"
            page = await self._front_page(page)
            self._watch_context()
            log = self._watch_page(page)
            a = (arg or "").strip()
            reloaded = False
            if kind in ("console", "network", "websocket", "security") and re.search(r"새로\s*고침|reload|refresh", a, re.I):
                # load-time errors and requests happen before anyone listens: reload once
                for k in ("console", "network", "ws"):
                    log[k].clear()
                try:
                    await page.reload(wait_until="load", timeout=20000)
                except Exception:
                    pass
                await asyncio.sleep(1.5)
                reloaded = True
                a = re.sub(r"새로\s*고침|reload|refresh", "", a, flags=re.I).strip()
            try:
                title = (await page.title())[:80]
            except Exception:
                title = ""
            url = page.url or ""
            head = f"[{title or url[:80]}] {url if len(url) <= 160 else url[:160] + '…'}\n"
            since = time.strftime("%H:%M:%S", time.localtime(log["since"]))
            note = "페이지를 새로고침하고 기록함" if reloaded else f"{since}부터 기록됨 (로드 시점 오류까지 보려면 '새로고침'을 붙여 다시 요청)"

            if kind == "console":
                rows = list(log["console"])
                if a in ("error", "errors", "오류", "에러"):
                    rows = [r for r in rows if r[1] in ("error", "exception", "warning")]
                errs = sum(1 for r in rows if r[1] in ("error", "exception"))
                warns = sum(1 for r in rows if r[1] == "warning")
                lines = [f"{time.strftime('%H:%M:%S', time.localtime(t))} {typ}: {txt}" for t, typ, txt in rows[-60:]]
                body = "\n".join(lines) or "(콘솔 메시지 없음)"
                return f"{head}콘솔: 오류 {errs}, 경고 {warns}, 전체 {len(rows)}개 ({note})\n{body}"[:6000]

            if kind == "network":
                rows = list(log["network"])
                if a in ("headers", "헤더", "보안", "security"):
                    doc = log.get("doc_headers") or {}
                    if not doc:
                        return f"{head}문서 응답 헤더가 아직 없습니다. '헤더 새로고침'으로 다시 요청하세요."
                    hd = doc["headers"]
                    sec = ["content-security-policy", "strict-transport-security", "x-frame-options",
                           "x-content-type-options", "referrer-policy", "permissions-policy",
                           "cross-origin-opener-policy", "set-cookie", "server", "cache-control"]
                    lines = [f"{k}: {hd[k][:300]}" if k in hd else f"{k}: (없음)" for k in sec]
                    others = [f"{k}: {v[:120]}" for k, v in hd.items() if k not in sec][:25]
                    return (f"{head}문서 응답 {doc['status']} {doc['url']}\n[보안 관련 헤더]\n" + "\n".join(lines)
                            + "\n[기타 헤더]\n" + "\n".join(others))[:6000]
                m = re.match(r"^(?:body|본문|상세|detail)?\s*#?(\d+)$", a, re.I)
                if m:
                    return await self._request_detail(head, rows, int(m.group(1)))
                if a:
                    rows = [r for r in rows if a.lower() in r[4].lower() or a.lower() == r[3]]
                bad = [r for r in rows if r[2] == 0 or r[2] >= 400]
                by_type: dict[str, int] = {}
                for r in rows:
                    by_type[r[3]] = by_type.get(r[3], 0) + 1
                fmt = lambda r: f"#{r[7]} {r[1]} {r[2] or 'FAIL'} {r[3]} {r[4]}" + (f" ({r[5]})" if r[5] else "")
                out = [f"{head}네트워크: 요청 {len(rows)}개, 실패·오류 {len(bad)}개 ({note})",
                       "종류별: " + ", ".join(f"{k} {v}" for k, v in sorted(by_type.items(), key=lambda x: -x[1]))]
                if bad:
                    out += ["[실패·오류 요청]"] + [fmt(r) for r in bad[-30:]]
                out += ["[최근 요청]"] + [fmt(r) for r in rows[-30:]]
                out.append("(요청 헤더·보낸 데이터·응답 본문은 '#번호'로 요청)")
                return "\n".join(out)[:6000]

            if kind == "storage":
                return await self._storage(head, page, a)

            if kind == "sources":
                return await self._sources(head, page, list(log["network"]), a)

            if kind == "perf":
                return await self._perf(head, page)

            if kind == "security":
                return await self._security(head, page, log)

            if kind == "websocket":
                rows = list(log["ws"])
                if a:
                    rows = [r for r in rows if a.lower() in r[2].lower() or a.lower() in r[3].lower()]
                conns = sorted({r[2] for r in rows if r[1] == "open"})
                lines = [f"{time.strftime('%H:%M:%S', time.localtime(t))} {d} {txt}" for t, d, _u, txt in rows[-60:]]
                return (f"{head}웹소켓: 연결 {len(conns)}개, 프레임 {len(rows)}개 ({note})\n"
                        + "\n".join(f"연결: {c}" for c in conns) + "\n" + ("\n".join(lines) or "(프레임 없음)"))[:7000]

            if kind == "replay":
                return await self._replay(head, page, list(log["network"]), a)

            if kind == "element":
                return await self._element(head, page, a)

            if kind == "dom":
                sel = a or "html"
                try:
                    info = await page.evaluate(
                        """(sel) => {
                          const all = document.querySelectorAll(sel);
                          const pick = [...all].slice(0, 5).map(e => {
                            const h = e.outerHTML;
                            return h.length > 900 ? h.slice(0, 900) + ' …(' + h.length + '자)' : h;
                          });
                          return {count: all.length, items: pick,
                            summary: sel === 'html' ? {
                              title: document.title, lang: document.documentElement.lang,
                              headings: [...document.querySelectorAll('h1,h2,h3')].slice(0, 15).map(h => h.tagName + ' ' + h.innerText.trim().slice(0, 80)),
                              forms: [...document.forms].map(f => (f.method || 'get') + ' ' + (f.action || '') + ' [' + [...f.elements].map(x => x.name || x.type).filter(Boolean).slice(0, 10).join(', ') + ']').slice(0, 10),
                              scripts: [...document.scripts].map(s => s.src || '(inline ' + s.text.length + '자)').slice(0, 25),
                              iframes: [...document.querySelectorAll('iframe')].map(f => f.src).slice(0, 10),
                              links: document.links.length, images: document.images.length,
                              elements: document.getElementsByTagName('*').length
                            } : null};
                        }""",
                        sel,
                    )
                except Exception as exc:
                    return f"{head}선택자 '{sel}'를 실행하지 못했습니다: {exc}"
                if info.get("summary"):
                    sm = info["summary"]
                    parts = [f"{head}페이지 구조: 요소 {sm['elements']}개, 링크 {sm['links']}, 이미지 {sm['images']}, lang={sm['lang'] or '-'}",
                             "[제목들]", *sm["headings"], "[폼]", *(sm["forms"] or ["(없음)"]),
                             "[스크립트]", *sm["scripts"], "[iframe]", *(sm["iframes"] or ["(없음)"])]
                    return "\n".join(parts)[:6000]
                if not info["count"]:
                    return f"{head}'{sel}'에 맞는 요소가 없습니다."
                return (f"{head}'{sel}' 요소 {info['count']}개 (앞의 {len(info['items'])}개):\n" + "\n---\n".join(info["items"]))[:6000]
            if kind == "eval":
                # console: run JavaScript in the page (an expression, or statements with return)
                code = (arg or "").strip()
                if not code:
                    return f"{head}실행할 자바스크립트가 없습니다."
                mark = len(log["console"])
                fmt = """const __fmt = (v) => {
                  if (v === undefined) return 'undefined';
                  if (typeof v === 'function') return v.toString();
                  if (typeof Element !== 'undefined' && v instanceof Element) return v.outerHTML;
                  try { const j = JSON.stringify(v, null, 2); return j === undefined ? String(v) : j; }
                  catch (e) { return String(v); }
                };"""
                # the code is inlined (not new Function) so a page CSP without unsafe-eval
                # does not block it; try it as an expression first, then as statements
                wrappers = [
                    f"async () => {{ {fmt} try {{ return {{ok: true, value: __fmt(await ({code}\n))}}; }} catch (e) {{ return {{ok: false, value: String(e && e.stack || e)}}; }} }}",
                    f"async () => {{ {fmt} try {{ return {{ok: true, value: __fmt(await (async () => {{ {code}\n }})())}}; }} catch (e) {{ return {{ok: false, value: String(e && e.stack || e)}}; }} }}",
                ]
                result: dict[str, Any] = {}
                err = ""
                for w in wrappers:
                    try:
                        result = await page.evaluate(w)
                        break
                    except Exception as exc:
                        err = str(exc)
                        if "SyntaxError" not in err:
                            break
                if not result:
                    return f"{head}실행 실패: {err[:1500]}"
                await asyncio.sleep(0.2)
                logs = [f"{typ}: {txt}" for _, typ, txt in list(log["console"])[mark:]][-30:]
                out = f"{head}{'결과' if result.get('ok') else '오류'}:\n{result.get('value', '')}"
                if logs:
                    out += "\n[실행 중 콘솔]\n" + "\n".join(logs)
                return out[:8000]
            return f"알 수 없는 개발자 도구: {kind}"

    # --- DevTools helpers -------------------------------------------------
    @staticmethod
    async def _body_text(resp, limit: int = 400_000) -> tuple[str, str]:
        """(text, note) of a response body; binary bodies give only a note."""
        try:
            raw = await resp.body()
        except Exception as exc:
            return "", f"본문을 읽을 수 없음 ({str(exc)[:120]})"
        ctype = (resp.headers.get("content-type") or "").lower()
        textual = any(t in ctype for t in ("text", "json", "javascript", "xml", "html", "css", "x-www-form"))
        if not textual and raw[:200].count(b"\x00"):
            return "", f"바이너리 {len(raw):,}바이트 ({ctype or '종류 모름'})"
        return raw[:limit].decode("utf-8", "replace"), f"{len(raw):,}바이트 {ctype}"

    async def _security(self, head: str, page, log: dict) -> str:
        """Security panel: TLS certificate, server address, security headers, cookie flags,
        mixed content and third-party hosts."""
        out = [head.rstrip()]
        resp = log.get("doc_resp")
        url = page.url or ""
        if resp is not None:
            try:
                sec = await resp.security_details()
            except Exception:
                sec = None
            try:
                addr = await resp.server_addr()
            except Exception:
                addr = None
            if sec:
                vf = sec.get("validFrom")
                vt = sec.get("validTo")
                fmt_t = lambda t: time.strftime("%Y-%m-%d", time.localtime(t)) if t else "-"
                days = int((vt - time.time()) / 86400) if vt else None
                out.append(f"[인증서] {sec.get('protocol', '-')}, 대상 {sec.get('subjectName', '-')}, 발급 {sec.get('issuer', '-')}, "
                           f"{fmt_t(vf)} ~ {fmt_t(vt)}" + (f" (남은 {days}일)" if days is not None else ""))
            elif url.startswith("https"):
                out.append("[인증서] 정보를 못 받음 ('새로고침'된 문서 응답이 필요할 수 있음)")
            else:
                out.append("[인증서] 없음: HTTPS가 아닌 페이지")
            if addr:
                out.append(f"[서버] {addr.get('ipAddress')}:{addr.get('port')}")
        else:
            out.append("문서 응답이 아직 기록되지 않았습니다. devtools_network '새로고침' 후 다시 보면 인증서까지 나옵니다.")
        hd = (log.get("doc_headers") or {}).get("headers") or {}
        checks = [
            ("content-security-policy", "CSP 없음: XSS 방어선이 하나 빠짐"),
            ("strict-transport-security", "HSTS 없음: HTTPS 강제가 안 됨"),
            ("x-frame-options", "X-Frame-Options 없음 (CSP frame-ancestors가 없으면 클릭재킹 가능)"),
            ("x-content-type-options", "X-Content-Type-Options 없음"),
            ("referrer-policy", "Referrer-Policy 없음"),
        ]
        if hd:
            miss = [msg for k, msg in checks if k not in hd]
            csp = hd.get("content-security-policy", "")
            if csp and ("unsafe-inline" in csp or "unsafe-eval" in csp):
                miss.append("CSP에 unsafe-inline/unsafe-eval 허용")
            if hd.get("access-control-allow-origin") == "*":
                miss.append("CORS가 모든 출처(*) 허용")
            out.append("[헤더 점검] " + ("; ".join(miss) if miss else "주요 보안 헤더 있음"))
        try:
            cookies = await page.context.cookies([url]) if url.startswith("http") else []
        except Exception:
            cookies = []
        weak = [c["name"] for c in cookies if not c.get("httpOnly") or (url.startswith("https") and not c.get("secure"))]
        out.append(f"[쿠키] {len(cookies)}개" + (f", HttpOnly·Secure가 빠진 것: {', '.join(weak[:15])}" if weak else ", 플래그 문제 없음"))
        rows = list(log["network"])
        if url.startswith("https"):
            mixed = [r[4] for r in rows if r[4].startswith("http://")]
            out.append(f"[혼합 콘텐츠] {len(mixed)}개" + ("".join(f"\n  {m}" for m in mixed[:10]) if mixed else ""))
        host = urllib.parse.urlparse(url).hostname or ""
        base = ".".join(host.split(".")[-2:])
        third: dict[str, int] = {}
        for r in rows:
            h = urllib.parse.urlparse(r[4]).hostname or ""
            if h and not h.endswith(base):
                third[h] = third.get(h, 0) + 1
        out.append(f"[외부 도메인 {len(third)}개] " + ", ".join(f"{h}({n})" for h, n in sorted(third.items(), key=lambda x: -x[1])[:20]))
        return "\n".join(out)[:7000]

    async def _replay(self, head: str, page, rows: list, a: str) -> str:
        """Resend a recorded request (#n), optionally changed, or send a new one, with the
        page's cookies and without CORS limits (the context's own request client)."""
        spec: dict[str, Any] = {}
        m = re.match(r"^#(\d+)\s*(?:\|\s*(.*))?$", a, re.S)
        if m:
            row = next((r for r in rows if r[7] == int(m.group(1))), None)
            if not row or row[6] is None:
                return f"{head}#{m.group(1)} 요청이 기록에 없습니다."
            req = row[6].request
            try:
                hdrs = await req.all_headers()
            except Exception:
                hdrs = dict(req.headers)
            spec = {"method": req.method, "url": req.url, "headers": hdrs, "body": req.post_data}
            if m.group(2):
                try:
                    over = json.loads(m.group(2))
                except ValueError:
                    return f"{head}바꿀 내용은 JSON이어야 합니다 (예: #12 | {{\"body\": \"...\"}})."
                if "headers" in over:
                    spec["headers"] = {**spec["headers"], **over.pop("headers")}
                spec.update(over)
        else:
            m2 = re.match(r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(\S+)(?:\s*\|\s*(.*))?$", a, re.I | re.S)
            if not m2:
                return f"{head}형식: '#번호', '#번호 | {{바꿀 JSON}}', 또는 'POST https://… | 본문'"
            spec = {"method": m2.group(1).upper(), "url": urllib.parse.urljoin(page.url or "", m2.group(2)),
                    "headers": {}, "body": m2.group(3)}
        body = spec.get("body")
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
            spec["headers"].setdefault("content-type", "application/json")
        # headers the client sets itself
        hdrs = {k: v for k, v in (spec.get("headers") or {}).items()
                if not k.startswith(":") and k.lower() not in ("content-length", "host", "connection", "accept-encoding", "cookie")}
        t0 = time.perf_counter()
        try:
            r = await page.context.request.fetch(spec["url"], method=spec["method"], headers=hdrs,
                                                 data=body if body else None, timeout=20000)
        except Exception as exc:
            return f"{head}{spec['method']} {spec['url']} 보내기 실패: {str(exc)[:400]}"
        ms = int((time.perf_counter() - t0) * 1000)
        try:
            raw = await r.body()
        except Exception:
            raw = b""
        text = raw[:300_000].decode("utf-8", "replace")
        if text.lstrip()[:1] in "{[":
            try:
                text = json.dumps(json.loads(text), ensure_ascii=False, indent=1)
            except ValueError:
                pass
        out = [f"{head}{spec['method']} {spec['url']} -> {r.status} {r.status_text} ({ms}ms, {len(raw):,}바이트)"]
        if body:
            out += ["[보낸 본문]", str(body)[:1500]]
        out += ["[응답 헤더]"] + [f"{k}: {v[:200]}" for k, v in list(r.headers.items())[:20]]
        out += ["[응답 본문]", text[:5000] + (f"\n…({len(text):,}자 중 5,000자)" if len(text) > 5000 else "")]
        return "\n".join(out)[:9000]

    async def _element(self, head: str, page, sel: str) -> str:
        """One element in depth: box, visibility, attributes, key computed styles, and the
        event listeners attached to it (Chrome DevTools Protocol)."""
        if not sel:
            return f"{head}CSS 선택자를 주세요 (예: button#login, form)."
        try:
            info = await page.evaluate("""(sel) => {
              const e = document.querySelector(sel);
              if (!e) return null;
              const r = e.getBoundingClientRect(), cs = getComputedStyle(e);
              const keys = ['display','visibility','opacity','position','z-index','pointer-events','color','background-color','font-size','cursor','overflow'];
              return {
                tag: e.tagName.toLowerCase(), count: document.querySelectorAll(sel).length,
                attrs: [...e.attributes].map(a => a.name + '=' + a.value.slice(0, 200)),
                box: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
                inView: r.bottom > 0 && r.top < innerHeight && r.width > 0 && r.height > 0,
                style: Object.fromEntries(keys.map(k => [k, cs.getPropertyValue(k)])),
                text: (e.innerText || e.value || '').trim().slice(0, 300),
                inline: [...e.attributes].filter(a => a.name.startsWith('on')).map(a => a.name + ': ' + a.value.slice(0, 200)),
                path: (() => { const p = []; let n = e; while (n && n.nodeType === 1 && p.length < 6) { p.unshift(n.tagName.toLowerCase() + (n.id ? '#' + n.id : '') + (n.classList.length ? '.' + [...n.classList].slice(0, 2).join('.') : '')); n = n.parentElement; } return p.join(' > '); })(),
              };
            }""", sel)
        except Exception as exc:
            return f"{head}선택자 '{sel}'를 실행하지 못했습니다: {exc}"
        if not info:
            return f"{head}'{sel}'에 맞는 요소가 없습니다."
        out = [f"{head}<{info['tag']}> ({info['count']}개 중 첫 번째) {info['path']}",
               f"위치·크기 x{info['box'][0]} y{info['box'][1]} {info['box'][2]}x{info['box'][3]}, 화면에 {'보임' if info['inView'] else '안 보임'}",
               "[속성] " + (", ".join(info["attrs"]) or "(없음)"),
               "[계산된 스타일] " + ", ".join(f"{k}: {v}" for k, v in info["style"].items())]
        if info["text"]:
            out.append(f"[텍스트] {info['text']}")
        listeners: list[str] = []
        try:
            cdp = await page.context.new_cdp_session(page)
            try:
                # an object group makes the protocol return each listener's handler function
                ev = await cdp.send("Runtime.evaluate", {"expression": f"document.querySelector({json.dumps(sel)})",
                                                         "objectGroup": "deepsiki-devtools"})
                oid = (ev.get("result") or {}).get("objectId")
                if oid:
                    got = await cdp.send("DOMDebugger.getEventListeners", {"objectId": oid, "depth": 0})
                    for li in got.get("listeners", [])[:25]:
                        loc = f"{li.get('scriptId')}:{li.get('lineNumber')}"
                        src = ""
                        if li.get("handler", {}).get("objectId"):
                            fn = await cdp.send("Runtime.callFunctionOn", {
                                "objectId": li["handler"]["objectId"],
                                "functionDeclaration": "function () { return this.toString().slice(0, 300); }",
                                "returnByValue": True})
                            src = (fn.get("result") or {}).get("value") or ""
                        listeners.append(f"{li.get('type')} (스크립트 {loc}{', 캡처' if li.get('useCapture') else ''}): {src}")
            finally:
                try:
                    await cdp.send("Runtime.releaseObjectGroup", {"objectGroup": "deepsiki-devtools"})
                except Exception:
                    pass
                await cdp.detach()
        except Exception as exc:
            listeners.append(f"(리스너를 읽지 못함: {str(exc)[:150]})")
        out.append(f"[이벤트 리스너 {len([l for l in listeners if not l.startswith('(')])}개]")
        out += listeners or ["(이 요소에 직접 붙은 리스너 없음, 부모나 document에 위임됐을 수 있음)"]
        if info["inline"]:
            out += ["[인라인 핸들러]"] + info["inline"]
        return "\n".join(out)[:8000]

    async def _request_detail(self, head: str, rows: list, num: int) -> str:
        row = next((r for r in rows if r[7] == num), None)
        if not row:
            return f"{head}#{num} 요청이 기록에 없습니다. 먼저 devtools_network로 목록을 보세요."
        resp = row[6]
        out = [f"{head}#{num} {row[1]} {row[2] or 'FAIL'} {row[3]} {row[4]}"]
        if resp is None:
            return "\n".join(out + [f"실패: {row[5]}"])
        req = resp.request
        try:
            rh = await req.all_headers()
        except Exception:
            rh = dict(req.headers)
        out += ["[요청 헤더]"] + [f"{k}: {v[:300]}" for k, v in list(rh.items())[:30]]
        post = req.post_data
        if post:
            out += ["[보낸 데이터]", post[:2000]]
        out += ["[응답 헤더]"] + [f"{k}: {v[:300]}" for k, v in list(resp.headers.items())[:30]]
        text, note = await self._body_text(resp)
        out.append(f"[응답 본문] {note}")
        if text:
            if text.lstrip()[:1] in "{[":
                try:
                    text = json.dumps(json.loads(text), ensure_ascii=False, indent=1)
                except ValueError:
                    pass
            out.append(text[:5000] + (f"\n…({len(text):,}자 중 5,000자)" if len(text) > 5000 else ""))
        return "\n".join(out)[:9000]

    async def _storage(self, head: str, page, a: str) -> str:
        want = a.lower()
        out = [head.rstrip()]
        if want in ("", "cookies", "cookie", "쿠키"):
            try:
                cookies = await page.context.cookies([page.url])
            except Exception as exc:
                cookies, out = [], out + [f"쿠키를 읽지 못함: {exc}"]
            out.append(f"[쿠키 {len(cookies)}개]")
            for c in cookies[:40]:
                flags = [f for f, on in (("HttpOnly", c.get("httpOnly")), ("Secure", c.get("secure"))) if on]
                flags.append(f"SameSite={c.get('sameSite', '-')}")
                exp = c.get("expires", -1)
                exp_s = "세션" if exp in (-1, None) or exp < 0 else time.strftime("%Y-%m-%d", time.localtime(exp))
                out.append(f"{c['name']}={str(c.get('value', ''))[:120]} ({c.get('domain')}{c.get('path')}, {', '.join(flags)}, 만료 {exp_s})")
        if want in ("", "local", "localstorage", "session", "sessionstorage", "storage", "저장소", "idb", "indexeddb"):
            try:
                st = await page.evaluate("""async () => {
                  const dump = (s) => { const o = {}; for (let i = 0; i < s.length; i++) { const k = s.key(i); o[k] = (s.getItem(k) || '').slice(0, 300); } return o; };
                  let idb = [];
                  try { idb = indexedDB.databases ? (await indexedDB.databases()).map(d => d.name + ' v' + d.version) : []; } catch (e) {}
                  let sw = [];
                  try { sw = navigator.serviceWorker ? (await navigator.serviceWorker.getRegistrations()).map(r => r.scope) : []; } catch (e) {}
                  let caches_ = [];
                  try { caches_ = self.caches ? await caches.keys() : []; } catch (e) {}
                  return {local: dump(localStorage), session: dump(sessionStorage), idb, sw, caches: caches_};
                }""")
            except Exception as exc:
                return "\n".join(out + [f"저장소를 읽지 못함: {exc}"])[:7000]
            for name, label in (("local", "localStorage"), ("session", "sessionStorage")):
                if want in ("", "storage", "저장소", name, name + "storage"):
                    items = st.get(name) or {}
                    out.append(f"[{label} {len(items)}개]")
                    out += [f"{k} = {v}" for k, v in list(items.items())[:40]]
            if want in ("", "storage", "저장소", "idb", "indexeddb"):
                out.append("[IndexedDB] " + (", ".join(st.get("idb") or []) or "(없음)"))
                out.append("[서비스 워커] " + (", ".join(st.get("sw") or []) or "(없음)"))
                out.append("[Cache Storage] " + (", ".join(st.get("caches") or []) or "(없음)"))
        return "\n".join(out)[:7000]

    async def _sources(self, head: str, page, rows: list, a: str) -> str:
        """Scripts the page loaded: list them, read one, or search all of them."""
        scripts = [r for r in rows if r[3] == "script" and r[6] is not None]
        try:
            inline = await page.evaluate("() => [...document.scripts].filter(s => !s.src).map(s => s.text)")
        except Exception:
            inline = []
        m = re.match(r"^(?:search|검색|찾기)\s+(.+)$", a, re.I | re.S)
        if m:
            needle = m.group(1).strip()
            pat = re.compile(re.escape(needle), re.I)
            hits: list[str] = []
            sources = [(f"#{r[7]} {r[4][-70:]}", r[6]) for r in scripts] + [(f"인라인 {i + 1}", t) for i, t in enumerate(inline)]
            for label, src in sources:
                text = src if isinstance(src, str) else (await self._body_text(src, 3_000_000))[0]
                for mt in list(pat.finditer(text))[:6]:
                    s0, e0 = max(0, mt.start() - 120), min(len(text), mt.end() + 120)
                    line = text.count("\n", 0, mt.start()) + 1
                    hits.append(f"{label} 줄 {line}, 위치 {mt.start()}: …{text[s0:e0]}…".replace("\n", " ⏎ "))
                if len(hits) >= 30:
                    break
            return (f"{head}'{needle}' 검색: 스크립트 {len(sources)}개에서 {len(hits)}곳\n" + "\n".join(hits or ["(없음)"]))[:9000]
        m = re.match(r"^#?(\d+)(?:\s+(\d+))?$", a) or re.match(r"^인라인\s*(\d+)(?:\s+(\d+))?$", a)
        if a and (m or not a.isdigit()):
            start = int(m.group(2) or 0) if m else 0
            if a.startswith("인라인"):
                idx = int(m.group(1)) - 1
                if not 0 <= idx < len(inline):
                    return f"{head}인라인 스크립트 {idx + 1}번이 없습니다 (전체 {len(inline)}개)."
                text, label = inline[idx], f"인라인 {idx + 1}"
            else:
                row = next((r for r in scripts if (m and r[7] == int(m.group(1))) or (not m and a.lower() in r[4].lower())), None)
                if not row:
                    return f"{head}'{a}' 스크립트가 기록에 없습니다. 인자 없이 목록을 먼저 보세요."
                text, note = await self._body_text(row[6], 5_000_000)
                label = f"#{row[7]} {row[4]} ({note})"
            chunk = text[start:start + 7000]
            more = f"\n…(전체 {len(text):,}자, 다음은 '{a.split()[0]} {start + 7000}')" if start + 7000 < len(text) else ""
            return f"{head}{label}, {start:,}자부터:\n{chunk}{more}"[:9000]
        out = [f"{head}스크립트: 외부 {len(scripts)}개, 인라인 {len(inline)}개 (읽기 '#번호', '#번호 시작위치', 전체 검색 'search 단어')"]
        for r in scripts[-40:]:
            size = r[6].headers.get("content-length", "")
            out.append(f"#{r[7]} {r[2]} {r[4]}" + (f" ({int(size):,}바이트)" if size.isdigit() else ""))
        for i, t in enumerate(inline[:20]):
            out.append(f"인라인 {i + 1}: {len(t):,}자 {t.strip()[:80]!r}")
        return "\n".join(out)[:7000]

    async def _perf(self, head: str, page) -> str:
        try:
            p = await page.evaluate("""() => {
              const nav = performance.getEntriesByType('navigation')[0] || {};
              const res = performance.getEntriesByType('resource');
              const paint = Object.fromEntries(performance.getEntriesByType('paint').map(e => [e.name, Math.round(e.startTime)]));
              let lcp = null;
              try { const l = performance.getEntriesByType('largest-contentful-paint'); if (l.length) lcp = Math.round(l[l.length - 1].startTime); } catch (e) {}
              const big = res.map(r => ({u: r.name, s: r.transferSize || r.encodedBodySize || 0, d: Math.round(r.duration), t: r.initiatorType}))
                .sort((a, b) => b.s - a.s).slice(0, 12);
              const slow = res.map(r => ({u: r.name, d: Math.round(r.duration), t: r.initiatorType})).sort((a, b) => b.d - a.d).slice(0, 8);
              const mem = performance.memory ? {used: performance.memory.usedJSHeapSize, limit: performance.memory.jsHeapSizeLimit} : null;
              return {
                ttfb: Math.round(nav.responseStart || 0), dom: Math.round(nav.domContentLoadedEventEnd || 0),
                load: Math.round(nav.loadEventEnd || 0), transfer: nav.transferSize || 0, paint, lcp,
                count: res.length, total: res.reduce((a, r) => a + (r.transferSize || 0), 0), big, slow, mem,
                nodes: document.getElementsByTagName('*').length,
                longtasks: (performance.getEntriesByType('longtask') || []).length,
              };
            }""")
        except Exception as exc:
            return f"{head}성능 정보를 읽지 못했습니다: {exc}"
        kb = lambda b: f"{b / 1024:,.0f}KB"
        out = [f"{head}성능: 첫 바이트 {p['ttfb']}ms, DOM 준비 {p['dom']}ms, 로드 완료 {p['load']}ms",
               f"첫 그림 {p['paint'].get('first-paint', '-')}ms, 첫 콘텐츠 {p['paint'].get('first-contentful-paint', '-')}ms, LCP {p['lcp'] if p['lcp'] is not None else '-'}ms",
               f"리소스 {p['count']}개, 전송 {kb(p['total'])} (문서 {kb(p['transfer'])}), DOM 요소 {p['nodes']:,}개"]
        if p.get("mem"):
            out.append(f"JS 메모리 {p['mem']['used'] / 1048576:,.1f}MB / 한도 {p['mem']['limit'] / 1048576:,.0f}MB")
        out.append("[큰 리소스]")
        out += [f"{kb(r['s'])} {r['d']}ms {r['t']} {r['u'][-110:]}" for r in p["big"] if r["s"]]
        out.append("[느린 리소스]")
        out += [f"{r['d']}ms {r['t']} {r['u'][-110:]}" for r in p["slow"]]
        return "\n".join(out)[:6000]

    async def screenshot_jpeg(self) -> Optional[dict[str, Any]]:
        """The page the agent is working on, as a small JPEG (agent mode's live view).

        Never opens or connects a browser: returns None until a browser tool has run.
        """
        page = self._page
        if page is None:
            return None
        try:
            if page.is_closed():
                return None
            img = await page.screenshot(type="jpeg", quality=55, timeout=4000)
            return {"jpeg": img, "url": page.url or "", "title": (await page.title())[:80]}
        except Exception:
            return None

    async def _snapshot(self, page) -> dict[str, Any]:
        try:
            return await page.evaluate(_DOM_SNAPSHOT_JS)
        except Exception:
            return {"title": "", "url": page.url or "", "elements": [], "text": ""}

    async def _list_tabs(self, current_page) -> str:
        if not self._context:
            return ""
        lines: list[str] = []
        for i, p in enumerate(_user_pages(self._context.pages)[:12]):
            try:
                title = (await p.title())[:40] if not p.is_closed() else "(닫힘)"
                url = (p.url or "")[:60]
                mark = " (현재)" if p == current_page else ""
                lines.append(f"[{i}] {title or url}{mark}")
            except Exception:
                continue
        return "\n".join(lines)

    async def _front_page(self, page):
        """In the user's own Brave, act on the tab they are looking at, not the newest one.

        Playwright lists tabs in creation order, so "지금 페이지 요약해줘" read an empty new
        tab while GitHub was in front, and every tab reports visibilityState "visible". The
        browser's own /json list is ordered by last activation, so its first page is the one
        in front.
        """
        if self._mode not in ("cdp", "clean") or self._context is None or not self._cdp_url:
            return page
        try:
            import urllib.request

            raw = await asyncio.to_thread(
                lambda: urllib.request.urlopen(f"{self._cdp_url}/json", timeout=2).read()
            )
            # the most recently active tab that is not 딥식이's own app window
            front = next((t["id"] for t in json.loads(raw)
                          if t.get("type") == "page" and not _is_own_url(t.get("url", ""))), None)
            if not front:
                return page
            for p in _user_pages(self._context.pages):
                session = await self._context.new_cdp_session(p)
                try:
                    info = await session.send("Target.getTargetInfo")
                finally:
                    await session.detach()
                if info.get("targetInfo", {}).get("targetId") == front:
                    self._page = p
                    return p
        except Exception:
            pass
        return page

    async def open_url(self, url: str, *, mode: str, cdp_url: str) -> str:
        """Open an address in the agent's browser page (clean mode: in the separate Chrome)."""
        async with self._lock:
            page = await self._ensure_page(mode, cdp_url)
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=20000)
            except Exception as exc:
                return f"{url} 페이지를 열지 못했습니다: {exc}"
            await self._bring_visible(page)
            try:
                title = await page.title()
            except Exception:
                title = ""
            where = "깨끗한 크롬" if mode == "clean" else "브라우저"
            return f"{where}에서 {url} 페이지를 열었습니다." + (f" 제목: {title}" if title else "")

    async def _bring_visible(self, page) -> None:
        try:
            await page.bring_to_front()
        except Exception:
            pass

    async def run_goal(
        self,
        goal: str,
        *,
        mode: str = "dedicated",
        cdp_url: str = "http://127.0.0.1:9222",
        llm_call: Optional[Callable[[list[dict[str, str]]], Awaitable[str]]] = None,
        max_steps: int = 6,
    ) -> str:
        """Execute a multi-step browser goal safely and return a concise Korean result."""
        async with self._lock:
            # Fast-Path 0 (no extra browser window!): for YouTube play in dedicated mode,
            # look up the exact watch URL via HTTP and open it right in the user's OWN Brave!
            yt_q = _extract_youtube_query(goal)
            if yt_q and mode != "cdp" and os.name == "nt":
                found = await _fetch_first_youtube_video(yt_q)
                if found:
                    watch_url, vid_title = found
                    os.startfile(watch_url)
                    return f"유튜브에서 '{yt_q}' 첫 번째 영상 '{vid_title}'을 주인님 브라우저에서 바로 열었습니다."
                search_url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(yt_q)
                os.startfile(search_url)
                return f"유튜브에서 '{yt_q}' 검색 페이지를 주인님 브라우저에서 열었습니다."

            try:
                page = await self._ensure_page(mode, cdp_url)
                page = await self._front_page(page)
                await self._bring_visible(page)
                self._watch_context()  # devtools logs from here on
            except Exception as exc:
                return str(exc)

            # Fast-Path 1: Read / summarize currently open browser page
            if _PAGE_READ_RE.search(goal):
                snap = await self._snapshot(page)
                if not snap.get("text"):
                    return "현재 열린 브라우저 페이지에 읽을 내용이 없습니다."
                return (
                    f"현재 브라우저 페이지({snap.get('title') or snap.get('url')}) 내용:\n"
                    f"{snap['text'][:1000]}"
                )

            # Fast-Path 2: Direct YouTube search & play first video (any Korean word order!)
            yt_q = _extract_youtube_query(goal)
            if yt_q:
                url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(yt_q)
                await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                try:
                    first_vid = page.locator("ytd-video-renderer a#video-title").first
                    await first_vid.wait_for(state="visible", timeout=8000)
                    vid_title = (await first_vid.inner_text()).strip()
                    href = await first_vid.get_attribute("href")
                    if mode == "dedicated" and href and href.startswith("/watch") and os.name == "nt":
                        # Open directly in the user's own visible Brave Origin (with full ad-block & login!)
                        watch_url = "https://www.youtube.com" + href
                        os.startfile(watch_url)
                        return f"유튜브에서 '{yt_q}' 첫 번째 영상 '{vid_title}'을 사용자 브라우저에서 바로 열었습니다."
                    await first_vid.click()
                    await page.wait_for_timeout(800)
                    return f"유튜브에서 '{yt_q}' 검색 후 첫 번째 영상 '{vid_title}'을 재생했습니다."
                except Exception:
                    if mode == "dedicated" and os.name == "nt":
                        os.startfile(url)
                    return f"유튜브에서 '{yt_q}' 검색 결과 페이지를 열었습니다."

            # Fast-Path 3: Simple back navigation
            if re.search(r"뒤로\s*가", goal) and len(goal) < 16:
                await page.go_back(timeout=8000)
                snap = await self._snapshot(page)
                return f"이전 페이지({snap.get('title') or snap.get('url')})로 돌아갔습니다."

            if llm_call is None:
                return "브라우저 에이전트 LLM 호출 함수가 연결되지 않았습니다."

            # General Multi-Step LLM Agent Loop (capped at 8 steps, default 6)
            history_log: list[str] = []
            for step in range(1, max(1, min(8, max_steps)) + 1):
                snap = await self._snapshot(page)
                el_lines = "\n".join(
                    f"[{e['idx']}] <{e['tag']}> {e['label']}" for e in snap.get("elements", [])[:45]
                )
                tabs_block = await self._list_tabs(page)
                user_prompt = (
                    f"목표: {goal}\n"
                    f"현재 스텝: {step}/{max_steps}\n"
                    f"현재 페이지: {snap.get('title')} ({snap.get('url')})\n"
                    + (f"열린 탭:\n{tabs_block}\n" if tabs_block else "")
                    + f"이전 행동: {', '.join(history_log) if history_log else '없음'}\n"
                    f"클릭/입력/선택 가능한 요소:\n{el_lines or '(없음)'}\n"
                    f"페이지 본문 일부:\n{snap.get('text', '')[:500]}"
                )
                raw = await llm_call(
                    [
                        {"role": "system", "content": _AGENT_SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ]
                )
                act = _extract_json_action(raw)
                if not act:
                    break
                kind = str(act.get("action") or "").lower()
                print(f"[deepsiki/browser] step {step}: {act}")

                if kind == "done":
                    summary = str(act.get("summary") or "").strip()
                    return summary or f"브라우저 작업을 완료했습니다 ({snap.get('title')})."

                if kind == "goto":
                    url = str(act.get("url") or "").strip()
                    if not _is_safe_http_url(url):
                        history_log.append(f"blocked url {url}")
                        continue
                    try:
                        await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                        await page.wait_for_timeout(600)
                        history_log.append(f"goto {url}")
                    except Exception as exc:
                        history_log.append(f"goto failed: {exc}")

                elif kind in ("click", "hover"):
                    idx = act.get("index")
                    els = snap.get("elements", [])
                    if not isinstance(idx, int) or idx < 0 or idx >= len(els):
                        history_log.append(f"invalid index {idx}")
                        continue
                    label = els[idx]["label"]
                    if kind == "click" and tools_agent.is_dangerous_click_target(label):
                        return f"안전상 '{label}' 버튼 클릭은 자동 차단했습니다."
                    try:
                        box = await page.evaluate(
                            """(i) => {
                              const el = window.__dsAgentEls[i];
                              if (!el) return null;
                              el.scrollIntoView({ block: 'center', inline: 'center' });
                              const r = el.getBoundingClientRect();
                              return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height };
                            }""",
                            idx,
                        )
                        if box and box["w"] > 2 and box["h"] > 2:
                            self._mark(kind, box["x"], box["y"], label)
                            if kind == "hover":
                                await page.mouse.move(box["x"], box["y"], steps=6)
                            else:
                                await page.mouse.click(box["x"], box["y"])
                        elif kind == "click":
                            await page.evaluate("(i) => { window.__dsAgentEls[i]?.click(); }", idx)
                        await page.wait_for_timeout(750)
                        history_log.append(f"{kind} [{idx}] {label}")
                    except Exception as exc:
                        history_log.append(f"{kind} failed: {exc}")

                elif kind == "type":
                    idx = act.get("index")
                    txt = str(act.get("text") or "")[:160]
                    press_enter = bool(act.get("enter", True))
                    els = snap.get("elements", [])
                    if not isinstance(idx, int) or idx < 0 or idx >= len(els):
                        history_log.append(f"invalid index {idx}")
                        continue
                    try:
                        info = await page.evaluate(
                            """(i) => {
                              const el = window.__dsAgentEls[i];
                              if (!el) return null;
                              if ((el.type || '').toLowerCase() === 'password') return { blocked: true };
                              el.scrollIntoView({ block: 'center', inline: 'center' });
                              el.focus();
                              const r = el.getBoundingClientRect();
                              return { blocked: false, x: r.left + r.width / 2, y: r.top + r.height / 2 };
                            }""",
                            idx,
                        )
                        if not info or info.get("blocked"):
                            history_log.append("type blocked (password/missing)")
                            continue
                        self._mark("type", info["x"], info["y"], txt)
                        await page.mouse.click(info["x"], info["y"])
                        await page.keyboard.press("Control+a")
                        await page.keyboard.press("Backspace")
                        await page.keyboard.insert_text(txt)
                        if press_enter:
                            await page.keyboard.press("Enter")
                        await page.wait_for_timeout(850)
                        history_log.append(f"type '{txt}'")
                    except Exception as exc:
                        history_log.append(f"type failed: {exc}")

                elif kind == "select":
                    idx = act.get("index")
                    val = str(act.get("value") or "").strip()
                    els = snap.get("elements", [])
                    if not isinstance(idx, int) or idx < 0 or idx >= len(els) or not val:
                        history_log.append(f"invalid select {idx}")
                        continue
                    try:
                        chosen = await page.evaluate(
                            """([i, v]) => {
                              const el = window.__dsAgentEls[i];
                              if (!el || el.tagName.toLowerCase() !== 'select') return null;
                              const low = v.toLowerCase();
                              const opt = Array.from(el.options).find(
                                o => (o.text || '').trim().toLowerCase().includes(low) || (o.value || '').toLowerCase() === low
                              );
                              if (!opt) return null;
                              el.value = opt.value;
                              el.dispatchEvent(new Event('input', { bubbles: true }));
                              el.dispatchEvent(new Event('change', { bubbles: true }));
                              return opt.text || opt.value;
                            }""",
                            [idx, val],
                        )
                        await page.wait_for_timeout(600)
                        history_log.append(f"select [{idx}] {chosen or 'not-found'}")
                    except Exception as exc:
                        history_log.append(f"select failed: {exc}")

                elif kind == "press":
                    key = str(act.get("key") or "Enter").strip()
                    if key in ("Enter", "Escape", "Space", "Tab", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "Backspace"):
                        await page.keyboard.press(key)
                        await page.wait_for_timeout(500)
                        history_log.append(f"press {key}")

                elif kind == "switch_tab":
                    idx = act.get("index")
                    pages = _user_pages(self._context.pages) if self._context else []
                    if isinstance(idx, int) and 0 <= idx < len(pages):
                        page = pages[idx]
                        self._page = page
                        await self._bring_visible(page)
                        await page.wait_for_timeout(400)
                        history_log.append(f"switch_tab [{idx}]")
                    else:
                        history_log.append(f"invalid tab {idx}")

                elif kind == "new_tab":
                    url = str(act.get("url") or "").strip()
                    new_p = await self._context.new_page()
                    page = new_p
                    self._page = new_p
                    await self._bring_visible(page)
                    if _is_safe_http_url(url):
                        await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                    history_log.append(f"new_tab {url}")

                elif kind == "close_tab":
                    if len(_user_pages(self._context.pages)) > 1:
                        await page.close()
                        self._page = _user_pages(self._context.pages)[-1]
                        page = self._page
                        await self._bring_visible(page)
                        history_log.append("close_tab")

                elif kind == "wait":
                    ms = max(300, min(3000, int(act.get("ms") or 1200)))
                    await page.wait_for_timeout(ms)
                    history_log.append(f"wait {ms}ms")

                elif kind == "scroll":
                    direction = str(act.get("direction") or "down").lower()
                    dy = -600 if direction == "up" else 600
                    await page.evaluate("(d) => window.scrollBy(0, d)", dy)
                    await page.wait_for_timeout(400)
                    history_log.append(f"scroll {direction}")

                elif kind == "back":
                    try:
                        await page.go_back(timeout=8000)
                        history_log.append("back")
                    except Exception:
                        pass

            final_snap = await self._snapshot(page)
            return (
                f"브라우저 조작을 마쳤습니다. 현재 페이지: {final_snap.get('title')} "
                f"({final_snap.get('url')})\n요약 참고: {final_snap.get('text', '')[:500]}"
            )
