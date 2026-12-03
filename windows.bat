@echo off
rem Start SquidWings on Windows, without activating the venv. Before the web UI or the chat starts,
rem scripts\launch.py stops the older SquidWings session on its ports, gets the newest SquidWings and
rem skills from GitHub, and builds the Go gateway and the Rust worker; then it runs. On a developer's
rem checkout (git config squidwings.dev true, or SQUIDWINGS_DEV=1) nothing is pulled.
rem   windows.bat                web UI on http://127.0.0.1:8080 through the Go gateway
rem   windows.bat --tunnel       the same plus a public link for your phone (Cloudflare); the link also goes to Telegram
rem   windows.bat --port 9000    any gateway option (windows.bat -h for the list)
rem   windows.bat web [options]  the Python server alone, without the gateway
rem   windows.bat chat           terminal chat
rem   windows.bat addon list     any other main.py command and its options (no update, no build)
rem Without Go (and no built gateway) the Python server runs alone.
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Belum ada .venv, menyiapkan dulu ^(sekali saja^)...
  py -3 scripts\setup.py || python scripts\setup.py || exit /b 1
)

set "MODE=other"
set "FIRST=%~1"
if "%FIRST%"=="" goto gateway_mode
if /i "%FIRST%"=="go" goto gateway_mode
if "%FIRST:~0,1%"=="-" goto gateway_mode
if /i "%FIRST%"=="web" set "MODE=web"
if /i "%FIRST%"=="chat" set "MODE=chat"
goto prepare
:gateway_mode
set "MODE=gateway"

:prepare
if "%MODE%"=="other" goto flags
rem One line, so cmd has read it whole before an update rewrites this file; after an update the
rem launcher starts again on the new code.
"%PY%" scripts\launch.py prepare %MODE% %* & if errorlevel 3 if not defined SQUIDWINGS_LAUNCH_UPDATED (set "SQUIDWINGS_LAUNCH_UPDATED=1" & "%~f0" %*)

:flags
rem A developer's checkout does not pull from GitHub at start either.
set "GOFLAG="
set "PYFLAG="
"%PY%" scripts\launch.py dev
if not errorlevel 1 (
  set "GOFLAG= -no-update"
  set "PYFLAG=--no-update "
)
if "%MODE%"=="gateway" goto gateway
"%PY%" main.py %PYFLAG%%*
exit /b %ERRORLEVEL%

:gateway
if /i "%FIRST%"=="go" shift
set "REST="
:collect
if "%~1"=="" goto start
set "REST=%REST% %1"
shift
goto collect
:start
if not exist "go\bin\squidwings.exe" goto python_web
"go\bin\squidwings.exe" -root "%CD%"%GOFLAG%%REST%
exit /b %ERRORLEVEL%
:python_web
"%PY%" main.py %PYFLAG%web%REST%
exit /b %ERRORLEVEL%
