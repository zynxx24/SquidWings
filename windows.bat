@echo off
rem Start SquidWings on Windows, without activating the venv. Before the web UI or the chat starts,
rem scripts\launch.py stops the older SquidWings session on its ports, gets the newest SquidWings and
rem skills from GitHub, and builds what is compiled: the Rust core of the harness (required since the move
rem to Rust), the Go gateway and the Rust worker; then it runs. On a developer's checkout (git config
rem squidwings.dev true, or SQUIDWINGS_DEV=1) nothing is pulled.
rem   windows.bat                web UI on http://127.0.0.1:8080 through the Go gateway
rem   windows.bat --tunnel       the same plus a public link for your phone (Cloudflare); the link also goes to Telegram
rem   windows.bat --port 9000    any gateway option (windows.bat -h for the list)
rem   windows.bat web [options]  the Python server alone, without the gateway
rem   windows.bat chat           terminal chat
rem   windows.bat check          the tools this machine has, their versions, and what is built
rem   windows.bat setup          set up again: packages and builds (after installing Rust or Go, for one)
rem   windows.bat tools          the programs video, audio and render use (ffmpeg, Node, HyperFrames)
rem   windows.bat addon list     any other main.py command and its options (no update, no build)
rem Without Go (and no built gateway) the Python server runs alone. Without Rust it does not start: it
rem says what to install. The first run makes .venv, installs requirements and builds (scripts\setup.py).
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
set "FIRST=%~1"
if /i "%FIRST%"=="setup" goto setup
if /i "%FIRST%"=="check" goto check

if exist "%PY%" goto mode
echo Belum ada .venv, menyiapkan dulu (sekali saja)...
call :base_python || exit /b 1
%BASE_EXE% %BASE_ARG% scripts\setup.py
if errorlevel 1 goto setup_incomplete

:mode
set "MODE=other"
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
rem One line, so cmd has read it whole before an update rewrites this file: 4 means no Rust core can be
rem built (launch.py said what to install); 3 means new code, and the launcher starts again on it.
"%PY%" scripts\launch.py prepare %MODE% %* & if errorlevel 4 (exit /b 1) else if errorlevel 3 if not defined SQUIDWINGS_LAUNCH_UPDATED (set "SQUIDWINGS_LAUNCH_UPDATED=1" & "%~f0" %*)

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

:setup
call :after_first %*
if not exist "%PY%" goto setup_base
"%PY%" scripts\setup.py%REST%
exit /b %ERRORLEVEL%
:setup_base
call :base_python || exit /b 1
%BASE_EXE% %BASE_ARG% scripts\setup.py%REST%
exit /b %ERRORLEVEL%

:setup_incomplete
echo Setup belum lengkap: lihat yang perlu dipasang di atas, lalu jalankan windows.bat lagi.
exit /b 1

:check
if not exist "%PY%" goto check_base
"%PY%" scripts\launch.py check
exit /b %ERRORLEVEL%
:check_base
call :base_python || exit /b 1
%BASE_EXE% %BASE_ARG% scripts\toolchain.py
exit /b %ERRORLEVEL%

rem The arguments after the first one, in REST.
:after_first
set "REST="
shift
:after_first_next
if "%~1"=="" exit /b 0
set "REST=%REST% %1"
shift
goto after_first_next

rem A Python 3.12 or newer to make .venv with: the py launcher's newest, else python on PATH.
:base_python
for %%V in (3.14 3.13 3.12) do (
  py -%%V -c "import sys" >nul 2>&1 && (set "BASE_EXE=py" & set "BASE_ARG=-%%V" & exit /b 0)
)
python -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>&1 && (set "BASE_EXE=python" & set "BASE_ARG=" & exit /b 0)
echo Butuh Python 3.12 atau lebih baru. Pasang dari https://www.python.org/downloads atau: winget install --id Python.Python.3.13 -e
exit /b 1
