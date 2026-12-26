@echo off
setlocal DisableDelayedExpansion
set "PROJECT=%~f1"
pushd "%~dp0" || exit /b 1

set "GUI_PYTHON="
call :CheckPython "%EVENTSCENEMASTER_PYTHON%"
call :CheckPython "%~dp0.venv\Scripts\python.exe"
call :CheckPython "python.exe"
call :CheckPython "py.exe"
call :CheckPython "%~dp0..\SpriteMaster\.venv315\Scripts\python.exe"
if not defined GUI_PYTHON (
    echo Python with PySide6 was not found.
    echo Install requirements-preview.txt in .venv or set EVENTSCENEMASTER_PYTHON to python.exe.
    goto Failed
)

if defined PROJECT goto Given
"%GUI_PYTHON%" -m event_scene_master editor
if errorlevel 1 goto Failed
popd
exit /b 0

:Given
"%GUI_PYTHON%" -m event_scene_master --project "%PROJECT%" editor --initialize
if errorlevel 1 goto Failed

popd
exit /b 0

:Failed
pause
popd
exit /b 1

:CheckPython
if defined GUI_PYTHON exit /b 0
if "%~1"=="" exit /b 0
"%~1" -c "from PySide6 import QtWidgets, QtMultimedia" >nul 2>&1
if not errorlevel 1 set "GUI_PYTHON=%~1"
exit /b 0
