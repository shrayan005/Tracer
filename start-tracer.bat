@echo off
rem Double-click to start Tracer (API + worker + web app in WSL) and open it in the browser.
rem Close this window (or press Ctrl+C in it) to stop everything.
title Tracer
start "" cmd /c "timeout /t 6 /nobreak >nul & start http://localhost:5173"
wsl -e bash -lc "/mnt/c/Users/Dell/Desktop/LLM/start.sh"
