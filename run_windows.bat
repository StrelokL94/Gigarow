@echo off
setlocal EnableExtensions
title Gigarow
cd /d "%~dp0"
if exist "app.py" goto :have_app
echo Extract the whole Gigarow.zip first, then run this file from the extracted folder.
pause
exit /b 1

:have_app
if exist ".venv\Scripts\python.exe" goto :have_venv
call "%~dp0find_python.bat"
if not defined PY goto :fail
echo Using %PY%
echo Creating the Python environment ^(first time only^)...
"%PY%" -m venv .venv
if errorlevel 1 goto :fail
if not exist ".venv\Scripts\python.exe" goto :fail

:have_venv
echo Checking libraries ^(first time: a few minutes^)...
".venv\Scripts\python.exe" -m pip install -r requirements.txt --disable-pip-version-check -q
if errorlevel 1 (
    echo Library installation failed - check your internet connection.
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" Gigarow.py %*
exit /b 0

:fail
echo.
echo Could not set up Python for Gigarow. If a broken .venv folder exists, delete it and try again.
pause
exit /b 1
