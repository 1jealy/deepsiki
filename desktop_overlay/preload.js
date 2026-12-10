const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("deepsikiOverlay", {
  setIgnoreMouse: (ignore) => ipcRenderer.send("overlay:set-ignore-mouse", Boolean(ignore)),
  captureScreen: () => ipcRenderer.invoke("overlay:capture-screen"),
  captureThumbBytes: () => ipcRenderer.invoke("overlay:capture-thumb-bytes"),
  onBubbleToggle: (cb) => ipcRenderer.on("overlay:set-bubble-visible", (_e, visible) => cb(Boolean(visible))),
  onScreenLookTrigger: (cb) => ipcRenderer.on("overlay:trigger-screen-look", () => cb()),
  onPushToTalk: (cb) => ipcRenderer.on("overlay:push-to-talk", (_e, opts) => cb(opts)),
  onPushToTalkRelease: (cb) => ipcRenderer.on("overlay:push-to-talk-release", () => cb()),
});

window.addEventListener("DOMContentLoaded", () => {
  const script = document.createElement("script");
  script.id = "deepsiki-hittest";
  script.textContent = `(function () {
    if (window.__DEEPSIKI_HITTEST__) return;
    window.__DEEPSIKI_HITTEST__ = true;

    let isPointerDown = false;
    let lastIgnore = null;
    let scheduled = false;
    let lastX = -1;
    let lastY = -1;

    function isOverAvatar(x, y) {
      const m = window.deepsikiModel;
      if (!m || typeof m.getBounds !== "function") return false;
      const b = m.getBounds();
      if (!b || b.width < 10 || b.height < 10) return false;
      const padX = b.width * 0.14;
      const padTop = b.height * 0.04;
      return x >= b.x + padX && x <= b.x + b.width - padX && y >= b.y + padTop && y <= b.y + b.height;
    }

    function isInteractive(x, y) {
      if (isPointerDown) return true;
      const el = document.elementFromPoint(x, y);
      if (!el) return false;
      const tag = (el.tagName || "").toUpperCase();
      if (
        tag === "HTML" ||
        tag === "BODY" ||
        el.id === "live2d-canvas" ||
        el.id === "subtitle-box" ||
        el.id === "subtitle-text"
      ) {
        return isOverAvatar(x, y);
      }
      return true;
    }

    function setIgnore(val) {
      if (val !== lastIgnore && window.deepsikiOverlay) {
        lastIgnore = val;
        window.deepsikiOverlay.setIgnoreMouse(val);
      }
    }

    function check(x, y) {
      setIgnore(!isInteractive(x, y));
    }

    window.addEventListener("mousemove", (e) => {
      lastX = e.clientX;
      lastY = e.clientY;
      if (scheduled) return;
      scheduled = true;
      requestAnimationFrame(() => {
        scheduled = false;
        check(lastX, lastY);
      });
    }, { passive: true });

    window.addEventListener("pointerdown", () => {
      isPointerDown = true;
      setIgnore(false);
    }, true);

    window.addEventListener("pointerup", (e) => {
      isPointerDown = false;
      check(e.clientX, e.clientY);
    }, true);

    window.addEventListener("blur", () => {
      isPointerDown = false;
    });
  })();`;
  document.head.appendChild(script);
});
