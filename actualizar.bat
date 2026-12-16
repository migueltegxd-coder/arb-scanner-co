@echo off
cd /d "%~dp0"
echo === 1. Bajando datos de GitHub ===
git pull --rebase origin main
echo === 2. Subiendo cambios locales (si hay) ===
git add .
git diff --cached --quiet || (git commit -m "update: ajuste manual" && git push)
echo === 3. Ultimas apuestas en sim_ledger.csv ===
if exist sim_ledger.csv (type sim_ledger.csv) else (echo Aun no hay apuestas registradas.)
pause
