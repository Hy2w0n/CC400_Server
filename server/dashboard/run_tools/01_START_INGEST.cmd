@echo off
setlocal
set "CC_PYTHON=%~dp0..\venv\Scripts\python.exe"
if not exist "%CC_PYTHON%" (
  echo Project venv Python was not found. Keep run_tools inside coldchain_dashboard.
  if /I not "%~1"=="--no-pause" pause
  exit /b 1
)
"%CC_PYTHON%" -X utf8 -B "%~dp0coldchain_operator.py" ingest-start %2
set "CC_EXIT=%ERRORLEVEL%"
echo.
if /I not "%~1"=="--no-pause" pause
exit /b %CC_EXIT%
