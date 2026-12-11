# -AgentOnly (start_agent.vbs, the "딥식이 에이전트" shortcut): local LLM + backend + agent mode in
# a Brave app window, without the Live2D overlay, push-to-talk or voice engines. The launcher exits
# once it is up; "딥식이 끄기" (stop_deepsiki.ps1) turns it off.
param([switch]$AgentOnly)
$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host ($(if ($AgentOnly) { "=== 딥식이 에이전트 전용 실행 ===" } else { "=== 딥식이 데스크톱 컴패니언 실행 ===" })) -ForegroundColor Cyan

function Test-Health($url) {
    try { return ((Invoke-RestMethod $url -TimeoutSec 2).status -eq "ok") } catch { return $false }
}

# 0. Stop any previous overlay first and give its old launcher 1.5s to exit cleanly
if (Get-Process electron -ErrorAction SilentlyContinue) {
    Write-Host "기존 오버레이 종료 중..." -ForegroundColor Yellow
    Get-Process electron -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 1500
}

# Settings decide what to start: in API mode (DeepSeek) the local LLM is skipped, which frees the
# 6GB GPU for Qwen3-TTS (tools\qwen_tts) when the TTS engine is "qwen".
$LlmMode = "local"; $TtsEngine = "supertonic"
try {
    $Cfg = Get-Content "$Root\deepsiki_app\data\settings.json" -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($Cfg.llm_mode) { $LlmMode = [string]$Cfg.llm_mode }
    if ($Cfg.tts_engine) { $TtsEngine = [string]$Cfg.tts_engine }
} catch {}
$UseLocalLlm = ($LlmMode -ne "api")

# 1. Start Local LLM if not already healthy
$LlamaProc = $null
if (-not $UseLocalLlm) {
    Write-Host "[1/3] API 모드 -> 로컬 LLM 생략" -ForegroundColor DarkGreen
} elseif (Test-Health "http://127.0.0.1:8080/health") {
    Write-Host "[1/3] 로컬 LLM 이미 실행 중 -> 재사용" -ForegroundColor DarkGreen
    if (-not $AgentOnly) {
        # one started by the agent-only launcher has no vision module: screen chat needs it
        try { $hasVision = (Invoke-RestMethod "http://127.0.0.1:8080/props" -TimeoutSec 3).modalities.vision } catch { $hasVision = $true }
        if (-not $hasVision) { Write-Host "  주의: 실행 중인 LLM에 비전 모듈이 없어 화면 보기가 안 됩니다. 에이전트 전용 창을 닫고 다시 실행하세요." -ForegroundColor Yellow }
    }
    # each mode has its own model (see the model choice below): say so when the other one is running
    try { $runningModel = [string](Invoke-RestMethod "http://127.0.0.1:8080/v1/models" -TimeoutSec 3).data[0].id } catch { $runningModel = "" }
    if ($runningModel -like "*Unbound*" -and -not $AgentOnly) {
        Write-Host "  주의: 에이전트용 Unbound 모델이 실행 중입니다. 음성 대화용 Heretic v2로 쓰려면 에이전트 전용 창을 닫고 다시 실행하세요." -ForegroundColor Yellow
    } elseif ($runningModel -like "*Heretic*" -and $AgentOnly) {
        Write-Host "  참고: 음성 대화용 Heretic v2 모델을 같이 씁니다 (에이전트용 Unbound는 딥식이를 끈 뒤 실행할 때 켜집니다)." -ForegroundColor DarkYellow
    }
} else {
    $LlamaExe = "$Root\tools\llama.cpp\llama-server.exe"
    $Qwen4Dir = "$Root\models\qwen4"
    $Qwen4Shard1 = "$Qwen4Dir\Qwen4-35B-A3B-Uncensored-Heretic-v2-UD-IQ4_XS-00001-of-00002.gguf"
    $Qwen4Shard2 = "$Qwen4Dir\Qwen4-35B-A3B-Uncensored-Heretic-v2-UD-IQ4_XS-00002-of-00002.gguf"
    $Qwen4Mmproj = "$Qwen4Dir\mmproj-F16.gguf"
    # Qwen4-35B-A3B-Unbound v1.2 (nokeepai) IQ4_XS: fine-tuned, not abliterated; Chinese leakage
    # fixed in the weights. Its shard 2 (the PLE/Engram table) is byte-identical to Heretic v2's,
    # so it is a hardlink to that file. mmproj Q8_0 (614MB) instead of F16/BF16 (~900MB).
    # Used by agent-only (see below). (Cyber GSQ-RCO IQ3_XXS was tried 2026-12-11: half the
    # speed on this PC, ~8 tok/s, and was removed.)
    $UnboundDir = "$Root\models\qwen4-unbound"
    $UnboundShard1 = "$UnboundDir\Qwen4-35B-A3B-Unbound-IQ4_XS-00001-of-00002.gguf"
    $UnboundShard2 = "$UnboundDir\Qwen4-35B-A3B-Unbound-IQ4_XS-00002-of-00002.gguf"
    $UnboundMmproj = "$UnboundDir\mmproj-Q8_0.gguf"

    # Big models live on F: (C: is short on space); the old folder is still checked as a fallback.
    $BigModelDir = "F:\deepsiki_models"
    if (-not (Test-Path "$BigModelDir\gemma-4-26B-A4B-it-ultra-uncensored-heretic-Q4_K_M.gguf")) { $BigModelDir = "$Root\models" }
    $Gemma26BModel = "$BigModelDir\gemma-4-26B-A4B-it-ultra-uncensored-heretic-Q4_K_M.gguf"
    $Gemma26BMmproj = "$BigModelDir\gemma-4-26B-A4B-mmproj-F16.gguf"
    $UncensoredModel = "$Root\models\gemma-4-E4B-it-ultra-uncensored-heretic-Q4_K_M.gguf"
    $BaseModel = "$Root\models\gemma-4-E4B-it-Q4_K_M.gguf"
    $GemmaMmproj = "$Root\models\gemma-4-E4B-mmproj-F16.gguf"

    $IsQwen4 = $false
    $IsUnbound = $false
    $IsMoE26B = $false
    # One model per mode (decided 2026-12-11): the voice chat runs Heretic v2, which kept to the
    # [TOOL:...] tag rules (7/7) where Unbound made up weather/news and skipped the agent tag; its
    # Chinese is blocked by the voice chat's grammar. Agent-only runs Unbound: agent mode sends
    # tools, so that grammar can't be used there, and Unbound writes no Chinese on its own.
    $HasUnbound = (Test-Path $UnboundShard1) -and (Test-Path $UnboundShard2) -and (Test-Path $UnboundMmproj)
    $HasHeretic = (Test-Path $Qwen4Shard1) -and (Test-Path $Qwen4Shard2)
    if ($HasUnbound -and ($AgentOnly -or -not $HasHeretic)) {
        $ModelPath = $UnboundShard1
        $MmprojPath = $UnboundMmproj
        $IsQwen4 = $true
        $IsUnbound = $true
    } elseif ($HasHeretic) {
        $ModelPath = $Qwen4Shard1
        $MmprojPath = $Qwen4Mmproj
        $IsQwen4 = $true
    } elseif (Test-Path $Gemma26BModel) {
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

    # Qwen4 keeps a KV cache on only a few of its layers: 8k -> 32k costs ~260MB VRAM (5.35 -> 5.6GB)
    # at the same ~20 tok/s; a 27.5k-token prompt runs at ~140 tok/s (measured 2026-12-10)
    # Two slots on Qwen4 (voice chat = slot 0, agent = slot 1) in one shared KV pool (--kv-unified),
    # so the voice chat no longer wipes the agent's cached prompt and vice versa. The pool is the
    # agent's 32k plus 4k for the voice chat's ~2-3k prompt.
    $CtxSize = if ($IsQwen4) { "36864" } else { "4096" }
    $Slots = if ($IsQwen4) { "2" } else { "1" }
    # The name the server reports (/v1/models): the model that is actually loaded
    $ModelAlias = if ($IsUnbound) { "Qwen4-35B-A3B-Unbound-v1.2-IQ4_XS" } elseif ($IsQwen4) { "Qwen4-35B-A3B-Heretic-v2-IQ4_XS" } else { [IO.Path]::GetFileNameWithoutExtension($ModelPath) }
    Write-Host "[1/3] 로컬 LLM 시작 ($(Split-Path -Leaf $ModelPath)$(if (-not $AgentOnly) { " + Vision" })) -> http://127.0.0.1:8080" -ForegroundColor Green
    $LlamaArgs = @(
        "-m", $ModelPath,
        "--alias", $ModelAlias,
        "--host", "127.0.0.1",
        "--port", "8080",
        "-fit", "on",
        "-np", $Slots,
        "-c", $CtxSize,
        "--reasoning", "off",
        "--threads", "6",
        "--threads-batch", "10"
    )
    if ($IsQwen4) {
        # Qwen4-35B-A3B UD-IQ4_XS on GTX 1660 Super 6GB + 32GB DDR4 + NVMe SSD:
        # Backbone/KV/mmproj on 6GB VRAM, MoE experts in RAM, Engram table lazy-streamed from NVMe SSD!
        $LlamaArgs += @(
            "--jinja",
            "--kv-unified",
            "--cpu-moe",
            "--load-mode", "mmap",
            "--lazy-mode", "on",
            "-ot", "per_layer_token_embd=CPU",
            # agent-only reads long prompts (tool results) and has the VRAM the vision module and
            # overlay would use: 2048-token batches read 13-16% faster (7.5k tokens 154 -> 179 tok/s,
            # 14k 143 -> 162; measured 2026-12-11), +0.75GB VRAM, same generation speed
            "-ub", $(if ($AgentOnly) { "2048" } else { "1024" })
        )
        if ($IsUnbound) {
            # flash attention + 8-bit KV cache (half the KV VRAM); server-side sampling defaults
            # (the voice chat sends the same temperature/presence penalty per request)
            $LlamaArgs += @("-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "--temp", "0.6", "--presence-penalty", "0.1",
                            "--repeat-penalty", "1.0")
            # agent-only: the model's built-in MTP head drafts 1 token ahead (measured 2026-12-11, standalone):
            #   400-token tables/code 24.6 -> 27.0 tok/s (85% of drafts accepted), +0.4GB VRAM;
            #   short voice replies 23.7 -> 22.0, so it stays off with the voice chat. 3-token drafts
            #   (the default) made voice replies 33% slower; --moe-cache-mib 512/1024 was slower everywhere.
            if ($AgentOnly) { $LlamaArgs += @("--spec-type", "draft-mtp", "--spec-draft-n-max", "1") }
        }
    } elseif ($IsMoE26B) {
        # Split MoE experts onto 32GB DDR4 RAM (--load-mode none prevents Windows cold mmap page-fault stalls!)
        $LlamaArgs += @("--cpu-moe", "--load-mode", "none")
        # -ub 1024 + --swa-full (measured 2026-12-09 on the real prompt, ~2.6k tokens):
        #   next turn 1.9s -> 1.35s, turn after a new [MEM] memory 19.5s -> 6.1s (prefix reused
        #   instead of re-processing everything), cold prompt 18.4s -> 15.7s. Costs ~440MB VRAM
        #   (peak 5.3GB of 6GB with a screen image). -ub 2048 was ~1.4s faster cold but +200MB.
        $LlamaArgs += @("-ub", "1024", "--swa-full")
    }
    # agent-only: the agent never sends images, so no vision module (~0.6-0.9GB VRAM back)
    if ((Test-Path $MmprojPath) -and -not $AgentOnly) {
        $LlamaArgs += @("--mmproj", $MmprojPath, "--image-max-tokens", "280")
        # With --cpu-moe, 26B-A4B uses only ~3.4GB VRAM, leaving ~2.5GB free -> mmproj (1.1GB) fits on GPU!
        # Set $VisionOnGpu = $false only if playing heavy VRAM games alongside.
        $VisionOnGpu = $true
        if (-not $VisionOnGpu) { $LlamaArgs += "--no-mmproj-offload" }
    }
    $LlamaProc = Start-Process -FilePath $LlamaExe -ArgumentList $LlamaArgs -WorkingDirectory "$Root\tools\llama.cpp" -WindowStyle Hidden -PassThru
}

# 1.5. Qwen3-TTS server (:48921) -- only in API mode, it needs the GPU the local LLM would use.
$QwenProc = $null
$QwenPy = "$Root\tools\qwen_tts\.venv\Scripts\python.exe"
if (-not $AgentOnly -and $TtsEngine -eq "qwen" -and -not $UseLocalLlm -and (Test-Path $QwenPy)) {
    if (Test-Health "http://127.0.0.1:48921/health") {
        Write-Host "[1.5/3] Qwen TTS 이미 실행 중 -> 재사용" -ForegroundColor DarkGreen
    } else {
        Write-Host "[1.5/3] Qwen TTS 시작 -> http://127.0.0.1:48921" -ForegroundColor Green
        $QwenProc = Start-Process -FilePath $QwenPy -ArgumentList @("$Root\tools\qwen_tts\server.py") `
            -WorkingDirectory "$Root\tools\qwen_tts" -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput "$Root\tools\qwen_tts\server.log" -RedirectStandardError "$Root\tools\qwen_tts\server.err.log"
    }
}

# 1.6. GPT-SoVITS server (:9880) -- same rule: API mode only, it needs the GPU.
$SovitsProc = $null
$SovitsPy = "$Root\tools\GPT-SoVITS\.venv\Scripts\python.exe"
if (-not $AgentOnly -and $TtsEngine -eq "sovits" -and -not $UseLocalLlm -and (Test-Path $SovitsPy)) {
    try { $null = Invoke-WebRequest "http://127.0.0.1:9880/docs" -UseBasicParsing -TimeoutSec 1; $SovitsUp = $true } catch { $SovitsUp = $false }
    if ($SovitsUp) {
        Write-Host "[1.6/3] GPT-SoVITS 이미 실행 중 -> 재사용" -ForegroundColor DarkGreen
    } else {
        Write-Host "[1.6/3] GPT-SoVITS 시작 -> http://127.0.0.1:9880" -ForegroundColor Green
        $SovitsProc = Start-Process -FilePath $SovitsPy -ArgumentList @("run_api.py") `
            -WorkingDirectory "$Root\tools\GPT-SoVITS" -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput "$Root\tools\GPT-SoVITS\server.log" -RedirectStandardError "$Root\tools\GPT-SoVITS\server.err.log"
    }
}

# 2. Always restart Deepsiki Unified Backend on the user's real interactive desktop
#    (reusing a background/stale backend from another desktop hides browser & app windows!)
$OldBackends = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*deepsiki_app*app.py*" }
if ($OldBackends) {
    Write-Host "[2/3] 기존 딥식이 백엔드 정리 중..." -ForegroundColor Yellow
    foreach ($p in $OldBackends) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Milliseconds 600
}
Write-Host "[2/3] 딥식이 백엔드 시작 -> http://127.0.0.1:48920" -ForegroundColor Green
# the backend skips the voice warm-ups (speech recognition, TTS, OCR) and the PC monitor's
# spoken alerts when nothing is there to speak
$env:DEEPSIKI_AGENT_ONLY = $(if ($AgentOnly) { "1" } else { "" })
$AppProc = Start-Process -FilePath "$Root\voice_bridge\.venv\Scripts\python.exe" -ArgumentList @(
    "$Root\deepsiki_app\backend\app.py"
) -WorkingDirectory "$Root\deepsiki_app\backend" -WindowStyle Hidden -PassThru
Remove-Item Env:DEEPSIKI_AGENT_ONLY -ErrorAction SilentlyContinue

# Wait until BOTH local LLM and backend are genuinely ready
Write-Host "로컬 LLM & 백엔드 준비 대기 중..." -ForegroundColor Yellow
$ready = $false
for ($i = 0; $i -lt 180; $i++) {  # the 26B loads from F: (HDD) in ~1m50s
    if (((-not $UseLocalLlm) -or (Test-Health "http://127.0.0.1:8080/health")) -and (Test-Health "http://127.0.0.1:48920/health")) {
        Write-Host "준비 완료! (${i}초)" -ForegroundColor Green
        $ready = $true
        break
    }
    Start-Sleep -Seconds 1
}
if (-not $ready) {
    Write-Host "경고: 백엔드 응답이 지연되고 있습니다. 오버레이가 자동 재연결을 시도합니다." -ForegroundColor Yellow
}

# 2.4. Cap llama-server's resident RAM. The model is mmapped, so its working set keeps growing
# (21GB+) with clean model-file pages until the PC runs out of free RAM. A hard 12GB working-set
# cap moves the excess to the standby list (still cached, counted as available) instead.
# Measured 2026-12-10: free RAM 0.8GB -> 7.7GB, generation speed unchanged (~20 tok/s).
# Re-measured 2026-12-11 (32k context, 2 slots; ~6.6GB of it is real working memory):
# 12GB and 10GB run the same (~17-19 tok/s, prompt ~42 tok/s) and 10GB frees ~1.6GB more;
# 9GB and 8GB read prompts ~25% slower. Applied after load so loading is not slowed.
# Agent-only gets 18GB: reading a long prompt passes over every expert (~17GB), and at 10GB those
# pages were dropped and fetched again on every pass: a 14k-token prompt read at 108 tok/s capped,
# 163 uncapped (llama-server then holds ~17GB; measured 2026-12-11 with Brave open). The voice
# chat's prompts are short and mostly cached, so it keeps the 10GB that leaves more RAM free.
$LlamaWsCapGB = $(if ($AgentOnly) { 18 } else { 10 })
if ($UseLocalLlm -and $ready) {
    try {
        Add-Type -ErrorAction Stop @"
using System; using System.Runtime.InteropServices;
public static class DeepsikiWs {
  [DllImport("kernel32.dll", SetLastError=true)] public static extern IntPtr OpenProcess(uint a, bool i, int pid);
  [DllImport("kernel32.dll", SetLastError=true)] public static extern bool SetProcessWorkingSetSizeEx(IntPtr h, UIntPtr mn, UIntPtr mx, uint f);
  [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr h);
}
"@
        foreach ($lp in @(Get-Process llama-server -ErrorAction SilentlyContinue)) {
            $h = [DeepsikiWs]::OpenProcess(0x0500, $false, $lp.Id)  # SET_QUOTA | QUERY_INFORMATION
            # flags 0x6 = QUOTA_LIMITS_HARDWS_MIN_DISABLE | QUOTA_LIMITS_HARDWS_MAX_ENABLE
            $ok = [DeepsikiWs]::SetProcessWorkingSetSizeEx($h, [UIntPtr][UInt64]200MB, [UIntPtr]([UInt64]$LlamaWsCapGB * 1GB), 0x6)
            [void][DeepsikiWs]::CloseHandle($h)
            if ($ok) { Write-Host "로컬 LLM 상주 RAM 상한 ${LlamaWsCapGB}GB 적용" -ForegroundColor Green }
        }
    } catch {
        Write-Host "RAM 상한 적용 실패 (계속 진행): $_" -ForegroundColor Yellow
    }
}

# 2.5. Auto-launch Brave with CDP (9222) if no Brave is running yet, so Deepsiki can directly
# control the user's own visible Brave window with full login & ad-blocking!
$CdpReady = $false
try {
    $null = Invoke-RestMethod "http://127.0.0.1:9222/json/version" -TimeoutSec 1
    $CdpReady = $true
} catch {
    $CdpReady = $false
}
if (-not $CdpReady -and -not (Get-Process brave -ErrorAction SilentlyContinue)) {
    $BraveCandidates = @(
        "$env:ProgramFiles\BraveSoftware\Brave-Origin\Application\brave.exe",
        "$env:LOCALAPPDATA\BraveSoftware\Brave-Origin\Application\brave.exe",
        "$env:ProgramFiles\BraveSoftware\Brave-Browser\Application\brave.exe",
        "$env:LOCALAPPDATA\BraveSoftware\Brave-Browser\Application\brave.exe"
    )
    $BraveExe = $BraveCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($BraveExe -and -not $AgentOnly) {
        Write-Host "[2.5/3] Brave Origin (CDP 9222 연동) 실행 -> 본인 창 실시간 조작 가능" -ForegroundColor Green
        # Brave 158 (Chromium 136+) ignores --remote-debugging-port on its default profile, so the
        # everyday profile was copied to C:\Users\melky\BraveDeepsiki (the taskbar shortcut uses it too).
        Start-Process -FilePath $BraveExe -ArgumentList @(
            '--user-data-dir="C:\Users\melky\BraveDeepsiki"', "--remote-debugging-port=9222"
        )
    }
}

# 3a. Agent only: open agent mode as an app window and leave everything running
if ($AgentOnly) {
    $AgentUrl = "http://127.0.0.1:48920/agent"
    $BraveExe = @(
        "$env:ProgramFiles\BraveSoftware\Brave-Origin\Application\brave.exe",
        "$env:LOCALAPPDATA\BraveSoftware\Brave-Origin\Application\brave.exe",
        "$env:ProgramFiles\BraveSoftware\Brave-Browser\Application\brave.exe",
        "$env:LOCALAPPDATA\BraveSoftware\Brave-Browser\Application\brave.exe"
    ) | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($BraveExe) {
        # the same profile and CDP port as the agent's browser tools, so this is also the window
        # they can see and drive; --app gives it its own window without tabs or address bar
        Start-Process -FilePath $BraveExe -ArgumentList @(
            '--user-data-dir="C:\Users\melky\BraveDeepsiki"', "--remote-debugging-port=9222", "--app=$AgentUrl"
        )
    } else {
        Start-Process $AgentUrl
    }
    Write-Host "에이전트 모드 실행 완료 -> $AgentUrl (끄기: 바탕화면 '딥식이 끄기')" -ForegroundColor Green
    exit 0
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
        if ($QwenProc -and !$QwenProc.HasExited) { Stop-Process -Id $QwenProc.Id -Force -ErrorAction SilentlyContinue }
        if ($SovitsProc -and !$SovitsProc.HasExited) { Stop-Process -Id $SovitsProc.Id -Force -ErrorAction SilentlyContinue }
    }
}
