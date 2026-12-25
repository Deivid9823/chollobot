@echo off
rem Publica en Cloudflare el disparador de CholloBot y le pasa, cifrados, los datos de Telegram del archivo .env.
cd /d "%~dp0"
set CLOUDFLARE_API_TOKEN=
set CLOUDFLARE_ACCOUNT_ID=
set CF_API_TOKEN=
set CF_ACCOUNT_ID=
call npx --yes wrangler@4 deploy
if errorlevel 1 goto fallo
if not exist "..\..\.env" goto sinenv
for /f "usebackq tokens=1,* delims==" %%A in ("..\..\.env") do (
  if /i "%%A"=="TELEGRAM_TOKEN" echo %%B| call npx --yes wrangler@4 secret put TELEGRAM_TOKEN
  if /i "%%A"=="ALLOWED_CHAT_IDS" echo %%B| call npx --yes wrangler@4 secret put TELEGRAM_CHAT_ID
)
echo.
echo Listo. Escribe /ajustes en Telegram: tiene que contestar en menos de un minuto.
goto fin
:sinenv
echo No encuentro el archivo .env en la carpeta de CholloBot: el bot contestara cada 30 minutos, no al momento.
goto fin
:fallo
echo No se ha podido publicar. Mira el error de arriba.
:fin
pause
