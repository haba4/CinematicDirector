@echo off
setlocal
py -3.12 -B -X utf8 "%~dp0director.py" %*
set "result=%errorlevel%"
if not "%result%"=="0" if "%~1"=="" pause
exit /b %result%
