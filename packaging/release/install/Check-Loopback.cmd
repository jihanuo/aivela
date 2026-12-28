@echo off
setlocal
"%~dp0brain\python\python.exe" -I -B "%~dp0check_loopback.py"
set RC=%ERRORLEVEL%
if /I not "%~1"=="--quiet" pause
exit /b %RC%
