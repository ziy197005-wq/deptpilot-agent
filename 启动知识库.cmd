@echo off
setlocal
chcp 65001 >nul
title Nanobot
if /i "%~1"=="smoke" (
  call "%~dp0nanobot-vm\Start-Nanobot.cmd" smoke
  exit /b
)
call "%~dp0nanobot-vm\Start-Nanobot.cmd" auto
if errorlevel 1 pause
