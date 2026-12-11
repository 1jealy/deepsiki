<div align="center">

<img src="desktop_overlay/icon.png" width="112" alt="딥식이 아이콘">

# 딥식이 · Deepsiki

**바탕화면 위에 사는 로컬 Live2D AI 컴패니언**

말로 대화하고, 화면을 보고, 검색하고, 브라우저와 터미널을 직접 다룹니다.<br>
LLM과 음성은 모두 내 PC에서 — 6GB 그래픽카드 한 장이면 됩니다.

![Windows](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D4?logo=windows11&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![Electron](https://img.shields.io/badge/Electron-overlay-47848F?logo=electron&logoColor=white)
![llama.cpp](https://img.shields.io/badge/llama.cpp-CUDA-76B900?logo=nvidia&logoColor=white)
![Live2D](https://img.shields.io/badge/Live2D-Cubism%205-FF6F61)

[기능](#무엇을-하나요) · [두 가지 모드](#두-가지-실행-모드) · [설치](#설치) · [단축키](#단축키--조작) · [구조](#프로젝트-구조)

</div>

---

## 무엇을 하나요

<table>
<tr>
<td width="50%" valign="top">

### 🎀 투명 Live2D 오버레이
- 테두리 없는 투명 창이라 **바탕화면 아이콘과 다른 창 클릭을 막지 않습니다**
- 머리·상체·머리카락·꼬리가 물리 엔진으로 자연스럽게 움직이고, 마우스를 눈으로 따라갑니다
- 감정 표정과 제스처, 2x SSAA 렌더링
- Liquid Glass 스타일 독과 설정 창

</td>
<td width="50%" valign="top">

### 🎙️ 실시간 음성 대화
- **STT** SenseVoiceSmall · **TTS** Supertonic 3 (목소리 5종) — 둘 다 CPU에서, **VRAM 0GB**
- 오른쪽 Ctrl을 누르고 말하기, 또는 상시 듣기
- 방송 스타일 실시간 자막과 립싱크
- `/remote` — 아이패드 같은 다른 기기에서 마이크로 말 걸기

</td>
</tr>
<tr>
<td valign="top">

### 👀 화면 인식
- `Ctrl+Shift+S`, "이거 봐" 같은 말, 화면 변화 감지로 지금 화면을 봅니다
- Windows 내장 OCR + 활성 창 제목 + 멀티모달 비전

</td>
<td valign="top">

### 🛠️ 스스로 쓰는 도구
- 웹·뉴스 검색, 링크 읽기, 유튜브 재생
- 타이머, 미디어·볼륨, 앱 실행, 클립보드
- PC 상태(GPU·VRAM·RAM), 터미널·로그 감시와 음성 알림
- 어려운 일은 **에이전트 모드로 넘깁니다**

</td>
</tr>
</table>

### 🤖 에이전트 모드 (`/agent` · `Ctrl+Shift+A`)

음성 대화와 따로 쓰는 텍스트 작업 창입니다. 모델이 생각하면서 도구를 연달아 쓰고, 찾은 근거로 자세히 답합니다.

| 할 수 있는 일 | 도구 |
|---|---|
| 🔎 조사 | 웹·뉴스 검색, 링크·**PDF** 읽기 (여러 개를 한꺼번에) |
| 📁 내 PC 파일 | 폴더 보기, 파일 읽기 — 승인 없이 읽기만, 비밀 파일(`.env`, 키, 브라우저 프로필 등)은 막음 |
| 💻 터미널 | 명령 실행 (실행 전 승인), 출력이 실시간으로 보임 |
| 🌐 브라우저 | Brave를 CDP로 직접 조작 · 개발자 도구 13종 (콘솔, 네트워크, DOM, 저장소, 보안…) |
| 🧼 깨끗한 크롬 | 로그인·확장 없는 별도 Chrome에서 작업 — 보안 조사용 |

- 생각 과정, 도구 호출과 결과, 브라우저 화면이 **실시간으로** 보입니다
- 긴 글을 읽는 동안 `읽는 중 3,200 / 8,000토큰 · 12초` 진행 표시
- 로그인된 브라우저에서 JS 실행·요청 재전송·클릭은 **매번 승인**을 받습니다
- 웹 페이지 속 지시문은 명령으로 따르지 않습니다 (프롬프트 인젝션 방어)

---

## 두 가지 실행 모드

LLM은 `llama.cpp`로 로컬에서 돌립니다. MoE 전문가는 RAM에, 나머지는 GPU에 올려 **6GB VRAM**에 맞춥니다.

| | 🗣️ 일반 모드 | 🤖 에이전트 전용 모드 |
|---|---|---|
| 실행 | `start_deepsiki.bat` | `start_agent.bat` |
| 화면 | Live2D 오버레이 + 음성 + 에이전트 | 에이전트 창만 |
| 모델 | Qwen4-35B-A3B **Heretic v2** (UD-IQ4_XS) + 비전 | Qwen4-35B-A3B **Unbound v1.2** (IQ4_XS) |
| 특징 | 한자·가나를 막는 grammar로 한국어만 | MTP 자기 초안 (+10%), 읽기 배치 2048 |
| llama RAM 상한 | 10GB | 18GB (읽기 약 50% 빠름) |
| 속도 | 생성 ~22 tok/s | 생성 ~25 tok/s · 읽기 ~170 tok/s |

> 속도는 GTX 1660 Super 6GB · Ryzen 5 5600X · DDR4 32GB 기준입니다.<br>
> 클라우드 API(DeepSeek 등 OpenAI 호환)로 바꾸면 로컬 LLM을 띄우지 않습니다. 추론 강도(off/low/high/max)도 고를 수 있습니다.

---

## 설치

<details open>
<summary><b>1. Python 환경</b> (Python 3.11, <code>uv</code> 권장)</summary>

```powershell
uv venv voice_bridge\.venv --python 3.11
uv pip install --python voice_bridge\.venv\Scripts\python.exe -r requirements.txt
voice_bridge\.venv\Scripts\python.exe -m playwright install chromium
```
</details>

<details open>
<summary><b>2. Electron 오버레이</b></summary>

```powershell
cd desktop_overlay
npm install
cd ..
```
</details>

<details open>
<summary><b>3. 모델 준비</b> — 클라우드 API만 쓴다면 LLM은 건너뛰세요</summary>

`llama.cpp` CUDA 바이너리를 `tools/llama.cpp/`에 두고, GGUF를 아래에 둡니다.

| 용도 | 위치 | 파일 |
|---|---|---|
| 일반 모드 | `models/qwen4/` | `Qwen4-35B-A3B-Uncensored-Heretic-v2-UD-IQ4_XS-0000{1,2}-of-00002.gguf` + `mmproj-F16.gguf` |
| 에이전트 전용 | `models/qwen4-unbound/` | `Qwen4-35B-A3B-Unbound-IQ4_XS-0000{1,2}-of-00002.gguf` |
| 대체 1 | `F:\deepsiki_models\` 또는 `models/` | `gemma-4-26B-A4B-it-ultra-uncensored-heretic-Q4_K_M.gguf` + mmproj |
| 대체 2 | `models/` | `gemma-4-E4B-it(-ultra-uncensored-heretic)-Q4_K_M.gguf` + mmproj |

Qwen4가 한쪽만 있으면 두 모드 모두 그 모델을 씁니다. 둘 다 없으면 Gemma로 대체합니다.

- **STT:** `voice_bridge/models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/`
- **TTS:** Supertonic 3는 첫 실행 때 자동으로 받습니다
</details>

<details>
<summary><b>4. 클라우드 API</b> (선택)</summary>

오버레이 설정 창에서 LLM 모드를 API로 바꾸고 주소·모델·키를 넣습니다.
키는 `deepsiki_app/data/settings.json`에만 저장되고 커밋되지 않습니다.
</details>

### ▶️ 실행

```powershell
.\start_deepsiki.bat      # 일반 모드
.\start_agent.bat         # 에이전트 전용 모드
.\stop_deepsiki.bat       # 끄기
```

런처는 로컬 LLM → 백엔드(`http://127.0.0.1:48920`) → Brave CDP → 오버레이 순서로 띄웁니다.

---

## 단축키 & 조작

| 조작 | 동작 |
|---|---|
| 아바타 드래그 / 휠 | 위치 이동 / 크기 조절 |
| 아바타 머리 클릭 | 쓰다듬기 반응 |
| 오른쪽 `Ctrl` 누르고 있기 | 누르고 말하기 |
| `Ctrl` `Shift` `Space` | 말하기 시작 |
| `Ctrl` `Shift` `S` | 지금 화면을 보여주고 말 걸기 |
| `Ctrl` `Shift` `A` | 에이전트 모드 창 |
| 트레이 아이콘 우클릭 | 보이기/숨기기, 항상 위, 말풍선, 클릭 투과 잠금, 에이전트 모드, 종료 |

---

## 프로젝트 구조

```text
deepsiki/
├── deepsiki_app/
│   ├── backend/
│   │   ├── app.py              FastAPI 백엔드 — LLM 스트리밍, STT, TTS, OCR, 기억 DB, 설정
│   │   ├── agent_mode.py       에이전트 모드 — 생각 + 도구 루프, 승인, SSE
│   │   ├── agent_files.py      PDF·폴더·파일 읽기 (비밀 파일 차단)
│   │   ├── tool_compact.py     도구 결과 압축
│   │   ├── tools_agent.py      검색, 미디어, 앱 실행, 타이머, 도구 태그 파서
│   │   ├── browser_agent.py    Playwright/CDP 브라우저 (Brave · 깨끗한 Chrome)
│   │   ├── monitor_agent.py    PC·GPU·프로세스·로그 감시
│   │   ├── remote_gate.py      /remote·에이전트 원격 접속 (Tailscale)
│   │   └── ocr_worker.ps1      Windows 내장 OCR 워커
│   └── static/
│       ├── index.html · app.js · style.css   오버레이 UI, VAD, 자막, 화면 캡처
│       ├── animator.js         Live2D 애니메이터 & 감정 엔진
│       ├── agent.html · agent.js · agent/    에이전트 모드 화면
│       ├── remote.html         원격 마이크
│       └── libs/ · models/     PIXI + Cubism 런타임, Live2D 모델
├── desktop_overlay/            Electron 오버레이, 트레이, 단축키, 누르고 말하기 훅
├── start_deepsiki.bat · start_agent.bat · stop_deepsiki.bat
└── requirements.txt
```

`models/`, `tools/`, `voice_bridge/`, `deepsiki_app/data/`(설정·API 키·기억 DB)는 커밋하지 않습니다. 협업 규칙은 [GEMINI.md](GEMINI.md)에 있습니다.

---

## Credits

| | |
|---|---|
| Live2D 모델 | [YJackie-Li/DeepSeek-chan](https://github.com/YJackie-Li/DeepSeek-chan) (저VRAM용 2K 텍스처) |
| LLM 런타임 | [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp) |
| TTS | [Supertone Supertonic 3](https://huggingface.co/Supertone/supertonic-3) |
| STT | [k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (SenseVoiceSmall) |
| 웹 검색 | [ddgs](https://github.com/deedy5/ddgs) |
