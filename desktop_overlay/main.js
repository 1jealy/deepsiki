const {
  app,
  BrowserWindow,
  ipcMain,
  screen,
  Tray,
  Menu,
  session,
  nativeImage,
  desktopCapturer,
  globalShortcut,
} = require("electron");
const path = require("path");
const fs = require("fs");

const APP_URL = process.env.DEEPSIKI_URL || "http://127.0.0.1:48920/";

if (!app.requestSingleInstanceLock()) {
  app.quit();
  process.exit(0);
}

app.commandLine.appendSwitch("enable-transparent-visuals");
app.commandLine.appendSwitch("autoplay-policy", "no-user-gesture-required");

let mainWindow = null;
let tray = null;
let forceClickThrough = false;
let alwaysOnTop = true;
let showBubble = false;
let lastIgnoreState = null;

function applyIgnoreMouse(ignore) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const effective = forceClickThrough ? true : Boolean(ignore);
  if (effective === lastIgnoreState) return;
  lastIgnoreState = effective;
  if (effective) {
    mainWindow.setIgnoreMouseEvents(true, { forward: true });
  } else {
    mainWindow.setIgnoreMouseEvents(false);
  }
}

function getTrayIcon() {
  const candidates = [
    path.resolve(__dirname, "icon.png"),
    path.resolve(__dirname, "..", "deepsiki_app", "static", "models", "deepseek-maid", "大肥鱼.png"),
  ];
  for (const p of candidates) {
    if (fs.existsSync(p)) {
      const img = nativeImage.createFromPath(p);
      if (!img.isEmpty()) return img.resize({ width: 32, height: 32 });
    }
  }
  return nativeImage.createEmpty();
}

function buildTrayMenu() {
  return Menu.buildFromTemplate([
    { label: "딥식이 데스크톱 컴패니언", enabled: false },
    { type: "separator" },
    {
      label: "보이기 / 숨기기",
      click: () => {
        if (!mainWindow || mainWindow.isDestroyed()) return;
        if (mainWindow.isVisible()) mainWindow.hide();
        else mainWindow.show();
      },
    },
    {
      label: "항상 맨 위 (Always on Top)",
      type: "checkbox",
      checked: alwaysOnTop,
      click: (item) => {
        alwaysOnTop = item.checked;
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.setAlwaysOnTop(alwaysOnTop, "floating");
        }
      },
    },
    {
      label: "지금 화면 보고 말 걸기 (Ctrl+Shift+S)",
      click: () => {
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.webContents.send("overlay:trigger-screen-look");
        }
      },
    },
    {
      label: "상단 말풍선 표시",
      type: "checkbox",
      checked: showBubble,
      click: (item) => {
        showBubble = item.checked;
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.webContents.send("overlay:set-bubble-visible", showBubble);
        }
      },
    },
    {
      label: "전체 클릭 투과 잠금 (방해 금지)",
      type: "checkbox",
      checked: forceClickThrough,
      click: (item) => {
        forceClickThrough = item.checked;
        lastIgnoreState = null;
        applyIgnoreMouse(forceClickThrough);
      },
    },
    {
      label: "에이전트 모드 열기 (Ctrl+Shift+A)",
      click: () => openAgentWindow(),
    },
    { type: "separator" },
    {
      label: "새로고침",
      click: () => {
        if (mainWindow && !mainWindow.isDestroyed()) mainWindow.reload();
      },
    },
    {
      label: "딥식이 완전히 끄기 (모델까지)",
      click: () => stopEverything(),
    },
    {
      label: "오버레이만 닫기",
      click: () => app.quit(),
    },
  ]);
}

// Turn off everything: backend, local LLM (frees VRAM/RAM), TTS, and this overlay.
// stop_deepsiki.ps1 also ends this process, so it runs detached from it.
function stopEverything() {
  const script = path.join(__dirname, "..", "stop_deepsiki.ps1");
  try {
    const child = require("child_process").spawn("powershell.exe",
      ["-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", script],
      { detached: true, stdio: "ignore", windowsHide: true });
    child.unref();
  } catch (_) {
    app.quit();
  }
}

// Agent mode: a normal window with the text chat that thinks and uses tools (/agent).
let agentWindow = null;
function openAgentWindow() {
  if (agentWindow && !agentWindow.isDestroyed()) {
    if (agentWindow.isMinimized()) agentWindow.restore();
    agentWindow.show();
    agentWindow.focus();
    return;
  }
  agentWindow = new BrowserWindow({
    width: 1360,
    height: 820,
    minWidth: 520,
    minHeight: 420,
    title: "딥식이 에이전트",
    backgroundColor: "#111214",
    autoHideMenuBar: true,
    webPreferences: { contextIsolation: true, nodeIntegration: false },
  });
  agentWindow.loadURL(new URL("agent", APP_URL).toString()).catch(() => {});
  // links in answers open in the user's browser, not inside this window
  agentWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/i.test(url)) require("electron").shell.openExternal(url);
    return { action: "deny" };
  });
  agentWindow.on("closed", () => { agentWindow = null; });
}

function createOverlayWindow() {
  const { x, y, width, height } = screen.getPrimaryDisplay().workArea;

  Menu.setApplicationMenu(null);

  mainWindow = new BrowserWindow({
    x,
    y,
    width,
    height,
    show: false,
    transparent: true,
    backgroundColor: "#00000000",
    backgroundMaterial: "none",
    frame: false,
    thickFrame: false,
    roundedCorners: false,
    autoHideMenuBar: true,
    hasShadow: false,
    resizable: false,
    movable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    focusable: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
    },
  });

  mainWindow.setMenuBarVisibility(false);
  mainWindow.setAlwaysOnTop(true, "floating");
  mainWindow.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  applyIgnoreMouse(true);

  mainWindow.once("ready-to-show", () => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    mainWindow.showInactive();
  });

  session.defaultSession.setPermissionRequestHandler((webContents, _permission, callback) => {
    const url = webContents.getURL() || "";
    if (url.startsWith("http://127.0.0.1:48920") || url.startsWith("http://localhost:48920")) {
      return callback(true);
    }
    callback(false);
  });

  mainWindow.webContents.on("did-fail-load", (_e, errorCode, errorDesc) => {
    console.warn(`[overlay] did-fail-load (${errorCode}): ${errorDesc} -> retrying in 1.2s`);
    if (mainWindow && !mainWindow.isDestroyed()) {
      setTimeout(() => {
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.loadURL(APP_URL).catch(() => {});
        }
      }, 1200);
    }
  });

  // The page is served without cache headers by older backends, so Electron kept running a stale
  // app.js after updates. Start from a clean HTTP cache every launch (it is all local anyway).
  session.defaultSession.clearCache()
    .catch(() => {})
    .finally(() => mainWindow.loadURL(APP_URL).catch(() => {}));

  mainWindow.webContents.on("render-process-gone", (_e, details) => {
    console.error("[overlay] render-process-gone:", details);
    if (mainWindow && !mainWindow.isDestroyed()) {
      setTimeout(() => mainWindow.loadURL(APP_URL), 1000);
    }
  });

  screen.on("display-metrics-changed", () => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    const b = screen.getPrimaryDisplay().workArea;
    mainWindow.setBounds(b);
  });
}

process.on("uncaughtException", (err) => {
  console.error("[overlay] uncaughtException:", err);
});

ipcMain.on("overlay:set-ignore-mouse", (_event, shouldIgnore) => {
  applyIgnoreMouse(Boolean(shouldIgnore));
});

const LAST_SCREEN_PATH = path.join(__dirname, "..", "deepsiki_app", "data", "last_screen.jpg");
// Full-resolution copy for the backend's OCR (small text is unreadable at 1280px).
const LAST_SCREEN_FULL_PATH = path.join(__dirname, "..", "deepsiki_app", "data", "last_screen_full.png");

// Screen look: capture the monitor the mouse is on, with Deepsiki herself excluded
// (content protection = WDA_EXCLUDEFROMCAPTURE on Windows 10 2004+), so the vision model
// reacts to what the user is doing instead of to the avatar. The last capture is kept at
// deepsiki_app/data/last_screen.jpg (overwritten each time) to check what she actually saw.
// Returns { image_b64 (768px JPEG for the vision model: same tokens as 1280px, ~3-5s faster), screen_full (true when the
// full-resolution PNG for OCR was written), cursor_x/cursor_y (mouse in full-res pixels) }.
ipcMain.handle("overlay:capture-screen", async () => {
  const cursorPoint = screen.getCursorScreenPoint();
  const display = screen.getDisplayNearestPoint(cursorPoint);
  const scale = display.scaleFactor || 1;
  const fullW = Math.round(display.size.width * scale);
  const fullH = Math.round(display.size.height * scale);
  const canHide = mainWindow && !mainWindow.isDestroyed();
  if (canHide) {
    mainWindow.setContentProtection(true);
    await new Promise((resolve) => setTimeout(resolve, 80)); // let DWM apply it before capturing
  }
  try {
    const sources = await desktopCapturer.getSources({
      types: ["screen"],
      thumbnailSize: { width: fullW, height: fullH },
    });
    if (!sources || !sources.length) return null;
    const source = sources.find((s) => String(s.display_id) === String(display.id)) || sources[0];
    const full = source.thumbnail;
    const fullSize = full.getSize();

    let screenFull = false;
    try {
      await fs.promises.writeFile(LAST_SCREEN_FULL_PATH, full.toPNG());
      screenFull = true;
    } catch (_) {}

    const small = full.resize({ width: 768, quality: "good" });
    const jpeg = small.toJPEG(80);
    fs.promises.writeFile(LAST_SCREEN_PATH, jpeg).catch(() => {});

    const kx = fullSize.width / Math.max(1, display.size.width);
    const ky = fullSize.height / Math.max(1, display.size.height);
    return {
      image_b64: jpeg.toString("base64"),
      screen_full: screenFull,
      cursor_x: Math.round((cursorPoint.x - display.bounds.x) * kx),
      cursor_y: Math.round((cursorPoint.y - display.bounds.y) * ky),
    };
  } finally {
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.setContentProtection(false);
  }
});

// Tiny 48x27 RGB buffer for free CPU screen-change detection (0% GPU)
ipcMain.handle("overlay:capture-thumb-bytes", async () => {
  const sources = await desktopCapturer.getSources({
    types: ["screen"],
    thumbnailSize: { width: 48, height: 27 },
  });
  if (!sources || !sources.length) return null;
  return Array.from(sources[0].thumbnail.toBitmap());
});

app.whenReady().then(() => {
  createOverlayWindow();
  tray = new Tray(getTrayIcon());
  tray.setToolTip("딥식이 (좌클릭: 숨기기/보이기 · 우클릭: 메뉴 · Ctrl+Shift+S: 화면 보기 · Ctrl+Shift+Space: 말하기)");
  tray.setContextMenu(buildTrayMenu());
  tray.on("click", () => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    if (mainWindow.isVisible()) mainWindow.hide();
    else mainWindow.show();
  });

  // Global hotkey Ctrl+Shift+S: ask 딥식이 to react to current screen
  try {
    globalShortcut.register("CommandOrControl+Shift+S", () => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send("overlay:trigger-screen-look");
      }
    });
  } catch (e) {
    console.warn("[overlay] globalShortcut failed:", e);
  }

  // Push-to-talk: press once, then speak; the mic sends what it hears when you pause.
  // (Electron global shortcuts only report key presses, not releases, so it is press-then-talk.)
  try {
    const ok = globalShortcut.register("CommandOrControl+Shift+Space", () => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send("overlay:push-to-talk");
      }
    });
    if (!ok) console.warn("[overlay] Ctrl+Shift+Space is taken by another app");
  } catch (e) {
    console.warn("[overlay] push-to-talk shortcut failed:", e);
  }

  try {
    globalShortcut.register("CommandOrControl+Shift+A", () => openAgentWindow());
  } catch (e) {
    console.warn("[overlay] agent shortcut failed:", e);
  }

  // Right Ctrl push-to-talk: hold to talk (release sends), or tap and talk (a pause sends).
  startPttHook();
});

let pttHook = null;
function startPttHook() {
  if (process.platform !== "win32") return;
  const { spawn } = require("child_process");
  try {
    pttHook = spawn("powershell.exe", [
      "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
      "-File", path.join(__dirname, "ptt_hook.ps1"),
    ], { windowsHide: true });
  } catch (e) {
    console.warn("[overlay] Right Ctrl push-to-talk unavailable:", e);
    return;
  }
  let buf = "";
  pttHook.stdout.on("data", (chunk) => {
    buf += chunk.toString();
    let i;
    while ((i = buf.indexOf("\n")) >= 0) {
      const ev = buf.slice(0, i).trim();
      buf = buf.slice(i + 1);
      if (!mainWindow || mainWindow.isDestroyed()) continue;
      if (ev === "down") mainWindow.webContents.send("overlay:push-to-talk", { hold: true });
      else if (ev === "up") mainWindow.webContents.send("overlay:push-to-talk-release");
    }
  });
  pttHook.on("exit", () => { pttHook = null; });
}

app.on("will-quit", () => {
  try { globalShortcut.unregisterAll(); } catch (_) {}
  try { if (pttHook) pttHook.kill(); } catch (_) {}
});

app.on("window-all-closed", () => {
  app.quit();
});
