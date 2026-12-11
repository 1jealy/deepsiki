"""Outside access to agent mode, over Tailscale only, behind a password.

The server listens on every interface, but this gate decides who gets in:
- this PC (127.0.0.1 / ::1): everything, as before;
- Tailscale devices (100.64.0.0/10): only agent mode and the /remote mic page, and only after
  logging in;
- anyone else (the LAN, the internet): nothing.

Agent mode can run JavaScript in the user's browser, launch apps and read the clipboard, so a
remote session is as powerful as sitting at the PC: the password is long, logins are rate
limited, and the session cookie is HttpOnly.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import time
from pathlib import Path
from typing import Any, Callable

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

# Tailscale gives every device an IPv4 in 100.64.0.0/10 and an IPv6 in fd7a:115c:a1e0::/48
TAILNETS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
DENY_LOG = Path(__file__).resolve().parent.parent / "data" / "remote_gate.log"
COOKIE = "deepsiki_agent"
# what a remote device may reach once logged in
REMOTE_PATHS = ("/agent", "/static/agent.js", "/static/agent/agent.css", "/api/agent/chat", "/api/agent/live")
REMOTE_PREFIXES = ("/api/agent/chats", "/api/agent/jobs", "/api/agent/approve")  # shared conversations, running answers
# /remote: talk to the desktop Deepsiki from a phone or iPad. The mic needs HTTPS, which
# `tailscale serve` gives at https://<pc>.<tailnet>.ts.net (uvicorn reads the real client IP
# from its X-Forwarded-For, so those requests still land here as Tailscale devices).
REMOTE_PATHS += ("/remote", "/api/stt", "/api/remote/say", "/api/remote/stop")
# pages a login may return to (anything else falls back to agent mode)
LOGIN_NEXT = ("/agent", "/remote")

_fails: dict[str, list[float]] = {}


def _is_local(host: str) -> bool:
    return host in ("127.0.0.1", "::1", "localhost")


def _is_tailnet(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in net for net in TAILNETS)


def _deny(host: str, path: str, why: str) -> Response:
    # one line per refusal, so "Forbidden" on a phone can be traced to its address and path
    try:
        with DENY_LOG.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {why} {host} {path}\n")
    except OSError:
        pass
    return Response("Forbidden", status_code=403)


def ensure_secrets(load: Callable[[], dict[str, Any]], save: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
    """Create the remote password and cookie secret on first run."""
    cfg = load()
    changed = {}
    if not cfg.get("remote_access_password"):
        changed["remote_access_password"] = secrets.token_urlsafe(12)
    if not cfg.get("remote_session_secret"):
        changed["remote_session_secret"] = secrets.token_hex(32)
    if changed:
        cfg = save(changed)
    return cfg


def _session_token(cfg: dict[str, Any]) -> str:
    # tied to the password: changing the password logs every device out
    key = str(cfg.get("remote_session_secret") or "").encode()
    return hmac.new(key, str(cfg.get("remote_access_password") or "").encode(), hashlib.sha256).hexdigest()


def _too_many_fails(ip: str) -> bool:
    now = time.time()
    recent = [t for t in _fails.get(ip, []) if now - t < 600]
    _fails[ip] = recent
    return len(recent) >= 8


_LOGIN_PAGE = """<!DOCTYPE html><html lang="ko"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>딥식이 에이전트 로그인</title>
<style>
 body{margin:0;min-height:100vh;display:grid;place-items:center;background:#111214;color:#e6e7ea;
   font:15px/1.6 "Pretendard","Malgun Gothic",system-ui,sans-serif}
 form{width:min(340px,88vw);display:grid;gap:12px}
 h1{font-size:18px;margin:0 0 4px}
 input{height:44px;padding:0 12px;border-radius:10px;border:1px solid #2a2c31;background:#17181b;color:inherit;font:inherit}
 button{height:44px;border:none;border-radius:10px;background:#4c8dff;color:#fff;font:inherit;font-weight:600;cursor:pointer}
 input:focus-visible,button:focus-visible{outline:2px solid #4c8dff;outline-offset:2px}
 p{margin:0;color:#ff7b72;font-size:13px}
</style></head><body>
<form method="post" action="/agent/login">
 <input type="hidden" name="next" value="__NEXT__">
 <h1>딥식이 에이전트</h1>
 <input type="password" name="password" placeholder="비밀번호" autocomplete="current-password" autofocus required>
 <button type="submit">들어가기</button>
 __MSG__
</form></body></html>"""


def install(app: Any, load_settings: Callable[[], dict[str, Any]]) -> None:
    @app.middleware("http")
    async def remote_gate(request: Request, call_next):
        host = request.client.host if request.client else ""
        if _is_local(host):
            return await call_next(request)
        path = request.url.path
        if not _is_tailnet(host):
            return _deny(host, path, "not-tailnet")
        if path == "/agent/login":
            return await call_next(request)
        if path not in REMOTE_PATHS and not path.startswith(REMOTE_PREFIXES):
            return _deny(host, path, "path-not-allowed")
        cfg = load_settings()
        token = request.cookies.get(COOKIE, "")
        if not token or not hmac.compare_digest(token, _session_token(cfg)):
            if path in LOGIN_NEXT:
                return RedirectResponse(f"/agent/login?next={path}", status_code=303)
            return JSONResponse({"detail": "login required"}, status_code=401)
        return await call_next(request)

    def _page(msg: str, next_path: str) -> str:
        return _LOGIN_PAGE.replace("__MSG__", msg).replace("__NEXT__", next_path if next_path in LOGIN_NEXT else "/agent")

    @app.get("/agent/login")
    async def login_page(next: str = "/agent"):
        return HTMLResponse(_page("", next), headers={"Cache-Control": "no-store"})

    @app.post("/agent/login")
    async def login(request: Request):
        host = request.client.host if request.client else ""
        if _too_many_fails(host):
            msg = "<p>실패가 너무 많아요. 10분 뒤에 다시 시도하세요.</p>"
            return HTMLResponse(_page(msg, "/agent"), status_code=429)
        form = await request.body()
        from urllib.parse import parse_qs

        fields = parse_qs(form.decode("utf-8", "ignore"))
        given = (fields.get("password") or [""])[0]
        next_path = (fields.get("next") or ["/agent"])[0]
        if next_path not in LOGIN_NEXT:
            next_path = "/agent"
        cfg = load_settings()
        if not hmac.compare_digest(given.encode(), str(cfg.get("remote_access_password") or "").encode()):
            _fails.setdefault(host, []).append(time.time())
            msg = "<p>비밀번호가 맞지 않아요.</p>"
            return HTMLResponse(_page(msg, next_path), status_code=401)
        _fails.pop(host, None)
        resp = RedirectResponse(next_path, status_code=303)
        resp.set_cookie(
            COOKIE, _session_token(cfg), max_age=30 * 24 * 3600, httponly=True, samesite="strict", path="/"
        )
        return resp
