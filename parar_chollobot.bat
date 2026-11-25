@echo off
taskkill /F /FI "WINDOWTITLE eq chollobot*" >nul 2>&1
for /f "tokens=2" %%p in ('wmic process where "name='pythonw.exe' and commandline like '%%bot.py%%'" get processid ^| findstr [0-9]') do taskkill /F /PID %%p >nul 2>&1
echo CholloBot parado.
pause
