@echo off
title Actualizar CholloBot
cd /d "%~dp0"
echo === Actualizando CholloBot ===
set PY=py
where py >nul 2>&1 || set PY=python
%PY% -m pip install --quiet --disable-pip-version-check --user -r requirements.txt
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like '*bot.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
timeout /t 2 >nul
start "" wscript.exe "%~dp0iniciar_chollobot.vbs"
timeout /t 8 >nul
powershell -NoProfile -Command "if (Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like '*bot.py*' }) { Write-Host '=== CholloBot actualizado y funcionando ===' -ForegroundColor Green } else { Write-Host 'No ha arrancado. Ultimas lineas del log:' -ForegroundColor Red; Get-Content chollobot.log -Tail 20 }"
echo.
echo Esta ventana se cierra sola en 20 segundos.
timeout /t 20 >nul
