@echo off
rem Called from the hooks of AI apps. See end_work.py.
setlocal
set "WORK_PYTHON="
call :check "%EVENTSCENEMASTER_PYTHON%"
call :check "%~dp0..\.venv\Scripts\python.exe"
call :check python.exe
call :check py.exe
rem Nothing can be locked without Python.
if not defined WORK_PYTHON exit /b 0
"%WORK_PYTHON%" -I -X utf8 "%~dp0end_work.py" %*
if not errorlevel 1 exit /b 0
rem Never return 2, because AI apps treat it as a request to continue.
exit /b 1

:check
if defined WORK_PYTHON exit /b 0
if "%~1"=="" exit /b 0
"%~1" -I -c "" >nul 2>&1
if not errorlevel 1 set "WORK_PYTHON=%~1"
exit /b 0
