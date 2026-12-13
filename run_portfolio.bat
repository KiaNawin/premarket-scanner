@echo off
REM Daily portfolio analysis -> output\YYYY-MM-DD\ and alerts to Telegram.
REM Scheduled by Windows Task Scheduler (see README). Runs from this file's own folder.
cd /d "%~dp0"
if not exist output mkdir output
echo ===== %date% %time% >> output\portfolio_run.log
REM Older quarters from Webull (weekly per stock; separate venv; never stops the run below)
if exist "%USERPROFILE%\webull-venv\Scripts\python.exe" "%USERPROFILE%\webull-venv\Scripts\python.exe" tools\webull_fin_fetch.py >> output\portfolio_run.log 2>&1
python -m portfolio_stage run --telegram >> output\portfolio_run.log 2>&1
