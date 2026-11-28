@echo off
rem Double-click, or drag an Osmo 360 equirectangular .mp4 onto this file.
rem Extra options pass through, e.g.:  prep_osmo360.bat clip.mp4 -Views 8 -Interval 0.5 -Mask
setlocal
set "HERE=%~dp0"
if exist "%HERE%ffmpeg.exe" set "PATH=%HERE%;%PATH%"
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo ffmpeg not found. Install it with:  winget install Gyan.FFmpeg
  echo Then reopen this window, or put ffmpeg.exe next to this file.
  pause
  exit /b 1
)
if not "%~1"=="" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%HERE%prep_osmo360.ps1" -Video "%~1" %2 %3 %4 %5 %6 %7 %8 %9
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%HERE%prep_osmo360.ps1"
)
echo.
pause
