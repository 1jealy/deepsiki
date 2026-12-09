$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "=== 딥식이 데스크톱 컴패니언 실행 ===" -ForegroundColor Cyan

function Test-Health($url) {
    try { return ((Invoke-RestMethod $url -TimeoutSec 2).status -eq "ok") } catch { return $false }
}

# 0. Stop any previous overlay first and give its old launcher 1.5s to exit cleanly
if (Get-Process electron -ErrorAction SilentlyContinue) {
    Write-Host "기존 오버레이 종료 중..." -ForegroundColor Yellow
    Get-Process electron -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 1500
}

# 1. Start Local LLM (Gemma 4 E4B) if not already healthy
$LlamaProc = $null
if (Test-Health "http://127.0.0.1:8080/health") {
    Write-Host "[1/3] 로컬 LLM (Gemma 4 E4B) 이미 실행 중 -> 재사용" -ForegroundColor DarkGreen
} else {
    $LlamaExe = "$Root\tools\llama.cpp\llama-server.exe"
    $Gemma26BModel = "$Root\models\gemma-4-26B-A4B-it-ultra-uncensored-heretic-Q4_K_M.gguf"
    $Gemma26BMmproj = "$Root\models\gemma-4-26B-A4B-mmproj-F16.gguf"
    $UncensoredModel = "$Root\models\gemma-4-E4B-it-ultra-uncensored-heretic-Q4_K_M.gguf"
    $BaseModel = "$Root\models\gemma-4-E4B-it-Q4_K_M.gguf"
    $GemmaMmproj = "$Root\models\gemma-4-E4B-mmproj-F16.gguf"

    $IsMoE26B = $false
    if (Test-Path $Gemma26BModel) {
        $ModelPath = $Gemma26BModel
        $MmprojPath = $Gemma26BMmproj
        $IsMoE26B = $true
    } elseif (Test-Path $UncensoredModel) {
        $ModelPath = $UncensoredModel
        $MmprojPath = $GemmaMmproj
    } else {
        $ModelPath = $BaseModel
        $MmprojPath = $GemmaMmproj
    }

    Write-Host "[1/3] 로컬 LLM 시작 ($(Split-Path -Leaf $ModelPath) + Vision) -> http://127.0.0.1:8080" -ForegroundColor Green
    $LlamaArgs = @(
        "-m", $ModelPath,
        "--alias", "gemma-4-E4B-it-Q4_K_M",
        "--host", "127.0.0.1",
        "--port", "8080",
        "-fit", "on",
        "-np", "1",
        "-c", "4096",
        "--reasoning", "off",
        "--threads", "6",
        "--threads-batch", "10"
    )
    if ($IsMoE26B) {
        # Split MoE experts onto 32GB DDR4 RAM (--load-mode none prevents Windows cold mmap page-fault stalls!)
        $LlamaArgs += @("--cpu-moe", "--load-mode", "none")
        # -ub 1024 + --swa-full (measured 2026-12-09 on the real prompt, ~2.6k tokens):
        #   next turn 1.9s -> 1.35s, turn after a new [MEM] memory 19.5s -> 6.1s (prefix reused
        #   instead of re-processing everything), cold prompt 18.4s -> 15.7s. Costs ~440MB VRAM
        #   (peak 5.3GB of 6GB with a screen image). -ub 2048 was ~1.4s faster cold but +200MB.
        $LlamaArgs += @("-ub", "1024", "--swa-full")
    }
    if (Test-Path $MmprojPath) {
        $LlamaArgs += @("--mmproj", $MmprojPath, "--image-max-tokens", "280")
        # With --cpu-moe, 26B-A4B uses only ~3.4GB VRAM, leaving ~2.5GB free -> mmproj (1.1GB) fits on GPU!
        # Set $VisionOnGpu = $false only if playing heavy VRAM games alongside.
        $VisionOnGpu = $true
        if (-not $VisionOnGpu) { $LlamaArgs += "--no-mmproj-offload" }
    }
    $LlamaProc = Start-Process -FilePath $LlamaExe -ArgumentList $LlamaArgs -WorkingDirectory "$Root\tools\llama.cpp" -WindowStyle Hidden -PassThru
}

# 2. Start Deepsiki Unified Backend if not already healthy
$AppProc = $null
if (Test-Health "http://127.0.0.1:48920/health") {
    Write-Host "[2/3] 딥식이 백엔드 이미 실행 중 -> 재사용" -ForegroundColor DarkGreen
} else {
    Write-Host "[2/3] 딥식이 백엔드 시작 -> http://127.0.0.1:48920" -ForegroundColor Green
    $AppProc = Start-Process -FilePath "$Root\voice_bridge\.venv\Scripts\python.exe" -ArgumentList @(
        "$Root\deepsiki_app\backend\app.py"
    ) -WorkingDirectory "$Root\deepsiki_app\backend" -WindowStyle Hidden -PassThru
}

# Wait until BOTH local LLM and backend are genuinely ready
Write-Host "로컬 LLM & 백엔드 준비 대기 중..." -ForegroundColor Yellow
$ready = $false
for ($i = 0; $i -lt 90; $i++) {
    if ((Test-Health "http://127.0.0.1:8080/health") -and (Test-Health "http://127.0.0.1:48920/health")) {
        Write-Host "준비 완료! (${i}초)" -ForegroundColor Green
        $ready = $true
        break
    }
    Start-Sleep -Seconds 1
}
if (-not $ready) {
    Write-Host "경고: 백엔드 응답이 지연되고 있습니다. 오버레이가 자동 재연결을 시도합니다." -ForegroundColor Yellow
}

# 3. Launch Transparent Desktop Overlay
$ElectronExe = "$Root\desktop_overlay\node_modules\electron\dist\electron.exe"
$LogFile = "$Root\deepsiki_app\data\overlay.log"
$OverlayStartedAt = Get-Date
try {
    Write-Host "[3/3] 딥식이 투명 오버레이 실행 중... (종료: 작업표시줄 트레이 아이콘 우클릭 -> 종료)" -ForegroundColor Cyan
    Start-Process -FilePath $ElectronExe -ArgumentList @(
        "$Root\desktop_overlay",
        "--enable-logging=file",
        "--log-file=$LogFile"
    ) -WorkingDirectory "$Root\desktop_overlay" -Wait
} finally {
    $elapsed = ((Get-Date) - $OverlayStartedAt).TotalSeconds
    if ($elapsed -ge 4 -and -not (Get-Process electron -ErrorAction SilentlyContinue)) {
        if ($AppProc -and !$AppProc.HasExited) { Stop-Process -Id $AppProc.Id -Force -ErrorAction SilentlyContinue }
        if ($LlamaProc -and !$LlamaProc.HasExited) { Stop-Process -Id $LlamaProc.Id -Force -ErrorAction SilentlyContinue }
    }
}
