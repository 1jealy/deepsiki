# Deepsiki 협업 규칙 (Antigravity + Gemini App via GitHub)

이 저장소(`1jealy/deepsiki`)는 **Antigravity(로컬 Windows 개발·실행)**와 **Gemini 웹/모바일 앱(원격 기획·리뷰·단위 테스트)**이 GitHub를 통해 역할을 분담하기 위한 규칙입니다.

## 1. 역할 분담
- **Antigravity (로컬 Windows PC)**
  - 실제 코드 구현, 리팩토링, 빌드 및 통합 실행 (`start_deepsiki.bat`)
  - 로컬 하드웨어·Windows 전용 기능 테스트:
    - `desktop_overlay/` Electron 투명 클릭 투과 Live2D 오버레이 & `animator.js` 물리/표정 확인
    - 마이크 VAD / `SenseVoiceSmall` STT / `Supertonic 3` TTS 오디오 입출력 싱크
    - `ocr_worker.ps1` (Windows 내장 OCR) 및 로컬 `llama.cpp` (`Gemma 4`) GPU/RAM 추론
  - PR 검토, 충돌 해결, `main` 병합 및 `git push`
- **Gemini 앱 (GitHub 공식 원격 MCP + 원격 컴퓨터)**
  - 아키텍처 설계, 프롬프트·페르소나 개선, 코드 리뷰, 버그 분석
  - 순수 로직·API 단위 테스트 (FastAPI 엔드포인트 `/api/settings`, `/api/history`, `/api/memory`, 채팅/스트리밍 파서, SQLite CRUD 등 Mock 기반 테스트)
  - Issue 작성 또는 별도 작업 브랜치(`gemini/...`) / PR 제안

## 2. 충돌 및 메모리 오염 방지 규칙
1. **직접 `main` 덮어쓰기 금지**: Gemini 앱은 `main` 브랜치 파일을 직접 수정하지 않고, 별도 브랜치(`gemini/...`) 또는 PR/Issue로만 변경안을 제안합니다.
2. **단일 진실 공급원(Single Source of Truth)**: 작업 상태와 결정 사항은 양쪽 개인 메모리에 따로 쌓지 않고 저장소의 Issue, PR, 또는 합의된 문서(`docs/`)에만 기록합니다.
3. **민감 정보 및 대용량 파일 커밋 금지**: API 키, 토큰, `.env`, `deepsiki_app/data/`, `models/`, `tools/`, `voice_bridge/`는 절대 커밋하지 않습니다.
