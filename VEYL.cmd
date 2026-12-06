@echo off
cd /d "%~dp0"
python -m veyl.window %*
if errorlevel 1 pause
