@echo off
cd /d "%~dp0"
python -m veyl.merge_window %*
if errorlevel 1 pause
