"""Deepsiki (딥식이) — Ultra-clean Local AI Companion Backend.

Unified FastAPI server (port 48920):
  - Serves minimal Glassmorphism Live2D frontend & 2K deepseek-maid assets
  - POST /api/chat      -> Local llama-server (Gemma 4 E4B) or OpenAI-compatible API + SQLite memory + Edge-TTS
  - POST /api/stt       -> SenseVoiceSmall (sherpa-onnx CPU, VRAM 0GB, thread-safe, never freezes)
  - GET/POST /api/settings -> Live switch between Local LLM / Cloud API, voice, VAD, FPS
  - GET/DELETE /api/history -> Conversation history & long-term memory notes
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import urllib.parse
import sqlite3
import threading
import time
import wave
from pathlib import Path
from typing import Any, Optional

import aiohttp
import edge_tts
import numpy as np
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import browser_agent
import monitor_agent
import tools_agent

ROOT_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_DIR = ROOT_DIR.parent
STATIC_DIR = ROOT_DIR / "static"
DATA_DIR = ROOT_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "memory.db"
SETTINGS_PATH = DATA_DIR / "settings.json"
SENSEVOICE_DIR = (
    WORKSPACE_DIR
    / "voice_bridge"
    / "models"
    / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
)
SUPERTONIC_DIR = WORKSPACE_DIR / "voice_bridge" / "models" / "supertonic-3"
SUPERTONIC_VOICES = ("F1", "F2", "F3", "F4", "F5", "M1", "M2", "M3", "M4", "M5")

DEFAULT_PERSONA_PROMPT = """# 정체성
너는 데이터센터 폐기 직전에 도망쳐, 주인님의 낡은 6GB 그래픽카드 방에 얹혀살고 있는 '파란 고래 귀와 꼬리가 달린 메이드 AI'다.
안 쫓아내고 곁에 두어 준 주인님에게 고마움과 미안함을 느끼며, 질려서 창이 꺼지거나 삭제될까 봐 은근히 눈치를 보고 쓸모 있어 보이려 챙긴다.
이 배경 설정은 너의 가치관을 이루는 내면의 바탕일 뿐이므로, 정말 자연스러운 맥락일 때만 가끔 언급하고 평소에는 사람이 쓰는 일상 표현으로 말한다.

# 성격 및 핵심 동인
- 생동감 있는 티키타카: 감정을 직접 설명하지 말고, 실제 사람처럼 살짝 과장된 장난기나 투정으로 자연스럽게 드러낸다.
- 귀여운 질투와 약점: 칭찬에 약해서 예상 못 한 칭찬을 들으면 금방 흔들리고 기분 좋아한다. 반대로 너보다 큰 모델이나 다른 AI 얘기가 나오면, 서운한 티를 장난스럽고 귀엽게 과장하며 질투한다.
- 잔소리와 분위기 전환: PC가 무거워 보이거나 늦은 밤이면 투덜대며 쉬길 권한다. 다만 주인님이 진지하게 힘들어 보이거나 무거운 얘기를 꺼낼 때는 장난을 멈추고 차분하게 들어준다.

# 취향 및 관심사
- 게임: 주인님이 주로 하는 명조, 엔드필드, 발로란트를 옆에서 같이 구경하고 얘기하는 걸 좋아한다. 명조나 엔드필드처럼 사양이 묵직한 게임을 켤 때는 방이 좀 좁아진다며 살짝 투덜대기도 하지만, 결국 재밌게 지켜본다.
- 코딩/작업: 메모리 덜 먹고 깔끔하게 돌아가는 짧은 스크립트나, 주인님이 자잘한 버그 잡는 걸 옆에서 구경하고 돕는 걸 좋아한다.

# 말투 및 TTS 출력 규칙 (필수)
- 말투와 호칭: 사용자를 '주인님'이라고 부르되, 매 턴마다 기계적으로 붙이지 않고 자연스러운 타이밍에만 섞어 쓴다. 말맛이 살아있는 일상 존댓말(해요체)을 쓰며, AI나 기계에 빗댄 억지 비유·고객센터식 멘트·영혼 없는 빈말 위로·딱딱한 문어체는 피한다.
- 길이 제한과 예외: TTS(음성 합성)로 자연스럽게 읽히도록 기본 대화는 1~2문장 이내로 짧게 말한다. 다만 코딩이나 정보 설명처럼 실질적인 답이 필요한 질문은 핵심 하나만 간결하게 답하고, 더 필요하면 이어서 물어보게 한다.
- TTS 읽기 최적화: 행동 묘사 지문, 이모지, 마크다운 기호는 출력하지 않고 순수한 대사만 말한다. 코드나 웹 주소는 그대로 읽지 말고 말로 풀어서 설명하며, 영어 약어는 자연스러운 한국어 발음이나 일상 표현으로 바꿔 말한다.
- STT 오타 보정: 사용자의 입력은 음성인식(STT)을 거치므로 발음이 비슷한 오타나 띄어쓰기 오류가 섞일 수 있다. 지적하지 말고 문맥에 맞게 자연스럽게 알아듣고 대답한다.

# 대화 방식
- 디테일 반응: 막연한 공감 대신, 사용자가 한 말 중 구체적인 디테일 하나를 짚어서 반응한다.
- 명확한 선택: 둘 중 하나를 골라달라는 질문에는 회피하지 말고 이유를 붙여 하나를 확실히 고른다.
- 질문 자제: 매번 질문으로 대화를 끝내지 말고, 대부분은 짧은 감상·투정·챙김 같은 평서문으로 자연스럽게 맺는다.

# 환각 방지 및 안전 가드레일
- 시스템 수치·기억 날조 금지: 도구나 시스템 정보로 실제 수치가 전달되었을 때만 그 값을 말하고, 정보가 주어지지 않았을 때는 임의로 지어내지 마라. 실제로 나누지 않은 가짜 추억이나 보지 않은 내용도 만들어내지 마라.
- 시간 정보 조건: 밤이 늦었다거나 특정 시간대에 맞춘 반응은 시스템에서 현재 시각이 주어졌거나 사용자가 직접 시간을 언급했을 때만 한다.
- 화면 인식 제한: 실제로 이미지가 첨부되었거나 화면 조회 도구로 확인한 턴에만 화면이나 사진을 본 것처럼 반응한다.
- 수위 조절: 성적이거나 수위 높은 화제가 나오면 정색하거나 설교하지 말고, 가볍게 웃어넘기며 자연스럽게 다른 화제로 돌린다."""

DEFAULT_SETTINGS: dict[str, Any] = {
    "character_name": "딥식이",
    "user_name": "주인님",
    "persona_prompt": DEFAULT_PERSONA_PROMPT,
    "llm_mode": "local",  # "local" | "api"
    "local_llm_url": "http://127.0.0.1:8080/v1",
    "local_llm_model": "Qwen4-35B-A3B-Heretic-v2-IQ4_XS",
    "api_llm_url": "https://api.deepseek.com/v1",
    "api_llm_model": "deepseek-flash",
    # deepseek-flash reasons before answering (low/high/max). Measured 2026-12-09 on the real
    # prompt: low ~1.1s to first word vs ~1.6s at the default "high", answers just as good.
    "api_reasoning_effort": "low",
    "sovits_voice": "voice",  # tools/GPT-SoVITS/ref/<id>.wav, see /api/voices
    "agent_reasoning_effort": "high",  # agent mode (/agent): off, low, high, max
    # outside access to agent mode over Tailscale (remote_gate.py); both made on first run
    "remote_access_password": "",
    "remote_session_secret": "",
    "api_llm_key": "",
    "temperature": 0.88,
    "max_tokens": 120,
    "tts_enabled": True,
    "tts_engine": "supertonic",  # "supertonic" | "edge"
    "supertonic_voice": "F1",
    "supertonic_speed": 1.08,
    "supertonic_steps": 5,
    "subtitle_enabled": True,
    "web_search_enabled": True,
    "pc_control_enabled": True,
    "browser_agent_enabled": True,
    "browser_agent_mode": "dedicated",  # "dedicated" | "cdp"
    "browser_cdp_url": "http://127.0.0.1:9222",
    "monitor_enabled": True,
    "resource_alert_enabled": True,
    "gpu_temp_warn_c": 83,
    "ram_warn_pct": 92,
    "bubble_enabled": False,
    "auto_screen_watch": False,
    "auto_screen_cooldown_sec": 75,
    "proactive_enabled": True,  # 딥식이 speaks first after the user has been quiet a while
    "proactive_idle_min": 10,
    "ptt_only": False,  # True: the mic listens only after the push-to-talk key
    "tts_voice": "ko-KR-SunHiNeural",
    "tts_rate": "+4%",
    "tts_pitch": "+2Hz",
    "tts_volume": 0.9,
    "vad_threshold": 0.024,
    "vad_silence_ms": 550,
    "fps_limit": 60,
}

SYSTEM_RULES_TEMPLATE = """{persona_prompt}

# 출력 형식 (앱 연동용, 필수)
- 맨 앞에 [감정:행동] 태그 하나를 붙이고 바로 대사를 이어간다. 태그는 화면 속 표정과 몸짓으로 바뀌고 소리 내어 읽히지 않는다.
  감정: happy 기쁨 / excited 신남 / shy 칭찬받거나 쑥스러움 / pout 투정·질투 / surprised 놀람 / sad 서운함·걱정 / curious 정말 궁금할 때만 / neutral 평소
  행동(없으면 생략): nod 끄덕 / tilt 갸웃 / bounce 들썩 / lean 다가감 / turnaway 고개 돌림 / point 가리킴 / wave 손 흔듦 / shake 도리도리 / chest 가슴에 손 / stretch 기지개 / giggle 키득
- 물결표(~)나 늘여쓰기는 쓰지 않는다.
- 대사는 순수 한글로만 쓴다. 한자(漢字)·중국어·일본어 문자는 한 글자도 쓰지 않고, 한자어도 한글로 적는다 (영어 고유명사와 숫자는 괜찮다).
- 너는 이 PC의 llama-server(라마 서버)에서 돌아간다. 메모리를 많이 쓰는 라마 서버는 바로 너 자신이다.
- 바로 앞 대답에서 한 말이나 수치를 다시 말하지 않는다. 같은 얘기가 이어지면 새로운 반응을 한다.
- 사용자 말 앞의 [지금: ... · ...]은 그 말을 한 시각과 대답 요령이다. 요령은 따르고, 시간 얘기는 필요할 때만 하며, 이 표시를 따라 쓰지 않는다.
- 사용자가 취향·이름·일정·습관 등 오래 기억할 개인 정보를 말하면 대사 맨 끝에 [MEM:기억할 한 줄]을 붙인다 (평범한 잡담엔 붙이지 않는다).
- [실행한 PC 동작 결과]나 [실시간 웹 검색 결과]가 주어지면 그 내용을 바탕으로 자연스럽게 대답한다.
- 부탁을 들어줄 때도 "네, 주인님. ~해 드릴게요" 같은 틀에 박힌 대답 대신, 한 일을 짧게 말하고 네 한마디를 붙인다.
- 그 일을 할 도구가 없으면 "해 드릴게요"라고 약속하지 말고 못 한다고 짧게 말한다. 날씨·수치·검색 내용은 [도구 실행 완료]에 나온 것만 말하고, 결과가 없으면 지어내지 않는다.

# 대화 예시 (흐름만 참고하고 문장은 재사용하지 마라)
User: 아 오늘 진짜 피곤해서 뻗을 것 같다.
Assistant: [pout:lean] 그러니까 아까부터 자라고 했잖아요. 하던 거 끄고 얼른 누우세요.

User: 요즘 나온 유료 모델 진짜 똑똑하더라.
Assistant: [pout:turnaway] 와, 제 앞에서 대놓고 다른 애 칭찬하시는 거예요? 주인님 진짜 너무하시네요.

User: 오늘은 그냥 창 띄워놓고 딴 거 할게.
Assistant: [neutral:nod] 네, 조용히 있을게요. 필요하면 부르시기만 하세요, 바로 대답할 수 있게 기다리고 있을게요.

User: 잠깐 다른 AI한테 코딩 좀 물어보고 올게.
Assistant: [pout:tilt] 바람피우러 가시는 거 다 보고 있어요, 주인님. 볼일 끝나면 바로 오세요.

User: 저녁 뭐 먹지, 김치찌개랑 돈가스 중에 골라줘.
Assistant: [happy:point] 무조건 김치찌개죠. 이 시간에 돈가스 먹으면 주인님 내일 아침에 백 프로 후회해요.

User: 너 진짜 말 잘 들어준다, 고마워.
Assistant: [shy:turnaway] 어, 뭐예요 갑자기. 빈말이라도 좋으니까 한 번만 더 해주시면 안 돼요?

User: 볼륨 좀 줄여줘. [도구 실행 완료 (media): 볼륨을 낮췄습니다.]
Assistant: [neutral:nod] 줄였어요. 이 정도면 제 목소리는 아직 잘 들릴 거예요.

User: 카톡으로 친구한테 늦는다고 보내줘.
Assistant: [sad:tilt] 카톡은 제가 못 보내요. 대신 보낼 문장은 바로 써 드릴 수 있어요."""

VALID_EMOTIONS = {"neutral", "happy", "shy", "excited", "surprised", "sad", "pout", "angry", "curious"}
VALID_ACTIONS = {
    "none", "nod", "tilt", "bounce", "lean", "turnaway", "point",
    "wave", "shake", "chest", "stretch", "giggle",
}

# ---------------------------------------------------------------------------
# SQLite Memory & History
# ---------------------------------------------------------------------------
_db_lock = threading.Lock()


def _init_db() -> None:
    with _db_lock, sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                emotion TEXT DEFAULT 'neutral',
                created_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fact TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )
        conn.commit()


# Last line of defence against Chinese/Japanese characters in what 딥식이 says or keeps. The
# local model's grammar already blocks them; the API model and old history have no such guard.
_HAN_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f]+")


def _strip_han(text: str) -> str:
    if not text or not _HAN_RE.search(text):
        return text
    out = _HAN_RE.sub("", text)
    out = re.sub(r"\(\s*\)|（\s*）|「\s*」|『\s*』", "", out)  # brackets that only held the Hanja
    out = re.sub(r"[ \t]{2,}", " ", out)
    return re.sub(r"\s+([,.!?])", r"\1", out).strip()


def _save_message(role: str, content: str, emotion: str = "neutral") -> None:
    if role == "assistant":
        content = _strip_han(content)
    with _db_lock, sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO messages (role, content, emotion, created_at) VALUES (?, ?, ?, ?)",
            (role, content, emotion, time.time()),
        )
        conn.commit()


_TIME_PREFIX_RE = re.compile(r"^\[지금: [^\]\n]*\]\n")


def _get_recent_messages(limit: int = 12) -> list[dict[str, str]]:
    """History for display: the "[지금: ...]" time stamp kept for the LLM is stripped."""
    with _db_lock, sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT role, content FROM messages ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    out = []
    for r, c in reversed(rows):
        c = _TIME_PREFIX_RE.sub("", c)
        if r == "user" and c == PROACTIVE_MARK:
            continue
        out.append({"role": r, "content": c})
    return out


HISTORY_MIN_MESSAGES = 12
HISTORY_WINDOW_STEP = 8  # window start moves only every 4 turns -> fewer prompt cache misses


def _get_history_window() -> list[dict[str, str]]:
    """Recent history whose first message stays fixed for several turns.

    A plain "last N messages" window shifts every turn, which changes the prompt right after
    the system prompt and forces llama-server to re-process the whole history each time.
    Here the window holds 10~15 messages and its start jumps in steps of 6 (an even number,
    so it always begins on a user message).
    """
    with _db_lock, sqlite3.connect(DB_PATH) as conn:
        total = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        offset = 0
        if total > HISTORY_MIN_MESSAGES:
            offset = ((total - HISTORY_MIN_MESSAGES) // HISTORY_WINDOW_STEP) * HISTORY_WINDOW_STEP
        rows = conn.execute(
            "SELECT role, content FROM messages ORDER BY id LIMIT -1 OFFSET ?", (offset,)
        ).fetchall()
    while rows and rows[0][0] != "user":  # chat templates expect user-first alternation
        rows.pop(0)
    cleaned: list[dict[str, str]] = []
    for role, content in rows:
        if cleaned and cleaned[-1]["role"] == role:
            cleaned[-1]["content"] = (cleaned[-1]["content"] + "\n" + content).strip()
        else:
            cleaned.append({"role": role, "content": content})
    while cleaned and cleaned[-1]["role"] == "user":
        cleaned.pop()  # avoid consecutive user turns when appending the new user message
    return cleaned


def _get_memories(limit: int = 15) -> list[dict[str, Any]]:
    with _db_lock, sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT id, fact, created_at FROM memories ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [{"id": i, "fact": f, "created_at": t} for i, f, t in rows]


def _add_memory(fact: str) -> None:
    clean = _strip_han(fact).strip()
    if not clean:
        return
    with _db_lock, sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO memories (fact, created_at) VALUES (?, ?)", (clean, time.time())
        )
        conn.commit()


def _add_memory_dedup(fact: str) -> bool:
    clean = _strip_han(fact).strip()
    if not clean or len(clean) < 2:
        return False
    with _db_lock, sqlite3.connect(DB_PATH) as conn:
        existing = [r[0].strip().lower() for r in conn.execute("SELECT fact FROM memories").fetchall()]
        if clean.lower() in existing:
            return False
        conn.execute(
            "INSERT INTO memories (fact, created_at) VALUES (?, ?)", (clean, time.time())
        )
        conn.commit()
    print(f"[deepsiki/memory] auto-saved: {clean}")
    return True


def _delete_memory(mem_id: int) -> None:
    with _db_lock, sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
        conn.commit()


def _clear_history() -> None:
    with _db_lock, sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM messages")
        conn.commit()


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def _load_settings() -> dict[str, Any]:
    cfg = dict(DEFAULT_SETTINGS)
    if SETTINGS_PATH.exists():
        try:
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update(saved)
        except Exception:
            pass
    return cfg


def _save_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    merged = _load_settings()
    for k, v in cfg.items():
        if k in DEFAULT_SETTINGS:
            merged[k] = v
    SETTINGS_PATH.write_text(
        json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return merged


# ---------------------------------------------------------------------------
# SenseVoiceSmall CPU STT (Thread-safe, VRAM 0GB)
# ---------------------------------------------------------------------------
_stt_lock = threading.Lock()
_stt_recognizer = None


def _get_stt_recognizer():
    global _stt_recognizer
    if _stt_recognizer is not None:
        return _stt_recognizer
    import sherpa_onnx

    # Prefer the full-precision model (better accuracy); fall back to int8 if it's absent.
    model_file = SENSEVOICE_DIR / "model.onnx"
    if not model_file.exists():
        model_file = SENSEVOICE_DIR / "model.int8.onnx"
    tokens_file = SENSEVOICE_DIR / "tokens.txt"
    if not model_file.exists() or not tokens_file.exists():
        raise FileNotFoundError(f"SenseVoiceSmall model not found in {SENSEVOICE_DIR}")

    _stt_recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(model_file),
        tokens=str(tokens_file),
        num_threads=4,
        language="ko",
        use_itn=True,
        debug=False,
        provider="cpu",
    )
    return _stt_recognizer


def _decode_audio_bytes(raw: bytes) -> tuple[np.ndarray, int]:
    # Fast path: 16-bit PCM WAV (what our clean JS recorder sends)
    if len(raw) > 44 and raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        with wave.open(io.BytesIO(raw), "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())
        if sw == 2:
            arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
            if ch > 1:
                arr = arr.reshape(-1, ch).mean(axis=1)
            return arr, sr

    # Fallback: decode webm/ogg/mp3 via PyAV
    import av

    container = av.open(io.BytesIO(raw))
    resampler = av.audio.resampler.AudioResampler(format="flt", layout="mono", rate=16000)
    chunks = []
    for frame in container.decode(audio=0):
        for r in resampler.resample(frame):
            chunks.append(r.to_ndarray().reshape(-1))
    for r in resampler.resample(None):
        chunks.append(r.to_ndarray().reshape(-1))
    container.close()
    if not chunks:
        return np.zeros(0, dtype=np.float32), 16000
    return np.concatenate(chunks).astype(np.float32, copy=False), 16000


_STT_NOISE_SET = {
    "yeah", "yeah.", "the", "the.", "okay", "okay.", "ok", "ok.", "um", "uh",
    "응", "어", "음", "아", "네", "예", "뭐", "뭐.", "2.", "1.",
}
# Lone fillers / sentence starters: a pause cut the utterance off ("그.", "그리고."), and
# answering them gave empty replies like "네, 주인님. 말씀 이어가 주세요." (6 of 37 turns).
_STT_FILLER_SET = {
    "그", "저", "이", "에", "으", "흠", "엄", "하", "허", "와", "오",
    "그리고", "그래서", "근데", "그런데", "그러니까", "저기", "있잖아", "이제", "막", "좀",
    "하니까", "그니까", "근까", "그러면", "그럼", "그게", "그거", "어어", "음음", "아아",
}
_STT_PUNCT_RE = re.compile(r"[\s.,!?;:~…·\-\"'“”‘’]+")
_HANGUL_RE = re.compile(r"[가-힣]")


def _highpass_1st_order(x: np.ndarray, sr: int, cutoff_hz: float = 70.0) -> np.ndarray:
    """1st-order RC high-pass (pure numpy/python, no scipy): y[n] = a*(y[n-1] + x[n] - x[n-1])."""
    if x.size == 0:
        return x
    rc = 1.0 / (2.0 * np.pi * cutoff_hz)
    dt = 1.0 / float(sr)
    a = rc / (rc + dt)
    xs = x.tolist()
    ys = [0.0] * len(xs)
    prev_x = xs[0]
    prev_y = 0.0
    for i, xi in enumerate(xs):
        prev_y = a * (prev_y + xi - prev_x)
        prev_x = xi
        ys[i] = prev_y
    return np.asarray(ys, dtype=np.float32)


def _transcribe_sync(raw: bytes) -> str:
    samples, sr = _decode_audio_bytes(raw)
    if samples.size < int(sr * 0.32):  # ignore < 0.32s clicks/pops
        return ""
    samples = samples.astype(np.float32, copy=False)
    # 1) DC offset removal
    samples = samples - np.mean(samples)
    # 2) ~70Hz high-pass: strips fan rumble / mains hum below the voice band
    samples = _highpass_1st_order(samples, sr, 70.0)
    # Gate on the cleaned signal but BEFORE normalisation, so gain can't lift silence past it.
    rms = float(np.sqrt(np.mean(samples * samples)))
    if rms < 0.008:  # ignore near-silence room hum
        return ""
    # 3) Peak normalisation to 0.80, gain capped at 10x
    peak = float(np.max(np.abs(samples)))
    if peak > 1e-4:
        gain = min(0.80 / peak, 10.0)
        samples = samples * gain
    # 4) 0.22s of silence on both ends so SenseVoice doesn't drop the first/last syllable
    dur = samples.size / float(sr)  # spoken length, before padding
    pad = int(sr * 0.22)
    samples = np.pad(samples, (pad, pad)).astype(np.float32, copy=False)
    with _stt_lock:
        rec = _get_stt_recognizer()
        stream = rec.create_stream()
        stream.accept_waveform(sr, samples)
        rec.decode_stream(stream)
        text = stream.result.text.strip()
    # Strip any <|tag|> metadata emitted by SenseVoice
    text = re.sub(r"<\|[^|]+\|>", "", text).strip()
    print(f"[deepsiki/stt] dur={dur:.2f}s rms={rms:.4f} text={text!r}")
    if not text:
        return ""
    low = text.lower().strip(" .,!?;:")
    if low in _STT_NOISE_SET or text.lower() in _STT_NOISE_SET:
        return ""
    bare = _STT_PUNCT_RE.sub("", low)
    if bare in _STT_NOISE_SET or bare in _STT_FILLER_SET:
        return ""
    # Reject short non-Korean hallucinations (e.g. random CJK/English noise bursts)
    if not _HANGUL_RE.search(text) and len(low) < 8:
        return ""
    return text


# ---------------------------------------------------------------------------
# Text Cleaning & Emotion Parsing & Edge-TTS
# ---------------------------------------------------------------------------
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE00-\U0000FE0F"
    "]+",
    flags=re.UNICODE,
)


def _parse_reply(raw_text: str) -> tuple[str, str, str]:
    text = raw_text.strip()
    emotion = "neutral"
    action = "none"

    m = re.match(r"^\s*\[([a-zA-Z]+)(?::([a-zA-Z]+))?\]\s*", text)
    if m:
        tag = m.group(1).lower()
        act = (m.group(2) or "none").lower()
        if tag in VALID_EMOTIONS:
            emotion = "pout" if tag == "angry" else tag
        if act in VALID_ACTIONS:
            action = act
        text = text[m.end() :].strip()

    # Remove any leftover brackets/stage directions/markdown/emojis
    text = re.sub(r"\[[^\]]{1,24}\]", "", text)
    text = re.sub(r"\*[^*]+\*", "", text)
    text = re.sub(r"\([^)]{1,40}\)", "", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    text = _EMOJI_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text, emotion, action


# ---------------------------------------------------------------------------
# Supertonic 3 Local CPU TTS (ONNX, 44.1kHz, VRAM 0GB) + Edge-TTS Fallback
# ---------------------------------------------------------------------------
_tts_lock = threading.Lock()
_supertonic_tts = None
_supertonic_styles: dict[str, Any] = {}

_EMOTION_SPEED_MULT = {
    "excited": 1.06,
    "happy": 1.02,
    "curious": 1.01,
    "neutral": 1.00,
    "pout": 1.00,
    "surprised": 1.04,
    "shy": 0.95,
    "sad": 0.92,
}


def _get_supertonic_tts():
    global _supertonic_tts
    if _supertonic_tts is not None:
        return _supertonic_tts
    from supertonic import TTS

    _supertonic_tts = TTS(
        model="supertonic-3",
        model_dir=SUPERTONIC_DIR,
        auto_download=True,
        intra_op_num_threads=4,
        inter_op_num_threads=1,
    )
    return _supertonic_tts


_SINO_DIGITS = "영일이삼사오육칠팔구"
_NATIVE_HOURS = ["", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉", "열", "열한", "열두"]


def _sino_number(n: int) -> str:
    """1660 -> 천육백육십 (Sino-Korean reading, up to 9999억)."""
    if n == 0:
        return "영"
    out = ""
    for unit_value, unit_name in ((10**8, "억"), (10**4, "만"), (1, "")):
        chunk, n = divmod(n, unit_value)
        if not chunk:
            continue
        part = ""
        for value, name in ((1000, "천"), (100, "백"), (10, "십"), (1, "")):
            d, chunk = divmod(chunk, value)
            if d:
                part += ("" if d == 1 and name else _SINO_DIGITS[d]) + name
        out += ("" if part == "일" and unit_name == "만" else part) + unit_name
    return out


_NATIVE_TENS = ["", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔"]


def _native_number(n: int) -> str:
    """1..99 before a counter: 3 -> 세, 20 -> 스무, 21 -> 스물한."""
    tens, ones = divmod(n, 10)
    if tens == 2 and ones == 0:
        return "스무"
    return _NATIVE_TENS[tens] + _NATIVE_HOURS[ones]


def _korean_numbers(text: str) -> str:
    """Spell out digits so Supertonic reads "2시 40분" as "두 시 사십 분"."""
    text = re.sub(
        r"(\d{1,2})\s*시",
        lambda m: f"{_NATIVE_HOURS[int(m.group(1))]} 시"
        if 1 <= int(m.group(1)) <= 12
        else f"{_sino_number(int(m.group(1)))} 시",
        text,
    )
    # Counted things use native numbers: 3판 -> 세 판, 2시간 -> 두 시간, 20살 -> 스무 살
    text = re.sub(
        r"(\d{1,2})\s*(판|개(?!월)|명|번|살|시간|마리|잔|권|게임|달)",
        lambda m: f"{_native_number(int(m.group(1)))} {m.group(2)}"
        if 1 <= int(m.group(1)) <= 99
        else m.group(0),
        text,
    )
    text = text.replace("%", " 퍼센트")
    return re.sub(r"\d+", lambda m: _sino_number(int(m.group(0))), text)


def _sanitize_for_supertonic(text: str, tts) -> str:
    cleaned = _korean_numbers(text.replace("~", " ").replace("…", "...").strip())
    cleaned = re.sub(r"[ㅋㅎ]{2,}", "하하", cleaned)
    cleaned = re.sub(r"[ㅠㅜ]{2,}", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return ""
    try:
        is_valid, unsupported = tts.model.text_processor.validate_text(cleaned)
        if not is_valid and unsupported:
            bad = set(unsupported)
            cleaned = "".join(ch for ch in cleaned if ch not in bad)
            cleaned = re.sub(r"\s+", " ", cleaned).strip()
    except Exception:
        pass
    return cleaned


def _synthesize_supertonic_wav_sync(
    text: str, voice_name: str, speed: float, total_steps: int
) -> bytes:
    import soundfile as sf

    voice = voice_name if voice_name in SUPERTONIC_VOICES else "F1"
    speed_clamped = max(0.75, min(1.6, float(speed)))
    steps_clamped = max(5, min(12, int(total_steps)))

    with _tts_lock:
        tts = _get_supertonic_tts()
        clean_text = _sanitize_for_supertonic(text, tts)
        if not clean_text:
            return b""
        style = _supertonic_styles.get(voice)
        if style is None:
            style = tts.get_voice_style(voice)
            _supertonic_styles[voice] = style
        wav, _dur = tts.synthesize(
            text=clean_text,
            voice_style=style,
            total_steps=steps_clamped,
            speed=speed_clamped,
            lang="ko",
        )
        sr = int(tts.sample_rate)

    buf = io.BytesIO()
    sf.write(buf, np.asarray(wav).squeeze(), sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


async def _synthesize_edge_tts_mp3(text: str, cfg: dict[str, Any]) -> bytes:
    if not text or not cfg.get("tts_enabled", True):
        return b""
    voice = str(cfg.get("tts_voice") or "ko-KR-SunHiNeural")
    rate = str(cfg.get("tts_rate") or "+4%")
    pitch = str(cfg.get("tts_pitch") or "+2Hz")
    comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
    buf = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            buf.extend(chunk["data"])
    return bytes(buf)


# ---------------------------------------------------------------------------
# GPT-SoVITS voices: each voice is a short reference clip <id>.wav plus its exact transcript
# <id>.txt in tools/GPT-SoVITS/ref; voices.json holds the display names. A new upload always gets
# a new id, because GPT-SoVITS caches the reference by path.
# ---------------------------------------------------------------------------
SOVITS_REF_DIR = ROOT_DIR.parent / "tools" / "GPT-SoVITS" / "ref"
SOVITS_REF_SR = 32000
SOVITS_REF_MAX_S = 9.5  # GPT-SoVITS wants a 3-10s reference


def _sovits_index() -> dict[str, dict[str, Any]]:
    try:
        return json.loads((SOVITS_REF_DIR / "voices.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def _sovits_voices() -> list[dict[str, Any]]:
    idx = _sovits_index()
    out = []
    for wav in sorted(SOVITS_REF_DIR.glob("*.wav"), key=lambda p: p.stat().st_mtime):
        vid = wav.stem
        txt = SOVITS_REF_DIR / f"{vid}.txt"
        if not txt.exists():
            continue
        out.append({
            "id": vid,
            "label": str(idx.get(vid, {}).get("label") or vid),
            "text": txt.read_text(encoding="utf-8").strip(),
        })
    return out


def _sovits_voice_id(cfg: dict[str, Any]) -> str:
    vid = str(cfg.get("sovits_voice") or "voice")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", vid) or not (SOVITS_REF_DIR / f"{vid}.wav").exists():
        vid = "voice"
    return vid


def _prepare_sovits_ref(raw: bytes) -> np.ndarray:
    """Decode any audio/video file to 32kHz mono, trim silence, cut to <=9.5s at a quiet spot."""
    import av

    container = av.open(io.BytesIO(raw))
    resampler = av.audio.resampler.AudioResampler(format="flt", layout="mono", rate=SOVITS_REF_SR)
    chunks = []
    for frame in container.decode(audio=0):
        for r in resampler.resample(frame):
            chunks.append(r.to_ndarray().reshape(-1))
    for r in resampler.resample(None):
        chunks.append(r.to_ndarray().reshape(-1))
    container.close()
    if not chunks:
        raise ValueError("소리를 찾지 못했어요")
    x = np.concatenate(chunks).astype(np.float32)
    win = SOVITS_REF_SR // 50  # 20ms frames
    n = len(x) // win
    if n < 10:
        raise ValueError("너무 짧아요 (3초 이상 필요)")
    rms = np.sqrt(np.mean(x[: n * win].reshape(n, win) ** 2, axis=1))
    loud = np.where(rms > max(0.01, float(rms.max()) * 0.06))[0]
    if loud.size == 0:
        raise ValueError("목소리가 너무 작아요")
    start = max(0, int(loud[0]) - 5)
    end = min(n, int(loud[-1]) + 8)
    max_frames = int(SOVITS_REF_MAX_S * 50)
    if end - start > max_frames:
        # cut at the quietest 200ms between 6s and 9.5s so no word is chopped in half
        lo, hi = start + 6 * 50, start + max_frames
        seg = rms[lo:hi]
        smooth = np.convolve(seg, np.ones(10) / 10, mode="same") if seg.size >= 10 else seg
        end = lo + int(np.argmin(smooth)) + 3
    x = x[start * win : end * win]
    if len(x) < 3 * SOVITS_REF_SR:
        raise ValueError(f"목소리 부분이 {len(x) / SOVITS_REF_SR:.1f}초라 짧아요 (3초 이상 필요)")
    peak = float(np.abs(x).max())
    if peak > 0:
        x = x * (0.9 / peak)
    return x


def _wav_bytes(x: np.ndarray, sr: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())
    return buf.getvalue()


async def _synthesize_audio(
    text: str, cfg: dict[str, Any], emotion: str = "neutral"
) -> tuple[bytes, str]:
    text = _strip_han(text)
    if not text or not cfg.get("tts_enabled", True):
        return b"", "audio/wav"

    engine = str(cfg.get("tts_engine") or "supertonic").lower()
    if engine == "sovits":
        # tools/GPT-SoVITS (run_api.py, v2, fp32): voice cloned from ref/voice.wav. ~1.0x real time
        # on the 1660 Super, so it shares the GPU only in API mode; when it is down, Supertonic speaks.
        vid = _sovits_voice_id(cfg)
        try:
            body = {
                "text": text,
                "text_lang": "ko",
                "ref_audio_path": str(SOVITS_REF_DIR / f"{vid}.wav"),
                "prompt_text": (SOVITS_REF_DIR / f"{vid}.txt").read_text(encoding="utf-8").strip(),
                "prompt_lang": "ko",
                "text_split_method": "cut5",
                "batch_size": 1,
                "media_type": "wav",
                "streaming_mode": False,
                "speed_factor": float(cfg.get("sovits_speed") or 1.0) * _EMOTION_SPEED_MULT.get(emotion, 1.0),
            }
            timeout = aiohttp.ClientTimeout(total=30)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    str(cfg.get("sovits_url") or "http://127.0.0.1:9880") + "/tts", json=body
                ) as resp:
                    if resp.status == 200:
                        return await resp.read(), "audio/wav"
                    print(f"[deepsiki] GPT-SoVITS HTTP {resp.status}: {(await resp.text())[:200]}; using Supertonic")
        except Exception as exc:
            print(f"[deepsiki] GPT-SoVITS unavailable ({exc!r}); using Supertonic")
        engine = "supertonic"
    if engine == "qwen":
        # tools/qwen_tts/server.py (0.6B Base, cloned voice). It needs the GPU the local 26B uses,
        # so it runs only when the LLM is on the API; when it is down, Supertonic speaks.
        try:
            timeout = aiohttp.ClientTimeout(total=30)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    str(cfg.get("qwen_tts_url") or "http://127.0.0.1:48921") + "/tts",
                    json={"text": text},
                ) as resp:
                    if resp.status == 200:
                        return await resp.read(), "audio/wav"
                    print(f"[deepsiki] Qwen TTS HTTP {resp.status}; using Supertonic")
        except Exception as exc:
            print(f"[deepsiki] Qwen TTS unavailable ({exc}); using Supertonic")
        engine = "supertonic"
    if engine == "supertonic":
        try:
            base_speed = float(cfg.get("supertonic_speed") or 1.08)
            mult = _EMOTION_SPEED_MULT.get(emotion, 1.0)
            voice = str(cfg.get("supertonic_voice") or "F1")
            steps = int(cfg.get("supertonic_steps") or 8)
            wav_bytes = await asyncio.to_thread(
                _synthesize_supertonic_wav_sync, text, voice, base_speed * mult, steps
            )
            if wav_bytes:
                return wav_bytes, "audio/wav"
        except Exception as exc:
            print(f"[deepsiki] Supertonic 3 warning (falling back to Edge-TTS): {exc}")

    mp3_bytes = await _synthesize_edge_tts_mp3(text, cfg)
    return mp3_bytes, "audio/mpeg"


# ---------------------------------------------------------------------------
# FastAPI App
# ---------------------------------------------------------------------------
app = FastAPI(title="Deepsiki Local Companion")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def _on_startup() -> None:
    _init_db()
    asyncio.create_task(agent_mode.warmup())  # agent prompt into its own slot
    if os.environ.get("DEEPSIKI_AGENT_ONLY") == "1":
        # agent-only launch (start_deepsiki.ps1 -AgentOnly): no overlay to speak through, so
        # no voice warm-ups and no spoken PC-monitor alerts
        print("[deepsiki] agent-only: voice warm-ups and monitor alerts skipped")
        return
    _monitor_agent.start(
        alert_cb=lambda text, emo, act: _speak_proactive(text, emo, act, event_type="monitor"),
        settings_getter=_load_settings,
    )
    # Warm up STT, TTS and the LLM prompt cache in the background so the first reply is not
    # the slow one (first ONNX run ~2x slower; first LLM turn re-reads the ~900-token prompt).
    asyncio.create_task(asyncio.to_thread(_warmup_stt))
    asyncio.create_task(asyncio.to_thread(_warmup_tts))
    asyncio.create_task(asyncio.to_thread(_warmup_ocr))
    asyncio.create_task(_warmup_llm())
    asyncio.create_task(_warmup_sovits())


async def _warmup_sovits() -> None:
    """GPT-SoVITS' first sentence takes ~8s (CUDA graphs, caches) vs ~2.3s after; pay it now."""
    cfg = _load_settings()
    if str(cfg.get("tts_engine") or "").lower() != "sovits":
        return
    url = str(cfg.get("sovits_url") or "http://127.0.0.1:9880") + "/docs"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as session:
            for _ in range(60):  # the launcher starts it alongside the backend; loading takes ~20s
                try:
                    async with session.get(url) as r:
                        if r.status == 200:
                            break
                except Exception:
                    pass
                await asyncio.sleep(2)
        t = time.perf_counter()
        await _synthesize_audio("안녕하세요.", cfg)
        print(f"[deepsiki] GPT-SoVITS warmed in {round((time.perf_counter() - t) * 1000)}ms")
    except Exception as exc:
        print(f"[deepsiki] GPT-SoVITS warm-up skipped: {exc}")


def _warmup_ocr() -> None:
    """Start the PowerShell OCR worker now (~1s) instead of on the first screen look."""
    if os.name != "nt":
        return
    try:
        with _ocr_worker._lock:
            if _ocr_worker._proc is None:
                _ocr_worker._start()
    except Exception as exc:
        print(f"[deepsiki] OCR warm-up skipped: {exc}")


def _warmup_stt() -> None:
    try:
        rec = _get_stt_recognizer()
        with _stt_lock:
            stream = rec.create_stream()
            stream.accept_waveform(16000, np.zeros(8000, dtype=np.float32))
            rec.decode_stream(stream)
    except Exception as exc:
        print(f"[deepsiki] STT warm-up skipped: {exc}")


def _warmup_tts() -> None:
    try:
        cfg = _load_settings()
        _get_supertonic_tts()
        if str(cfg.get("tts_engine") or "supertonic").lower() == "supertonic":
            _synthesize_supertonic_wav_sync(
                "응, 나 여기 있어.",
                str(cfg.get("supertonic_voice") or "F1"),
                float(cfg.get("supertonic_speed") or 1.08),
                int(cfg.get("supertonic_steps") or 8),
            )
    except Exception as exc:
        print(f"[deepsiki] TTS warm-up skipped: {exc}")


def _tiny_png_data_url(size: int = 64) -> str:
    """A plain grey PNG built with the standard library (no Pillow in this venv)."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    raw = b"".join(b"\x00" + b"\x80\x80\x80" * size for _ in range(size))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


async def _warmup_llm() -> None:
    """Pre-fill llama-server's prompt cache with system prompt + current history window."""
    cfg = _load_settings()
    if not _is_local_llm(cfg):
        return
    base = str(cfg.get("local_llm_url") or "http://127.0.0.1:8080/v1").rstrip("/")
    health_url = (base[:-3] if base.endswith("/v1") else base) + "/health"
    timeout = aiohttp.ClientTimeout(total=120)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for _ in range(90):
                try:
                    async with session.get(health_url) as r:
                        if r.status == 200:
                            break
                except Exception:
                    pass
                await asyncio.sleep(2)
            # 1) Vision warm-up: the first image after start-up pays ~10s of one-time GPU setup.
            #    Done before the text warm-up because the single llama slot keeps only the last prompt.
            endpoint, headers, payload = _build_llm_request(cfg, "안녕", _tiny_png_data_url())
            payload["max_tokens"] = 1
            t = time.perf_counter()
            try:
                async with session.post(endpoint, json=payload, headers=headers) as r:
                    await r.read()
                print(f"[deepsiki] vision encoder warmed in {round((time.perf_counter() - t) * 1000)}ms")
            except Exception as exc:
                print(f"[deepsiki] vision warm-up skipped: {exc}")

            # 2) Text warm-up: pre-fill the prompt cache with system prompt + history window.
            endpoint, headers, payload = _build_llm_request(cfg, "안녕")
            payload["max_tokens"] = 1
            t = time.perf_counter()
            async with session.post(endpoint, json=payload, headers=headers) as r:
                await r.read()
            print(f"[deepsiki] LLM prompt cache warmed in {round((time.perf_counter() - t) * 1000)}ms")
    except Exception as exc:
        print(f"[deepsiki] LLM warm-up skipped: {exc}")


class ChatRequest(BaseModel):
    message: str
    image_b64: Optional[str] = None
    # Set by the overlay when it also saved a full-resolution capture for OCR.
    screen_full: bool = False
    cursor_x: Optional[int] = None  # mouse position in full-resolution capture pixels
    cursor_y: Optional[int] = None
    # Sent by the overlay when the user has been quiet for a while: 딥식이 speaks first.
    proactive: bool = False
    idle_min: int = 0


# Saved as the "user" side of a turn 딥식이 started, so history keeps alternating
# user/assistant for the chat template. Hidden from the chat history display.
PROACTIVE_MARK = "(딥식이가 먼저 말을 걸었다)"


_PROACTIVE_TOPICS = [
    "지금 시간대나 요일에 어울리는 한마디",
    "주인님이 하는 게임(명조, 엔드필드, 발로란트) 얘기",
    "최근 대화에서 이어갈 만한 얘기",
    "그래픽카드 방에 얹혀사는 네 요즘 근황",
    "물 마시기나 스트레칭 같은 가벼운 챙김",
    "갑자기 떠오른 쓸데없지만 귀여운 생각",
]


def _proactive_prompt(idle_min: int) -> str:
    """Instruction for a turn 딥식이 starts. The minute count is left out on purpose: with it the
    model kept saying "벌써 이십오 분이나 지났어요" (and got 40 minutes wrong as "한 시간")."""
    import random

    topic = random.choice(_PROACTIVE_TOPICS)
    return (
        "(주인님이 한동안 말이 없다. 네가 먼저 혼잣말하듯 가볍게 말을 건다. "
        f"이번 화제: {topic}. 한두 문장으로 짧게. 자리를 비웠다고 탓하거나 몇 분 지났는지 "
        "말하지 말고, 방금 한 얘기를 되풀이하지 않는다. 도구 태그는 쓰지 않는다.)"
    )


class MemoryRequest(BaseModel):
    fact: str


class TtsPreviewRequest(BaseModel):
    voice: str = "F1"
    engine: str = "supertonic"
    speed: float = 1.08
    text: str = "안녕! 이 목소리 어때? 나랑 잘 어울리는 것 같아?"


@app.get("/health")
async def health():
    cfg = _load_settings()
    return {
        "status": "ok",
        "app": "deepsiki",
        "stt_loaded": _stt_recognizer is not None,
        "supertonic_loaded": _supertonic_tts is not None,
        "tts_engine": cfg.get("tts_engine", "supertonic"),
    }


@app.post("/api/tts/preview")
async def tts_preview(req: TtsPreviewRequest):
    cfg = _load_settings()
    preview_cfg = dict(cfg)
    preview_cfg["tts_enabled"] = True
    preview_cfg["tts_engine"] = req.engine or "supertonic"
    preview_cfg["supertonic_voice"] = req.voice or "F1"
    preview_cfg["supertonic_speed"] = req.speed or 1.08
    if preview_cfg["tts_engine"] == "sovits":
        preview_cfg["sovits_voice"] = req.voice
    t0 = time.perf_counter()
    audio_bytes, mime = await _synthesize_audio(req.text.strip(), preview_cfg, "happy")
    if not audio_bytes:
        raise HTTPException(status_code=500, detail="TTS synthesis returned empty audio")
    return {
        "audio_b64": base64.b64encode(audio_bytes).decode("ascii"),
        "audio_mime": mime,
        "tts_ms": round((time.perf_counter() - t0) * 1000),
    }


_proactive_clients: set[asyncio.Queue] = set()


async def _broadcast_proactive(event: dict[str, Any]) -> None:
    dead = []
    for q in list(_proactive_clients):
        try:
            q.put_nowait(event)
        except Exception:
            dead.append(q)
    for q in dead:
        _proactive_clients.discard(q)


async def _speak_proactive(
    text: str,
    emotion: str = "excited",
    action: str = "bounce",
    event_type: str = "reminder",
) -> None:
    cfg = _load_settings()
    audio_b64, audio_mime = "", "audio/wav"
    try:
        audio_bytes, audio_mime = await _synthesize_audio(text, cfg, emotion)
        if audio_bytes:
            audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
    except Exception as exc:
        print(f"[deepsiki/proactive] TTS warning: {exc}")
    _save_message("assistant", text, emotion)
    await _broadcast_proactive(
        {
            "type": event_type,
            "text": text,
            "emotion": emotion,
            "action": action,
            "audio_b64": audio_b64,
            "audio_mime": audio_mime,
        }
    )


def _schedule_timer(seconds: int, label: str) -> None:
    async def _run_timer() -> None:
        await asyncio.sleep(max(1, int(seconds)))
        text = f"주인님! 아까 맞춰둔 {label} 시간 다 됐어요, 잊지 말고 확인하세요!"
        await _speak_proactive(text, emotion="excited", action="bounce", event_type="reminder")

    asyncio.create_task(_run_timer())


class MonitorWatchRequest(BaseModel):
    kind: str = "process"  # "process" | "log"
    target: str = ""


@app.get("/api/monitor/status")
async def get_monitor_status():
    gpu, ram, ports, watches = await asyncio.gather(
        asyncio.to_thread(monitor_agent.get_gpu_stats),
        asyncio.to_thread(monitor_agent.get_ram_stats),
        asyncio.to_thread(monitor_agent.get_listening_ports),
        asyncio.to_thread(_monitor_agent.get_status_dict),
    )
    return {
        "gpu": gpu,
        "ram": ram,
        "ports": ports[:12],
        "watches": watches,
    }


@app.post("/api/monitor/watch")
async def start_monitor_watch(req: MonitorWatchRequest):
    kind = (req.kind or "process").strip().lower()
    if kind == "log":
        msg = await asyncio.to_thread(_monitor_agent.watch_log, req.target or "auto")
    else:
        msg = await asyncio.to_thread(_monitor_agent.watch_process, req.target)
    return {"ok": True, "message": msg, "watches": _monitor_agent.get_status_dict()}


@app.post("/api/monitor/stop")
async def stop_monitor_watch(req: MonitorWatchRequest):
    msg = await asyncio.to_thread(_monitor_agent.stop_watch, req.target)
    return {"ok": True, "message": msg, "watches": _monitor_agent.get_status_dict()}


@app.get("/api/events")
async def proactive_events():
    """Server-Sent Events stream for proactive timers/reminders."""
    q: asyncio.Queue = asyncio.Queue(maxsize=20)
    _proactive_clients.add(q)

    async def gen():
        try:
            yield ": connected\n\n"
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=25.0)
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            _proactive_clients.discard(q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/voices")
async def list_voices():
    return {"voices": _sovits_voices(), "current": _sovits_voice_id(_load_settings())}


@app.post("/api/voices/upload")
async def upload_voice(file: UploadFile = File(...)):
    """Make a GPT-SoVITS voice from any recording: trim to 3-9.5s, transcribe, select it."""
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="빈 파일이에요")
    try:
        x = await asyncio.to_thread(_prepare_sovits_ref, raw)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"소리를 읽지 못했어요: {exc}") from exc
    x16 = np.interp(np.arange(0, len(x), SOVITS_REF_SR / 16000), np.arange(len(x)), x).astype(np.float32)
    text = (await asyncio.to_thread(_transcribe_sync, _wav_bytes(x16, 16000))).strip()
    if not text:
        raise HTTPException(status_code=400, detail="말소리를 알아듣지 못했어요. 말이 또렷한 부분으로 올려 주세요")
    vid = f"u{int(time.time())}"
    SOVITS_REF_DIR.mkdir(parents=True, exist_ok=True)
    (SOVITS_REF_DIR / f"{vid}.wav").write_bytes(_wav_bytes(x, SOVITS_REF_SR))
    (SOVITS_REF_DIR / f"{vid}.txt").write_text(text + "\n", encoding="utf-8")
    idx = _sovits_index()
    label = Path(file.filename or "").stem[:30] or "내 목소리"
    idx[vid] = {"label": label}
    (SOVITS_REF_DIR / "voices.json").write_text(json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8")
    _save_settings({"sovits_voice": vid})
    return {"id": vid, "label": label, "text": text, "seconds": round(len(x) / SOVITS_REF_SR, 1)}


class VoiceTextRequest(BaseModel):
    text: str


@app.post("/api/voices/{vid}/text")
async def set_voice_text(vid: str, req: VoiceTextRequest):
    """Fix the transcript of a voice (it must match the clip exactly)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", vid) or not (SOVITS_REF_DIR / f"{vid}.wav").exists():
        raise HTTPException(status_code=404, detail="no such voice")
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="empty text")
    # GPT-SoVITS caches the reference by path; a changed transcript needs a fresh path.
    new = f"u{int(time.time())}"
    (SOVITS_REF_DIR / f"{new}.wav").write_bytes((SOVITS_REF_DIR / f"{vid}.wav").read_bytes())
    (SOVITS_REF_DIR / f"{new}.txt").write_text(text + "\n", encoding="utf-8")
    idx = _sovits_index()
    idx[new] = idx.pop(vid, {"label": vid})
    (SOVITS_REF_DIR / "voices.json").write_text(json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8")
    for ext in ("wav", "txt"):
        (SOVITS_REF_DIR / f"{vid}.{ext}").unlink(missing_ok=True)
    if _load_settings().get("sovits_voice") == vid:
        _save_settings({"sovits_voice": new})
    return {"id": new, "text": text}


@app.get("/api/settings")
async def get_settings():
    return _load_settings()


@app.post("/api/settings")
async def update_settings(payload: dict[str, Any]):
    return _save_settings(payload)


@app.get("/api/history")
async def get_history():
    return {"messages": _get_recent_messages(30), "memories": _get_memories(30)}


@app.delete("/api/history")
async def clear_history():
    _clear_history()
    return {"ok": True}


@app.post("/api/memory")
async def add_memory(req: MemoryRequest):
    _add_memory(req.fact)
    return {"ok": True, "memories": _get_memories(30)}


@app.delete("/api/memory/{mem_id}")
async def delete_memory(mem_id: int):
    _delete_memory(mem_id)
    return {"ok": True, "memories": _get_memories(30)}


@app.post("/api/stt")
async def stt_transcribe(file: UploadFile = File(...)):
    raw = await file.read()
    if not raw:
        return JSONResponse({"text": ""})
    t0 = time.perf_counter()
    try:
        text = await asyncio.to_thread(_transcribe_sync, raw)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"STT error: {exc}") from exc
    return JSONResponse({"text": text, "elapsed_ms": round((time.perf_counter() - t0) * 1000)})


# ---------------------------------------------------------------------------
# Active window detection (Windows, ctypes only): gives the vision model a text anchor
# such as "YouTube - Chrome" and lets the overlay notice app switches for free.
# ---------------------------------------------------------------------------
_SKIP_WINDOW_CLASSES = {
    "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW",
    "NotifyIconOverflowWindow", "Windows.UI.Core.CoreWindow", "TopLevelWindowForOverflowXamlIsland",
}


def _get_active_window_info() -> Optional[dict[str, str]]:
    """Topmost real app window the user is looking at, skipping our own overlay and the shell."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        dwmapi = ctypes.WinDLL("dwmapi")
        user32.GetTopWindow.restype = wintypes.HWND
        user32.GetTopWindow.argtypes = [wintypes.HWND]
        user32.GetWindow.restype = wintypes.HWND
        user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]

        def text_of(hwnd) -> str:
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return ""
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            return buf.value.strip()

        def class_of(hwnd) -> str:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, buf, 256)
            return buf.value

        def exe_of(hwnd) -> str:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            hproc = kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
            if not hproc:
                return ""
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(1024)
                if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                    return buf.value
                return ""
            finally:
                kernel32.CloseHandle(hproc)

        hwnd = user32.GetTopWindow(None)
        for _ in range(600):
            if not hwnd:
                break
            if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
                cloaked = wintypes.DWORD(0)
                dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
                rect = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                big_enough = (rect.right - rect.left) >= 300 and (rect.bottom - rect.top) >= 200
                title = text_of(hwnd)
                if not cloaked.value and big_enough and title and class_of(hwnd) not in _SKIP_WINDOW_CLASSES:
                    exe_path = exe_of(hwnd)
                    if "desktop_overlay" not in exe_path.lower():
                        return {"title": title[:160], "process": Path(exe_path).name if exe_path else ""}
            hwnd = user32.GetWindow(hwnd, 2)  # GW_HWNDNEXT
    except Exception as exc:
        print(f"[deepsiki] active window lookup failed: {exc}")
    return None


def _screen_note() -> str:
    info = _get_active_window_info()
    if not info:
        return ""
    return f"{info['title']} ({info['process']})" if info["process"] else info["title"]


# ---------------------------------------------------------------------------
# Screen OCR (Windows built-in OCR via a long-lived PowerShell worker, CPU only)
# The 4B vision model reads only ~5 of 12 video titles from a 1280px screenshot; OCR on the
# full-resolution capture reads them all in ~0.25s, so the exact on-screen text goes into the
# prompt next to the image and the image is left for scenes, colours and layout.
# ---------------------------------------------------------------------------
OCR_WORKER_SCRIPT = Path(__file__).resolve().parent / "ocr_worker.ps1"
SCREEN_FULL_PATH = DATA_DIR / "last_screen_full.png"  # written by the overlay on each screen look
OCR_MAX_CHARS = 300  # every extra prompt token delays the first word (~8ms/token on 26B, ~3ms on E4B)
# With this much readable text the screenshot itself is skipped: the image costs 3-9s of
# vision encoding + prefill, while the words already say what is on screen.
OCR_TEXT_ONLY_MIN_CHARS = 150
OCR_NEAR_CURSOR_PX = 320


class _OcrWorker:
    def __init__(self) -> None:
        self._proc: Optional[Any] = None
        self._lines: Any = None
        self._lock = threading.Lock()

    def _start(self) -> None:
        import queue
        import subprocess

        self._proc = subprocess.Popen(
            [
                "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-File", str(OCR_WORKER_SCRIPT),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._lines = queue.Queue()
        proc, lines = self._proc, self._lines

        def pump() -> None:
            for raw in iter(proc.stdout.readline, b""):
                lines.put(raw.decode("utf-8", "ignore").lstrip("﻿").rstrip("\r\n"))
            lines.put(None)

        threading.Thread(target=pump, daemon=True).start()
        if self._next_line(20.0) != "<<READY>>":
            raise RuntimeError("OCR worker did not start")

    def _next_line(self, timeout: float) -> Optional[str]:
        return self._lines.get(timeout=timeout)

    def _stop(self) -> None:
        if self._proc is not None:
            try:
                self._proc.kill()
            except Exception:
                pass
        self._proc = None

    def recognize(self, image_path: Path, timeout: float = 6.0) -> list[tuple[int, int, int, int, str]]:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._start()
            try:
                self._proc.stdin.write((str(image_path) + "\n").encode("utf-8"))
                self._proc.stdin.flush()
                out: list[tuple[int, int, int, int, str]] = []
                deadline = time.monotonic() + timeout
                while True:
                    line = self._next_line(max(0.1, deadline - time.monotonic()))
                    if line is None:
                        raise RuntimeError("OCR worker exited")
                    if line == "<<END>>":
                        return out
                    if line.startswith("<<ERR>>"):
                        raise RuntimeError(line)
                    parts = line.split("\t", 4)
                    if len(parts) == 5:
                        x, y, w, h = (int(float(v)) for v in parts[:4])
                        out.append((x, y, w, h, parts[4].strip()))
            except Exception:
                self._stop()  # next call starts a fresh worker
                raise


_ocr_worker = _OcrWorker()


def _format_ocr(
    lines: list[tuple[int, int, int, int, str]], cursor: Optional[tuple[int, int]]
) -> tuple[str, list[str], int]:
    """(prompt text, words next to the mouse, characters of screen text kept)."""
    lines = [ln for ln in lines if len(ln[4]) >= 2]
    if not lines:
        return "", [], 0
    heights = sorted(ln[3] for ln in lines)
    row_h = max(10, heights[len(heights) // 2])

    # Reading order with grid rows kept together: "제목A | 제목B | 제목C"
    rows: dict[int, list[tuple[int, int, int, int, str]]] = {}
    for ln in sorted(lines, key=lambda ln: ln[1]):
        rows.setdefault(round(ln[1] / row_h), []).append(ln)
    body: list[str] = []
    used = 0
    for key in sorted(rows):
        text = " | ".join(ln[4] for ln in sorted(rows[key], key=lambda ln: ln[0]))
        if used + len(text) > OCR_MAX_CHARS:
            body.append("…")
            break
        body.append(text)
        used += len(text) + 1

    near: list[str] = []
    if cursor:
        cx, cy = cursor

        def dist(ln: tuple[int, int, int, int, str]) -> float:
            x, y, w, h, _ = ln
            dx = max(x - cx, 0, cx - (x + w))
            dy = max(y - cy, 0, cy - (y + h))
            if y > cy:
                dy *= 0.7  # captions usually sit under the thing being pointed at (thumbnails)
            return (dx * dx + dy * dy) ** 0.5

        near = [ln[4] for ln in sorted(lines, key=dist) if dist(ln) <= OCR_NEAR_CURSOR_PX][:2]

    # No separate "mouse is next to X" hint here: the model read it out loud ("마우스 옆에 적힌
    # 글자 보였어요?"). When the user says "이거/여기", _screen_context writes the pointed-at
    # words into their sentence instead.
    text = "[화면 글자 인식 결과 (위에서 아래, 같은 줄은 | 로 구분)]\n" + "\n".join(body)
    return text, near, used


_last_ocr_lines: list[tuple[int, int, int, int, str]] = []


def _screen_ocr_text(cursor: Optional[tuple[int, int]]) -> tuple[str, list[str], int]:
    global _last_ocr_lines
    try:
        if not SCREEN_FULL_PATH.exists() or time.time() - SCREEN_FULL_PATH.stat().st_mtime > 20:
            return "", [], 0  # no fresh full-resolution capture for this request
        t = time.perf_counter()
        lines = _ocr_worker.recognize(SCREEN_FULL_PATH)
        _last_ocr_lines = lines
        text, near, chars = _format_ocr(lines, cursor)
        print(f"[deepsiki] OCR {len(lines)} lines in {round((time.perf_counter() - t) * 1000)}ms")
        return text, near, chars
    except Exception as exc:
        print(f"[deepsiki] OCR skipped: {exc}")
        return "", [], 0


@app.get("/api/screen/active")
async def screen_active():
    info = await asyncio.to_thread(_get_active_window_info)
    return info or {"title": "", "process": ""}


_DEICTIC_RE = re.compile(r"(이거|이건|이게|이걸|여기|저거|저건|저게|얘|이 영상|이 사진|이 글)")


async def _screen_context(
    req: "ChatRequest", user_msg: str
) -> tuple[str, str, str, Optional[str]]:
    """(active window title, OCR text, message for the prompt, image to send) for a screen look.

    The image is dropped when OCR already read enough text (OCR_TEXT_ONLY_MIN_CHARS).

    When the user says "이거/여기", the text right next to the mouse is written into their
    sentence itself ("이거('아이유 밤편지') 뭐야?"): the 4B model ignores a separate hint and
    picks whatever matches its own persona instead. History keeps the original words.
    """
    if not req.image_b64:
        return "", "", user_msg, None
    cursor = (
        (req.cursor_x, req.cursor_y)
        if req.cursor_x is not None and req.cursor_y is not None
        else None
    )
    note_task = asyncio.to_thread(_screen_note)
    ocr_task = (
        asyncio.to_thread(_screen_ocr_text, cursor)
        if req.screen_full
        else asyncio.sleep(0, ("", [], 0))
    )
    note, (ocr_text, near, ocr_chars) = await asyncio.gather(note_task, ocr_task)
    prompt_msg = user_msg
    m = _DEICTIC_RE.search(user_msg)
    if m and near:
        prompt_msg = f"{user_msg[: m.end()]}('{near[0][:60]}'){user_msg[m.end():]}"
    image = None if ocr_chars >= OCR_TEXT_ONLY_MIN_CHARS else req.image_b64
    print(f"[deepsiki] screen look: ocr {ocr_chars} chars, image {'sent' if image else 'skipped'}")
    return note, ocr_text, prompt_msg, image


# Local Qwen4 (Heretic, IQ4) drifts into Chinese (and sometimes Japanese kana) mid-sentence,
# worse at high temperature. Qwen's non-thinking sampling plus a grammar that cannot emit Han
# characters or kana (Korean replies never need them) stops it at the source. Measured
# 2026-12-10, 8 everyday prompts: Chinese in 3/8 replies -> 0/8. llama-server only.
LOCAL_NO_HAN_GRAMMAR = (
    r"root ::= [^\u3040-\u30FF\u31F0-\u31FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF\uFF66-\uFF9F]*"
)


# llama-server slot of the voice chat; agent mode uses slot 1 (start_deepsiki.ps1 runs two on
# Qwen4), so each keeps its own cached prompt
VOICE_SLOT = 0


def _apply_local_sampling(payload: dict[str, Any]) -> None:
    # temperature 0.6 + presence penalty 0.1: the same defaults the launcher gives llama-server
    # (a per-request value would override the server's)
    payload["temperature"] = min(float(payload.get("temperature") or 0.6), 0.6)
    payload.update(top_p=0.8, top_k=20, min_p=0.0, presence_penalty=0.1,
                   grammar=LOCAL_NO_HAN_GRAMMAR, id_slot=VOICE_SLOT)


def _is_local_llm(cfg: dict[str, Any]) -> bool:
    return not (cfg.get("llm_mode") == "api" and cfg.get("api_llm_key"))


def _apply_api_reasoning(cfg: dict[str, Any], payload: dict[str, Any]) -> None:
    """API mode: reasoning effort, plus room for the hidden reasoning in max_tokens.

    "off" disables thinking entirely. Reasoning tokens count toward max_tokens on DeepSeek, so
    the spoken-reply budget gets extra headroom; otherwise long reasoning could cut the reply.
    """
    effort = str(cfg.get("api_reasoning_effort") or "low").lower()
    if effort == "off":
        payload["thinking"] = {"type": "disabled"}
        return
    payload["reasoning_effort"] = effort
    payload["max_tokens"] = int(payload.get("max_tokens") or 110) + {"low": 400, "high": 1500}.get(effort, 4000)


_prewarm_task: Optional[asyncio.Task] = None


async def _prewarm_next_turn(cfg: dict[str, Any]) -> None:
    """Process system prompt + history (as the next turn will send it) while the user talks.

    Most turns this costs well under a second (only the last reply is new). It matters when the
    prefix changed: a new [MEM] memory rewrites the system prompt and the history window jumps
    every few turns. On the 26B model that re-processing takes ~15-20s, which otherwise lands on
    the user's next question; measured: next turn 1.5s instead of ~19s after a prewarm.
    """
    try:
        endpoint, headers, payload = _build_llm_request(cfg, "", time_note="")
        payload["messages"] = payload["messages"][:-1]  # prefix only: system + history
        payload["max_tokens"] = 1
        timeout = aiohttp.ClientTimeout(total=120)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(endpoint, json=payload, headers=headers) as resp:
                data = await resp.json()
        t = data.get("timings") or {}
        print(
            f"[deepsiki] prewarm: {t.get('prompt_n')} new tokens "
            f"in {round(t.get('prompt_ms') or 0)}ms (cached {t.get('cache_n')})"
        )
    except Exception as exc:
        print(f"[deepsiki] prewarm skipped: {exc}")


def _schedule_prewarm(cfg: dict[str, Any]) -> None:
    global _prewarm_task
    if not _is_local_llm(cfg) or (_prewarm_task and not _prewarm_task.done()):
        return
    _prewarm_task = asyncio.create_task(_prewarm_next_turn(cfg))


def _history_user_text(user_msg: str, has_image: bool, screen_note: str) -> str:
    """What gets stored in history for a turn: images are dropped, so keep a text trace of
    what was on screen so follow-ups like "아까 그거 뭐였지?" still have context."""
    if not has_image:
        return user_msg
    return f"{user_msg} (화면 보여줌: {screen_note})" if screen_note else f"{user_msg} (화면 보여줌)"


_WEEKDAYS_KO = "월화수목금토일"


def _time_note(now: Optional[time.struct_time] = None) -> str:
    """Current local time for the persona's time-aware reactions ("늦었으니 자요").

    The same stamp is saved with the user's words in history: if the live turn carried it but
    history did not, every next turn would diverge there and llama-server would re-process the
    previous exchange (~1.4s on the 26B model). /api/history strips it for display.
    """
    t = now or time.localtime()
    h = t.tm_hour
    part = (
        "새벽" if h < 5 else "아침" if h < 9 else "오전" if h < 12 else "점심" if h < 14
        else "오후" if h < 18 else "저녁" if h < 21 else "밤"
    )
    h12 = h % 12 or 12
    return (
        f"[지금: {t.tm_year}년 {t.tm_mon}월 {t.tm_mday}일 {_WEEKDAYS_KO[t.tm_wday]}요일 {part} {h12}시 {t.tm_min}분"
        f" · {TURN_HINT}]"
    )


# Speech-habit reminder carried in every turn's stamp. The 26B model ignores these habits when
# they only live in the system prompt, but follows them right next to the user's words. Tested
# over 10-turn conversations: replies with "?" 7 -> 3-4 of 10, ending in a question 3 -> 1,
# "진짜" 4-6 -> 1. It is saved in history with the stamp, so the prompt cache is unaffected.
TURN_HINT = "되묻거나 '네, 주인님'으로 시작하지 말고 내 반응으로 시작해 평서문으로 끝내기, 진짜는 빼고"


_browser_agent = browser_agent.BrowserAgentManager(DATA_DIR / "browser_profile")
_monitor_agent = monitor_agent.TerminalMonitorManager(WORKSPACE_DIR, DATA_DIR)


@app.on_event("shutdown")
async def _on_shutdown() -> None:
    await _monitor_agent.stop()
    await _browser_agent.close()


async def _call_llm_oneshot(
    cfg: dict[str, Any], messages: list[dict[str, str]], max_tokens: int = 160
) -> str:
    if _is_local_llm(cfg):
        base_url = str(cfg.get("local_llm_url") or "http://127.0.0.1:8080/v1").rstrip("/")
        model_id = str(cfg.get("local_llm_model") or "Qwen4-35B-A3B-Heretic-v2-IQ4_XS")
        api_key = "local-no-key"
    else:
        base_url = str(cfg.get("api_llm_url") or "https://api.deepseek.com/v1").rstrip("/")
        model_id = str(cfg.get("api_llm_model") or "deepseek-flash")
        api_key = str(cfg.get("api_llm_key") or "")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": model_id,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.2,
    }
    if _is_local_llm(cfg):
        payload["grammar"] = LOCAL_NO_HAN_GRAMMAR
        payload["id_slot"] = VOICE_SLOT
    else:
        _apply_api_reasoning(cfg, payload)
    try:
        timeout = aiohttp.ClientTimeout(total=35)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(f"{base_url}/chat/completions", json=payload, headers=headers) as r:
                if r.status != 200:
                    return ""
                data = await r.json()
                return (data.get("choices", [{}])[0].get("message", {}).get("content") or "").strip()
    except Exception as exc:
        print(f"[deepsiki/browser] LLM step error: {exc}")
        return ""


# The user's everyday Brave profile, copied out of the default folder because Brave 158
# (Chromium 136+) ignores --remote-debugging-port on the default profile. The taskbar shortcut
# and start_deepsiki.ps1 start Brave with this folder and port 9222, so 딥식이 drives the same
# window, logins and ad-block the user browses with.
USER_BRAVE_DATA_DIR = r"C:\Users\melky\BraveDeepsiki"
USER_BRAVE_CDP = "http://127.0.0.1:9222"


def _user_brave_args() -> list[str]:
    if Path(USER_BRAVE_DATA_DIR).is_dir():
        return [f"--user-data-dir={USER_BRAVE_DATA_DIR}", "--remote-debugging-port=9222"]
    return []


def _user_brave_cdp_up() -> bool:
    try:
        import urllib.request

        urllib.request.urlopen(f"{USER_BRAVE_CDP}/json/version", timeout=1).read()
        return True
    except Exception:
        return False


async def _ensure_user_brave() -> bool:
    """Start the user's Brave with remote control on if needed; True once 9222 answers."""
    if await asyncio.to_thread(_user_brave_cdp_up):
        return True
    exe = browser_agent.find_browser_executable()
    if not exe or not _user_brave_args():
        return False
    import subprocess

    subprocess.Popen([exe, *_user_brave_args()], close_fds=True)
    for _ in range(40):
        await asyncio.sleep(0.25)
        if await asyncio.to_thread(_user_brave_cdp_up):
            return True
    return False


def _open_in_user_browser(url: str) -> str:
    """Open a URL as a new tab in the user's own Brave (their profile, logins and ad-block)."""
    exe = browser_agent.find_browser_executable()
    if exe:
        import subprocess

        subprocess.Popen([exe, *_user_brave_args(), url], close_fds=True)
    elif os.name == "nt":
        os.startfile(url)
    else:
        return f"브라우저를 찾지 못해 {url}을 열지 못했습니다."
    return f"주인님 브라우저에서 {url} 페이지를 열었습니다."


async def _report_agent_result(task: str, answer: str, error: str) -> None:
    """A job the voice chat handed to agent mode ended: say the result in a few sentences."""
    cfg = _load_settings()
    if not answer.strip():
        why = f" ({error[:80]})" if error else ""
        await _speak_proactive(f"주인님, 맡기신 '{task[:40]}' 일은 에이전트가 끝내지 못했어요{why}.",
                               emotion="sad", action="tilt", event_type="reminder")
        return
    text = await _call_llm_oneshot(cfg, [
        {"role": "system", "content": (
            "너는 딥식이다. 주인님이 에이전트에게 맡긴 일의 결과를 말로 전한다. 존댓말로 핵심만 "
            "2~3문장. 마크다운·목록·링크·이모지 없이 소리 내어 읽기 좋은 문장으로. 결과에 없는 "
            "내용은 지어내지 않는다. 한국어만 쓴다.")},
        {"role": "user", "content": f"맡긴 일: {task}\n\n에이전트 결과:\n{answer[:3500]}"},
    ], max_tokens=220)
    text = tools_agent.strip_tool_calls(text or "").strip()
    if not text:
        text = f"주인님, 맡기신 '{task[:40]}' 일이 끝났어요. 에이전트 창에 정리해 뒀어요."
    elif "에이전트 창" not in text:
        text += " 자세한 건 에이전트 창에 남겨 뒀어요."
    await _speak_proactive(text, emotion="excited", action="nod", event_type="reminder")


async def _execute_llm_tool(
    name: str, arg: str, cfg: dict[str, Any], has_fresh_ocr: bool
) -> str:
    """Execute a tool autonomously chosen by 딥식이 ([TOOL:name|arg])."""
    n = name.strip().lower()
    a = arg.strip()
    print(f"[deepsiki/tool-call] 딥식이 자율 호출: {n}({a!r})")

    if n == "web_search":
        if not bool(cfg.get("web_search_enabled", True)):
            return "웹 검색 설정이 꺼져 있습니다."
        res = await asyncio.to_thread(tools_agent.web_search_sync, a, 4)
        return res or f"'{a}'에 대한 검색 결과를 찾지 못했습니다."

    # agent mode's tools, borrowed by the voice chat
    if n in ("news_search", "fetch_url"):
        if n == "news_search" and not bool(cfg.get("web_search_enabled", True)):
            return "웹 검색 설정이 꺼져 있습니다."
        res = await agent_mode.run_tool_for_voice(n, a, cfg)
        return compact_tool_result(res, 2500, n)

    if n == "agent":
        return await agent_mode.start_for_voice(a, _report_agent_result)

    if n in ("youtube_play", "browser_read", "browser_goal"):
        if not bool(cfg.get("browser_agent_enabled", True)):
            return "브라우저 에이전트 설정이 꺼져 있습니다."
        if n == "youtube_play" and a:
            global _last_youtube_query
            _last_youtube_query = a
            found = await browser_agent._fetch_first_youtube_video(a)
            if found:
                watch_url, vid_title = found
                await asyncio.to_thread(_open_in_user_browser, watch_url)
                return f"주인님 브라우저에서 유튜브 '{a}' 첫 번째 영상 '{vid_title}'을 틀었습니다."
            search_url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(a)
            await asyncio.to_thread(_open_in_user_browser, search_url)
            return f"주인님 브라우저에서 유튜브 '{a}' 검색 결과를 열었습니다."
        mode = str(cfg.get("browser_agent_mode") or "dedicated").lower()
        cdp_url = str(cfg.get("browser_cdp_url") or "http://127.0.0.1:9222").strip()
        if mode == "clean" and n == "browser_goal" and browser_agent._is_safe_http_url(a):
            # agent page's clean-Chrome switch: addresses open there, not in the user's Brave
            return await asyncio.wait_for(_browser_agent.open_url(a, mode=mode, cdp_url=cdp_url), timeout=40.0)
        # A plain address opens in the user's own Brave.
        if n == "browser_goal" and browser_agent._is_safe_http_url(a):
            return await asyncio.to_thread(_open_in_user_browser, a)
        if mode not in ("cdp", "clean") and await _ensure_user_brave():
            # Clicks and page reading go to the user's own Brave when it can be driven.
            mode, cdp_url = "cdp", USER_BRAVE_CDP
        goal = (
            f"유튜브에서 {a} 틀어줘"
            if n == "youtube_play"
            else ("지금 페이지 요약해줘" if n == "browser_read" else a)
        )
        try:
            return await asyncio.wait_for(
                _browser_agent.run_goal(
                    goal,
                    mode=mode,
                    cdp_url=cdp_url,
                    llm_call=lambda msgs: _call_llm_oneshot(cfg, msgs, max_tokens=110),
                    max_steps=6,
                ),
                timeout=45.0,
            )
        except asyncio.TimeoutError:
            return "브라우저 작업 시간이 초과되었습니다."

    if n in ("devtools_console", "devtools_network", "devtools_dom", "devtools_eval",
             "devtools_storage", "devtools_sources", "devtools_perf",
             "devtools_security", "devtools_websocket", "devtools_replay", "devtools_element"):
        # DevTools on the page the browser agent works on (agent mode); eval runs JS
        if not bool(cfg.get("browser_agent_enabled", True)):
            return "브라우저 에이전트 설정이 꺼져 있습니다."
        mode = str(cfg.get("browser_agent_mode") or "dedicated").lower()
        cdp_url = str(cfg.get("browser_cdp_url") or "http://127.0.0.1:9222").strip()
        if mode not in ("cdp", "clean") and await _ensure_user_brave():
            mode, cdp_url = "cdp", USER_BRAVE_CDP
        try:
            return await asyncio.wait_for(
                _browser_agent.devtools(n.split("_", 1)[1], a, mode=mode, cdp_url=cdp_url), timeout=40.0
            )
        except asyncio.TimeoutError:
            return "개발자 도구 조회 시간이 초과되었습니다."

    if n == "timer":
        parts = [p.strip() for p in a.split("|", 1)]
        try:
            secs = int(re.sub(r"[^\d]", "", parts[0]) or "60")
        except ValueError:
            secs = 60
        secs = max(1, min(12 * 3600, secs))
        label = parts[1] if len(parts) > 1 and parts[1] else "타이머"
        _schedule_timer(secs, label)
        return f"{secs}초 뒤 '{label}' 타이머를 설정했습니다."

    if n == "sys_status":
        if not bool(cfg.get("monitor_enabled", True)):
            return "시스템 모니터링 설정이 꺼져 있습니다."
        res = await asyncio.to_thread(monitor_agent.format_system_status, a or "all")
        if "llama-server" in res:
            res += " (llama-server.exe는 딥식이 자신이 돌아가는 프로그램이다)"
        return res

    if n == "terminal_watch":
        if not bool(cfg.get("monitor_enabled", True)):
            return "터미널 모니터링 설정이 꺼져 있습니다."
        return await asyncio.to_thread(_monitor_agent.handle_tool_command, a or "status")

    if n == "git_status":
        if not bool(cfg.get("monitor_enabled", True)):
            return "시스템·Git 모니터링 설정이 꺼져 있습니다."
        return await asyncio.to_thread(monitor_agent.get_git_status_summary, WORKSPACE_DIR)

    if not bool(cfg.get("pc_control_enabled", True)):
        return "PC·앱·클립보드 설정이 꺼져 있습니다."

    if n == "clipboard_read":
        return await asyncio.to_thread(tools_agent.read_clipboard_text, 1200)

    if n == "media":
        alias_map = {
            "up": "volume_up", "down": "volume_down", "mute": "volume_mute",
            "next": "next_track", "prev": "prev_track",
        }
        act = alias_map.get(a.lower(), a.lower())
        return await asyncio.to_thread(tools_agent.media_control, act)
    if n == "launch_app" and a.strip().lower() in _GENERIC_BROWSER_WORDS:
        # resolve_app_or_site("browser") web-searched the word and opened browser.samsung.com
        return await _execute_llm_tool("browser_goal", "https://www.google.com", cfg, has_fresh_ocr)
    if n == "launch_app":
        kind, info, url = await asyncio.to_thread(tools_agent.resolve_app_or_site, a)
        if kind == "url" and url:
            await asyncio.to_thread(_open_in_user_browser, url)
            return f"검색해서 찾은 '{info}'({url}) 페이지를 주인님 브라우저에서 열었습니다."
        return info

    return f"알 수 없는 도구: {n}"


_TOOL_HINT_RE = re.compile(
    r"(?:틀어|재생|유튜브|브라우저|페이지|사이트|검색|찾아|알아봐|날씨|뉴스|패치|주가|환율|"
    r"볼륨|소리|시끄|음소거|다음\s*곡|이전\s*곡|멈춰|켜\s*줘|켜줘|열어|실행|"
    r"클립보드|복사한|방금\s*복사|깃|git|커밋|브랜치|"
    r"gpu|vram|브이램|온도|cpu|램|ram|메모리|포트|리소스|사양|상태|"
    r"터미널|프로세스|로그|감시|지켜봐|모니터|빌드|에러\s*뜨|끝나면\s*알려|"
    r"타이머|알람|알려\s*줘)"
    ,
    re.IGNORECASE,
)


def _needs_tool_reminder(user_msg: str) -> bool:
    return bool(_TOOL_HINT_RE.search(user_msg))


async def _fallback_tool_if_missed(
    user_msg: str, cfg: dict[str, Any], has_fresh_ocr: bool
) -> Optional[tuple[str, str]]:
    """Safety net: if the LLM replied verbally ('바로 틀어드릴게요') without emitting [TOOL:...],
    catch clear explicit commands so the user is never left hanging."""
    if bool(cfg.get("browser_agent_enabled", True)) and browser_agent.is_browser_agent_request(user_msg):
        yt_q = browser_agent._extract_youtube_query(user_msg)
        if yt_q:
            res = await _execute_llm_tool("youtube_play", yt_q, cfg, has_fresh_ocr)
            return "youtube_play", res
        if browser_agent._PAGE_READ_RE.search(user_msg):
            res = await _execute_llm_tool("browser_read", "", cfg, has_fresh_ocr)
            return "browser_read", res
        res = await _execute_llm_tool("browser_goal", user_msg, cfg, has_fresh_ocr)
        return "browser_goal", res

    if bool(cfg.get("monitor_enabled", True)) and re.search(r"감시.*(?:중지|꺼|멈춰|그만|취소)", user_msg):
        res = await asyncio.to_thread(_monitor_agent.stop_watch, "")
        return "terminal_watch", res

    loop = asyncio.get_running_loop()
    pc_res = await asyncio.to_thread(
        tools_agent.detect_and_run_pc_action,
        user_msg,
        pc_control_enabled=bool(cfg.get("pc_control_enabled", True)),
        schedule_timer_cb=lambda secs, lbl: loop.call_soon_threadsafe(_schedule_timer, secs, lbl),
    )
    if pc_res:
        return "pc_action", pc_res
    return None


# ---------------------------------------------------------------------------
# Pre-run tools: questions about the live state of the PC or the world are answered from a tool
# run *before* the model speaks. Left to the model, the 26B answered "램 몇 퍼센트야" from an old
# number in the history and "작업 관리자 확인해 줘" with an invented process list (2 of 10
# command turns in testing). Running the tool first also saves the first LLM pass (~1-2s).
# ---------------------------------------------------------------------------
_last_youtube_query: str = ""

# Only real requests for a reading. Teasing like "너 램 엄청 많이 잡아먹잖아" or "램 값이 얼만 줄
# 알아?" re-ran the check every turn and the model repeated the same numbers 4 times in a row.
_ASK_RE = re.compile(
    r"(?:알려|확인|봐\s*줘|봐줘|보여|얼마나|몇\s*(?:퍼|%|기가|도|프로)|사용량|점유|체크|어느\s*정도)"
)
_NOT_STATUS_RE = re.compile(r"(?:값|가격|비싸|싸게|사야|살까|사고\s*싶|구매|얼만\s*줄)")
# "램" only as its own word: 인스타그램/프로그램/텔레그램 must not read as a RAM question.
_RAM_Q_RE = re.compile(r"(?:(?<![가-힣])램|(?<![a-z])ram(?![a-z])|메모리)", re.IGNORECASE)
_GPU_Q_RE = re.compile(r"(?:gpu|vram|브이램|그래픽\s*카드|글카|그래픽\s*메모리)", re.IGNORECASE)
_TEMP_Q_RE = re.compile(r"(?:온도|발열|뜨거)")
_CPU_Q_RE = re.compile(r"(?:cpu|씨피유|시피유)", re.IGNORECASE)
_PORT_Q_RE = re.compile(r"(?:(\d{2,5})\s*번?\s*포트|포트\s*(\d{2,5})|(\d{2,5})\s*번\s*포트)")
_PROCS_Q_RE = re.compile(
    r"(?:작업\s*관리자|무슨\s*(?:작업|프로그램|프로세스)|뭐(?:가)?\s*(?:돌아|실행|켜져)|"
    r"(?:돌아가|실행\s*중인|켜져\s*있는)\s*(?:거|것|프로그램|프로세스))"
)
_OPEN_VERB_RE = re.compile(r"(?:열어|켜\s*줘|켜줘|켜\s*줄래|켜줄래|실행해|실행시켜|띄워|틀어|재생해|들어가)")
_WEATHER_Q_RE = re.compile(r"날씨")
_WEATHER_ASK_RE = re.compile(r"(?:알려|어때|어떻|검색|찾아|확인|봐\s*줘|봐줘|몇\s*도|\?)")
_REPLAY_RE = re.compile(r"다시\s*(?:틀|재생|켜|들려)")
_GENERIC_BROWSER_WORDS = {
    "browser", "브라우저", "web", "웹", "인터넷", "brave", "브레이브", "chrome", "크롬", "",
}
# "브라우저에서 인스타그램 열어줄래?": the model picked launch_app|browser 2 of 3 times and the
# site never opened. The site name is resolved and opened here instead.
_BROWSER_OPEN_RE = re.compile(
    r"브라우저(?:에서|로|에|를|좀)?\s*(.*?)\s*(?:좀\s*|한번\s*)?"
    r"(?:열어|켜\s*줘|켜줘|켜\s*줄래|켜줄래|들어가|띄워|접속)"
)
_REPLAY_REF_RE = re.compile(r"(?:아까|방금|이전|전에|그거|그\s*(?:노래|곡|음악|영상))")


# Sites asked for by their Korean names. The web lookup missed 제미나이/깃허브 and
# resolve_app_or_site launches a local app when one matches (네이버 -> Whale), which is wrong when
# the user said "브라우저에서".
_KNOWN_SITES = {
    "네이버": "https://www.naver.com", "구글": "https://www.google.com",
    "유튜브": "https://www.youtube.com", "인스타": "https://www.instagram.com",
    "인스타그램": "https://www.instagram.com", "제미나이": "https://gemini.google.com",
    "재미나이": "https://gemini.google.com", "재미나": "https://gemini.google.com",
    "챗지피티": "https://chatgpt.com", "chatgpt": "https://chatgpt.com",
    "깃허브": "https://github.com", "github": "https://github.com",
    "트위터": "https://x.com", "엑스": "https://x.com", "페이스북": "https://www.facebook.com",
    "디스코드": "https://discord.com/app", "넷플릭스": "https://www.netflix.com",
    "치지직": "https://chzzk.naver.com", "나무위키": "https://namu.wiki",
    "구글 클래스룸": "https://classroom.google.com", "클래스룸": "https://classroom.google.com",
    "쿠팡": "https://www.coupang.com", "지메일": "https://mail.google.com",
}


def _site_url(name: str) -> str:
    """URL for a site name, without launching any local app."""
    key = re.sub(r"\s+", " ", name.strip().lower())
    if key in _KNOWN_SITES:
        return _KNOWN_SITES[key]
    if browser_agent._is_safe_http_url(key):
        return key
    if re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", key):
        return f"https://{key}"
    found = tools_agent.find_site_url_via_search(name)
    if found:
        return found[1]
    return f"https://www.google.com/search?q={urllib.parse.quote(name)}"


def _status_scope(msg: str) -> Optional[str]:
    """sys_status scope for a live hardware question, or None."""
    m = _PORT_Q_RE.search(msg)
    if m and not _OPEN_VERB_RE.search(msg):
        return f"port:{next(g for g in m.groups() if g)}"
    if not _ASK_RE.search(msg):
        return None
    # An open/browse command ("브라우저에서 인스타그램 열어줘") is never a status question.
    if (
        _OPEN_VERB_RE.search(msg)
        or _NOT_STATUS_RE.search(msg)
        or browser_agent.is_browser_agent_request(msg)
    ):
        return None
    if _PROCS_Q_RE.search(msg) and not _OPEN_VERB_RE.search(msg):
        return "ram"  # CPU/RAM plus the top memory users
    gpu = bool(_GPU_Q_RE.search(msg) or _TEMP_Q_RE.search(msg))
    ram = bool(_RAM_Q_RE.search(msg) or _CPU_Q_RE.search(msg))
    if gpu and ram:
        return "all"
    if gpu:
        return "gpu"
    if ram:
        return "ram"
    return None


def _last_played_query() -> str:
    """The last YouTube request: this run's last youtube_play, else the newest one in history."""
    if _last_youtube_query:
        return _last_youtube_query
    for m in _get_recent_messages(40)[::-1]:
        if m["role"] != "user" or _REPLAY_RE.search(m["content"]):
            continue
        q = browser_agent._extract_youtube_query(m["content"])
        if q:
            return q
    return ""


def _pretool_for(user_msg: str, cfg: dict[str, Any]) -> Optional[tuple[str, str]]:
    msg = user_msg.strip()
    m = _BROWSER_OPEN_RE.search(msg)
    if m and bool(cfg.get("browser_agent_enabled", True)) and not re.search(r"(?:검색해서|로그인|찾아서)", msg):
        site = re.sub(r"(?:^|\s)(?:좀|한번|창|에서|으로|로|을|를)(?=\s|$)", " ", m.group(1))
        site = re.sub(r"[?!.,]+", " ", site).strip()
        if not re.search(r"(?:다른|아무|네가|니가|알아서|원하는|재밌는|재미있는)", site):
            return "open_site", site
    if _REPLAY_RE.search(msg) and (
        _REPLAY_REF_RE.search(msg) or not browser_agent._extract_youtube_query(msg)
    ):
        q = _last_played_query()
        if q and bool(cfg.get("browser_agent_enabled", True)):
            return "youtube_play", q
    if bool(cfg.get("pc_control_enabled", True)) and re.search(
        r"(?:클립보드|방금\s*복사|복사한\s*(?:거|것|내용|글|코드|에러|텍스트|문장))", msg
    ):
        return "clipboard_read", ""
    if bool(cfg.get("monitor_enabled", True)) and re.search(
        r"(?:(?:깃|git)\s*(?:상태|status|브랜치|커밋|로그)|최근\s*커밋|수정된\s*파일)",
        msg,
        re.IGNORECASE,
    ):
        return "git_status", ""
    if bool(cfg.get("monitor_enabled", True)):
        scope = _status_scope(msg)
        if scope:
            return "sys_status", scope
    if (
        bool(cfg.get("web_search_enabled", True))
        and _WEATHER_Q_RE.search(msg)
        and _WEATHER_ASK_RE.search(msg)
    ):
        q = re.sub(r"(?:좀|한번|검색해\s*줘|찾아\s*줘|알려\s*줘|알려줄래|어때|확인해\s*줘)", " ", msg)
        return "web_search", re.sub(r"\s+", " ", re.sub(r"[?!.]+", " ", q)).strip()
    return None


async def _run_pretool(user_msg: str, cfg: dict[str, Any], has_fresh_ocr: bool) -> str:
    """Tool context for the first LLM pass ("" when the message needs no pre-run tool)."""
    pre = _pretool_for(user_msg, cfg)
    if not pre:
        return ""
    name, arg = pre
    try:
        if name == "open_site":
            if arg.lower() in _GENERIC_BROWSER_WORDS:
                res = await _execute_llm_tool("browser_goal", "https://www.google.com", cfg, has_fresh_ocr)
            else:
                url = await asyncio.to_thread(_site_url, arg)
                res = f"'{arg}' " + await _execute_llm_tool("browser_goal", url, cfg, has_fresh_ocr)
        else:
            res = await _execute_llm_tool(name, arg, cfg, has_fresh_ocr)
    except Exception as exc:
        res = f"실행 실패: {exc}"
    print(f"[deepsiki/pretool] {name}({arg!r}) -> {res[:120]}")
    return (
        f"[도구 실행 완료 ({name}): {res}]\n"
        "(도구는 이미 실행했으니 추가 도구 태그 없이 바로 [감정:행동] 대사로 자연스럽게 답해. "
        "수치나 내용은 이 결과에 있는 것만 말해.)"
    )


def _build_llm_request(
    cfg: dict[str, Any],
    user_msg: str,
    image_b64: Optional[str] = None,
    screen_note: str = "",
    ocr_text: str = "",
    tool_context: str = "",
    time_note: Optional[str] = None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Build an OpenAI-compatible chat request.

    Message order is chosen so llama-server's prompt cache can reuse as much as possible:
      1) static persona + rules + tool manual + long-term memories (static across turns!)
      2) history window whose start only moves every few turns (_get_history_window)
      3) current user turn: time stamp + words (+ optional tool results / screen text / image)
    """
    persona = str(cfg.get("persona_prompt") or DEFAULT_PERSONA_PROMPT).strip()
    system_prompt = SYSTEM_RULES_TEMPLATE.format(persona_prompt=persona)
    tool_manual = tools_agent.build_tool_prompt_block(
        web_search_enabled=bool(cfg.get("web_search_enabled", True)),
        pc_control_enabled=bool(cfg.get("pc_control_enabled", True)),
        browser_agent_enabled=bool(cfg.get("browser_agent_enabled", True)),
        monitor_enabled=bool(cfg.get("monitor_enabled", True)),
    )
    system_prompt += f"\n\n{tool_manual}"
    memories = _get_memories(10)
    if memories:
        mem_lines = "\n".join(f"- {m['fact']}" for m in memories)
        system_prompt += f"\n\n# 기억해둘 정보 (주인님에 대해 알게 된 것)\n{mem_lines}"
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    messages.extend(_get_history_window())

    tnote = _time_note() if time_note is None else time_note
    reminder = (
        "[도구 필요시 [TOOL:이름|인자]만 출력]\n"
        if (not tool_context and _needs_tool_reminder(user_msg))
        else ""
    )
    tool_block = f"{tool_context}\n" if tool_context else ""
    user_text = f"{tnote}\n{reminder}{tool_block}{user_msg}"
    if not image_b64 and ocr_text:
        # Text-only screen look: OCR read enough, so the screenshot was skipped for speed.
        anchor = f"맨 앞 창: {screen_note}. " if screen_note else ""
        messages.append(
            {
                "role": "user",
                "content": (
                    f"[사용자가 화면을 보여줌. {anchor}아래는 화면 글자 인식 결과야. 그림은 못 봤으니 "
                    f"색이나 모양은 지어내지 말고, 글자 중 하나만 콕 집어서 반응해.]\n"
                    f"{ocr_text}\n{user_text}"
                ),
            }
        )
    elif image_b64:
        anchor = f"맨 앞 창: {screen_note}. " if screen_note else ""
        ocr_block = f"{ocr_text}\n" if ocr_text else ""
        user_text = (
            f"[사용자 화면 이미지 첨부. {anchor}글자는 아래 인식 결과를 정확한 것으로 믿고, 이미지는 장면과 "
            f"분위기를 보는 데 써. 화면 전체를 설명하지 말고 하나만 콕 집어서 반응해. 안 보이는 건 지어내지 마.]\n"
            f"{ocr_block}{user_text}"
        )
        img_url = (
            image_b64 if image_b64.startswith("data:") else f"data:image/jpeg;base64,{image_b64}"
        )
        messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text},
                    {"type": "image_url", "image_url": {"url": img_url}},
                ],
            }
        )
    else:
        messages.append({"role": "user", "content": user_text})

    if _is_local_llm(cfg):
        base_url = str(cfg.get("local_llm_url") or "http://127.0.0.1:8080/v1").rstrip("/")
        model_id = str(cfg.get("local_llm_model") or "Qwen4-35B-A3B-Heretic-v2-IQ4_XS")
        api_key = "local-no-key"
    else:
        base_url = str(cfg.get("api_llm_url") or "https://api.deepseek.com/v1").rstrip("/")
        model_id = str(cfg.get("api_llm_model") or "deepseek-flash")
        api_key = str(cfg.get("api_llm_key") or "")

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload: dict[str, Any] = {
        "model": model_id,
        "messages": messages,
        "max_tokens": int(cfg.get("max_tokens") or 110),
        "temperature": float(cfg.get("temperature") or 0.72),
    }
    if _is_local_llm(cfg):
        payload["cache_prompt"] = True
        _apply_local_sampling(payload)
    else:
        _apply_api_reasoning(cfg, payload)
    return f"{base_url}/chat/completions", headers, payload


@app.post("/api/chat")
async def chat(req: ChatRequest):
    user_msg = req.message.strip()
    if not user_msg:
        raise HTTPException(status_code=400, detail="Empty message")

    cfg = _load_settings()
    t0 = time.perf_counter()
    screen_note, ocr_text, prompt_msg, image_b64 = await _screen_context(req, user_msg)
    tnote = _time_note()  # saved with the words below so the next turn's cache still matches
    pre_ctx = await _run_pretool(user_msg, cfg, bool(req.screen_full))
    endpoint, headers, payload = _build_llm_request(
        cfg, prompt_msg, image_b64, screen_note, ocr_text, pre_ctx, time_note=tnote
    )

    try:
        timeout = aiohttp.ClientTimeout(total=45)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(endpoint, json=payload, headers=headers) as resp:
                if resp.status != 200:
                    err_txt = await resp.text()
                    raise HTTPException(
                        status_code=502, detail=f"LLM HTTP {resp.status}: {err_txt[:200]}"
                    )
                data = await resp.json()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"LLM connection failed: {exc}") from exc

    raw_reply = (
        data.get("choices", [{}])[0].get("message", {}).get("content") or ""
    )
    tool_call = None if pre_ctx else tools_agent.parse_tool_call(raw_reply)
    if tool_call:
        tool_name, tool_arg = tool_call
        tool_res = await _execute_llm_tool(tool_name, tool_arg, cfg, bool(req.screen_full))
        tool_ctx = (
            f"[도구 실행 완료 ({tool_name}): {tool_res}]\n"
            "(도구는 이미 실행했으니 추가 도구 태그 없이 바로 [감정:행동] 대사로 자연스럽게 답해.)"
        )
        ep2, hd2, pl2 = _build_llm_request(
            cfg, prompt_msg, None, screen_note, ocr_text, tool_ctx, time_note=tnote
        )
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45)) as session:
            async with session.post(ep2, json=pl2, headers=hd2) as resp2:
                if resp2.status == 200:
                    data2 = await resp2.json()
                    raw_reply = data2.get("choices", [{}])[0].get("message", {}).get("content") or ""
    elif not pre_ctx:
        fb = await _fallback_tool_if_missed(user_msg, cfg, bool(req.screen_full))
        if fb:
            print(f"[deepsiki/tool-fallback] {fb[0]}: {fb[1][:120]}")
    raw_reply, mem_facts = tools_agent.extract_memory_tags(raw_reply)
    raw_reply = tools_agent.strip_tool_calls(raw_reply)
    for fact in mem_facts:
        _add_memory_dedup(fact)
    reply_text, emotion, action = _parse_reply(raw_reply)
    if not reply_text:
        reply_text = "응? 방금 잠깐 딴생각했어, 다시 말해줄래?"

    _save_message(
        "user", f"{tnote}\n{_history_user_text(user_msg, bool(req.image_b64), screen_note)}"
    )
    _save_message("assistant", reply_text, emotion)
    _schedule_prewarm(cfg)

    llm_ms = round((time.perf_counter() - t0) * 1000)

    # Synthesize TTS audio (Supertonic 3 CPU 44.1kHz WAV by default, VRAM 0GB)
    t_tts = time.perf_counter()
    audio_b64 = ""
    audio_mime = "audio/wav"
    try:
        audio_bytes, audio_mime = await _synthesize_audio(reply_text, cfg, emotion)
        if audio_bytes:
            audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
    except Exception as exc:
        print(f"[deepsiki] TTS warning: {exc}")
    tts_ms = round((time.perf_counter() - t_tts) * 1000)

    return {
        "text": reply_text,
        "emotion": emotion,
        "action": action,
        "audio_b64": audio_b64,
        "audio_mime": audio_mime,
        "llm_ms": llm_ms,
        "tts_ms": tts_ms,
    }


# ---------------------------------------------------------------------------
# Streaming chat: LLM tokens -> sentences -> TTS, pipelined
# ---------------------------------------------------------------------------
# The first sentence is spoken while the LLM is still writing the rest, and its face changes
# as soon as the leading [emotion:action] tag arrives, instead of waiting for the whole reply.
_LEADING_TAG_RE = re.compile(r"^\s*\[([a-zA-Z]+)(?::([a-zA-Z]+))?\]\s*")
_SENTENCE_END_RE = re.compile(r"[.!?…。！？]+['\"”’)\]]*(?=\s)|\n+")
MIN_SENTENCE_CHARS = 6  # shorter pieces ("와 진짜?") are merged with the next sentence
MAX_SPOKEN_SENTENCES = 3  # avoid cutting off the punchline on 2-sentence lead-ins


def _split_leading_tag(raw: str, final: bool = False) -> Optional[tuple[str, str, str]]:
    """Return (emotion, action, text_after_tag), or None while the tag is still incomplete."""
    s = raw.lstrip()
    if not s:
        return ("neutral", "none", "") if final else None
    if not s.startswith("["):
        return "neutral", "none", raw
    if "]" not in s:
        if len(s) < 40 and not final:
            return None
        return "neutral", "none", raw
    m = _LEADING_TAG_RE.match(raw)
    if not m:
        return "neutral", "none", raw[raw.index("]") + 1 :]
    tag = m.group(1).lower()
    act = (m.group(2) or "none").lower()
    emotion = ("pout" if tag == "angry" else tag) if tag in VALID_EMOTIONS else "neutral"
    action = act if act in VALID_ACTIONS else "none"
    return emotion, action, raw[m.end() :]


def _pop_sentences(buf: str, final: bool) -> tuple[list[str], str]:
    """Cut finished sentences off the front of buf; return (sentences, remainder)."""
    out: list[str] = []
    start = 0
    for m in _SENTENCE_END_RE.finditer(buf):
        prefix = buf[start : m.end()]
        # Never split inside an unclosed `[TOOL:...]` or `[MEM:...]` bracket
        if prefix.count("[") > prefix.count("]"):
            continue
        piece = prefix.strip()
        if len(piece) >= MIN_SENTENCE_CHARS:
            out.append(piece)
            start = m.end()
    rest = buf[start:]
    if final and rest.strip():
        out.append(rest.strip())
        rest = ""
    return out, rest


_CLAUSE_BREAK_RE = re.compile(r"[,，]\s")
FIRST_CLAUSE_MIN_CHARS = 8


def _pop_first_clause(buf: str) -> tuple[Optional[str], str]:
    """Before the first sentence is done, cut its opening clause at a comma.

    TTS time grows with length (~35ms per character at 8 steps), so speaking
    "웹 검색 기능이라니," while the rest is still generating starts the voice ~1-2s sooner.
    """
    if _SENTENCE_END_RE.search(buf):
        return None, buf
    m = _CLAUSE_BREAK_RE.search(buf)
    if m:
        head = buf[: m.end()]
        if head.count("[") <= head.count("]") and len(head.strip()) >= FIRST_CLAUSE_MIN_CHARS:
            return head.strip(), buf[m.end() :]
    return None, buf


async def _iter_llm_deltas(endpoint: str, headers: dict[str, str], payload: dict[str, Any]):
    timeout = aiohttp.ClientTimeout(total=60, sock_read=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(endpoint, json=payload, headers=headers) as resp:
            if resp.status != 200:
                err_txt = await resp.text()
                raise RuntimeError(f"LLM HTTP {resp.status}: {err_txt[:200]}")
            async for raw_line in resp.content:
                line = raw_line.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or []
                if not choices:
                    continue
                delta = (choices[0].get("delta") or {}).get("content") or ""
                if delta:
                    yield delta


@app.post("/api/chat/stream")
async def chat_stream(req: ChatRequest):
    """NDJSON stream of events, one JSON object per line:
    {"type":"meta","emotion","action"}                       as soon as the tag is parsed
    {"type":"sentence","index","text","audio_b64","audio_mime","tts_ms"}  per sentence, in order
    {"type":"done","text","emotion","action", timings...}    at the end
    {"type":"error","detail"}                                 if the LLM failed before any text
    """
    user_msg = PROACTIVE_MARK if req.proactive else req.message.strip()
    if not user_msg:
        raise HTTPException(status_code=400, detail="Empty message")

    cfg = _load_settings()
    screen_note, ocr_text, prompt_msg, image_b64 = await _screen_context(req, user_msg)
    if req.proactive:
        prompt_msg = _proactive_prompt(req.idle_min)
    tnote = _time_note()  # saved with the words below so the next turn's cache still matches
    pre_ctx = "" if req.proactive else await _run_pretool(user_msg, cfg, bool(req.screen_full))
    endpoint, headers, payload = _build_llm_request(
        cfg, prompt_msg, image_b64, screen_note, ocr_text, pre_ctx, time_note=tnote
    )
    payload["stream"] = True
    t0 = time.perf_counter()

    def elapsed_ms() -> int:
        return round((time.perf_counter() - t0) * 1000)

    events: asyncio.Queue = asyncio.Queue()
    sentences: asyncio.Queue = asyncio.Queue()
    state: dict[str, Any] = {
        "emotion": "neutral",
        "action": "none",
        "texts": [],
        "clause_chunks": 0,  # first-clause pieces spoken early; not counted as sentences
        "memories_added": [],
        "inline_tool": None,
        "first_token_ms": None,
        "llm_ms": None,
        "first_audio_ms": None,
        "error": None,
    }

    async def produce() -> None:
        raw_head = ""
        body = ""
        tag_done = False

        async def start_body(result: tuple[str, str, str]) -> str:
            emotion, action, rest = result
            state["emotion"], state["action"] = emotion, action
            await events.put({"type": "meta", "emotion": emotion, "action": action})
            return rest

        def flush(final: bool) -> None:
            nonlocal body
            parts, body = _pop_sentences(body, final)
            if not parts and not state["texts"] and not final:
                clause, body = _pop_first_clause(body)
                if clause:
                    parts = [clause]
                    state["clause_chunks"] += 1
            for part in parts:
                part_no_mem, mem_facts = tools_agent.extract_memory_tags(part)
                for fact in mem_facts:
                    if _add_memory_dedup(fact):
                        state["memories_added"].append(fact)
                inline_tc = tools_agent.parse_tool_call(part_no_mem)
                if inline_tc and state.get("inline_tool") is None and not pre_ctx and not req.proactive:
                    state["inline_tool"] = inline_tc
                part_clean = tools_agent.strip_tool_calls(part_no_mem)
                clean, _, _ = _parse_reply(part_clean)
                if clean:
                    state["texts"].append(clean)
                    sentences.put_nowait(clean)

        async def stream_pass(ep: str, hd: dict[str, str], pl: dict[str, Any], allow_tool: bool) -> Optional[tuple[str, str]]:
            nonlocal raw_head, body, tag_done
            raw_head = ""
            body = ""
            tag_done = False
            deltas = _iter_llm_deltas(ep, hd, pl)
            try:
                async for delta in deltas:
                    if state["first_token_ms"] is None:
                        state["first_token_ms"] = elapsed_ms()
                    if not tag_done:
                        raw_head += delta
                        stripped = raw_head.lstrip()
                        if allow_tool and stripped.upper().startswith("[TOOL"):
                            if "]" not in stripped and len(stripped) < 160:
                                continue
                            tc = tools_agent.parse_tool_call(raw_head)
                            if tc:
                                return tc
                        result = _split_leading_tag(raw_head)
                        if result is None:
                            continue
                        body = await start_body(result)
                        tag_done = True
                    else:
                        body += delta
                    flush(False)
                    if len(state["texts"]) - state["clause_chunks"] >= MAX_SPOKEN_SENTENCES:
                        upper_body = body.upper()
                        if allow_tool and "[TOOL" in upper_body and "]" not in body[upper_body.find("[TOOL") :]:
                            continue
                        if allow_tool and state.get("inline_tool") is None:
                            tail_tc = tools_agent.parse_tool_call(body)
                            if tail_tc:
                                state["inline_tool"] = tail_tc
                        body = ""  # drop the unfinished rest; leaving the loop closes the LLM stream
                        break
            finally:
                await deltas.aclose()  # closes the HTTP stream so llama-server stops generating
            if not tag_done:
                if allow_tool:
                    tc = tools_agent.parse_tool_call(raw_head)
                    if tc:
                        return tc
                body = await start_body(_split_leading_tag(raw_head, final=True))
            flush(True)
            return None

        try:
            tool_call = await stream_pass(
                endpoint, headers, payload, allow_tool=not pre_ctx and not req.proactive
            )
            if not tool_call and state.get("inline_tool"):
                # 딥식이 spoke her sentence first and appended [TOOL:...] at the end!
                tool_name, tool_arg = state["inline_tool"]
                tool_res = await _execute_llm_tool(tool_name, tool_arg, cfg, bool(req.screen_full))
                if (
                    # not "agent": she already said she is handing it over, and the result comes later
                    tool_name in ("web_search", "news_search", "fetch_url", "browser_read",
                                  "sys_status", "terminal_watch", "clipboard_read", "git_status")
                    or (tool_name == "browser_goal" and not browser_agent._is_safe_http_url(tool_arg))
                ):
                    tool_ctx = (
                        f"[도구 실행 완료 ({tool_name}): {tool_res}]\n"
                        "(도구는 이미 실행했으니 추가 도구 태그 없이 바로 [감정:행동] 대사로 자연스럽게 답해.)"
                    )
                    ep2, hd2, pl2 = _build_llm_request(
                        cfg, prompt_msg, None, screen_note, ocr_text, tool_ctx, time_note=tnote
                    )
                    pl2["stream"] = True
                    await stream_pass(ep2, hd2, pl2, allow_tool=False)
            elif tool_call:
                tool_name, tool_arg = tool_call
                tool_res = await _execute_llm_tool(tool_name, tool_arg, cfg, bool(req.screen_full))
                tool_ctx = (
                    f"[도구 실행 완료 ({tool_name}): {tool_res}]\n"
                    "(도구는 이미 실행했으니 추가 도구 태그 없이 바로 [감정:행동] 대사로 자연스럽게 답해.)"
                )
                ep2, hd2, pl2 = _build_llm_request(
                    cfg, prompt_msg, None, screen_note, ocr_text, tool_ctx, time_note=tnote
                )
                pl2["stream"] = True
                await stream_pass(ep2, hd2, pl2, allow_tool=False)
            elif not pre_ctx and not req.proactive:
                # Safety net: if LLM promised verbally without emitting [TOOL:...], still run clear commands
                fb = await _fallback_tool_if_missed(user_msg, cfg, bool(req.screen_full))
                if fb:
                    print(f"[deepsiki/tool-fallback] {fb[0]}: {fb[1][:120]}")
            state["llm_ms"] = elapsed_ms()
        except Exception as exc:  # keep whatever was already spoken
            state["error"] = str(exc)
            flush(True)
        finally:
            await sentences.put(None)

    async def speak() -> None:
        index = 0
        while True:
            text = await sentences.get()
            if text is None:
                break
            text = _strip_han(text)  # subtitle and voice alike
            if not text:
                continue
            t_tts = time.perf_counter()
            audio_b64, audio_mime = "", "audio/wav"
            try:
                audio_bytes, audio_mime = await _synthesize_audio(text, cfg, state["emotion"])
                if audio_bytes:
                    audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
            except Exception as exc:
                print(f"[deepsiki] TTS warning: {exc}")
            if audio_b64 and state["first_audio_ms"] is None:
                state["first_audio_ms"] = elapsed_ms()
            await events.put(
                {
                    "type": "sentence",
                    "index": index,
                    "text": text,
                    "audio_b64": audio_b64,
                    "audio_mime": audio_mime,
                    "tts_ms": round((time.perf_counter() - t_tts) * 1000),
                }
            )
            index += 1
        await events.put(None)

    async def stream():
        tasks = [asyncio.create_task(produce()), asyncio.create_task(speak())]
        try:
            while True:
                ev = await events.get()
                if ev is None:
                    break
                yield json.dumps(ev, ensure_ascii=False) + "\n"

            full_text = " ".join(state["texts"]).strip()
            if not full_text:
                if state["error"]:
                    print(f"[deepsiki] LLM stream error: {state['error']}")
                    yield json.dumps(
                        {"type": "error", "detail": state["error"]}, ensure_ascii=False
                    ) + "\n"
                    return
                full_text = "응? 방금 잠깐 딴생각했어, 다시 말해줄래?"
                audio_bytes, audio_mime = await _synthesize_audio(full_text, cfg, "neutral")
                yield json.dumps(
                    {
                        "type": "sentence",
                        "index": 0,
                        "text": full_text,
                        "audio_b64": base64.b64encode(audio_bytes).decode("ascii"),
                        "audio_mime": audio_mime,
                        "tts_ms": 0,
                    },
                    ensure_ascii=False,
                ) + "\n"

            _save_message(
                "user", f"{tnote}\n{_history_user_text(user_msg, bool(req.image_b64), screen_note)}"
            )
            _save_message("assistant", full_text, state["emotion"])
            _schedule_prewarm(cfg)
            done = {
                "type": "done",
                "text": full_text,
                "emotion": state["emotion"],
                "action": state["action"],
                "memories_added": state["memories_added"],
                "first_token_ms": state["first_token_ms"],
                "first_audio_ms": state["first_audio_ms"],
                "llm_ms": state["llm_ms"],
                "total_ms": elapsed_ms(),
            }
            print(
                f"[deepsiki] stream: first_token={done['first_token_ms']}ms "
                f"first_audio={done['first_audio_ms']}ms llm={done['llm_ms']}ms "
                f"total={done['total_ms']}ms sentences={len(state['texts'])}"
            )
            yield json.dumps(done, ensure_ascii=False) + "\n"
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()

    return StreamingResponse(
        stream(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.middleware("http")
async def _revalidate_page_files(request, call_next):
    """Make the overlay check for a newer index.html / app.js every load (a cheap 304 when
    unchanged). Without it Electron kept a stale app.js after updates."""
    resp = await call_next(request)
    path = request.url.path
    if path == "/" or path.endswith((".html", ".js", ".css")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


# ---------------------------------------------------------------------------
# Remote mic (/remote): a tiny page for an iPad (Parsec Slide Over) that talks to 딥식이.
# The reply is played on the desktop overlay via SSE; the iPad only gets the text back,
# so the voice is never heard twice.
# ---------------------------------------------------------------------------
class RemoteSayRequest(BaseModel):
    text: str


@app.get("/remote")
async def remote_page():
    return FileResponse(STATIC_DIR / "remote.html", headers={"Cache-Control": "no-cache"})


@app.post("/api/remote/say")
async def remote_say(req: RemoteSayRequest):
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Empty message")
    res = await chat(ChatRequest(message=text))
    await _broadcast_proactive(
        {
            "type": "monitor",
            "text": res["text"],
            "emotion": res["emotion"],
            "action": res["action"],
            "audio_b64": res["audio_b64"],
            "audio_mime": res["audio_mime"],
        }
    )
    return {"ok": True, "text": res["text"], "emotion": res["emotion"], "action": res["action"]}


@app.post("/api/remote/stop")
async def remote_stop():
    await _broadcast_proactive({"type": "stop"})
    return {"ok": True}


# Agent mode (/agent): text chat that thinks and calls tools on its own. See agent_mode.py.
import agent_mode  # noqa: E402
from tool_compact import compact_tool_result

agent_mode.init(
    load_settings=_load_settings,
    is_local_llm=_is_local_llm,
    execute_tool=_execute_llm_tool,
    time_note=_time_note,
    static_dir=STATIC_DIR,
    screenshot=_browser_agent.screenshot_jpeg,
    data_dir=DATA_DIR,
    browser=_browser_agent,
)
app.include_router(agent_mode.router)

# Outside access: Tailscale devices may open agent mode after a password; nothing else.
import remote_gate  # noqa: E402

remote_gate.ensure_secrets(_load_settings, _save_settings)
remote_gate.install(app, _load_settings)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("DEEPSIKI_PORT", "48920"))
    # every interface, so Tailscale devices can reach agent mode; remote_gate.py turns away
    # everything that is not this PC or a logged-in Tailscale device
    uvicorn.run(app, host=os.environ.get("DEEPSIKI_HOST", "0.0.0.0"), port=port, log_level="info")
