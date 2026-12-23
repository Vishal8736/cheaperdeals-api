@echo off
rem Supabase ko Render ka database banao. Double-click karo.
cd /d "%~dp0"
title Set database
set "PYCMD="
where py >nul 2>&1 && set "PYCMD=py -3"
if not defined PYCMD where python >nul 2>&1 && set "PYCMD=python"
%PYCMD% -m pip install --quiet "psycopg[binary]"
%PYCMD% "%~dp0scripts\set_database.py" %*
echo.
pause
