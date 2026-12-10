# Deepsiki (딥식이) — Local Live2D AI Desktop Companion

Windows 바탕화면 위에 투명한 클릭 투과 오버레이로 상주하는 Live2D AI 컴패니언입니다.
목소리로 대화하고, 화면을 보고, 웹 검색·유튜브·브라우저 같은 도구를 스스로 씁니다.
생각하면서 도구를 연달아 쓰는 텍스트 **에이전트 모드**도 있습니다.

**GTX 1660 Super (6GB VRAM) + Ryzen 5 5600X + 32GB RAM**에서 추가 하드웨어 없이 돌아가도록 맞춰져 있습니다.
LLM은 로컬(`llama.cpp`)과 클라우드 API(DeepSeek 등 OpenAI 호환)를 설정에서 바꿔 쓸 수 있습니다.

## 주요 기능

### 투명 Live2D 오버레이 (`desktop_overlay/`)
- Electron 기반 프레임 없는 투명 창이라 바탕화면 아이콘과 다른 창 클릭을 방해하지 않습니다.
- Cubism 5 멀티 텍스처 클리핑, 물리 엔진 직전 파라미터 주입으로 머리·상체·머리카락·꼬리가 자연스럽게 움직입니다.
- 마우스 시선 추적, 감정 표정과 제스처, 2x SSAA 렌더링.
- Liquid Glass 스타일 독(dock)과 3탭 설정 창, 말하던 중 멈추기 버튼.

### LLM (`deepsiki_app/backend/app.py`)
- **로컬:** `llama.cpp` + **Qwen4-35B-A3B Uncensored Heretic-v2 (UD-IQ4_XS)**
  - MoE 전문가는 CPU/RAM에, 나머지는 GPU에 올립니다(`--cpu-moe`, mmap + lazy Engram).
  - Qwen 권장 샘플링과, 한자·가나를 출력하지 못하게 막는 grammar로 한국어 답변에 중국어가 섞이지 않게 합니다.
  - 런처가 llama-server의 상주 RAM을 12GB로 제한해 PC 전체 RAM 여유를 확보합니다(속도 변화 없음).
  - Qwen4가 없으면 Gemma 4 26B-A4B → Gemma 4 E4B 순서로 대체합니다.
- **클라우드 API:** DeepSeek(`deepseek-flash`) 등 OpenAI 호환 API. 추론 강도(off/low/high/max)를 조절할 수 있고, API 모드에서는 로컬 LLM을 띄우지 않습니다.
- 문장 단위 스트리밍, SQLite 장기기억과 대화 기록.

### 실시간 음성 대화 (STT·TTS는 CPU에서 동작, VRAM 0GB)
- **STT:** `SenseVoiceSmall` (`sherpa-onnx`), 한국어 고정 + 잡음·환각 필터 + 프리롤 VAD.
- **TTS:** `Supertonic 3` (한국어 44.1kHz, F1~F5 목소리 선택·미리듣기), `Edge-TTS` 폴백.
  - 선택 엔진으로 Qwen3-TTS, GPT-SoVITS 연결부가 있습니다(별도 설치 필요).
- **누르고 말하기:** 오른쪽 Ctrl을 누르고 있는 동안만 듣거나, 상시 음성 감지 모드로 쓸 수 있습니다.
- 방송 스타일 실시간 자막과 립싱크.
- `/remote`: 아이패드 같은 다른 기기에서 마이크로 말을 거는 페이지.

### 화면 인식
- `Ctrl+Shift+S`, 채팅 키워드("화면", "이거 봐" 등), 독 버튼, 화면 변화 자동 감지로 화면을 봅니다.
- Windows 내장 OCR(`ocr_worker.ps1`) + 활성 창 제목 + 멀티모달 비전을 함께 씁니다.

### 도구 사용
LLM이 대화 중 필요하다고 판단하면 스스로 도구를 호출합니다.
- 웹 검색(DuckDuckGo), 유튜브 재생, 웹 페이지 읽기
- 브라우저 에이전트(`browser_agent.py`): CDP로 사용자의 Brave 창을 직접 조작(광고 차단 포함)
- 타이머("10분 뒤에 알려줘"), 미디어·볼륨 조작, 허용 목록 앱 실행, 클립보드 읽기
- PC 상태(GPU·VRAM·RAM), 터미널·로그 감시와 완료·오류 음성 알림(`monitor_agent.py`), git 상태

### 에이전트 모드 (`/agent`, `Ctrl+Shift+A`)
음성 대화와 별개인 텍스트 채팅 창입니다.
- 모델이 생각(reasoning)하면서 도구를 최대 8번까지 연달아 호출하고, 결과를 근거로 자세히 답합니다.
- 생각 과정, 도구 호출, 도구 결과가 실시간으로 화면에 표시됩니다.
- 추론 강도를 고를 수 있고, 대화는 브라우저에 저장됩니다.

## 프로젝트 구조

```text
deepsiki/
├── deepsiki_app/
│   ├── backend/
│   │   ├── app.py              # FastAPI 백엔드 (LLM 스트리밍, STT, TTS, OCR, SQLite, 설정)
│   │   ├── agent_mode.py       # 에이전트 모드: 생각 + 도구 호출 루프, SSE 스트리밍
│   │   ├── tools_agent.py      # 웹 검색, 미디어, 앱 실행, 타이머, 도구 태그 파서
│   │   ├── browser_agent.py    # Playwright/CDP 브라우저 에이전트
│   │   ├── monitor_agent.py    # PC·GPU·프로세스·로그 감시
│   │   └── ocr_worker.ps1      # Windows 내장 OCR 상주 워커
│   └── static/
│       ├── index.html, style.css, app.js   # 오버레이 UI, 마이크 VAD, 자막, 화면 캡처
│       ├── animator.js         # Live2D 애니메이터 & 감정 엔진
│       ├── agent.html, agent.js, agent/    # 에이전트 모드 채팅 화면
│       ├── remote.html         # 원격 마이크 페이지
│       ├── libs/               # PIXI + Cubism Core 런타임
│       └── models/deepseek-maid/
├── desktop_overlay/
│   ├── main.js                 # Electron 오버레이, 트레이, 단축키, 에이전트 창
│   ├── preload.js              # 히트 테스트·IPC 브리지
│   ├── ptt_hook.ps1            # 오른쪽 Ctrl 누르고 말하기 감지
│   └── package.json
├── start_deepsiki.bat / .ps1 / .vbs  # 원클릭 실행기
├── start_browser_cdp.bat       # Brave CDP(9222) 실행
└── requirements.txt
```

## 설치 및 실행 (Windows)

### 1. Python 환경 (Python 3.11, `uv` 권장)
```powershell
uv venv voice_bridge\.venv --python 3.11
uv pip install --python voice_bridge\.venv\Scripts\python.exe -r requirements.txt
voice_bridge\.venv\Scripts\python.exe -m playwright install chromium
```

### 2. Electron 오버레이
```powershell
cd desktop_overlay
npm install
cd ..
```

### 3. 모델 준비
클라우드 API만 쓸 거라면 LLM은 건너뛰어도 됩니다.

- **LLM:** `llama.cpp` CUDA 바이너리를 `tools/llama.cpp/`에 두고, GGUF 모델을 아래 위치에 둡니다. 런처는 위에서부터 찾습니다.
  1. `models/qwen4/` — `Qwen4-35B-A3B-Uncensored-Heretic-v2-UD-IQ4_XS-0000{1,2}-of-00002.gguf` + `mmproj-F16.gguf`
  2. `F:\deepsiki_models\` 또는 `models/` — `gemma-4-26B-A4B-it-ultra-uncensored-heretic-Q4_K_M.gguf` + `gemma-4-26B-A4B-mmproj-F16.gguf`
  3. `models/` — `gemma-4-E4B-it-ultra-uncensored-heretic-Q4_K_M.gguf` 또는 `gemma-4-E4B-it-Q4_K_M.gguf` (+ `gemma-4-E4B-mmproj-F16.gguf`)
- **STT:** `voice_bridge/models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/`
- **TTS:** Supertonic 3는 첫 실행 때 `voice_bridge/models/supertonic-3`로 자동 다운로드됩니다.

### 4. 클라우드 API 쓰기 (선택)
오버레이 설정 창에서 LLM 모드를 API로 바꾸고 주소·모델·키를 넣습니다. 키는 `deepsiki_app/data/settings.json`에만 저장되고 커밋되지 않습니다.

### 5. 실행
```powershell
.\start_deepsiki.bat
```
런처가 설정에 맞춰 로컬 LLM → 백엔드(`http://127.0.0.1:48920`) → Brave CDP → 오버레이 순서로 띄웁니다.

## 단축키 & 조작
| 조작 | 동작 |
|---|---|
| 아바타 드래그 / 휠 | 위치 이동 / 크기 조절 |
| 아바타 머리 클릭 | 쓰다듬기 반응 |
| 오른쪽 Ctrl (누르고 있기) | 누르고 말하기 |
| `Ctrl + Shift + Space` | 말하기 시작 |
| `Ctrl + Shift + S` | 지금 화면을 보여주고 말 걸기 |
| `Ctrl + Shift + A` | 에이전트 모드 창 열기 |
| 트레이 아이콘 우클릭 | 보이기/숨기기, 항상 맨 위, 말풍선, 클릭 투과 잠금, 에이전트 모드, 종료 |

## 커밋하지 않는 것
`models/`, `tools/`, `voice_bridge/`, `deepsiki_app/data/`(설정·API 키·기억 DB)는 `.gitignore`로 제외됩니다. 협업 규칙은 [GEMINI.md](GEMINI.md)를 보세요.

## Credits
- Live2D Model: [YJackie-Li/DeepSeek-chan](https://github.com/YJackie-Li/DeepSeek-chan) (저VRAM용 2K 텍스처)
- Local LLM Runtime: [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp)
- Local TTS: [Supertone Supertonic 3](https://huggingface.co/Supertone/supertonic-3)
- Local STT: [k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (SenseVoiceSmall)
- Web search: [ddgs](https://github.com/deedy5/ddgs)
