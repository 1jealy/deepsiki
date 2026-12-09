# Deepsiki (딥식이) — Local Live2D AI Desktop Companion

Windows 바탕화면 위에 투명 클릭 투과 오버레이로 상주하는 경량 로컬 Live2D AI 컴패니언입니다.
**GTX 1660 Super (6GB VRAM) + Ryzen 5 5600X + 32GB RAM** 환경에서도 추가 하드웨어 없이 쾌적하게 동작하도록 최적화되어 있습니다.

## 주요 기능

- **투명 클릭 투과 Live2D 오버레이 (`desktop_overlay/`)**
  - Electron 45+ 기반 프레임 없는 투명 창, 바탕화면 아이콘/창 클릭 방해 없음
  - Cubism 5 멀티 텍스처 클리핑(49 마스크) 패치 및 물리 엔진(`physics.evaluate`) 직전 파라미터 주입으로 자연스러운 머리·상체·머리카락·꼬리 움직임, 마우스 시선 추적, 8종 감정 표정 & 제스처 지원
- **로컬 LLM + 클라우드 API 하이브리드 (`deepsiki_app/backend/app.py`)**
  - 로컬 `llama.cpp` (`Gemma 4 26B-A4B` `--cpu-moe` 32GB RAM 분산 또는 `Gemma 4 E4B` 6GB GPU) 및 OpenAI 호환 클라우드 API 실시간 전환
  - 문장 단위 스트리밍(`/api/chat/stream`) + SQLite 장기기억 메모 & 대화 히스토리
- **실시간 음성 대화 (VRAM 0GB CPU 구동)**
  - **STT**: `SenseVoiceSmall` (`sherpa-onnx` CPU, 한국어 고정 + 잡음/환각 필터 + 400ms 프리롤 VAD)
  - **TTS**: `Supertonic 3` (Supertone ONNX 44.1kHz 한국어, `F1`~`F5` 보이스 선택 및 미리듣기) + `Edge-TTS` 폴백
  - 실시간 음성 싱크 방송 스타일 자막 & 립싱크
- **화면 인식 (Vision + Windows OCR)**
  - `Ctrl+Shift+S`, 채팅 키워드(`화면`, `이거 봐` 등), 하단 버튼, 자동 화면 변화 감지 지원
  - Windows 내장 OCR 워커(`ocr_worker.ps1`) + 활성 창 제목 + 멀티모달 Vision 결합

## 프로젝트 구조

```text
deepsiki/
├── deepsiki_app/
│   ├── backend/
│   │   ├── app.py              # FastAPI 통합 백엔드 (LLM 스트리밍, STT, TTS, OCR, SQLite)
│   │   └── ocr_worker.ps1      # Windows 내장 OCR 상주 워커
│   └── static/
│       ├── index.html          # 미니멀 Glassmorphism Dock, 자막, 설정 UI
│       ├── style.css
│       ├── app.js              # 스트리밍 재생, VAD 마이크, 자막, 화면 캡처
│       ├── animator.js         # Cubism 5 물리 연동 Live2D 애니메이터 & 감정 엔진
│       ├── libs/               # PIXI + Cubism Core 런타임
│       └── models/deepseek-maid/
├── desktop_overlay/
│   ├── main.js                 # Electron 투명 클릭 투과 오버레이 & 트레이 & 단축키
│   ├── preload.js              # 아바타/UI 히트 테스트 브리지
│   └── package.json
├── start_deepsiki.bat          # 원클릭 실행기
├── start_deepsiki.ps1
└── requirements.txt
```

## 설치 및 실행 방법 (Windows)

### 1. Python 환경 (`uv` 또는 `venv` 권장, Python 3.11)
```powershell
uv venv voice_bridge\.venv --python 3.11
uv pip install --python voice_bridge\.venv\Scripts\python.exe -r requirements.txt
```

### 2. Electron 오버레이 의존성
```powershell
cd desktop_overlay
npm install
cd ..
```

### 3. 로컬 모델 준비 (클라우드 API만 쓸 경우 LLM 생략 가능)
- **LLM (`tools/llama.cpp/llama-server.exe` + `models/`)**:
  - `llama.cpp` CUDA/CPU 바이너리를 `tools/llama.cpp/`에 배치
  - `models/` 폴더에 GGUF 모델 배치 (`start_deepsiki.ps1` 자동 탐색 순서):
    1. `gemma-4-26B-A4B-it-ultra-uncensored-heretic-Q4_K_M.gguf` + `gemma-4-26B-A4B-mmproj-F16.gguf` (`--cpu-moe` 32GB RAM 분산)
    2. `gemma-4-E4B-it-ultra-uncensored-heretic-Q4_K_M.gguf` + `gemma-4-E4B-mmproj-F16.gguf`
    3. `gemma-4-E4B-it-Q4_K_M.gguf`
- **STT (`voice_bridge/models/`)**:
  - `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17` 모델 폴더 배치
- **TTS (`Supertonic 3`)**:
  - 첫 실행 시 `voice_bridge/models/supertonic-3`로 자동 다운로드됨

### 4. 실행
```powershell
.\start_deepsiki.bat
```

## 단축키 & 조작
- **아바타 드래그 / 휠**: 위치 이동 / 크기 조절
- **아바타 머리 클릭**: 쓰다듬기 반응
- **`Ctrl + Shift + S`**: 현재 화면 캡처 후 딥식이에게 바로 보여주기
- **트레이 아이콘 우클릭**: 보이기/숨기기, 항상 맨 위, 말풍선, 클릭 투과 잠금, 종료

## Credits
- Live2D Model: [YJackie-Li/DeepSeek-chan](https://github.com/YJackie-Li/DeepSeek-chan) (2K downscaled textures for low VRAM)
- Local TTS: [Supertone Supertonic 3](https://huggingface.co/Supertone/supertonic-3)
- Local STT: [k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (SenseVoiceSmall)
- Local LLM Runtime: [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp)
