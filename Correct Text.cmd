@echo off
cd /d "%~dp0"
python -m veyl.page_editor_window --correct-text %*
if errorlevel 1 pause
