@echo off
rem Start SquidWings on Windows, without activating the venv:
rem   windows.bat                web UI on http://127.0.0.1:8080
rem   windows.bat --tunnel       web UI plus a public link for your phone (Cloudflare); the link also goes to Telegram
rem   windows.bat --port 9000    any web option (windows.bat web --help for the list)
rem   windows.bat chat           terminal chat
rem   windows.bat go             the same app through the Go gateway (docs\GO_MIGRATION.md)
rem   windows.bat addon list     any other main.py command and its options
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Belum ada .venv, menyiapkan dulu ^(sekali saja^)...
  py -3 scripts\setup.py || python scripts\setup.py || exit /b 1
)
set "FIRST=%~1"
if "%FIRST%"=="" goto web
if /i "%FIRST%"=="go" goto gateway
if /i "%FIRST%"=="-h" goto main
if /i "%FIRST%"=="--help" goto main
if "%FIRST:~0,1%"=="-" goto web
:main
".venv\Scripts\python.exe" main.py %*
exit /b %ERRORLEVEL%
:web
".venv\Scripts\python.exe" main.py web %*
exit /b %ERRORLEVEL%
:gateway
echo %* | findstr /i /c:"-tunnel" >nul && (
  echo Gateway Go belum mendukung --tunnel ^(access PIN masih di Python^). Pakai: windows.bat --tunnel
  exit /b 2
)
where go >nul 2>nul || (
  echo Go belum terpasang. Pasang dari https://go.dev/dl, atau pakai windows.bat ^(Python saja^).
  exit /b 1
)
shift
echo Membangun gateway Go...
pushd go
go build -trimpath -o bin\squidwings.exe .\cmd\squidwings || (popd & exit /b 1)
popd
set "REST="
:collect
if "%~1"=="" goto rungo
set "REST=%REST% %1"
shift
goto collect
:rungo
go\bin\squidwings.exe -root "%CD%"%REST%
exit /b %ERRORLEVEL%
