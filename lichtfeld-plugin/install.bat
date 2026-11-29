@echo off
setlocal
set "SRC=%~dp0splatrail_prep"
set "DEST=%USERPROFILE%\.lichtfeld\plugins\splatrail_prep"

if not exist "%SRC%\pyproject.toml" (
  echo Cannot find the splatrail_prep folder next to this file.
  pause
  exit /b 1
)

echo Installing Splatrail Prep to:
echo   %DEST%
robocopy "%SRC%" "%DEST%" /E /NFL /NDL /NJH /NJS /XD __pycache__
if %ERRORLEVEL% GEQ 8 (
  echo Copy failed.
  pause
  exit /b 1
)

echo.
echo Done. Restart LichtFeld Studio and look for the "Splatrail Prep" tab.
echo To uninstall, delete the folder above.
pause
