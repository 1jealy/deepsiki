// 딥식이 agent mode: text chat that streams thinking, tool calls and the answer.
// Conversations are stored on the server (/api/agent/chats) so every device sees the same list;
// the chat endpoint itself is stateless (gets the whole thread each turn).
(() => {
  const STORE = "deepsiki_agent_chats_v1";
  const TOOL_NAMES = {
    web_search: "웹 검색", news_search: "뉴스 검색", fetch_url: "페이지 읽기", browser_read: "브라우저 읽기", list_dir: "폴더 보기", read_file: "파일 읽기",
    terminal_run: "터미널", browser_goal: "브라우저 조작", youtube_play: "유튜브", launch_app: "앱 실행",
    sys_status: "PC 상태", git_status: "Git 상태", clipboard_read: "클립보드",
    media: "미디어", timer: "타이머", terminal_watch: "터미널 감시",
    devtools_console: "콘솔", devtools_network: "네트워크", devtools_dom: "요소", devtools_eval: "JS 실행",
    devtools_storage: "저장소", devtools_sources: "소스", devtools_perf: "성능",
    devtools_security: "보안", devtools_websocket: "웹소켓", devtools_replay: "요청 재전송", devtools_element: "요소 상세",
  };

  const $ = (id) => document.getElementById(id);
  const thread = $("thread"), log = $("log"), input = $("input"), sendBtn = $("send");
  const chatList = $("chat-list"), effortSel = $("effort"), modelLabel = $("model-label");
  const speedEl = $("speed"), shell = $("shell"), screenToggle = $("screen-toggle");
  const canvas = $("screen-canvas"), screenMeta = $("screen-meta"), screenEmpty = $("screen-empty"), screenState = $("screen-state");
  const ctx2d = canvas.getContext("2d");
  const SCREEN_TOOLS = new Set(["browser_read", "browser_goal", "youtube_play", "launch_app", "devtools_console",
    "devtools_network", "devtools_dom", "devtools_eval", "devtools_storage", "devtools_sources", "devtools_perf",
    "devtools_security", "devtools_websocket", "devtools_replay", "devtools_element"]);

  // ---------- work screen (live view of the browser the agent drives) ----------
  // While the panel is open on the browser tab, /api/agent/live streams the page as a CDP
  // screencast (JPEG frames) plus click/type marks; closing the panel closes the stream and the
  // server stops the screencast. Frames are decoded to an ImageBitmap that is closed once a
  // newer one replaces it, and a frame that arrives while one is decoding replaces the waiting one.
  let screenUserClosed = false;
  let live = null, frame = null, frameW = 0, pendingFrame = null, decoding = false, marks = [], markRaf = 0;
  function setScreenOpen(open) {
    shell.classList.toggle("with-screen", open);
    screenToggle.setAttribute("aria-pressed", String(open));
    syncLive();
  }
  function screenOpen() { return shell.classList.contains("with-screen"); }
  function setMeta(url, title) {
    screenMeta.innerHTML = "";
    if (!url) return;
    const a = document.createElement("a");
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener";
    a.textContent = title || url;
    screenMeta.append(a);
  }
  function draw() {
    if (!frame) return;
    if (canvas.width !== frame.width || canvas.height !== frame.height) {
      canvas.width = frame.width;
      canvas.height = frame.height;
    }
    ctx2d.drawImage(frame, 0, 0);
    const now = performance.now();
    marks = marks.filter((m) => now - m.t < 1000);
    const k = frameW ? canvas.width / frameW : 1;
    for (const m of marks) {
      const a = 1 - (now - m.t) / 1000, x = m.x * k, y = m.y * k;
      ctx2d.globalAlpha = a;
      ctx2d.strokeStyle = "#4c8dff";
      ctx2d.fillStyle = "rgba(76,141,255,0.25)";
      ctx2d.lineWidth = 3;
      ctx2d.beginPath();
      ctx2d.arc(x, y, 10 + 14 * (1 - a), 0, Math.PI * 2);
      ctx2d.fill();
      ctx2d.stroke();
      if (m.text) {
        const label = `${m.kind === "type" ? "입력" : m.kind === "hover" ? "가리키기" : "클릭"}: ${m.text}`;
        ctx2d.font = "bold 14px sans-serif";
        const w = ctx2d.measureText(label).width + 12;
        const lx = Math.min(Math.max(4, x + 16), canvas.width - w - 4), ly = Math.max(4, y - 30);
        ctx2d.fillStyle = "rgba(17,18,20,0.85)";
        ctx2d.fillRect(lx, ly, w, 22);
        ctx2d.fillStyle = "#fff";
        ctx2d.fillText(label, lx + 6, ly + 16);
      }
      ctx2d.globalAlpha = 1;
    }
    if (marks.length && !markRaf) markRaf = requestAnimationFrame(() => { markRaf = 0; draw(); });
  }
  async function decode(src, w) {
    if (decoding) { pendingFrame = { src, w }; return; }
    decoding = true;
    try {
      const blob = typeof src === "string" ? await (await fetch(src)).blob() : src;
      const bmp = await createImageBitmap(blob);
      if (frame) frame.close();
      frame = bmp;
      frameW = w || bmp.width;
      canvas.hidden = false;
      screenEmpty.hidden = true;
      draw();
    } catch { /* a bad frame: wait for the next */ }
    decoding = false;
    if (pendingFrame) { const p = pendingFrame; pendingFrame = null; decode(p.src, p.w); }
  }
  function b64Blob(b64) {
    const bin = atob(b64), u = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
    return new Blob([u], { type: "image/jpeg" });
  }
  function syncLive() {
    const want = screenOpen() && !document.hidden && $("tab-browser").getAttribute("aria-selected") === "true";
    if (want && !live) {
      live = new EventSource("/api/agent/live");
      live.onmessage = (m) => {
        const ev = JSON.parse(m.data);
        if (ev.type === "frame") decode(b64Blob(ev.data), ev.w);
        else if (ev.type === "action") { marks.push({ ...ev, t: performance.now() }); draw(); }
        else if (ev.type === "page") setMeta(ev.url, ev.title);
      };
    } else if (!want && live) {
      live.close();
      live = null;
      pendingFrame = null;
    }
  }
  function showScreen(ev) {  // polled screenshot: only sent while no live stream is open
    decode(ev.image, 0);
    setMeta(ev.url, ev.title);
    if (!screenUserClosed && !screenOpen()) setScreenOpen(true);
  }
  function selectTab(name) {
    for (const t of ["browser", "tools"]) {
      $(`tab-${t}`).setAttribute("aria-selected", String(t === name));
      $(`pane-${t}`).hidden = t !== name;
    }
    syncLive();
  }

  // ---------- tool log tab: every tool of the current answer, its time and terminal output ----------
  const toolLog = $("toollog"), toolsEmpty = $("tools-empty"), logRows = {};
  let tick = 0;
  const fmtMs = (ms) => (ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}초`);
  function logStart(ev) {
    const li = document.createElement("li");
    li.className = "run" + (ev.parallel ? " par" : "");
    li.innerHTML = `<div class="row"><span class="nm"></span><span class="ar"></span><span class="tm">실행 중</span></div>`;
    li.querySelector(".nm").textContent = TOOL_NAMES[ev.name] || ev.name;
    li.querySelector(".ar").textContent = toolArg(ev.args);
    li.querySelector(".ar").title = toolArg(ev.args);
    toolLog.append(li);
    toolsEmpty.hidden = true;
    logRows[ev.id] = { li, t0: performance.now() };
    if (!tick) tick = setInterval(() => {
      let running = 0;
      for (const r of Object.values(logRows)) {
        if (!r.li.classList.contains("run")) continue;
        running++;
        r.li.querySelector(".tm").textContent = `${((performance.now() - r.t0) / 1000).toFixed(1)}초…`;
      }
      if (!running) { clearInterval(tick); tick = 0; }
    }, 250);
    if (SCREEN_TOOLS.has(ev.name) && !screenUserClosed && !screenOpen()) setScreenOpen(true);
  }
  function logOutput(id, text) {
    const r = logRows[id];
    if (!r) return;
    let pre = r.li.querySelector("pre");
    if (!pre) { pre = document.createElement("pre"); r.li.append(pre); }
    pre.textContent = (pre.textContent + text).slice(-20000);  // keep the latest ~20k characters
    pre.scrollTop = pre.scrollHeight;
  }
  function logEnd(ev) {
    const r = logRows[ev.id];
    if (!r) return;
    r.li.classList.remove("run");
    const ms = ev.ms ?? Math.round(performance.now() - r.t0);
    r.li.querySelector(".tm").textContent = fmtMs(ms);
  }
  function logReset() {
    toolLog.textContent = "";
    for (const k of Object.keys(logRows)) delete logRows[k];
    toolsEmpty.hidden = false;
  }
  function setScreenLive(live) {
    screenState.textContent = live ? "작업 중" : "";
    screenState.classList.toggle("live", live);
  }
  function showSpeed(ev) {
    speedEl.textContent = `${ev.tps.toFixed(1)} tok/s`;
    speedEl.title = `생성 속도: 초당 ${ev.tps.toFixed(1)} 토큰 (${ev.tokens} 토큰${ev.final ? "" : ", 진행 중"})`;
    speedEl.classList.toggle("live", !ev.final);
  }

  // chats: [{id, title, updated, messages?}]; messages are fetched when a chat is opened
  let chats = [];
  let current = null;
  let controller = null;

  const api = (path, opts) => fetch(`/api/agent/chats${path}`, { credentials: "same-origin", ...opts });
  const strip = (k, v) => (k === "el" || k === "live" ? undefined : v);  // DOM nodes ride on reply.steps while streaming

  async function save(c = chat()) {
    if (!c || !c.messages || !c.messages.length) return;  // an empty new chat stays local
    try {
      const r = await api(`/${c.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: c.title, messages: c.messages }, strip),
      });
      if (r.ok) c.updated = (await r.json()).updated;
    } catch { /* offline: the next save carries it */ }
  }
  function chat() { return chats.find((c) => c.id === current); }

  async function openChat(c) {
    if (!c.messages) {
      try {
        const r = await api(`/${c.id}`);
        c.messages = r.ok ? (await r.json()).messages : [];
      } catch { c.messages = []; }
    }
  }

  // A page left open on a phone keeps running old code after an update; reload it when
  // agent.js changes on the server (never in the middle of an answer).
  let codeTag = null;
  async function checkCode() {
    try {
      const r = await fetch("/static/agent.js", { method: "HEAD", cache: "no-store" });
      const tag = r.headers.get("etag") || r.headers.get("last-modified");
      if (!tag) return false;
      if (codeTag && tag !== codeTag && !controller) { location.reload(); return true; }
      codeTag = tag;
    } catch { /* offline */ }
    return false;
  }

  // Pull the list from the server and take in what other devices changed.
  async function sync() {
    if (controller) return;  // never swap the thread out from under a running answer
    if (await checkCode()) return;
    let list;
    try {
      const r = await api("");
      if (!r.ok) return;
      list = (await r.json()).chats;
    } catch { return; }
    const known = new Map(chats.map((c) => [c.id, c]));
    const next = list.map((s) => {
      const mine = known.get(s.id);
      if (mine && mine.updated >= s.updated) return mine;
      return { ...s };  // new or changed elsewhere: messages reload on open
    });
    // keep a fresh chat that has not been saved yet
    for (const c of chats) if (!c.updated && !list.some((s) => s.id === c.id)) next.unshift(c);
    const before = chat();
    chats = next;
    if (!chat()) current = chats[0] ? chats[0].id : null;
    const now = chat();
    if (now && !now.messages) await openChat(now);
    renderList();
    if (now !== before || (now && now.updated !== (before && before.updated))) renderThread();
    maybeResume();
  }

  // One-time move of the conversations this window kept in localStorage.
  async function migrateLocal() {
    if (localStorage.getItem(STORE + "_moved")) return;
    let old = [];
    try { old = JSON.parse(localStorage.getItem(STORE)) || []; } catch { /* nothing to move */ }
    for (const c of old.reverse()) {  // oldest first, so the newest ends up on top
      if (c && c.id && c.messages && c.messages.length) await save(c);
    }
    localStorage.setItem(STORE + "_moved", "1");
  }

  // ---------- minimal, escaped markdown ----------
  function esc(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function inline(s) {
    const codes = [];
    s = s.replace(/`([^`]+)`/g, (_, c) => `\u0000${codes.push(c) - 1}\u0000`);
    s = esc(s)
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>")
      .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
      .replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
    return s.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${esc(codes[+i])}</code>`);
  }
  // The streaming answer as it can be drawn without flipping: finished lines, then the line
  // being written unless it is a table row (a row shows once it is complete), and a table's
  // first line waits until its |---| line has arrived.
  function liveText(src) {
    const cut = src.lastIndexOf("\n");
    const tail = cut < 0 ? src : src.slice(cut + 1);
    const lines = cut < 0 ? [] : src.slice(0, cut).split("\n");
    const isRow = (l) => /^\s*\|/.test(l || "");
    if (isRow(lines[lines.length - 1]) && !isRow(lines[lines.length - 2])) lines.pop();
    if (!isRow(tail)) lines.push(tail);
    return lines.join("\n");
  }

  function md(src) {
    const lines = src.replace(/\r/g, "").split("\n");
    let out = "", i = 0;
    while (i < lines.length) {
      const l = lines[i];
      if (/^```/.test(l)) {
        const buf = [];
        i++;
        while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++]);
        i++;
        out += `<pre><code>${esc(buf.join("\n"))}</code></pre>`;
        continue;
      }
      if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1]) && lines[i + 1].includes("-")) {
        const cells = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
        out += "<table><thead><tr>" + cells(l).map((c) => `<th>${c}</th>`).join("") + "</tr></thead><tbody>";
        i += 2;
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
          out += "<tr>" + cells(lines[i++]).map((c) => `<td>${c}</td>`).join("") + "</tr>";
        }
        out += "</tbody></table>";
        continue;
      }
      let m;
      if ((m = l.match(/^(#{1,4})\s+(.*)/))) { out += `<h${Math.min(m[1].length, 3)}>${inline(m[2])}</h${Math.min(m[1].length, 3)}>`; i++; continue; }
      if (/^\s*(---|\*\*\*)\s*$/.test(l)) { out += "<hr>"; i++; continue; }
      if (/^\s*>/.test(l)) {
        const buf = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) buf.push(lines[i++].replace(/^\s*>\s?/, ""));
        out += `<blockquote>${inline(buf.join("<br>"))}</blockquote>`;
        continue;
      }
      if (/^\s*([-*+]|\d+[.)])\s+/.test(l)) {
        const ordered = /^\s*\d/.test(l);
        out += ordered ? "<ol>" : "<ul>";
        while (i < lines.length && /^\s*([-*+]|\d+[.)])\s+/.test(lines[i])) {
          out += `<li>${inline(lines[i++].replace(/^\s*([-*+]|\d+[.)])\s+/, ""))}</li>`;
        }
        out += ordered ? "</ol>" : "</ul>";
        continue;
      }
      if (!l.trim()) { i++; continue; }
      const buf = [];
      while (i < lines.length && lines[i].trim() && !/^(```|#{1,4}\s|\s*>|\s*([-*+]|\d+[.)])\s+|\s*\|)/.test(lines[i])) buf.push(lines[i++]);
      if (!buf.length) buf.push(lines[i++]);
      out += `<p>${buf.map(inline).join("<br>")}</p>`;
    }
    return out;
  }

  // ---------- rendering ----------
  function el(tag, cls, html) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (html != null) e.innerHTML = html;
    return e;
  }
  function toolArg(args) {
    try { const a = JSON.parse(args || "{}"); return a.arg != null ? String(a.arg) : args; } catch { return args || ""; }
  }
  // "Run this command?" under a terminal step (or a browser step in the logged-in Brave);
  // any device showing the answer can decide. title / warning come from the server as text.
  function approvalBar(d, ev) {
    const bar = el("div", "approve");
    const q = el("div", "approve-q");
    q.textContent = ev.title || "이 명령을 실행할까요?";
    let warn = null;
    if (ev.warning) {
      warn = el("div", "approve-warn");
      warn.textContent = "⚠ " + ev.warning;
      warn.style.cssText = "padding:6px 10px;border-radius:6px;font-size:12px;line-height:1.45;"
        + "background:rgba(220,140,20,.14);border:1px solid rgba(220,140,20,.45);color:inherit;";
    }
    const cmd = el("pre", "approve-cmd");
    cmd.textContent = ev.command;
    const row = el("div", "approve-row");
    const mk = (label, cls, decision) => {
      const b = el("button", `btn ${cls}`, label);
      b.type = "button";
      b.onclick = async () => {
        row.querySelectorAll("button").forEach((x) => (x.disabled = true));
        try {
          const r = await fetch(`/api/agent/approve/${encodeURIComponent(ev.id)}`, {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ decision }),
          });
          if (!r.ok && r.status !== 404) throw new Error(`HTTP ${r.status}`);
        } catch (e) {
          q.textContent = `보내지 못했어요 (${e.message}). 다시 눌러 주세요.`;
          row.querySelectorAll("button").forEach((x) => (x.disabled = false));
        }
      };
      return b;
    };
    row.append(mk("실행", "primary", "allow"), mk("이 대화에서 항상 허용", "", "always"), mk("거절", "danger", "deny"));
    if (warn) bar.append(q, warn, cmd, row);
    else bar.append(q, cmd, row);
    d.open = true;
    d.append(bar);
    document.title = "승인 필요 · 딥식이 에이전트";
    row.firstChild.focus({ preventScroll: true });
    return bar;
  }
  function renderSteps(container, steps) {
    for (const s of steps || []) {
      if (s.type === "thinking") {
        const d = el("details", "think");
        d.append(el("summary", "", `생각 ${s.seconds ? `${s.seconds}초` : ""}`), el("div", "inner"));
        d.querySelector(".inner").textContent = s.text;
        container.append(d);
      } else if (s.type === "tool") {
        const d = el("details", s.name === "terminal_run" ? "tool term" : "tool");
        d.append(el("summary", "", `<b>${esc(TOOL_NAMES[s.name] || s.name)}</b><span class="args">${esc(toolArg(s.args))}</span>`), el("div", "inner"));
        d.querySelector(".inner").textContent = s.result || "";
        container.append(d);
      }
    }
  }
  function renderThread() {
    thread.innerHTML = "";
    const c = chat();
    if (!c || !c.messages || !c.messages.length) {
      thread.append(el("div", "empty", "<h2>무엇을 도와드릴까요, 주인님?</h2>생각이 필요한 질문, 조사, PC 작업을 맡겨 주세요."));
      return;
    }
    c.messages.forEach((m, i) => {
      const w = el("div", `msg ${m.role}`);
      if (m.role === "user") {
        const b = el("div", "bubble");
        b.textContent = m.content;
        w.append(b);
      } else {
        renderSteps(w, m.steps);
        w.append(el("div", "body", md(m.content || "")));
        if (m.error) w.append(el("div", "error", esc(m.error)));
        if (m.stat) w.append(el("div", "stat", esc(m.stat)));
      }
      // finished messages only: the one being written is still in the stream's hands
      const running = m.role === "assistant" && (m.live || (m.job && !m.stat && !m.error));
      if (!running) w.append(msgActions(c, i));
      thread.append(w);
    });
    log.scrollTop = log.scrollHeight;
  }
  function msgActions(c, i) {
    const bar = el("div", "msg-actions");
    const m = c.messages[i];
    const isLast = i === c.messages.length - 1;
    if (m.role === "assistant" && isLast) {
      const re = el("button", "", "다시 생성");
      re.type = "button";
      re.onclick = () => reroll(c);
      bar.append(re);
    }
    const del = el("button", "", "삭제");
    del.type = "button";
    del.setAttribute("aria-label", m.role === "user" ? "내 메시지 삭제" : "답변 삭제");
    del.onclick = () => deleteMessage(c, i);
    bar.append(del);
    return bar;
  }

  // ---------- confirm before deleting, then offer undo ----------
  const dlg = $("confirm");
  function askDelete({ title, body, quote }) {
    $("confirm-title").textContent = title;
    $("confirm-body").textContent = body;
    const q = $("confirm-quote");
    q.hidden = !quote;
    q.textContent = quote || "";
    dlg.showModal();
    $("confirm-cancel").focus();  // the safe choice is the default
    // answered by the buttons themselves (the dialog's close event is not dispatched reliably
    // in every embedded browser); Esc counts as 취소
    return new Promise((resolve) => {
      const done = (yes) => {
        $("confirm-ok").onclick = $("confirm-cancel").onclick = dlg.oncancel = null;
        if (dlg.open) dlg.close();
        resolve(yes);
      };
      $("confirm-ok").onclick = () => done(true);
      $("confirm-cancel").onclick = () => done(false);
      dlg.oncancel = (e) => { e.preventDefault(); done(false); };
    });
  }

  let toastTimer = null;
  function toast(text, undo) {
    const t = $("toast");
    $("toast-text").textContent = text;
    const btn = $("toast-undo");
    btn.hidden = !undo;
    btn.onclick = async () => { hide(); if (undo) await undo(); };
    t.hidden = false;
    clearTimeout(toastTimer);
    const hide = () => { t.hidden = true; clearTimeout(toastTimer); };
    toastTimer = setTimeout(hide, 8000);
  }

  const preview = (s) => { s = (s || "").trim(); return s.length > 160 ? s.slice(0, 160) + "…" : s; };

  async function deleteMessage(c, i) {
    if (controller) return;
    const m = c.messages[i];
    const mine = m.role === "user";
    const ok = await askDelete({
      title: mine ? "이 메시지를 삭제할까요?" : "이 답변을 삭제할까요?",
      body: "대화에서 빠집니다. 바로 아래 알림에서 되돌릴 수 있어요.",
      quote: preview(m.content) || "(빈 답변)",
    });
    if (!ok || controller) return;
    const [removed] = c.messages.splice(i, 1);
    save(c);
    renderThread();
    toast(mine ? "메시지를 삭제했습니다" : "답변을 삭제했습니다", async () => {
      c.messages.splice(Math.min(i, c.messages.length), 0, removed);
      await save(c);
      if (chat() === c) renderThread();
    });
  }

  async function deleteChat(c) {
    if (controller) return;
    await openChat(c);
    const n = (c.messages || []).length;
    const ok = await askDelete({
      title: "대화를 삭제할까요?",
      body: `메시지 ${n}개가 휴지통으로 갑니다. 30일 동안 보관되고, 바로 아래 알림에서 되돌릴 수 있어요.`,
      quote: c.title || "새 대화",
    });
    if (!ok || controller) return;
    chats = chats.filter((x) => x.id !== c.id);
    if (c.updated) await api(`/${c.id}`, { method: "DELETE" }).catch(() => {});
    if (current === c.id) {
      current = chats[0] ? chats[0].id : null;
      if (chat()) await openChat(chat());
      renderThread();
    }
    renderList();
    toast("대화를 휴지통으로 옮겼습니다", async () => {
      if (c.updated) {
        const r = await api(`/${c.id}/restore`, { method: "POST" }).catch(() => null);
        if (!r || !r.ok) { toast("되돌리지 못했습니다"); return; }
      }
      if (!chats.some((x) => x.id === c.id)) chats.unshift(c);
      current = c.id;
      await sync();
      renderList(); renderThread();
    });
  }

  // Throw away the last answer and ask again with the same conversation.
  async function reroll(c) {
    if (controller) return;
    const last = c.messages[c.messages.length - 1];
    if (!last || last.role !== "assistant") return;
    c.messages.pop();
    if (!c.messages.length || c.messages[c.messages.length - 1].role !== "user") { save(c); renderThread(); return; }
    await answer(c);
  }

  function renderList() {
    chatList.innerHTML = "";
    for (const c of chats) {
      const li = el("li", c.id === current ? "active" : "");
      const t = el("span");
      t.textContent = c.title || "새 대화";
      const del = el("button", "", "✕");
      del.title = "삭제";
      del.setAttribute("aria-label", "대화 삭제");
      del.onclick = (e) => {
        e.stopPropagation();
        deleteChat(c);
      };
      li.append(t, del);
      li.onclick = async () => {
        if (controller) return;
        current = c.id;
        renderList();
        await openChat(c);
        if (current === c.id) { renderThread(); maybeResume(); }
      };
      chatList.append(li);
    }
  }

  function newChat() {
    if (controller) return;
    const c = { id: String(Date.now()), title: "", messages: [], updated: 0 };
    chats.unshift(c);
    current = c.id;
    renderList(); renderThread();
    input.focus();
  }

  // ---------- sending ----------
  let jobId = null;  // the answer this window is following, so 중지 can stop it on the server
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  async function send() {
    if (controller) { stop(); return; }
    const text = input.value.trim();
    if (!text) return;
    if (!chat()) newChat();
    const c = chat();
    await openChat(c);
    if (!c.title) c.title = text.slice(0, 40);
    c.messages.push({ role: "user", content: text });
    input.value = "";
    autosize();
    await answer(c);
  }

  // Answer the conversation as it stands (its last message is the user's).
  async function answer(c) {
    const reply = { role: "assistant", content: "", steps: [], live: true };
    c.messages.push(reply);
    renderList(); renderThread();
    await save(c);  // the server saves the finished answer into this stored chat

    const req = JSON.stringify({
      messages: c.messages.slice(0, -1).map((m) => ({ role: m.role, content: m.content || "" })),
      effort: effortSel.value,
      chat_id: c.id,
      clean_browser: cleanToggle.getAttribute("aria-pressed") === "true",
    });
    await follow(c, reply, (signal) =>
      fetch("/api/agent/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: req, signal }));
  }

  function stop() {
    if (jobId) fetch(`/api/agent/jobs/${jobId}/stop`, { method: "POST" }).catch(() => {});
    if (controller) controller.abort();
  }

  // An answer that was still running when this page opened it (reload, another device).
  const resumed = new Set();
  function maybeResume() {
    const c = chat();
    if (controller || !c || !c.messages) return;
    const r = c.messages[c.messages.length - 1];
    if (!r || r.role !== "assistant" || !r.job || r.stat || r.error || resumed.has(r.job)) return;
    resumed.add(r.job);
    r.content = ""; r.steps = []; delete r.speeds; r.live = true;  // replayed from the first event
    renderThread();
    follow(c, r, (signal) => fetch(`/api/agent/jobs/${r.job}?from=0`, { signal }));
  }

  // Draw a reply's events as they arrive. The answer runs on the server, so a dropped
  // connection (screen locked, app switched, network blip) only means reconnecting and
  // asking for the events after the last one seen.
  async function follow(c, reply, open) {
    logReset();  // the tool log tab shows the answer being written
    const w = thread.lastElementChild;
    const body = w.querySelector(".body"); // renderThread drew the reply already
    let think = null, thinkStart = 0;
    const toolEls = {};
    let seen = 0, finished = false, note = null;
    // Follow the bottom only while the reader is there. Any move up lets go at once: the wheel
    // scrolls smoothly over several frames, and the first frames (a few pixels) used to still
    // count as "at the bottom", so the next redraw pulled the view back down. Following starts
    // again only when the reader scrolls down to the bottom themselves.
    let pinned = log.scrollHeight - log.scrollTop - log.clientHeight < 160;
    let lastTop = log.scrollTop;
    const onScroll = () => {
      const top = log.scrollTop;
      if (top < lastTop - 1) pinned = false;
      else if (top > lastTop && log.scrollHeight - top - log.clientHeight < 40) pinned = true;
      lastTop = top;
    };
    const onWheel = (e) => { if (e.deltaY < 0) pinned = false; };
    const onKey = (e) => {
      if (["PageUp", "ArrowUp", "Home"].includes(e.key) && !/^(TEXTAREA|INPUT|SELECT)$/.test(e.target.tagName)) pinned = false;
    };
    log.addEventListener("scroll", onScroll, { passive: true });
    log.addEventListener("wheel", onWheel, { passive: true });
    window.addEventListener("keydown", onKey);
    const scroll = () => {
      // moved up since the last pull (scrollbar, touch, keys), even if its scroll event is still due
      if (log.scrollTop < lastTop - 1) pinned = false;
      if (pinned) { log.scrollTop = log.scrollHeight; lastTop = log.scrollTop; }
    };
    // The answer is redrawn at most once a frame, and while it streams only finished lines are
    // drawn as markdown: a half-written table row or a header still waiting for its |---| line
    // used to flip between a table and a paragraph with every token, shaking the page.
    let paintRaf = 0;
    const paint = (whole) => {
      if (paintRaf) { cancelAnimationFrame(paintRaf); paintRaf = 0; }
      body.innerHTML = md(whole ? reply.content : liveText(reply.content));
      scroll();
    };
    const schedulePaint = () => { if (!paintRaf) paintRaf = requestAnimationFrame(() => { paintRaf = 0; paint(false); }); };
    const setNote = (text) => {
      if (!text) { if (note) note.remove(); note = null; return; }
      if (!note) { note = el("div", "stat"); w.append(note); }
      note.textContent = text;
    };

    // "읽는 중 n / m토큰 · s초" while the model reads a long prompt (tool results, a long chat):
    // otherwise those seconds look like the answer froze
    let readEl = null, readStart = 0, readTimer = 0, readInfo = null;
    const readPaint = () => {
      if (!readEl) return;
      const sec = Math.round((performance.now() - readStart) / 1000);
      readEl.textContent = `읽는 중 ${readInfo.done.toLocaleString()} / ${readInfo.total.toLocaleString()}토큰${sec ? ` · ${sec}초` : ""}`;
    };
    const readShow = (ev) => {
      if (!readEl) {
        if (ev.total < 300 || ev.done >= ev.total) return;  // short reads finish before anyone notices
        readEl = el("div", "stat reading");
        w.append(readEl);
        readStart = performance.now();
        readTimer = setInterval(readPaint, 500);
      }
      readInfo = ev;
      readPaint();
      scroll();
    };
    const readHide = () => {
      if (!readEl) return;
      clearInterval(readTimer);
      readEl.remove();
      readEl = null;
    };

    function handle(ev) {
      if (ev.type === "reading") { readShow(ev); return; }
      if (!["job", "meta", "speed", "screen"].includes(ev.type)) readHide();
      if (ev.type === "job") {
        jobId = ev.id;
        if (reply.job !== ev.id) { reply.job = ev.id; save(c); }  // lets other devices pick it up
      } else if (ev.type === "meta") {
        modelLabel.textContent = `${ev.local ? "로컬" : "API"}: ${ev.model}`;
      } else if (ev.type === "thinking") {
        if (!think) {
          think = { type: "thinking", text: "" };
          reply.steps.push(think);
          thinkStart = performance.now();
          const d = el("details", "think");
          d.open = true;
          d.append(el("summary", "live", "생각 중"), el("div", "inner"));
          w.insertBefore(d, body);
          think.el = d;
        }
        think.text += ev.text;
        const inner = think.el.querySelector(".inner");
        inner.textContent = think.text;
        inner.scrollTop = inner.scrollHeight;
      } else if (ev.type === "content" || ev.type === "tool_call") {
        if (think) {
          think.seconds = ((performance.now() - thinkStart) / 1000).toFixed(1);
          think.el.open = false;
          const sum = think.el.querySelector("summary");
          sum.className = "";
          sum.textContent = `생각 ${think.seconds}초`;
          delete think.el;
          think = null;
        }
        if (ev.type === "content") {
          reply.content += ev.text;
          schedulePaint();
        } else {
          paint(true);  // the text before a tool call is complete
          const step = { type: "tool", name: ev.name, args: ev.args, result: "" };
          reply.steps.push(step);
          const term = ev.name === "terminal_run";
          const d = el("details", term ? "tool term" : "tool");
          d.append(el("summary", "live", `<b>${esc(TOOL_NAMES[ev.name] || ev.name)}</b><span class="args">${esc(toolArg(ev.args))}</span>`), el("div", "inner"));
          if (term) d.open = true;  // a terminal shows its output as it runs
          w.insertBefore(d, body);
          toolEls[ev.id] = { d, step };
          logStart(ev);
          // text written before a tool call is a preface; keep it but start the answer fresh
          if (reply.content.trim()) { reply.content += "\n\n"; }
        }
      } else if (ev.type === "speed") {
        showSpeed(ev);
        if (ev.final) {
          reply.speeds = reply.speeds || [];
          reply.speeds.push(ev.tps);
        }
      } else if (ev.type === "screen") {
        setScreenLive(true);
        showScreen(ev);
      } else if (ev.type === "approval") {
        const t = toolEls[ev.id];
        if (t && !t.ask) t.ask = approvalBar(t.d, ev);
      } else if (ev.type === "approval_result") {
        const t = toolEls[ev.id];
        if (t) {
          if (t.ask) { t.ask.remove(); t.ask = null; }
          if (ev.decision === "deny" || ev.decision === "timeout") t.d.querySelector(".inner").textContent = ev.decision === "deny" ? "거절함" : "승인 시간이 지남";
        }
        document.title = "딥식이 에이전트";
      } else if (ev.type === "terminal_output") {
        const t = toolEls[ev.id];
        logOutput(ev.id, ev.text);
        if (t) {
          const inner = t.d.querySelector(".inner");
          inner.textContent += ev.text;
          inner.scrollTop = inner.scrollHeight;
        }
      } else if (ev.type === "tool_result") {
        setScreenLive(false);
        logEnd(ev);
        const t = toolEls[ev.id];
        if (t) {
          t.step.result = ev.text;
          t.d.querySelector(".inner").textContent = ev.text;
          t.d.querySelector("summary").className = "";
        }
      } else if (ev.type === "error") {
        reply.error = ev.text;
        w.append(el("div", "error", esc(ev.text)));
      } else if (ev.type === "stopped") {
        reply.stat = "중지됨";
        finished = true;
      } else if (ev.type === "done") {
        const tools = reply.steps.filter((s) => s.type === "tool").length;
        const sp = reply.speeds && reply.speeds.length ? Math.max(...reply.speeds) : 0;
        reply.stat = `${ev.seconds}초${tools ? `, 도구 ${tools}번` : ""}${sp ? `, ${sp.toFixed(1)} tok/s` : ""}`;
        paint(true);
        w.append(el("div", "stat", esc(reply.stat)));
        finished = true;
      }
      if (ev.type !== "content") scroll();
    }

    controller = new AbortController();
    const signal = controller.signal;
    sendBtn.textContent = "중지";
    sendBtn.classList.add("stop");
    sendBtn.disabled = false;
    try {
      for (let fails = 0; ;) {
        try {
          const res = await open(signal);
          if (res.status === 404) { reply.error = "서버가 다시 시작돼서 이 답을 이어받지 못했습니다."; break; }
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          fails = 0;
          setNote(null);
          const reader = res.body.getReader();
          const dec = new TextDecoder();
          let buf = "";
          for (;;) {
            const { value, done } = await reader.read();
            if (done) break;
            buf += dec.decode(value, { stream: true });
            let k;
            while ((k = buf.indexOf("\n\n")) >= 0) {
              const line = buf.slice(0, k).trim();
              buf = buf.slice(k + 2);
              if (!line.startsWith("data:")) continue;  // ": ping" keep-alives
              seen++;
              handle(JSON.parse(line.slice(5)));
            }
          }
          if (finished) break;
          throw new Error("stream ended early");
        } catch (err) {
          if (signal.aborted) { if (!reply.stat) reply.stat = "중지됨"; break; }
          fails++;
          if (!reply.job) {
            // the job id never reached this page; the server also wrote it onto the stored chat
            try {
              const r = await api(`/${c.id}`);
              const last = r.ok ? (await r.json()).messages.at(-1) : null;
              if (last && last.role === "assistant" && last.job) reply.job = last.job;
            } catch { /* still offline: try again below */ }
          }
          if ((!reply.job && fails > 3) || fails > 60) { reply.error = `연결 오류: ${err.message}`; break; }
          setNote("연결이 끊겨 다시 잇는 중…");
          await sleep(Math.min(1000 * fails, 5000));
          if (signal.aborted) { if (!reply.stat) reply.stat = "중지됨"; break; }
          // the rest of the answer, from the first event not yet seen
          open = reply.job
            ? (sig) => fetch(`/api/agent/jobs/${reply.job}?from=${seen}`, { signal: sig })
            : async () => { throw new Error("답 번호를 아직 못 받음"); };  // never resend the question
        }
      }
    } finally {
      readHide();
      paint(true);
      log.removeEventListener("scroll", onScroll);
      log.removeEventListener("wheel", onWheel);
      window.removeEventListener("keydown", onKey);
      for (const s of reply.steps) delete s.el;
      delete reply.live;
      controller = null;
      jobId = null;
      sendBtn.textContent = "보내기";
      sendBtn.classList.remove("stop");
      speedEl.classList.remove("live");
      setScreenLive(false);
      syncSend();
      save(c);
      if (chat() === c) renderThread();
      input.focus();
    }
  }

  function syncSend() {
    sendBtn.disabled = !controller && !input.value.trim();
  }
  function autosize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 200) + "px";
    syncSend();
  }

  input.addEventListener("input", autosize);
  // Enter only adds a line: messages go out with the 보내기 button
  sendBtn.addEventListener("click", send);
  $("new-chat").addEventListener("click", newChat);
  screenToggle.addEventListener("click", () => {
    const open = !shell.classList.contains("with-screen");
    screenUserClosed = !open;
    setScreenOpen(open);
  });
  $("screen-close").addEventListener("click", () => { screenUserClosed = true; setScreenOpen(false); });
  $("tab-browser").addEventListener("click", () => selectTab("browser"));
  $("tab-tools").addEventListener("click", () => selectTab("tools"));
  document.addEventListener("visibilitychange", syncLive);
  effortSel.value = localStorage.getItem("deepsiki_agent_effort") || "high";
  // browser tools in a separate Chrome without the user's logins (remembered per device)
  const cleanToggle = $("clean-toggle");
  const setClean = (on) => {
    cleanToggle.setAttribute("aria-pressed", String(on));
    localStorage.setItem("deepsiki_agent_clean_browser", on ? "1" : "");
  };
  setClean(localStorage.getItem("deepsiki_agent_clean_browser") === "1");
  cleanToggle.addEventListener("click", () => setClean(cleanToggle.getAttribute("aria-pressed") !== "true"));
  effortSel.addEventListener("change", () => localStorage.setItem("deepsiki_agent_effort", effortSel.value));

  renderList();
  renderThread();
  syncSend();
  input.focus();
  migrateLocal().then(sync);
  // changes from other devices: when this window comes back, and every 15 s while visible
  window.addEventListener("focus", sync);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) sync(); });
  setInterval(() => { if (!document.hidden) sync(); }, 15000);
})();
