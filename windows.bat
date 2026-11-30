@echo off
rem Start SquidWings on Windows, without activating the venv. The Go gateway is the default:
rem it serves the page itself and passes the rest to Python (docs\GO_MIGRATION.md).
rem   windows.bat                web UI on http://127.0.0.1:8080 through the Go gateway
rem   windows.bat --tunnel       the same plus a public link for your phone (Cloudflare); the link also goes to Telegram
rem   windows.bat --port 9000    any gateway option (windows.bat -h for the list)
rem   windows.bat web [options]  the Python server alone, without the gateway
rem   windows.bat chat           terminal chat
rem   windows.bat addon list     any other main.py command and its options
rem Without Go (and no built gateway) the Python server runs alone.
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Belum ada .venv, menyiapkan dulu ^(sekali saja^)...
  py -3 scripts\setup.py || python scripts\setup.py || exit /b 1
)
set "FIRST=%~1"
if "%FIRST%"=="" goto gateway
if /i "%FIRST%"=="go" (
  shift
  goto gateway
)
if "%FIRST:~0,1%"=="-" goto gateway
".venv\Scripts\python.exe" main.py %*
exit /b %ERRORLEVEL%
:gateway
set "REST="
:collect
if "%~1"=="" goto build
set "REST=%REST% %1"
shift
goto collect
:build
where go >/dev/null 2>/dev/null && (
  pushd go
  go build -trimpath -o bin\squidwings.exe .\cmd\squidwings
  popd
)
if exist "go\bin\squidwings.exe" (
  "go\bin\squidwings.exe" -root "%CD%"%REST%
  exit /b %ERRORLEVEL%
)
echo Go belum terpasang, jadi server Python jalan sendiri tanpa gateway. Pasang Go dari https://go.dev/dl supaya lebih cepat.
".venv\Scripts\python.exe" main.py web%REST%
exit /b %ERRORLEVEL%
