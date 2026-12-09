"""Deepsiki Dual-Mode Playwright Browser Agent (Dedicated Window + Existing Browser CDP).

Supports two seamless modes selectable in Settings:
  1. "dedicated" (default): Launches a dedicated Chromium/Brave/Edge window with persistent
     profile (`deepsiki_app/data/browser_profile`) so cookies/logins are kept without
     touching the user's personal browser tabs.
  2. "cdp": Connects directly to the user's running Brave/Chrome via Chrome DevTools
     Protocol (`http://127.0.0.1:9222`, launched with `--remote-debugging-port=9222`).

Safety Guardrails:
  - Hard 5-step maximum per user request
  - Blocks clicking elements containing destructive/financial keywords (삭제, 결제, 송금, etc.)
  - Blocks typing into password fields (<input type="password">)
  - Blocks non-HTTP(S) schemes (file://, chrome://, javascript:)
"""

from __future__ import annotations

import asyncio
import json
import os
import re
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
  const sel = 'a[href], button, input:not([type="hidden"]), textarea, [role="button"], [role="link"]';
  const nodes = document.querySelectorAll(sel);
  for (const el of nodes) {
    if (els.length >= 35) break;
    const rect = el.getBoundingClientRect();
    if (rect.width < 8 || rect.height < 8) continue;
    if (rect.bottom < 0 || rect.top > window.innerHeight + 120) continue;
    const style = window.getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none' || style.opacity === '0') continue;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && type === 'password') continue; // never expose password inputs
    const label = (
      el.innerText ||
      el.getAttribute('aria-label') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('title') ||
      el.value ||
      ''
    ).replace(/\s+/g, ' ').trim().slice(0, 60);
    if (!label && tag !== 'input' && tag !== 'textarea') continue;
    const idx = window.__dsAgentEls.length;
    window.__dsAgentEls.push(el);
    els.push({ idx, tag, type, label: label || '(입력창)' });
  }
  const mainText = (document.body ? document.body.innerText : '')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 1200);
  return {
    title: document.title || '',
    url: location.href || '',
    elements: els,
    text: mainText,
  };
}"""

_BROWSER_AGENT_RE = re.compile(
    r"(?:브라우저(?:로|에서)|웹\s*페이지|이\s*페이지|지금\s*페이지|방금\s*연\s*페이지|"
    r"페이지\s*(?:요약|읽어|정리|내용)|사이트\s*(?:들어가|열어서|가서|요약)|"
    r"유튜브(?:에서|로)?.*(?:첫\s*번째|바로\s*틀어|재생해|틀어\s*줘|틀어줘)|"
    r"들어가서.*(?:눌러|클릭|검색|읽어|찾아|요약|틀어)|"
    r"열어서.*(?:눌러|클릭|검색|읽어|찾아|요약|틀어)|"
    r"링크\s*(?:눌러|클릭|열어)|뒤로\s*가)"
)

_PAGE_READ_RE = re.compile(
    r"(?:이\s*페이지|지금\s*페이지|방금\s*연\s*페이지|현재\s*페이지|기사|웹\s*페이지).*(?:요약|읽어|정리|뭐야|내용)"
)

_YT_PLAY_RE = re.compile(
    r"유튜브(?:에서|로)?\s*(.+?)\s*(?:첫\s*번째\s*영상\s*)?(?:바로\s*)?(?:틀어\s*줘|틀어줘|재생해\s*줘|재생해줘|틀어)"
)

_AGENT_SYSTEM_PROMPT = """너는 브라우저 조작 에이전트야. 사용자의 목표를 달성하기 위해 현재 웹페이지의 DOM 목록을 보고 **딱 하나의 JSON 행동**만 출력해.
가능한 행동:
- {"action":"goto","url":"https://..."}
- {"action":"click","index":번호}
- {"action":"type","index":번호,"text":"입력할 텍스트","enter":true}
- {"action":"scroll","direction":"down"}
- {"action":"back"}
- {"action":"done","summary":"완료 결과 또는 페이지 핵심 요약(한국어 1~2문장)"}

규칙:
- 반드시 JSON 객체 하나만 출력해 (마크다운·설명 금지).
- 목표를 이미 달성했거나 페이지 내용을 읽었으면 즉시 {"action":"done","summary":"..."}를 출력해.
- 결제·구매·삭제·송금·로그인 버튼은 절대 클릭하지 마."""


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

    async def close(self) -> None:
        try:
            if self._context is not None and self._mode == "dedicated":
                await self._context.close()
        except Exception:
            pass
        try:
            if self._browser is not None and self._mode == "cdp":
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
                    return self._page
            except Exception:
                pass
            await self.close()

        self._pw = await async_playwright().start()
        self._mode = mode
        self._cdp_url = cdp_url

        if mode == "cdp":
            try:
                self._browser = await self._pw.chromium.connect_over_cdp(cdp_url, timeout=4000)
            except Exception as exc:
                await self.close()
                raise RuntimeError(
                    f"기존 브라우저 CDP({cdp_url}) 연결 실패. "
                    f"Brave/Chrome을 --remote-debugging-port=9222 옵션으로 실행하거나, "
                    f"설정에서 '전용 창' 모드를 선택해 주세요. ({exc})"
                ) from exc
            contexts = self._browser.contexts
            self._context = contexts[0] if contexts else await self._browser.new_context()
            pages = self._context.pages
            self._page = pages[-1] if pages else await self._context.new_page()
            return self._page

        # Dedicated persistent browser window using already-installed Brave/Chrome/Edge
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        exe = find_browser_executable()
        launch_kwargs: dict[str, Any] = {
            "user_data_dir": str(self.profile_dir),
            "headless": False,
            "viewport": None,
            "args": ["--start-maximized", "--no-first-run", "--no-default-browser-check"],
        }
        if exe:
            launch_kwargs["executable_path"] = exe
        self._context = await self._pw.chromium.launch_persistent_context(**launch_kwargs)
        pages = self._context.pages
        self._page = pages[0] if pages else await self._context.new_page()
        try:
            await self._page.bring_to_front()
        except Exception:
            pass
        return self._page

    async def _snapshot(self, page) -> dict[str, Any]:
        try:
            return await page.evaluate(_DOM_SNAPSHOT_JS)
        except Exception:
            return {"title": "", "url": page.url or "", "elements": [], "text": ""}

    async def run_goal(
        self,
        goal: str,
        *,
        mode: str = "dedicated",
        cdp_url: str = "http://127.0.0.1:9222",
        llm_call: Optional[Callable[[list[dict[str, str]]], Awaitable[str]]] = None,
        max_steps: int = 5,
    ) -> str:
        """Execute a multi-step browser goal safely and return a concise Korean result."""
        async with self._lock:
            try:
                page = await self._ensure_page(mode, cdp_url)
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

            # Fast-Path 2: Direct YouTube search & play first video
            m_yt = _YT_PLAY_RE.search(goal)
            if m_yt:
                q = re.sub(r"(?:영상|노래|음악|좀|한번)$", "", m_yt.group(1)).strip()
                if q:
                    url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q)
                    await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                    try:
                        first_vid = page.locator("ytd-video-renderer a#video-title").first
                        await first_vid.wait_for(state="visible", timeout=8000)
                        vid_title = (await first_vid.inner_text()).strip()
                        await first_vid.click()
                        await page.wait_for_timeout(800)
                        return f"유튜브에서 '{q}' 검색 후 첫 번째 영상 '{vid_title}'을 재생했습니다."
                    except Exception:
                        return f"유튜브에서 '{q}' 검색 결과 페이지를 열었습니다."

            # Fast-Path 3: Simple back navigation
            if re.search(r"뒤로\s*가", goal) and len(goal) < 16:
                await page.go_back(timeout=8000)
                snap = await self._snapshot(page)
                return f"이전 페이지({snap.get('title') or snap.get('url')})로 돌아갔습니다."

            if llm_call is None:
                return "브라우저 에이전트 LLM 호출 함수가 연결되지 않았습니다."

            # General Multi-Step LLM Agent Loop (capped at max_steps)
            history_log: list[str] = []
            for step in range(1, max(1, min(5, max_steps)) + 1):
                snap = await self._snapshot(page)
                el_lines = "\n".join(
                    f"[{e['idx']}] <{e['tag']}> {e['label']}" for e in snap.get("elements", [])[:35]
                )
                user_prompt = (
                    f"목표: {goal}\n"
                    f"현재 스텝: {step}/{max_steps}\n"
                    f"현재 페이지: {snap.get('title')} ({snap.get('url')})\n"
                    f"이전 행동: {', '.join(history_log) if history_log else '없음'}\n"
                    f"클릭/입력 가능한 요소:\n{el_lines or '(없음)'}\n"
                    f"페이지 본문 일부:\n{snap.get('text', '')[:650]}"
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

                elif kind == "click":
                    idx = act.get("index")
                    els = snap.get("elements", [])
                    if not isinstance(idx, int) or idx < 0 or idx >= len(els):
                        history_log.append(f"invalid index {idx}")
                        continue
                    label = els[idx]["label"]
                    if tools_agent.is_dangerous_click_target(label):
                        return f"안전상 '{label}' 버튼 클릭은 자동 차단했습니다."
                    try:
                        await page.evaluate("(i) => { window.__dsAgentEls[i]?.click(); }", idx)
                        await page.wait_for_timeout(900)
                        history_log.append(f"click [{idx}] {label}")
                    except Exception as exc:
                        history_log.append(f"click failed: {exc}")

                elif kind == "type":
                    idx = act.get("index")
                    txt = str(act.get("text") or "")[:120]
                    press_enter = bool(act.get("enter", True))
                    els = snap.get("elements", [])
                    if not isinstance(idx, int) or idx < 0 or idx >= len(els):
                        history_log.append(f"invalid index {idx}")
                        continue
                    try:
                        await page.evaluate(
                            """([i, val]) => {
                              const el = window.__dsAgentEls[i];
                              if (!el || (el.type || '').toLowerCase() === 'password') return;
                              el.focus();
                              el.value = val;
                              el.dispatchEvent(new Event('input', { bubbles: true }));
                              el.dispatchEvent(new Event('change', { bubbles: true }));
                            }""",
                            [idx, txt],
                        )
                        if press_enter:
                            await page.keyboard.press("Enter")
                        await page.wait_for_timeout(900)
                        history_log.append(f"type '{txt}'")
                    except Exception as exc:
                        history_log.append(f"type failed: {exc}")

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
