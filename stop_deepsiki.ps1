# Turn 딥식이 off completely: overlay, backend, local LLM (frees its VRAM and RAM), TTS servers,
# and the push-to-talk hook. Brave is the user's own browser and is left alone.
# Run by the tray menu ("딥식이 완전히 끄기") and the desktop shortcut (stop_deepsiki.vbs).
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$stopped = @()

function Stop-DeepsikiProcs([string]$Label, $Procs) {
    foreach ($p in @($Procs)) {
        if ($null -eq $p) { continue }
        $id = if ($p.ProcessId) { $p.ProcessId } else { $p.Id }
        try { Stop-Process -Id $id -Force -ErrorAction Stop; $script:stopped += "$Label($id)" } catch {}
    }
}

$all = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
$mine = { param($cmd) $cmd -and $cmd -like "*$Root*" }

# the launcher waits on the overlay; stop it first so it does not run its own cleanup halfway
Stop-DeepsikiProcs "launcher" ($all | Where-Object { $_.Name -eq 'powershell.exe' -and $_.CommandLine -like '*start_deepsiki.ps1*' })
Stop-DeepsikiProcs "ptt" ($all | Where-Object { $_.Name -eq 'powershell.exe' -and $_.CommandLine -like '*ptt_hook.ps1*' })
Stop-DeepsikiProcs "overlay" ($all | Where-Object { $_.Name -eq 'electron.exe' -and (& $mine $_.ExecutablePath) })
Stop-DeepsikiProcs "backend" ($all | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*deepsiki_app*app.py*' })
Stop-DeepsikiProcs "tts" ($all | Where-Object { $_.Name -eq 'python.exe' -and ($_.CommandLine -like '*qwen_tts*server.py*' -or $_.CommandLine -like '*GPT-SoVITS*run_api.py*') })
Stop-DeepsikiProcs "llm" ($all | Where-Object { $_.Name -eq 'llama-server.exe' -and (& $mine $_.ExecutablePath) })

$msg = if ($stopped) { "딥식이를 껐습니다: " + ($stopped -join ", ") } else { "켜져 있는 딥식이가 없습니다." }
"$(Get-Date -Format 'MM-dd HH:mm:ss') $msg" | Out-File -Append -Encoding utf8 "$Root\deepsiki_app\data\stop.log"
Write-Host $msg
