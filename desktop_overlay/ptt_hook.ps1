# Push-to-talk key watcher for the overlay (started hidden by main.js).
# Electron's globalShortcut cannot bind a lone modifier such as Right Ctrl and never reports key
# releases, so this polls the key state and prints "down" / "up" on stdout.
# Right Ctrl is VK_RCONTROL (0xA3); on Korean keyboards the same physical key often sends
# VK_HANJA (0x19) instead, so either one counts.
$sig = '[DllImport("user32.dll")] public static extern short GetAsyncKeyState(int vKey);'
$k = Add-Type -MemberDefinition $sig -Name PttKeys -Namespace Deepsiki -PassThru
$was = $false
while ($true) {
    $now = (($k::GetAsyncKeyState(0xA3) -band 0x8000) -ne 0) -or (($k::GetAsyncKeyState(0x19) -band 0x8000) -ne 0)
    if ($now -ne $was) {
        if ($now) { [Console]::Out.WriteLine("down") } else { [Console]::Out.WriteLine("up") }
        [Console]::Out.Flush()
        $was = $now
    }
    Start-Sleep -Milliseconds 25
}
