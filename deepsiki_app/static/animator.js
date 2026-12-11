/**
 * Deepsiki True VTuber Live2D Animator & Emotion Engine
 *
 * Driven through the author's real physics inputs (from 大肥鱼.vtube.json):
 *   - Head rotation : AngleX, AngleY, AngleZ [-30..30]
 *   - Body movement : PositionX, PositionY, PositionZ [-30..30] + LeanInput [-30..15]
 *   - Props/poses   : Movement1 (foxtail play), Movement2 (hand on chest), Movement3 (index finger)
 *   - Mouth shape   : MouthX (physics input) + direct MouthFunnel / MouthPuckerWiden / ParamA..O
 *   - All physics INPUTS are written inside internal.updateNaturalMovements(), i.e. BEFORE
 *     Cubism 5 physics.evaluate(), so hair, ribbons, maid outfit, ears and tail react naturally.
 *   - Physics OUTPUTS (LArm/RArm/LForearm/RForearm, LEar1/REar1, Param_Angle_Rotation84..89 tail)
 *     are never overwritten: `beforeModelUpdate` only adds small additive offsets on top of the
 *     freshly simulated value (coreModel.loadParameters() restores them every frame, so no drift).
 */
(function () {
  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  function damp(cur, target, speed, dtSec) {
    const factor = 1 - Math.exp(-speed * dtSec);
    return cur + (target - cur) * factor;
  }

  function smooth01(x) {
    const u = clamp(x, 0, 1);
    return u * u * (3 - 2 * u);
  }

  // Attack / hold / release envelope over u in [0,1] (smoothstep edges).
  function envHold(u, attack, release) {
    if (u <= 0 || u >= 1) return 0;
    const a = attack > 0 ? smooth01(u / attack) : 1;
    const r = release > 0 ? smooth01((1 - u) / release) : 1;
    return Math.min(a, r);
  }

  function rand(lo, hi) {
    return lo + Math.random() * (hi - lo);
  }

  // Sign that maps "raise / lift" for each arm physics output. Arms are pendulum outputs, so we
  // only ever nudge them additively; flip a sign here if a gesture looks mirrored on the model.
  const ARM_LIFT_SIGN = { LArm: 1, RArm: -1, LForearm: 1, RForearm: -1 };

  const TAIL_IDS = [
    "Param_Angle_Rotation84", "Param_Angle_Rotation85", "Param_Angle_Rotation86",
    "Param_Angle_Rotation87", "Param_Angle_Rotation88", "Param_Angle_Rotation89",
  ];

  // Emotion -> [tail sway amplitude (fraction of half range), frequency Hz, ear bias L, ear bias R]
  const APPENDAGE_PROFILES = {
    neutral:   [0.10, 0.55, 0.0, 0.0],
    happy:     [0.20, 1.15, 0.12, 0.12],
    excited:   [0.28, 1.70, 0.20, 0.20],
    shy:       [0.07, 0.80, -0.16, -0.16],
    surprised: [0.22, 1.50, 0.28, 0.28],
    sad:       [0.04, 0.30, -0.30, -0.30],
    pout:      [0.16, 1.90, -0.10, -0.04],
    curious:   [0.13, 0.75, 0.16, -0.04],
  };

  const VOWELS = ["A", "I", "U", "E", "O"];
  const VOWEL_WEIGHTS = { A: 0.3, I: 0.17, U: 0.14, E: 0.18, O: 0.21 };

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

    // Sharper clipping masks (eyes/hair/mouth edges): 256 -> 1024.
    // 1024 stays well under any WebGL MAX_TEXTURE_SIZE (spec minimum 4096 on real GPUs).
    // Set directly (not via renderer.setClippingMaskBufferSize, which would recreate the manager).
    cm._clippingMaskBufferSize = 1024;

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
      EyeSmile: 0.18, EyeOpenScale: 1.0, Squint: 0.0,
      BrowY: 0.06, BrowAngle: 0.0, BrowInnerUp: 0.0,
      MouthForm: 0.24, MouthSmile: 0.2, Mouthpucker: 0.0, CheeckPuff: 0.0,
      LeanInput: 0.0, HeadX: 0, HeadY: 0, HeadZ: 0, BodyX: 0, BodyY: 0, BodyZ: 0,
      key7: 0.0,  // blush
      key5: 0.0,  // >< eyes
      key4: 0.0,  // heart eyes
      key2: 0.0,  // tears
      key6: 0.0,  // smug/pout eyes
      key13: 0.0, // sweat
      Movement2: 0.0, // hand on chest
      Movement3: 0.0,
      energy: 1.0, breathSpeed: 1.0,
    },
    happy: {
      EyeSmile: 0.88, EyeOpenScale: 0.94, Squint: 0.28,
      BrowY: 0.42, BrowAngle: 0.16, BrowInnerUp: 0.0,
      MouthForm: 0.85, MouthSmile: 0.82, Mouthpucker: 0.0, CheeckPuff: 0.0,
      LeanInput: -8.0, HeadX: 0, HeadY: 6, HeadZ: 7, BodyX: 4, BodyY: 4, BodyZ: 5,
      key7: 0.42, key5: 0.0, key4: 0.0, key2: 0.0, key6: 0.0, key13: 0.0,
      Movement2: 0.0, Movement3: 0.0,
      energy: 1.55, breathSpeed: 1.25,
    },
    excited: {
      EyeSmile: 0.96, EyeOpenScale: 1.08, Squint: 0.2,
      BrowY: 0.65, BrowAngle: 0.22, BrowInnerUp: 0.0,
      MouthForm: 0.96, MouthSmile: 0.94, Mouthpucker: 0.0, CheeckPuff: 0.0,
      LeanInput: -18.0, HeadX: 0, HeadY: 9, HeadZ: -9, BodyX: 0, BodyY: 8, BodyZ: -6,
      key7: 0.72, key5: 0.0, key4: 0.88, key2: 0.0, key6: 0.0, key13: 0.0,
      Movement2: 0.0, Movement3: 0.0,
      energy: 2.0, breathSpeed: 1.45,
    },
    shy: {
      EyeSmile: 0.48, EyeOpenScale: 0.86, Squint: 0.22,
      BrowY: -0.1, BrowAngle: -0.25, BrowInnerUp: 0.45,
      MouthForm: 0.3, MouthSmile: 0.3, Mouthpucker: 0.16, CheeckPuff: 0.15,
      LeanInput: -5.0, HeadX: -14, HeadY: -10, HeadZ: 14, BodyX: -8, BodyY: -4, BodyZ: 8,
      key7: 0.96, key5: 0.0, key4: 0.0, key2: 0.0, key6: 0.0, key13: 0.28,
      Movement2: 0.72, Movement3: 0.0,
      energy: 1.15, breathSpeed: 1.18,
    },
    surprised: {
      EyeSmile: 0.0, EyeOpenScale: 1.32, Squint: 0.0,
      BrowY: 0.88, BrowAngle: 0.18, BrowInnerUp: 0.32,
      MouthForm: -0.1, MouthSmile: 0.0, Mouthpucker: 0.4, CheeckPuff: 0.0,
      LeanInput: 8.0, HeadX: 0, HeadY: 11, HeadZ: -6, BodyX: 0, BodyY: 10, BodyZ: -4,
      key7: 0.18, key5: 0.0, key4: 0.0, key2: 0.0, key6: 0.0, key13: 0.6,
      Movement2: 0.8, Movement3: 0.0,
      energy: 1.4, breathSpeed: 1.35,
    },
    sad: {
      EyeSmile: 0.0, EyeOpenScale: 0.78, Squint: 0.1,
      BrowY: -0.36, BrowAngle: -0.58, BrowInnerUp: 0.88,
      MouthForm: -0.55, MouthSmile: 0.0, Mouthpucker: 0.0, CheeckPuff: 0.0,
      LeanInput: 4.0, HeadX: -6, HeadY: -15, HeadZ: -9, BodyX: -5, BodyY: -8, BodyZ: -6,
      key7: 0.15, key5: 0.0, key4: 0.0, key2: 0.85, key6: 0.0, key13: 0.0,
      Movement2: 0.6, Movement3: 0.0,
      energy: 0.55, breathSpeed: 0.75,
    },
    pout: {
      EyeSmile: 0.0, EyeOpenScale: 0.84, Squint: 0.48,
      BrowY: -0.38, BrowAngle: 0.58, BrowInnerUp: 0.0,
      MouthForm: -0.6, MouthSmile: 0.0, Mouthpucker: 0.82,
      CheeckPuff: 0.88, // Cute puffy cheeks!
      LeanInput: 4.0, HeadX: -18, HeadY: -4, HeadZ: -11, BodyX: -10, BodyY: -2, BodyZ: -7,
      key7: 0.48, key5: 0.0, key4: 0.0, key2: 0.0, key6: 0.7, key13: 0.0,
      Movement2: 0.0, Movement3: 0.0,
      energy: 1.1, breathSpeed: 1.15,
    },
    curious: {
      EyeSmile: 0.25, EyeOpenScale: 1.12, Squint: 0.0,
      BrowY: 0.42, BrowAngle: 0.1, BrowInnerUp: 0.1,
      MouthForm: 0.2, MouthSmile: 0.22, Mouthpucker: 0.1, CheeckPuff: 0.0,
      LeanInput: -16.0, HeadX: 8, HeadY: 5, HeadZ: 18, BodyX: 6, BodyY: 4, BodyZ: 10,
      key7: 0.12, key5: 0.0, key4: 0.0, key2: 0.0, key6: 0.0, key13: 0.0,
      Movement2: 0.0, Movement3: 0.0,
      energy: 1.25, breathSpeed: 1.05,
    },
  };

  // ---------------------------------------------------------------------------
  // 3. Autonomous idle choreographies. Each returns a pose for u in [0,1].
  //    The pose is sampled 3 times per frame with different time offsets so that
  //    the EYES lead, the HEAD follows, and the BODY trails behind.
  // ---------------------------------------------------------------------------
  const IDLE_CHOREOS = {
    lookAround: {
      weight: 1.2, dur: [5200, 6800],
      pose(u, c, P) {
        const g = -Math.sin(2 * Math.PI * u) * c.dir * envHold(u, 0.08, 0.08);
        P.hx = g * 20; P.hz = -g * 5; P.hy = 2 + Math.sin(4 * Math.PI * u) * 2;
        P.bx = g * 9; P.bz = -g * 4; P.lean = -3;
        P.ex = g * 0.75; P.ey = 0.05;
      },
    },
    tiltLean: {
      weight: 1.2, dur: [3800, 5200],
      pose(u, c, P) {
        const e = envHold(u, 0.25, 0.3);
        const wobble = Math.sin(u * Math.PI * 3) * 2.5 * e;
        P.hz = c.dir * (19 * e + wobble); P.hx = c.dir * 7 * e; P.hy = 3 * e;
        P.bz = c.dir * 9 * e; P.bx = c.dir * 4 * e; P.lean = -13 * e;
        P.ex = -c.dir * 0.12 * e; P.ey = 0.1 * e;
      },
    },
    stretch: {
      weight: 0.6, dur: [5200, 6200],
      pose(u, c, P) {
        const e = envHold(u, 0.35, 0.35);
        P.hy = 13 * e; P.by = 12 * e; P.lean = 12 * e;
        P.hz = c.dir * 6 * Math.sin(Math.PI * u);
        P.arms = e; P.eyeClose = 0.75 * e; P.breath = e;
        P.yawn = 0.35 * envHold(u, 0.4, 0.4);
        P.ey = 0.35 * e;
      },
    },
    chest: {
      weight: 0.8, dur: [4200, 5600],
      pose(u, c, P) {
        const e = envHold(u, 0.25, 0.3);
        P.m2 = e; P.hy = -5 * e; P.hz = c.dir * 7 * e; P.lean = -4 * e;
        P.ex = c.dir * 0.2 * e; P.ey = -0.3 * e; P.eyeClose = 0.25 * e; P.breath = 0.5 * e;
      },
    },
    daydream: {
      weight: 0.9, dur: [5000, 7000],
      pose(u, c, P) {
        const e = envHold(u, 0.3, 0.25);
        P.ex = c.dir * 0.45 * e + Math.sin(u * 9) * 0.05 * e; P.ey = 0.5 * e;
        P.hy = 9 * e; P.hx = c.dir * 7 * e; P.hz = -c.dir * 6 * e; P.lean = 3 * e;
        P.swayMul = 1 - 0.55 * e; P.blinkSlow = e; P.eyeClose = 0.12 * e;
      },
    },
    rhythm: {
      weight: 1.0, dur: [4800, 6400],
      pose(u, c, P) {
        const e = envHold(u, 0.18, 0.2);
        const ph = u * (c.dur / 1000) * 2 * Math.PI * c.bpmHz;
        P.hz = Math.sin(ph) * 13 * e; P.hx = Math.sin(ph * 0.5) * 6 * e;
        P.bx = Math.sin(ph - 0.4) * 10 * e; P.by = Math.abs(Math.sin(ph)) * 5 * e;
        P.bz = Math.sin(ph - 0.2) * 5 * e;
        P.ex = Math.sin(ph + 0.3) * 0.15 * e;
        P.m1 = c.playful ? e : 0; P.beat = e * Math.abs(Math.sin(ph)); P.tailBoost = e;
      },
    },
    glance: {
      weight: 1.0, dur: [2400, 3200],
      pose(u, c, P) {
        const e = envHold(u, 0.12, 0.3);
        P.ex = c.screenDir * 0.85 * e; P.ey = -0.05 * e;
        P.hx = c.screenDir * 11 * e; P.hz = -c.screenDir * 4 * e; P.bx = c.screenDir * 3 * e;
      },
    },
    faceFront: {
      weight: 1.1, dur: [3200, 4800],
      pose(u, c, P) {
        const e = envHold(u, 0.2, 0.2);
        P.hy = 2 * e; P.ey = 0.04 * e; P.lean = -6 * e; P.smile = 0.15 * e;
      },
    },
  };

  const ACTION_DURATIONS = {
    nod: 1050, tilt: 1700, bounce: 1200, lean: 1700, turnaway: 2600, point: 2400,
    wave: 2400, shake: 1300, chest: 2800, stretch: 3400, giggle: 1900,
  };

  function emptyPose() {
    return {
      hx: 0, hy: 0, hz: 0, bx: 0, by: 0, bz: 0, lean: 0, ex: 0, ey: 0,
      m1: 0, m2: 0, arms: 0, eyeClose: 0, breath: 0, yawn: 0, swayMul: 1,
      blinkSlow: 0, beat: 0, tailBoost: 0, smile: 0,
    };
  }

  class DeepsikiAnimator {
    constructor(model) {
      this.model = model;
      this.internal = model.internalModel;
      this.core = this.internal && this.internal.coreModel;
      this.paramIndex = new Map();
      this.paramRange = new Map();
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

      // Autonomous idle choreography
      this.choreo = null;
      this.lastChoreoType = "";
      this.nextChoreoAt = performance.now() + 1400;
      this.idleW = 1;

      // Eye micro-saccades
      this.sacX = 0;
      this.sacY = 0;
      this.nextSaccadeAt = performance.now() + 600;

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
      this.actionDir = 1;
      this.flashKey5Until = 0;
      this.pettedUntil = 0;

      // Poke reaction
      this.pokeStartAt = 0;
      this.pokeDuration = 0;
      this.pokeSide = 1;

      // Hidden-parameter smoothing
      this.key8Val = 0;
      this.key9Val = 0;
      this.shockVal = 0;
      this.shockUntil = 0;
      this.m1Val = 0;
      this.m2Val = 0;
      this.eyeCloseVal = 0;

      // Speech mouth shaping
      this.vowelW = { A: 0, I: 0, U: 0, E: 0, O: 0 };
      this.vowelTarget = null;
      this.nextVowelAt = 0;
      this.mouthXVal = 0;
      this.funnelVal = 0;
      this.widenVal = 0;

      // Appendages (additive on physics outputs)
      this.tailAmp = APPENDAGE_PROFILES.neutral[0];
      this.tailFreq = APPENDAGE_PROFILES.neutral[1];
      this.tailPhase = 0;
      this.earBiasL = 0;
      this.earBiasR = 0;
      this.earTwitch = null;
      this.nextEarTwitchAt = performance.now() + 2500;
      this.armOff = { LArm: 0, RArm: 0, LForearm: 0, RForearm: 0 };
      this._fx = null;

      this.t = 0;
      this.breathPhase = 0;
      this.swayPhase = 0;
      this.lastFrameAt = performance.now();

      this._hookBeforeModelUpdate();
    }

    _buildParamCache() {
      if (!this.core || typeof this.core.getParameterIndex !== "function") return;
      const ids = [
        // Physics INPUTS (written in updateNaturalMovements, before physics.evaluate)
        "AngleX", "AngleY", "AngleZ",
        "PositionX", "PositionY", "PositionZ",
        "LeanInput", "ParamBreath", "MouthX",
        "Movement1", "Movement2", "Movement3",
        // Physics outputs (fallback & live verification)
        "ParamAngleX", "ParamAngleY", "ParamAngleZ",
        "ParamBodyAngleX", "ParamBodyAngleY", "ParamBodyAngleZ",
        // Physics OUTPUTS that only get additive offsets in beforeModelUpdate
        "LArm", "RArm", "LForearm", "RForearm", "LEar1", "REar1",
        ...TAIL_IDS,
        // Eyes & Brows
        "EyeSmile", "ParamEyeLOpen", "ParamEyeROpen", "SHOCKEYE",
        "LEyeSquint", "REyeSquint", "ParamEyeBallX", "ParamEyeBallY",
        "ParamBrowLY", "ParamBrowRY", "ParamBrowLAngle", "ParamBrowRAngle", "BrowInnerUp",
        // Mouth & Cheeks
        "ParamMouthOpenY", "JawOpen", "ParamMouthForm",
        "MouthSmile_L", "MouthSmile_R", "Mouthpucker", "CheeckPuff",
        "MouthFunnel", "MouthPuckerWiden",
        "ParamA", "ParamI", "ParamU", "ParamE", "ParamO",
        // Expressive Overlay Keys
        "key1", "key2", "key3", "key4", "key5", "key6", "key7", "key8", "key9", "key13",
      ];
      const c = this.core;
      for (const id of ids) {
        try {
          const idx = c.getParameterIndex(id);
          if (idx < 0) continue;
          this.paramIndex.set(id, idx);
          let min = 0, max = 1, def = 0;
          try {
            if (typeof c.getParameterMinimumValue === "function") min = c.getParameterMinimumValue(idx);
            if (typeof c.getParameterMaximumValue === "function") max = c.getParameterMaximumValue(idx);
            if (typeof c.getParameterDefaultValue === "function") def = c.getParameterDefaultValue(idx);
          } catch (_) {}
          if (!(max > min)) { min = 0; max = 1; }
          this.paramRange.set(id, { min, max, def: clamp(def, min, max) });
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

    _get(id) {
      if (!this.core) return 0;
      const idx = this.paramIndex.get(id);
      if (idx === undefined) return 0;
      return this.core.getParameterValueByIndex(idx);
    }

    // 0..1 -> default..max (works whatever the param's real range is)
    _setFrac(id, f) {
      const r = this.paramRange.get(id);
      if (!r) return;
      this._set(id, r.def + clamp(f, 0, 1) * (r.max - r.def));
    }

    // -1..1 -> min..default..max
    _setSigned(id, s) {
      const r = this.paramRange.get(id);
      if (!r) return;
      const v = clamp(s, -1, 1);
      this._set(id, v >= 0 ? r.def + v * (r.max - r.def) : r.def + v * (r.def - r.min));
    }

    // Additive nudge on top of the current (physics-simulated) value, as a fraction of half range.
    _addFrac(id, f) {
      const r = this.paramRange.get(id);
      if (!r || !f) return;
      const half = (r.max - r.min) / 2;
      this._set(id, clamp(this._get(id) + f * half, r.min, r.max));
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
      const now = performance.now();
      this.emotion = normalized;
      this.emotionDecayAt = normalized === "neutral" ? 0 : now + holdMs;

      if ((normalized === "happy" || normalized === "excited") && Math.random() < 0.45) {
        this.flashKey5Until = now + 1250;
      }
      if (normalized === "surprised") {
        this.shockUntil = now + 1600;
        // Ears perk up instantly on a startle
        this.earTwitch = { side: "B", start: now, dur: 420, amp: 0.4 };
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
      this.actionDuration = ACTION_DURATIONS[action] || 1700;
      this.actionDir = Math.random() < 0.5 ? -1 : 1;
      if (action === "giggle") this.flashKey5Until = this.actionStartAt + this.actionDuration * 0.8;
    }

    triggerPet() {
      const now = performance.now();
      this.pettedUntil = now + 2400;
      this.setEmotion("happy", "nod", 4500);
      this.flashKey5Until = now + 1200;
      this.earTwitch = { side: "B", start: now, dur: 380, amp: -0.35 };
    }

    // Cheek poke: puffs cheeks, flinches, turns away from the poked side. Returns "shy" | "pout".
    triggerPoke(side = 0) {
      const now = performance.now();
      const mood = Math.random() < 0.45 ? "pout" : "shy";
      this.pokeSide = side > 0 ? 1 : side < 0 ? -1 : (Math.random() < 0.5 ? -1 : 1);
      this.pokeStartAt = now;
      this.pokeDuration = 2300;
      this.setEmotion(mood, "none", 4200);
      this.earTwitch = { side: this.pokeSide > 0 ? "R" : "L", start: now, dur: 300, amp: 0.45 };
      return mood;
    }

    // -----------------------------------------------------------------------
    // Idle choreography
    // -----------------------------------------------------------------------
    _startChoreo(now) {
      const entries = Object.entries(IDLE_CHOREOS).filter(([k]) => k !== this.lastChoreoType);
      let total = 0;
      for (const [, v] of entries) total += v.weight;
      let r = Math.random() * total;
      let type = entries[0][0];
      for (const [k, v] of entries) {
        r -= v.weight;
        if (r <= 0) { type = k; break; }
      }
      const def = IDLE_CHOREOS[type];
      // Screen centre relative to her: glance toward where the user's content is.
      const sx = this.model ? (window.innerWidth / 2 - this.model.x) : -1;
      this.choreo = {
        type,
        start: now,
        dur: rand(def.dur[0], def.dur[1]),
        dir: Math.random() < 0.5 ? -1 : 1,
        screenDir: sx >= 0 ? 1 : -1,
        playful: Math.random() < 0.45,
        bpmHz: rand(0.85, 1.15),
      };
      this.lastChoreoType = type;
    }

    _sampleChoreo(now, offsetMs) {
      const P = emptyPose();
      const c = this.choreo;
      if (!c) return P;
      const u = (now - c.start + offsetMs) / c.dur;
      if (u <= 0 || u >= 1) return P;
      IDLE_CHOREOS[c.type].pose(u, c, P);
      return P;
    }

    _updateBlink(now, dt, slow) {
      if (this.blinkPhase === "open") {
        this.blinkVal = 1.0;
        if (now >= this.nextBlinkAt) {
          this.blinkPhase = "closing";
          this.blinkTimer = 0;
        }
      } else if (this.blinkPhase === "closing") {
        this.blinkTimer += dt;
        const p = clamp(this.blinkTimer / (0.065 + slow * 0.07), 0, 1);
        this.blinkVal = 1.0 - p;
        if (p >= 1) {
          this.blinkPhase = "opening";
          this.blinkTimer = 0;
        }
      } else {
        this.blinkTimer += dt;
        const p = clamp(this.blinkTimer / (0.11 + slow * 0.12), 0, 1);
        this.blinkVal = p;
        if (p >= 1) {
          this.blinkPhase = "open";
          if (this.doubleBlinkPending) {
            this.doubleBlinkPending = false;
            this.nextBlinkAt = now + 165;
          } else {
            this.doubleBlinkPending = Math.random() < 0.2;
            this.nextBlinkAt = now + (2200 + Math.random() * 3200) * (1 + slow * 0.8);
          }
        }
      }
    }

    _updateSaccade(now) {
      if (now < this.nextSaccadeAt) return;
      const amp = this.state === "speaking" ? 0.05 : this.state === "listening" ? 0.04 : 0.09;
      this.sacX = (Math.random() * 2 - 1) * amp;
      this.sacY = (Math.random() * 2 - 1) * amp * 0.6;
      this.nextSaccadeAt = now + rand(350, 1400);
    }

    _updateVowels(now, dt, speaking) {
      if (speaking && this.mouthSmooth > 0.06) {
        if (now >= this.nextVowelAt || !this.vowelTarget) {
          const loud = this.mouthSmooth;
          let total = 0;
          const w = {};
          for (const v of VOWELS) {
            let x = VOWEL_WEIGHTS[v];
            if (v === "A" || v === "O") x *= 0.7 + loud;      // louder -> more open vowels
            if (v === this.vowelTarget) x *= 0.35;             // rarely repeat the same shape
            w[v] = x; total += x;
          }
          let r = Math.random() * total;
          for (const v of VOWELS) {
            r -= w[v];
            if (r <= 0) { this.vowelTarget = v; break; }
          }
          this.nextVowelAt = now + rand(85, 195);
        }
      } else {
        this.vowelTarget = null;
      }
      for (const v of VOWELS) {
        this.vowelW[v] = damp(this.vowelW[v], v === this.vowelTarget ? 1 : 0, 16, dt);
      }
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
          this._applyAppendageOffsets();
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

    // Physics OUTPUTS: additive offsets only (ears twitch, tail wag, arm gestures).
    _applyAppendageOffsets() {
      const fx = this._fx;
      if (!fx) return;
      this._addFrac("LEar1", fx.earL);
      this._addFrac("REar1", fx.earR);
      for (let i = 0; i < TAIL_IDS.length; i++) this._addFrac(TAIL_IDS[i], fx.tail[i]);
      this._addFrac("LArm", this.armOff.LArm);
      this._addFrac("RArm", this.armOff.RArm);
      this._addFrac("LForearm", this.armOff.LForearm);
      this._addFrac("RForearm", this.armOff.RForearm);
    }

    _computeAppendages(now, dt, ctx) {
      const prof = APPENDAGE_PROFILES[this.emotion] || APPENDAGE_PROFILES.neutral;
      const speaking = this.state === "speaking";
      const listening = this.state === "listening";

      // Tail: emotion-driven sway, travelling wave from root (84) to tip (89)
      let ampTarget = prof[0] * (1 + ctx.tailBoost * 0.8) + (speaking ? 0.03 : 0);
      let freqTarget = prof[1] * (1 + ctx.tailBoost * 0.4);
      if (ctx.giggle > 0) { ampTarget += 0.1 * ctx.giggle; freqTarget += 1.0 * ctx.giggle; }
      this.tailAmp = damp(this.tailAmp, ampTarget, 2.2, dt);
      this.tailFreq = damp(this.tailFreq, freqTarget, 1.6, dt);
      this.tailPhase += dt * this.tailFreq * 2 * Math.PI;
      const tail = new Array(TAIL_IDS.length);
      for (let i = 0; i < TAIL_IDS.length; i++) {
        const segAmp = this.tailAmp * (0.55 + i * 0.12);
        tail[i] = segAmp * Math.sin(this.tailPhase - i * 0.55) + (this.emotion === "sad" ? -0.05 : 0);
      }

      // Ears: emotion bias + perk while listening + random twitches
      this.earBiasL = damp(this.earBiasL, prof[2] + (listening ? 0.15 : 0), 3, dt);
      this.earBiasR = damp(this.earBiasR, prof[3] + (listening ? 0.15 : 0), 3, dt);
      if (!this.earTwitch && now >= this.nextEarTwitchAt) {
        const r = Math.random();
        this.earTwitch = {
          side: r < 0.4 ? "L" : r < 0.8 ? "R" : "B",
          start: now, dur: rand(200, 320), amp: rand(0.25, 0.45) * (Math.random() < 0.8 ? 1 : -1),
        };
        this.nextEarTwitchAt = now + rand(2000, 6500) / (0.6 + this.cur.energy * 0.4);
      }
      let twL = 0, twR = 0;
      if (this.earTwitch) {
        const p = (now - this.earTwitch.start) / this.earTwitch.dur;
        if (p >= 1) {
          this.earTwitch = null;
        } else if (p > 0) {
          // quick flick with a small rebound
          const v = Math.sin(Math.PI * p) * (1 - 0.35 * p) * this.earTwitch.amp;
          if (this.earTwitch.side !== "R") twL = v;
          if (this.earTwitch.side !== "L") twR = v;
        }
      }
      const beat = ctx.beat * 0.12;
      const earL = this.earBiasL + twL + beat;
      const earR = this.earBiasR + twR + beat;

      // Arms: talking gestures, happy bounce, wave, stretch, giggle
      const A = { LArm: 0, RArm: 0, LForearm: 0, RForearm: 0 };
      const joy = this.emotion === "happy" ? 0.6 : this.emotion === "excited" ? 1 : 0;
      const breathArm = Math.sin(this.breathPhase) * 0.02;
      A.LArm += breathArm; A.RArm += breathArm;
      if (speaking) {
        const m = this.mouthSmooth;
        A.LArm += (Math.sin(this.t * 2.1) * 0.07 + Math.sin(this.t * 4.3) * 0.05 * m) * ARM_LIFT_SIGN.LArm;
        A.RArm += (Math.sin(this.t * 1.7 + 1.1) * 0.07 + Math.sin(this.t * 3.9 + 0.4) * 0.05 * m) * ARM_LIFT_SIGN.RArm;
        A.LForearm += Math.sin(this.t * 2.6 + 0.5) * 0.06 * (0.5 + m) * ARM_LIFT_SIGN.LForearm;
        A.RForearm += Math.sin(this.t * 2.3 + 1.7) * 0.06 * (0.5 + m) * ARM_LIFT_SIGN.RForearm;
      }
      if (joy > 0) {
        const b = Math.abs(Math.sin(this.t * 5.2)) * 0.06 * joy;
        A.LArm += b * ARM_LIFT_SIGN.LArm; A.RArm += b * ARM_LIFT_SIGN.RArm;
      }
      if (ctx.wave > 0) {
        A.RArm += 0.38 * ctx.wave * ARM_LIFT_SIGN.RArm;
        A.RForearm += (0.2 + Math.sin(this.t * 2 * Math.PI * 2.3) * 0.35) * ctx.wave * ARM_LIFT_SIGN.RForearm;
      }
      if (ctx.arms > 0) {
        A.LArm += 0.45 * ctx.arms * ARM_LIFT_SIGN.LArm;
        A.RArm += 0.45 * ctx.arms * ARM_LIFT_SIGN.RArm;
        A.LForearm += 0.3 * ctx.arms * ARM_LIFT_SIGN.LForearm;
        A.RForearm += 0.3 * ctx.arms * ARM_LIFT_SIGN.RForearm;
      }
      if (ctx.giggle > 0) {
        const j = Math.sin(this.t * 17) * 0.05 * ctx.giggle;
        A.LArm += j; A.RArm -= j;
      }
      for (const k of Object.keys(A)) {
        // wave forearm needs to stay snappy; the rest is softened
        const speed = k === "RForearm" && ctx.wave > 0 ? 18 : 7;
        this.armOff[k] = damp(this.armOff[k], clamp(A[k], -0.8, 0.8), speed, dt);
      }

      this._fx = { earL: clamp(earL, -0.7, 0.7), earR: clamp(earR, -0.7, 0.7), tail };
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

      // Mouse follow (active for 3.2s after mouse moves) vs Autonomous choreography
      const mouseActive = now - this.lastMouseMoveAt < 3200;
      const idleFree = this.state === "idle" && !mouseActive;
      this.idleW = damp(this.idleW, idleFree ? 1 : 0, 3, dt);

      // Autonomous idle choreography clock (8 behaviours, rest gap between them)
      if (this.choreo && now >= this.choreo.start + this.choreo.dur) {
        this.choreo = null;
        this.nextChoreoAt = now + rand(500, 1700);
      }
      if (!this.choreo && idleFree && now >= this.nextChoreoAt) this._startChoreo(now);
      if (this.choreo && !idleFree && this.idleW < 0.05) this.choreo = null;

      // Eyes lead (+220ms), head on time, body trails (-260ms)
      const pEye = this._sampleChoreo(now, 220);
      const pHead = this._sampleChoreo(now, 0);
      const pBody = this._sampleChoreo(now, -260);

      // Continuous organic rhythm waves (clearly visible lively VTuber sway!)
      const breathBoost = 1 + pHead.breath * 0.6 * this.idleW;
      this.breathPhase += dt * (1.75 * this.cur.breathSpeed) / breathBoost;
      const swayMul = 1 + (pHead.swayMul - 1) * this.idleW;
      this.swayPhase += dt * (1.25 * this.cur.energy) * swayMul;
      const breath = 0.5 + 0.5 * Math.sin(this.breathPhase);
      const en = this.cur.energy * swayMul;

      const liveSwayHeadX = Math.sin(this.swayPhase * 0.65) * 6.5 * en;
      const liveSwayHeadY = Math.sin(this.swayPhase * 1.15 + 0.6) * 3.8 * en;
      const liveSwayHeadZ = Math.sin(this.swayPhase * 0.82 + 1.3) * 7.5 * en;
      const liveSwayBodyX = Math.sin(this.swayPhase * 0.65 - 0.35) * 8.0 * en;
      const liveSwayBodyY = Math.sin(this.breathPhase) * 4.5 * breathBoost;
      const liveSwayBodyZ = Math.sin(this.swayPhase * 0.82 - 0.3) * 6.5 * en;

      let goalHeadX = mouseActive ? this.mouseNormX * 22 : pHead.hx;
      let goalHeadY = mouseActive ? this.mouseNormY * 16 : pHead.hy;
      let goalHeadZ = mouseActive ? -this.mouseNormX * 8 : pHead.hz;
      let goalBodyX = mouseActive ? this.mouseNormX * 14 : pBody.bx;
      let goalBodyY = mouseActive ? this.mouseNormY * 6 : pBody.by;
      let goalBodyZ = mouseActive ? -this.mouseNormX * 6 : pBody.bz;
      let goalLean = mouseActive ? -6 : pBody.lean;
      let goalEyeX = mouseActive ? this.mouseNormX * 0.85 : pEye.ex;
      let goalEyeY = mouseActive ? this.mouseNormY * 0.7 : pEye.ey;

      // Behavioral overrides
      let behBrowL = 0;
      if (this.state === "listening") {
        goalHeadX = this.mouseNormX * 8;
        goalHeadY = 4 + Math.sin(this.t * 2.4) * 5;
        goalHeadZ = 10;
        goalBodyX = 4;
        goalBodyY = 0;
        goalBodyZ = 6;
        goalLean = -18;
        goalEyeX = this.mouseNormX * 0.3;
        goalEyeY = 0.1;
      } else if (this.state === "thinking") {
        goalHeadX = 12 + Math.sin(this.t * 1.5) * 5;
        goalHeadY = 9;
        goalHeadZ = -14;
        goalBodyX = 6;
        goalBodyY = 0;
        goalBodyZ = -7;
        goalLean = -2;
        // eyes drift around the "thought" spot
        goalEyeX = 0.55 + Math.sin(this.t * 0.9) * 0.12;
        goalEyeY = 0.5 + Math.sin(this.t * 1.3 + 1) * 0.08;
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
        // eyes lead the head swing slightly
        goalEyeX = Math.sin(this.t * 2.3 + 0.5) * 0.25;
        goalEyeY = 0.06;
      }
      if (this.state !== "speaking") {
        this.mouthSmooth = damp(this.mouthSmooth, 0, 14, dt);
      }

      if (this.emotion === "shy") {
        goalEyeX = -0.6;
        goalEyeY = -0.25;
      }

      // Gesture impulse curves
      let actHeadX = 0, actHeadY = 0, actHeadZ = 0, actBodyX = 0, actBodyY = 0, actLean = 0;
      let actPoint = 0, actEyeX = 0, actEyeY = 0, actM2 = 0, actArms = 0, actWave = 0;
      let actGiggle = 0, actEyeClose = 0, actYawn = 0, actSmile = 0;
      if (this.action !== "none" && this.actionDuration > 0) {
        const elapsed = now - this.actionStartAt;
        if (elapsed >= this.actionDuration) {
          this.action = "none";
        } else {
          const u = elapsed / this.actionDuration;
          const env = Math.sin(Math.PI * u);
          const d = this.actionDir;
          switch (this.action) {
            case "nod": {
              // double nod with decaying depth, eyes dip a hair before the head
              const s = Math.sin(u * Math.PI * 4);
              actHeadY = -16 * s * env * (1 - 0.35 * u);
              actBodyY = -5 * s * env;
              actEyeY = -0.12 * Math.sin(u * Math.PI * 4 + 0.6) * env;
              actSmile = 0.3 * env;
              break;
            }
            case "tilt": {
              const e = envHold(u, 0.22, 0.35);
              actHeadZ = d * (20 * e + 3 * Math.sin(u * Math.PI * 3) * e);
              actHeadX = d * 4 * e;
              actLean = -12 * e;
              actEyeY = 0.12 * e;
              break;
            }
            case "bounce": {
              actBodyY = 14 * Math.abs(Math.sin(u * Math.PI * 2)) * env;
              actHeadY = 10 * Math.sin(u * Math.PI * 2) * env;
              actHeadZ = 10 * Math.sin(u * Math.PI * 2) * env;
              actLean = -6 * env;
              break;
            }
            case "lean": {
              const e = envHold(u, 0.25, 0.35);
              actLean = -24 * e;
              actHeadY = 4 * e;
              actHeadZ = d * 5 * e;
              break;
            }
            case "turnaway": {
              const e = envHold(u, 0.12, 0.35);
              actEyeX = -0.6 * envHold(u + 0.05, 0.08, 0.4);
              actHeadX = -22 * e;
              actHeadZ = 10 * e;
              actBodyX = -6 * envHold(u - 0.06, 0.2, 0.35);
              break;
            }
            case "point": {
              actPoint = envHold(u, 0.15, 0.25);
              actHeadY = 8 * env + Math.sin(u * Math.PI * 4) * 2 * env;
              actEyeY = 0.15 * env;
              break;
            }
            case "wave": {
              const e = envHold(u, 0.15, 0.25);
              actWave = e;
              actHeadZ = d * 8 * e + Math.sin(u * Math.PI * 2 * 3) * 4 * e;
              actBodyX = Math.sin(u * Math.PI * 2 * 1.5) * 4 * e;
              actHeadY = 4 * e;
              actSmile = 0.6 * e;
              break;
            }
            case "shake": {
              // 도리도리: head shakes, decaying, eyes lead the head slightly
              const ramp = Math.min(1, u * 8) * Math.pow(1 - u, 0.6);
              const ph = u * Math.PI * 2 * 3;
              actHeadX = Math.sin(ph) * 18 * ramp;
              actEyeX = Math.sin(ph + 0.5) * 0.3 * ramp;
              actHeadZ = Math.sin(ph) * 3.5 * ramp;
              actBodyX = Math.sin(ph - 0.4) * 4.5 * ramp;
              break;
            }
            case "chest": {
              const e = envHold(u, 0.2, 0.3);
              actM2 = e;
              actHeadY = -5 * e;
              actHeadZ = d * 6 * e;
              actLean = -3 * e;
              actEyeY = -0.2 * e;
              actEyeClose = 0.3 * e;
              break;
            }
            case "stretch": {
              const e = envHold(u, 0.3, 0.3);
              actHeadY = 14 * e;
              actBodyY = 13 * e;
              actLean = 12 * e;
              actHeadZ = d * 5 * Math.sin(Math.PI * u);
              actArms = e;
              actEyeClose = 0.8 * e;
              actYawn = 0.4 * envHold(u, 0.35, 0.4);
              break;
            }
            case "giggle": {
              const e = envHold(u, 0.1, 0.3);
              actGiggle = e;
              actBodyY = Math.abs(Math.sin(u * Math.PI * 2 * 4)) * 7 * e;
              actHeadZ = Math.sin(u * Math.PI * 2 * 2) * 6 * e;
              actHeadY = 4 * e + Math.abs(Math.sin(u * Math.PI * 2 * 4)) * 2 * e;
              actSmile = 1 * e;
              break;
            }
            default:
              break;
          }
        }
      }

      // Cheek poke: flinch, puff, look away from the poked side
      let pokePuff = 0, pokeFlinch = 0, pokeEnv = 0;
      if (this.pokeDuration > 0) {
        const p = (now - this.pokeStartAt) / this.pokeDuration;
        if (p >= 1) {
          this.pokeDuration = 0;
        } else if (p >= 0) {
          pokeEnv = envHold(p, 0.08, 0.45);
          pokePuff = 0.95 * envHold(p, 0.05, 0.45);
          pokeFlinch = p < 0.12 ? Math.sin((Math.PI * p) / 0.12) : 0;
          actEyeX += -this.pokeSide * 0.5 * envHold(p + 0.04, 0.05, 0.45);
          actHeadX += -this.pokeSide * 14 * pokeEnv;
          actHeadZ += this.pokeSide * 7 * pokeEnv;
          actHeadY += -3 * pokeEnv;
          actBodyX += -this.pokeSide * 4 * envHold(p - 0.05, 0.15, 0.45);
        }
      }

      const isPetted = now < this.pettedUntil;
      if (isPetted) {
        goalHeadZ += 16 * Math.sin(this.t * 6.0);
        goalHeadX += 8 * Math.cos(this.t * 4.5);
        goalHeadY += 6;
        goalLean -= 10;
      }

      // Micro-saccades (fast eye darts layered on any gaze target)
      this._updateSaccade(now);

      // Smooth human spring-damping (eyes fast -> head medium -> body slow for authentic inertia!)
      this.eyeX = damp(this.eyeX, goalEyeX + actEyeX + this.sacX, 16, dt);
      this.eyeY = damp(this.eyeY, goalEyeY + actEyeY + this.sacY, 16, dt);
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
      const outBX = clamp(this.bodyX + liveSwayBodyX + actBodyX, -30, 30);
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

      // Pose props (physics inputs): Movement1 foxtail play, Movement2 hand on chest
      const iw = this.idleW;
      this.m1Val = damp(this.m1Val, pHead.m1 * iw, 3, dt);
      this.m2Val = damp(this.m2Val, Math.max(this.cur.Movement2, pHead.m2 * iw, actM2), 5, dt);
      this._setFrac("Movement1", this.m1Val);
      this._setFrac("Movement2", this.m2Val);

      // Eyes & Natural Blink (note: 大肥鱼 ParamEyeBallX is inverted [1..-1] per vtube.json!)
      const blinkSlow = pHead.blinkSlow * iw;
      this._updateBlink(now, dt, blinkSlow);
      const eyeCloseTarget = Math.max(pHead.eyeClose * iw, actEyeClose, pokeFlinch * 0.7);
      this.eyeCloseVal = damp(this.eyeCloseVal, eyeCloseTarget, pokeFlinch > 0 ? 30 : 6, dt);
      const eyeBlinkEffective = (isPetted ? 0.06 : this.blinkVal) * (1 - this.eyeCloseVal);
      this._set("ParamEyeBallX", clamp(-this.eyeX, -1, 1));
      this._set("ParamEyeBallY", clamp(this.eyeY, -1, 1));
      this._set("ParamEyeLOpen", clamp(eyeBlinkEffective * this.cur.EyeOpenScale, 0, 1.45));
      this._set("ParamEyeROpen", clamp(eyeBlinkEffective * this.cur.EyeOpenScale, 0, 1.45));
      const smileBoost = Math.max(actSmile, pHead.smile * iw);
      this._set("EyeSmile", clamp(isPetted || actGiggle > 0.5 ? 1.0 : this.cur.EyeSmile + smileBoost * 0.6, 0, 1));
      this._set("LEyeSquint", clamp(this.cur.Squint + pokeFlinch * 0.4, 0, 1));
      this._set("REyeSquint", clamp(this.cur.Squint + pokeFlinch * 0.4, 0, 1));

      // SHOCKEYE: strong right after a surprise, softer while surprise lingers
      const shockTarget = this.emotion === "surprised" ? (now < this.shockUntil ? 1 : 0.3) : 0;
      this.shockVal = damp(this.shockVal, shockTarget, shockTarget > this.shockVal ? 14 : 4, dt);
      this._setFrac("SHOCKEYE", this.shockVal);

      // Brows
      this._set("ParamBrowLY", clamp(this.cur.BrowY + behBrowL + (breath - 0.5) * 0.08 + pokeFlinch * 0.2, -1, 1));
      this._set("ParamBrowRY", clamp(this.cur.BrowY + (breath - 0.5) * 0.08 + pokeFlinch * 0.2, -1, 1));
      this._set("ParamBrowLAngle", clamp(this.cur.BrowAngle, -1, 1));
      this._set("ParamBrowRAngle", clamp(this.cur.BrowAngle, -1, 1));
      this._set("BrowInnerUp", clamp(this.cur.BrowInnerUp, 0, 1));

      // Mouth & Cheeks (Lip-Sync + Jaw + Vowel rhythm shaping + CheekPuff!)
      const speaking = this.state === "speaking";
      this._updateVowels(now, dt, speaking);
      const W = this.vowelW;
      const amp = clamp(this.mouthSmooth * 1.15, 0, 1);
      const yawn = Math.max(pHead.yawn * iw, actYawn);
      const giggleMouth = actGiggle * (0.18 + 0.14 * Math.abs(Math.sin(this.t * 14)));
      const mouthOpen = speaking
        ? clamp(this.mouthSmooth, 0, 1)
        : Math.max(this.emotion === "surprised" ? 0.38 : 0, yawn, giggleMouth);
      this._set("ParamMouthOpenY", mouthOpen);
      this._set("JawOpen", mouthOpen * 0.85);
      const vowelForm = speaking ? (W.I + W.E) * 0.15 - (W.U + W.O) * 0.1 + Math.sin(this.t * 10) * 0.06 : 0;
      this._set("ParamMouthForm", clamp(this.cur.MouthForm + vowelForm + smileBoost * 0.2, -1, 1));
      this._set("MouthSmile_L", clamp(this.cur.MouthSmile + smileBoost * 0.3, 0, 1));
      this._set("MouthSmile_R", clamp(this.cur.MouthSmile + smileBoost * 0.3, 0, 1));
      this._set("Mouthpucker", clamp(this.cur.Mouthpucker, 0, 1));
      this._set("CheeckPuff", clamp(Math.max(this.cur.CheeckPuff, pokePuff), 0, 1));
      for (const v of VOWELS) this._setFrac("Param" + v, W[v] * amp);
      // MouthX is a physics input: subtle asymmetric chewing drift while talking
      const mouthXTarget = speaking
        ? (Math.sin(this.t * 3.1) * 0.12 + Math.sin(this.t * 7.3 + 0.8) * 0.06) * (0.4 + amp)
        : (this.emotion === "pout" ? -0.15 : 0);
      this.mouthXVal = damp(this.mouthXVal, mouthXTarget, 10, dt);
      this._setSigned("MouthX", this.mouthXVal);
      const funnelTarget = speaking
        ? (W.U * 0.9 + W.O * 0.6) * amp
        : (this.emotion === "surprised" ? 0.3 : 0);
      this.funnelVal = damp(this.funnelVal, funnelTarget, 14, dt);
      this._setFrac("MouthFunnel", this.funnelVal);
      const widenTarget = speaking ? (W.I * 0.6 + W.E * 0.4 - W.U * 0.5 - W.O * 0.3) * amp : 0;
      this.widenVal = damp(this.widenVal, widenTarget, 14, dt);
      this._setSigned("MouthPuckerWiden", this.widenVal);

      // Expressive overlay keys
      const key5Active = now < this.flashKey5Until ? 1.0 : this.cur.key5;
      this._set("key7", clamp(isPetted ? 0.95 : this.cur.key7 + pokeEnv * 0.4, 0, 1));
      this._set("key5", clamp(key5Active, 0, 1));
      this._set("key4", clamp(this.cur.key4, 0, 1));
      this._set("key2", clamp(this.cur.key2, 0, 1));
      this._set("key6", clamp(this.cur.key6, 0, 1));
      this._set("key13", clamp(this.cur.key13, 0, 1));
      this._set("Movement3", clamp(Math.max(this.cur.Movement3, actPoint), 0, 1));
      // key8 loading icon fades in while thinking
      this.key8Val = damp(this.key8Val, this.state === "thinking" ? 1 : 0, 3, dt);
      this._setFrac("key8", this.key8Val);
      // key9 big grin during a giggle
      this.key9Val = damp(this.key9Val, actGiggle * 0.75, 8, dt);
      this._setFrac("key9", this.key9Val);

      // Appendage offsets (applied additively in beforeModelUpdate, after physics)
      this._computeAppendages(now, dt, {
        tailBoost: pHead.tailBoost * iw,
        beat: pHead.beat * iw,
        wave: actWave,
        arms: Math.max(pHead.arms * iw, actArms),
        giggle: actGiggle,
      });
    }
  }

  window.configureMultiTextureClipping = configureMultiTextureClipping;
  window.DeepsikiAnimator = DeepsikiAnimator;
})();
