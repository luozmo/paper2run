@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || goto failed
if not exist "runtime\python.exe" goto missing
if not exist "launch.py" goto missing
"runtime\python.exe" -I -B -X utf8 "launch.py" %*
set "status=%errorlevel%"
popd
if "%status%"=="0" exit /b 0
goto failed
:missing
popd
:failed
echo Paper2Run could not start. Extract the entire ZIP to a writable folder. See README.txt.
if "%~1"=="" pause
exit /b 1
