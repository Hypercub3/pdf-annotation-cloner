@echo off
setlocal
set "APP_DIR=%~dp0"
if exist "%APP_DIR%.venv\Scripts\pythonw.exe" (
    start "" "%APP_DIR%.venv\Scripts\pythonw.exe" -m pdf_cloner.gui.app %*
) else if exist "%APP_DIR%.venv\Scripts\python.exe" (
    set "PYTHONPATH=%APP_DIR%src"
    "%APP_DIR%.venv\Scripts\python.exe" -m pdf_cloner.gui.app %*
) else (
    set "PYTHONPATH=%APP_DIR%src"
    python -m pdf_cloner.gui.app %*
)
