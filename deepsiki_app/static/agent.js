// 딥식이 agent mode: text chat that streams thinking, tool calls and the answer.
// Conversations live in localStorage; the server is stateless (gets the whole thread each turn).
(() => {
  const STORE = "deepsiki_agent_chats_v1";
  const TOOL_NAMES = {
    web_search: "웹 검색", news_search: "뉴스 검색", fetch_url: "페이지 읽기", browser_read: "브라우저 읽기",
    browser_goal: "브라우저 조작", youtube_play: "유튜브", launch_app: "앱 실행",
    sys_status: "PC 상태", git_status: "Git 상태", clipboard_read: "클립보드",
    media: "미디어", timer: "타이머", terminal_watch: "터미널 감시",
    devtools_console: "콘솔", devtools_network: "네트워크", devtools_dom: "요소", devtools_eval: "JS 실행",
  };

  const $ = (id) => document.getElementById(id);
  const thread = $("thread"), log = $("log"), input = $("input"), sendBtn = $("send");
  const chatList = $("chat-list"), effortSel = $("effort"), modelLabel = $("model-label");
  const speedEl = $("speed"), shell = $("shell"), screenToggle = $("screen-toggle");
  const screenImg = $("screen-img"), screenMeta = $("screen-meta"), screenEmpty = $("screen-empty"), screenState = $("screen-state");

  // ---------- work screen (live view of the browser the agent drives) ----------
  let screenUserClosed = false;
  function setScreenOpen(open) {
    shell.classList.toggle("with-screen", open);
    screenToggle.setAttribute("aria-pressed", String(open));
  }
  function showScreen(ev) {
    screenImg.src = ev.image;
    screenImg.hidden = false;
    screenEmpty.hidden = true;
    screenMeta.innerHTML = "";
    const a = document.createElement("a");
    a.href = ev.url;
    a.target = "_blank";
    a.rel = "noopener";
    a.textContent = ev.title || ev.url;
    screenMeta.append(a);
    if (!screenUserClosed) setScreenOpen(true);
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

  let chats = load();
  let current = chats[0] ? chats[0].id : null;
  let controller = null;

  function load() {
    try { return JSON.parse(localStorage.getItem(STORE)) || []; } catch { return []; }
  }
  function save() { localStorage.setItem(STORE, JSON.stringify(chats.slice(0, 100))); }
  function chat() { return chats.find((c) => c.id === current); }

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
  function renderSteps(container, steps) {
    for (const s of steps || []) {
      if (s.type === "thinking") {
        const d = el("details", "think");
        d.append(el("summary", "", `생각 ${s.seconds ? `${s.seconds}초` : ""}`), el("div", "inner"));
        d.querySelector(".inner").textContent = s.text;
        container.append(d);
      } else if (s.type === "tool") {
        const d = el("details", "tool");
        d.append(el("summary", "", `<b>${esc(TOOL_NAMES[s.name] || s.name)}</b><span class="args">${esc(toolArg(s.args))}</span>`), el("div", "inner"));
        d.querySelector(".inner").textContent = s.result || "";
        container.append(d);
      }
    }
  }
  function renderThread() {
    thread.innerHTML = "";
    const c = chat();
    if (!c || !c.messages.length) {
      thread.append(el("div", "empty", "<h2>무엇을 도와드릴까요, 주인님?</h2>생각이 필요한 질문, 조사, PC 작업을 맡겨 주세요."));
      return;
    }
    for (const m of c.messages) {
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
      thread.append(w);
    }
    log.scrollTop = log.scrollHeight;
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
        chats = chats.filter((x) => x.id !== c.id);
        if (current === c.id) current = chats[0] ? chats[0].id : null;
        save(); renderList(); renderThread();
      };
      li.append(t, del);
      li.onclick = () => { if (controller) return; current = c.id; renderList(); renderThread(); };
      chatList.append(li);
    }
  }

  function newChat() {
    if (controller) return;
    const c = { id: String(Date.now()), title: "", messages: [] };
    chats.unshift(c);
    current = c.id;
    save(); renderList(); renderThread();
    input.focus();
  }

  // ---------- sending ----------
  async function send() {
    if (controller) { controller.abort(); return; }
    const text = input.value.trim();
    if (!text) return;
    if (!chat()) newChat();
    const c = chat();
    if (!c.title) c.title = text.slice(0, 40);
    c.messages.push({ role: "user", content: text });
    const reply = { role: "assistant", content: "", steps: [] };
    c.messages.push(reply);
    input.value = "";
    autosize();
    save(); renderList(); renderThread();

    const w = thread.lastElementChild;
    const body = w.querySelector(".body"); // renderThread drew the (empty) reply already
    let think = null, thinkStart = 0, toolEls = {};
    const scroll = () => { if (log.scrollHeight - log.scrollTop - log.clientHeight < 160) log.scrollTop = log.scrollHeight; };

    controller = new AbortController();
    sendBtn.textContent = "중지";
    sendBtn.classList.add("stop");
    sendBtn.disabled = false;
    try {
      const res = await fetch("/api/agent/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          messages: c.messages.slice(0, -1).map((m) => ({ role: m.role, content: m.content || "" })),
          effort: effortSel.value,
        }),
        signal: controller.signal,
      });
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
          if (!line.startsWith("data:")) continue;
          const ev = JSON.parse(line.slice(5));
          if (ev.type === "meta") {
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
              body.innerHTML = md(reply.content);
            } else {
              const step = { type: "tool", name: ev.name, args: ev.args, result: "" };
              reply.steps.push(step);
              const d = el("details", "tool");
              d.append(el("summary", "live", `<b>${esc(TOOL_NAMES[ev.name] || ev.name)}</b><span class="args">${esc(toolArg(ev.args))}</span>`), el("div", "inner"));
              w.insertBefore(d, body);
              toolEls[ev.id] = { d, step };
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
          } else if (ev.type === "tool_result") {
            setScreenLive(false);
            const t = toolEls[ev.id];
            if (t) {
              t.step.result = ev.text;
              t.d.querySelector(".inner").textContent = ev.text;
              t.d.querySelector("summary").className = "";
            }
          } else if (ev.type === "error") {
            reply.error = ev.text;
            w.append(el("div", "error", esc(ev.text)));
          } else if (ev.type === "done") {
            const tools = reply.steps.filter((s) => s.type === "tool").length;
            const sp = reply.speeds && reply.speeds.length ? Math.max(...reply.speeds) : 0;
            reply.stat = `${ev.seconds}초${tools ? `, 도구 ${tools}번` : ""}${sp ? `, ${sp.toFixed(1)} tok/s` : ""}`;
            w.append(el("div", "stat", esc(reply.stat)));
          }
          scroll();
        }
      }
    } catch (err) {
      if (err.name !== "AbortError") {
        reply.error = `연결 오류: ${err.message}`;
      } else {
        reply.stat = "중지됨";
      }
    } finally {
      for (const s of reply.steps) delete s.el;
      controller = null;
      sendBtn.textContent = "보내기";
      sendBtn.classList.remove("stop");
      speedEl.classList.remove("live");
      setScreenLive(false);
      syncSend();
      save();
      renderThread();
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
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      send();
    }
  });
  sendBtn.addEventListener("click", send);
  $("new-chat").addEventListener("click", newChat);
  screenToggle.addEventListener("click", () => {
    const open = !shell.classList.contains("with-screen");
    screenUserClosed = !open;
    setScreenOpen(open);
  });
  $("screen-close").addEventListener("click", () => { screenUserClosed = true; setScreenOpen(false); });
  effortSel.value = localStorage.getItem("deepsiki_agent_effort") || "high";
  effortSel.addEventListener("change", () => localStorage.setItem("deepsiki_agent_effort", effortSel.value));

  renderList();
  renderThread();
  syncSend();
  input.focus();
})();
