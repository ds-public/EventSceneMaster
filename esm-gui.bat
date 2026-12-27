@echo off
rem For people. Pass a project folder or its .esm.json file, or nothing to choose one.
setlocal
set "ESM_PYTHON=%~dp0.venv\Scripts\python.exe"
set "ESM_WINDOW=%~dp0.venv\Scripts\pythonw.exe"
set "ESM_FOUND="
for /f "delims=" %%P in ('%SystemRoot%\System32\where.exe $PATH:python 2^>nul') do if not defined ESM_FOUND set "ESM_FOUND=%%P"
if not exist "%ESM_WINDOW%" goto not_ready
rem pythonw.exe shows no error, so check the environment first.
"%ESM_PYTHON%" -I -c "" >nul 2>&1
if not "%ERRORLEVEL%"=="0" goto broken

rem Find the package here without changing the current folder, so that relative paths keep working.
set "PYTHONPATH=%~dp0"
if "%~1"=="" goto no_file
start "" "%ESM_WINDOW%" -P -X utf8 -m event_scene_master.gui "%~f1"
goto started

:no_file
start "" "%ESM_WINDOW%" -P -X utf8 -m event_scene_master.gui

:started
if defined ESM_FOUND exit /b 0
call :show_python
pause
exit /b 0

:not_ready
call :show_python
echo Run setup.bat first.
pause
exit /b 4

:broken
call :show_python
echo The Python used to create .venv was not found. Run setup.bat again.
pause
exit /b 4

:show_python
if defined ESM_FOUND echo Python on PATH: "%ESM_FOUND%"
if not defined ESM_FOUND echo WARNING: Python was not found on PATH.
exit /b 0
