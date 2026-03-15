@echo off
setlocal

title MME v1.5 Web Dashboard Engine
color 0B

REM ==================================================
REM MME 배치 실행기
REM 파일: MME/mme.bat
REM ==================================================

REM 1. 작업 디렉토리 이동
cd /d "%~dp0"

REM 2. Conda 환경 활성화
echo [*] Activating Conda Environment: mme...
call conda activate mme
if %errorlevel% neq 0 (
    echo [!] Failed to activate conda environment: mme
    pause
    exit /b 1
)

REM 3. 크롬 중복 실행 방지
tasklist /FI "IMAGENAME eq chrome.exe" /NH | findstr /I "chrome.exe" > nul

if %errorlevel% equ 0 (
    echo [*] Chrome is already running. Skipping auto-launch to prevent duplicate tabs.
    echo [*] Please refresh ^(F5^) your existing dashboard tab if needed.
) else (
    echo [*] Launching Dashboard in Chrome...
    start chrome "http://localhost:5000"
)

REM 4. 엔진 및 Flask 서버 실행
echo [*] Starting MME Engine and Web Server...
echo [*] Web Dashboard: http://localhost:5000
echo [*] Control Keys: 1(Buy), 5(Sell), 0(Exit)
echo --------------------------------------------------

python -m src.main

REM 5. 종료 시 에러 유지
if %errorlevel% neq 0 (
    echo.
    echo [!] Engine stopped with error.
    pause
    exit /b %errorlevel%
)

echo.
echo [*] Engine stopped normally.
pause
endlocal