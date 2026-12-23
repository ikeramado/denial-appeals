@echo off
rem Starts the app with Docker and opens it in the browser. Double-click this file.
cd /d "%~dp0"
rem Another port, when 8000 is taken: set APP_PORT before you run this file.
if not defined APP_PORT set APP_PORT=8000
rem The value is checked before any line uses it: "set" prints it without running it.
set APP_PORT | findstr /r /c:"^APP_PORT=[1-9][0-9]*$" >nul
if errorlevel 1 goto badport
if %APP_PORT% GTR 65535 goto badport
set URL=http://127.0.0.1:8000
if not "%APP_PORT%"=="8000" set URL=http://127.0.0.1:%APP_PORT%

where docker >nul 2>nul
if errorlevel 1 (
  echo Docker is not installed. Install Docker Desktop from https://www.docker.com/products/docker-desktop/ and double-click this file again.
  pause
  exit /b 1
)
docker compose up -d --build
if not errorlevel 1 goto started
docker info >nul 2>nul
if errorlevel 1 (
  echo Docker is not running. Open Docker Desktop, wait until it says it is running, and double-click this file again.
) else (
  echo The app did not start. Check that Docker is running and that port %APP_PORT% is not used by another program. Your data in the denial-appeals-data folder was not changed.
)
pause
exit /b 1

:started

echo Waiting for the app at %URL% (at most 120 seconds)...
set /a WAITED=0
:wait
powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 %URL% | Out-Null; exit 0 } catch { exit 1 }"
if not errorlevel 1 goto ready
if %WAITED% GEQ 120 goto failed
timeout /t 2 /nobreak >nul
set /a WAITED+=2
goto wait

:ready
echo The app is ready at %URL%
start "" "%URL%"
exit /b 0

:failed
echo The app did not answer in 120 seconds. Check that Docker Desktop is running, that port %APP_PORT% is not used by another program, and run: docker compose logs app
pause
exit /b 1

:badport
echo APP_PORT must be a number from 1 to 65535, for example 8010. It is not: nothing was started.
pause
exit /b 1
