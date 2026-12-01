@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Chay-SmartEye.ps1"
if errorlevel 1 (
  echo.
  echo SmartEye chua khoi dong duoc. Xem loi o tren.
  pause
)
endlocal
