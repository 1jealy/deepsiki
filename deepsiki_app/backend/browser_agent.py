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


def _pick_best_page(pages: list[Any]):
    """Pick the most recent normal user tab, skipping devtools/extension background pages."""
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
        # DevTools-style logs per page (agent mode's devtools tools), filled by listeners
        self._devlogs: dict[int, dict[str, Any]] = {}
        self._watched_context: Any = None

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
                    if self._mode == "cdp" and self._context is not None:
                        picked = _pick_best_page(self._context.pages)
                        if picked is not None and picked != self._page:
                            self._page = picked
                    return self._page
            except Exception:
                pass
            await self.close()

        self._pw = await async_playwright().start()
        self._mode = mode
        self._cdp_url = cdp_url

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
            self._page = _pick_best_page(pages) if pages else await self._context.new_page()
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
                self._page = _pick_best_page(pages) if pages else await self._context.new_page()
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
        self._page = _pick_best_page(pages) if pages else await self._context.new_page()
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

        log = {"console": deque(maxlen=300), "network": deque(maxlen=400), "doc_headers": {}, "since": time.time()}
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
                log["network"].append(
                    (time.time(), req.method, resp.status, req.resource_type, resp.url[:200], "")
                )
                if req.resource_type == "document" and req.frame == page.main_frame:
                    log["doc_headers"] = {"url": resp.url, "status": resp.status, "headers": dict(resp.headers)}
            except Exception:
                pass

        def on_failed(req):
            try:
                log["network"].append(
                    (time.time(), req.method, 0, req.resource_type, req.url[:200], req.failure or "failed")
                )
            except Exception:
                pass

        def on_close(_p=None):
            self._devlogs.pop(key, None)

        page.on("console", on_console)
        page.on("pageerror", on_pageerror)
        page.on("response", on_response)
        page.on("requestfailed", on_failed)
        page.on("close", on_close)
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
        """DevTools for the agent: kind is console, network, dom (read) or eval (runs JS)."""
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
            if kind in ("console", "network") and re.search(r"새로\s*고침|reload|refresh", a, re.I):
                # load-time errors and requests happen before anyone listens: reload once
                for k in ("console", "network"):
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
                if a:
                    rows = [r for r in rows if a.lower() in r[4].lower() or a.lower() == r[3]]
                bad = [r for r in rows if r[2] == 0 or r[2] >= 400]
                by_type: dict[str, int] = {}
                for r in rows:
                    by_type[r[3]] = by_type.get(r[3], 0) + 1
                fmt = lambda r: f"{r[1]} {r[2] or 'FAIL'} {r[3]} {r[4]}" + (f" ({r[5]})" if r[5] else "")
                out = [f"{head}네트워크: 요청 {len(rows)}개, 실패·오류 {len(bad)}개 ({note})",
                       "종류별: " + ", ".join(f"{k} {v}" for k, v in sorted(by_type.items(), key=lambda x: -x[1]))]
                if bad:
                    out += ["[실패·오류 요청]"] + [fmt(r) for r in bad[-30:]]
                out += ["[최근 요청]"] + [fmt(r) for r in rows[-30:]]
                return "\n".join(out)[:6000]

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
        for i, p in enumerate(self._context.pages[:12]):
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
        if self._mode != "cdp" or self._context is None or not self._cdp_url:
            return page
        try:
            import urllib.request

            raw = await asyncio.to_thread(
                lambda: urllib.request.urlopen(f"{self._cdp_url}/json", timeout=2).read()
            )
            front = next((t["id"] for t in json.loads(raw) if t.get("type") == "page"), None)
            if not front:
                return page
            for p in self._context.pages:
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
                    pages = self._context.pages if self._context else []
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
                    if len(self._context.pages) > 1:
                        await page.close()
                        self._page = self._context.pages[-1]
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
