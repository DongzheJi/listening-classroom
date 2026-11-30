@echo off
setlocal
pushd "%~dp0" || exit /b 1
if not exist "runtime\python\python.exe" (
  echo Please extract the entire ListeningClassroom folder from the ZIP first.
  pause
  popd
  exit /b 1
)
".\runtime\python\python.exe" -X utf8 -B ".\app.py" %*
set "LISTENING_EXIT=%ERRORLEVEL%"
if not "%LISTENING_EXIT%"=="0" pause
popd
exit /b %LISTENING_EXIT%
