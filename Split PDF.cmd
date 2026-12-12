@echo off
cd /d "%~dp0"
python -m veyl.split_window %*
if errorlevel 1 pause
