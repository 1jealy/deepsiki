"""Agent mode: a text chat with 딥식이 that thinks before answering and calls tools on its own.

Separate from the voice companion: no TTS, no Live2D, no shared history. The page
(static/agent.html) keeps its own conversations and sends the whole thread each turn;
this module runs the loop: LLM (reasoning on) -> tool calls -> results -> LLM ... -> answer,
streaming every step to the page as server-sent events.

Tools are the companion's own (app._execute_llm_tool) plus fetch_url, exposed through the
OpenAI function-calling format. app.py wires it up with init(...) and include_router(router).
"""
from __future__ import annotations

import html
import json
import re
import time
from typing import Any, Awaitable, Callable, Optional

import aiohttp
from fastapi import APIRouter
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

router = APIRouter()

_deps: dict[str, Any] = {}

MAX_STEPS = 8  # tool rounds per answer
EFFORTS = ("off", "low", "high", "max")


def init(
    *,
    load_settings: Callable[[], dict[str, Any]],
    is_local_llm: Callable[[dict[str, Any]], bool],
    execute_tool: Callable[[str, str, dict[str, Any], bool], Awaitable[str]],
    time_note: Callable[[], str],
    static_dir: Any,
) -> None:
    _deps.update(
        load_settings=load_settings,
        is_local_llm=is_local_llm,
        execute_tool=execute_tool,
        time_note=time_note,
        static_dir=static_dir,
    )


def _fn(name: str, desc: str, arg_desc: str, required: bool = True) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": {"arg": {"type": "string", "description": arg_desc}},
                "required": ["arg"] if required else [],
            },
        },
    }


TOOLS = [
    _fn("web_search", "웹 검색. 최신 정보·사실 확인이 필요할 때.", "검색어"),
    _fn("fetch_url", "웹 페이지 본문 텍스트를 가져온다. 검색 결과의 링크를 자세히 읽을 때.", "http(s) URL"),
    _fn("browser_read", "주인님 브라우저에 지금 열린 페이지를 읽고 요약한다.", "무엇을 볼지 (비워도 됨)", False),
    _fn("browser_goal", "주인님 브라우저에서 URL을 열거나 클릭·입력 같은 작업을 한다.", "URL 또는 할 일"),
    _fn("youtube_play", "유튜브에서 검색해 첫 영상을 재생한다.", "검색어"),
    _fn("launch_app", "PC 앱이나 사이트를 연다.", "앱 또는 사이트 이름"),
    _fn("sys_status", "이 PC의 CPU·RAM·GPU·온도·포트·프로세스 상태.", "all, ram, gpu, cpu, temp, ports, procs 중 하나", False),
    _fn("git_status", "딥식이 프로젝트 폴더의 Git 상태 요약.", "비워도 됨", False),
    _fn("clipboard_read", "주인님 클립보드의 텍스트를 읽는다.", "비워도 됨", False),
    _fn("media", "볼륨·재생 제어.", "up, down, mute, play_pause, next, prev 중 하나"),
    _fn("timer", "타이머를 건다. 시간이 되면 딥식이가 말로 알린다.", "예: '10분 라면'"),
    _fn("terminal_watch", "터미널·로그·프로세스 감시를 시작/중지/조회한다.", "예: 'status', 'log auto', 'stop all'"),
]

SYSTEM_PROMPT = (
    "너는 '딥식이'의 에이전트 모드다. 음성 대화가 아니라 텍스트로 일을 처리하는 모드라서, "
    "짧게 말할 필요 없이 정확하고 충분히 자세하게 답한다. 주인님을 '주인님'이라고 부르고 존댓말을 쓴다.\n"
    "- 모르는 것, 최신 정보, PC 상태처럼 확인이 필요한 것은 도구로 확인하고 답한다. 여러 번 써도 된다.\n"
    "- 도구 결과에 없는 사실·수치·링크를 지어내지 않는다. 확인 못 한 것은 못 했다고 말한다.\n"
    "- 검색 결과로 답했으면 출처 링크를 마지막에 붙인다.\n"
    "- 답은 마크다운으로 정리한다 (제목, 목록, 표, 코드 블록).\n"
    "- 한국어로 답한다."
)


def _target(cfg: dict[str, Any]) -> tuple[str, dict[str, str], str, bool]:
    local = _deps["is_local_llm"](cfg)
    if local:
        base = str(cfg.get("local_llm_url") or "http://127.0.0.1:8080/v1").rstrip("/")
        model = str(cfg.get("local_llm_model") or "gemma-4-E4B-it-Q4_K_M")
        key = ""
    else:
        base = str(cfg.get("api_llm_url") or "https://api.deepseek.com/v1").rstrip("/")
        model = str(cfg.get("api_llm_model") or "deepseek-flash")
        key = str(cfg.get("api_llm_key") or "")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return f"{base}/chat/completions", headers, model, local


async def _fetch_url(url: str) -> str:
    if not re.match(r"^https?://", url.strip(), re.I):
        return "http(s) 주소만 읽을 수 있습니다."
    try:
        timeout = aiohttp.ClientTimeout(total=20)
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.get(url.strip(), allow_redirects=True) as r:
                if r.status != 200:
                    return f"페이지를 읽지 못했습니다 (HTTP {r.status})."
                raw = await r.content.read(2_000_000)
                text = raw.decode(r.charset or "utf-8", "replace")
    except Exception as exc:
        return f"페이지를 읽지 못했습니다: {exc}"
    text = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    return text[:6000] or "본문 텍스트가 없습니다."


async def _run_tool(name: str, args_json: str, cfg: dict[str, Any]) -> str:
    try:
        args = json.loads(args_json or "{}")
        arg = str(args.get("arg", "")) if isinstance(args, dict) else str(args)
    except Exception:
        arg = args_json or ""
    if name == "fetch_url":
        return await _fetch_url(arg)
    if name not in {t["function"]["name"] for t in TOOLS}:
        return f"알 수 없는 도구: {name}"
    try:
        return await _deps["execute_tool"](name, arg, cfg, False)
    except Exception as exc:
        return f"도구 실행 오류: {exc}"


class AgentMessage(BaseModel):
    role: str
    content: str


class AgentChatRequest(BaseModel):
    messages: list[AgentMessage]
    effort: Optional[str] = None


def _sse(obj: dict[str, Any]) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


async def _agent_stream(req: AgentChatRequest):
    cfg = _deps["load_settings"]()
    endpoint, headers, model, local = _target(cfg)
    effort = (req.effort or cfg.get("agent_reasoning_effort") or "high").lower()
    if effort not in EFFORTS:
        effort = "high"

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": f"{SYSTEM_PROMPT}\n\n[{_deps['time_note']()}]"}
    ]
    for m in req.messages[-40:]:
        if m.role in ("user", "assistant") and m.content.strip():
            messages.append({"role": m.role, "content": m.content})

    yield _sse({"type": "meta", "model": model, "local": local, "effort": effort})
    # The local llama-server (8k context) gets shorter tool results and output than the API.
    result_cap = 3000 if local else 8000
    t0 = time.perf_counter()
    timeout = aiohttp.ClientTimeout(total=300, sock_read=180)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for step in range(MAX_STEPS + 1):
            payload: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "stream": True,
                "max_tokens": 3072 if local else 16384,
                "temperature": 0.6,
            }
            if step < MAX_STEPS:
                payload["tools"] = TOOLS
            if local:
                # The launcher starts llama-server with --reasoning off for the voice chat;
                # Qwen's template still takes enable_thinking per request (reasoning_effort -> 500).
                payload["chat_template_kwargs"] = {"enable_thinking": effort != "off"}
            else:
                if effort == "off":
                    payload["thinking"] = {"type": "disabled"}
                else:
                    payload["reasoning_effort"] = effort
            reasoning, content = "", ""
            calls: dict[int, dict[str, str]] = {}
            try:
                async with session.post(endpoint, json=payload, headers=headers) as resp:
                    if resp.status != 200:
                        body = (await resp.text())[:400]
                        yield _sse({"type": "error", "text": f"LLM HTTP {resp.status}: {body}"})
                        return
                    async for raw_line in resp.content:
                        line = raw_line.decode("utf-8", "ignore").strip()
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except Exception:
                            continue
                        for ch in chunk.get("choices") or []:
                            d = ch.get("delta") or {}
                            r = d.get("reasoning_content") or d.get("reasoning")
                            if r:
                                reasoning += r
                                yield _sse({"type": "thinking", "text": r})
                            if d.get("content"):
                                content += d["content"]
                                yield _sse({"type": "content", "text": d["content"]})
                            for tc in d.get("tool_calls") or []:
                                c = calls.setdefault(int(tc.get("index", 0)), {"id": "", "name": "", "args": ""})
                                c["id"] = tc.get("id") or c["id"]
                                fn = tc.get("function") or {}
                                c["name"] += fn.get("name") or ""
                                c["args"] += fn.get("arguments") or ""
            except Exception as exc:
                yield _sse({"type": "error", "text": f"LLM 연결 오류: {exc}"})
                return

            if not calls:
                yield _sse({"type": "done", "seconds": round(time.perf_counter() - t0, 1), "steps": step})
                return

            assistant: dict[str, Any] = {
                "role": "assistant",
                "content": content or None,
                "tool_calls": [
                    {
                        "id": c["id"] or f"call_{step}_{i}",
                        "type": "function",
                        "function": {"name": c["name"], "arguments": c["args"] or "{}"},
                    }
                    for i, c in sorted(calls.items())
                ],
            }
            if reasoning:
                # DeepSeek's thinking mode needs the reasoning sent back inside a tool-call turn.
                assistant["reasoning_content"] = reasoning
            messages.append(assistant)
            for tc in assistant["tool_calls"]:
                name, args = tc["function"]["name"], tc["function"]["arguments"]
                yield _sse({"type": "tool_call", "id": tc["id"], "name": name, "args": args})
                result = await _run_tool(name, args, cfg)
                yield _sse({"type": "tool_result", "id": tc["id"], "name": name, "text": result[:3000]})
                messages.append({"role": "tool", "tool_call_id": tc["id"], "content": result[:result_cap]})
    yield _sse({"type": "done", "seconds": round(time.perf_counter() - t0, 1), "steps": MAX_STEPS})


@router.post("/api/agent/chat")
async def agent_chat(req: AgentChatRequest):
    return StreamingResponse(
        _agent_stream(req),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/agent")
async def agent_page():
    return FileResponse(_deps["static_dir"] / "agent.html", headers={"Cache-Control": "no-cache"})
