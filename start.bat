@echo off
setlocal
chcp 65001 >nul 2>&1
set "SCRIPT_DIR=%~dp0"
where pwsh >nul 2>&1
if %errorlevel%==0 (
  pwsh -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%start.ps1" %*
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%start.ps1" %*
)
set "EXIT_CODE=%errorlevel%"
if not "%EXIT_CODE%"=="0" if not "%EXIT_CODE%"=="130" if not "%EXIT_CODE%"=="-1073741510" (
  if not "%ATLAS_SKIP_PAUSE%"=="1" if not "%ATLAS_SKIP_BROWSER%"=="1" (
    echo.
    pause
  )
)
exit /b %EXIT_CODE%
