/**
 * Deepsiki True VTuber Live2D Animator & Emotion Engine
 *
 * Driven through the author's real physics inputs (from 大肥鱼.vtube.json):
 *   - Head rotation : AngleX, AngleY, AngleZ [-30..30]
 *   - Body movement : PositionX, PositionY, PositionZ [-30..30] + LeanInput [-30..15]
 *   - Cheek puff    : CheeckPuff [0..1]
 *   - Mouth / Jaw   : ParamMouthOpenY, JawOpen, ParamMouthForm, MouthSmile_L/R, Mouthpucker, ParamA/O
 *   - Hooked into `beforeModelUpdate` so Cubism 5 physics.evaluate() naturally swings
 *     her hair, ribbons, maid outfit, and whale tail in response to EVERY movement!
 */
(function () {
  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  function damp(cur, target, speed, dtSec) {
    const factor = 1 - Math.exp(-speed * dtSec);
    return cur + (target - cur) * factor;
  }

  // ---------------------------------------------------------------------------
  // 1. Cubism 5 Multi-Texture Clipping Fix (49 masks -> 3 textures)
  // ---------------------------------------------------------------------------
  function setMaskLayout(context, bufferIndex, channelNo, index, count) {
    let cols = 1;
    let rows = 1;
    if (count <= 1) {
      cols = 1; rows = 1;
    } else if (count === 2) {
      cols = 2; rows = 1;
    } else if (count <= 4) {
      cols = 2; rows = 2;
    } else {
      cols = 3; rows = 3;
    }
    context._bufferIndex = bufferIndex;
    context._layoutChannelNo = channelNo;
    context._layoutBounds.x = (index % cols) / cols;
    context._layoutBounds.y = Math.floor(index / cols) / rows;
    context._layoutBounds.width = 1 / cols;
    context._layoutBounds.height = 1 / rows;
  }

  function configureMultiTextureClipping(model) {
    const renderer = model && model.internalModel && model.internalModel.renderer;
    const cm = renderer && renderer._clippingManager;
    if (!cm || (cm._maskTexture && cm._maskTexture.textures)) return;

    const count =
      typeof cm.getClippingMaskCount === "function"
        ? cm.getClippingMaskCount()
        : (cm._clippingContextListForMask ? cm._clippingContextListForMask.length : 0);
    if (count <= 36) return;

    const texCount = Math.min(4, Math.ceil(count / 24));
    cm._renderTextureCount = texCount;
    cm.setupLayoutBounds = function (usingClipCount) {
      const contexts = this._clippingContextListForMask || [];
      if (usingClipCount === 0) {
        for (let i = 0; i < contexts.length; i++) setMaskLayout(contexts[i], 0, 0, 0, 1);
        return;
      }
      const total = contexts.length;
      const perTex = Math.ceil(total / texCount);
      const lessCount = perTex * texCount - total;
      let idx = 0;
      for (let b = 0; b < texCount; b++) {
        const countForTex = perTex - (b >= texCount - lessCount ? 1 : 0);
        const perCh = Math.floor(countForTex / 4);
        const rem = countForTex % 4;
        for (let ch = 0; ch < 4; ch++) {
          const countForCh = perCh + (ch < rem ? 1 : 0);
          for (let s = 0; s < countForCh; s++) {
            if (idx < total) setMaskLayout(contexts[idx++], b, ch, s, countForCh);
          }
        }
      }
    };
  }

  // ---------------------------------------------------------------------------
  // 2. 8 Rich Multi-Parameter Smooth-Lerp Emotions
  // ---------------------------------------------------------------------------
  const EMOTION_PROFILES = {
    neutral: {
      EyeSmile: 0.18,
      EyeOpenScale: 1.0,
      Squint: 0.0,
      BrowY: 0.06,
      BrowAngle: 0.0,
      BrowInnerUp: 0.0,
      MouthForm: 0.24,
      MouthSmile: 0.2,
      Mouthpucker: 0.0,
      CheeckPuff: 0.0,
      LeanInput: 0.0,
      HeadX: 0,
      HeadY: 0,
      HeadZ: 0,
      BodyX: 0,
      BodyY: 0,
      BodyZ: 0,
      key7: 0.0,  // blush
      key5: 0.0,  // >< eyes
      key4: 0.0,  // heart eyes
      key2: 0.0,  // tears
      key6: 0.0,  // smug/pout eyes
      key13: 0.0, // sweat
      Movement3: 0.0,
      energy: 1.0,
      breathSpeed: 1.0,
    },
    happy: {
      EyeSmile: 0.88,
      EyeOpenScale: 0.94,
      Squint: 0.28,
      BrowY: 0.42,
      BrowAngle: 0.16,
      BrowInnerUp: 0.0,
      MouthForm: 0.85,
      MouthSmile: 0.82,
      Mouthpucker: 0.0,
      CheeckPuff: 0.0,
      LeanInput: -8.0,
      HeadX: 0,
      HeadY: 6,
      HeadZ: 7,
      BodyX: 4,
      BodyY: 4,
      BodyZ: 5,
      key7: 0.42,
      key5: 0.0,
      key4: 0.0,
      key2: 0.0,
      key6: 0.0,
      key13: 0.0,
      Movement3: 0.0,
      energy: 1.55,
      breathSpeed: 1.25,
    },
    excited: {
      EyeSmile: 0.96,
      EyeOpenScale: 1.08,
      Squint: 0.2,
      BrowY: 0.65,
      BrowAngle: 0.22,
      BrowInnerUp: 0.0,
      MouthForm: 0.96,
      MouthSmile: 0.94,
      Mouthpucker: 0.0,
      CheeckPuff: 0.0,
      LeanInput: -18.0,
      HeadX: 0,
      HeadY: 9,
      HeadZ: -9,
      BodyX: 0,
      BodyY: 8,
      BodyZ: -6,
      key7: 0.72,
      key5: 0.0,
      key4: 0.88,
      key2: 0.0,
      key6: 0.0,
      key13: 0.0,
      Movement3: 0.0,
      energy: 2.0,
      breathSpeed: 1.45,
    },
    shy: {
      EyeSmile: 0.48,
      EyeOpenScale: 0.86,
      Squint: 0.22,
      BrowY: -0.1,
      BrowAngle: -0.25,
      BrowInnerUp: 0.45,
      MouthForm: 0.3,
      MouthSmile: 0.3,
      Mouthpucker: 0.16,
      CheeckPuff: 0.15,
      LeanInput: -5.0,
      HeadX: -14,
      HeadY: -10,
      HeadZ: 14,
      BodyX: -8,
      BodyY: -4,
      BodyZ: 8,
      key7: 0.96,
      key5: 0.0,
      key4: 0.0,
      key2: 0.0,
      key6: 0.0,
      key13: 0.28,
      Movement3: 0.0,
      energy: 1.15,
      breathSpeed: 1.18,
    },
    surprised: {
      EyeSmile: 0.0,
      EyeOpenScale: 1.32,
      Squint: 0.0,
      BrowY: 0.88,
      BrowAngle: 0.18,
      BrowInnerUp: 0.32,
      MouthForm: -0.1,
      MouthSmile: 0.0,
      Mouthpucker: 0.4,
      CheeckPuff: 0.0,
      LeanInput: 8.0,
      HeadX: 0,
      HeadY: 11,
      HeadZ: -6,
      BodyX: 0,
      BodyY: 10,
      BodyZ: -4,
      key7: 0.18,
      key5: 0.0,
      key4: 0.0,
      key2: 0.0,
      key6: 0.0,
      key13: 0.6,
      Movement3: 0.0,
      energy: 1.4,
      breathSpeed: 1.35,
    },
    sad: {
      EyeSmile: 0.0,
      EyeOpenScale: 0.78,
      Squint: 0.1,
      BrowY: -0.36,
      BrowAngle: -0.58,
      BrowInnerUp: 0.88,
      MouthForm: -0.55,
      MouthSmile: 0.0,
      Mouthpucker: 0.0,
      CheeckPuff: 0.0,
      LeanInput: 4.0,
      HeadX: -6,
      HeadY: -15,
      HeadZ: -9,
      BodyX: -5,
      BodyY: -8,
      BodyZ: -6,
      key7: 0.15,
      key5: 0.0,
      key4: 0.0,
      key2: 0.85,
      key6: 0.0,
      key13: 0.0,
      Movement3: 0.0,
      energy: 0.55,
      breathSpeed: 0.75,
    },
    pout: {
      EyeSmile: 0.0,
      EyeOpenScale: 0.84,
      Squint: 0.48,
      BrowY: -0.38,
      BrowAngle: 0.58,
      BrowInnerUp: 0.0,
      MouthForm: -0.6,
      MouthSmile: 0.0,
      Mouthpucker: 0.82,
      CheeckPuff: 0.88, // Cute puffy cheeks!
      LeanInput: 4.0,
      HeadX: -18,
      HeadY: -4,
      HeadZ: -11,
      BodyX: -10,
      BodyY: -2,
      BodyZ: -7,
      key7: 0.48,
      key5: 0.0,
      key4: 0.0,
      key2: 0.0,
      key6: 0.7,
      key13: 0.0,
      Movement3: 0.0,
      energy: 1.1,
      breathSpeed: 1.15,
    },
    curious: {
      EyeSmile: 0.25,
      EyeOpenScale: 1.12,
      Squint: 0.0,
      BrowY: 0.42,
      BrowAngle: 0.1,
      BrowInnerUp: 0.1,
      MouthForm: 0.2,
      MouthSmile: 0.22,
      Mouthpucker: 0.1,
      CheeckPuff: 0.0,
      LeanInput: -16.0,
      HeadX: 8,
      HeadY: 5,
      HeadZ: 18,
      BodyX: 6,
      BodyY: 4,
      BodyZ: 10,
      key7: 0.12,
      key5: 0.0,
      key4: 0.0,
      key2: 0.0,
      key6: 0.0,
      key13: 0.0,
      Movement3: 0.0,
      energy: 1.25,
      breathSpeed: 1.05,
    },
  };

  class DeepsikiAnimator {
    constructor(model) {
      this.model = model;
      this.internal = model.internalModel;
      this.core = this.internal && this.internal.coreModel;
      this.paramIndex = new Map();
      this._buildParamCache();

      this.emotion = "neutral";
      this.emotionDecayAt = 0;
      this.state = "idle"; // idle | listening | thinking | speaking
      this.mouthLevel = 0;
      this.mouthSmooth = 0;

      this.cur = Object.assign({}, EMOTION_PROFILES.neutral);

      // Mouse gaze
      this.mouseNormX = 0;
      this.mouseNormY = 0;
      this.lastMouseMoveAt = 0;

      // Autonomous VTuber idle posture & glance choreography
      this.idleGoalX = 0;
      this.idleGoalY = 0;
      this.idleGoalZ = 0;
      this.idleGoalBodyX = 0;
      this.idleGoalBodyZ = 0;
      this.idleGoalLean = 0;
      this.idleGoalEyeX = 0;
      this.idleGoalEyeY = 0;
      this.nextChoreoAt = performance.now() + 1400;

      // Smoothed pose state
      this.eyeX = 0;
      this.eyeY = 0;
      this.headX = 0;
      this.headY = 0;
      this.headZ = 0;
      this.bodyX = 0;
      this.bodyY = 0;
      this.bodyZ = 0;
      this.lean = 0;

      // Natural blinking
      this.blinkVal = 1.0;
      this.blinkPhase = "open";
      this.blinkTimer = 0;
      this.nextBlinkAt = performance.now() + 2200;
      this.doubleBlinkPending = false;

      // Gesture impulse state
      this.action = "none";
      this.actionStartAt = 0;
      this.actionDuration = 0;
      this.flashKey5Until = 0;
      this.pettedUntil = 0;

      this.t = 0;
      this.breathPhase = 0;
      this.swayPhase = 0;
      this.lastFrameAt = performance.now();

      this._hookBeforeModelUpdate();
    }

    _buildParamCache() {
      if (!this.core || typeof this.core.getParameterIndex !== "function") return;
      const ids = [
        // Primary VTuber physics inputs from 大肥鱼.vtube.json!
        "AngleX", "AngleY", "AngleZ",
        "PositionX", "PositionY", "PositionZ",
        "LeanInput", "ParamBreath",
        // Physics outputs (for fallback & live motion verification)
        "ParamAngleX", "ParamAngleY", "ParamAngleZ",
        "ParamBodyAngleX", "ParamBodyAngleY", "ParamBodyAngleZ",
        // Eyes & Brows
        "EyeSmile", "ParamEyeLOpen", "ParamEyeROpen",
        "LEyeSquint", "REyeSquint", "ParamEyeBallX", "ParamEyeBallY",
        "ParamBrowLY", "ParamBrowRY", "ParamBrowLAngle", "ParamBrowRAngle", "BrowInnerUp",
        // Mouth & Cheeks
        "ParamMouthOpenY", "JawOpen", "ParamMouthForm",
        "MouthSmile_L", "MouthSmile_R", "Mouthpucker", "CheeckPuff",
        "ParamA", "ParamI", "ParamU", "ParamE", "ParamO",
        // Arms & Finger
        "LArm", "RArm", "Movement3",
        // Expressive Overlay Keys
        "key1", "key2", "key3", "key4", "key5", "key6", "key7", "key8", "key13",
      ];
      for (const id of ids) {
        try {
          const idx = this.core.getParameterIndex(id);
          if (idx >= 0) this.paramIndex.set(id, idx);
        } catch (_) {}
      }
    }

    _set(id, value) {
      if (!this.core) return;
      const idx = this.paramIndex.get(id);
      if (idx !== undefined) {
        this.core.setParameterValueByIndex(idx, value);
      }
    }

    setMouseScreenPos(clientX, clientY) {
      if (!this.model) return;
      const dx = (clientX - this.model.x) / Math.max(260, window.innerWidth * 0.34);
      const dy = (this.model.y - clientY) / Math.max(260, window.innerHeight * 0.34);
      this.mouseNormX = clamp(dx, -1, 1);
      this.mouseNormY = clamp(dy, -1, 1);
      this.lastMouseMoveAt = performance.now();
    }

    setState(nextState) {
      this.state = nextState || "idle";
    }

    setMouthLevel(level) {
      this.mouthLevel = clamp(level || 0, 0, 1);
    }

    setEmotion(emotion, action = "none", holdMs = 8500) {
      const normalized = EMOTION_PROFILES[emotion] ? emotion : "neutral";
      this.emotion = normalized;
      this.emotionDecayAt = normalized === "neutral" ? 0 : performance.now() + holdMs;

      if ((normalized === "happy" || normalized === "excited") && Math.random() < 0.45) {
        this.flashKey5Until = performance.now() + 1250;
      }

      if (action && action !== "none") {
        this.triggerAction(action);
      } else if (normalized === "happy") {
        this.triggerAction("nod");
      } else if (normalized === "curious") {
        this.triggerAction("tilt");
      } else if (normalized === "excited") {
        this.triggerAction("bounce");
      } else if (normalized === "surprised") {
        this.triggerAction("point");
      }
    }

    triggerAction(action) {
      this.action = action;
      this.actionStartAt = performance.now();
      this.actionDuration =
        action === "point" ? 2400 :
        action === "turnaway" ? 2600 :
        action === "bounce" ? 1200 :
        action === "nod" ? 1050 :
        1700;
    }

    triggerPet() {
      const now = performance.now();
      this.pettedUntil = now + 2400;
      this.setEmotion("happy", "nod", 4500);
      this.flashKey5Until = now + 1200;
    }

    _pickNextIdleBehavior(now) {
      // Natural VTuber idle choreography: look left, look right, cute head tilt, lean in, or relax front
      const r = Math.random();
      if (r < 0.24) {
        // Look gently to the left with curious head tilt
        this.idleGoalX = -15 - Math.random() * 8;
        this.idleGoalY = (Math.random() - 0.4) * 8;
        this.idleGoalZ = 8 + Math.random() * 8;
        this.idleGoalBodyX = -10;
        this.idleGoalBodyZ = 7;
        this.idleGoalLean = -4;
        this.idleGoalEyeX = -0.55;
        this.idleGoalEyeY = (Math.random() - 0.5) * 0.25;
      } else if (r < 0.48) {
        // Look gently to the right with opposite tilt
        this.idleGoalX = 15 + Math.random() * 8;
        this.idleGoalY = (Math.random() - 0.4) * 8;
        this.idleGoalZ = -8 - Math.random() * 8;
        this.idleGoalBodyX = 10;
        this.idleGoalBodyZ = -7;
        this.idleGoalLean = -4;
        this.idleGoalEyeX = 0.55;
        this.idleGoalEyeY = (Math.random() - 0.5) * 0.25;
      } else if (r < 0.68) {
        // Look straight at you & cute head tilt (classic VTuber pose!)
        const dir = Math.random() < 0.5 ? 1 : -1;
        this.idleGoalX = dir * 4;
        this.idleGoalY = 4;
        this.idleGoalZ = dir * (13 + Math.random() * 6);
        this.idleGoalBodyX = dir * 5;
        this.idleGoalBodyZ = dir * 9;
        this.idleGoalLean = -10;
        this.idleGoalEyeX = 0;
        this.idleGoalEyeY = 0.08;
      } else if (r < 0.84) {
        // Glance slightly upward as if daydreaming
        this.idleGoalX = (Math.random() - 0.5) * 14;
        this.idleGoalY = 10 + Math.random() * 5;
        this.idleGoalZ = (Math.random() - 0.5) * 14;
        this.idleGoalBodyX = (Math.random() - 0.5) * 8;
        this.idleGoalBodyZ = (Math.random() - 0.5) * 6;
        this.idleGoalLean = 2;
        this.idleGoalEyeX = (Math.random() - 0.5) * 0.5;
        this.idleGoalEyeY = 0.45;
      } else {
        // Relaxed center posture facing you
        this.idleGoalX = 0;
        this.idleGoalY = 1;
        this.idleGoalZ = (Math.random() - 0.5) * 6;
        this.idleGoalBodyX = 0;
        this.idleGoalBodyZ = 0;
        this.idleGoalLean = -3;
        this.idleGoalEyeX = 0;
        this.idleGoalEyeY = 0;
      }
      this.nextChoreoAt = now + 2600 + Math.random() * 2800;
    }

    _updateBlink(now, dt) {
      if (this.blinkPhase === "open") {
        this.blinkVal = 1.0;
        if (now >= this.nextBlinkAt) {
          this.blinkPhase = "closing";
          this.blinkTimer = 0;
        }
      } else if (this.blinkPhase === "closing") {
        this.blinkTimer += dt;
        const p = clamp(this.blinkTimer / 0.065, 0, 1);
        this.blinkVal = 1.0 - p;
        if (p >= 1) {
          this.blinkPhase = "opening";
          this.blinkTimer = 0;
        }
      } else {
        this.blinkTimer += dt;
        const p = clamp(this.blinkTimer / 0.11, 0, 1);
        this.blinkVal = p;
        if (p >= 1) {
          this.blinkPhase = "open";
          if (this.doubleBlinkPending) {
            this.doubleBlinkPending = false;
            this.nextBlinkAt = now + 165;
          } else {
            this.doubleBlinkPending = Math.random() < 0.2;
            this.nextBlinkAt = now + 2200 + Math.random() * 3200;
          }
        }
      }
    }

    _get(id) {
      if (!this.core) return 0;
      const idx = this.paramIndex.get(id);
      if (idx === undefined) return 0;
      return this.core.getParameterValueByIndex(idx);
    }

    _hookBeforeModelUpdate() {
      if (!this.internal) return;
      // CRITICAL: In pixi-live2d-display Cubism4InternalModel.update():
      //   updateFocus() -> updateNaturalMovements() -> physics.evaluate() -> pose -> beforeModelUpdate -> coreModel.update()
      // We MUST write AngleX/Y/Z & PositionX/Y/Z in updateNaturalMovements() BEFORE physics.evaluate()!
      this._frameCount = 0;
      this.internal.updateNaturalMovements = () => {
        this._applyFrame();
      };

      if (typeof this.internal.on === "function") {
        this.internal.on("beforeModelUpdate", () => {
          // Safety fallback if a model has no physics loaded
          if (!this.internal.physics && this._lastWritten) {
            this._set("ParamAngleX", this._lastWritten.ax);
            this._set("ParamAngleY", this._lastWritten.ay);
            this._set("ParamAngleZ", this._lastWritten.az);
            this._set("ParamBodyAngleX", this._lastWritten.bx * 0.35);
            this._set("ParamBodyAngleY", this._lastWritten.by * 0.35);
            this._set("ParamBodyAngleZ", this._lastWritten.bz * 0.35);
          }
          this._frameCount++;
          if (this._frameCount === 30 || this._frameCount === 120) {
            console.log(
              `[DeepsikiAnimator] frame=${this._frameCount} physics=${Boolean(this.internal.physics)} ` +
              `AngleX=${this._get("AngleX").toFixed(1)}->ParamAngleX=${this._get("ParamAngleX").toFixed(1)} ` +
              `AngleZ=${this._get("AngleZ").toFixed(1)}->ParamAngleZ=${this._get("ParamAngleZ").toFixed(1)} ` +
              `PosX=${this._get("PositionX").toFixed(1)}->BodyX=${this._get("ParamBodyAngleX").toFixed(1)}`
            );
          }
        });
      }
    }

    _applyFrame() {
      if (!this.core) return;
      const now = performance.now();
      const dt = clamp((now - this.lastFrameAt) / 1000, 0.001, 0.08);
      this.lastFrameAt = now;
      this.t += dt;

      if (this.emotion !== "neutral" && this.emotionDecayAt > 0 && now > this.emotionDecayAt && this.state === "idle") {
        this.emotion = "neutral";
        this.emotionDecayAt = 0;
      }

      const target = EMOTION_PROFILES[this.emotion] || EMOTION_PROFILES.neutral;
      for (const k of Object.keys(target)) {
        this.cur[k] = damp(this.cur[k], target[k], 4.5, dt);
      }

      // Autonomous VTuber idle choreography clock
      if (now >= this.nextChoreoAt) {
        this._pickNextIdleBehavior(now);
      }

      // Continuous organic rhythm waves (clearly visible lively VTuber sway!)
      this.breathPhase += dt * (1.75 * this.cur.breathSpeed);
      this.swayPhase += dt * (1.25 * this.cur.energy);
      const breath = 0.5 + 0.5 * Math.sin(this.breathPhase);

      const liveSwayHeadX = Math.sin(this.swayPhase * 0.65) * 6.5 * this.cur.energy;
      const liveSwayHeadY = Math.sin(this.swayPhase * 1.15 + 0.6) * 3.8 * this.cur.energy;
      const liveSwayHeadZ = Math.sin(this.swayPhase * 0.82 + 1.3) * 7.5 * this.cur.energy;
      const liveSwayBodyX = Math.sin(this.swayPhase * 0.65 - 0.35) * 8.0 * this.cur.energy;
      const liveSwayBodyY = Math.sin(this.breathPhase) * 4.5;
      const liveSwayBodyZ = Math.sin(this.swayPhase * 0.82 - 0.3) * 6.5 * this.cur.energy;

      // Mouse follow (active for 3.2s after mouse moves) vs Autonomous choreography
      const mouseActive = now - this.lastMouseMoveAt < 3200;

      let goalHeadX = mouseActive ? this.mouseNormX * 22 : this.idleGoalX;
      let goalHeadY = mouseActive ? this.mouseNormY * 16 : this.idleGoalY;
      let goalHeadZ = mouseActive ? -this.mouseNormX * 8 : this.idleGoalZ;
      let goalBodyX = mouseActive ? this.mouseNormX * 14 : this.idleGoalBodyX;
      let goalBodyY = mouseActive ? this.mouseNormY * 6 : 0;
      let goalBodyZ = mouseActive ? -this.mouseNormX * 6 : this.idleGoalBodyZ;
      let goalLean = mouseActive ? -6 : this.idleGoalLean;
      let goalEyeX = mouseActive ? this.mouseNormX * 0.85 : this.idleGoalEyeX;
      let goalEyeY = mouseActive ? this.mouseNormY * 0.7 : this.idleGoalEyeY;

      // Behavioral overrides
      let behBrowL = 0;
      if (this.state === "listening") {
        goalHeadX = this.mouseNormX * 8;
        goalHeadY = 4 + Math.sin(this.t * 2.4) * 5;
        goalHeadZ = 10;
        goalBodyX = 4;
        goalBodyZ = 6;
        goalLean = -18;
        goalEyeX = this.mouseNormX * 0.3;
        goalEyeY = 0.1;
      } else if (this.state === "thinking") {
        goalHeadX = 12 + Math.sin(this.t * 1.5) * 5;
        goalHeadY = 9;
        goalHeadZ = -14;
        goalBodyX = 6;
        goalBodyZ = -7;
        goalLean = -2;
        goalEyeX = 0.55;
        goalEyeY = 0.5;
        behBrowL = 0.28;
      } else if (this.state === "speaking") {
        this.mouthSmooth = damp(this.mouthSmooth, this.mouthLevel, 20, dt);
        // Lively VTuber talking cadence: head bobs, swings side-to-side, leans with emphasis!
        goalHeadX = Math.sin(this.t * 2.3) * (10 + this.mouthSmooth * 8);
        goalHeadY = Math.sin(this.t * 6.2) * (4 + this.mouthSmooth * 9);
        goalHeadZ = Math.sin(this.t * 2.9 + 0.7) * (8 + this.mouthSmooth * 8);
        goalBodyX = Math.sin(this.t * 1.9 - 0.4) * (9 + this.mouthSmooth * 6);
        goalBodyY = this.mouthSmooth * 7;
        goalBodyZ = Math.sin(this.t * 2.4) * 6;
        goalLean = -10 - this.mouthSmooth * 8;
        goalEyeX = Math.sin(this.t * 1.6) * 0.25;
        goalEyeY = 0.06;
      } else {
        this.mouthSmooth = damp(this.mouthSmooth, 0, 14, dt);
      }

      if (this.emotion === "shy") {
        goalEyeX = -0.6;
        goalEyeY = -0.25;
      }

      // Gesture impulse curves
      let actHeadX = 0, actHeadY = 0, actHeadZ = 0, actBodyY = 0, actLean = 0, actPoint = 0;
      if (this.action !== "none" && this.actionDuration > 0) {
        const elapsed = now - this.actionStartAt;
        if (elapsed >= this.actionDuration) {
          this.action = "none";
        } else {
          const u = elapsed / this.actionDuration;
          const env = Math.sin(Math.PI * u);
          if (this.action === "nod") {
            actHeadY = -18 * Math.sin(u * Math.PI * 2) * env;
            actBodyY = -6 * Math.sin(u * Math.PI * 2) * env;
          } else if (this.action === "tilt") {
            actHeadZ = 20 * env;
            actLean = -12 * env;
          } else if (this.action === "bounce") {
            actBodyY = 14 * Math.abs(Math.sin(u * Math.PI * 2)) * env;
            actHeadY = 10 * Math.sin(u * Math.PI * 2) * env;
            actHeadZ = 10 * Math.sin(u * Math.PI * 2) * env;
          } else if (this.action === "lean") {
            actLean = -24 * env;
          } else if (this.action === "turnaway") {
            actHeadX = -22 * env;
            actHeadZ = 10 * env;
          } else if (this.action === "point") {
            actPoint = env;
            actHeadY = 8 * env;
          }
        }
      }

      const isPetted = now < this.pettedUntil;
      if (isPetted) {
        goalHeadZ += 16 * Math.sin(this.t * 6.0);
        goalHeadX += 8 * Math.cos(this.t * 4.5);
        goalHeadY += 6;
        goalLean -= 10;
      }

      // Smooth human spring-damping (eyes fast -> head medium -> body slow for authentic inertia!)
      this.eyeX = damp(this.eyeX, goalEyeX, 13, dt);
      this.eyeY = damp(this.eyeY, goalEyeY, 13, dt);
      this.headX = damp(this.headX, goalHeadX + this.cur.HeadX, 4.2, dt);
      this.headY = damp(this.headY, goalHeadY + this.cur.HeadY, 4.8, dt);
      this.headZ = damp(this.headZ, goalHeadZ + this.cur.HeadZ, 4.2, dt);
      this.bodyX = damp(this.bodyX, goalBodyX + this.cur.BodyX, 2.6, dt);
      this.bodyY = damp(this.bodyY, goalBodyY + this.cur.BodyY, 3.2, dt);
      this.bodyZ = damp(this.bodyZ, goalBodyZ + this.cur.BodyZ, 2.6, dt);
      this.lean = damp(this.lean, goalLean + this.cur.LeanInput, 3.5, dt);

      // Write to REAL physics inputs (`AngleX/Y/Z` & `PositionX/Y/Z`) BEFORE physics.evaluate()!
      const outAX = clamp(this.headX + liveSwayHeadX + actHeadX, -30, 30);
      const outAY = clamp(this.headY + liveSwayHeadY + actHeadY, -30, 30);
      const outAZ = clamp(this.headZ + liveSwayHeadZ + actHeadZ, -30, 30);
      const outBX = clamp(this.bodyX + liveSwayBodyX, -30, 30);
      const outBY = clamp(this.bodyY + liveSwayBodyY + actBodyY, -30, 30);
      const outBZ = clamp(this.bodyZ + liveSwayBodyZ, -30, 30);
      this._lastWritten = { ax: outAX, ay: outAY, az: outAZ, bx: outBX, by: outBY, bz: outBZ };

      this._set("AngleX", outAX);
      this._set("AngleY", outAY);
      this._set("AngleZ", outAZ);

      this._set("PositionX", outBX);
      this._set("PositionY", outBY);
      this._set("PositionZ", outBZ);
      this._set("LeanInput", clamp(this.lean + actLean, -30, 15));
      this._set("ParamBreath", breath);

      // Eyes & Natural Blink (note: 大肥鱼 ParamEyeBallX is inverted [1..-1] per vtube.json!)
      this._updateBlink(now, dt);
      const eyeBlinkEffective = isPetted ? 0.06 : this.blinkVal;
      this._set("ParamEyeBallX", clamp(-this.eyeX, -1, 1));
      this._set("ParamEyeBallY", clamp(this.eyeY, -1, 1));
      this._set("ParamEyeLOpen", clamp(eyeBlinkEffective * this.cur.EyeOpenScale, 0, 1.45));
      this._set("ParamEyeROpen", clamp(eyeBlinkEffective * this.cur.EyeOpenScale, 0, 1.45));
      this._set("EyeSmile", clamp(isPetted ? 1.0 : this.cur.EyeSmile, 0, 1));
      this._set("LEyeSquint", clamp(this.cur.Squint, 0, 1));
      this._set("REyeSquint", clamp(this.cur.Squint, 0, 1));

      // Brows
      this._set("ParamBrowLY", clamp(this.cur.BrowY + behBrowL + (breath - 0.5) * 0.08, -1, 1));
      this._set("ParamBrowRY", clamp(this.cur.BrowY + (breath - 0.5) * 0.08, -1, 1));
      this._set("ParamBrowLAngle", clamp(this.cur.BrowAngle, -1, 1));
      this._set("ParamBrowRAngle", clamp(this.cur.BrowAngle, -1, 1));
      this._set("BrowInnerUp", clamp(this.cur.BrowInnerUp, 0, 1));

      // Mouth & Cheeks (Lip-Sync + Jaw + Vowel shaping + CheekPuff!)
      const mouthOpen = this.state === "speaking"
        ? clamp(this.mouthSmooth, 0, 1)
        : (this.emotion === "surprised" ? 0.38 : 0);
      this._set("ParamMouthOpenY", mouthOpen);
      this._set("JawOpen", mouthOpen * 0.85);
      this._set("ParamMouthForm", clamp(this.cur.MouthForm + (this.state === "speaking" ? Math.sin(this.t * 10) * 0.16 : 0), -1, 1));
      this._set("MouthSmile_L", clamp(this.cur.MouthSmile, 0, 1));
      this._set("MouthSmile_R", clamp(this.cur.MouthSmile, 0, 1));
      this._set("Mouthpucker", clamp(this.cur.Mouthpucker, 0, 1));
      this._set("CheeckPuff", clamp(this.cur.CheeckPuff, 0, 1));

      // Expressive overlay keys
      const key5Active = now < this.flashKey5Until ? 1.0 : this.cur.key5;
      this._set("key7", clamp(isPetted ? 0.95 : this.cur.key7, 0, 1));
      this._set("key5", clamp(key5Active, 0, 1));
      this._set("key4", clamp(this.cur.key4, 0, 1));
      this._set("key2", clamp(this.cur.key2, 0, 1));
      this._set("key6", clamp(this.cur.key6, 0, 1));
      this._set("key13", clamp(this.cur.key13, 0, 1));
      this._set("Movement3", clamp(Math.max(this.cur.Movement3, actPoint), 0, 1));
    }
  }

  window.configureMultiTextureClipping = configureMultiTextureClipping;
  window.DeepsikiAnimator = DeepsikiAnimator;
})();
