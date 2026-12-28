@echo off
REM droidbridge launcher (Windows cmd.exe)
setlocal
set HERE=%~dp0
set PYTHONPATH=%HERE%;%PYTHONPATH%
if exist "%HERE%dist\droidbridge.exe" (
  "%HERE%dist\droidbridge.exe" %*
  exit /b %ERRORLEVEL%
)
where python >nul 2>nul && (python -m droidbridge %* & exit /b %ERRORLEVEL%)
where py >nul 2>nul && (py -3 -m droidbridge %* & exit /b %ERRORLEVEL%)
echo Python 3.8+ not found. Install it from python.org. 1>&2
exit /b 1
