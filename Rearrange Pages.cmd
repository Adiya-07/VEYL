@echo off
cd /d "%~dp0"
python -m veyl.page_editor_window %*
if errorlevel 1 pause
