@echo off
setlocal
pushd "%~dp0..\.."
if not exist ".venv\Scripts\python.exe" (
    echo Python environment missing. See app\studio\README.md
    pause
    popd
    exit /b 1
)
".venv\Scripts\python.exe" -X utf8 -m app.studio --open %*
if errorlevel 1 pause
popd
