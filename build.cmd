@echo off
rem Windows 默认禁止直接运行 .ps1，双击这个即可
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build.ps1" %*
pause
