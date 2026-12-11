/* Deepsiki (딥식이) — Minimal Live2D Desktop Companion Frontend */
(function () {
  const MODEL_URL = "/static/models/deepseek-maid/deepseek-maid.model3.json";
  const POS_KEY = "deepsiki_avatar_transform_v1";

  // DOM elements
  const canvas = document.getElementById("live2d-canvas");
  const bubbleEl = document.getElementById("speech-bubble");
  const bubbleHeardEl = document.getElementById("bubble-user-heard");
  const bubbleTextEl = document.getElementById("bubble-text");
  const subtitleBox = document.getElementById("subtitle-box");
  const subtitleTextEl = document.getElementById("subtitle-text");
  const dockEl = document.getElementById("dock");
  const chatInput = document.getElementById("chat-input");
  const micBtn = document.getElementById("mic-btn");
  const micRing = document.getElementById("mic-ring");
  const screenBtn = document.getElementById("screen-btn");
  const sendBtn = document.getElementById("send-btn");
  const settingsBtn = document.getElementById("settings-btn");
  const settingsPanel = document.getElementById("settings-panel");
  const settingsClose = document.getElementById("settings-close");
  const stopBtn = document.getElementById("stop-btn");

  // App state
  let pixiApp = null;
  let live2dModel = null;
  let animator = null;
  let settings = {
    llm_mode: "local",
    persona_prompt: "",
    tts_enabled: true,
    tts_engine: "supertonic",
    supertonic_voice: "F1",
    supertonic_speed: 1.08,
    subtitle_enabled: true,
    web_search_enabled: true,
    pc_control_enabled: true,
    browser_agent_enabled: true,
    browser_agent_mode: "dedicated",
    browser_cdp_url: "http://127.0.0.1:9222",
    bubble_enabled: false,
    auto_screen_watch: false,
    auto_screen_cooldown_sec: 75,
    tts_volume: 0.9,
    vad_threshold: 0.024,
    vad_silence_ms: 850,
    fps_limit: 30,
  };
  let isBusy = false;
  let isSpeaking = false;
  let lastActivityAt = Date.now(); // last user message or reply end (for speaking first)
  let proactiveUnanswered = 0; // turns 딥식이 started in a row without the user answering
  let pttArmedUntil = 0; // push-to-talk: the mic takes one utterance until this time
  let speakingCooldownUntil = 0;
  let screenArmed = false;
  let bubbleHideTimer = null;
  let subtitleHideTimer = null;
  let activeReplyGen = -1; // speechGeneration of the reply in flight (for the stop button)

  // Lip-sync audio analyser
  let playbackAudioCtx = null;
  let playbackAnalyser = null;
  let playbackData = null;
  let currentAudioEl = null;

  window.deepsikiModel = null;

  // -------------------------------------------------------------------------
  // 1. Live2D Initialization (Cubism 5 + 49-Mask Fix + Human-Like Animator)
  // -------------------------------------------------------------------------
  function defaultTransform() {
    return {
      x: Math.round(window.innerWidth - 220),
      y: Math.round(window.innerHeight - 310),
      scale: null,
    };
  }

  function loadSavedTransform() {
    try {
      const raw = localStorage.getItem(POS_KEY);
      if (raw) return JSON.parse(raw);
    } catch (_) {}
    return defaultTransform();
  }

  function saveTransform() {
    if (!live2dModel) return;
    try {
      localStorage.setItem(
        POS_KEY,
        JSON.stringify({
          x: Math.round(live2dModel.x),
          y: Math.round(live2dModel.y),
          scale: Number(live2dModel.scale.x.toFixed(5)),
        })
      );
    } catch (_) {}
  }

  function positionUiAroundAvatar() {
    const w = window.innerWidth;
    const h = window.innerHeight;
    let cx = w - 210;
    let topY = h - 520;
    let botY = h - 72;

    if (live2dModel && typeof live2dModel.getBounds === "function") {
      const b = live2dModel.getBounds();
      if (b && b.width > 20 && b.height > 20) {
        cx = b.x + b.width * 0.5;
        topY = b.y + b.height * 0.08;
        botY = Math.min(h - 54, b.y + b.height - 46);
      }
    }

    const dockW = 344;
    const dockLeft = Math.max(12, Math.min(w - dockW - 12, Math.round(cx - dockW / 2)));
    const dockTop = Math.max(60, Math.min(h - 56, Math.round(botY)));
    dockEl.style.right = "auto";
    dockEl.style.bottom = "auto";
    dockEl.style.left = `${dockLeft}px`;
    dockEl.style.top = `${dockTop}px`;
    dockEl.classList.add("ready");

    if (subtitleBox) {
      const subCenter = Math.max(200, Math.min(w - 200, Math.round(cx)));
      const subBottom = Math.max(58, h - dockTop + 10);
      subtitleBox.style.left = `${subCenter}px`;
      subtitleBox.style.bottom = `${subBottom}px`;
    }

    const bubbleW = 300;
    const bubbleLeft = Math.max(12, Math.min(w - bubbleW - 12, Math.round(cx - bubbleW * 0.65)));
    const bubbleTop = Math.max(14, Math.min(dockTop - 110, Math.round(topY - 12)));
    bubbleEl.style.left = `${bubbleLeft}px`;
    bubbleEl.style.top = `${bubbleTop}px`;

    const panelW = 340;
    const panelLeft = Math.max(12, Math.min(w - panelW - 12, dockLeft));
    const panelBottom = Math.max(60, h - dockTop + 10);
    settingsPanel.style.left = `${panelLeft}px`;
    settingsPanel.style.bottom = `${panelBottom}px`;
  }

  async function initLive2D() {
    window.PIXI = PIXI;
    // High-quality texture sampling defaults (must be set before textures are created)
    try {
      PIXI.settings.MIPMAP_TEXTURES = PIXI.MIPMAP_MODES.ON;
      PIXI.settings.ANISOTROPIC_LEVEL = 16;
      PIXI.settings.SCALE_MODE = PIXI.SCALE_MODES.LINEAR;
      PIXI.settings.ROUND_PIXELS = false;
    } catch (e) {
      console.warn("[live2d] PIXI quality settings failed", e);
    }
    pixiApp = new PIXI.Application({
      view: canvas,
      transparent: true,
      backgroundAlpha: 0,
      autoStart: true,
      resizeTo: window,
      resolution: Math.max(window.devicePixelRatio || 1, 2),
      autoDensity: true,
      antialias: true,
      powerPreference: "high-performance",
    });
    pixiApp.ticker.maxFPS = settings.fps_limit || 30;

    const model = await PIXI.live2d.Live2DModel.from(MODEL_URL, {
      autoInteract: false,
    });

    // Upgrade model textures: mipmaps + 16x anisotropic + linear filtering
    const modelTextures = model.internalModel?.textures || [];
    for (const tex of modelTextures) {
      try {
        const bt = tex && tex.baseTexture;
        if (!bt) continue;
        bt.mipmap = PIXI.MIPMAP_MODES.ON;
        bt.anisotropicLevel = 16;
        bt.scaleMode = PIXI.SCALE_MODES.LINEAR;
        bt.update();
      } catch (e) {
        console.warn("[live2d] texture quality upgrade failed", e);
      }
    }

    // CRITICAL: configure multi-texture clipping BEFORE adding to stage (49 masks -> 3 textures)
    if (typeof window.configureMultiTextureClipping === "function") {
      window.configureMultiTextureClipping(model);
    }

    live2dModel = model;
    window.deepsikiModel = model;

    model.anchor.set(0.5, 0.5);
    pixiApp.stage.addChild(model);

    const saved = loadSavedTransform();
    const rawH = model.height || 2000;
    const autoScale = Math.max(0.05, Math.min(0.6, (window.innerHeight * 0.52) / rawH));
    const useScale = saved.scale && saved.scale > 0.02 ? saved.scale : autoScale;
    model.scale.set(useScale);

    const clampX = Math.max(100, Math.min(window.innerWidth - 100, saved.x || window.innerWidth - 220));
    const clampY = Math.max(120, Math.min(window.innerHeight - 120, saved.y || window.innerHeight - 310));
    model.position.set(clampX, clampY);

    // Attach Human-Like Procedural Animator & Multi-Parameter Lerp Emotion Engine
    animator = new window.DeepsikiAnimator(model);

    // Drive audio lip-sync RMS into animator every frame
    pixiApp.ticker.add(() => {
      if (!animator) return;
      if (isSpeaking && playbackAnalyser && playbackData) {
        playbackAnalyser.getByteTimeDomainData(playbackData);
        let sum = 0;
        for (let i = 0; i < playbackData.length; i++) {
          const v = (playbackData[i] - 128) / 128;
          sum += v * v;
        }
        const rms = Math.sqrt(sum / playbackData.length);
        animator.setMouthLevel(Math.min(1.0, rms * 5.2));
      } else {
        animator.setMouthLevel(0);
      }
    });

    positionUiAroundAvatar();
    setupAvatarInteraction();

    animator.setEmotion("happy", "nod", 4000);
  }

  function setupAvatarInteraction() {
    let dragging = false;
    let movedDist = 0;
    let downX = 0;
    let downY = 0;
    let dragOffsetX = 0;
    let dragOffsetY = 0;

    function isOverAvatar(x, y) {
      if (!live2dModel) return false;
      const b = live2dModel.getBounds();
      const padX = b.width * 0.14;
      return x >= b.x + padX && x <= b.x + b.width - padX && y >= b.y && y <= b.y + b.height;
    }

    canvas.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 || !isOverAvatar(e.clientX, e.clientY)) return;
      dragging = true;
      movedDist = 0;
      downX = e.clientX;
      downY = e.clientY;
      dragOffsetX = e.clientX - live2dModel.x;
      dragOffsetY = e.clientY - live2dModel.y;
      try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
    });

    window.addEventListener("pointermove", (e) => {
      if (animator) animator.setMouseScreenPos(e.clientX, e.clientY);
      if (!dragging || !live2dModel) return;
      movedDist = Math.hypot(e.clientX - downX, e.clientY - downY);
      if (movedDist > 4) {
        live2dModel.position.set(e.clientX - dragOffsetX, e.clientY - dragOffsetY);
        positionUiAroundAvatar();
      }
    });

    window.addEventListener("pointerup", (e) => {
      if (!dragging) return;
      dragging = false;
      if (movedDist <= 6 && animator && !isBusy) {
        // Gentle head-pat / tap reaction!
        const b = live2dModel.getBounds();
        const relY = (e.clientY - b.y) / Math.max(1, b.height);
        const relX = (e.clientX - (b.x + b.width / 2)) / Math.max(1, b.width / 2);
        if (relY < 0.36) {
          animator.triggerPet();
          showBubble("헤헤, 머리 쓰다듬는 거 좋아.", "", 2600);
        } else if (relY < 0.56) {
          // Cheek / face poke: she puffs her cheeks and turns away from the poking side
          const mood = typeof animator.triggerPoke === "function"
            ? animator.triggerPoke(relX >= 0 ? 1 : -1)
            : "shy";
          const lines = mood === "pout"
            ? ["읏, 볼 찌르지 마세요.", "흥, 그러다 볼 터져요."]
            : ["앗, 갑자기 찌르면 놀라잖아요.", "으, 간지러워요."];
          showBubble(lines[Math.floor(Math.random() * lines.length)], "", 2400);
        } else {
          const reactions = [
            ["curious", "tilt"],
            ["happy", "wave"],
            ["shy", "chest"],
          ];
          const [emo, act] = reactions[Math.floor(Math.random() * reactions.length)];
          animator.setEmotion(emo, act, 3200);
        }
      } else {
        saveTransform();
      }
    });

    canvas.addEventListener(
      "wheel",
      (e) => {
        if (!live2dModel || !isOverAvatar(e.clientX, e.clientY)) return;
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.07 : 0.93;
        const next = Math.max(0.04, Math.min(0.8, live2dModel.scale.x * factor));
        live2dModel.scale.set(next);
        positionUiAroundAvatar();
        saveTransform();
      },
      { passive: false }
    );

    window.addEventListener("resize", positionUiAroundAvatar);
  }

  // -------------------------------------------------------------------------
  // 2. Speech Bubble & Audio Playback (with Lip-Sync)
  // -------------------------------------------------------------------------
  function showSubtitle(text, autoHideMs = 0, isThinking = false) {
    if (!subtitleBox || !subtitleTextEl) return;
    clearTimeout(subtitleHideTimer);
    if (settings.subtitle_enabled === false || !text) {
      subtitleBox.classList.add("hidden");
      subtitleBox.classList.remove("thinking");
      subtitleTextEl.classList.remove("thinking-dots");
      return;
    }
    subtitleTextEl.textContent = text;
    subtitleBox.classList.toggle("thinking", isThinking);
    subtitleTextEl.classList.toggle("thinking-dots", isThinking);
    subtitleBox.classList.remove("hidden");
    positionUiAroundAvatar();
    if (autoHideMs > 0) {
      subtitleHideTimer = setTimeout(() => {
        if (!isSpeaking && !isBusy) {
          subtitleBox.classList.add("hidden");
          subtitleBox.classList.remove("thinking");
          subtitleTextEl.classList.remove("thinking-dots");
        }
      }, autoHideMs);
    }
  }

  function scheduleSubtitleHide(ms = 2800) {
    if (!subtitleBox) return;
    clearTimeout(subtitleHideTimer);
    subtitleHideTimer = setTimeout(() => {
      if (!isSpeaking && !isBusy) {
        subtitleBox.classList.add("hidden");
        subtitleBox.classList.remove("thinking");
        if (subtitleTextEl) subtitleTextEl.classList.remove("thinking-dots");
      }
    }, ms);
  }

  function showBubble(text, heardText = "", autoHideMs = 0, isThinking = false) {
    clearTimeout(bubbleHideTimer);
    if (!settings.bubble_enabled) {
      bubbleEl.classList.add("hidden");
      return;
    }
    if (heardText) {
      bubbleHeardEl.textContent = `"${heardText}"`;
      bubbleHeardEl.classList.remove("hidden");
    } else {
      bubbleHeardEl.classList.add("hidden");
    }
    bubbleTextEl.textContent = text;
    bubbleTextEl.classList.toggle("thinking-dots", isThinking);
    bubbleEl.classList.remove("hidden");
    positionUiAroundAvatar();

    if (autoHideMs > 0) {
      bubbleHideTimer = setTimeout(() => {
        if (!isSpeaking && !isBusy) bubbleEl.classList.add("hidden");
      }, autoHideMs);
    }
  }

  bubbleEl.addEventListener("click", () => {
    stopPlayback();
    bubbleEl.classList.add("hidden");
  });

  // Bumped on every stopPlayback(): queued sentence audio from an older reply is skipped.
  let speechGeneration = 0;

  function stopCurrentAudio() {
    if (currentAudioEl) {
      try {
        currentAudioEl.pause();
        currentAudioEl.src = "";
      } catch (_) {}
      currentAudioEl = null;
    }
  }

  function stopPlayback() {
    speechGeneration++;
    stopCurrentAudio();
    isSpeaking = false;
    if (animator) {
      animator.setMouthLevel(0);
      animator.setState("idle");
    }
    updateStopBtn();
  }

  // The dock's stop button shows while a reply is live (thinking or speaking).
  function updateStopBtn() {
    if (!stopBtn) return;
    const live = isSpeaking || (isBusy && activeReplyGen === speechGeneration);
    stopBtn.classList.toggle("hidden", !live);
    dockEl.classList.toggle("speaking", isSpeaking);
  }

  // One-click interrupt: cut the audio, drop the rest of this reply.
  function interruptReply() {
    stopPlayback();
    speakingCooldownUntil = 0;
    dockEl.classList.remove("thinking");
    clearTimeout(subtitleHideTimer);
    subtitleBox.classList.add("hidden");
    subtitleBox.classList.remove("thinking");
    subtitleTextEl.classList.remove("thinking-dots");
    bubbleTextEl.classList.remove("thinking-dots");
    clearTimeout(bubbleHideTimer);
    bubbleHideTimer = setTimeout(() => bubbleEl.classList.add("hidden"), 1200);
    lastActivityAt = Date.now();
    updateStopBtn();
  }

  if (stopBtn) {
    stopBtn.addEventListener("click", () => {
      interruptReply();
      chatInput.focus();
    });
  }

  async function playAudioBase64(b64, mime = "audio/mpeg") {
    stopCurrentAudio();
    if (!b64) return;
    const audio = new Audio(`data:${mime};base64,${b64}`);
    audio.volume = Math.max(0, Math.min(1, Number(settings.tts_volume ?? 0.9)));
    currentAudioEl = audio;

    if (!playbackAudioCtx) {
      playbackAudioCtx = new (window.AudioContext || window.webkitAudioContext)();
    }
    if (playbackAudioCtx.state === "suspended") {
      await playbackAudioCtx.resume();
    }

    const src = playbackAudioCtx.createMediaElementSource(audio);
    const analyser = playbackAudioCtx.createAnalyser();
    analyser.fftSize = 256;
    playbackAnalyser = analyser;
    playbackData = new Uint8Array(analyser.fftSize);
    src.connect(analyser);
    analyser.connect(playbackAudioCtx.destination);

    isSpeaking = true;
    if (animator) animator.setState("speaking");
    updateStopBtn();

    return new Promise((resolve) => {
      let finished = false;
      const done = () => {
        if (finished) return;
        finished = true;
        isSpeaking = false;
        speakingCooldownUntil = performance.now() + 450;
        if (playbackAnalyser === analyser) playbackAnalyser = null;
        try { src.disconnect(); } catch (_) {}
        try { analyser.disconnect(); } catch (_) {}
        if (animator) {
          animator.setMouthLevel(0);
          animator.setState("idle");
        }
        updateStopBtn();
        resolve();
      };
      audio.onended = done;
      audio.onerror = done;
      audio.play().catch(done);
    });
  }

  // -------------------------------------------------------------------------
  // 3. Chat Pipeline (+ Emotion/Action + 3-Way Screen Recognition)
  // -------------------------------------------------------------------------
  const SCREEN_INTENT_RE = /(화면|이거\s*봐|여기\s*봐|모니터|스크린|지금\s*뭐\s*(하|보|켜)|보여\?|보고\s*있)/;

  async function sendMessage(text, fromVoice = false, forceScreen = false, opts = {}) {
    const proactive = Boolean(opts.proactive);
    const clean = proactive ? "" : (text || "").trim();
    if ((!clean && !proactive) || isBusy) return;
    isBusy = true;
    stopPlayback();
    activeReplyGen = speechGeneration;
    updateStopBtn();
    lastActivityAt = Date.now();
    if (!proactive) proactiveUnanswered = 0;

    if (animator) animator.setState("thinking");
    const wantsBrowser = !proactive && /(브라우저|페이지\s*(?:요약|읽어)|사이트\s*(?:들어가|열어서)|유튜브.*(?:틀어|재생)|들어가서.*(?:눌러|찾아|읽어))/.test(clean);
    const wantsClip = !proactive && !wantsBrowser && /(클립보드|방금\s*복사|복사한)/.test(clean);
    const wantsMonitor = !proactive && !wantsBrowser && !wantsClip && /(gpu|vram|브이램|온도|cpu|램|ram|메모리|포트|터미널|프로세스|로그\s*감시|깃|git)/i.test(clean);
    const wantsScreen = !proactive && !wantsBrowser && (forceScreen || screenArmed || SCREEN_INTENT_RE.test(clean));
    const thinkingLabel = wantsBrowser
      ? "브라우저 조작하는 중"
      : wantsClip
        ? "클립보드 읽는 중"
        : wantsMonitor
          ? "시스템 상태 확인 중"
          : wantsScreen
            ? "화면 보며 생각하는 중"
            : "답변 생각하는 중";
    dockEl.classList.add("thinking");
    if (!proactive) {
      showSubtitle(thinkingLabel, 0, true);
      showBubble(thinkingLabel, fromVoice ? clean : "", 0, true);
    }
    let imageB64 = null;
    let screenExtra = {};
    if (wantsScreen) {
      screenArmed = false;
      screenBtn.classList.remove("screen-armed");
      if (window.deepsikiOverlay && typeof window.deepsikiOverlay.captureScreen === "function") {
        try {
          const shot = await window.deepsikiOverlay.captureScreen();
          if (shot && typeof shot === "object") {
            imageB64 = shot.image_b64 || null;
            screenExtra = {
              screen_full: Boolean(shot.screen_full),
              cursor_x: Number.isFinite(shot.cursor_x) ? shot.cursor_x : null,
              cursor_y: Number.isFinite(shot.cursor_y) ? shot.cursor_y : null,
            };
          } else {
            imageB64 = shot || null; // older overlay build: plain base64 string
          }
        } catch (err) {
          console.warn("Screen capture failed:", err);
        }
      }
    }

    const heard = fromVoice ? clean : "";
    const myGeneration = speechGeneration;
    const tStart = performance.now();
    let spokenText = "";
    let playChain = Promise.resolve();
    let firstAudioLogged = false;
    let streamError = null;

    try {
      // Sentences arrive one by one; each is played as soon as it lands, in order,
      // while the backend is still generating / synthesizing the next one.
      const body = proactive
        ? { message: "", proactive: true, idle_min: Number(opts.idleMin) || 0 }
        : { message: clean, image_b64: imageB64, ...(imageB64 ? screenExtra : {}) };
      await streamChat(body, (ev) => {
        if (myGeneration !== speechGeneration) return; // interrupted
        if (ev.type === "meta") {
          if (animator) animator.setEmotion(ev.emotion || "neutral", ev.action || "none", 9000);
        } else if (ev.type === "sentence") {
          spokenText = spokenText ? `${spokenText} ${ev.text}` : ev.text;
          showBubble(spokenText, heard, 0, false);
          if (ev.audio_b64) {
            const sentenceText = ev.text;
            playChain = playChain.then(() => {
              if (myGeneration !== speechGeneration) return null;
              if (!firstAudioLogged) {
                firstAudioLogged = true;
                console.info(`[deepsiki] first audio after ${Math.round(performance.now() - tStart)}ms`);
              }
              showSubtitle(sentenceText, 0, false);
              dockEl.classList.remove("thinking");
              return playAudioBase64(ev.audio_b64, ev.audio_mime || "audio/wav");
            });
          } else {
            dockEl.classList.remove("thinking");
            showSubtitle(ev.text, 4500, false);
          }
        } else if (ev.type === "error") {
          streamError = ev.detail || "LLM error";
        } else if (ev.type === "done") {
          console.info(
            `[deepsiki] reply timings: first_token=${ev.first_token_ms}ms first_audio=${ev.first_audio_ms}ms total=${ev.total_ms}ms`
          );
          if (ev.memories_added && ev.memories_added.length > 0) {
            fetch("/api/history").then((r) => (r.ok ? r.json() : null)).then((h) => {
              if (h && h.memories) renderMemories(h.memories);
            }).catch(() => {});
          }
        }
      });

      if (streamError && !spokenText) {
        throw new Error(streamError);
      }
      await playChain;
      if (animator && !isSpeaking) animator.setState("idle");

      scheduleSubtitleHide(2800);
      clearTimeout(bubbleHideTimer);
      bubbleHideTimer = setTimeout(() => {
        if (!isSpeaking && !isBusy) bubbleEl.classList.add("hidden");
      }, 6500);
    } catch (err) {
      if (animator) {
        animator.setState("idle");
        animator.setEmotion("sad", "tilt", 5000);
      }
      showSubtitle("어, 두뇌 연결이 잠깐 끊겼어. 로컬 LLM이 켜져 있는지 확인해 줄래?", 5000, false);
      showBubble("어, 두뇌 연결이 잠깐 끊겼어. 로컬 LLM이 켜져 있는지 확인해 줄래?", "", 6000);
      console.error(err);
    } finally {
      isBusy = false;
      lastActivityAt = Date.now();
      dockEl.classList.remove("thinking");
      updateStopBtn();
    }
  }

  async function streamChat(body, onEvent) {
    const res = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok || !res.body) {
      throw new Error(`chat stream HTTP ${res.status}`);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    const handleLine = (line) => {
      const trimmed = line.trim();
      if (!trimmed) return;
      try {
        onEvent(JSON.parse(trimmed));
      } catch (err) {
        console.warn("Bad stream line:", err);
      }
    };
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0) {
        handleLine(buf.slice(0, nl));
        buf = buf.slice(nl + 1);
      }
    }
    buf += decoder.decode();
    handleLine(buf);
  }

  // -------------------------------------------------------------------------
  // 4. Rock-Solid Continuous VAD Mic (16kHz PCM WAV -> SenseVoiceSmall CPU)
  // -------------------------------------------------------------------------
  let micActive = false;
  let micStream = null;
  let micCtx = null;
  let micNode = null;
  let isCapturingSpeech = false;
  let speechChunks = [];
  let preRollChunks = [];
  const PRE_ROLL_MAX_SAMPLES = 6400; // 400ms @ 16kHz
  let preRollSamples = 0;
  let lastVoiceAt = 0;
  let speechStartAt = 0;
  let sttInFlight = false;
  let pttFinishNow = false; // second push-to-talk press: send what was said so far
  let pttHolding = false; // Right Ctrl is held: listen only while it is down, send on release

  function downsampleTo16k(float32, inputRate) {
    if (inputRate === 16000) return float32;
    const ratio = inputRate / 16000;
    const outLen = Math.floor(float32.length / ratio);
    const out = new Float32Array(outLen);
    for (let i = 0; i < outLen; i++) {
      out[i] = float32[Math.floor(i * ratio)];
    }
    return out;
  }

  function encodeWav16k(chunks) {
    let total = 0;
    for (const c of chunks) total += c.length;
    const buf = new ArrayBuffer(44 + total * 2);
    const view = new DataView(buf);
    const writeStr = (off, s) => {
      for (let i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i));
    };
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + total * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, 16000, true);
    view.setUint32(28, 32000, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, total * 2, true);

    let offset = 44;
    for (const chunk of chunks) {
      for (let i = 0; i < chunk.length; i++) {
        const s = Math.max(-1, Math.min(1, chunk[i]));
        view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
        offset += 2;
      }
    }
    return new Blob([buf], { type: "audio/wav" });
  }

  async function flushSpeechToStt(chunks) {
    if (sttInFlight || isBusy) return;
    sttInFlight = true;
    try {
      const wavBlob = encodeWav16k(chunks);
      const fd = new FormData();
      fd.append("file", wavBlob, "utterance.wav");
      const res = await fetch("/api/stt", { method: "POST", body: fd });
      if (!res.ok) return;
      const data = await res.json();
      const transcript = (data.text || "").trim();
      if (transcript.length >= 2) {
        await sendMessage(transcript, true);
      } else {
        console.info("[deepsiki] STT empty/filtered");
        if (!isBusy && !isSpeaking) showSubtitle("");
        if (animator && !isBusy) animator.setState("idle");
      }
    } catch (err) {
      console.warn("STT transient error (mic stays active):", err);
      if (animator && !isBusy) animator.setState("idle");
    } finally {
      sttInFlight = false;
    }
  }

  // Over Parsec the client's mic arrives as an extra input device on this PC, while the
  // Windows default stays the PC's own mic. Prefer a Parsec mic whenever one is present,
  // and follow it in or out as clients connect and disconnect (see "devicechange" below).
  let micDeviceId = "";
  async function pickMicDeviceId() {
    try {
      const inputs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput");
      const parsec = inputs.find((d) => /parsec/i.test(d.label));
      return parsec ? parsec.deviceId : "";
    } catch (_) {
      return "";
    }
  }

  async function startMic() {
    if (micActive) return;
    try {
      micDeviceId = await pickMicDeviceId();
      const audio = {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
        channelCount: 1,
      };
      if (micDeviceId) audio.deviceId = { exact: micDeviceId };
      micStream = await navigator.mediaDevices.getUserMedia({ audio });
      console.log("[mic] input:", micStream.getAudioTracks()[0]?.label || "default");
      micCtx = new (window.AudioContext || window.webkitAudioContext)();
      const src = micCtx.createMediaStreamSource(micStream);
      micNode = micCtx.createScriptProcessor(2048, 1, 1);

      micNode.onaudioprocess = (ev) => {
        if (!micActive) return;
        const input = ev.inputBuffer.getChannelData(0);
        const now = performance.now();

        if (isSpeaking || isBusy || sttInFlight || now < speakingCooldownUntil) {
          isCapturingSpeech = false;
          speechChunks = [];
          micBtn.classList.remove("recording");
          micRing.style.opacity = "0";
          return;
        }

        let sum = 0;
        for (let i = 0; i < input.length; i++) sum += input[i] * input[i];
        const rms = Math.sqrt(sum / input.length);
        const th = Number(settings.vad_threshold || 0.018);

        const level = Math.min(1, rms / (th * 4));
        micRing.style.opacity = level > 0.12 ? String(0.35 + level * 0.65) : "0";
        micRing.style.transform = `scale(${(1 + level * 0.35).toFixed(2)})`;

        const pcm16k = downsampleTo16k(new Float32Array(input), micCtx.sampleRate);

        if (!isCapturingSpeech) {
          preRollChunks.push(pcm16k);
          preRollSamples += pcm16k.length;
          while (preRollSamples > PRE_ROLL_MAX_SAMPLES && preRollChunks.length > 1) {
            preRollSamples -= preRollChunks.shift().length;
          }

          const pttArmed = now < pttArmedUntil;
          if (pttArmed ? rms > th * 0.7 : rms > th && !settings.ptt_only) {
            isCapturingSpeech = true;
            lastActivityAt = Date.now();
            speechStartAt = now;
            lastVoiceAt = now;
            speechChunks = preRollChunks.slice();
            preRollChunks = [];
            preRollSamples = 0;
            micBtn.classList.add("recording");
            if (animator) animator.setState("listening");
          }
        } else {
          speechChunks.push(pcm16k);
          if (rms > th * 0.75) {
            lastVoiceAt = now;
          }

          const silenceMs = now - lastVoiceAt;
          const totalMs = now - speechStartAt;
          const maxSilence = Number(settings.vad_silence_ms || 850);

          // While Right Ctrl is held, pauses don't end the utterance; releasing it does.
          const ended = pttHolding ? totalMs >= 30000 : silenceMs >= maxSilence || totalMs >= 12000;
          if (ended || pttFinishNow) {
            const toSend = speechChunks;
            isCapturingSpeech = false;
            pttArmedUntil = 0;
            pttFinishNow = false;
            speechChunks = [];
            micBtn.classList.remove("recording");
            if (totalMs >= 360) {
              flushSpeechToStt(toSend);
            } else if (animator) {
              animator.setState("idle");
            }
          }
        }
      };

      src.connect(micNode);
      micNode.connect(micCtx.destination);
      micActive = true;
      // Device names are hidden until the first capture is granted, so the Parsec mic can be
      // missed on the very first start: look again now that the mic is open.
      if (!micDeviceId) recheckMicDevice(300);
      micBtn.classList.add("listening");
      dockEl.classList.add("active");
      if (animator) animator.setEmotion("curious", "lean", 2500);
      showBubble("귀 기울이고 있어! 편하게 말해줘.", "", 2500);
    } catch (err) {
      console.error("Mic init failed:", err);
      showBubble("마이크 권한을 열 수 없어. 마이크 연결을 확인해 줄래?", "", 4000);
    }
  }

  let micSwitchTimer = null;
  function recheckMicDevice(delayMs = 800) {
    clearTimeout(micSwitchTimer);
    micSwitchTimer = setTimeout(async () => {
      if (!micActive) return;
      const want = await pickMicDeviceId();
      if (want === micDeviceId) return;
      console.log("[mic] input device changed, reopening mic", want ? "(Parsec)" : "(default)");
      stopMic();
      await startMic();
    }, delayMs);
  }
  navigator.mediaDevices?.addEventListener?.("devicechange", () => recheckMicDevice());

  function stopMic() {
    micActive = false;
    isCapturingSpeech = false;
    speechChunks = [];
    preRollChunks = [];
    preRollSamples = 0;
    if (micNode) {
      try { micNode.disconnect(); } catch (_) {}
      micNode = null;
    }
    if (micCtx) {
      try { micCtx.close(); } catch (_) {}
      micCtx = null;
    }
    if (micStream) {
      micStream.getTracks().forEach((t) => t.stop());
      micStream = null;
    }
    micBtn.classList.remove("listening", "recording");
    micRing.style.opacity = "0";
    dockEl.classList.remove("active");
    if (animator && !isBusy && !isSpeaking) animator.setState("idle");
  }

  // -------------------------------------------------------------------------
  // 5. Settings & Memory UI
  // -------------------------------------------------------------------------
  const segBtns = Array.from(document.querySelectorAll(".seg-btn"));
  const ttsSegBtns = Array.from(document.querySelectorAll(".tts-seg-btn"));
  const browserSegBtns = Array.from(document.querySelectorAll(".browser-seg-btn"));
  const apiFields = document.getElementById("api-fields");
  const supertonicFields = document.getElementById("supertonic-fields");
  const sovitsFields = document.getElementById("sovits-fields");
  const setSovitsVoice = document.getElementById("set-sovits-voice");
  const setSovitsText = document.getElementById("set-sovits-text");
  const sovitsFile = document.getElementById("sovits-file");
  const sovitsUploadStatus = document.getElementById("sovits-upload-status");
  const btnSovitsUpload = document.getElementById("btn-sovits-upload");
  const btnSovitsPreview = document.getElementById("btn-sovits-preview");
  const btnSovitsText = document.getElementById("btn-sovits-text");
  let sovitsVoices = [];
  const cdpFields = document.getElementById("cdp-fields");
  const setApiUrl = document.getElementById("set-api-url");
  const setApiModel = document.getElementById("set-api-model");
  const setApiEffort = document.getElementById("set-api-effort");
  const setApiKey = document.getElementById("set-api-key");
  const setTtsEnabled = document.getElementById("set-tts-enabled");
  const setSupertonicVoice = document.getElementById("set-supertonic-voice");
  const setSupertonicSpeed = document.getElementById("set-supertonic-speed");
  const speedVal = document.getElementById("speed-val");
  const btnTtsPreview = document.getElementById("btn-tts-preview");
  const setSubtitleEnabled = document.getElementById("set-subtitle-enabled");
  const setWebSearchEnabled = document.getElementById("set-web-search-enabled");
  const setPcControlEnabled = document.getElementById("set-pc-control-enabled");
  const setBrowserAgentEnabled = document.getElementById("set-browser-agent-enabled");
  const setBrowserCdpUrl = document.getElementById("set-browser-cdp-url");
  const setMonitorEnabled = document.getElementById("set-monitor-enabled");
  const setResourceAlertEnabled = document.getElementById("set-resource-alert-enabled");
  const monitorLiveText = document.getElementById("monitor-live-text");
  const btnMonitorStop = document.getElementById("btn-monitor-stop");
  const setBubbleEnabled = document.getElementById("set-bubble-enabled");
  const setAutoScreen = document.getElementById("set-auto-screen");
  const setProactive = document.getElementById("set-proactive");
  const setProactiveMin = document.getElementById("set-proactive-min");
  const setPttOnly = document.getElementById("set-ptt-only");
  const setPersonaPrompt = document.getElementById("set-persona-prompt");
  const setTtsVol = document.getElementById("set-tts-vol");
  const volVal = document.getElementById("vol-val");
  const setVadTh = document.getElementById("set-vad-th");
  const vadVal = document.getElementById("vad-val");
  const memInput = document.getElementById("mem-input");
  const memAddBtn = document.getElementById("mem-add-btn");
  const memList = document.getElementById("mem-list");

  function syncSettingsUI() {
    segBtns.forEach((b) => b.classList.toggle("active", b.dataset.mode === settings.llm_mode));
    apiFields.classList.toggle("hidden", settings.llm_mode !== "api");
    const engine = settings.tts_engine || "supertonic";
    ttsSegBtns.forEach((b) => b.classList.toggle("active", b.dataset.engine === engine));
    if (supertonicFields) supertonicFields.classList.toggle("hidden", engine !== "supertonic");
    if (sovitsFields) {
      sovitsFields.classList.toggle("hidden", engine !== "sovits");
      if (engine === "sovits") loadSovitsVoices();
    }
    if (setSupertonicVoice) setSupertonicVoice.value = settings.supertonic_voice || "F1";
    if (setSupertonicSpeed) {
      const spd = Number(settings.supertonic_speed ?? 1.08);
      setSupertonicSpeed.value = String(spd);
      if (speedVal) speedVal.textContent = `${spd.toFixed(2)}x`;
    }
    setApiUrl.value = settings.api_llm_url || "";
    setApiModel.value = settings.api_llm_model || "";
    if (setApiEffort) setApiEffort.value = settings.api_reasoning_effort || "low";
    setApiKey.value = settings.api_llm_key || "";
    setTtsEnabled.checked = settings.tts_enabled !== false;
    if (setSubtitleEnabled) setSubtitleEnabled.checked = settings.subtitle_enabled !== false;
    if (setWebSearchEnabled) setWebSearchEnabled.checked = settings.web_search_enabled !== false;
    if (setPcControlEnabled) setPcControlEnabled.checked = settings.pc_control_enabled !== false;
    if (setBrowserAgentEnabled) setBrowserAgentEnabled.checked = settings.browser_agent_enabled !== false;
    const bmode = settings.browser_agent_mode || "dedicated";
    browserSegBtns.forEach((b) => b.classList.toggle("active", b.dataset.bmode === bmode));
    if (cdpFields) cdpFields.classList.toggle("hidden", bmode !== "cdp");
    if (setBrowserCdpUrl) setBrowserCdpUrl.value = settings.browser_cdp_url || "http://127.0.0.1:9222";
    if (setMonitorEnabled) setMonitorEnabled.checked = settings.monitor_enabled !== false;
    if (setResourceAlertEnabled) setResourceAlertEnabled.checked = settings.resource_alert_enabled !== false;
    if (setBubbleEnabled) setBubbleEnabled.checked = Boolean(settings.bubble_enabled);
    if (setAutoScreen) setAutoScreen.checked = Boolean(settings.auto_screen_watch);
    if (setProactive) setProactive.checked = settings.proactive_enabled !== false;
    if (setProactiveMin) setProactiveMin.value = String(settings.proactive_idle_min ?? 10);
    if (setPttOnly) setPttOnly.checked = Boolean(settings.ptt_only);
    micBtn.title = settings.ptt_only
      ? "눌러서 말하기 (클릭 · 오른쪽 Ctrl · Ctrl+Shift+Space)"
      : "음성 대화 켜기/끄기 (자동 음성 감지)";
    if (setPersonaPrompt) setPersonaPrompt.value = settings.persona_prompt || "";
    setTtsVol.value = String(settings.tts_volume ?? 0.9);
    volVal.textContent = `${Math.round(Number(setTtsVol.value) * 100)}%`;
    setVadTh.value = String(settings.vad_threshold ?? 0.018);
    vadVal.textContent = Number(setVadTh.value).toFixed(3);
  }

  function renderMemories(memories) {
    memList.innerHTML = "";
    for (const m of memories || []) {
      const li = document.createElement("li");
      const span = document.createElement("span");
      span.textContent = m.fact;
      const del = document.createElement("button");
      del.textContent = "×";
      del.type = "button";
      del.title = "이 기억 지우기";
      del.setAttribute("aria-label", `기억 지우기: ${m.fact}`);
      del.onclick = async () => {
        const r = await fetch(`/api/memory/${m.id}`, { method: "DELETE" });
        if (r.ok) renderMemories((await r.json()).memories);
      };
      li.append(span, del);
      memList.appendChild(li);
    }
  }

  async function loadBackendState() {
    try {
      const [sRes, hRes] = await Promise.all([fetch("/api/settings"), fetch("/api/history")]);
      if (sRes.ok) {
        settings = await sRes.json();
        syncSettingsUI();
      }
      if (hRes.ok) {
        const h = await hRes.json();
        renderMemories(h.memories || []);
      }
    } catch (err) {
      console.warn("Failed to load initial backend state:", err);
    }
  }

  micBtn.addEventListener("click", () => {
    // ptt_only ignores ambient speech, so a click must arm one push-to-talk utterance.
    if (settings.ptt_only) {
      pushToTalk({ hold: false });
      return;
    }
    if (micActive) stopMic();
    else startMic();
  });

  screenBtn.addEventListener("click", () => {
    screenArmed = !screenArmed;
    screenBtn.classList.toggle("screen-armed", screenArmed);
    if (screenArmed) {
      if (animator) animator.setEmotion("curious", "lean", 2500);
      showBubble("다음 대화 때 화면 같이 볼게!", "", 2500);
    }
  });

  sendBtn.addEventListener("click", () => {
    const val = chatInput.value;
    chatInput.value = "";
    sendMessage(val, false);
  });

  chatInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      const val = chatInput.value;
      chatInput.value = "";
      sendMessage(val, false);
    }
  });

  let monitorFetchInFlight = false;
  async function refreshMonitorBox() {
    if (!monitorLiveText || monitorFetchInFlight) return;
    monitorFetchInFlight = true;
    try {
      const r = await fetch("/api/monitor/status");
      if (!r.ok) return;
      const d = await r.json();
      const gpuPart = d.gpu ? `GPU ${d.gpu.temp_c}°C · VRAM ${d.gpu.vram_used_mb}/${d.gpu.vram_total_mb}MB` : "GPU 정보 없음";
      const ramPart = d.ram ? `RAM ${d.ram.ram_used_gb}/${d.ram.ram_total_gb}GB (${d.ram.ram_pct}%)` : "";
      const wCount = (d.watches?.processes?.length || 0) + (d.watches?.logs?.length || 0);
      monitorLiveText.textContent = [gpuPart, ramPart, wCount ? `감시 중 ${wCount}건` : ""]
        .filter(Boolean)
        .join("\n");
      if (btnMonitorStop) btnMonitorStop.classList.toggle("hidden", wCount === 0);
    } catch (_) {
      if (monitorLiveText) monitorLiveText.textContent = "모니터링 정보 조회 실패";
    } finally {
      monitorFetchInFlight = false;
    }
  }

  if (btnMonitorStop) {
    btnMonitorStop.addEventListener("click", async () => {
      await fetch("/api/monitor/stop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: "process", target: "all" }),
      }).catch(() => {});
      refreshMonitorBox();
    });
  }

  // --- Settings panel: open/close, live monitor polling, tabs, Esc ---
  const MONITOR_POLL_MS = 4000;
  let monitorPollTimer = null;

  function isSettingsOpen() {
    return !settingsPanel.classList.contains("hidden");
  }

  function startMonitorPolling() {
    stopMonitorPolling();
    refreshMonitorBox();
    monitorPollTimer = setInterval(() => {
      if (!isSettingsOpen()) {
        stopMonitorPolling();
        return;
      }
      if (!document.hidden) refreshMonitorBox();
    }, MONITOR_POLL_MS);
  }

  function stopMonitorPolling() {
    if (monitorPollTimer) clearInterval(monitorPollTimer);
    monitorPollTimer = null;
  }

  function openSettings() {
    settingsPanel.classList.remove("hidden");
    settingsBtn.setAttribute("aria-expanded", "true");
    positionUiAroundAvatar();
    startMonitorPolling();
  }

  function closeSettings() {
    settingsPanel.classList.add("hidden");
    settingsBtn.setAttribute("aria-expanded", "false");
    stopMonitorPolling();
  }

  settingsBtn.addEventListener("click", () => {
    if (isSettingsOpen()) closeSettings();
    else openSettings();
  });
  settingsClose.addEventListener("click", closeSettings);

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.isComposing || !isSettingsOpen()) return;
    e.preventDefault();
    const hadFocusInside = settingsPanel.contains(document.activeElement);
    closeSettings();
    if (hadFocusInside) settingsBtn.focus();
  });

  const TAB_KEY = "deepsiki_settings_tab";
  const tabBtns = Array.from(document.querySelectorAll(".tab-btn"));

  function selectTab(name, focus = false) {
    let found = false;
    tabBtns.forEach((b) => {
      const on = b.dataset.tab === name;
      if (on) found = true;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
      b.tabIndex = on ? 0 : -1;
      const pane = document.getElementById(b.getAttribute("aria-controls"));
      if (pane) pane.classList.toggle("hidden", !on);
      if (on && focus) b.focus();
    });
    if (!found && tabBtns.length) return selectTab(tabBtns[0].dataset.tab, focus);
    const body = settingsPanel.querySelector(".panel-body");
    if (body) body.scrollTop = 0;
    try { localStorage.setItem(TAB_KEY, name); } catch (_) {}
  }

  tabBtns.forEach((btn, i) => {
    btn.addEventListener("click", () => selectTab(btn.dataset.tab));
    btn.addEventListener("keydown", (e) => {
      let next = -1;
      if (e.key === "ArrowRight") next = (i + 1) % tabBtns.length;
      else if (e.key === "ArrowLeft") next = (i - 1 + tabBtns.length) % tabBtns.length;
      else if (e.key === "Home") next = 0;
      else if (e.key === "End") next = tabBtns.length - 1;
      if (next < 0) return;
      e.preventDefault();
      selectTab(tabBtns[next].dataset.tab, true);
    });
  });
  try { selectTab(localStorage.getItem(TAB_KEY) || "voice"); } catch (_) { selectTab("voice"); }

  segBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      settings.llm_mode = btn.dataset.mode;
      syncSettingsUI();
    });
  });

  ttsSegBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      settings.tts_engine = btn.dataset.engine;
      syncSettingsUI();
    });
  });

  browserSegBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      settings.browser_agent_mode = btn.dataset.bmode;
      syncSettingsUI();
    });
  });

  // GPT-SoVITS voices: pick one, make one from any recording, or fix its transcript.
  async function loadSovitsVoices(selectId) {
    if (!setSovitsVoice) return;
    try {
      const data = await (await fetch("/api/voices")).json();
      sovitsVoices = data.voices || [];
      const current = selectId || settings.sovits_voice || data.current;
      setSovitsVoice.innerHTML = "";
      for (const v of sovitsVoices) {
        const opt = document.createElement("option");
        opt.value = v.id;
        opt.textContent = v.label;
        setSovitsVoice.appendChild(opt);
      }
      if (sovitsVoices.some((v) => v.id === current)) setSovitsVoice.value = current;
      settings.sovits_voice = setSovitsVoice.value;
      syncSovitsText();
    } catch (err) {
      console.warn("voice list error:", err);
    }
  }
  function syncSovitsText() {
    const v = sovitsVoices.find((x) => x.id === setSovitsVoice.value);
    if (setSovitsText) setSovitsText.value = v ? v.text : "";
  }
  async function saveSovitsVoice(id) {
    settings.sovits_voice = id;
    await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sovits_voice: id }),
    });
  }
  if (setSovitsVoice) {
    setSovitsVoice.addEventListener("change", () => {
      syncSovitsText();
      saveSovitsVoice(setSovitsVoice.value);
    });
  }
  if (btnSovitsUpload && sovitsFile) {
    btnSovitsUpload.addEventListener("click", () => sovitsFile.click());
    sovitsFile.addEventListener("change", async () => {
      const f = sovitsFile.files && sovitsFile.files[0];
      sovitsFile.value = "";
      if (!f) return;
      btnSovitsUpload.disabled = true;
      if (sovitsUploadStatus) sovitsUploadStatus.textContent = "만드는 중...";
      try {
        const form = new FormData();
        form.append("file", f, f.name);
        const res = await fetch("/api/voices/upload", { method: "POST", body: form });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || res.statusText);
        settings.sovits_voice = data.id;
        await loadSovitsVoices(data.id);
        if (sovitsUploadStatus) sovitsUploadStatus.textContent = `완료 (${data.seconds}초)`;
      } catch (err) {
        if (sovitsUploadStatus) sovitsUploadStatus.textContent = `실패: ${err.message}`;
      } finally {
        btnSovitsUpload.disabled = false;
      }
    });
  }
  if (btnSovitsText && setSovitsText) {
    btnSovitsText.addEventListener("click", async () => {
      const text = setSovitsText.value.trim();
      if (!text || !setSovitsVoice.value) return;
      const res = await fetch(`/api/voices/${encodeURIComponent(setSovitsVoice.value)}/text`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text }),
      });
      if (res.ok) {
        const data = await res.json();
        settings.sovits_voice = data.id;
        await loadSovitsVoices(data.id);
        btnSovitsText.textContent = "저장됨";
        setTimeout(() => { btnSovitsText.textContent = "저장"; }, 1500);
      }
    });
  }
  if (btnSovitsPreview) {
    btnSovitsPreview.addEventListener("click", async () => {
      const orig = btnSovitsPreview.textContent;
      btnSovitsPreview.disabled = true;
      btnSovitsPreview.textContent = "...";
      const line = "안녕! 이 목소리 어때? 나랑 잘 어울리는 것 같아?";
      try {
        const res = await fetch("/api/tts/preview", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ engine: "sovits", voice: setSovitsVoice.value, text: line }),
        });
        if (res.ok) {
          const data = await res.json();
          showSubtitle(line);
          await playAudioBase64(data.audio_b64, data.audio_mime || "audio/wav");
          scheduleSubtitleHide(2200);
        }
      } catch (err) {
        console.warn("voice preview error:", err);
      } finally {
        btnSovitsPreview.disabled = false;
        btnSovitsPreview.textContent = orig;
      }
    });
  }

  if (setSupertonicSpeed) {
    setSupertonicSpeed.addEventListener("input", () => {
      if (speedVal) speedVal.textContent = `${Number(setSupertonicSpeed.value).toFixed(2)}x`;
    });
  }

  if (btnTtsPreview) {
    btnTtsPreview.addEventListener("click", async () => {
      const orig = btnTtsPreview.textContent;
      btnTtsPreview.disabled = true;
      btnTtsPreview.textContent = "...";
      try {
        const res = await fetch("/api/tts/preview", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            engine: settings.tts_engine || "supertonic",
            voice: setSupertonicVoice ? setSupertonicVoice.value : "F1",
            speed: setSupertonicSpeed ? Number(setSupertonicSpeed.value) : 1.08,
            text: "안녕! 이 목소리 어때? 나랑 잘 어울리는 것 같아?",
          }),
        });
        if (res.ok) {
          const data = await res.json();
          if (animator) animator.setEmotion("happy", "tilt", 4000);
          showSubtitle("안녕! 이 목소리 어때? 나랑 잘 어울리는 것 같아?");
          await playAudioBase64(data.audio_b64, data.audio_mime || "audio/wav");
          scheduleSubtitleHide(2200);
        }
      } catch (err) {
        console.warn("TTS preview error:", err);
      } finally {
        btnTtsPreview.disabled = false;
        btnTtsPreview.textContent = orig;
      }
    });
  }

  setTtsVol.addEventListener("input", () => {
    volVal.textContent = `${Math.round(Number(setTtsVol.value) * 100)}%`;
  });
  setVadTh.addEventListener("input", () => {
    vadVal.textContent = Number(setVadTh.value).toFixed(3);
  });

  document.getElementById("btn-save-settings").addEventListener("click", async () => {
    const payload = {
      llm_mode: settings.llm_mode,
      api_llm_url: setApiUrl.value.trim(),
      api_llm_model: setApiModel.value.trim(),
      api_reasoning_effort: setApiEffort ? setApiEffort.value : "low",
      api_llm_key: setApiKey.value.trim(),
      tts_enabled: setTtsEnabled.checked,
      tts_engine: settings.tts_engine || "supertonic",
      supertonic_voice: setSupertonicVoice ? setSupertonicVoice.value : "F1",
      supertonic_speed: setSupertonicSpeed ? Number(setSupertonicSpeed.value) : 1.08,
      subtitle_enabled: setSubtitleEnabled ? setSubtitleEnabled.checked : true,
      web_search_enabled: setWebSearchEnabled ? setWebSearchEnabled.checked : true,
      pc_control_enabled: setPcControlEnabled ? setPcControlEnabled.checked : true,
      browser_agent_enabled: setBrowserAgentEnabled ? setBrowserAgentEnabled.checked : true,
      browser_agent_mode: settings.browser_agent_mode || "dedicated",
      browser_cdp_url: setBrowserCdpUrl ? setBrowserCdpUrl.value.trim() : "http://127.0.0.1:9222",
      monitor_enabled: setMonitorEnabled ? setMonitorEnabled.checked : true,
      resource_alert_enabled: setResourceAlertEnabled ? setResourceAlertEnabled.checked : true,
      bubble_enabled: setBubbleEnabled ? setBubbleEnabled.checked : false,
      auto_screen_watch: setAutoScreen ? setAutoScreen.checked : false,
      proactive_enabled: setProactive ? setProactive.checked : true,
      proactive_idle_min: setProactiveMin ? Math.max(2, Number(setProactiveMin.value) || 10) : 10,
      ptt_only: setPttOnly ? setPttOnly.checked : false,
      persona_prompt: setPersonaPrompt ? setPersonaPrompt.value.trim() : "",
      tts_volume: Number(setTtsVol.value),
      vad_threshold: Number(setVadTh.value),
    };
    const r = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (r.ok) {
      settings = await r.json();
      syncSettingsUI();
      closeSettings();
      if (animator) animator.setEmotion("happy", "nod", 2500);
      showBubble("설정 저장했어!", "", 2200);
    }
  });

  memAddBtn.addEventListener("click", async () => {
    const fact = memInput.value.trim();
    if (!fact) return;
    memInput.value = "";
    const r = await fetch("/api/memory", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fact }),
    });
    if (r.ok) {
      renderMemories((await r.json()).memories);
      if (animator) animator.setEmotion("happy", "nod", 2500);
    }
  });

  document.getElementById("btn-reset-pos").addEventListener("click", () => {
    localStorage.removeItem(POS_KEY);
    if (live2dModel) {
      const rawH = live2dModel.height / (live2dModel.scale.y || 1) || 2000;
      const autoScale = Math.max(0.05, Math.min(0.6, (window.innerHeight * 0.52) / rawH));
      live2dModel.scale.set(autoScale);
      live2dModel.position.set(window.innerWidth - 220, window.innerHeight - 310);
      positionUiAroundAvatar();
    }
  });

  document.getElementById("btn-clear-chat").addEventListener("click", async () => {
    await fetch("/api/history", { method: "DELETE" });
    showBubble("대화 기록을 깔끔하게 비웠어!", "", 2500);
  });

  if (window.deepsikiOverlay && typeof window.deepsikiOverlay.onBubbleToggle === "function") {
    window.deepsikiOverlay.onBubbleToggle((visible) => {
      settings.bubble_enabled = visible;
      if (setBubbleEnabled) setBubbleEnabled.checked = visible;
      if (!visible) bubbleEl.classList.add("hidden");
      fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ bubble_enabled: visible }),
      }).catch(() => {});
    });
  }

  // Push-to-talk. Right Ctrl: listens only while held, releasing sends. Ctrl+Shift+Space (no
  // release event): press, then speak; a pause sends it. Pressing while
  // 딥식이 talks cuts her off; pressing again while you talk sends right away.
  async function pushToTalk(opts = {}) {
    console.info("[deepsiki] push-to-talk", opts.hold ? "(hold)" : "");
    if (opts.hold) pttHolding = true;
    if (isCapturingSpeech && !opts.hold) {
      pttFinishNow = true;
      return;
    }
    if (isSpeaking) {
      stopPlayback(); // her reply stays "busy" until its audio chain unwinds
      speakingCooldownUntil = 0;
      for (let i = 0; i < 15 && isBusy; i++) await new Promise((r) => setTimeout(r, 100));
    }
    if (isBusy || sttInFlight) return;
    if (!micActive) await startMic();
    if (opts.hold && !pttHolding) return; // released while the mic was starting
    pttArmedUntil = performance.now() + (opts.hold ? 30000 : 8000);
    if (animator) animator.setState("listening");
    showSubtitle("듣고 있어요", 8000, true);
  }
  if (window.deepsikiOverlay && typeof window.deepsikiOverlay.onPushToTalk === "function") {
    window.deepsikiOverlay.onPushToTalk((opts) => { pushToTalk(opts || {}); });
  }
  if (window.deepsikiOverlay && typeof window.deepsikiOverlay.onPushToTalkRelease === "function") {
    // Released while speech is being captured: that was hold-to-talk, send it now. A quick tap
    // releases before any speech starts, so it falls through to pause-to-send.
    window.deepsikiOverlay.onPushToTalkRelease(() => {
      pttHolding = false;
      if (isCapturingSpeech) {
        pttFinishNow = true; // send what was said while the key was down
      } else if (performance.now() < pttArmedUntil) {
        pttArmedUntil = 0; // released before saying anything: stop listening
        showSubtitle("");
        if (animator && !isSpeaking && !isBusy) animator.setState("idle");
      }
    });
  }

  // Speak first: after proactive_idle_min of quiet 딥식이 starts a topic herself. Each
  // unanswered one doubles the wait, and after two in a row she waits for the user.
  let proactiveJitter = Math.random();
  setInterval(() => {
    if (!settings.proactive_enabled || document.hidden) return;
    if (isBusy || isSpeaking || isCapturingSpeech || sttInFlight || proactiveUnanswered >= 2) return;
    const baseMin = Math.max(2, Number(settings.proactive_idle_min || 10));
    const needMs = baseMin * 60000 * (1 + proactiveUnanswered) * (0.8 + 0.4 * proactiveJitter);
    const idleMs = Date.now() - lastActivityAt;
    if (idleMs < needMs) return;
    proactiveUnanswered += 1;
    proactiveJitter = Math.random();
    sendMessage("", false, false, { proactive: true, idleMin: Math.round(idleMs / 60000) });
  }, 20000);

  if (window.deepsikiOverlay && typeof window.deepsikiOverlay.onScreenLookTrigger === "function") {
    window.deepsikiOverlay.onScreenLookTrigger(() => {
      if (!isBusy) {
        if (animator) animator.setEmotion("curious", "lean", 2500);
        sendMessage("지금 내 화면 보고 한마디 해줘.", false, true);
      }
    });
  }

  // Free screen watcher (every 10s when enabled). Two triggers, both cost nothing until fired:
  //  1) the user switched app/tab/video: the active window title changed and stayed for one
  //     more poll (quick alt-tabs are ignored)
  //  2) a big visual change inside the same window (tiny 48x27 frame difference)
  let prevThumb = null;
  let lastAutoScreenAt = 0;
  let lastWindowTitle = "";
  let pendingWindowTitle = "";
  setInterval(async () => {
    if (!settings.auto_screen_watch || isBusy || isSpeaking || isCapturingSpeech) return;
    const cooldownMs = Math.max(30, Number(settings.auto_screen_cooldown_sec || 75)) * 1000;
    let reason = null;

    let title = "";
    try {
      const r = await fetch("/api/screen/active");
      if (r.ok) title = String((await r.json()).title || "");
    } catch (_) {}
    if (title && title !== lastWindowTitle) {
      if (title === pendingWindowTitle) {
        const isFirstSeen = !lastWindowTitle;
        lastWindowTitle = title;
        pendingWindowTitle = "";
        if (!isFirstSeen) reason = "switch";
      } else {
        pendingWindowTitle = title;
      }
    } else {
      pendingWindowTitle = "";
    }

    if (window.deepsikiOverlay && typeof window.deepsikiOverlay.captureThumbBytes === "function") {
      try {
        const curThumb = await window.deepsikiOverlay.captureThumbBytes();
        if (curThumb && curThumb.length) {
          if (prevThumb && prevThumb.length === curThumb.length) {
            let diffSum = 0;
            const step = 4;
            for (let i = 0; i < curThumb.length; i += step) {
              diffSum += Math.abs(curThumb[i] - prevThumb[i]);
            }
            if (diffSum / (curThumb.length / step) >= 24) reason = reason || "change";
          }
          prevThumb = curThumb;
        }
      } catch (_) {}
    }

    if (reason && Date.now() - lastAutoScreenAt >= cooldownMs && !isBusy && !isSpeaking) {
      lastAutoScreenAt = Date.now();
      sendMessage(
        reason === "switch"
          ? "방금 다른 거 켰어. 지금 내 화면 보고 한마디 해줘."
          : "화면이 확 바뀌었어. 지금 내 화면 보고 한마디 해줘.",
        false,
        true
      );
    }
  }, 10000);

  // Proactive SSE listener (timers & reminders spoken automatically by 딥식이)
  function connectProactiveEvents() {
    try {
      const es = new EventSource("/api/events");
      es.onmessage = async (msg) => {
        try {
          const ev = JSON.parse(msg.data);
          if (ev.type === "stop") {
            stopPlayback();
            showSubtitle("");
            return;
          }
          if ((ev.type === "reminder" || ev.type === "monitor") && ev.text) {
            if (animator) animator.setEmotion(ev.emotion || "excited", ev.action || "bounce", 7000);
            showSubtitle(ev.text, 0, false);
            showBubble(ev.text, "", 6000, false);
            if (ev.audio_b64) {
              await playAudioBase64(ev.audio_b64, ev.audio_mime || "audio/wav");
            }
            scheduleSubtitleHide(3500);
          }
        } catch (_) {}
      };
      es.onerror = () => {
        try { es.close(); } catch (_) {}
        setTimeout(connectProactiveEvents, 5000);
      };
    } catch (_) {}
  }

  loadBackendState().then(() => {
    connectProactiveEvents();
    return initLive2D();
  });
})();
