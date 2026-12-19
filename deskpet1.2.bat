@echo off
chcp 65001 >nul
title DeskPet 1.2
setlocal EnableExtensions

set "HERE=%~dp0"
set "PY="

rem --- LLM/TTS/ASR endpoints are domestic: a dead local proxy must not break chat
set "NO_PROXY=%NO_PROXY%,dashscope.aliyuncs.com,*.aliyuncs.com"
set "no_proxy=%NO_PROXY%"

rem --- 1) explicit override: set DESKPET_PYTHON to a python.exe that has live2d + PyQt5
if defined DESKPET_PYTHON if exist "%DESKPET_PYTHON%" set "PY=%DESKPET_PYTHON%"

rem --- 2) project-local venv (this dir, then parent dir)
if not defined PY if exist "%HERE%.venv\Scripts\python.exe" set "PY=%HERE%.venv\Scripts\python.exe"
if not defined PY if exist "%HERE%..\.venv\Scripts\python.exe" set "PY=%HERE%..\.venv\Scripts\python.exe"

rem --- 3) per-user venv
if not defined PY if exist "%USERPROFILE%\.venvs\OpenPets\Scripts\python.exe" set "PY=%USERPROFILE%\.venvs\OpenPets\Scripts\python.exe"

rem --- 4) last resort: python.exe found on PATH
if not defined PY for %%I in (python.exe) do set "PY=%%~$PATH:I"

if not defined PY (
    echo [DeskPet 1.2] ERROR: no python interpreter found.
    echo   Install Python 3.8-3.12 with live2d-py and PyQt5,
    echo   or set DESKPET_PYTHON to the venv python.exe.
    pause
    endlocal & exit /b 1
)

echo [DeskPet 1.2] python: %PY%

rem --- verify the chosen interpreter really has the Live2D runtime
"%PY%" -c "import live2d, PyQt5.QtWidgets" >nul 2>nul
if errorlevel 1 goto :nodeps

set "PYTHONIOENCODING=utf-8"
cd /d "%HERE%"
"%PY%" "%HERE%deskpet1.2.py" %*
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" (
    echo.
    echo [DeskPet 1.2] exit code %CODE%
    pause
)
endlocal & exit /b %CODE%

:nodeps
echo [DeskPet 1.2] ERROR: this interpreter cannot import live2d / PyQt5:
echo   %PY%
echo   Fix: set DESKPET_PYTHON=path\to\venv\Scripts\python.exe
echo        or: "%PY%" -m pip install live2d-py PyQt5
pause
endlocal & exit /b 1
