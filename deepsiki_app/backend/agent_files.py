"""Read-only file access for agent mode: PDF text, folder listings and file reading.

These run without the approval prompt terminal_run needs, so they only ever read, and they refuse
places that hold secrets (keys, passwords, browser profiles, 딥식이's own settings with its API
key): a page the agent reads could ask it to fetch those and send them somewhere.
"""
from __future__ import annotations

import fnmatch
import io
import os
import re
import time
from pathlib import Path

PDF_MAX_BYTES = 40_000_000
PDF_MAX_PAGES = 300
TEXT_MAX_BYTES = 20_000_000
LIST_MAX = 200

# file names and folders that hold secrets; matched on the lower-case path
_SECRET_NAMES = (
    ".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12", "*.kdbx", "*.ppk", "id_rsa*", "id_ed25519*",
    "id_ecdsa*", "id_dsa*", "credentials*", "*secret*", "*password*", "token", "token.*", "*.token", "*_token*", "*-token*", ".netrc", ".npmrc", ".pypirc",
    ".git-credentials", "login data*", "cookies", "cookies-journal", "web data", "local state",
    "key3.db", "key4.db", "logins.json", "*.sqlite-wal",
)
_SECRET_DIRS = (
    "/.ssh/", "/.gnupg/", "/.aws/", "/.azure/", "/.kube/", "/.docker/", "/.config/gcloud/",
    "/appdata/roaming/microsoft/credentials/", "/appdata/roaming/microsoft/protect/",
    "/appdata/local/microsoft/credentials/", "/bravedeepsiki/", "/user data/", "/browser_profile/",
    "/chrome_clean_profile/", "/deepsiki_app/data/", "/windows/system32/config/",
)
_TEXT_EXT = {
    ".txt", ".md", ".markdown", ".rst", ".log", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".conf", ".xml", ".html", ".htm", ".css", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".py",
    ".ps1", ".bat", ".cmd", ".sh", ".c", ".h", ".cpp", ".hpp", ".cs", ".java", ".kt", ".go", ".rs", ".rb",
    ".php", ".lua", ".sql", ".vue", ".svelte", ".srt", ".vtt", ".tex", ".gitignore", ".editorconfig",
}


def _norm(path: Path) -> str:
    return "/" + str(path).replace("\\", "/").lower().lstrip("/") + ("/" if path.is_dir() else "")


def is_secret(path: Path) -> bool:
    p = _norm(path)
    if any(d in p + ("" if p.endswith("/") else "/") for d in _SECRET_DIRS):
        return True
    name = path.name.lower()
    return any(fnmatch.fnmatch(name, pat) for pat in _SECRET_NAMES)


def resolve(arg: str) -> tuple[Path | None, str]:
    """(path, rest of the argument) from 'C:/x/y.pdf 3000' style arguments; quotes allowed."""
    arg = (arg or "").strip()
    if not arg:
        return None, ""
    m = re.match(r'^"([^"]+)"\s*(.*)$', arg) or re.match(r"^'([^']+)'\s*(.*)$", arg)
    if m:
        raw, rest = m.group(1), m.group(2)
    else:
        # the longest prefix that exists wins, so paths with spaces work without quotes
        parts = arg.split(" ")
        raw, rest = arg, ""
        for i in range(len(parts), 0, -1):
            cand = " ".join(parts[:i])
            if Path(os.path.expandvars(os.path.expanduser(cand))).exists():
                raw, rest = cand, " ".join(parts[i:])
                break
    p = Path(os.path.expandvars(os.path.expanduser(raw.strip())))
    try:
        p = p.resolve()
    except OSError:
        pass
    return p, rest.strip()


def pdf_text(data: bytes, start_page: int = 1) -> str:
    """Text of a PDF from start_page on, each page marked, for the model to read."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return "PDF를 읽을 모듈(pypdf)이 없습니다."
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                return "암호가 걸린 PDF라 읽지 못했습니다."
        n = len(reader.pages)
    except Exception as exc:
        return f"PDF를 열지 못했습니다: {exc}"
    meta = ""
    try:
        title = (reader.metadata or {}).get("/Title")
        if title:
            meta = f"제목: {title}\n"
    except Exception:
        pass
    start = max(1, min(start_page, n))
    out, chars = [], 0
    last = start - 1
    for i in range(start - 1, min(n, start - 1 + PDF_MAX_PAGES)):
        try:
            t = reader.pages[i].extract_text() or ""
        except Exception:
            t = ""
        # some Korean PDFs come out with NUL where the spaces were
        t = re.sub(r"[ \t]+\n", "\n", t.replace("\x00", " ")).strip()
        out.append(f"[{i + 1}쪽]\n{t}" if t else f"[{i + 1}쪽] (글자 없음: 그림이나 스캔일 수 있음)")
        chars += len(t)
        last = i + 1
        if chars > 60_000:
            break
    if not any(len(x) > 20 for x in out):
        return f"{meta}PDF {n}쪽: 글자를 뽑지 못했습니다. 스캔한 이미지 PDF로 보입니다."
    more = f"\n[{last}/{n}쪽까지. 뒤는 '{last + 1}쪽부터'로 이어 읽기]" if last < n else ""
    return f"{meta}PDF {n}쪽\n" + "\n\n".join(out) + more


def list_dir(arg: str) -> str:
    p, pattern = resolve(arg)
    if p is None:
        p = Path.home()
    if not p.exists():
        return f"'{p}' 경로가 없습니다."
    if p.is_file():
        p, pattern = p.parent, p.name
    if is_secret(p):
        return f"'{p}'는 비밀번호·키가 있는 곳이라 열지 않습니다."
    pattern = pattern or "*"
    rows = []
    try:
        entries = sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
    except OSError as exc:
        return f"'{p}' 폴더를 읽지 못했습니다: {exc}"
    total = 0
    for e in entries:
        if not fnmatch.fnmatch(e.name.lower(), pattern.lower()):
            continue
        total += 1
        if len(rows) >= LIST_MAX:
            continue
        try:
            st = e.stat()
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
            if e.is_dir():
                rows.append(f"[폴더] {e.name}/  {when}")
            else:
                size = st.st_size
                human = f"{size / 1e6:.1f}MB" if size >= 1e6 else f"{size / 1e3:.0f}KB" if size >= 1e3 else f"{size}B"
                rows.append(f"{e.name}  {human}  {when}")
        except OSError:
            rows.append(e.name)
    more = f"\n…외 {total - LIST_MAX}개" if total > LIST_MAX else ""
    return f"[{p}] {total}개" + (f" ('{pattern}')" if pattern != "*" else "") + "\n" + "\n".join(rows) + more


def read_file(arg: str) -> str:
    """A text file (from a character offset) or a PDF (from a page)."""
    p, rest = resolve(arg)
    if p is None:
        return "읽을 파일 경로를 주세요."
    if not p.exists():
        return f"'{p}' 파일이 없습니다."
    if p.is_dir():
        return list_dir(str(p))
    if is_secret(p):
        return f"'{p.name}'는 비밀번호·키가 담긴 파일로 보여 읽지 않습니다."
    m = re.search(r"\d+", rest)
    offset = int(m.group(0)) if m else 0
    ext = p.suffix.lower()
    size = p.stat().st_size
    if ext == ".pdf":
        if size > PDF_MAX_BYTES:
            return f"PDF가 너무 큽니다 ({size / 1e6:.0f}MB)."
        return f"[{p}]\n" + pdf_text(p.read_bytes(), offset or 1)
    if size > TEXT_MAX_BYTES:
        return f"파일이 너무 큽니다 ({size / 1e6:.0f}MB)."
    raw = p.read_bytes()
    if ext not in _TEXT_EXT and b"\x00" in raw[:4096]:
        return f"'{p.name}'는 글자 파일이 아닙니다 ({ext or '확장자 없음'}, {size}B). 텍스트와 PDF만 읽을 수 있습니다."
    for enc in ("utf-8-sig", "cp949", "utf-16"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", "replace")
    piece = text[offset:offset + 60_000]
    end = offset + len(piece)
    more = f"\n[전체 {len(text)}자 중 {offset}~{end}자. 이어 읽기: '{p} {end}']" if end < len(text) else ""
    return f"[{p}] {len(text)}자\n{piece}{more}"
