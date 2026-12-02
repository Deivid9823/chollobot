@echo off
rem Despliega el Cloudflare Worker chollobot-cron (Cron Trigger cada 30 min).
cd /d "%~dp0"
set CLOUDFLARE_API_TOKEN=
set CLOUDFLARE_ACCOUNT_ID=
set CF_API_TOKEN=
set CF_ACCOUNT_ID=
call npx --yes wrangler@4 deploy
pause
