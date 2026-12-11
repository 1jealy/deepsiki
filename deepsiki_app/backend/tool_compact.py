"""Shrink a tool's output before it goes back to the LLM.

On the local model every character of a tool result is prompt the model has to read
(~40 tokens/s on this PC), so a 6000-character terminal dump costs a minute per step.
What the user sees in the agent panel is not touched: only the copy sent to the model.

Order: lossless first (compact JSON, blank lines, trailing spaces), then lossy only if
still over the cap (long URL query strings, then head + error lines + tail).
"""
from __future__ import annotations

import json
import re

_URL_QUERY = re.compile(r"(https?://[^\s?\"']+)\?([^\s\"']{60,})")
_IMPORTANT = re.compile(r"error|fail|exception|traceback|denied|refused|not found|warn|"
                        r"\b[45]\d\d\b|오류|실패|거부|없음", re.I)
_BLANKS = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)+")


def _compact_json_block(text: str) -> str:
    """Re-serialize pretty-printed JSON compactly ('$ cmd' line kept). Lossless."""
    head, sep, body = text.partition("\n") if text.startswith("$ ") else ("", "", text)
    b = body.strip()
    if not b or b[0] not in "[{":
        return text
    try:
        data = json.loads(b)
    except ValueError:
        return text
    out = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return head + sep + out if len(out) < len(b) else text


def _shorten_queries(text: str) -> str:
    return _URL_QUERY.sub(lambda m: f"{m.group(1)}?{m.group(2)[:40]}…", text)


def _head_errors_tail(text: str, cap: int) -> str:
    lines = text.split("\n")
    budget_head, budget_tail = cap * 2 // 5, cap // 4
    head, used = [], 0
    for i, ln in enumerate(lines):
        if used + len(ln) + 1 > budget_head:
            break
        head.append(ln); used += len(ln) + 1
    start = len(head)
    tail, used = [], 0
    for ln in reversed(lines[start:]):
        if used + len(ln) + 1 > budget_tail:
            break
        tail.append(ln); used += len(ln) + 1
    tail.reverse()
    middle = lines[start:len(lines) - len(tail)]
    room = cap - sum(len(x) + 1 for x in head + tail) - 60
    picked = []
    for ln in middle:
        if _IMPORTANT.search(ln) and room > 0:
            ln = ln[:300]
            picked.append(ln); room -= len(ln) + 1
    cut = len(middle) - len(picked)
    note = [f"… ({cut}줄 생략, 오류·실패 줄만 남김) …"] if cut else []
    return "\n".join(head + note + picked + (["…"] if picked and tail else []) + tail)


# page / search text: reading order matters, so over the cap it is cut at the end
# instead of keeping head + error lines + tail
PROSE_TOOLS = {"fetch_url", "web_search", "news_search", "browser_read", "browser_goal"}


def compact_tool_result(text: str, cap: int, name: str = "") -> str:
    if not text:
        return text
    t = _compact_json_block(text)
    t = "\n".join(ln.rstrip() for ln in t.split("\n"))
    t = _BLANKS.sub("\n\n", t)
    if len(t) <= cap:
        return t
    t = _shorten_queries(t)
    if len(t) <= cap:
        return t
    if name in PROSE_TOOLS:
        return t[:cap - 2].rstrip() + " …"
    t = _head_errors_tail(t, cap)
    return t[:cap]
