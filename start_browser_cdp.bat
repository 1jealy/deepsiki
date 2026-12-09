@echo off
REM Launch Brave/Chrome with CDP port 9222 so Deepsiki can control your active tabs directly.
setlocal
if exist "%ProgramFiles%\BraveSoftware\Brave-Origin\Application\brave.exe" (
    start "" "%ProgramFiles%\BraveSoftware\Brave-Origin\Application\brave.exe" --remote-debugging-port=9222
    exit /b 0
)
if exist "%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe" (
    start "" "%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe" --remote-debugging-port=9222
    exit /b 0
)
if exist "%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe" (
    start "" "%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe" --remote-debugging-port=9222
    exit /b 0
)
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" (
    start "" "%ProgramFiles%\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222
    exit /b 0
)
start "" msedge --remote-debugging-port=9222
