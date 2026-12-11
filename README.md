<p align="center">
  <img src="desktop_overlay/icon.png" width="96" alt="">
</p>

<h1 align="center">딥식이 (Deepsiki)</h1>

<p align="center">Windows 바탕화면에 사는 로컬 Live2D AI 컴패니언</p>

---

딥식이는 바탕화면 위에 투명하게 떠 있는 Live2D 캐릭터입니다. 말을 걸면 목소리로 대답하고, 화면을 보여 주면 무엇이 있는지 알아보고, 필요하면 검색이나 브라우저 같은 도구를 스스로 씁니다. 긴 조사나 PC 작업은 따로 여는 **에이전트 창**에서 맡길 수 있습니다.

LLM과 음성 인식·합성은 모두 내 PC에서 돌아갑니다. GTX 1660 Super(6GB) · Ryzen 5 5600X · RAM 32GB 환경에 맞춰 만들었고, 원하면 DeepSeek 같은 클라우드 API로 바꿔 쓸 수도 있습니다.

## 기능

**데스크톱 오버레이**
- 테두리 없는 투명 창이라 바탕화면 아이콘이나 다른 창을 클릭하는 데 방해가 되지 않습니다.
- 물리 엔진으로 머리카락과 꼬리가 흔들리고, 마우스를 눈으로 따라가며, 대화에 맞춰 표정이 바뀝니다.

**음성 대화**
- 음성 인식은 SenseVoiceSmall, 음성 합성은 Supertonic 3를 씁니다. 둘 다 CPU에서 돌아가 VRAM을 쓰지 않습니다.
- 오른쪽 Ctrl을 누르고 있는 동안만 듣게 하거나, 항상 듣게 할 수 있습니다.
- 말하는 내용이 자막으로 나오고 입 모양이 맞춰 움직입니다.
- `/remote` 페이지로 아이패드 같은 다른 기기에서 말을 걸 수 있습니다.

**화면 인식**
- `Ctrl+Shift+S`를 누르거나 "이거 봐"라고 말하면 지금 화면을 보고 이야기합니다.
- Windows 내장 OCR, 활성 창 제목, 비전 모델을 함께 씁니다.

**도구**
- 웹·뉴스 검색, 링크 읽기, 유튜브 재생, 타이머, 볼륨·미디어 조작, 앱 실행, 클립보드 읽기
- GPU·RAM 상태 확인, 터미널·로그를 지켜보다가 끝나거나 오류가 나면 말로 알려 주기

**에이전트 창** (`Ctrl+Shift+A`)
- 모델이 생각하면서 도구를 여러 번 이어서 쓰고, 찾은 근거를 바탕으로 길게 답합니다.
- 웹 검색, 링크와 PDF 읽기, 내 PC의 폴더·파일 읽기, 터미널 명령 실행, 브라우저 조작과 개발자 도구를 쓸 수 있습니다.
- 생각 과정, 도구 결과, 브라우저 화면이 실시간으로 보입니다.
- 터미널 명령과, 로그인된 브라우저에서의 스크립트 실행·클릭은 실행 전에 승인을 받습니다. `.env`, 키 파일, 브라우저 프로필 같은 비밀 파일은 읽지 않습니다.
- 로그인 정보가 없는 깨끗한 Chrome을 따로 띄워 작업하게 할 수도 있습니다.

## 실행 모드

| | 일반 모드 | 에이전트 전용 모드 |
|---|---|---|
| 실행 파일 | `start_deepsiki.bat` | `start_agent.bat` |
| 띄우는 것 | 캐릭터, 음성 대화, 에이전트 창 | 에이전트 창만 |
| 모델 | Qwen4-35B-A3B Heretic v2 | Qwen4-35B-A3B Unbound v1.2 |

끌 때는 `stop_deepsiki.bat`을 실행합니다. 위 PC에서 답을 쓰는 속도는 일반 모드가 초당 약 22토큰, 에이전트 전용 모드가 약 25토큰입니다.

## 설치

**1. Python 패키지** (Python 3.11)

```powershell
uv venv voice_bridge\.venv --python 3.11
uv pip install --python voice_bridge\.venv\Scripts\python.exe -r requirements.txt
voice_bridge\.venv\Scripts\python.exe -m playwright install chromium
```

**2. 오버레이**

```powershell
cd desktop_overlay
npm install
```

**3. 모델**

클라우드 API만 쓸 거라면 LLM은 준비하지 않아도 됩니다.

- `llama.cpp` CUDA 빌드를 `tools/llama.cpp/`에 둡니다.
- 일반 모드용 모델: `models/qwen4/`에 Heretic v2 UD-IQ4_XS GGUF 두 조각과 `mmproj-F16.gguf`
- 에이전트 전용 모델: `models/qwen4-unbound/`에 Unbound IQ4_XS GGUF 두 조각
- 둘 중 하나만 있으면 두 모드 모두 그 모델을 씁니다. 둘 다 없으면 Gemma 4를 찾아 씁니다.
- 음성 인식 모델: `voice_bridge/models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/`
- 음성 합성 모델은 처음 실행할 때 자동으로 받습니다.

정확한 파일 이름은 `start_deepsiki.ps1` 앞부분에 있습니다.

**4. 클라우드 API (선택)**

캐릭터 설정 창에서 LLM 모드를 API로 바꾸고 주소, 모델, 키를 넣습니다. 키는 `deepsiki_app/data/settings.json`에만 저장되며 저장소에 올라가지 않습니다.

## 조작

| 조작 | 동작 |
|---|---|
| 캐릭터 드래그 / 휠 | 위치 옮기기 / 크기 조절 |
| 캐릭터 머리 클릭 | 쓰다듬기 |
| 오른쪽 Ctrl 누르고 있기 | 누르고 말하기 |
| `Ctrl+Shift+Space` | 말하기 시작 |
| `Ctrl+Shift+S` | 지금 화면 보여 주기 |
| `Ctrl+Shift+A` | 에이전트 창 열기 |
| 트레이 아이콘 우클릭 | 숨기기, 항상 위, 클릭 투과 잠금, 종료 등 |

## 폴더 구조

```text
deepsiki_app/backend/   FastAPI 백엔드 (대화, 음성, OCR, 기억, 에이전트, 브라우저 도구)
deepsiki_app/static/    캐릭터 화면, 에이전트 창, 원격 마이크 페이지, Live2D 모델
desktop_overlay/        Electron 투명 창, 트레이, 단축키
start_*.bat / stop_*    실행·종료 스크립트
```

`models/`, `tools/`, `voice_bridge/`, `deepsiki_app/data/`(설정, API 키, 대화 기억)는 저장소에 올리지 않습니다. 협업 규칙은 [GEMINI.md](GEMINI.md)에 있습니다.

## 사용한 것

- Live2D 모델: [YJackie-Li/DeepSeek-chan](https://github.com/YJackie-Li/DeepSeek-chan)
- LLM 실행: [llama.cpp](https://github.com/ggml-org/llama.cpp)
- 음성 합성: [Supertonic 3](https://huggingface.co/Supertone/supertonic-3)
- 음성 인식: [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (SenseVoiceSmall)
- 웹 검색: [ddgs](https://github.com/deedy5/ddgs)
