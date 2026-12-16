@echo off
cd /d "%~dp0"
python server.py --port 8787 --game --game-budget 200 --game-budget-approval user-20261021-200
pause
