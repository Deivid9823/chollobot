@echo off
rem Guarda en Cloudflare (cifrado) el token de GitHub que lanza CholloBot. No se escribe en ningun archivo.
cd /d "%~dp0"
set CLOUDFLARE_API_TOKEN=
set CLOUDFLARE_ACCOUNT_ID=
set CF_API_TOKEN=
set CF_ACCOUNT_ID=
echo Pega el token nuevo de GitHub cuando lo pida y pulsa Intro.
call npx --yes wrangler@4 secret put GH_PAT
pause
