' Agent mode only (no overlay): local LLM + backend, then agent mode in a Brave app window.
' The desktop shortcut "딥식이 에이전트" runs this; "딥식이 끄기" turns it off.
Set fso = CreateObject("Scripting.FileSystemObject")
root = fso.GetParentFolderName(WScript.ScriptFullName)
cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & root & "\start_deepsiki.ps1"" -AgentOnly"
CreateObject("WScript.Shell").Run cmd, 0, False
