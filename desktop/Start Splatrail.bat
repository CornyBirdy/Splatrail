@echo off
rem Start Splatrail from source with one double-click.
rem First start: makes a private Python environment in %LOCALAPPDATA%\Splatrail\venv and installs what the
rem app needs (a few minutes, about 600 MB). Later starts open the window straight away.
setlocal
cd /d "%~dp0"

if exist "%~dp0Splatrail.exe" (
    start "" "%~dp0Splatrail.exe"
    exit /b 0
)

set "VENV=%LOCALAPPDATA%\Splatrail\venv"
set "STAMP=%VENV%\splatrail-requirements.txt"

if exist "%VENV%\Scripts\pythonw.exe" (
    fc /b "requirements.txt" "%STAMP%" >nul 2>nul && goto run
)

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
    where python >nul 2>nul && python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=python"
)
if not defined PY (
    echo Splatrail needs Python 3.10 or newer, which is not installed.
    choice /m "Install Python 3.12 now with winget"
    if errorlevel 2 (
        echo Get it from https://www.python.org/downloads/ or use the portable zip, then start this again.
        pause
        exit /b 1
    )
    winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
    echo.
    echo Python is installed. Close this window and double-click "Start Splatrail.bat" again.
    pause
    exit /b 0
)

echo Setting up Splatrail (first start only, a few minutes)...
if not exist "%VENV%\Scripts\python.exe" %PY% -m venv "%VENV%"
if errorlevel 1 goto failed
"%VENV%\Scripts\python.exe" -m pip install --upgrade pip >nul
"%VENV%\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
copy /y "requirements.txt" "%STAMP%" >nul

:run
start "" "%VENV%\Scripts\pythonw.exe" "%~dp0splatrail_app.py"
exit /b 0

:failed
echo.
echo Setup failed. The messages above say why; a network problem is the usual cause. Try again, or use
echo the portable zip from https://github.com/CornyBirdy/Splatrail/releases
pause
exit /b 1
