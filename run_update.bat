@echo off
rem Daily JobRadar data refresh. Usage: run_update.bat [path\to\python.exe]
rem Appends to data\update.log; exit code is build_data.py's (non-zero = failed, old data kept).
cd /d "%~dp0"
set "PY=%~1"
if "%PY%"=="" set "PY=python"
echo [%date% %time%] update started>> data\update.log
"%PY%" build_data.py>> data\update.log 2>&1
set "RC=%errorlevel%"
rem Follow-up steps: their failures are logged but do not change the exit code above.
rem  - bilingual names + cross-language duplicate leads; - companies closed per the registry / dead websites (needs 3 daily runs, 14+ days apart, to condemn a site)
"%PY%" bilingual.py names>> data\update.log 2>&1
"%PY%" detect_closed.py>> data\update.log 2>&1
echo [%date% %time%] update finished, exit code %RC%>> data\update.log
exit /b %RC%
