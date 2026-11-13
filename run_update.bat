@echo off
rem Daily JobRadar data refresh. Usage: run_update.bat [path\to\python.exe]
rem Appends to data\update.log; exit code is build_data.py's (non-zero = failed, old data kept).
cd /d "%~dp0"
set "PY=%~1"
if "%PY%"=="" set "PY=python"
echo [%date% %time%] update started>> data\update.log
"%PY%" build_data.py>> data\update.log 2>&1
set "RC=%errorlevel%"
echo [%date% %time%] update finished, exit code %RC%>> data\update.log
exit /b %RC%
