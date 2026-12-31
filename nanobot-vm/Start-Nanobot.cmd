@echo off
setlocal
set "VMRUN=%ProgramFiles(x86)%\VMware\VMware Workstation\vmrun.exe"
set "VMX=%~dp0Nanobot-Lab.vmx"
set "KEY=%USERPROFILE%\.ssh\nanobot_vm_ed25519"
set "GUEST=192.0.2.10"
set "LAB_STARTED=0"
if not exist "%KEY%" goto failed
if /I "%~1"=="auto" goto preflight
if /I "%~1"=="smoke" goto preflight
goto boot
:preflight
pushd "%~dp0.." || exit /b 1
".venv\Scripts\python.exe" -X utf8 -u -m scripts.launch_lab preflight
set "RESULT=%ERRORLEVEL%"
popd
if "%RESULT%"=="2" exit /b 0
if not "%RESULT%"=="0" exit /b 1
:boot
"%VMRUN%" -T ws list | findstr /I /L /C:"%VMX%" >nul
if errorlevel 1 (
  echo Starting Nanobot-Lab...
  "%VMRUN%" -T ws start "%VMX%" nogui
  if errorlevel 1 goto failed
  set "LAB_STARTED=1"
)
echo Connecting to Nanobot-Lab. First boot may take a minute...
for /L %%I in (1,1,30) do (
  ssh.exe -o BatchMode=yes -o ConnectTimeout=3 -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=%~dp0known_hosts" -i "%KEY%" ubuntu@%GUEST% true 2>nul
  if not errorlevel 1 goto ready
  powershell.exe -NoProfile -Command "Start-Sleep -Seconds 2"
)
goto failed
:ready
if /I "%~1"=="auto" goto automatic
if /I "%~1"=="smoke" goto automatic
if /I "%~1"=="check" (
  ssh.exe -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=%~dp0known_hosts" -i "%KEY%" ubuntu@%GUEST% "cd ~/nanobot && pg_isready -h 127.0.0.1 -p 55432 && LOGURU_LEVEL=WARNING bash deploy/vm.sh check"
  if errorlevel 1 exit /b 1
  exit /b 0
)
if /I "%~1"=="check-model" goto models
if /I "%~1"=="model" goto models
ssh.exe -t -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=%~dp0known_hosts" -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -i "%KEY%" -L 127.0.0.1:8765:127.0.0.1:8765 ubuntu@%GUEST% "cd ~/nanobot && bash deploy/vm.sh open"
if errorlevel 1 goto failed
exit /b 0
:automatic
pushd "%~dp0.." || exit /b 1
".venv\Scripts\python.exe" -X utf8 -u -m scripts.launch_lab "%~1" "%GUEST%" "%~dp0known_hosts"
set "RESULT=%ERRORLEVEL%"
popd
if "%LAB_STARTED%"=="1" call "%~dp0Stop-Nanobot.cmd"
exit /b %RESULT%
:models
pushd "%~dp0.." || goto failed
".venv\Scripts\python.exe" -X utf8 -m scripts.vm_models "%~1" "%GUEST%" "%~dp0known_hosts"
set "RESULT=%ERRORLEVEL%"
popd
if not "%RESULT%"=="0" goto failed
exit /b 0
:failed
echo Check VM address, SSH key, and whether local port 8765 is free.
pause
exit /b 1
