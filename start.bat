@echo off
rem Local Work Assistant launcher for Windows.
rem IMPORTANT: keep this file ASCII-only and CRLF. Do not add a UTF-8 BOM.
setlocal EnableExtensions

cd /d "%~dp0"
if errorlevel 1 (
  echo [ERROR] Cannot enter the application folder:
  echo   "%~dp0"
  goto :fail
)

rem Make Python's Chinese console output readable on Windows.
chcp 65001 >nul 2>&1
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

set "APP_DIR=%~dp0"
set "VENV_DIR=%APP_DIR%.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "PY_CMD="

rem Prefer the py launcher, then python, then python3. All must be 3.10+.
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3"
if defined PY_CMD goto :python_found

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=python"
if defined PY_CMD goto :python_found

python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=python3"
if defined PY_CMD goto :python_found

echo [ERROR] Python 3.10 or newer was not found.
echo Install Python from https://www.python.org/downloads/
echo During installation, enable "Add Python to PATH".
goto :fail

:python_found
echo Using Python: %PY_CMD%

if exist "%VENV_PY%" (
  "%VENV_PY%" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
  if errorlevel 1 (
    echo Existing .venv uses an old Python. Rebuilding it...
    rmdir /s /q "%VENV_DIR%"
    if exist "%VENV_PY%" (
      echo [ERROR] Could not rebuild .venv. Close any program using it,
      echo then delete the .venv folder manually and run start.bat again.
      goto :fail
    )
  )
)

if not exist "%VENV_PY%" (
  echo Creating the virtual environment. This only happens once...
  call %PY_CMD% -m venv "%VENV_DIR%"
  if errorlevel 1 (
    echo [ERROR] Failed to create .venv.
    echo Reinstall Python with the venv component enabled, then retry.
    goto :fail
  )
)

if not exist "%VENV_DIR%\installed" (
  echo Installing dependencies. The first run needs internet access...
  call "%VENV_PY%" -m pip install --disable-pip-version-check --upgrade pip
  call "%VENV_PY%" -m pip install --disable-pip-version-check -r "%APP_DIR%requirements.txt"
  if errorlevel 1 (
    echo [ERROR] Dependency installation failed.
    echo Check your network and try again. In mainland China, try:
    echo   "%VENV_PY%" -m pip install -r "%APP_DIR%requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
    goto :fail
  )
  > "%VENV_DIR%\installed" echo ok
)

echo Starting Local Work Assistant at http://localhost:8787
echo Press Ctrl+C or close this window to stop the service.
"%VENV_PY%" "%APP_DIR%run.py"
set "CODE=%ERRORLEVEL%"
echo.
echo Service stopped with exit code %CODE%.
pause
exit /b %CODE%

:fail
echo.
echo Startup failed. Read the error above, then see the troubleshooting guide in the docs folder.
pause
exit /b 1
