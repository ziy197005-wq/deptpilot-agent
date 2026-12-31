@echo off
setlocal
ssh.exe -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=%~dp0known_hosts" -i "%USERPROFILE%\.ssh\nanobot_vm_ed25519" ubuntu@192.0.2.10 "cd ~/nanobot && bash deploy/vm.sh stop && sudo -n systemctl poweroff"
if errorlevel 1 (
  echo Check Nanobot-Lab in VMware. The guest may already be off.
  pause
)
