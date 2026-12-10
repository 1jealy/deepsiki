' Double-click (or the desktop shortcut "딥식이 끄기") to turn 딥식이 off without a console window.
Set fso = CreateObject("Scripting.FileSystemObject")
root = fso.GetParentFolderName(WScript.ScriptFullName)
cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & root & "\stop_deepsiki.ps1"""
CreateObject("WScript.Shell").Run cmd, 0, False
