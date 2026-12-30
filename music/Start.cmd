@echo off
py -3.12 -B -X utf8 "%~dp0..\director.py" music %*
exit /b %errorlevel%
