@echo off
setlocal
cd /d "%~dp0"
set "DESP_PY=%USERPROFILE%\.despachador-bos\venv\Scripts\python.exe"
if not exist "%DESP_PY%" set "DESP_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%DESP_PY%" set "DESP_PY=%~dp0..\raspador_sisp_GIT2\.venv\Scripts\python.exe"
if not exist "%DESP_PY%" set "DESP_PY=python"
"%DESP_PY%" -m streamlit run app.py --server.address localhost
if errorlevel 1 pause
